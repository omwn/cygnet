"""Tests for the wordnet download step of build.sh (download_wordnets).

The functions are taken from build.sh itself and run on file:// sources, so
nothing is fetched from the network.
"""
import functools
import http.server
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import pytest

_BUILD_SH = Path(__file__).parent.parent / "build.sh"
_FUNCTIONS = ("fetch_url", "raw_rename", "index_of", "get_wordnet_urls", "download_standalone",
              "direct_xml_name", "fetch_wordnet", "all_present", "extras_present",
              "download_wordnets")


def _function_source(name: str) -> str:
    """Return the definition of a shell function in build.sh."""
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _BUILD_SH.read_text(),
                  re.MULTILINE | re.DOTALL)
    assert m, f"{name} not found in build.sh"
    return m.group(0)


def _lexicon(version: str) -> str:
    """A minimal WN-LMF document whose content records its version."""
    return f'<LexicalResource><Lexicon version="{version}"/></LexicalResource>\n'


def _make_archive(work: Path, stem: str, version: str, extras: dict[str, str] | None = None) -> str:
    """Write a {stem}-{version}.tar.xz holding {stem}-{version}.xml and any
    *extras* ({name: text}) beside it.

    Returns:
        A file:// URL for the archive, relative to the work directory.
    """
    src = work / "src" / f"{stem}-{version}.xml"
    src.parent.mkdir(exist_ok=True)
    src.write_text(_lexicon(version))
    name = f"{stem}-{version}.tar.xz"
    with tarfile.open(work / "src" / name, "w:xz") as tar:
        tar.add(src, arcname=f"{stem}/{src.name}")
        for extra, text in (extras or {}).items():
            path = work / "src" / extra
            path.write_text(text)
            tar.add(path, arcname=f"{stem}/{extra}")
    return f"file://src/{name}"


def _run(work: Path, urls: list[str], old_format: bool = False) -> subprocess.CompletedProcess:
    """Write wordnets.toml listing urls and run download_wordnets in work.

    The file is a [[wordnet]] list, or with *old_format* the old
    by-language format, which build.sh still reads."""
    if old_format:
        listed = ", ".join(f'"{u}"' for u in urls)
        text = f"xx = [{listed}]\n"
    else:
        text = "".join(f'# a comment\n[[wordnet]]\nurl = "{u}"\ngloss_language = "en"\ntruncated_suffixes = ["..."]\n\n'
                       for u in urls)
        text += '#[[wordnet]]\n#url = "file://src/commented-out.xml"\n'
    (work / "wordnets.toml").write_text(text)
    script = (f"set -euo pipefail\nDATA_DIR={work}\n"
              + "".join(_function_source(f) for f in _FUNCTIONS)
              + "download_wordnets\n"
              # bash 3.2 treats an empty array as unset under set -u
              + 'printf "failed: %s\\n" ${FAILED_DOWNLOADS[@]+"${FAILED_DOWNLOADS[@]}"}\n')
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result


def _raw_names(work: Path) -> list[str]:
    """Wordnet files in bin/raw_wns (not the record)."""
    return sorted(p.name for p in (work / "bin" / "raw_wns").iterdir()
                  if p.name not in ("sources.tsv", "extras"))


@pytest.fixture()
def work(tmp_path):
    d = tmp_path / "work"
    (d / "bin" / "raw_wns").mkdir(parents=True)
    return d


def test_archive_fetched_and_recorded(work):
    """A new URL is fetched, and its files are recorded against it."""
    url = _make_archive(work, "wnb-xx", "1.4")

    _run(work, [url])

    assert _raw_names(work) == ["wnb-xx-1.4.xml"]
    record = (work / "bin" / "raw_wns" / "sources.tsv").read_text()
    assert record == f"{url}\twnb-xx-1.4.xml\n"


def test_supporting_files_kept_beside_the_xml(work):
    """citation.bib, README and LICENSE from the archive land in
    bin/raw_wns/extras/<stem>/, where Step 6 packages them; the raw XML
    directory itself stays XML only."""
    url = _make_archive(work, "wnb-xx", "1.4",
                        {"citation.bib": "@misc{x}", "README.md": "# x", "LICENSE": "CC",
                         "data.tsv": "not kept"})

    _run(work, [url])

    extras = work / "bin" / "raw_wns" / "extras" / "wnb-xx"
    assert sorted(p.name for p in extras.iterdir()) == ["LICENSE", "README.md", "citation.bib"]
    assert _raw_names(work) == ["wnb-xx-1.4.xml"]


def test_archive_fetched_again_until_its_supporting_files_are_kept(work):
    """A download made before extras were kept is refetched once; an
    archive with nothing to keep leaves an empty directory and is not."""
    url = _make_archive(work, "wnb-xx", "1.4")
    _run(work, [url])
    extras = work / "bin" / "raw_wns" / "extras" / "wnb-xx"
    assert extras.is_dir() and not any(extras.iterdir())
    assert "already present" in _run(work, [url]).stdout

    extras.rmdir()
    result = _run(work, [url])

    assert "already present" not in result.stdout
    assert extras.is_dir()


def test_same_url_not_fetched_again(work):
    """A recorded URL whose files are present is skipped."""
    url = _make_archive(work, "wnb-xx", "1.4")
    _run(work, [url])
    raw = work / "bin" / "raw_wns" / "wnb-xx-1.4.xml"
    raw.write_text("<kept/>")

    result = _run(work, [url])

    assert "already present, skipping" in result.stdout
    assert raw.read_text() == "<kept/>"


def test_missing_file_fetched_again(work):
    """A recorded URL is fetched again if one of its files was deleted."""
    url = _make_archive(work, "wnb-xx", "1.4")
    _run(work, [url])
    (work / "bin" / "raw_wns" / "wnb-xx-1.4.xml").unlink()

    _run(work, [url])

    assert _raw_names(work) == ["wnb-xx-1.4.xml"]


def test_version_bump_replaces_old_files(work):
    """When a URL changes, the new release is fetched and the old one removed."""
    old = _make_archive(work, "wnb-xx", "1.4")
    new = _make_archive(work, "wnb-xx", "1.5")
    _run(work, [old])

    _run(work, [new])

    assert _raw_names(work) == ["wnb-xx-1.5.xml"]
    record = (work / "bin" / "raw_wns" / "sources.tsv").read_text()
    assert record == f"{new}\twnb-xx-1.5.xml\n"


def test_unversioned_name_overwritten(work):
    """A new release with the same file name replaces the old file."""
    for version in ("2.0", "2.1"):
        src = work / "src" / f"omw-xx-{version}" / "omw-xx.xml"
        src.parent.mkdir(parents=True)
        src.write_text(_lexicon(version))
        with tarfile.open(work / "src" / f"omw-xx-{version}.tar.xz", "w:xz") as tar:
            tar.add(src, arcname="omw-xx/omw-xx.xml")
    _run(work, ["file://src/omw-xx-2.0.tar.xz"])

    _run(work, ["file://src/omw-xx-2.1.tar.xz"])

    raw = work / "bin" / "raw_wns" / "omw-xx.xml"
    assert raw.read_text() == _lexicon("2.1")


def test_unrecorded_old_release_removed(work):
    """Files from before the record existed are replaced by a newer release."""
    (work / "bin" / "raw_wns" / "wnb-xx-1.4.xml").write_text(_lexicon("1.4"))
    new = _make_archive(work, "wnb-xx", "1.5")

    _run(work, [new])

    assert _raw_names(work) == ["wnb-xx-1.5.xml"]


def test_old_format_still_read(work):
    """A wordnets.toml in the old by-language format is still downloaded."""
    url = _make_archive(work, "wnb-xx", "1.4")

    _run(work, [url], old_format=True)

    assert _raw_names(work) == ["wnb-xx-1.4.xml"]


@pytest.mark.parametrize("name", ["cyg-zz.cyg", "cyg-zz.cyg.gz", "cyg-zz.cyg.xz"])
def test_cyg_file_fetched_as_it_is(work, name):
    """A .cyg source is a direct file, saved under its own name."""
    (work / "src").mkdir(exist_ok=True)
    (work / "src" / name).write_bytes(b"<CygnetResource/>")

    _run(work, [f"file://src/{name}"])

    assert _raw_names(work) == [name]
    assert (work / "bin" / "raw_wns" / name).read_bytes() == b"<CygnetResource/>"


def test_unrecorded_direct_xml_kept(work):
    """A direct-XML file already present from before the record is kept."""
    raw = work / "bin" / "raw_wns" / "kenet.xml"
    raw.write_text("<kept/>")

    result = _run(work, ["file://src/kenet.xml"])  # source does not exist

    assert raw.read_text() == "<kept/>"
    assert "failed: kenet" not in result.stdout
    record = (work / "bin" / "raw_wns" / "sources.tsv").read_text()
    assert record == "file://src/kenet.xml\tkenet.xml\n"


def test_failed_download_keeps_old_release(work):
    """If the new release cannot be fetched, the old one is kept."""
    old = _make_archive(work, "wnb-xx", "1.4")
    _run(work, [old])

    result = _run(work, ["file://src/wnb-xx-1.5.tar.xz"])  # does not exist

    assert "failed: wnb-xx: file://src/wnb-xx-1.5.tar.xz" in result.stdout
    assert _raw_names(work) == ["wnb-xx-1.4.xml"]
    record = (work / "bin" / "raw_wns" / "sources.tsv").read_text()
    assert record == f"{old}\twnb-xx-1.4.xml\n"


def test_other_wordnets_untouched(work):
    """Bumping one wordnet leaves the files of another alone."""
    a = _make_archive(work, "wnb-xx", "1.4")
    b = _make_archive(work, "wnb-yy", "1.0")
    _run(work, [a, b])

    _run(work, [_make_archive(work, "wnb-xx", "1.5"), b])

    assert _raw_names(work) == ["wnb-xx-1.5.xml", "wnb-yy-1.0.xml"]


def test_renamed_member_recorded_under_new_name(work):
    """ODEnet's deWordNet.xml is saved as odenet.xml and not fetched again."""
    src = work / "src" / "deWordNet.xml"
    src.parent.mkdir()
    src.write_text(_lexicon("1.4"))
    with tarfile.open(work / "src" / "odenet-1.4.tar.xz", "w:xz") as tar:
        tar.add(src, arcname="odenet-1.4/deWordNet.xml")
    _run(work, ["file://src/odenet-1.4.tar.xz"])

    result = _run(work, ["file://src/odenet-1.4.tar.xz"])

    assert _raw_names(work) == ["odenet.xml"]
    assert "odenet already present, skipping" in result.stdout


def _fetch(url: str, dest: Path, stall: int = 1) -> tuple[subprocess.CompletedProcess, float]:
    """Run build.sh's fetch_url on url, with no retries.

    Returns:
        The finished process and how many seconds it took.
    """
    script = f'set -uo pipefail\n{_function_source("fetch_url")}fetch_url "{dest}" "{url}"\n'
    started = time.monotonic()
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "CYGNET_DOWNLOAD_STALL": str(stall), "CYGNET_DOWNLOAD_RETRIES": "0"})
    return result, time.monotonic() - started


@pytest.fixture()
def stalled_server():
    """A local server that starts an answer and then sends nothing more."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    held: list[socket.socket] = []

    def serve() -> None:
        while True:
            try:
                conn, _addr = listener.accept()
            except OSError:
                return
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\nstart")
            held.append(conn)

    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}/wordnet.xml"
    listener.close()
    for conn in held:
        conn.close()


def test_a_download_that_stalls_fails(stalled_server, tmp_path):
    """A server that goes quiet ends the download; it used to hang the build."""
    result, seconds = _fetch(stalled_server, tmp_path / "wordnet.xml")

    assert result.returncode != 0
    assert seconds < 30


def test_a_download_that_answers_is_saved(tmp_path):
    served = tmp_path / "served"
    served.mkdir()
    (served / "wordnet.xml").write_text(_lexicon("1.0"))
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(served))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        result, _seconds = _fetch(f"http://127.0.0.1:{server.server_address[1]}/wordnet.xml",
                                  tmp_path / "got.xml")
        server.shutdown()

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "got.xml").read_text() == _lexicon("1.0")


def test_a_relative_work_dir_is_relative_to_where_the_build_started(tmp_path):
    """It used to be resolved inside the Cygnet clone.  The build is stopped
    at its first download or Python step by stand-ins for curl and uv."""
    name = f"cygnet-work-dir-test-{os.getpid()}"
    started = tmp_path / "site"
    (started / name).mkdir(parents=True)
    (started / name / "wordnets.toml").write_text("")
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir()
    for tool in ("curl", "uv"):
        (stand_ins / tool).write_text("#!/usr/bin/env bash\nexit 1\n")
        (stand_ins / tool).chmod(0o755)
    in_clone = _BUILD_SH.parent / name

    try:
        result = subprocess.run(
            ["bash", str(_BUILD_SH), "--work-dir", name], cwd=started, capture_output=True,
            text=True, timeout=120, check=False,
            env={**os.environ, "PATH": f"{stand_ins}{os.pathsep}{os.environ['PATH']}"})

        assert result.returncode != 0          # stopped by the stand-ins
        assert (started / name / "bin" / "raw_wns").is_dir()
        assert not in_clone.exists()
    finally:
        if in_clone.exists():
            shutil.rmtree(in_clone)


# bash 4 features that bash 3.2 (the version macOS ships) rejects.
_BASH4_ONLY = [
    (r"\b(declare|local|typeset) -[a-zA-Z]*A", "associative arrays"),
    (r"\[\[ -v ", "[[ -v ]]"),
    (r"\b(mapfile|readarray)\b", "mapfile/readarray"),
    (r"\$\{[A-Za-z_][A-Za-z0-9_]*(,,|\^\^)", "case conversion"),
    (r"&>>", "&>>"),
    (r"\b(declare|local) -[a-zA-Z]*n ", "namerefs"),
]


@pytest.mark.parametrize("pattern,feature", _BASH4_ONLY)
def test_build_sh_runs_in_bash_3_2(pattern, feature):
    """build.sh must run in macOS's bash 3.2, so it avoids bash 4 features."""
    lines = [f"{n}: {line.strip()}"
             for n, line in enumerate(_BUILD_SH.read_text().splitlines(), 1)
             if re.search(pattern, line) and not line.lstrip().startswith("#")]
    assert not lines, f"{feature} need bash 4:\n" + "\n".join(lines)

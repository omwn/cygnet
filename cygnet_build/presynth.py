"""File conventions of the Step 1 output directory (bin/cygnets_presynth).

Step 1 (01_clean.py) writes one cleaned WN-LMF file per source
lexicon, a ``{stem}_log.json`` cleaning log beside each, and a manifest of the
files it planned.  Step 5 and the reporting scripts read them back.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from cygnet_build.format import cyg

# Lists the outputs Step 1 planned, one per line, after a comment line naming
# the cleaner version that made them; anything else in the directory is left over
# from an earlier build.
MANIFEST_NAME = "manifest.txt"
# Where each cleaned file came from, by lexicon id: {"file", "url", "extras",
# "requires"} -- the output name, the wordnets.toml URL, the stem of the
# supporting files kept in bin/raw_wns/extras/, and the id of the concepts
# lexicon a member of a multi-lexicon release depends on; and, if
# wordnets.toml gives any, "publications", the keys of what to cite.  Step 6
# packages from it, and Step 5 puts the URL and the keys in the site's data.
SOURCES_NAME = "sources.json"
# What the merge's "no cross-class hyponymy" did (Step 5's
# MergeBuilder.write_class_report()), by resource; Step 6 leaves the
# relations it removed out of the cleaned WN-LMF files.
CLASS_REPORT_NAME = "cross_class_hyponymy.json"
_CONVERTER_PREFIX = "# converter "
# Step 1's default output directory, beside bin/cyg
PRESYNTH_DIR_NAME = "cygnets_presynth"


def log_path(xml_path: Path | str) -> Path:
    """The conversion log written beside a pre-synth XML file.

    Args:
        xml_path: A pre-synth XML file, e.g. ``wnja-2.1.xml``.

    Returns:
        Its log, e.g. ``wnja-2.1_log.json``.
    """
    xml_path = Path(xml_path)
    return xml_path.with_name(xml_path.stem + "_log.json")


def stem_resource(stem: str, codes: list[str] | tuple[str, ...]) -> str | None:
    """The resource code a pre-synth file stem belongs to.

    A stem is the resource code plus a version ('UzWordnet-uz-1.0').

    Args:
        stem: The file stem.
        codes: Candidate resource codes; the first match wins, so list longer
            codes first when one code is a prefix of another.

    Returns:
        The matching code, or None.
    """
    for code in codes:
        if stem == code or stem.startswith(code + "-"):
            return code
    return None


def source_hash(paths: Iterable[Path | str]) -> str:
    """A short hash of the contents of source files, identifying a cleaner version.

    Args:
        paths: The source files, in a fixed order.

    Returns:
        The first 16 hex digits of the SHA-256 of their contents.
    """
    digest = hashlib.sha256()
    for path in paths:
        digest.update(Path(path).read_bytes())
    return digest.hexdigest()[:16]


def write_manifest(presynth: Path, names: list[str],
                   converter: str | None = None) -> None:
    """Record the files Step 1 planned, and the cleaner version that made them.

    Args:
        presynth: The pre-synth directory.
        names: The planned XML file names.
        converter: The cleaner's source_hash(), if known.
    """
    header = f"{_CONVERTER_PREFIX}{converter}\n" if converter else ""
    (presynth / MANIFEST_NAME).write_text(
        header + "".join(f"{name}\n" for name in names), encoding="utf-8"
    )


def read_manifest(presynth: Path) -> list[str] | None:
    """The files Step 1 planned, or None if it wrote no manifest.

    Args:
        presynth: The pre-synth directory.

    Returns:
        The planned XML file names, in the order written.
    """
    manifest = presynth / MANIFEST_NAME
    if not manifest.exists():
        return None
    return [line for line in manifest.read_text(encoding="utf-8").split("\n")
            if line and not line.startswith("#")]


def read_manifest_converter(presynth: Path) -> str | None:
    """The cleaner version that made the files in the manifest.

    Args:
        presynth: The pre-synth directory.

    Returns:
        Its source_hash(), or None if there is no manifest or it names none.
    """
    manifest = presynth / MANIFEST_NAME
    if not manifest.exists():
        return None
    with manifest.open(encoding="utf-8") as f:
        first = f.readline().rstrip("\n")
    return first.removeprefix(_CONVERTER_PREFIX) if first.startswith(
        _CONVERTER_PREFIX) else None


def write_sources(presynth: Path, sources: dict[str, dict]) -> None:
    """Record where the cleaned files came from (see SOURCES_NAME).

    Args:
        presynth: The output directory.
        sources: {lexicon id: {"file", "url", "extras", "requires"}}.
    """
    import json
    (presynth / SOURCES_NAME).write_text(
        json.dumps(sources, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def read_sources(presynth: Path) -> dict[str, dict]:
    """The record write_sources() wrote, or {} when there is none."""
    import json
    path = presynth / SOURCES_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def read_left_out(presynth: Path, sources: Mapping[str, dict]) -> dict[str, dict]:
    """What the cleaner left out of each lexicon, from the cleaning logs.

    Args:
        presynth: The pre-synth directory.
        sources: The record read_sources() returns.

    Returns:
        {lexicon id: its entry in the ``left_out`` of its file's log (see
        cygnet_build.clean.LmfCleaner)}, for the lexicons whose log has one.
    """
    import json
    left_out: dict[str, dict] = {}
    for name in sorted({source["file"] for source in sources.values()}):
        log = log_path(presynth / name)
        if log.exists():
            left_out.update(json.loads(log.read_text(encoding="utf-8")).get("left_out", {}))
    return {code: left_out[code] for code in sources if code in left_out}


def example_counts(cyg_path: Path | str) -> tuple[int, int]:
    """How many examples Step 1 kept in a .cyg file, and how many of the
    source's it discarded (no sense's word found, a bad span, a sense left
    out: an example in Cygnet belongs to senses only).

    The counts are the cleaning log's ``cyg.examples`` (the log of
    ``bin/cyg/<stem>.cyg`` is ``bin/cygnets_presynth/<stem>_log.json``).
    A file with no such log (a .cyg source copied as it is) discarded
    nothing: its examples are counted in the file.

    Args:
        cyg_path: A .cyg file of bin/cyg.

    Returns:
        (kept, discarded).
    """
    cyg_path = Path(cyg_path)
    stem = cyg_path.name.split(".cyg")[0]
    log = cyg_path.parent.parent / PRESYNTH_DIR_NAME / f"{stem}_log.json"
    if log.exists():
        counts = json.loads(log.read_text(encoding="utf-8")).get("cyg", {}).get("examples")
        if counts is not None:
            return counts.get("kept", 0), counts.get("discarded", 0)
    return cyg.count_examples(cyg_path), 0

"""Tests for cyg.storage: resolution, validation, schema version, downloads.

urlopen is always mocked (conftest refuses real network access).
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import logging
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Union

import pytest

import cyg
from conftest import RELATION_TYPES, gzipped, make_db
from cyg import Cygnet
from cyg.storage import (
    ENV_DATABASE_PATH,
    ENV_NO_UPDATE_CHECK,
    RELEASE_DOWNLOAD_URL,
    RELEASE_TAG_SUFFIX,
    RELEASES_API,
    RELEASES_PER_PAGE,
    UPDATE_CHECK_FILE,
    UPDATE_CHECK_INTERVAL,
    UPDATE_CHECK_TIMEOUT,
    DatabaseError,
    DatabaseNotFoundError,
    DownloadError,
    Storage,
    check_database,
    latest_release,
    prune_cache,
    releases,
)

Payload = Union[bytes, Exception]


class _Response(io.BytesIO):
    """A context-managed, file-like stand-in for an ``urlopen`` response."""

    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self.headers = {"Content-Length": str(len(payload))}

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class FakeWeb:
    """Routes ``urlopen`` calls by URL; records the URLs asked for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, routes: dict[str, Payload]) -> None:
        self.routes = routes
        self.calls: list[str] = []
        self.timeouts: list[int] = []
        monkeypatch.setattr("cyg.storage.urllib.request.urlopen", self)

    def __call__(self, request: urllib.request.Request, timeout: int = 0) -> _Response:
        url = request.full_url
        self.calls.append(url)
        self.timeouts.append(timeout)
        payload = self.routes.get(url, urllib.error.HTTPError(url, 404, "Not Found", {}, None))  # type: ignore[arg-type]
        if isinstance(payload, Exception):
            raise payload
        return _Response(payload)


def api_page(page: int = 1) -> str:
    return f"{RELEASES_API}?per_page={RELEASES_PER_PAGE}&page={page}"


def release(tag: str, *, asset: bool = True, **extra: object) -> dict[str, object]:
    assets = [{"name": "cygnet.db.gz"}, {"name": "data.tar"}] if asset else [{"name": "mtg.cyg"}]
    return {"tag_name": tag, "assets": assets, **extra}


def releases_json(*tags: str) -> bytes:
    return json.dumps([release(t) for t in tags]).encode()


def tag_url(tag: str) -> str:
    return f"{RELEASES_API}/tags/{tag}"


def asset_url(tag: str) -> str:
    return RELEASE_DOWNLOAD_URL.format(version=tag, name="cygnet.db.gz")


@pytest.fixture(scope="session")
def asset(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A gzipped schema-3 database: a valid release asset."""
    return gzipped(make_db(tmp_path_factory.mktemp("asset") / "cygnet.db"))


@pytest.fixture(scope="session")
def old_asset(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A gzipped database of another schema version."""
    return gzipped(make_db(tmp_path_factory.mktemp("old") / "cygnet.db", schema_version=1))


@pytest.fixture()
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The cyg cache directory, under tmp_path."""
    monkeypatch.delenv(ENV_DATABASE_PATH, raising=False)
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "cache" / "cyg"


def put_release(cache: Path, tag: str, **kwargs: object) -> Path:
    return make_db(cache / tag / "cygnet.db", **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# path resolution
# ---------------------------------------------------------------------------


def test_resolve_explicit_path(tmp_path: Path) -> None:
    assert Storage._resolve_path(str(tmp_path / "x.db")) == tmp_path / "x.db"


def test_resolve_env_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_DATABASE_PATH, str(tmp_path / "env.db"))
    assert Storage._resolve_path(None) == tmp_path / "env.db"


def test_resolve_path_default(cache: Path) -> None:
    assert Storage._resolve_path(None) == cache / "cygnet.db"
    assert Storage._cache_dir() == cache


def test_cache_root_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert Storage._cache_root() == tmp_path
    monkeypatch.delenv("LOCALAPPDATA")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert Storage._cache_root() == tmp_path / "home"


def test_cache_root_darwin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert Storage._cache_root() == tmp_path / "Library" / "Caches"


def test_cache_root_linux(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert Storage._cache_root() == tmp_path / ".cache"


# ---------------------------------------------------------------------------
# validation and the schema version
# ---------------------------------------------------------------------------


def test_open_explicit_path(db_file: Path) -> None:
    with Storage(db_path=str(db_file), download=False) as store:
        assert store.path == db_file
        assert store.release is None
        assert repr(store) == f"Storage({str(db_file)!r})"
        assert store.execute("SELECT COUNT(*) FROM concepts").fetchone()[0] == 21
        assert store.execute("SELECT ? + ?", (1, 2)).fetchone()[0] == 3
        assert store.execute("SELECT :a", {"a": 7}).fetchone()[0] == 7
    with pytest.raises(DatabaseError, match="closed"):
        store.execute("SELECT 1")
    store.close()  # closing twice is harmless


def test_open_env_path(db_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_DATABASE_PATH, str(db_file))
    with Storage() as store:
        assert store.path == db_file


def test_connection_is_read_only(db_file: Path) -> None:
    with (
        Storage(db_path=str(db_file), download=False) as store,
        pytest.raises(sqlite3.OperationalError),
    ):
        store.execute("DELETE FROM concepts")


def test_missing_without_download(tmp_path: Path) -> None:
    with pytest.raises(DatabaseNotFoundError, match="not found"):
        Storage(db_path=str(tmp_path / "nope.db"), download=False)
    with pytest.raises(DatabaseNotFoundError):
        check_database(tmp_path / "nope.db")


def test_not_sqlite(tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.db"
    bogus.write_bytes(b"this is not sqlite at all")
    with pytest.raises(DatabaseError, match="not a valid SQLite"):
        Storage(db_path=str(bogus), download=False)


def test_unreadable(tmp_path: Path) -> None:
    with pytest.raises(DatabaseError, match="Could not read"):
        check_database(tmp_path)  # a directory


def test_corrupt_sqlite(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"SQLite format 3\x00" + b"\xff" * 200)
    with pytest.raises(DatabaseError, match="Could not open"):
        check_database(corrupt)


def test_schema_version_other(tmp_path: Path) -> None:
    path = make_db(tmp_path / "v4.db", schema_version=4)
    with pytest.raises(DatabaseError, match="has schema 4, but this version of cyg reads"):
        Storage(db_path=str(path), download=False)


def test_schema_version_missing_table(tmp_path: Path) -> None:
    path = make_db(tmp_path / "v1.db", build_info=False)
    with pytest.raises(DatabaseError, match="no schema version"):
        check_database(path)


def test_schema_version_missing_column(tmp_path: Path) -> None:
    path = make_db(tmp_path / "v1.db", build_info=False)
    with sqlite3.connect(str(path)) as conn:
        conn.execute("CREATE TABLE build_info (version TEXT)")
        conn.execute("INSERT INTO build_info VALUES ('2026')")
    conn.close()
    with pytest.raises(DatabaseError, match="no schema version"):
        check_database(path)


def test_schema_version_empty_table(tmp_path: Path) -> None:
    path = make_db(tmp_path / "empty.db", schema_version=None)
    with pytest.raises(DatabaseError, match="no schema version"):
        check_database(path)


def test_missing_tables(tmp_path: Path) -> None:
    path = make_db(tmp_path / "partial.db")
    with sqlite3.connect(str(path)) as conn:
        conn.execute("DROP TABLE gloss_annotations")
    conn.close()
    with pytest.raises(DatabaseError, match="missing tables: gloss_annotations"):
        check_database(path)


def test_cygnet_refuses_old_schema(tmp_path: Path) -> None:
    path = make_db(tmp_path / "v1.db", schema_version=1)
    with pytest.raises(cyg.DatabaseError, match="schema 1"):
        Cygnet(db_path=str(path), download=False)


# ---------------------------------------------------------------------------
# releases
# ---------------------------------------------------------------------------


def test_releases_filters_and_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    first = [release(f"2026.01.{i:02d}") for i in range(RELEASES_PER_PAGE - 4)] + [
        release("translated-glosses", asset=False),
        release("draft", draft=True),
        release("pre", prerelease=True),
        "not a release",
    ]
    second = [release("2025.12.31"), {"assets": [{"name": "cygnet.db.gz"}]}]
    web = FakeWeb(
        monkeypatch,
        {api_page(1): json.dumps(first).encode(), api_page(2): json.dumps(second).encode()},
    )
    tags = releases()
    assert len(tags) == RELEASES_PER_PAGE - 3
    assert tags[0] == "2026.01.00" and tags[-1] == "2025.12.31"
    assert "translated-glosses" not in tags and "draft" not in tags and "pre" not in tags
    assert web.calls == [api_page(1), api_page(2)]
    assert cyg.releases is releases


def test_latest_release(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20", "2026.05.12")})
    assert latest_release() == "2026.12.20"


def test_latest_release_none(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {api_page(1): b"[]"})
    assert releases() == []
    with pytest.raises(DownloadError, match="No release"):
        latest_release()


def test_releases_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {api_page(1): urllib.error.URLError("offline")})
    with pytest.raises(DownloadError, match="Could not fetch releases"):
        releases()
    FakeWeb(monkeypatch, {api_page(1): b"not json"})
    with pytest.raises(DownloadError, match="Could not fetch releases"):
        releases()
    FakeWeb(monkeypatch, {api_page(1): b'{"message": "rate limited"}'})
    with pytest.raises(DownloadError, match="Unexpected answer"):
        releases()


# ---------------------------------------------------------------------------
# downloads to an explicit path
# ---------------------------------------------------------------------------


def test_download_latest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes) -> None:
    target = tmp_path / "new" / "cygnet.db"
    web = FakeWeb(
        monkeypatch, {api_page(1): releases_json("2026.12.20"), asset_url("2026.12.20"): asset}
    )
    with Storage(db_path=str(target)) as store:
        assert target.exists()
        assert store.release == "2026.12.20"
        assert Path(str(target) + RELEASE_TAG_SUFFIX).read_text() == "2026.12.20\n"
    assert web.calls == [api_page(1), tag_url("2026.12.20"), asset_url("2026.12.20")]
    assert not list(target.parent.glob("cyg-*"))  # temporary directory removed


def test_download_specific_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes
) -> None:
    target = tmp_path / "cygnet.db"
    web = FakeWeb(monkeypatch, {asset_url("2026.03.01"): asset})
    with Cygnet(db_path=str(target), version="2026.03.01") as db:
        assert db.release == "2026.03.01"
        assert db.concept("i3") is not None
    assert web.calls == [tag_url("2026.03.01"), asset_url("2026.03.01")]


def test_existing_file_is_not_downloaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = make_db(tmp_path / "cygnet.db")
    Path(str(target) + RELEASE_TAG_SUFFIX).write_text("2026.05.12\n")
    web = FakeWeb(monkeypatch, {})
    with Storage(db_path=str(target), version="2026.12.20") as store:
        assert store.release == "2026.12.20"
    with Storage(db_path=str(target)) as store:
        assert store.release == "2026.05.12"
    assert web.calls == []


def test_download_network_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {asset_url("2026.12.20"): urllib.error.URLError("offline")})
    target = tmp_path / "sub" / "cygnet.db"
    with pytest.raises(DownloadError, match="Could not download"):
        Storage(db_path=str(target), version="2026.12.20")
    assert not target.exists()
    assert not target.parent.exists()  # the directory it made is removed


def test_download_keeps_existing_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {})
    with pytest.raises(DownloadError):
        Storage(db_path=str(tmp_path / "cygnet.db"), version="2026.12.20")
    assert tmp_path.exists()


def test_download_not_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import gzip

    FakeWeb(monkeypatch, {asset_url("x"): gzip.compress(b"<html>not a database</html>")})
    with pytest.raises(DownloadError, match="not a valid Cygnet database"):
        Storage(db_path=str(tmp_path / "cygnet.db"), version="x")


def test_download_not_gzip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {asset_url("x"): b"plain bytes"})
    with pytest.raises(DownloadError, match="Could not install"):
        Storage(db_path=str(tmp_path / "cygnet.db"), version="x")


def test_download_old_schema_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old_asset: bytes
) -> None:
    FakeWeb(monkeypatch, {asset_url("2026.03.14"): old_asset})
    target = tmp_path / "cygnet.db"
    with pytest.raises(DatabaseError, match="schema 1"):
        Storage(db_path=str(target), version="2026.03.14")
    assert not target.exists()


def test_download_cannot_make_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")
    FakeWeb(monkeypatch, {})
    with pytest.raises(DownloadError, match="Could not create a directory"):
        Storage(db_path=str(blocker / "cygnet.db"), version="x")


def test_download_cleanup_tolerates_rmdir_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeWeb(monkeypatch, {})

    def refuse(self: Path) -> None:
        raise OSError("busy")

    monkeypatch.setattr(Path, "rmdir", refuse)
    with pytest.raises(DownloadError):
        Storage(db_path=str(tmp_path / "sub" / "cygnet.db"), version="x")


def test_download_progress_on_a_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    asset: bytes,
) -> None:
    FakeWeb(monkeypatch, {asset_url("x"): asset})
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    Storage(db_path=str(tmp_path / "cygnet.db"), version="x").close()
    assert "Cygnet database x: 100%" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# the versioned cache directory
# ---------------------------------------------------------------------------


def test_cache_empty_without_download(cache: Path) -> None:
    with pytest.raises(DatabaseNotFoundError, match="not found"):
        Storage(download=False)


def test_cache_empty_downloads_latest(
    cache: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes
) -> None:
    FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20"), asset_url("2026.12.20"): asset})
    with Storage() as store:
        assert store.path == cache / "2026.12.20" / "cygnet.db"
        assert store.release == "2026.12.20"


def test_cache_newest_local_without_download(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.05.12")
    put_release(cache, "2026.12.20")
    web = FakeWeb(monkeypatch, {})
    with Storage(download=False) as store:
        assert store.release == "2026.12.20"
    assert web.calls == []


def test_cache_up_to_date(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.12.20")
    web = FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20")})
    with Storage() as store:
        assert store.release == "2026.12.20"
    assert web.calls == [api_page(1)]


def test_cache_auto_upgrade(cache: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes) -> None:
    put_release(cache, "2026.05.12")
    FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20"), asset_url("2026.12.20"): asset})
    with Storage() as store:
        assert store.release == "2026.12.20"
        assert store.path == cache / "2026.12.20" / "cygnet.db"
    assert (cache / "2026.05.12" / "cygnet.db").exists()  # the old release is kept


def test_cache_auto_upgrade_offline(
    cache: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    put_release(cache, "2026.05.12")
    FakeWeb(monkeypatch, {api_page(1): urllib.error.URLError("offline")})
    with caplog.at_level(logging.WARNING, logger="cyg.storage"), Storage() as store:
        assert store.release == "2026.05.12"
    assert "Could not move to the newest Cygnet release" in caplog.text


def test_cache_auto_upgrade_to_unreadable_schema(
    cache: Path, monkeypatch: pytest.MonkeyPatch, old_asset: bytes
) -> None:
    put_release(cache, "2026.05.12")
    FakeWeb(
        monkeypatch, {api_page(1): releases_json("2027.01.01"), asset_url("2027.01.01"): old_asset}
    )
    with Storage() as store:
        assert store.release == "2026.05.12"
    assert not (cache / "2027.01.01").exists()


def test_cache_skips_unreadable_release(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.05.12")
    put_release(cache, "2027.01.01", schema_version=4)
    web = FakeWeb(monkeypatch, {api_page(1): releases_json("2027.01.01")})
    with Storage() as store:
        assert store.release == "2026.05.12"
    assert web.calls == [api_page(1)]  # the release directory exists: nothing downloaded


def test_cache_legacy_layout(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = make_db(cache / "cygnet.db")
    FakeWeb(monkeypatch, {})
    with Storage(download=False) as store:
        assert store.path == legacy
        assert store.release is None
    Path(str(legacy) + RELEASE_TAG_SUFFIX).write_text("\n")
    with Storage(download=False) as store:
        assert store.release is None
    Path(str(legacy) + RELEASE_TAG_SUFFIX).write_text("2026.01.01\n")
    with Storage(download=False) as store:
        assert store.release == "2026.01.01"


def test_cache_specific_version(cache: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes) -> None:
    put_release(cache, "2026.05.12")
    web = FakeWeb(monkeypatch, {asset_url("2026.12.20"): asset})
    with Storage(version="2026.05.12") as store:
        assert store.release == "2026.05.12"
    assert web.calls == []
    with Storage(version="2026.12.20") as store:
        assert store.path == cache / "2026.12.20" / "cygnet.db"
    assert web.calls == [tag_url("2026.12.20"), asset_url("2026.12.20")]
    with pytest.raises(DatabaseNotFoundError):
        Storage(version="2025.01.01", download=False)


# ---------------------------------------------------------------------------
# upgrade()
# ---------------------------------------------------------------------------


def test_upgrade_same_release(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.12.20")
    web = FakeWeb(monkeypatch, {})
    with Storage(version="2026.12.20") as store:
        assert store.upgrade("2026.12.20") == "2026.12.20"
    assert web.calls == []


def test_upgrade_versioned_existing_directory(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.05.12")
    put_release(cache, "2026.12.20")
    web = FakeWeb(monkeypatch, {})
    with Storage(version="2026.05.12") as store:
        assert store.upgrade("2026.12.20") == "2026.12.20"
        assert store.path == cache / "2026.12.20" / "cygnet.db"
        assert store.execute("SELECT 1").fetchone()[0] == 1
    assert web.calls == []


def test_upgrade_versioned_unreadable_keeps_old(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put_release(cache, "2026.05.12")
    put_release(cache, "2027.01.01", schema_version=4)
    FakeWeb(monkeypatch, {})
    with Storage(version="2026.05.12") as store:
        with pytest.raises(DatabaseError, match="schema 4"):
            store.upgrade("2027.01.01")
        assert store.release == "2026.05.12"
        assert store.execute("SELECT 1").fetchone()[0] == 1


def test_upgrade_explicit_path_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes
) -> None:
    target = make_db(tmp_path / "cygnet.db")
    FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20"), asset_url("2026.12.20"): asset})
    with Storage(db_path=str(target)) as store:
        assert store.upgrade() == "2026.12.20"
        assert store.path == target
        assert store.release == "2026.12.20"
        assert store.execute("SELECT COUNT(*) FROM concepts").fetchone()[0] == 21


def test_upgrade_explicit_path_failure_keeps_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old_asset: bytes
) -> None:
    target = make_db(tmp_path / "cygnet.db")
    before = target.read_bytes()
    FakeWeb(monkeypatch, {asset_url("2026.03.14"): old_asset})
    with Storage(db_path=str(target)) as store:
        with pytest.raises(DatabaseError, match="schema 1"):
            store.upgrade("2026.03.14")
        assert store.release is None
        assert store.execute("SELECT 1").fetchone()[0] == 1
    assert target.read_bytes() == before


def test_cygnet_upgrade_resets_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes
) -> None:
    target = make_db(tmp_path / "cygnet.db")
    FakeWeb(monkeypatch, {asset_url("2026.12.20"): asset})
    with Cygnet(db_path=str(target)) as db:
        db.concepts(langs="en")
        db.relation_types()
        assert db._lang_codes is not None and db._rel_types is not None
        assert db.upgrade("2026.12.20") == "2026.12.20"
        assert db._lang_codes is None and db._rel_types is None
        assert db.release == "2026.12.20"
        assert len(db.relation_types()) == len(RELATION_TYPES)


def test_no_network_guard() -> None:
    open_url: Callable[..., object] = urllib.request.urlopen
    with pytest.raises(AssertionError, match="network access"):
        open_url("https://example.org")


# ---------------------------------------------------------------------------
# the automatic update check
# ---------------------------------------------------------------------------


def test_update_check_once_a_day(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.12.20")
    web = FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20")})
    Storage().close()
    assert web.calls == [api_page(1)]
    assert web.timeouts == [UPDATE_CHECK_TIMEOUT]
    assert (cache / UPDATE_CHECK_FILE).exists()
    Storage().close()  # checked less than a day ago
    assert web.calls == [api_page(1)]
    # a day later
    (cache / UPDATE_CHECK_FILE).write_text(f"{time.time() - UPDATE_CHECK_INTERVAL - 1}\n")
    Storage().close()
    assert web.calls == [api_page(1), api_page(1)]
    # a time in the future (the clock moved back) does not stop the checks
    (cache / UPDATE_CHECK_FILE).write_text(f"{time.time() + 3600}\n")
    Storage().close()
    assert len(web.calls) == 3


def test_update_check_offline_once_a_day(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.05.12")
    web = FakeWeb(monkeypatch, {api_page(1): TimeoutError("timed out")})
    with Storage() as store:
        assert store.release == "2026.05.12"
    with Storage() as store:
        assert store.release == "2026.05.12"
    assert web.calls == [api_page(1)]  # a failed check counts too


def test_update_check_unreadable_stamp(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.12.20")
    (cache / UPDATE_CHECK_FILE).write_text("yesterday\n")
    web = FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20")})
    Storage().close()
    assert web.calls == [api_page(1)]


def test_update_check_stamp_not_writable(
    cache: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    put_release(cache, "2026.12.20")
    (cache / UPDATE_CHECK_FILE).mkdir()  # cannot be written (nor read) as a file
    web = FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20")})
    with caplog.at_level(logging.INFO, logger="cyg.storage"), Storage() as store:
        assert store.release == "2026.12.20"
    assert web.calls == [api_page(1)]
    assert "Could not record the update check" in caplog.text


@pytest.mark.parametrize("value", ["1", "yes"])
def test_update_check_opt_out(cache: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    put_release(cache, "2026.05.12")
    monkeypatch.setenv(ENV_NO_UPDATE_CHECK, value)
    web = FakeWeb(monkeypatch, {})
    with Storage() as store:
        assert store.release == "2026.05.12"
    assert web.calls == []
    assert not (cache / UPDATE_CHECK_FILE).exists()


def test_update_check_opt_out_zero_checks(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_release(cache, "2026.12.20")
    monkeypatch.setenv(ENV_NO_UPDATE_CHECK, "0")
    web = FakeWeb(monkeypatch, {api_page(1): releases_json("2026.12.20")})
    Storage().close()
    assert web.calls == [api_page(1)]


def test_releases_incomplete_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWeb(monkeypatch, {api_page(1): http.client.IncompleteRead(b"[")})
    with pytest.raises(DownloadError, match="Could not fetch releases"):
        releases()


# ---------------------------------------------------------------------------
# the checksum of a download
# ---------------------------------------------------------------------------


def tag_json(tag: str, digest: object) -> bytes:
    return json.dumps(
        {
            "tag_name": tag,
            "assets": [{"name": "data.tar"}, {"name": "cygnet.db.gz", "digest": digest}],
        }
    ).encode()


def test_download_checksum_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes
) -> None:
    digest = "sha256:" + hashlib.sha256(asset).hexdigest().upper()
    FakeWeb(monkeypatch, {tag_url("x"): tag_json("x", digest), asset_url("x"): asset})
    with Storage(db_path=str(tmp_path / "cygnet.db"), version="x") as store:
        assert store.release == "x"


def test_download_checksum_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes
) -> None:
    target = make_db(tmp_path / "cygnet.db")
    before = target.read_bytes()
    FakeWeb(monkeypatch, {tag_url("x"): tag_json("x", "sha256:" + "0" * 64), asset_url("x"): asset})
    with Storage(db_path=str(target)) as store:
        with pytest.raises(DownloadError, match="corrupt: its SHA-256 is"):
            store.upgrade("x")
        assert store.release is None
    assert target.read_bytes() == before
    assert not list(tmp_path.glob("cyg-*"))


@pytest.mark.parametrize(
    "answer",
    [tag_json("x", "md5:abc"), tag_json("x", None), b'{"assets": null}', b"[]"],
    ids=["other-algorithm", "no-digest", "no-assets", "not-a-release"],
)
def test_download_without_a_checksum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asset: bytes, answer: bytes
) -> None:
    FakeWeb(monkeypatch, {tag_url("x"): answer, asset_url("x"): asset})
    with Storage(db_path=str(tmp_path / "cygnet.db"), version="x") as store:
        assert store.release == "x"


def test_download_checksum_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    asset: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    FakeWeb(monkeypatch, {asset_url("x"): asset})  # the API answers 404
    with caplog.at_level(logging.WARNING, logger="cyg.storage"):
        Storage(db_path=str(tmp_path / "cygnet.db"), version="x").close()
    assert "Cannot check the download against a digest" in caplog.text


# ---------------------------------------------------------------------------
# prune_cache()
# ---------------------------------------------------------------------------


def test_prune_cache(cache: Path) -> None:
    for tag in ("2026.01.01", "2026.05.12", "2026.12.20"):
        put_release(cache, tag)
    (cache / "incomplete").mkdir()  # no database: never touched
    assert prune_cache() == [cache / "2026.05.12", cache / "2026.01.01"]
    assert sorted(p.name for p in cache.iterdir()) == ["2026.12.20", "incomplete"]
    assert prune_cache() == []
    assert cyg.prune_cache is prune_cache


def test_prune_cache_keep(cache: Path) -> None:
    for tag in ("2026.01.01", "2026.05.12", "2026.12.20"):
        put_release(cache, tag)
    assert prune_cache(keep=2) == [cache / "2026.01.01"]
    with pytest.raises(ValueError, match="keep must be 0 or more"):
        prune_cache(keep=-1)


def test_prune_cache_keeps_the_release_in_use(cache: Path) -> None:
    put_release(cache, "2026.05.12")
    put_release(cache, "2027.01.01", schema_version=4)  # newer, but not readable by this cyg
    assert prune_cache(keep=1) == []  # keeps the newest and the one in use
    put_release(cache, "2026.01.01")
    assert prune_cache(keep=1) == [cache / "2026.01.01"]
    assert prune_cache(keep=0) == [cache / "2027.01.01"]  # the one in use stays
    assert (cache / "2026.05.12" / "cygnet.db").exists()


def test_prune_cache_empty(cache: Path) -> None:
    assert prune_cache() == []


def test_prune_cache_legacy_layout(cache: Path) -> None:
    legacy = make_db(cache / "cygnet.db")
    Path(str(legacy) + RELEASE_TAG_SUFFIX).write_text("2026.01.01\n")
    assert prune_cache(keep=0) == []  # the only one: in use
    put_release(cache, "2026.12.20")
    assert prune_cache() == [legacy]
    assert not legacy.exists() and not Path(str(legacy) + RELEASE_TAG_SUFFIX).exists()
    make_db(cache / "cygnet.db")  # without a tag file
    assert prune_cache() == [legacy]


def test_prune_cache_cannot_remove(
    cache: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    put_release(cache, "2026.05.12")
    put_release(cache, "2026.12.20")

    def refuse(path: object) -> None:
        raise OSError("in use")

    monkeypatch.setattr("cyg.storage.shutil.rmtree", refuse)
    with caplog.at_level(logging.WARNING, logger="cyg.storage"):
        assert prune_cache() == []
    assert "Could not remove" in caplog.text

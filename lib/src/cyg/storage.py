"""Persistent storage for the Cygnet database.

This module locates, downloads (on first use), validates and opens the
read-only SQLite database behind the rest of the package.

The database is resolved in this order:

1. the explicit ``db_path`` argument of :class:`Cygnet` / :class:`Storage`;
2. the ``CYG_DB`` environment variable;
3. a per-user, per-release cache directory, ``<cache>/cyg/<tag>/cygnet.db``
   (``~/.cache/cyg/..`` on Linux, ``~/Library/Caches/cyg/..`` on macOS,
   ``%LOCALAPPDATA%\\cyg\\..`` on Windows).

Releases
--------

The upstream ``omwn/cygnet`` repository publishes the database as the
release asset ``cygnet.db.gz``, tagged by date (``YYYY.MM.DD``).  The tag of
an installed release is recorded beside the database in a ``<database>.tag``
file, so :attr:`Storage.release` can report it.  :func:`releases`
lists the releases upstream, :meth:`Storage.upgrade` installs another one.
In the cache directory every release has its own directory, so several can
coexist.

When the cache directory is used and no release is named, opening checks for
a newer release, at most once a day (:data:`UPDATE_CHECK_INTERVAL`, recorded
in the cache directory) and with a short timeout
(:data:`UPDATE_CHECK_TIMEOUT`), and installs it; if that fails (no network,
or a release this version of ``cyg`` cannot read), the newest release
present locally is used.  Setting ``CYG_NO_UPDATE_CHECK=1`` turns the check
off.  A database given by path is never replaced except by an explicit
:meth:`Storage.upgrade`.  :func:`prune_cache` removes old releases from the
cache directory.

A download is checked before it replaces anything: against the SHA-256
digest GitHub gives for the asset, when there is one, then as a database of
schema :data:`SCHEMA_VERSION`.

Every database must have schema version :data:`SCHEMA_VERSION`
(``build_info.schema_version``); any other is refused with a
:class:`DatabaseError`.

Nothing touches the file system or the network at import time.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import http.client
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Union

LOGGER = logging.getLogger("cyg.storage")

#: The database schema this version of ``cyg`` reads (``build_info.schema_version``).
SCHEMA_VERSION = 3
#: Name of the directory (under the platform cache directory) that holds the database.
DATABASE_DIRECTORY_NAME = "cyg"
#: File name of the local SQLite database.
DATABASE_FILE_NAME = "cygnet.db"
#: Name of the release asset: the database, gzipped.
RELEASE_ASSET_NAME = DATABASE_FILE_NAME + ".gz"
#: Environment variable that can point at an alternative database file.
ENV_DATABASE_PATH = "CYG_DB"
#: Base URL of the GitHub releases API for the upstream Cygnet repository.
RELEASES_API = "https://api.github.com/repos/omwn/cygnet/releases"
#: Download URL template for a specific release asset.
RELEASE_DOWNLOAD_URL = "https://github.com/omwn/cygnet/releases/download/{version}/{name}"
#: Suffix appended to the database path for the release-tag sidecar file.
RELEASE_TAG_SUFFIX = ".tag"
#: User-Agent header sent to GitHub.
USER_AGENT = "cyg"
#: Environment variable that turns off the automatic check for a newer release.
ENV_NO_UPDATE_CHECK = "CYG_NO_UPDATE_CHECK"
#: Seconds to wait for downloads and GitHub API requests.
DOWNLOAD_TIMEOUT = 300
#: Seconds to wait for the GitHub API in the automatic check for a newer release.
UPDATE_CHECK_TIMEOUT = 5
#: Seconds between two automatic checks for a newer release (a day).
UPDATE_CHECK_INTERVAL = 24 * 60 * 60
#: File in the cache directory that records the time of the last check.
UPDATE_CHECK_FILE = "last-update-check"
#: Releases asked for per GitHub API page.
RELEASES_PER_PAGE = 100
#: SQLite file header magic bytes, used to validate downloaded databases.
SQLITE_HEADER = b"SQLite format 3\x00"

#: The tables a schema-3 database has.
EXPECTED_TABLES = frozenset(
    {
        "build_info",
        "concept_relations",
        "concepts",
        "example_annotations",
        "examples",
        "gloss_annotations",
        "glosses",
        "languages",
        "lexemes",
        "pronunciations",
        "relation_types",
        "resources",
        "sense_relations",
        "senses",
        "wordforms",
    }
)

_Params = Union[Iterable[Any], Mapping[str, Any]]


class DatabaseError(RuntimeError):
    """Base exception for all cyg storage failures."""


class DatabaseNotFoundError(DatabaseError):
    """The database file does not exist and could not be produced."""


class DownloadError(DatabaseError):
    """The database could not be downloaded or decompressed."""


# ---------------------------------------------------------------------------
# GitHub releases
# ---------------------------------------------------------------------------


def _fetch_json(url: str, *, timeout: int = DOWNLOAD_TIMEOUT) -> Any:
    """Fetch and decode a JSON payload from ``url``.

    Raises:
        DownloadError: If the request fails or does not return JSON.
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise DownloadError(f"Could not fetch releases from {url}: {exc}") from exc


def _iter_releases(*, timeout: int = DOWNLOAD_TIMEOUT) -> Iterator[str]:
    """Yield the tags of the published releases with a database, newest first.

    Drafts, pre-releases and releases without a ``cygnet.db.gz`` asset (such
    as the translated-glosses release) are skipped.
    """
    page = 1
    while True:
        data = _fetch_json(
            f"{RELEASES_API}?per_page={RELEASES_PER_PAGE}&page={page}", timeout=timeout
        )
        if not isinstance(data, list):
            raise DownloadError(f"Unexpected answer from {RELEASES_API}")
        for release in data:
            if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                continue
            assets = {a.get("name") for a in release.get("assets") or [] if isinstance(a, dict)}
            if release.get("tag_name") and RELEASE_ASSET_NAME in assets:
                yield str(release["tag_name"])
        if len(data) < RELEASES_PER_PAGE:
            return
        page += 1


def _asset_digest(version: str, *, timeout: int) -> str | None:
    """The SHA-256 digest (hex) GitHub gives for the database asset of
    release ``version``, or ``None`` if it gives none or cannot be asked."""
    try:
        data = _fetch_json(f"{RELEASES_API}/tags/{version}", timeout=timeout)
    except DownloadError as exc:
        LOGGER.warning("Cannot check the download against a digest: %s", exc)
        return None
    assets = data.get("assets") if isinstance(data, dict) else None
    for asset in assets or []:
        if isinstance(asset, dict) and asset.get("name") == RELEASE_ASSET_NAME:
            digest = asset.get("digest")
            if isinstance(digest, str) and digest.startswith("sha256:"):
                return digest[len("sha256:") :].lower()
    return None


def releases(*, timeout: int = DOWNLOAD_TIMEOUT) -> list[str]:
    """Return the tags of the Cygnet releases available upstream, newest first.

    Only releases that carry the database (``cygnet.db.gz``) are listed.
    Releases of another schema version are listed too, but cannot be
    opened by this version of ``cyg``.

    Args:
        timeout: Seconds to wait for each GitHub API request.

    Returns:
        The release tags, e.g. ``["2026.12.20", "2026.05.12", ...]``.

    Raises:
        DownloadError: If the releases cannot be listed.
    """
    return list(_iter_releases(timeout=timeout))


def latest_release(*, timeout: int = DOWNLOAD_TIMEOUT) -> str:
    """Return the tag of the newest upstream release with a database.

    Raises:
        DownloadError: If there is none, or the releases cannot be listed.
    """
    for tag in _iter_releases(timeout=timeout):
        return tag
    raise DownloadError(f"No release with {RELEASE_ASSET_NAME} found at {RELEASES_API}")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def check_database(path: Path) -> None:
    """Check that ``path`` is a Cygnet database of schema version :data:`SCHEMA_VERSION`.

    Raises:
        DatabaseNotFoundError: If the file does not exist.
        DatabaseError: If it is not an SQLite database, not a Cygnet
            database, or has another schema version.
    """
    if not path.exists():
        raise DatabaseNotFoundError(f"The Cygnet database was not found at {path}")
    try:
        with path.open("rb") as fh:
            header = fh.read(len(SQLITE_HEADER))
    except OSError as exc:
        raise DatabaseError(f"Could not read {path}: {exc}") from exc
    if header != SQLITE_HEADER:
        raise DatabaseError(f"{path} is not a valid SQLite database")

    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            version: object = None
            if "build_info" in tables:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(build_info)")}
                if "schema_version" in columns:
                    row = conn.execute("SELECT schema_version FROM build_info LIMIT 1").fetchone()
                    version = row[0] if row else None
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise DatabaseError(f"Could not open {path}: {exc}") from exc

    if version != SCHEMA_VERSION:
        found = "no schema version (an older Cygnet)" if version is None else f"schema {version}"
        raise DatabaseError(
            f"{path} has {found}, but this version of cyg reads Cygnet schema "
            f"{SCHEMA_VERSION} only.  Use a Cygnet release with schema "
            f"{SCHEMA_VERSION}, or a version of cyg that reads this one."
        )
    missing = sorted(EXPECTED_TABLES - tables)
    if missing:
        raise DatabaseError(
            f"{path} is not a Cygnet database; missing tables: {', '.join(missing)}"
        )


# ---------------------------------------------------------------------------
# The cache directory
# ---------------------------------------------------------------------------


def prune_cache(keep: int = 1) -> list[Path]:
    """Remove old releases from the cache directory.

    The ``keep`` newest release directories are kept, and so is the newest
    release this version of ``cyg`` can read (the one :class:`Cygnet`
    opens), whatever ``keep`` is.  A database given by path or ``CYG_DB``
    is never touched.  A release that cannot be removed (a file open on
    Windows) is left, with a warning.

    Args:
        keep: How many of the newest releases to keep.

    Returns:
        The paths removed: release directories, and the database (with its
        tag file) of the layout before 0.0.1b1.

    Raises:
        ValueError: If ``keep`` is negative.
    """
    if keep < 0:
        raise ValueError(f"keep must be 0 or more, not {keep}")
    cache = Storage._cache_dir()
    directories = sorted(
        (p.parent for p in cache.glob(f"*/{DATABASE_FILE_NAME}")),
        key=lambda p: p.name,
        reverse=True,
    )
    legacy = cache / DATABASE_FILE_NAME
    entries = [*directories, legacy] if legacy.exists() else directories
    used = Storage._newest_local()
    kept = set(entries[:keep])
    if used is not None:
        kept.add(used[0] if used[0] == legacy else used[0].parent)
    removed = []
    for entry in entries:
        if entry in kept:
            continue
        try:
            if entry == legacy:
                entry.unlink()
                Storage._tag_path_for(entry).unlink(missing_ok=True)
            else:
                shutil.rmtree(entry)
        except OSError as exc:
            LOGGER.warning("Could not remove %s: %s", entry, exc)
            continue
        removed.append(entry)
    return removed


def _update_check_due(stamp: Path) -> bool:
    """Whether the automatic check for a newer release is due: not turned
    off, and not made in the last :data:`UPDATE_CHECK_INTERVAL` seconds."""
    if os.environ.get(ENV_NO_UPDATE_CHECK, "") not in ("", "0"):
        return False
    try:
        last = float(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not 0 <= time.time() - last < UPDATE_CHECK_INTERVAL


def _record_update_check(stamp: Path) -> None:
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f"{time.time()}\n", encoding="utf-8")
    except OSError as exc:
        LOGGER.info("Could not record the update check in %s: %s", stamp, exc)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class Storage:
    """Owns a local Cygnet database file and its read-only connection.

    Args:
        db_path: Explicit path to a ``cygnet.db`` file.  When ``None`` the path
            comes from the ``CYG_DB`` environment variable or the versioned
            cache directory.
        download: When ``True`` (the default) a missing database is
            downloaded, and in the cache directory a newer release is looked
            for (at most once a day, unless ``CYG_NO_UPDATE_CHECK`` is set).
            When ``False`` nothing is downloaded and a missing database
            raises :class:`DatabaseNotFoundError`.
        version: The release tag (e.g. ``"2026.12.20"``) to use or download.
            When ``None``, the newest release (in the cache directory), or
            whatever release is at ``db_path``.

    Raises:
        DatabaseError: If the database is missing, invalid, or of another
            schema version.
        DownloadError: If a needed download fails.
    """

    _conn: sqlite3.Connection | None = None

    def __init__(
        self,
        db_path: str | None = None,
        *,
        download: bool = True,
        version: str | None = None,
    ) -> None:
        explicit = db_path is not None or bool(os.environ.get(ENV_DATABASE_PATH))
        self._versioned = not explicit
        self._version = version
        if not explicit and version is None:
            local = self._newest_local()
            if local is not None:
                self._path, self._version = local
                if download:
                    self._try_auto_upgrade()
                self._pass_validation()
                return
            self._path = self._cache_dir()
        elif explicit:
            self._path = self._resolve_path(db_path)
        else:
            self._path = self._versioned_path(str(version))

        if self._path.is_file():
            if self._version is None:
                self._version = self._read_tag(self._path)
            self._pass_validation()
            return
        if not download:
            raise DatabaseNotFoundError(
                f"The Cygnet database was not found at {self._path}. "
                f"Set the {ENV_DATABASE_PATH} environment variable or pass db_path."
            )
        tag = self._version if self._version is not None else latest_release()
        if not explicit:
            self._path = self._versioned_path(tag)
        self._install_release(self._path, tag, timeout=DOWNLOAD_TIMEOUT)
        self._version = tag
        self._pass_validation()

    # ------------------------------------------------------------------
    # paths
    # ------------------------------------------------------------------

    @classmethod
    def _resolve_path(cls, db_path: str | None) -> Path:
        if db_path is not None:
            return Path(db_path).expanduser()
        env_path = os.environ.get(ENV_DATABASE_PATH)
        if env_path:
            return Path(env_path).expanduser()
        return cls._cache_dir() / DATABASE_FILE_NAME

    @classmethod
    def _cache_dir(cls) -> Path:
        return cls._cache_root() / DATABASE_DIRECTORY_NAME

    @classmethod
    def _versioned_path(cls, version: str) -> Path:
        return cls._cache_dir() / version / DATABASE_FILE_NAME

    @staticmethod
    def _cache_root() -> Path:
        if sys.platform == "win32":
            base = os.environ.get("LOCALAPPDATA") or str(Path.home())
            return Path(base)
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Caches"
        return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")

    @classmethod
    def _newest_local(cls) -> tuple[Path, str | None] | None:
        """The newest readable release in the cache directory, if any.

        A release this version of ``cyg`` cannot read (another schema) is
        passed over.  A database directly in the cache directory (the layout
        of cyg before 0.0.1b1) is used last.
        """
        candidates = sorted(
            cls._cache_dir().glob(f"*/{DATABASE_FILE_NAME}"),
            key=lambda p: p.parent.name,
            reverse=True,
        )
        legacy = cls._cache_dir() / DATABASE_FILE_NAME
        for path in [*candidates, legacy]:
            try:
                check_database(path)
            except DatabaseError:
                continue
            return path, (path.parent.name if path != legacy else cls._read_tag(path))
        return None

    @staticmethod
    def _tag_path_for(db: Path) -> Path:
        """Return the path of the release-tag sidecar beside ``db``."""
        return Path(str(db) + RELEASE_TAG_SUFFIX)

    @classmethod
    def _read_tag(cls, db: Path) -> str | None:
        tag_path = cls._tag_path_for(db)
        if not tag_path.exists():
            return None
        return tag_path.read_text(encoding="utf-8").strip() or None

    @classmethod
    def _write_tag(cls, db: Path, version: str) -> None:
        """Record the release tag that produced the database at ``db``."""
        cls._tag_path_for(db).write_text(version + "\n", encoding="utf-8")

    # ------------------------------------------------------------------
    # connection
    # ------------------------------------------------------------------

    def _connect(self) -> None:
        uri = self._path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        self._conn = conn

    def _pass_validation(self) -> None:
        """Validate the current database and (re)open its read-only connection."""
        check_database(self._path)
        self._connect()

    def execute(self, sql: str, params: _Params = ()) -> sqlite3.Cursor:
        """Execute ``sql`` with ``params`` (a sequence, or a mapping for named
        parameters) against the read-only connection.

        Raises:
            DatabaseError: If the connection is closed.
        """
        conn = self._conn
        if conn is None:
            raise DatabaseError("The Cygnet database connection is closed")
        return conn.execute(sql, params if isinstance(params, Mapping) else tuple(params))

    def close(self) -> None:
        """Close the underlying SQLite connection, if open."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> Storage:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._path)!r})"

    @property
    def path(self) -> Path:
        """The resolved path of the local database file."""
        return self._path

    # ------------------------------------------------------------------
    # releases
    # ------------------------------------------------------------------

    @property
    def release(self) -> str | None:
        """The release tag of the open database, or ``None`` if unknown
        (a database built locally, say)."""
        return self._version

    def _try_auto_upgrade(self) -> None:
        """Move to the newest upstream release, keeping the local one on
        failure.  Done at most once a day, with a short timeout, and not at
        all if ``CYG_NO_UPDATE_CHECK`` is set."""
        stamp = self._cache_dir() / UPDATE_CHECK_FILE
        if not _update_check_due(stamp):
            return
        _record_update_check(stamp)
        try:
            tag = latest_release(timeout=UPDATE_CHECK_TIMEOUT)
            if tag != self._version:
                LOGGER.warning("Installing Cygnet release %s (was %s)", tag, self._version)
                self.upgrade(tag)
        except DatabaseError as exc:
            LOGGER.warning("Could not move to the newest Cygnet release: %s", exc)

    def upgrade(self, version: str | None = None, *, timeout: int = DOWNLOAD_TIMEOUT) -> str:
        """Install the newest upstream release (or ``version``) and reopen.

        In the cache directory the release gets a directory of its own,
        beside the others.  A database given by path is replaced in place,
        once the new one has been downloaded and checked.

        Args:
            version: Release tag to install.  When ``None`` the latest release.
            timeout: Seconds to wait for the download.

        Returns:
            The installed release tag.

        Raises:
            DownloadError: If the release cannot be downloaded.
            DatabaseError: If it is not a database this version of cyg reads;
                the database open before stays open.
        """
        tag = latest_release(timeout=timeout) if version is None else version
        if tag == self._version:
            LOGGER.info("Already at release %s", tag)
            return tag
        if self._versioned:
            target = self._versioned_path(tag)
            if not target.exists():
                self._install_release(target, tag, timeout=timeout)
            check_database(target)  # an existing release directory may hold another schema
            self.close()
            self._path, self._version = target, tag
            self._connect()
            return tag
        self.close()  # Windows cannot replace an open file
        try:
            self._install_release(self._path, tag, timeout=timeout)
            self._version = tag
        finally:
            self._connect()
        return tag

    # ------------------------------------------------------------------
    # download / install
    # ------------------------------------------------------------------

    def _install_release(self, target: Path, version: str, *, timeout: int) -> None:
        """Download release ``version`` to ``target``, checking it (against
        GitHub's digest, if any, and as a database) before it replaces
        anything."""
        created = not target.parent.exists()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp_dir = Path(tempfile.mkdtemp(prefix="cyg-", dir=str(target.parent)))
        except OSError as exc:
            raise DownloadError(f"Could not create a directory in {target.parent}: {exc}") from exc
        temp_gz = temp_dir / RELEASE_ASSET_NAME
        temp_db = temp_dir / DATABASE_FILE_NAME
        try:
            expected = _asset_digest(version, timeout=timeout)
            digest = self._stream_download(temp_gz, version, timeout=timeout)
            if expected is not None and digest != expected:
                raise DownloadError(
                    f"The download of release {version} is corrupt: its SHA-256 is "
                    f"{digest}, the release's {expected}"
                )
            self._decompress(temp_gz, temp_db)
            check_database(temp_db)
            os.replace(temp_db, target)
            self._write_tag(target, version)
            LOGGER.info("Cygnet database %s stored at %s", version, target)
        except (OSError, EOFError) as exc:
            raise DownloadError(f"Could not install the Cygnet database: {exc}") from exc
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
            if created and not target.exists():
                with contextlib.suppress(OSError):
                    target.parent.rmdir()  # an empty release directory

    @staticmethod
    def _stream_download(target: Path, version: str, *, timeout: int) -> str:
        """Download the release asset to ``target``; return its SHA-256 (hex)."""
        url = RELEASE_DOWNLOAD_URL.format(version=version, name=RELEASE_ASSET_NAME)
        sha256 = hashlib.sha256()
        LOGGER.info("Downloading Cygnet database %s from %s", version, url)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                total = int(response.headers.get("Content-Length", 0) or 0)
                show_progress = total > 0 and sys.stderr.isatty()
                done = 0
                with target.open("wb") as out:
                    while chunk := response.read(1024 * 256):
                        out.write(chunk)
                        sha256.update(chunk)
                        done += len(chunk)
                        if show_progress:
                            print(
                                f"\rCygnet database {version}: {done * 100 // total:3d}% "
                                f"({done / 1048576:.1f} MiB)",
                                end="",
                                file=sys.stderr,
                                flush=True,
                            )
                if show_progress:
                    print(file=sys.stderr)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise DownloadError(f"Could not download the Cygnet database: {exc}") from exc
        return sha256.hexdigest()

    @staticmethod
    def _decompress(source: Path, target: Path) -> None:
        with gzip.open(source, "rb") as gz:
            header = gz.read(len(SQLITE_HEADER))
        if header != SQLITE_HEADER:
            raise DownloadError("The downloaded archive is not a valid Cygnet database")
        with gzip.open(source, "rb") as gz, target.open("wb") as out:
            shutil.copyfileobj(gz, out)

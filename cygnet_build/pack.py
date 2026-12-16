"""Packs: many small records in a few files, read one group at a time.

The web UI reads a concept (or a search key) without downloading the data
it sits in.  A pack makes that possible on a plain static host:

* A **record** is one line, ``<key as JSON>\\t<value as JSON>\\n``.
* A **group** is a run of consecutive records, compressed as one gzip
  member.  The page fetches a group with one HTTP ``Range`` request.
* A **part** is a file of whole groups, ``<name>-<version>-<NN>.gz``.  The
  parts in order are an ordinary multi-member gzip file: ``zcat`` on them
  gives every record.  The build version is in the name, so the files of
  two builds can never be mixed up.
* The **index**, ``<name>-<version>.idx.json``, holds the first key of each
  group and where each group starts::

      {"format": 1, "version": "...", "keyType": "int" | "str",
       "records": N,
       "first":   [key of group 0, key of group 1, ...],
       "offsets": [0, end of group 0, end of group 1, ...],
       "parts":   [{"file": "...-01.gz", "start": 0, "bytes": ...}, ...]}

  ``offsets`` counts bytes through the parts laid end to end, so group
  ``g`` is ``[offsets[g], offsets[g + 1])``; it lies wholly in the part
  whose ``start`` is the largest one not above ``offsets[g]``.

Keys must be added in increasing order: integers numerically, strings by
code point (what ``web/index.html`` calls ``codePointCompare``).
"""

import gzip
import json
import os
import re
import struct
import zlib
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

FORMAT = 1
TEMP = '.tmp'  # suffix of a file still being written
GZIP_HEADER = b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff'  # no name, mtime 0, OS unknown


@dataclass(frozen=True)
class PackLayout:
    """How records are grouped and files are cut.

    Attributes:
        max_records: Most records in a group.
        max_raw: A group is closed before it would pass this many
            uncompressed bytes (one longer record still gets its own group).
        part_bytes: A part is closed before it would pass this many bytes.
            A host's CDN may fetch a whole file to answer the first request
            for any part of it, and the page falls back to reading a whole
            part where something between it and the host ignores Range
            requests, so parts are kept small (about 4 MB).
        level: zlib compression level.
    """
    max_records: int = 16
    max_raw: int = 48_000
    part_bytes: int = 4_000_000
    level: int = 9


def gzip_member(data: bytes, level: int = 9) -> bytes:
    """Compress bytes as one gzip member with a fixed header.

    Args:
        data: The bytes to compress.
        level: zlib compression level.

    Returns:
        A complete gzip member.  The same input gives the same bytes for a
        given zlib, as the header carries no time or file name.
    """
    deflater = zlib.compressobj(level, zlib.DEFLATED, -zlib.MAX_WBITS)
    body = deflater.compress(data) + deflater.flush()
    return GZIP_HEADER + body + struct.pack('<II', zlib.crc32(data), len(data) & 0xFFFFFFFF)


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class PackWriter:
    """Write one pack: its parts and its index."""

    def __init__(self, out_dir: Path, name: str, version: str,
                 layout: PackLayout | None = None) -> None:
        """Start a pack.

        Args:
            out_dir: Directory the parts and the index are written to.
            name: The pack's name, e.g. ``concepts``.
            version: The build version, which goes into every file name; it
                must not contain a hyphen.
            layout: Group and part sizes; the defaults if ``None``.
        """
        self.out_dir = out_dir
        self.name = name
        self.version = version
        self.layout = layout or PackLayout()
        out_dir.mkdir(parents=True, exist_ok=True)
        self._lines: list[bytes] = []
        self._raw = 0
        self._group_key: int | str | None = None
        self._last_key: int | str | None = None
        self._first: list[int | str] = []
        self._offsets: list[int] = [0]
        self._parts: list[dict] = []
        self._part = None
        self._records = 0

    def add(self, key: int | str, value: object) -> None:
        """Add a record.

        Args:
            key: The record's key; larger than every key added before it.
            value: Anything ``json`` can write.

        Raises:
            TypeError: If the key is not an int or a str, or is of another
                type than the keys before it.
            ValueError: If the key is not larger than the last one.
        """
        last = self._last_key
        if isinstance(key, bool) or not isinstance(key, (int, str)):
            raise TypeError(f'{self.name}: a key is an int or a str, not {key!r}')
        if last is not None and type(key) is not type(last):
            raise TypeError(f'{self.name}: key {key!r} is not of the type of {last!r}')
        if last is not None and key <= last:
            raise ValueError(f'{self.name}: key {key!r} does not follow {last!r}')
        line = f'{_dumps(key)}\t{_dumps(value)}\n'.encode()
        if self._lines and (len(self._lines) >= self.layout.max_records
                            or self._raw + len(line) > self.layout.max_raw):
            self._flush()
        if not self._lines:
            self._group_key = key
        self._lines.append(line)
        self._raw += len(line)
        self._last_key = key
        self._records += 1

    def _flush(self) -> None:
        member = gzip_member(b''.join(self._lines), self.layout.level)
        part = self._parts[-1] if self._parts else None
        if part is None or part['bytes'] + len(member) > self.layout.part_bytes:
            if self._part:
                self._part.close()
            file = f'{self.name}-{self.version}-{len(self._parts) + 1:02d}.gz'
            part = {'file': file, 'start': self._offsets[-1], 'bytes': 0}
            self._parts.append(part)
            self._part = open(self.out_dir / (file + TEMP), 'wb')  # noqa: SIM115 (closed in close())
        self._part.write(member)
        part['bytes'] += len(member)
        self._first.append(self._group_key)
        self._offsets.append(self._offsets[-1] + len(member))
        self._lines = []
        self._raw = 0

    def close(self) -> dict:
        """Finish the pack: write the last group and the index.

        Until now the files have temporary names, so a build that stops
        part-way leaves the directory's finished pack as it was.  They are
        renamed here, the index last.  Files of the same pack from other
        builds, and any left by a build that stopped, are then removed.

        Returns:
            What the build manifest records for the pack: ``index`` (the
            index's file name), ``files`` (the parts), ``bytes`` (their
            total size) and ``records``.
        """
        if self._lines:
            self._flush()
        if self._part:
            self._part.close()
        key_type = 'str' if isinstance(self._last_key, str) else 'int'
        index_name = f'{self.name}-{self.version}.idx.json'
        index = {'format': FORMAT, 'version': self.version, 'keyType': key_type,
                 'records': self._records, 'first': self._first,
                 'offsets': self._offsets, 'parts': self._parts}
        (self.out_dir / (index_name + TEMP)).write_text(_dumps(index), encoding='utf-8')
        keep = {index_name, *(p['file'] for p in self._parts)}
        for file in sorted(keep, key=lambda f: f == index_name):
            os.replace(self.out_dir / (file + TEMP), self.out_dir / file)
        ours = re.compile(rf'{re.escape(self.name)}-[^-]+(-\d+\.gz|\.idx\.json)({re.escape(TEMP)})?')
        for old in self.out_dir.iterdir():
            if ours.fullmatch(old.name) and old.name not in keep:
                old.unlink()
        return {'index': index_name, 'files': [p['file'] for p in self._parts],
                'bytes': self._offsets[-1], 'records': self._records}


def load_index(out_dir: Path, name: str, version: str) -> dict:
    """Read a pack's index.

    Args:
        out_dir: Directory the pack is in.
        name: The pack's name.
        version: The build version.

    Returns:
        The index, as described in this module's docstring.
    """
    return json.loads((out_dir / f'{name}-{version}.idx.json').read_text(encoding='utf-8'))


def _records(data: bytes) -> Iterator[tuple[int | str, object]]:
    for line in data.decode().splitlines():
        key, _, value = line.partition('\t')
        yield json.loads(key), json.loads(value)


def read_pack(out_dir: Path, index: dict) -> Iterator[tuple[int | str, object]]:
    """Yield every record of a pack, in order.

    Reads the parts with the standard ``gzip`` module, as ``zcat`` would.

    Args:
        out_dir: Directory the pack is in.
        index: The pack's index.

    Yields:
        ``(key, value)`` pairs.
    """
    for part in index['parts']:
        with gzip.open(out_dir / part['file'], 'rb') as f:
            yield from _records(f.read())


def read_group(out_dir: Path, index: dict, group: int) -> dict[int | str, object]:
    """Read one group the way the page does: one byte range, one member.

    Args:
        out_dir: Directory the pack is in.
        index: The pack's index.
        group: The group's number.

    Returns:
        The group's records, by key.
    """
    start, end = index['offsets'][group], index['offsets'][group + 1]
    part = max((p for p in index['parts'] if p['start'] <= start), key=lambda p: p['start'])
    with open(out_dir / part['file'], 'rb') as f:
        f.seek(start - part['start'])
        member = f.read(end - start)
    return dict(_records(zlib.decompress(member, zlib.MAX_WBITS | 16)))


def pack_get(out_dir: Path, index: dict, key: int | str) -> object | None:
    """Look up one record.

    Args:
        out_dir: Directory the pack is in.
        index: The pack's index.
        key: The record's key.

    Returns:
        The record's value, or ``None`` if the pack has no such key.
    """
    group = bisect_right(index['first'], key) - 1
    if group < 0:
        return None
    return read_group(out_dir, index, group).get(key)

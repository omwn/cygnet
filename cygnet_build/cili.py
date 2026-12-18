"""The Collaborative Interlingual Index as the pipeline needs it: which ILIs
exist, the part of speech of each, and the rows of the ``cili.tsv`` release
file -- status, origin in PWN 3.0 and definition -- which Step 1 writes as
``bin/cyg/cili.cyg`` for the merge (write_cili_cyg())."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.lmf import collapse_whitespace, pos_label
from cygnet_build.multilex import ili_or_none

# The .cyg file of CILI, in bin/cyg.
CILI_CYG_NAME = 'cili.cyg'

# CILI as a resource.  Its language is "mul": it is an interlingual index,
# though its glosses are English.
CILI_HEADER = cyg.Header(
    id='cili',
    label='Collaborative Interlingual Index (CILI)',
    version='1.0',
    language='mul',
    licence='CC BY 4.0',
    licence_url='https://creativecommons.org/licenses/by/4.0/',
    url='https://github.com/globalwordnet/cili',
    citation=(
        'Francis Bond, Piek Vossen, John McCrae, and Christiane Fellbaum. 2016. '
        'CILI: the Collaborative Interlingual Index. '
        'In *Proceedings of the 8th Global WordNet Conference (GWC)*, '
        'pages 50\u201357, Bucharest, Romania. Global Wordnet Association. '
        'DOI: 10.18653/v1/2016.gwc-1.9'
    ),
)


@dataclass(frozen=True)
class CiliRow:
    """One ILI of the ``cili.tsv`` release (bin/cili.tsv)."""

    ili: str
    status: str
    superseded_by: str
    origin_resource: str  # 'pwn': the wordnet the ILI was made from
    origin_version: str   # '3.0'
    original_id: str      # its synset there, e.g. '00001740-a'
    pos: str           # POS label, from the id's trailing letter
    definition: str


def parse_origin(origin: str) -> tuple[str, str, str, str]:
    """Split an origin such as 'pwn-3.0:00001740-a'.

    Args:
        origin: The origin column of cili.tsv.

    Returns:
        (resource, version, original id, POS label).

    Raises:
        ValueError: If the origin is not of that form.
    """
    try:
        code, original_id = origin.strip().split(':')
        resource, version = code.split('-')
    except ValueError as exc:
        raise ValueError(f'unexpected CILI origin {origin!r}') from exc
    return resource, version, original_id, pos_label(original_id[-1].lower())


def read_cili_tsv(path: Path) -> Iterator[CiliRow]:
    """The rows of cili.tsv (columns ili_id, status, superseded_by, origin,
    definition), definitions with their whitespace collapsed.

    Args:
        path: The TSV file.

    Yields:
        One CiliRow per line.
    """
    with open(path, encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f, delimiter='\t'):
            resource, version, original_id, pos = parse_origin(row['origin'])
            yield CiliRow(row['ili_id'], row.get('status', ''), row.get('superseded_by', ''),
                          resource, version, original_id, pos,
                          collapse_whitespace(row.get('definition')))


class CiliIndex:
    """ILI id ('i123') -> part-of-speech label ('NOUN'), or None when unknown,
    read from the cili.tsv release file."""

    def __init__(self, pos_by_ili: dict[str, str | None]) -> None:
        self._pos = pos_by_ili

    @classmethod
    def from_tsv(cls, path: Path) -> CiliIndex:
        """Load the index from the cili.tsv release file.

        Args:
            path: bin/cili.tsv.

        Returns:
            The index.
        """
        return cls({row.ili: row.pos for row in read_cili_tsv(path)})

    def __contains__(self, ili: str) -> bool:
        return ili in self._pos

    def __len__(self) -> int:
        return len(self._pos)

    def pos(self, ili: str) -> str | None:
        """The part of speech recorded for *ili*, or None."""
        return self._pos.get(ili)


def write_cili_cyg(
    tsv_path: Path, out: Path, annotations: dict[str, list] | None = None,
) -> dict[str, int]:
    """Write CILI as a .cyg file: one concept per ILI (``cili.<ili>``), of
    the class its PWN 3.0 synset's part of speech gives, and its English
    gloss, both attributed to CILI, with the PWN 3.0 synset id the CILI
    release gives (its origin) as their original id.

    Args:
        tsv_path: bin/cili.tsv.
        out: Where to write it (bin/cyg/cili.cyg).
        annotations: {ili: [[start, end, sense id], ...]}: senses that
            words of the glosses are tagged with, by their original ids
            in another file (resolved by the merge).  A span outside the
            gloss is left out.  The build writes none: the sense-tagged
            glosses are the GlossTag layer's (cygnet_build.glosstag).

    Returns:
        Counts: 'concepts', 'glosses', 'annotations' written and
        'annotations dropped'.

    Raises:
        ValueError: If a PWN synset id ends in a letter with no class.
    """
    annotations = annotations or {}
    counts = {'concepts': 0, 'glosses': 0, 'annotations': 0, 'annotations dropped': 0}
    with cyg.CygWriter(out, CILI_HEADER) as writer:
        for row in read_cili_tsv(tsv_path):
            if ili_or_none(row.ili) is None:
                counts.setdefault('rows without an ILI', 0)
                counts['rows without an ILI'] += 1
                continue
            letter = row.original_id[-1:].lower()
            if letter not in cyg.CLASS_OF_POS:
                raise ValueError(f'{row.ili}: no class for {row.original_id!r}')
            cid = f'cili.{row.ili}'
            prov = [cyg.Provenance(CILI_HEADER.id, CILI_HEADER.version, row.original_id)]
            writer.write(cyg.Concept(cid, cyg.CLASS_OF_POS[letter], row.ili, provenance=prov))
            counts['concepts'] += 1
            if not row.definition:
                continue
            spans = []
            for start, end, sense in sorted(annotations.get(row.ili, ())):
                if 0 <= start < end <= len(row.definition) and (
                        not spans or start >= spans[-1][1]):
                    spans.append((start, end, sense))
                else:
                    counts['annotations dropped'] += 1
            writer.write(cyg.Gloss(cid, 'en', row.definition, spans, provenance=prov))
            counts['glosses'] += 1
            counts['annotations'] += len(spans)
    return counts

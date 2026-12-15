"""The machine-translated glosses (Step 4): which glosses need translating,
and ``mtg.cyg``, the .cyg file of their English translations the merge
reads.

The concept a gloss belongs to is named the way the merge names it
(:func:`cygnet_build.merge.concept_of`), so the translations land on the
same concepts.  The translations are published as ``mtg.cyg``; ``mtg.tsv``
(columns concept, language, translated_from, definition), the format of
earlier releases, can be converted with ``python -m cygnet_build.mtg``.
"""

from __future__ import annotations

import argparse
import csv
from collections.abc import Iterable
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.lmf import collapse_whitespace
from cygnet_build.merge import concept_of, is_english, shared_concept_ids
from cygnet_build.presynth import read_manifest

MTG_TSV_COLUMNS = ('concept', 'language', 'translated_from', 'definition')
MTG_TSV_NAME = 'mtg.tsv'
MTG_CYG_NAME = 'mtg.cyg'
MTG_HEADER = cyg.Header(id='mtg', label='Machine-translated glosses', version='1.0',
                        language='en')
MTG_PROVENANCE = [cyg.Provenance('mtg', '1.0')]


def _sources(cyg_dir: Path) -> list[Path]:
    """The .cyg files of the wordnets in a .cyg directory: those its
    manifest lists (all of them if it has none), without CILI's and the
    translations' own."""
    files = sorted(f for f in cyg_dir.iterdir() if f.is_file() and cyg.is_cyg(f))
    manifest = read_manifest(cyg_dir)
    if manifest is not None:
        files = [f for f in files if f.name in set(manifest)]
    return [f for f in files if f.name not in ('cili.cyg', MTG_CYG_NAME)]


def glosses_to_translate(cyg_dir: Path) -> list[dict]:
    """The non-English glosses of non-CILI concepts in the .cyg files, as
    {'definition', 'definiendum_id', 'language'} records.

    Args:
        cyg_dir: bin/cyg.

    Returns:
        The records, in file order.
    """
    files = _sources(cyg_dir)
    shared = shared_concept_ids(files)
    glosses: list[dict] = []
    for path in files:
        remap: dict[str, str] = {}
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Concept):
                cid = concept_of(rec, shared)
                if cid != rec.id:
                    remap[rec.id] = cid
            elif isinstance(rec, cyg.Gloss):
                cid = remap.get(rec.definiendum, rec.definiendum)
                text = collapse_whitespace(rec.text)
                if (not cid.startswith('cili.') and not is_english(rec.language)
                        and not rec.translated_from and text):
                    glosses.append({'definition': text, 'definiendum_id': cid,
                                    'language': rec.language})
            elif not isinstance(rec, (cyg.Lexeme, cyg.Sense)):
                break
    return glosses


def write_mtg_cyg(translations: Iterable[dict], path: Path) -> int:
    """Write the translated glosses as the merge reads them: English
    glosses with ``translated_from``, attributed to the 'mtg' resource.

    Args:
        translations: Records with 'definiendum_id', 'source_language' and
            'translated_definition' (the translated_glosses.jsonl format).
        path: The .cyg file to write (bin/cyg/mtg.cyg).

    Returns:
        The number of glosses written.
    """
    n = 0
    with cyg.CygWriter(path, MTG_HEADER) as out:
        for record in translations:
            text = collapse_whitespace(record.get('translated_definition'))
            if not text:
                continue
            out.write(cyg.Gloss(record['definiendum_id'], 'en', text,
                                translated_from=record['source_language'],
                                provenance=MTG_PROVENANCE))
            n += 1
    return n


def mtg_tsv_to_cyg(tsv_path: Path, path: Path) -> int:
    """Convert an mtg.tsv of an earlier release into mtg.cyg.

    Args:
        tsv_path: The TSV (columns concept, language, translated_from,
            definition).
        path: The .cyg file to write.

    Returns:
        The number of glosses written.
    """
    with open(tsv_path, encoding='utf-8', newline='') as f:
        rows = csv.DictReader(f, delimiter='\t')
        return write_mtg_cyg(({'definiendum_id': row['concept'],
                               'source_language': row.get('translated_from') or None,
                               'translated_definition': row.get('definition')}
                              for row in rows), path)


def main() -> None:
    parser = argparse.ArgumentParser(description='Convert an mtg.tsv into mtg.cyg.')
    parser.add_argument('tsv', type=Path)
    parser.add_argument('out', type=Path, nargs='?', default=Path('bin/cyg') / MTG_CYG_NAME)
    args = parser.parse_args()
    n = mtg_tsv_to_cyg(args.tsv, args.out)
    print(f'{n:,} glosses written to {args.out}')


if __name__ == '__main__':
    main()

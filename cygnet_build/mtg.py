"""The machine-translated glosses sidecar (Step 4): which definitions need
translating, and the ``mtg.tsv`` the merge reads.

The concept a definition belongs to is named the way the merge names it
(:func:`cygnet_build.merge.synset_concept_id`), so the translations land on the
same concepts.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from pathlib import Path

from cygnet_build.lmf import LEXICON_TAGS, collapse_whitespace, iter_lmf
from cygnet_build.merge import shared_concept_ids, synset_concept_id
from cygnet_build.multilex import read_lexicon_header

MTG_TSV_COLUMNS = ('concept', 'language', 'translated_from', 'definition')
MTG_TSV_NAME = 'mtg.tsv'


def glosses_to_translate(presynth_dir: Path) -> list[dict]:
    """The non-English definitions of non-CILI concepts in the pre-synth
    directory, as {'definition', 'definiendum_id', 'language'} records.

    Args:
        presynth_dir: bin/cygnets_presynth.

    Returns:
        The records, in file order.
    """
    files = sorted(presynth_dir.glob('*.xml'))
    # A member of a multi-lexicon release keys its concepts by the "mul"
    # lexicon it Requires, so the merge and this step name them alike.
    headers = {path: read_lexicon_header(path) for path in files}
    mul_lexicons = {header.id for header in headers.values() if header.language == 'mul'}
    # A synset of any other wordnet joins the concept its dc:identifier names.
    shared = shared_concept_ids(path for path, header in headers.items() if header.language == 'mul')
    glosses: list[dict] = []
    for path in files:
        glosses.extend(_lmf_glosses(path, mul_lexicons, shared))
    return glosses


def _lmf_glosses(path: Path, mul_lexicons: set[str], shared: dict[str, str]) -> list[dict]:
    out = []
    lexicon = language = concepts_owner = None
    for event, elem in iter_lmf(path, (*LEXICON_TAGS, 'Requires', 'Synset')):
        if event == 'start':
            if elem.tag in LEXICON_TAGS:
                lexicon, language = elem.get('id'), elem.get('language')
                concepts_owner = lexicon if language == 'mul' else None
            continue
        if elem.tag == 'Requires':
            if concepts_owner is None and elem.get('ref') in mul_lexicons:
                concepts_owner = elem.get('ref')
            continue
        if elem.tag != 'Synset':
            continue
        cid = synset_concept_id(elem, lexicon, concepts_owner, shared)
        if cid.startswith('cili.'):
            continue
        for definition in elem.iterchildren('Definition'):
            lang = definition.get('language') or language
            text = collapse_whitespace(definition.text)
            if lang != 'en' and text:
                out.append({'definition': text, 'definiendum_id': cid, 'language': lang})
    return out


def write_mtg_tsv(translations: Iterable[dict], path: Path) -> int:
    """Write the translated glosses as the merge reads them.

    Args:
        translations: Records with 'definiendum_id', 'source_language' and
            'translated_definition' (the translated_glosses.jsonl format).
        path: The TSV to write (mtg.tsv in the pre-synth directory).

    Returns:
        The number of rows written.
    """
    n = 0
    with open(path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f, delimiter='\t', lineterminator='\n')
        writer.writerow(MTG_TSV_COLUMNS)
        for record in translations:
            text = collapse_whitespace(record.get('translated_definition'))
            if not text:
                continue
            writer.writerow((record['definiendum_id'], 'en', record['source_language'], text))
            n += 1
    return n

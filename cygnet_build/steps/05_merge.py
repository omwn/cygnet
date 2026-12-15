#!/usr/bin/env python3
"""
Step 5: stream the cleaned WN-LMF files and TSV sidecars directly into SQLite.

Each source file is parsed, merged into the databases, and freed before
the next is loaded — so peak memory is one file at a time plus the
ID-mapping dictionaries (~300 MB), not the entire merged dataset.
"""

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from cygnet_build.lmf import DIRECTION_SWAP_CONFIG_FILENAME
from cygnet_build.merge import LOW_TRUST_RESOURCES, MergeBuilder
from cygnet_build.multilex import read_lexicon_header
from cygnet_build.presynth import MANIFEST_NAME, SOURCES_NAME, read_manifest, stem_resource

# {ILI: {lemma: [ARASAAC pictogram ids]}}, committed; 08_arasaac.py makes it.
ARASAAC_MAPPING_PATH = Path('data/araasac-ili.json')


def select_files(input_dir: Path) -> list[Path]:
    """Pre-synth files to merge: CILI, this build's Step 1 outputs, and mtg.

    Step 1 lists the outputs it planned in manifest.txt; any other wordnet
    output in the directory is left over from an earlier build and ignored.
    Without a manifest (Step 1 not run), every file is used.

    Args:
        input_dir: The pre-synth directory

    Returns:
        Files to merge, sorted by name
    """
    all_files = sorted(list(input_dir.glob('*.xml')) + list(input_dir.glob('*.tsv')))
    manifest = read_manifest(input_dir)
    if manifest is None:
        print(f'  Warning: no {MANIFEST_NAME}; merging every file in {input_dir}')
        return all_files
    planned = set(manifest)
    keep, ignored = [], []
    for f in all_files:
        if f.name in planned or 'cili' in f.stem or 'mtg' in f.stem:
            keep.append(f)
        else:
            ignored.append(f.name)
    if ignored:
        print(f'  Ignoring {len(ignored)} file(s) not planned by Step 1: '
              f'{" ".join(ignored)}')
    missing = planned - {f.name for f in all_files}
    if missing:
        print(f'  Warning: planned but missing: {" ".join(sorted(missing))}')
    return keep


def is_concepts_lexicon(path: Path) -> bool:
    """True if a pre-synth file is a 'mul' concepts lexicon, merged before
    its members so that their concepts carry its definitions and
    provenance."""
    return path.suffix == '.xml' and read_lexicon_header(path).language == 'mul'


def low_trust_rank(path: Path) -> int | None:
    """Position of the file's resource in LOW_TRUST_RESOURCES, or None.

    A pre-synth stem is the resource code plus a version ('UzWordnet-uz-1.0').
    """
    code = stem_resource(path.stem, LOW_TRUST_RESOURCES)
    return None if code is None else LOW_TRUST_RESOURCES.index(code)


def merge_order(all_files: list[Path]) -> list[Path]:
    """Order pre-synth files for merging.

    When two wordnets disagree, the one merged first wins: a reversed
    relation is skipped, and a cycle is broken by removing the edge from the
    file that closed it. So the order is: CILI, the English base (most
    trusted), the 'mul' concept lexicons (their members need their concepts),
    every other wordnet, then LOW_TRUST_RESOURCES with the worst last, and
    finally the machine-translated glosses (mtg).
    """
    def group(f: Path) -> tuple[int, int]:
        if 'cili' in f.stem:
            return (0, 0)
        if 'oewn' in f.stem:
            return (1, 0)
        # Machine-translated glosses (mtg) reference definiendum concepts from
        # every other resource — _add_gloss() silently drops a Gloss if its
        # concept isn't registered yet, so mtg must be processed last.
        if 'mtg' in f.stem:
            return (5, 0)
        if is_concepts_lexicon(f):
            return (2, 0)
        rank = low_trust_rank(f)
        if rank is not None:
            return (4, -rank)  # list is worst first; merge worst last
        return (3, 0)

    return sorted(all_files, key=group)  # stable: keeps name order in a group


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description='Merge the pre-synth files into the databases.')
    parser.add_argument('--input-dir', type=Path, default=Path('bin/cygnets_presynth'),
                        help='pre-synth directory: WN-LMF files and TSV sidecars')
    parser.add_argument('--web-dir', type=Path, default=Path('web'),
                        help='where cygnet.db, provenance.db, summaries/ and data/ go')
    parser.add_argument('--with-clmf', action='store_true',
                        help='the build packages the cleaned files (Step 6): name each '
                             "one's archive in its wordnet's summary")
    args = parser.parse_args()

    conflicts_path = Path('bin/relation_conflicts.json')
    logging.basicConfig(
        level=logging.WARNING,
        format='%(message)s',
        handlers=[logging.StreamHandler()],
    )

    input_dir = args.input_dir
    db_path = args.web_dir / 'cygnet.db'
    prov_db_path = args.web_dir / 'provenance.db'

    db_path.parent.mkdir(exist_ok=True)

    xml_files = merge_order(select_files(input_dir))
    print(f'Found {len(xml_files)} pre-synth files to merge')

    builder = MergeBuilder(db_path, prov_db_path)
    builder.share_concepts(f for f in xml_files if is_concepts_lexicon(f))

    n_cycles_removed = 0
    print('\nPhase 1: Streaming files into SQLite...')
    for xml_file in xml_files:
        print(f'  {xml_file.name}', flush=True)
        first_new_rowid = builder._next_synset_rel_id
        builder.process_file(xml_file)
        resource_code = xml_file.stem
        removed = builder.check_and_remove_new_cycles(resource_code, first_new_rowid)
        if removed:
            print(f'    Removed {removed} cycle-causing relation(s) from {resource_code}',
                  flush=True)
            n_cycles_removed += removed

    print(f'\n  Synsets: {builder.n_synsets:,}')
    print(f'  Entries: {builder.n_entries:,},  Forms: {builder.n_forms:,},'
          f'  Pronunciations: {builder.n_pronunciations:,}')
    print(f'  Languages: {len(builder._lang_cache)}')
    print(f'  Senses: {builder.n_senses:,}')
    print(f'  Definitions: {builder.n_defs:,}')
    dropped = builder.english_glosses_dropped
    if dropped:
        print(f'  Untranslated English definitions dropped: {sum(dropped.values()):,}')
        for resource, n in sorted(dropped.items(), key=lambda kv: -kv[1]):
            print(f'    {resource}: {n:,}')
    print(f'  Examples: {builder.n_examples:,}')
    print(f'  Sense relations: {builder.n_sense_rels:,}')
    print(f'  Synset relations: {builder.n_synset_rels:,}')
    print(f'  Provenance rows: {builder.n_prov:,}')
    if builder.n_rel_conflicts:
        print(f'  Relation conflicts skipped: {builder.n_rel_conflicts:,}'
              f' (see {conflicts_path})')
    if n_cycles_removed:
        print(f'  Cycle-causing relations removed: {n_cycles_removed:,}'
              f' (see {conflicts_path})')

    print('\nCreating indexes...')
    builder.create_indexes()

    # The per-file check above should leave no cycles; this is a release gate.
    n_ann = builder.resolve_pending_annotations()
    if n_ann:
        print(f'  {n_ann:,} definition annotation(s) resolved against the English base')

    print('\nPhase 1b: Checking that no cycles remain...')
    n_cycles = builder.detect_cycles()
    if n_cycles:
        print(f'  ERROR: {n_cycles:,} cycle(s) remain after per-file removal — '
              f'refusing to build a release with a cyclic hypernym hierarchy')
        builder.write_conflicts_json(conflicts_path)
        sys.exit(1)
    print('  OK — no cycles.')

    print(f'\nWriting conflict log to {conflicts_path}...')
    builder.write_conflicts_json(conflicts_path)

    print('\nPhase 2: Merging case-variant lexemes...')
    removed = builder.merge_case_variants()
    print(f'  Removed {removed["identical"]:,} duplicate senses of identical lemmas '
          f'and {removed["variant"]:,} of case/width variants')

    print('\nPhase 3: Cascade-deleting synsets without definitions...')
    counts = builder.cascade_delete()
    for name, n in counts.items():
        if n:
            print(f'  Removed {n:,} {name}')

    print('\nPhase 4: Removing orphaned entries...')
    n_orphans = builder.remove_orphans()
    print(f'  Removed {n_orphans:,} orphaned entries')

    print('\nPhase 5: Computing sense indices...')
    builder.compute_sense_indices()

    print('\nPhase 6: Inserting resource metadata...')
    builder.insert_resources()

    print('\nPhase 7: Loading core synsets...')
    n_core = builder.load_core_synsets()
    print(f'  {n_core:,} core synsets loaded')

    # Before the concept files are written (Phase 10): they carry the ids.
    print('\nPhase 7b: Loading ARASAAC pictogram ids...')
    n_pictograms = builder.load_arasaac(ARASAAC_MAPPING_PATH)
    print(f'  {n_pictograms:,} synsets with a pictogram')

    print('\nPhase 8: Writing per-wordnet summaries...')
    summaries_dir = db_path.parent / 'summaries'
    direction_swaps_path = input_dir / DIRECTION_SWAP_CONFIG_FILENAME
    n_summaries = builder.write_wordnet_summaries(summaries_dir, direction_swaps_path,
                                                  input_dir / SOURCES_NAME,
                                                  with_clmf=args.with_clmf)
    print(f'  {n_summaries:,} summary file(s) written to {summaries_dir}')

    # One build version for everything this run produces -- generated here
    # (not from a release tag) so local/--work-dir builds get a real value
    # too. Written into both databases' build_info table by finalize() and
    # into manifest.json by write_manifest(), below; the browser compares
    # the two to validate a cached database without depending on HTTP
    # headers (which may not even be readable cross-origin).
    build_version = datetime.now(UTC).strftime('%Y%m%d%H%M%S')
    data_dir = db_path.parent / 'data'

    def written(pack: dict) -> str:
        return (f'{pack["records"]:,} record(s) in {len(pack["files"])} file(s), '
                f'{pack["bytes"] / 1e6:,.0f} MB')

    print('\nPhase 9: Writing the search pack...')
    packs = {'search': builder.write_search_index(data_dir, build_version)}
    print(f'  {written(packs["search"])}; {packs["search"]["rows"]:,} match(es)')

    print('\nPhase 10: Writing the concepts pack...')
    packs['concepts'] = builder.write_concept_details(data_dir, build_version)
    print(f'  {written(packs["concepts"])}')

    print('\nPhase 11: Writing labels, sense, and ILI indexes...')
    files: dict[str, object] = {'labels': builder.write_labels_index(data_dir / 'labels')}
    packs['senses'] = builder.write_sense_index(data_dir, build_version)
    n_ilis = builder.write_ili_index(data_dir)
    print(f'  labels in {len(files["labels"])} language(s); senses: '
          f'{written(packs["senses"])}; {n_ilis:,} ILI(s) indexed')

    print('\nPhase 11b: Writing the relation graph, form list and definitions...')
    files['graph'] = builder.write_relation_graph(data_dir, build_version)
    files['forms'] = builder.write_forms_list(data_dir, build_version)
    files['definitions'] = builder.write_definitions(data_dir / 'definitions')
    print(f'  graph: {files["graph"]["nodes"]:,} concept(s), {files["graph"]["links"]:,} link(s), '
          f'{files["graph"]["bytes"] / 1e6:.1f} MB; {files["forms"]["forms"]:,} form(s), '
          f'{files["forms"]["bytes"] / 1e6:.1f} MB; definitions in '
          f'{len(files["definitions"])} language(s), '
          f'{sum(files["definitions"].values()) / 1e6:.1f} MB compressed')

    print('\nPhase 11c: Writing the sources and original-id packs...')
    packs['sources'] = builder.write_sources(data_dir, build_version)
    packs['ids'] = builder.write_original_ids(data_dir, build_version)
    print(f'  sources of {packs["sources"]["records"]:,} concept(s), '
          f'{packs["sources"]["bytes"] / 1e6:.1f} MB, from {len(packs["sources"]["names"])} '
          f'wordnet(s); synset ids of {len(packs["ids"]["names"])} wordnet(s) under '
          f'{packs["ids"]["records"]:,} key(s), {packs["ids"]["bytes"] / 1e6:.1f} MB')

    print('\nPhase 12: Writing build manifest...')
    builder.write_manifest(data_dir, build_version, packs, files)
    print(f'  build version {build_version}')

    print('\nFinalising...')
    builder.finalize(db_path, prov_db_path, build_version)
    print('\nDone.')


if __name__ == '__main__':
    main()

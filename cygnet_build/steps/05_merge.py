#!/usr/bin/env python3
"""
Step 5: stream the .cyg files of bin/cyg into SQLite (cygnet_build.merge).

The files are the ones Step 1 planned (its manifest in bin/cyg), CILI's
(cili.cyg, written by Step 1 and annotated by Step 3) and the
machine-translated glosses of those wordnets' glosses (from
translations.cyg.gz, Step 4, the translations whose source gloss is still
in the build, written to bin/cygnets_presynth/translations-selected.cyg.gz).
Each is merged and freed
before the next, so peak memory is one file at a time plus the id maps,
not the merged dataset.  The cleaning logs, sources.json and the direction
swaps are read from bin/cygnets_presynth, and the cross-class hyponymy
report is written there.
"""

import argparse
import logging
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

from cygnet_build.cili import CILI_CYG_NAME
from cygnet_build.format import cyg
from cygnet_build.lmf import DIRECTION_SWAP_CONFIG_FILENAME
from cygnet_build.glosstag import GLOSSTAG_CYG_NAME
from cygnet_build.merge import GLOSSTAG_RESOURCE, LOW_TRUST_RESOURCES, MergeBuilder
from cygnet_build.mtg import (
    MT_RESOURCE,
    SELECTED_NAME,
    TRANSLATIONS_NAME,
    select_translations,
)
from cygnet_build.presynth import (
    CLASS_REPORT_NAME,
    MANIFEST_NAME,
    SOURCES_NAME,
    read_manifest,
)
from cygnet_build.relations import write_web_relations

# {ILI: {lemma: [ARASAAC pictogram ids]}}, committed; 08_arasaac.py makes it.
ARASAAC_MAPPING_PATH = Path('data/araasac-ili.json')


def select_files(cyg_dir: Path, selection_dir: Path | None = None) -> list[Path]:
    """The .cyg files to merge: CILI's, this build's Step 1 outputs, and
    the machine-translated glosses of their glosses (Step 4).

    Step 1 lists the files it planned in the directory's manifest; any
    other .cyg file there is left over from an earlier build and ignored.
    Without a manifest (Step 1 not run), every file is used.  Of the
    translation file (translations.cyg.gz), only the translations of
    glosses of these wordnets, with the text they have now, are used: they
    are written to *selection_dir* (mtg.select_translations()).

    Args:
        cyg_dir: The .cyg directory (bin/cyg).
        selection_dir: Where the translations to merge are written
            (default: the parent of *cyg_dir*).

    Returns:
        Files to merge: those of the directory sorted by name, then the
        selected translations.
    """
    selection = Path(selection_dir or cyg_dir.parent) / SELECTED_NAME
    all_files = sorted(f for f in cyg_dir.iterdir()
                       if f.is_file() and cyg.is_cyg(f) and f.name != TRANSLATIONS_NAME
                       and not f.name.startswith('.'))
    manifest = read_manifest(cyg_dir)
    if manifest is None:
        print(f'  Warning: no {MANIFEST_NAME}; merging every file in {cyg_dir}')
        return all_files + select_translations(cyg_dir, selection)
    planned = set(manifest) | {CILI_CYG_NAME, GLOSSTAG_CYG_NAME}
    keep = [f for f in all_files if f.name in planned]
    ignored = [f.name for f in all_files if f.name not in planned]
    if ignored:
        print(f'  Ignoring {len(ignored)} file(s) not planned by Step 1: '
              f'{" ".join(ignored)}')
    missing = set(manifest) - {f.name for f in all_files}
    if missing:
        print(f'  Warning: planned but missing: {" ".join(sorted(missing))}')
    return keep + select_translations(cyg_dir, selection)


def merge_order(files: list[Path]) -> list[Path]:
    """Order .cyg files for merging.

    When two wordnets disagree, the one merged first wins: a concept takes
    the class of the first file to bring it in, a reversed relation is
    skipped, and a cycle is broken by removing the edge from the file that
    closed it. So the order is: CILI, the sense-tagged glosses (GlossTag,
    which gloss CILI's concepts), the English base (most trusted), the
    'mul' concepts files (their members need their concepts), every other
    wordnet, then LOW_TRUST_RESOURCES with the worst last, and finally the
    machine-translated glosses, which name the concepts of all the others.
    """
    def group(f: Path) -> tuple[int, int]:
        header = cyg.read_header(f)
        if header.id == 'cili':
            return (0, 0)
        if header.id == GLOSSTAG_RESOURCE:
            return (0, 1)
        if header.id.startswith('oewn'):
            return (1, 0)
        if header.id == MT_RESOURCE:
            return (5, 0)
        if header.language == 'mul':
            return (2, 0)
        if header.id in LOW_TRUST_RESOURCES:
            return (4, -LOW_TRUST_RESOURCES.index(header.id))  # worst first; merge worst last
        return (3, 0)

    return sorted(files, key=group)  # stable: keeps name order in a group


def _remove_stale_definitions(data_dir: Path) -> None:
    """Remove data/definitions/, which builds before web-data format 2
    wrote (the glosses are now in data/glosses/)."""
    old = data_dir / 'definitions'
    if old.is_dir():
        shutil.rmtree(old)


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description='Merge the .cyg files into the databases.')
    parser.add_argument('--cyg-dir', type=Path, default=Path('bin/cyg'),
                        help='the .cyg files to merge, with their manifest')
    parser.add_argument('--input-dir', type=Path, default=Path('bin/cygnets_presynth'),
                        help='pre-synth directory: cleaning logs, sources.json, direction swaps')
    parser.add_argument('--web-dir', type=Path, default=Path('web'),
                        help='where cygnet.db, provenance.db, summaries/ and data/ go')
    parser.add_argument('--with-lmf', action='store_true',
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

    files = merge_order(select_files(args.cyg_dir, input_dir))
    print(f'Found {len(files)} .cyg files to merge')

    builder = MergeBuilder(db_path, prov_db_path)
    builder.share_concepts(files)

    n_cycles_removed = 0
    print('\nPhase 1: Streaming files into SQLite...')
    for path in files:
        print(f'  {path.name}', flush=True)
        first_new_rowid = builder._next_concept_rel_id
        builder.process_file(path)
        resource_code = cyg.read_header(path).id
        removed = builder.check_and_remove_new_cycles(resource_code, first_new_rowid)
        if removed:
            print(f'    Removed {removed} cycle-causing relation(s) from {resource_code}',
                  flush=True)
            n_cycles_removed += removed

    print(f'\n  Concepts: {builder.n_concepts:,}')
    print(f'  Lexemes: {builder.n_lexemes:,},  Wordforms: {builder.n_wordforms:,},'
          f'  Pronunciations: {builder.n_pronunciations:,}')
    print(f'  Languages: {len(builder._lang_cache)}')
    print(f'  Senses: {builder.n_senses:,}')
    print(f'  Glosses: {builder.n_glosses:,}')
    dropped = builder.english_glosses_dropped
    if dropped:
        print(f'  Untranslated English glosses dropped: {sum(dropped.values()):,}')
        for resource, n in sorted(dropped.items(), key=lambda kv: -kv[1]):
            print(f'    {resource}: {n:,}')
    superseded = builder.english_glosses_superseded
    if superseded:
        print('  English glosses that lost to a better one (GlossTag, CILI, OEWN, others):')
        for resource, counts in sorted(superseded.items()):
            print(f"    {resource}: {counts.get('same text', 0):,} with the same text, "
                  f"{counts.get('other text', 0):,} with another (kept as provenance)"
                  + (f", {counts['translation of other text']:,} machine translations "
                     f"of another text (dropped)"
                     if counts.get('translation of other text') else ''))
    print(f'  Examples: {builder.n_examples:,}')
    print(f'  Sense relations: {builder.n_sense_rels:,}')
    print(f'  Concept relations: {builder.n_concept_rels:,}')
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
        print(f'  {n_ann:,} gloss annotation(s) resolved against the English base')

    print('\nPhase 1b: Checking that no cycles remain...')
    n_cycles = builder.detect_cycles()
    if n_cycles:
        print(f'  ERROR: {n_cycles:,} cycle(s) remain after per-file removal — '
              f'refusing to build a release with a cyclic hypernym hierarchy')
        builder.write_conflicts_json(conflicts_path)
        sys.exit(1)
    print('  OK — no cycles.')

    print('\nPhase 1c: Removing cross-class hyponymy...')
    class_counts = builder.remove_cross_class_hyponymy()
    class_report = input_dir / CLASS_REPORT_NAME
    builder.write_class_report(class_report)
    print(f'  {class_counts["relabelled"]:,} concept(s) relabelled, '
          f'{class_counts["removed"]:,} relation(s) removed (see {class_report})')
    for code, done in sorted(builder.class_report.items()):
        print(f'    {code or "?"}: {len(done["relabelled"]):,} relabelled, '
              f'{len(done["removed"]):,} removed')

    print('\nPhase 2: Merging case-variant lexemes...')
    removed = builder.merge_case_variants()
    print(f'  Removed {removed["identical"]:,} duplicate senses of identical lemmas '
          f'and {removed["variant"]:,} of case/width variants')

    print('\nPhase 3: Cascade-deleting concepts without glosses...')
    counts = builder.cascade_delete()
    for name, n in counts.items():
        if n:
            print(f'  Removed {n:,} {name}')

    # After the cross-class fix and the cascade, so that no path through a
    # relation or concept removed there justifies removing a direct one.
    print('\nPhase 3b: Removing transitive hyponymy (transitive reduction)...')
    n_transitive = builder.remove_transitive_hyponymy()
    records = builder._conflicts['transitive']
    within = sum(rec['within_resource'] for rec in records)
    print(f'  {n_transitive:,} hyponymy relation(s) removed that a longer path implies: '
          f'{within:,} of {len(records):,} redundant within the wordnet that stated them, '
          f'{len(records) - within:,} only with other wordnets\' relations')

    print('\nPhase 3c: Removing relations a subtype repeats...')
    subsumed = builder.remove_subsumed_relations()
    print(f'  {subsumed["concept"]:,} concept and {subsumed["sense"]:,} sense relation(s) removed '
          f'that a subtype of them states for the same pair (e.g. meronym_of beside part_meronym_of)')

    print(f'\nWriting conflict log to {conflicts_path}...')
    builder.write_conflicts_json(conflicts_path)

    print('\nPhase 4: Removing orphaned lexemes...')
    n_orphans = builder.remove_orphans()
    print(f'  Removed {n_orphans:,} orphaned lexemes')
    n_same = builder.finish_lexemes()
    print(f'  Merged {n_same:,} lexemes identical to another; every lexeme has its index')

    print('\nPhase 5: Numbering the senses of each lemma...')
    builder.compute_sense_numbers()

    print('\nPhase 6: Inserting resource metadata...')
    builder.insert_resources()

    print('\nPhase 7: Loading core concepts...')
    n_core = builder.load_core_concepts()
    print(f'  {n_core:,} core concepts loaded')

    # Before the concept files are written (Phase 10): they carry the ids.
    print('\nPhase 7b: Loading ARASAAC pictogram ids...')
    n_pictograms = builder.load_arasaac(ARASAAC_MAPPING_PATH)
    print(f'  {n_pictograms:,} concepts with a pictogram')

    print('\nPhase 8: Writing the resource summaries...')
    summaries_dir = db_path.parent / 'summaries'
    direction_swaps_path = input_dir / DIRECTION_SWAP_CONFIG_FILENAME
    n_summaries = builder.write_resource_summaries(summaries_dir, direction_swaps_path,
                                                  input_dir / SOURCES_NAME,
                                                  with_lmf=args.with_lmf)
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

    print('\nPhase 11b: Writing the relation graph, form list and glosses...')
    files['graph'] = builder.write_relation_graph(data_dir, build_version)
    files['forms'] = builder.write_forms_list(data_dir, build_version)
    files['glosses'] = builder.write_glosses(data_dir / 'glosses')
    _remove_stale_definitions(data_dir)
    print(f'  graph: {files["graph"]["nodes"]:,} concept(s), {files["graph"]["links"]:,} link(s), '
          f'{files["graph"]["bytes"] / 1e6:.1f} MB; {files["forms"]["forms"]:,} form(s), '
          f'{files["forms"]["bytes"] / 1e6:.1f} MB; glosses in '
          f'{len(files["glosses"])} language(s), '
          f'{sum(files["glosses"].values()) / 1e6:.1f} MB compressed')

    print('\nPhase 11c: Writing the sources and original-id packs...')
    packs['sources'] = builder.write_sources(data_dir, build_version)
    packs['ids'] = builder.write_original_ids(data_dir, build_version)
    print(f'  sources of {packs["sources"]["records"]:,} concept(s), '
          f'{packs["sources"]["bytes"] / 1e6:.1f} MB, from {len(packs["sources"]["names"])} '
          f'wordnet(s); original ids of {len(packs["ids"]["names"])} wordnet(s) under '
          f'{packs["ids"]["records"]:,} key(s), {packs["ids"]["bytes"] / 1e6:.1f} MB')

    print('\nPhase 12: Writing build manifest and relations.json...')
    builder.write_manifest(data_dir, build_version, packs, files, input_dir / SOURCES_NAME)
    write_web_relations(args.web_dir / 'relations.json')
    print(f'  build version {build_version}')

    print('\nFinalising...')
    builder.finalize(db_path, prov_db_path, build_version)
    print('\nDone.')


if __name__ == '__main__':
    main()

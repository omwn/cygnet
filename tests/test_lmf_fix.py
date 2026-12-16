"""Tests for cygnet_build/lmf_fix.py (Step 6): the hyponymy the merge
removed, left out of a cleaned WN-LMF file, read from the records the
merge writes."""

import json
from pathlib import Path

import pytest
from lxml import etree

from cygnet_build.clean import validate_lmf
from cygnet_build.format import cyg
from cygnet_build.lmf_fix import fix_all, fix_lmf, read_merge_fixes
from cygnet_build.merge import MergeBuilder
from cygnet_build.presynth import log_path, write_sources

_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
         '<!DOCTYPE LexicalResource SYSTEM "https://globalwordnet.github.io/schemas/WN-LMF-1.4.dtd">\n'
         '<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">\n')


def _entry(eid: str, form: str, pos: str, senses: list[tuple[str, str]], extra: str = '') -> str:
    body = ''.join(f'<Sense id="{sid}" synset="{ss}"/>' for sid, ss in senses)
    return (f'<LexicalEntry id="{eid}"><Lemma writtenForm="{form}" partOfSpeech="{pos}"/>'
            f'{extra}{body}</LexicalEntry>\n')


def _synset(sid: str, pos: str, rels: list[tuple[str, str]] = ()) -> str:
    body = ''.join(f'<SynsetRelation relType="{t}" target="{tgt}"/>' for t, tgt in rels)
    return (f'<Synset id="{sid}" ili="" partOfSpeech="{pos}" members="">'
            f'<Definition>{sid}</Definition>{body}</Synset>\n')


def _wordnet(path: Path, version: str = '1.0') -> Path:
    """Lexicon x: run (n) and run (v), walk (n), fast (n), with hyponymy
    the merge removed (x-b under x-a, x-d over x-c, x-e under x-a) and
    some it kept."""
    path.write_text(
        _HEAD + f'<Lexicon id="x" label="X" language="en" email="e" license="https://l" '
        f'version="{version}">\n'
        + _entry('x-run-n', 'run', 'n', [('x-run-1', 'x-a'), ('x-run-2', 'x-b')])
        + _entry('x-run-v', 'run', 'v', [('x-run-3', 'x-c')])
        + _entry('x-walk-n', 'walk', 'n', [('x-walk-1', 'x-b')])
        + _entry('x-fast-n', 'fast', 'n', [('x-fast-1', 'x-a'), ('x-fast-2', 'x-f')])
        + _synset('x-a', 'n')
        + _synset('x-b', 'n', [('hypernym', 'x-a')])          # cross-class in the merge
        + _synset('x-c', 'v', [('hyponym', 'x-d')])           # x-d under x-c: cross-class
        + _synset('x-d', 'n', [('similar', 'x-c')])
        + _synset('x-e', 'n', [('hypernym', 'x-a'), ('domain_topic', 'x-a')])   # closes a cycle
        + _synset('x-f', 's')
        + _synset('x-g', 'n', [('hyponym', 'x-a'), ('instance_hypernym', 'x-a')])   # kept
        + '</Lexicon>\n</LexicalResource>\n', encoding='utf-8')
    return path


FIXES = {'x': {('x-b', 'x-a'): 'cross_class', ('x-d', 'x-c'): 'cross_class',
               ('x-e', 'x-a'): 'cycle'},
         'other': {('x-g', 'x-a'): 'reversed'}}


@pytest.fixture()
def fixed(tmp_path):
    out = tmp_path / 'out.xml'
    done = fix_lmf(_wordnet(tmp_path / 'x-1.0.xml'), out, FIXES)
    return etree.parse(str(out)).getroot(), done, out


def _entries(root) -> dict[str, tuple[str, list[str]]]:
    return {e.get('id'): (e.find('Lemma').get('partOfSpeech'),
                          [s.get('id') for s in e.iterchildren('Sense')])
            for e in root.iter('LexicalEntry')}


def _relations(root) -> set[tuple[str, str, str]]:
    return {(s.get('id'), r.get('relType'), r.get('target'))
            for s in root.iter('Synset') for r in s.iterchildren('SynsetRelation')}


def test_only_the_merges_hyponymy_removals_go(fixed):
    """Either direction of a removed relation goes (x-c's hyponym x-d is x-d
    under x-c); other relations, and another lexicon's removals, stay."""
    root, done, _out = fixed
    assert _relations(root) == {('x-d', 'similar', 'x-c'), ('x-e', 'domain_topic', 'x-a'),
                                ('x-g', 'hyponym', 'x-a'), ('x-g', 'instance_hypernym', 'x-a')}
    assert done['hyponymy_removed'] == {'cross_class': 2, 'cycle': 1, 'reversed': 0,
                                        'transitive': 0}
    assert {(r['synset'], r['why']) for r in done['removed']} == {
        ('x-b', 'cross_class'), ('x-c', 'cross_class'), ('x-e', 'cycle')}


def test_parts_of_speech_and_entries_are_the_sources(fixed):
    """The merge's classes are not carried back: 's' stays 's', and no
    sense moves between entries."""
    root, _done, _out = fixed
    pos = {s.get('id'): s.get('partOfSpeech') for s in root.iter('Synset')}
    assert pos == {'x-a': 'n', 'x-b': 'n', 'x-c': 'v', 'x-d': 'n', 'x-e': 'n', 'x-f': 's',
                   'x-g': 'n'}
    assert _entries(root) == {
        'x-run-n': ('n', ['x-run-1', 'x-run-2']), 'x-run-v': ('v', ['x-run-3']),
        'x-walk-n': ('n', ['x-walk-1']), 'x-fast-n': ('n', ['x-fast-1', 'x-fast-2'])}


def test_the_fixed_file_is_valid_and_marked(fixed):
    root, _done, out = fixed
    assert root.find('Lexicon').get('version') == '1.0.cyg-lmf'
    errors, _warnings = validate_lmf(out)
    assert errors == []


def test_a_file_step_1_marked_keeps_one_suffix(tmp_path):
    out = tmp_path / 'out.xml'
    done = fix_lmf(_wordnet(tmp_path / 'x.xml', '2.cyg-lmf'), out, FIXES)
    assert done['changed'] is True
    assert etree.parse(str(out)).getroot().find('Lexicon').get('version') == '2.cyg-lmf'


def test_nothing_to_fix_leaves_the_file_as_it_was(tmp_path):
    src = tmp_path / 'z.xml'
    src.write_text(
        _HEAD + '<Lexicon id="z" label="Z" language="en" email="e" license="https://l" '
        'version="3">\n'
        + _entry('z-a', 'a', 'n', [('z-a-1', 'z-s')]) + _synset('z-s', 'n')
        + '</Lexicon>\n</LexicalResource>\n', encoding='utf-8')
    done = fix_lmf(src, tmp_path / 'out.xml', {})
    assert done['changed'] is False
    assert (tmp_path / 'out.xml').read_bytes() == src.read_bytes()


# --------------------------------------------------- the merge's records


def _merge(tmp_path: Path, files: list[Path]) -> MergeBuilder:
    b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
    b.share_concepts(files)
    for f in files:
        first = b._next_concept_rel_id
        b.process_file(f)
        b.check_and_remove_new_cycles(cyg.read_header(f).id, first)
    b.create_indexes()
    b.remove_cross_class_hyponymy()
    return b


def _prov(resource: str, original: str) -> list[cyg.Provenance]:
    return [cyg.Provenance(resource, '1', original)]


def test_the_merges_records_name_each_sources_synsets(tmp_path):
    """The class report and the conflict log carry the synset ids of the
    source that has the concept or stated the relation, and
    read_merge_fixes() turns them into fixes by lexicon."""
    a = cyg.write_cyg(tmp_path / 'wn-a.cyg', cyg.Header('wn-a', 'A', '1', 'en'), [
        cyg.Concept('cili.i1', 'noun', 'i1', provenance=_prov('wn-a', 'a-1')),
        cyg.Concept('cili.i2', 'verb', 'i2', provenance=_prov('wn-a', 'a-2')),
        cyg.Concept('wn-a.q', 'noun', provenance=_prov('wn-a', 'a-q')),
        # a verb under a noun, both of fixed class: removed
        cyg.Relation('concept', 'class_hyponym_of', 'cili.i2', 'cili.i1',
                     provenance=_prov('wn-a', None)),
        cyg.Relation('concept', 'class_hyponym_of', 'wn-a.q', 'cili.i1',
                     provenance=_prov('wn-a', None)),
        cyg.Concept('wn-a.r', 'noun', provenance=_prov('wn-a', 'a-r')),
        cyg.Relation('concept', 'class_hyponym_of', 'wn-a.r', 'wn-a.q',
                     provenance=_prov('wn-a', None)),
    ])
    b = cyg.write_cyg(tmp_path / 'wn-b.cyg', cyg.Header('wn-b', 'B', '1', 'en'), [
        cyg.Concept('cili.i1', 'noun', 'i1', provenance=_prov('wn-b', 'b-1')),
        cyg.Concept('cili.i2', 'verb', 'i2', provenance=_prov('wn-b', 'b-2')),
        cyg.Concept('wn-a.q', 'verb', provenance=_prov('wn-b', 'b-q')),
        cyg.Concept('wn-a.r', 'noun', provenance=_prov('wn-b', 'b-r')),
        # the reverse of wn-a's q under i1
        cyg.Relation('concept', 'class_hyponym_of', 'cili.i1', 'wn-a.q',
                     provenance=_prov('wn-b', None)),
        # closes a cycle: i1 under r, under q, under i1 (wn-a)
        cyg.Relation('concept', 'class_hyponym_of', 'cili.i1', 'wn-a.r',
                     provenance=_prov('wn-b', None)),
    ])
    builder = _merge(tmp_path, [a, b])
    report, conflicts = tmp_path / 'report.json', tmp_path / 'conflicts.json'
    builder.write_class_report(report)
    builder.write_conflicts_json(conflicts)

    data = json.loads(report.read_text())
    # wn-a's i2 (verb) under i1 (noun) goes; both resources have i1 and
    # i2, so the ids of each are named
    removed, = data['wn-a']['removed']
    assert (removed['source'], removed['target']) == ('cili.i2', 'cili.i1')
    assert removed['ids'] == {'wn-a': {'source': ['a-2'], 'target': ['a-1']},
                              'wn-b': {'source': ['b-2'], 'target': ['b-1']}}
    records = json.loads(conflicts.read_text())
    reverse, = records['reversed_relations']
    assert (reverse['src_ids'], reverse['tgt_ids']) == (['b-1'], ['b-q'])
    cycle, = records['cycles']
    assert (cycle['src_ids'], cycle['tgt_ids']) == (['b-1'], ['b-r'])

    fixes = read_merge_fixes(report, conflicts)
    assert fixes['wn-a'] == {('a-2', 'a-1'): 'cross_class'}
    assert fixes['wn-b'][('b-2', 'b-1')] == 'cross_class'   # its copy goes too
    assert fixes['wn-b'][('b-1', 'b-q')] == 'reversed'
    assert fixes['wn-b'][('b-1', 'b-r')] == 'cycle'


def _lexicon(path: Path, lexicon: str, synsets: str) -> Path:
    path.write_text(
        _HEAD + f'<Lexicon id="{lexicon}" label="L" language="en" email="e" '
        f'license="https://l" version="1">\n'
        + _entry(f'{lexicon}-w', 'w', 'n', [(f'{lexicon}-w-1', f'{lexicon}-a')])
        + synsets + '</Lexicon>\n</LexicalResource>\n', encoding='utf-8')
    return path


def test_a_files_own_transitive_hyponymy_goes(tmp_path):
    """a under b under c, and a directly under c (stated both ways, once as
    an instance): a's relations to c go, whatever their type; a diamond
    (d under b and e, both under c) loses nothing; a long chain's shortcut
    (f under a, and under c) goes."""
    src = _lexicon(tmp_path / 't.xml', 't',
                   _synset('t-a', 'n', [('hypernym', 't-b'), ('instance_hypernym', 't-c')])
                   + _synset('t-b', 'n', [('hypernym', 't-c')])
                   + _synset('t-c', 'n', [('hyponym', 't-a')])
                   + _synset('t-e', 'n', [('hypernym', 't-c')])
                   + _synset('t-d', 'n', [('hypernym', 't-b'), ('hypernym', 't-e')])
                   + _synset('t-f', 'n', [('hypernym', 't-a'), ('hypernym', 't-c')]))
    out = tmp_path / 'out.xml'
    done = fix_lmf(src, out, {})
    assert done['hyponymy_removed']['transitive'] == 3
    assert _relations(etree.parse(str(out)).getroot()) == {
        ('t-a', 'hypernym', 't-b'), ('t-b', 'hypernym', 't-c'), ('t-e', 'hypernym', 't-c'),
        ('t-d', 'hypernym', 't-b'), ('t-d', 'hypernym', 't-e'), ('t-f', 'hypernym', 't-a')}
    assert validate_lmf(out)[0] == []


def test_a_relation_redundant_only_through_another_wordnet_stays_in_its_file(tmp_path):
    """X has a under c; Y has a under b under c.  The merged database
    loses X's a under c, but X's file keeps it: X alone has no longer path."""
    x = cyg.write_cyg(tmp_path / 'x.cyg', cyg.Header('x', 'X', '1', 'en'), [
        cyg.Concept('cili.i1', 'noun', 'i1', provenance=_prov('x', 'x-a')),
        cyg.Concept('cili.i3', 'noun', 'i3', provenance=_prov('x', 'x-c')),
        cyg.Relation('concept', 'class_hyponym_of', 'cili.i1', 'cili.i3',
                     provenance=_prov('x', None)),
    ])
    y = cyg.write_cyg(tmp_path / 'y.cyg', cyg.Header('y', 'Y', '1', 'en'), [
        cyg.Concept('cili.i1', 'noun', 'i1', provenance=_prov('y', 'y-a')),
        cyg.Concept('cili.i2', 'noun', 'i2', provenance=_prov('y', 'y-b')),
        cyg.Concept('cili.i3', 'noun', 'i3', provenance=_prov('y', 'y-c')),
        cyg.Relation('concept', 'class_hyponym_of', 'cili.i1', 'cili.i2',
                     provenance=_prov('y', None)),
        cyg.Relation('concept', 'class_hyponym_of', 'cili.i2', 'cili.i3',
                     provenance=_prov('y', None)),
    ])
    builder = _merge(tmp_path, [x, y])
    assert builder.remove_transitive_hyponymy() == 1
    pairs = set(builder.cur.execute(
        'SELECT s.id, t.id FROM concept_relations r JOIN concepts s ON s.rowid = r.source_rowid '
        'JOIN concepts t ON t.rowid = r.target_rowid'))
    assert pairs == {('cili.i1', 'cili.i2'), ('cili.i2', 'cili.i3')}
    conflicts = tmp_path / 'conflicts.json'
    builder.write_conflicts_json(conflicts)
    record, = json.loads(conflicts.read_text())['transitive']
    assert record == {'resource_id': 'x', 'src': 'cili.i1', 'rel': 'class_hyponym_of',
                      'tgt': 'cili.i3', 'chain': ['cili.i1', 'cili.i2', 'cili.i3'],
                      'within_resource': False, 'src_ids': ['x-a'], 'tgt_ids': ['x-c']}

    x_file = _lexicon(tmp_path / 'x.xml', 'x',
                      _synset('x-a', 'n', [('hypernym', 'x-c')]) + _synset('x-c', 'n'))
    done = fix_lmf(x_file, tmp_path / 'x-out.xml', read_merge_fixes(None, conflicts))
    assert done['changed'] is False
    assert _relations(etree.parse(str(tmp_path / 'x-out.xml')).getroot()) == {
        ('x-a', 'hypernym', 'x-c')}


def test_missing_records_give_no_fixes(tmp_path):
    assert read_merge_fixes(tmp_path / 'none.json', None) == {}


def test_fix_all_writes_each_file_with_its_log_and_keeps_requires_in_step(tmp_path):
    """The concepts lexicon is fixed first; its member Requires the
    version it ends with.  A second run changes nothing."""
    presynth, lmf = tmp_path / 'presynth', tmp_path / 'lmf'
    presynth.mkdir()
    _wordnet(presynth / 'x-1.0.xml')
    (presynth / 'x-1.0_log.json').write_text(json.dumps({'changes': {'a': 1}}))
    (presynth / 'm-1.0.xml').write_text(
        _HEAD + '<Lexicon id="m" label="M" language="fr" email="e" license="https://l" '
        'version="1.0"><Requires ref="x" version="1.0"/>\n'
        + _entry('m-a', 'a', 'n', [('m-a-1', 'm-s')]) + _synset('m-s', 'n')
        + '</Lexicon>\n</LexicalResource>\n', encoding='utf-8')
    (presynth / 'old-0.1.xml').write_text('<old/>')
    write_sources(presynth, {
        'm': {'file': 'm-1.0.xml', 'url': None, 'extras': None, 'requires': 'x'},
        'x': {'file': 'x-1.0.xml', 'url': None, 'extras': None, 'requires': None},
    })
    (lmf).mkdir()
    (lmf / 'gone-1.xml').write_text('<gone/>')

    assert fix_all(presynth, lmf, FIXES) == (2, 0)

    assert sorted(p.name for p in lmf.iterdir()) == [
        'm-1.0.xml', 'm-1.0_log.json', 'x-1.0.xml', 'x-1.0_log.json']
    member = etree.parse(str(lmf / 'm-1.0.xml')).getroot().find('Lexicon')
    assert member.find('Requires').get('version') == '1.0.cyg-lmf'
    assert member.get('version') == '1.0.cyg-lmf'
    log = json.loads(log_path(lmf / 'x-1.0.xml').read_text())
    assert log['changes'] == {'a': 1}
    assert log['merge_fixes']['hyponymy_removed']['cross_class'] == 2
    assert fix_all(presynth, lmf, FIXES) == (0, 2)

"""Tests for MergeBuilder.remove_cross_class_hyponymy(): no hyponymy
relation joins concepts of two classes (Cygnet paper, section 5.1)."""

import json
from pathlib import Path

import pytest

from cygnet_build.format import cyg
from cygnet_build.merge import MergeBuilder

P = [cyg.Provenance('wn-x', '1.0')]


def _merge(tmp_path: Path, records: list) -> tuple[MergeBuilder, dict]:
    path = cyg.write_cyg(tmp_path / 'wn-x.cyg', cyg.Header('wn-x', 'X', '1.0', 'en'), records)
    b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
    b.share_concepts([path])
    b.process_file(path)
    b.create_indexes()
    return b, b.remove_cross_class_hyponymy()


def _classes(b: MergeBuilder) -> dict[str, str]:
    return {b._concept_rowid_to_id[rowid]: cls
            for rowid, cls in b.cur.execute('SELECT rowid, class FROM concepts')}


def _hyponymy(b: MergeBuilder) -> set[tuple[str, str]]:
    ids = b._concept_rowid_to_id
    return {(ids[s], ids[t]) for s, t in b.cur.execute('''
        SELECT r.source_rowid, r.target_rowid FROM concept_relations r
        JOIN relation_types t ON t.rowid = r.type_rowid
        WHERE t.type IN ('hyponym_of', 'class_hyponym_of', 'instance_hyponym_of')''')}


def _hyp(source: str, target: str) -> cyg.Relation:
    return cyg.Relation('concept', 'class_hyponym_of', source, target, provenance=P)


class TestRelabelling:
    @pytest.fixture()
    def chain(self, tmp_path):
        """cili.i1 (noun) <- x.a (verb) <- x.b (verb) <- x.c (adj); x.b has
        a sense of the verb lexeme 'run'."""
        return _merge(tmp_path, [
            cyg.Concept('cili.i1', 'noun', 'i1', provenance=P),
            cyg.Concept('wn-x.a', 'verb', provenance=P),
            cyg.Concept('wn-x.b', 'verb', provenance=P),
            cyg.Concept('wn-x.c', 'adj', provenance=P),
            _hyp('wn-x.a', 'cili.i1'), _hyp('wn-x.b', 'wn-x.a'), _hyp('wn-x.c', 'wn-x.b'),
            cyg.Lexeme('run', 'en', [cyg.Wordform('run')], provenance=P),
            cyg.Lexeme('race', 'en', [cyg.Wordform('race')], provenance=P),
            cyg.Sense('run-b', 'run', 'wn-x.b', provenance=P),
            cyg.Sense('race-a', 'race', 'wn-x.a', provenance=P),
            cyg.Sense('race-x', 'race', 'wn-x.x', provenance=P),
            cyg.Concept('wn-x.x', 'verb', provenance=P),
        ])

    def test_a_chain_takes_the_class_of_its_top(self, chain):
        b, counts = chain
        classes = _classes(b)
        assert (classes['wn-x.a'], classes['wn-x.b'], classes['wn-x.c']) == ('noun',) * 3
        assert counts == {'relabelled': 3, 'removed': 0}
        assert _hyponymy(b) == {('wn-x.a', 'cili.i1'), ('wn-x.b', 'wn-x.a'), ('wn-x.c', 'wn-x.b')}

    def test_senses_stay_with_their_lexemes(self, chain):
        """A lexeme has no class: relabelling a concept moves no sense, and
        'race', a noun (race-a) and a verb (race-x), stays one lexeme."""
        b, _counts = chain
        rows = b.cur.execute('''
            SELECT s.lexeme_rowid, c.class, f.form FROM senses s
            JOIN concepts c ON c.rowid = s.concept_rowid
            JOIN wordforms f ON f.lexeme_rowid = s.lexeme_rowid AND f.rank = 0''').fetchall()
        race = {(lexeme, cls) for lexeme, cls, form in rows if form == 'race'}
        assert len({lexeme for lexeme, _cls in race}) == 1
        assert {cls for _lexeme, cls in race} == {'noun', 'verb'}
        assert b.cur.execute('SELECT COUNT(*) FROM lexemes').fetchone()[0] == len(
            {form for _l, _c, form in rows})

    def test_the_report_names_each_relabelling_by_resource(self, chain, tmp_path):
        b, _counts = chain
        out = tmp_path / 'cross_class_hyponymy.json'
        b.write_class_report(out)
        report = json.loads(out.read_text(encoding='utf-8'))
        assert {(r['concept'], r['from'], r['to']) for r in report['wn-x']['relabelled']} == {
            ('wn-x.a', 'verb', 'noun'), ('wn-x.b', 'verb', 'noun'), ('wn-x.c', 'adj', 'noun')}
        assert report['wn-x']['removed'] == []


class TestFixedClasses:
    def test_a_cili_concept_keeps_its_class_and_the_edge_goes(self, tmp_path):
        b, counts = _merge(tmp_path, [
            cyg.Concept('cili.i1', 'noun', 'i1', provenance=P),
            cyg.Concept('cili.i2', 'verb', 'i2', provenance=P),
            _hyp('cili.i2', 'cili.i1'),
        ])
        assert _classes(b) == {'cili.i1': 'noun', 'cili.i2': 'verb'}
        assert _hyponymy(b) == set()
        assert counts == {'relabelled': 0, 'removed': 1}
        out = tmp_path / 'report.json'
        b.write_class_report(out)
        removed, = json.loads(out.read_text(encoding='utf-8'))['wn-x']['removed']
        assert removed == {'source': 'cili.i2', 'type': 'class_hyponym_of', 'target': 'cili.i1',
                           'classes': ['verb', 'noun'],
                           'ids': {'wn-x': {'source': [], 'target': []}}}

    def test_hypernyms_of_two_classes_leave_the_class_and_drop_the_odd_edge(self, tmp_path):
        b, counts = _merge(tmp_path, [
            cyg.Concept('cili.i1', 'noun', 'i1', provenance=P),
            cyg.Concept('cili.i2', 'verb', 'i2', provenance=P),
            cyg.Concept('wn-x.a', 'verb', provenance=P),
            _hyp('wn-x.a', 'cili.i1'), _hyp('wn-x.a', 'cili.i2'),
        ])
        assert _classes(b)['wn-x.a'] == 'verb'
        assert _hyponymy(b) == {('wn-x.a', 'cili.i2')}
        assert counts == {'relabelled': 0, 'removed': 1}

    def test_other_relations_may_join_classes(self, tmp_path):
        b, counts = _merge(tmp_path, [
            cyg.Concept('cili.i1', 'noun', 'i1', provenance=P),
            cyg.Concept('cili.i2', 'verb', 'i2', provenance=P),
            cyg.Relation('concept', 'causes', 'cili.i2', 'cili.i1', provenance=P),
        ])
        assert counts == {'relabelled': 0, 'removed': 0}
        assert b.cur.execute('SELECT COUNT(*) FROM concept_relations').fetchone()[0] == 1

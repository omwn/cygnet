"""Tests for MergeBuilder.remove_subsumed_relations(): a relation that a
subtype of it repeats on the same pair goes (bulgur meronym_of tabbouleh
beside bulgur part_meronym_of tabbouleh)."""

from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.merge import MergeBuilder

P = [cyg.Provenance('wn-x', '1.0')]


def _merge(tmp_path: Path, records: list) -> tuple[MergeBuilder, dict]:
    path = cyg.write_cyg(tmp_path / 'wn-x.cyg', cyg.Header('wn-x', 'X', '1.0', 'en'), records)
    b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
    b.share_concepts([path])
    b.process_file(path)
    b.create_indexes()
    b.remove_cross_class_hyponymy()
    b.remove_transitive_hyponymy()
    return b, b.remove_subsumed_relations()


def _concepts(*names: str) -> list[cyg.Concept]:
    return [cyg.Concept(f'wn-x.{n}', 'noun', provenance=P) for n in names]


def _rel(source: str, target: str, rel: str) -> cyg.Relation:
    return cyg.Relation('concept', rel, f'wn-x.{source}', f'wn-x.{target}', provenance=P)


def _relations(b: MergeBuilder) -> set[tuple[str, str, str]]:
    return set(b.cur.execute('''
        SELECT s.id, t.type, o.id FROM concept_relations r
        JOIN relation_types t ON t.rowid = r.type_rowid
        JOIN concepts s ON s.rowid = r.source_rowid JOIN concepts o ON o.rowid = r.target_rowid'''))


def test_the_general_relation_goes_when_a_subtype_joins_the_pair(tmp_path):
    b, counts = _merge(tmp_path, _concepts('bulgur', 'tabbouleh') + [
        _rel('bulgur', 'tabbouleh', 'meronym_of'),
        _rel('bulgur', 'tabbouleh', 'part_meronym_of'),
    ])
    assert _relations(b) == {('wn-x.bulgur', 'part_meronym_of', 'wn-x.tabbouleh')}
    assert counts == {'concept': 1, 'sense': 0}
    assert b._conflicts['subsumed'] == [{
        'resource_id': 'wn-x', 'kind': 'concept', 'src': 'wn-x.bulgur', 'rel': 'meronym_of',
        'tgt': 'wn-x.tabbouleh', 'by': 'part_meronym_of'}]


def test_two_subtypes_disagree_and_both_stay(tmp_path):
    b, counts = _merge(tmp_path, _concepts('bulgur', 'tabbouleh') + [
        _rel('bulgur', 'tabbouleh', 'meronym_of'),
        _rel('bulgur', 'tabbouleh', 'part_meronym_of'),
        _rel('bulgur', 'tabbouleh', 'substance_meronym_of'),
    ])
    assert _relations(b) == {('wn-x.bulgur', 'part_meronym_of', 'wn-x.tabbouleh'),
                             ('wn-x.bulgur', 'substance_meronym_of', 'wn-x.tabbouleh')}
    assert counts['concept'] == 1


def test_the_general_relation_alone_stays(tmp_path):
    b, counts = _merge(tmp_path, _concepts('a', 'b', 'c') + [
        _rel('a', 'b', 'meronym_of'),
        _rel('a', 'c', 'part_meronym_of'),
    ])
    assert ('wn-x.a', 'meronym_of', 'wn-x.b') in _relations(b)
    assert counts['concept'] == 0


def test_a_subtype_the_other_way_round_does_not_count(tmp_path):
    """a meronym_of b and b part_meronym_of a say different things."""
    b, counts = _merge(tmp_path, _concepts('a', 'b') + [
        _rel('a', 'b', 'meronym_of'),
        _rel('b', 'a', 'part_meronym_of'),
    ])
    assert len(_relations(b)) == 2
    assert counts['concept'] == 0


def test_a_symmetric_relation_goes_whichever_way_its_subtype_is_written(tmp_path):
    b, counts = _merge(tmp_path, _concepts('hot', 'cold') + [
        _rel('hot', 'cold', 'opposite'),
        _rel('cold', 'hot', 'gradable_opposite'),
    ])
    assert {t for _s, t, _o in _relations(b)} == {'gradable_opposite'}
    assert counts['concept'] == 1


def test_hyponymy_is_covered_too(tmp_path):
    b, _counts = _merge(tmp_path, _concepts('dog', 'animal') + [
        _rel('dog', 'animal', 'hyponym_of'),
        _rel('dog', 'animal', 'class_hyponym_of'),
    ])
    assert _relations(b) == {('wn-x.dog', 'class_hyponym_of', 'wn-x.animal')}

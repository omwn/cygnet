"""Tests for storing a relation's finer-grained subtype/subtype_label
(e.g. plWordnet's dc:type="plwn:56" on a relation) alongside its
relation_type.
"""

from conftest import BASE_CONCEPTS, BASE_LEXEMES_AND_SENSES, wn_xml


class TestSynsetRelationSubtype:
    def test_subtype_and_label_stored(self, builder, tmp_path):
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="mero_part" source="cili.i1" target="cili.i2"
    subtype="plwn:56" subtype_label="meronimia">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))
        builder.process_file(wn_a)

        row = builder.cur.execute("""
            SELECT sr.subtype, sr.subtype_label FROM concept_relations sr
            JOIN relation_types rt ON sr.type_rowid = rt.rowid
            WHERE rt.type = 'part_meronym_of'
        """).fetchone()
        assert row == ('plwn:56', 'meronimia')

    def test_relation_stored_once_in_the_registry_direction(self, builder, tmp_path):
        """mero_part(i1, i2) is stored once, as part_meronym_of(i2, i1),
        with its subtype; no inverse is generated."""
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + """\
<ConceptRelation relation_type="mero_part" source="cili.i1" target="cili.i2"
    subtype="plwn:56" subtype_label="meronimia">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))
        builder.process_file(wn_a)

        row = builder.cur.execute("""
            SELECT sr.subtype, sr.subtype_label FROM concept_relations sr
            JOIN relation_types rt ON sr.type_rowid = rt.rowid
        """).fetchall()
        assert len(row) == 1
        source, target = builder.cur.execute(
            'SELECT s.ili, t.ili FROM concept_relations r '
            'JOIN concepts s ON s.rowid = r.source_rowid '
            'JOIN concepts t ON t.rowid = r.target_rowid').fetchone()
        assert (source, target) == ('i2', 'i1')

    def test_no_subtype_is_null(self, builder, tmp_path):
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + """\
<ConceptRelation relation_type="hypernym" source="cili.i2" target="cili.i1">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))
        builder.process_file(wn_a)

        row = builder.cur.execute("""
            SELECT sr.subtype, sr.subtype_label FROM concept_relations sr
            JOIN relation_types rt ON sr.type_rowid = rt.rowid
            WHERE rt.type = 'class_hyponym_of'
        """).fetchone()
        assert row == (None, None)


class TestSenseRelationSubtype:
    def test_subtype_and_label_stored(self, builder, tmp_path):
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<SenseRelation relation_type="antonym" source="sense.dog" target="sense.animal"
    subtype="plwn:99" subtype_label="przeciwstawność">
  <Provenance resource="wn-a" version="1.0"/>
</SenseRelation>
"""))
        builder.process_file(wn_a)

        row = builder.cur.execute("""
            SELECT sr.subtype, sr.subtype_label FROM sense_relations sr
            JOIN relation_types rt ON sr.type_rowid = rt.rowid
            WHERE rt.type = 'antonym'
        """).fetchone()
        assert row == ('plwn:99', 'przeciwstawność')

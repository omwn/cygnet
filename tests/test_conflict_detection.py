"""Tests for duplicate/reversed relation conflict detection in MergeBuilder."""

import logging
from pathlib import Path

from conftest import (
    BASE_CONCEPTS,
    BASE_CONCEPTS_SENSE_REL,
    BASE_LEXEMES_AND_SENSES,
    wn_xml,
)

_WORDNETS_DIR = Path(__file__).parent / 'wordnets'


# ---------------------------------------------------------------------------
# Synset-relation conflict tests
# ---------------------------------------------------------------------------

class TestSynsetRelationConflict:
    def test_reversed_hypernym_is_skipped(self, builder, tmp_path, caplog):
        """
        wn-a states dog class_hyponym_of animal (LMF hypernym).  wn-b then
        states animal class_hyponym_of dog — reversed — which must be
        skipped with a warning.
        """
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="hypernym" source="cili.i1" target="cili.i2">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))

        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<ConceptRelation relation_type="hypernym" source="cili.i2" target="cili.i1">
  <Provenance resource="wn-b" version="1.0"/>
</ConceptRelation>
"""))

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(wn_a)
            builder.process_file(wn_b)

        assert builder.n_rel_conflicts == 1
        assert 'wn-b' in caplog.text
        assert 'class_hyponym_of' in caplog.text
        assert 'cili.i1' in caplog.text
        assert 'cili.i2' in caplog.text

    def test_reversed_hypernym_relation_not_stored(self, builder, tmp_path):
        """The conflicting reversed relation must not be persisted to the DB."""
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="hypernym" source="cili.i1" target="cili.i2">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))
        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<ConceptRelation relation_type="hypernym" source="cili.i2" target="cili.i1">
  <Provenance resource="wn-b" version="1.0"/>
</ConceptRelation>
"""))

        builder.process_file(wn_a)
        builder.process_file(wn_b)

        rows = builder.cur.execute(
            'SELECT source_rowid, target_rowid FROM concept_relations'
        ).fetchall()
        # Exactly one row: wn-a's; no inverse is stored
        assert len(rows) == 1

    def test_symmetric_relation_not_flagged(self, builder, tmp_path, caplog):
        """
        Symmetric relations (antonym at concept level) with both
        directions explicitly asserted should NOT trigger a conflict warning.
        """
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="antonym" source="cili.i1" target="cili.i2">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))
        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<ConceptRelation relation_type="antonym" source="cili.i2" target="cili.i1">
  <Provenance resource="wn-b" version="1.0"/>
</ConceptRelation>
"""))

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(wn_a)
            builder.process_file(wn_b)

        assert builder.n_rel_conflicts == 0

    def test_relation_outside_the_registry_is_not_merged(self, builder, tmp_path, caplog):
        """
        A relation type outside the registry ('other', a resource's own
        dc:type such as plWordnet's "plwn:108") is dropped by the cleaner,
        so neither direction reaches the merge and nothing conflicts.
        """
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="other" source="cili.i1" target="cili.i2">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
<ConceptRelation relation_type="plwn:108" source="cili.i2" target="cili.i1">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(wn_a)

        assert builder.n_rel_conflicts == 0
        assert builder.cur.execute('SELECT COUNT(*) FROM concept_relations').fetchone()[0] == 0

    def test_symmetric_relation_stored_once_lower_rowid_first(self, builder, tmp_path):
        """A symmetric relation stated both ways is one row, from the
        concept with the lower rowid."""
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="similar" source="cili.i2" target="cili.i1">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))
        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<ConceptRelation relation_type="similar" source="cili.i1" target="cili.i2">
  <Provenance resource="wn-b" version="1.0"/>
</ConceptRelation>
"""))
        builder.process_file(wn_a)
        builder.process_file(wn_b)
        rows = builder.cur.execute(
            'SELECT source_rowid, target_rowid FROM concept_relations').fetchall()
        assert len(rows) == 1
        assert rows[0][0] < rows[0][1]

    def test_no_conflict_on_normal_relations(self, builder, tmp_path, caplog):
        """Single-source wordnet with correct hypernym should produce zero conflicts."""
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS + BASE_LEXEMES_AND_SENSES + """\
<ConceptRelation relation_type="hypernym" source="cili.i1" target="cili.i2">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""))

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(wn_a)

        assert builder.n_rel_conflicts == 0


# ---------------------------------------------------------------------------
# Sense-relation conflict tests
# ---------------------------------------------------------------------------

class TestSenseRelationConflict:
    def test_duplicate_antonym_silently_ignored(self, builder, tmp_path, caplog):
        """
        antonym is symmetric, stored once with the lower sense rowid first.
        wn-a states antonym(run, running); wn-b states antonym(running, run)
        — the same relation, silently ignored.
        """
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS_SENSE_REL + """\
<SenseRelation relation_type="antonym" source="sense.run" target="sense.running">
  <Provenance resource="wn-a" version="1.0"/>
</SenseRelation>
"""))
        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<SenseRelation relation_type="antonym" source="sense.running" target="sense.run">
  <Provenance resource="wn-b" version="1.0"/>
</SenseRelation>
"""))

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(wn_a)
            builder.process_file(wn_b)

        assert builder.n_rel_conflicts == 0

    def test_reversed_metaphor_not_stored(self, builder, tmp_path):
        """The conflicting reversed sense relation must not be persisted."""
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS_SENSE_REL + """\
<SenseRelation relation_type="metaphor" source="sense.run" target="sense.running">
  <Provenance resource="wn-a" version="1.0"/>
</SenseRelation>
"""))
        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<SenseRelation relation_type="metaphor" source="sense.running" target="sense.run">
  <Provenance resource="wn-b" version="1.0"/>
</SenseRelation>
"""))

        builder.process_file(wn_a)
        builder.process_file(wn_b)

        rows = builder.cur.execute(
            'SELECT source_rowid, target_rowid FROM sense_relations'
        ).fetchall()
        # wn-a's metaphor_of(run, running) only: no inverse is stored
        assert len(rows) == 1

    def test_symmetric_antonym_not_flagged(self, builder, tmp_path, caplog):
        """
        antonym is symmetric (inv == rel_type); both directions being explicitly
        asserted should not trigger a conflict warning.
        """
        wn_a = tmp_path / 'wn-a.xml'
        wn_a.write_text(wn_xml('wn-a', BASE_CONCEPTS_SENSE_REL + """\
<SenseRelation relation_type="antonym" source="sense.run" target="sense.running">
  <Provenance resource="wn-a" version="1.0"/>
</SenseRelation>
"""))
        wn_b = tmp_path / 'wn-b.xml'
        wn_b.write_text(wn_xml('wn-b', """\
<SenseRelation relation_type="antonym" source="sense.running" target="sense.run">
  <Provenance resource="wn-b" version="1.0"/>
</SenseRelation>
"""))

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(wn_a)
            builder.process_file(wn_b)

        assert builder.n_rel_conflicts == 0

# ---------------------------------------------------------------------------
# Integration tests using the shared test wordnet files
# ---------------------------------------------------------------------------

class TestWordnetFiles:
    def test_wn_en_loads_cleanly(self, builder):
        """wn-en.cyg alone produces no conflicts."""
        builder.process_file(_WORDNETS_DIR / 'wn-en.cyg')
        assert builder.n_rel_conflicts == 0

    def test_wn_en_plus_fr_loads_cleanly(self, builder):
        """wn-en + wn-fr: French sense references an ILI from wn-en — no conflicts."""
        builder.process_file(_WORDNETS_DIR / 'wn-en.cyg')
        builder.process_file(_WORDNETS_DIR / 'wn-fr.cyg')
        assert builder.n_rel_conflicts == 0

    def test_wn_en_plus_fr_merges_dog_concept(self, builder):
        """After merging, the dog concept (cili.i3) has senses in both en and fr."""
        builder.process_file(_WORDNETS_DIR / 'wn-en.cyg')
        builder.process_file(_WORDNETS_DIR / 'wn-fr.cyg')

        dog_rowid = builder.cur.execute(
            "SELECT rowid FROM concepts WHERE ili = 'i3'"
        ).fetchone()[0]
        lang_codes = {
            row[0] for row in builder.cur.execute(
                """SELECT l.code FROM senses s
                   JOIN lexemes e ON s.lexeme_rowid = e.rowid
                   JOIN languages l ON e.language_rowid = l.rowid
                   WHERE s.concept_rowid = ?""",
                (dog_rowid,),
            )
        }
        assert lang_codes == {'en', 'fr'}

    def test_wn_bad_triggers_conflict(self, builder, caplog):
        """wn-bad.cyg asserts a reversed hyponymy relation that conflicts with wn-en.cyg."""
        builder.process_file(_WORDNETS_DIR / 'wn-en.cyg')

        with caplog.at_level(logging.WARNING, logger='synthesise'):
            builder.process_file(_WORDNETS_DIR / 'wn-bad.cyg')

        assert builder.n_rel_conflicts == 1
        assert 'wn-bad' in caplog.text
        assert 'class_hyponym_of' in caplog.text

    def test_wn_bad_conflict_not_stored(self, builder):
        """The reversed relation from wn-bad.cyg must not be persisted."""
        builder.process_file(_WORDNETS_DIR / 'wn-en.cyg')
        builder.process_file(_WORDNETS_DIR / 'wn-bad.cyg')

        # wn-en: 2 class_hyponym_of + 2 similar, each stored once
        count = builder.cur.execute(
            'SELECT COUNT(*) FROM concept_relations'
        ).fetchone()[0]
        assert count == 4

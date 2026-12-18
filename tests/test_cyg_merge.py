"""Tests for MergeBuilder.process_cyg_file(): merging the .cyg files Step 1
makes of WN-LMF sources (tests/wordnets/lmf-xx.xml, cleaned as conftest's
as_cyg() does, its test language 'xx' written as 'fi'), CILI's cili.cyg
and a translation file of machine-translated glosses (Step 4)."""

import json
import sqlite3
from pathlib import Path

import pytest
from conftest import build_test_db

from cygnet_build.cili import write_cili_cyg
from cygnet_build.format import cyg
from cygnet_build.merge import MergeBuilder, root_tag, shared_concept_ids
from cygnet_build.mtg import SourceGloss, Translation, select_translations, write_translations

_WORDNETS_DIR = Path(__file__).parent / 'wordnets'


@pytest.fixture(scope='module')
def dbs(tmp_path_factory):
    """wn-en then lmf-xx merged into one DB; returns a connection to it with
    the provenance attached as p."""
    build_dir = tmp_path_factory.mktemp('cyg_merge')
    db_path, prov_path = build_dir / 'cygnet.db', build_dir / 'provenance.db'
    build_test_db(db_path, prov_path, [_WORDNETS_DIR / 'wn-en.cyg', _WORDNETS_DIR / 'lmf-xx.xml'])
    conn = sqlite3.connect(str(db_path))
    conn.execute(f"ATTACH '{prov_path}' AS p")
    return conn


def _concept(conn, ili):
    return conn.execute('SELECT rowid FROM concepts WHERE ili = ?', (ili,)).fetchone()[0]


def _senses_of(conn, lemma, lang='fi'):
    """(concept rowid, sense rowid) of every sense of *lemma* in *lang*."""
    return conn.execute('''
        SELECT s.concept_rowid, s.rowid FROM senses s
        JOIN lexemes x ON x.rowid = s.lexeme_rowid
        JOIN wordforms f ON f.lexeme_rowid = x.rowid AND f.rank = 0
        JOIN languages l ON l.rowid = x.language_rowid
        WHERE f.form = ? AND l.code = ?''', (lemma, lang)).fetchall()


def _prov(conn, table, rowid):
    return conn.execute('''
        SELECT pr.code, pv.version, pv.original_id FROM p.provenance pv
        JOIN p.prov_tables pt ON pt.rowid = pv.table_rowid
        JOIN p.prov_resources pr ON pr.rowid = pv.resource_rowid
        WHERE pt.name = ? AND pv.item_rowid = ? ORDER BY pv.rowid''', (table, rowid)).fetchall()


def _relations(conn, table, source_rowid):
    return conn.execute(f'''
        SELECT rt.type, r.target_rowid, r.subtype, r.subtype_label FROM {table} r
        JOIN relation_types rt ON rt.rowid = r.type_rowid
        WHERE r.source_rowid = ? ORDER BY rt.type''', (source_rowid,)).fetchall()


class TestInput:
    def test_root_tag_reads_only_the_root(self, tmp_path):
        assert root_tag(_WORDNETS_DIR / 'lmf-xx.xml') == 'LexicalResource'
        assert root_tag(_WORDNETS_DIR / 'wn-en.cyg') == 'CygnetResource'

    def test_the_merge_reads_cyg_only(self, tmp_path):
        builder = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        with pytest.raises(ValueError, match='.cyg only'):
            builder.process_file(_WORDNETS_DIR / 'lmf-xx.xml')


class TestSchema:
    def test_build_info_has_the_schema_version(self, dbs):
        assert dbs.execute('SELECT schema_version FROM build_info').fetchone()[0] == 2
        assert dbs.execute('SELECT schema_version FROM p.build_info').fetchone()[0] == 2

    def test_relation_types_carry_the_registry_hierarchy(self, dbs):
        rows = dict(dbs.execute('''
            SELECT t.type, p.type FROM relation_types t
            LEFT JOIN relation_types p ON p.rowid = t.parent_rowid'''))
        assert rows['class_hyponym_of'] == 'hyponym_of'
        assert rows['part_meronym_of'] == 'meronym_of'
        assert rows['hyponym_of'] is None
        symmetric = {t for (t,) in dbs.execute('SELECT type FROM relation_types WHERE symmetric')}
        assert {'similar', 'antonym', 'opposite'} <= symmetric
        assert 'class_hyponym_of' not in symmetric


class TestResource:
    def test_cyg_header_becomes_the_resource(self, dbs):
        row = dbs.execute('''
            SELECT r.version, r.label, l.code, r.url, r.licence, r.licence_url, r.email, r.citation
            FROM resources r JOIN languages l ON l.rowid = r.language_rowid
            WHERE r.code = 'lmf-xx' ''').fetchone()
        assert row == ('1.0', 'Test LMF WordNet', 'fi', 'https://example.org/lmf-xx',
                       'CC BY 4.0', 'https://creativecommons.org/licenses/by/4.0/',
                       'x@example.org', 'Bond, F. 2026. A test LMF wordnet.')


class TestConcepts:
    def test_shared_ili_joins_the_existing_concept(self, dbs):
        assert dbs.execute("SELECT COUNT(*) FROM concepts WHERE ili = 'i3'").fetchone()[0] == 1
        # the concept came from wn-en; lmf-xx only leaves its id for it
        assert all(code == 'wn-en' for code, _v, _o in _prov(dbs, 'concepts', _concept(dbs, 'i3')))
        assert _prov(dbs, 'concept_ids', _concept(dbs, 'i3')) == [('lmf-xx', '1.0', 'xx-dog')]

    def test_new_ili_creates_a_concept_with_provenance(self, dbs):
        rowid = _concept(dbs, 'i10')
        assert _prov(dbs, 'concepts', rowid) == [('lmf-xx', '1.0', 'xx-cat')]
        assert dbs.execute('SELECT class FROM concepts WHERE rowid = ?', (rowid,)).fetchone()[0] == 'noun'

    def test_concept_without_ili_is_a_local_concept(self, dbs):
        (concept_rowid, _sense), = _senses_of(dbs, 'aave')
        assert dbs.execute('SELECT ili FROM concepts WHERE rowid = ?', (concept_rowid,)).fetchone()[0] is None
        assert _prov(dbs, 'concepts', concept_rowid) == [('lmf-xx', '1.0', 'xx-ghost')]


class TestLexemesAndSenses:
    def test_lemma_wordforms_and_pronunciation(self, dbs):
        (concept_rowid, sense_rowid), = _senses_of(dbs, 'koira')
        assert concept_rowid == _concept(dbs, 'i3')
        lexeme_rowid = dbs.execute('SELECT lexeme_rowid FROM senses WHERE rowid = ?',
                                   (sense_rowid,)).fetchone()[0]
        forms = dbs.execute('SELECT form, rank FROM wordforms WHERE lexeme_rowid = ? ORDER BY rank',
                            (lexeme_rowid,)).fetchall()
        assert forms == [('koira', 0), ('koirat', 1)]
        prons = dbs.execute('''
            SELECT p.variety, p.pronunciation FROM pronunciations p
            JOIN wordforms f ON f.rowid = p.wordform_rowid WHERE f.lexeme_rowid = ?''',
            (lexeme_rowid,)).fetchall()
        assert prons == [('xx', 'ˈkoi̯rɑ')]

    def test_absorbed_entry_ids_are_the_lexemes_provenance(self, dbs):
        (_concept_rowid, sense_rowid), = _senses_of(dbs, 'koira')
        lexeme_rowid = dbs.execute('SELECT lexeme_rowid FROM senses WHERE rowid = ?',
                                   (sense_rowid,)).fetchone()[0]
        ids = [original for _c, _v, original in _prov(dbs, 'lexemes', lexeme_rowid)]
        assert ids[0] == 'xx-koira-n' and 'xx-koira-n-dup' in ids
        assert _prov(dbs, 'senses', sense_rowid)[0] == ('lmf-xx', '1.0', 'xx-koira-n-1')

    def test_dangling_sense_skipped_unlexicalized_kept_outside_a_mul_release(self, dbs):
        assert _senses_of(dbs, 'orpo') == []
        (concept_rowid, _s), = _senses_of(dbs, 'gap')
        assert concept_rowid == _concept(dbs, 'i2')


class TestGlosses:
    def test_gloss_language_defaults_to_the_lexicon(self, dbs):
        rows = dbs.execute('''
            SELECT l.code, d.gloss FROM glosses d
            JOIN languages l ON l.rowid = d.language_rowid
            WHERE d.concept_rowid = ? ORDER BY l.code''', (_concept(dbs, 'i3'),)).fetchall()
        assert ('fi', 'kotieläin, joka haukkuu') in rows

    def test_english_gloss_joins_the_existing_one(self, dbs):
        """The first gloss per (concept, language) wins; a later one only
        adds its provenance to it."""
        rows = dbs.execute('''
            SELECT d.rowid, pr.code FROM glosses d
            JOIN languages l ON l.rowid = d.language_rowid
            JOIN p.provenance pv ON pv.item_rowid = d.rowid
            JOIN p.prov_tables pt ON pt.rowid = pv.table_rowid AND pt.name = 'glosses'
            JOIN p.prov_resources pr ON pr.rowid = pv.resource_rowid
            WHERE d.concept_rowid = ? AND l.code = 'en' ORDER BY pv.rowid''',
            (_concept(dbs, 'i3'),)).fetchall()
        assert len({rowid for rowid, _code in rows}) == 1
        assert [code for _rowid, code in rows] == ['wn-en', 'lmf-xx']


class TestExamples:
    def test_sense_examples_with_and_without_offsets(self, dbs):
        """An example belongs to a sense through its annotations; one in
        which the sense's word is not found ('Se on eläin.') is not merged."""
        (_concept_rowid, sense_rowid), = _senses_of(dbs, 'koira')
        examples = dbs.execute('''
            SELECT DISTINCT e.rowid, e.example FROM examples e
            JOIN example_annotations a ON a.example_rowid = e.rowid
            WHERE a.sense_rowid = ? ORDER BY e.rowid''', (sense_rowid,)).fetchall()
        texts = [text for _r, text in examples]
        assert {'Koira haukkuu.', 'Iso koira juoksee.'} <= set(texts)
        assert 'Se on eläin.' not in texts
        spans = {
            text: dbs.execute('''SELECT start_offset, end_offset, sense_rowid
                                 FROM example_annotations WHERE example_rowid = ?''',
                              (rowid,)).fetchall()
            for rowid, text in examples
        }
        assert spans['Koira haukkuu.'] == [(0, 5, sense_rowid)]
        assert spans['Iso koira juoksee.'] == [(4, 9, sense_rowid)]

    def test_every_example_has_an_annotation(self, dbs):
        assert dbs.execute('''SELECT COUNT(*) FROM examples WHERE rowid NOT IN
                              (SELECT example_rowid FROM example_annotations)''').fetchone()[0] == 0
        assert dbs.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'sense_examples'"
                           ).fetchone()[0] == 0

    def test_concept_example_is_not_merged(self, dbs):
        assert dbs.execute("SELECT COUNT(*) FROM examples WHERE example LIKE '%synsetille%'"
                           ).fetchone()[0] == 0


class TestRelations:
    def test_relation_stored_once_without_an_inverse(self, dbs):
        dog, animal = _concept(dbs, 'i3'), _concept(dbs, 'i2')
        assert ('class_hyponym_of', animal, None, None) in _relations(dbs, 'concept_relations', dog)
        assert [r for r in _relations(dbs, 'concept_relations', animal) if r[1] == dog] == []

    def test_types_outside_the_registry_are_not_merged(self, dbs):
        types = {t for (t,) in dbs.execute('''SELECT DISTINCT rt.type FROM concept_relations r
                                              JOIN relation_types rt ON rt.rowid = r.type_rowid''')}
        assert not types & {'pet', 'other', 'diminutive', 'hypernym', 'hyponym'}

    def test_lmf_relation_is_stored_in_the_registry_direction(self, dbs):
        """'cat holo_part animal' in the file is 'cat part_meronym_of animal'."""
        cat, animal = _concept(dbs, 'i10'), _concept(dbs, 'i2')
        assert ('part_meronym_of', animal, None, None) in _relations(dbs, 'concept_relations', cat)

    def test_relation_to_unknown_concept_is_skipped(self, dbs):
        rels = _relations(dbs, 'concept_relations', _concept(dbs, 'i3'))
        assert len([r for r in rels if r[0] == 'class_hyponym_of']) == 1

    def test_symmetric_sense_relation_stored_once_lower_rowid_first(self, dbs):
        (_d, koira), = _senses_of(dbs, 'koira')
        (_c, kissa), = _senses_of(dbs, 'kissa')
        rows = dbs.execute('''SELECT r.source_rowid, r.target_rowid FROM sense_relations r
                              JOIN relation_types rt ON rt.rowid = r.type_rowid
                              WHERE rt.type = 'antonym' ''').fetchall()
        assert [r for r in rows if set(r) == {koira, kissa}] == [(min(koira, kissa), max(koira, kissa))]


    def test_derivation_is_merged_as_its_subtype(self, dbs):
        """lmf-xx's 'kissa derivation koira' (lemmas differ) is a
        morphological derivation: stored once, lower rowid first, under
        the derivation type."""
        (_d, koira), = _senses_of(dbs, 'koira')
        (_c, kissa), = _senses_of(dbs, 'kissa')
        rows = dbs.execute('''SELECT rt.type, p.type, r.source_rowid, r.target_rowid
                              FROM sense_relations r
                              JOIN relation_types rt ON rt.rowid = r.type_rowid
                              JOIN relation_types p ON p.rowid = rt.parent_rowid
                              WHERE p.type = 'derivation' ''').fetchall()
        assert rows == [('morphological_derivation', 'derivation', min(koira, kissa), max(koira, kissa))]


_MUL_HEADER = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<!DOCTYPE LexicalResource SYSTEM "https://globalwordnet.github.io/schemas/WN-LMF-1.4.dtd">\n'
               '<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">\n')

_MUL_CONCEPTS = _MUL_HEADER + """<Lexicon id="kin" label="Kin concepts" language="mul" email="e" license="l" version="0.2" url="u">
  <LexicalEntry id="kin-dummy"><Lemma writtenForm="x" partOfSpeech="n"/><Sense id="kin-dummy-s" synset="kin-Fa" lexicalized="false"/></LexicalEntry>
  <Synset id="kin-Fa" ili="in" partOfSpeech="n" lexicalized="false" dc:identifier="k:Fa">
    <Definition language="en">father</Definition>
  </Synset>
  <Synset id="kin-Mo" ili="in" partOfSpeech="n" lexicalized="false" dc:identifier="k:Mo">
    <Definition language="en">mother</Definition>
    <SynsetRelation relType="antonym" target="kin-Fa"/>
  </Synset>
</Lexicon>
</LexicalResource>
"""

_MUL_MEMBER = _MUL_HEADER + """<Lexicon id="kin-fi" label="Kin Finnish" language="fi" email="e" license="l" version="0.2" url="u">
  <Requires ref="kin" version="0.2"/>
  <LexicalEntry id="kin-fi-isa"><Lemma writtenForm="isä" partOfSpeech="n"/><Sense id="kin-fi-isa-1" synset="kin-fi-Fa"/></LexicalEntry>
  <LexicalEntry id="kin-fi-aiti"><Lemma writtenForm="äiti" partOfSpeech="n"/><Sense id="kin-fi-aiti-1" synset="kin-fi-Mo"/></LexicalEntry>
  <Synset id="kin-fi-Fa" ili="" partOfSpeech="n" dc:identifier="k:Fa"/>
  <Synset id="kin-fi-Mo" ili="" partOfSpeech="n" dc:identifier="k:Mo"/>
</Lexicon>
</LexicalResource>
"""


class TestMulRelease:
    """A concepts file (language mul) and a member share concepts by
    Concept@identifier, so the member's senses land on the concepts file's
    concepts, which carry the glosses."""

    @pytest.fixture(scope='class')
    def mul_db(self, tmp_path_factory):
        d = tmp_path_factory.mktemp('mul')
        (d / 'kin-0.2.xml').write_text(_MUL_CONCEPTS, encoding='utf-8')
        (d / 'kin-fi-0.2.xml').write_text(_MUL_MEMBER, encoding='utf-8')
        build_test_db(d / 'c.db', d / 'p.db', [d / 'kin-0.2.xml', d / 'kin-fi-0.2.xml'])
        conn = sqlite3.connect(str(d / 'c.db'))
        conn.execute(f"ATTACH '{d / 'p.db'}' AS p")
        return conn

    def test_member_senses_share_the_concepts(self, mul_db):
        rows = mul_db.execute('''
            SELECT f.form, d.gloss FROM senses s
            JOIN lexemes x ON x.rowid = s.lexeme_rowid
            JOIN wordforms f ON f.lexeme_rowid = x.rowid AND f.rank = 0
            JOIN glosses d ON d.concept_rowid = s.concept_rowid
            ORDER BY f.form''').fetchall()
        assert rows == [('isä', 'father'), ('äiti', 'mother')]
        assert mul_db.execute("SELECT COUNT(*) FROM concepts").fetchone()[0] == 2

    def test_placeholder_of_the_concepts_file_is_skipped(self, mul_db):
        forms = {row[0] for row in mul_db.execute("SELECT form FROM wordforms")}
        assert 'x' not in forms

    def test_concept_provenance_names_the_concepts_file(self, mul_db):
        rows = _prov(mul_db, 'concepts', mul_db.execute(
            "SELECT concept_rowid FROM glosses WHERE gloss = 'father'").fetchone()[0])
        assert rows == [('kin', '0.2', 'kin-Fa')]

    def test_the_concepts_file_counts_its_concepts(self, mul_db):
        """It has no senses, so its concepts are counted from its concepts."""
        counts = {code: (concepts, senses) for code, concepts, senses in mul_db.execute(
            'SELECT code, concept_count, sense_count FROM resources')}
        assert counts['kin'] == (2, 0)
        assert counts['kin-fi'] == (2, 2)

    def test_the_concepts_file_has_a_summary(self, mul_db):
        db_file = Path(mul_db.execute('PRAGMA database_list').fetchone()[2])
        summary = json.loads((db_file.parent / 'summaries' / 'kin.json').read_text(encoding='utf-8'))
        assert summary['classStats'] == [{'class': 'noun', 'count': 2, 'iliCount': 0}]
        # a symmetric relation is stored once, and counted once
        assert [(r['type'], r['count']) for r in summary['conceptRelations']] == [('opposite', 1)]
        assert summary['examples'] == [] and summary['exampleCount'] == 0
        assert summary['glossCount'] == 2


# A release that holds the concepts alone: 'Pa' has an ILI, the others none.
_LINK_CONCEPTS = _MUL_HEADER + """<Lexicon id="kin" label="Kin concepts" language="mul" email="e" license="l" version="0.2" url="u">
  <LexicalEntry id="kin-dummy"><Lemma writtenForm="x" partOfSpeech="n"/><Sense id="kin-dummy-s" synset="kin-Fa" lexicalized="false"/></LexicalEntry>
  <Synset id="kin-Fa" ili="in" partOfSpeech="n" lexicalized="false" dc:identifier="k:Fa">
    <Definition language="en">father</Definition>
  </Synset>
  <Synset id="kin-Mo" ili="in" partOfSpeech="n" lexicalized="false" dc:identifier="k:Mo">
    <Definition language="en">mother</Definition>
  </Synset>
  <Synset id="kin-Pa" ili="i2" partOfSpeech="n" lexicalized="false" dc:identifier="k:Pa">
    <Definition language="en">parent</Definition>
  </Synset>
</Lexicon>
</LexicalResource>
"""

# A wordnet outside the release: it names 'Fa' (with a gloss of its own)
# and 'Pa'; 'Mo' it has under an ILI of its own; and one concept's
# identifier is not a concept's of the release.
_LINKED = _MUL_HEADER + """<Lexicon id="wn-cs" label="Czech" language="cs" email="e" license="l" version="1.0" url="u">
  <LexicalEntry id="wn-cs-otec"><Lemma writtenForm="otec" partOfSpeech="n"/><Sense id="wn-cs-otec-1" synset="wn-cs-Fa"/></LexicalEntry>
  <LexicalEntry id="wn-cs-rodic"><Lemma writtenForm="rodič" partOfSpeech="n"/><Sense id="wn-cs-rodic-1" synset="wn-cs-Pa"/></LexicalEntry>
  <LexicalEntry id="wn-cs-matka"><Lemma writtenForm="matka" partOfSpeech="n"/><Sense id="wn-cs-matka-1" synset="wn-cs-Mo"/></LexicalEntry>
  <LexicalEntry id="wn-cs-pes"><Lemma writtenForm="pes" partOfSpeech="n"/><Sense id="wn-cs-pes-1" synset="wn-cs-dog"/></LexicalEntry>
  <Synset id="wn-cs-Fa" ili="" partOfSpeech="n" dc:identifier="k:Fa">
    <Definition>mužský rodič</Definition>
  </Synset>
  <Synset id="wn-cs-Pa" ili="" partOfSpeech="n" dc:identifier="k:Pa"/>
  <Synset id="wn-cs-Mo" ili="i3" partOfSpeech="n" dc:identifier="k:Mo">
    <Definition>ženský rodič</Definition>
  </Synset>
  <Synset id="wn-cs-dog" ili="" partOfSpeech="n" dc:identifier="other:dog">
    <Definition>psovitá šelma</Definition>
  </Synset>
</Lexicon>
</LexicalResource>
"""


class TestLinkedWordnet:
    """A wordnet outside a multi-lexicon release joins the release's
    concepts by identifier, so a release may hold the concepts alone."""

    @pytest.fixture(scope='class')
    def files(self, tmp_path_factory):
        d = tmp_path_factory.mktemp('linked')
        (d / 'kin-0.2.xml').write_text(_LINK_CONCEPTS, encoding='utf-8')
        (d / 'wn-cs-1.0.xml').write_text(_LINKED, encoding='utf-8')
        return d

    @pytest.fixture(scope='class')
    def linked_db(self, files):
        build_test_db(files / 'c.db', files / 'p.db', [files / 'kin-0.2.xml', files / 'wn-cs-1.0.xml'])
        conn = sqlite3.connect(str(files / 'c.db'))
        conn.execute(f"ATTACH '{files / 'p.db'}' AS p")
        return conn

    def _glosses(self, conn, lemma):
        (concept, _sense), = _senses_of(conn, lemma, 'cs')
        return {row[0] for row in conn.execute(
            'SELECT gloss FROM glosses WHERE concept_rowid = ?', (concept,))}

    def test_index_names_the_shared_concepts(self, files, linked_db):
        cyg_dir = files / 'cyg'
        shared = shared_concept_ids([cyg_dir / 'kin-0.2.cyg', cyg_dir / 'wn-cs-1.0.cyg'])
        assert shared == {'k:Fa': 'kin.kin-Fa', 'k:Mo': 'kin.kin-Mo', 'k:Pa': 'cili.i2'}

    def test_words_join_the_release_concepts(self, linked_db):
        # 'Pa' has no gloss in the wordnet: it takes the release's
        assert self._glosses(linked_db, 'rodič') == {'parent'}
        assert linked_db.execute("SELECT COUNT(*) FROM concepts").fetchone()[0] == 5

    def test_own_gloss_of_a_shared_concept_is_kept(self, linked_db):
        assert self._glosses(linked_db, 'otec') == {'father', 'mužský rodič'}

    def test_linking_does_not_depend_on_merge_order(self, files, linked_db):
        build_test_db(files / 'r.db', files / 'rp.db',
                      [files / 'wn-cs-1.0.xml', files / 'kin-0.2.xml'])
        reversed_db = sqlite3.connect(str(files / 'r.db'))
        for lemma in ('otec', 'rodič', 'matka'):
            assert self._glosses(reversed_db, lemma) == self._glosses(linked_db, lemma)

    def test_own_ili_wins(self, linked_db):
        (concept, _sense), = _senses_of(linked_db, 'matka', 'cs')
        assert concept == _concept(linked_db, 'i3')
        assert self._glosses(linked_db, 'matka') == {'ženský rodič'}

    def test_other_identifier_is_left_alone(self, linked_db):
        assert self._glosses(linked_db, 'pes') == {'psovitá šelma'}


_CILI_TSV = ('ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n'
             'i1\t1\t\tpwn-3.0:00001740-n\tthat which is perceived\n'
             'i2\t1\t\tpwn-3.0:00015388-n\ta living  organism\n'
             'i3\t1\t\tpwn-3.0:02084071-n\ta member of the genus Canis\n'
             'i50\t0\ti3\tpwn-3.0:02084072-n\t\n')
# (concept, source text, translation)
_MTG = [('cili.i3', 'haukkuva lemmikki', 'a barking pet'),
        ('lmf-xx.xx-ghost', 'paikallinen käsite', 'a local concept'),
        ('cili.i9999', 'tuntematon', 'unknown concept')]


class TestCiliAndMtg:
    """cili.cyg first and the translations last, around the wordnets."""

    @pytest.fixture(scope='class')
    def db(self, tmp_path_factory):
        d = tmp_path_factory.mktemp('cili_mtg')
        (d / 'cili.tsv').write_text(_CILI_TSV, encoding='utf-8')
        write_cili_cyg(d / 'cili.tsv', d / 'cili.cyg', {'i3': [[12, 20, 'xx-koira-n-1']]})
        mtg = d / 'translations.cyg.gz'
        write_translations(mtg, [SourceGloss(c, 'fi', t) for c, t, _e in _MTG],
                           {('fi', c, t): Translation(e, 'm') for c, t, e in _MTG}, 'm')
        build_test_db(d / 'c.db', d / 'p.db',
                      [d / 'cili.cyg', _WORDNETS_DIR / 'lmf-xx.xml', mtg])
        conn = sqlite3.connect(str(d / 'c.db'))
        conn.execute(f"ATTACH '{d / 'p.db'}' AS p")
        return conn

    def test_cili_concepts_and_glosses_attributed_to_cili(self, db):
        """With the PWN 3.0 synset id CILI gives as their origin as the
        original id; there is no PWN resource."""
        rowid = _concept(db, 'i2')
        assert _prov(db, 'concepts', rowid) == [('cili', '1.0', '00015388-n')]
        glosses = db.execute('''SELECT d.rowid, d.gloss FROM glosses d
            JOIN languages l ON l.rowid = d.language_rowid
            WHERE d.concept_rowid = ? AND l.code = 'en' ''', (rowid,)).fetchall()
        assert [text for _r, text in glosses] == ['a living organism']
        assert _prov(db, 'glosses', glosses[0][0]) == [('cili', '1.0', '00015388-n')]
        # i50 has no gloss in the TSV, so cascade_delete() removed it
        assert db.execute("SELECT COUNT(*) FROM concepts WHERE ili = 'i50'").fetchone()[0] == 0

    def test_cili_is_a_resource_without_a_language(self, db):
        row = db.execute("SELECT language_rowid, licence, concept_count FROM resources "
                         "WHERE code = 'cili'").fetchone()
        assert row[0] is None and row[1] == 'CC BY 4.0' and row[2] >= 3

    def test_a_concept_that_joins_another_leaves_its_id(self, db):
        rowid = _concept(db, 'i3')
        assert _prov(db, 'concepts', rowid) == [('cili', '1.0', '02084071-n')]
        assert _prov(db, 'concept_ids', rowid) == [('lmf-xx', '1.0', 'xx-dog')]

    def test_a_concept_brought_in_is_recorded_once(self, db):
        local = [rowid for (rowid,) in db.execute('SELECT rowid FROM concepts WHERE ili IS NULL')]
        assert local
        for rowid in local:
            assert len(_prov(db, 'concepts', rowid)) == 1 and _prov(db, 'concept_ids', rowid) == []

    def test_a_wordnet_gloss_of_another_text_joins_cilis(self, db):
        """CILI's English gloss is kept before lmf-xx's and mtg's
        (ENGLISH_GLOSS_PRIORITY).  Theirs have other texts: lmf-xx's is
        recorded as its provenance all the same, mtg's machine translation
        is dropped."""
        rows = db.execute('''SELECT pr.code FROM glosses d
            JOIN languages l ON l.rowid = d.language_rowid
            JOIN p.provenance pv ON pv.item_rowid = d.rowid
            JOIN p.prov_tables pt ON pt.rowid = pv.table_rowid AND pt.name = 'glosses'
            JOIN p.prov_resources pr ON pr.rowid = pv.resource_rowid
            WHERE d.concept_rowid = ? AND l.code = 'en' ORDER BY pv.rowid''',
            (_concept(db, 'i3'),)).fetchall()
        assert [c for (c,) in rows] == ['cili', 'lmf-xx']

    def test_glosstag_annotation_resolves_once_its_wordnet_is_merged(self, db):
        (_s, koira), = _senses_of(db, 'koira')
        rows = db.execute('''SELECT a.start_offset, a.end_offset, a.sense_rowid
            FROM gloss_annotations a JOIN glosses d ON d.rowid = a.gloss_rowid
            WHERE d.concept_rowid = ?''', (_concept(db, 'i3'),)).fetchall()
        assert rows == [(12, 20, koira)]

    def test_translation_files_are_one_resource_that_is_not_a_wordnet(self, tmp_path):
        """The translation file is one resource, mtg, which the manifest's wordnet count leaves out."""
        write_cili_cyg_from = tmp_path / 'cili.tsv'
        write_cili_cyg_from.write_text(_CILI_TSV, encoding='utf-8')
        write_cili_cyg(write_cili_cyg_from, tmp_path / 'cili.cyg', {})
        files = [tmp_path / 'cili.cyg', _WORDNETS_DIR / 'lmf-xx.xml']
        path = tmp_path / 'translations.cyg.gz'
        write_translations(path, [SourceGloss(c, 'fi', t) for c, t, _e in _MTG],
                           {('fi', c, t): Translation(e, 'm') for c, t, e in _MTG}, 'm')
        files.append(path)
        build_test_db(tmp_path / 'c.db', tmp_path / 'p.db', files)
        conn = sqlite3.connect(str(tmp_path / 'c.db'))
        codes = sorted(c for (c,) in conn.execute('SELECT code FROM resources'))
        assert codes == ['cili', 'lmf-xx', 'mtg']
        builder = MergeBuilder.__new__(MergeBuilder)
        builder.cur = conn.cursor()
        builder.write_manifest(tmp_path / 'data', '1')
        manifest = json.loads((tmp_path / 'data' / 'manifest.json').read_text())
        assert manifest['stats']['wordnets'] == 1

    def test_mtg_glosses_land_with_translated_from(self, db):
        rows = db.execute('''SELECT c.ili, d.gloss, l2.code FROM glosses d
            JOIN concepts c ON c.rowid = d.concept_rowid
            JOIN languages l ON l.rowid = d.language_rowid
            LEFT JOIN languages l2 ON l2.rowid = d.translated_from_rowid
            JOIN p.provenance pv ON pv.item_rowid = d.rowid
            JOIN p.prov_tables pt ON pt.rowid = pv.table_rowid AND pt.name = 'glosses'
            JOIN p.prov_resources pr ON pr.rowid = pv.resource_rowid AND pr.code = 'mtg'
            ORDER BY c.ili''').fetchall()
        # cili.i3 already has an English gloss, CILI's, ranked before mtg's,
        # whose other text is dropped; the local concept gets the translation
        assert [(ili, text, src) for ili, text, src in rows if ili is None] == [
            (None, 'a local concept', 'fi')]
        assert not any(ili == 'i3' for ili, _t, _s in rows)


def test_the_merge_reads_the_one_translation_file(tmp_path):
    """Of translations.cyg.gz, the merge takes only the translations of the
    build's glosses as they are now: not one of a gloss whose text has
    changed, nor one of a wordnet not in the build."""
    d = tmp_path / 'cyg'
    d.mkdir()
    cyg.write_cyg(d / 'fw-1.cyg', cyg.Header('fw', 'F', '1', 'fi'), [
        cyg.Concept('fw.c1', 'noun'), cyg.Concept('fw.c2', 'noun'),
        cyg.Gloss('fw.c1', 'fi', 'koira'), cyg.Gloss('fw.c2', 'fi', 'uusi teksti')])
    old = [SourceGloss('fw.c1', 'fi', 'koira'), SourceGloss('fw.c2', 'fi', 'vanha teksti'),
           SourceGloss('gone.c9', 'fi', 'kissa')]
    write_translations(d / 'translations.cyg.gz', old,
                       {g.key: Translation(f'EN {g.text}', 'm') for g in old}, 'm')
    selected = select_translations(d, tmp_path / 'selected.cyg.gz', log=lambda _m: None)
    build_test_db(tmp_path / 'c.db', tmp_path / 'p.db', [d / 'fw-1.cyg', *selected])
    conn = sqlite3.connect(str(tmp_path / 'c.db'))
    rows = conn.execute('''SELECT g.gloss, l2.code FROM glosses g
        JOIN languages l ON l.rowid = g.language_rowid AND l.code = 'en'
        JOIN languages l2 ON l2.rowid = g.translated_from_rowid''').fetchall()
    assert rows == [('EN koira', 'fi')]


_SAME_IDS = _MUL_HEADER + """<Lexicon id="xw" label="XW" language="en" email="e" license="l" version="3.0" url="u">
  <Synset id="00001740-n" ili="i1" partOfSpeech="n"/>
  <Synset id="xw-organism" ili="i2" partOfSpeech="n"/>
</Lexicon>
</LexicalResource>
"""


def test_a_wordnet_id_the_same_as_cilis_original_id_is_its_own(tmp_path):
    """CILI's concepts carry, as CILI's original ids, the PWN 3.0 synset
    ids CILI gives as their origin.  A wordnet that gives a synset the
    same id records it as its own: they are not one resource's ids."""
    (tmp_path / 'cili.tsv').write_text(_CILI_TSV, encoding='utf-8')
    write_cili_cyg(tmp_path / 'cili.tsv', tmp_path / 'cili.cyg')
    (tmp_path / 'xw-3.0.xml').write_text(_SAME_IDS, encoding='utf-8')

    build_test_db(tmp_path / 'c.db', tmp_path / 'p.db', [tmp_path / 'cili.cyg', tmp_path / 'xw-3.0.xml'])

    conn = sqlite3.connect(str(tmp_path / 'c.db'))
    conn.execute(f"ATTACH '{tmp_path / 'p.db'}' AS p")
    assert _prov(conn, 'concepts', _concept(conn, 'i1')) == [('cili', '1.0', '00001740-n')]
    assert _prov(conn, 'concept_ids', _concept(conn, 'i1')) == [('xw', '3.0', '00001740-n')]
    assert _prov(conn, 'concept_ids', _concept(conn, 'i2')) == [('xw', '3.0', 'xw-organism')]
    assert 'pwn' not in {c for (c,) in conn.execute('SELECT code FROM resources')}


_DEPENDENT = _MUL_HEADER + """<Lexicon id="dep" label="Depends on OEWN" language="xx" email="e" license="l" version="1.0" url="u">
  <Requires ref="oewn" version="2025"/>
  <LexicalEntry id="dep-e1"><Lemma writtenForm="vihreä" partOfSpeech="a"/><Sense id="dep-e1-1" synset="dep-s1" lexicalized="false"/></LexicalEntry>
  <Synset id="dep-s1" ili="" partOfSpeech="a" dc:identifier="x:1">
    <Definition language="xx">d</Definition>
  </Synset>
</Lexicon>
</LexicalResource>
"""


def test_unlexicalized_sense_outside_a_release_is_kept(tmp_path):
    """A Requires of a lexicon that is not a "mul" concepts lexicon makes no
    multi-lexicon release: lexicalized="false" is left alone."""
    path = tmp_path / 'dep-1.0.xml'
    path.write_text(_DEPENDENT, encoding='utf-8')
    build_test_db(tmp_path / 'c.db', tmp_path / 'p.db', [path])
    conn = sqlite3.connect(str(tmp_path / 'c.db'))
    assert conn.execute("SELECT COUNT(*) FROM wordforms WHERE form = 'vihreä'").fetchone()[0] == 1


def _write(path: Path, records: list) -> Path:
    return cyg.write_cyg(path, cyg.Header(path.stem, path.stem, '1', 'en'), records)


class TestLexemes:
    """A lexeme is its language and wordforms: one per distinct (language,
    lemma, variants), whatever the classes of its senses' concepts."""

    def test_senses_of_two_classes_share_one_lexeme(self, tmp_path):
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        b.process_file(_write(tmp_path / 'wn-a.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'), cyg.Concept('cili.i2', 'verb', 'i2'),
            cyg.Lexeme('run', 'en', [cyg.Wordform('run')]),
            cyg.Sense('run-1', 'run', 'cili.i1'), cyg.Sense('run-2', 'run', 'cili.i2'),
        ]))
        rows = b.cur.execute('''SELECT s.lexeme_rowid, c.class FROM senses s
                                JOIN concepts c ON c.rowid = s.concept_rowid''').fetchall()
        assert sorted(cls for _lexeme, cls in rows) == ['noun', 'verb']
        assert len({lexeme for lexeme, _cls in rows}) == 1
        assert b.cur.execute('SELECT COUNT(*) FROM lexemes').fetchone()[0] == 1

    def test_a_concept_takes_the_class_of_the_first_file(self, tmp_path):
        """wn-b has i1 as a verb; it is a noun, as wn-a (merged first) has it."""
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        b.process_file(_write(tmp_path / 'wn-a.cyg', [cyg.Concept('cili.i1', 'noun', 'i1')]))
        b.process_file(_write(tmp_path / 'wn-b.cyg', [
            cyg.Concept('cili.i1', 'verb', 'i1'),
            cyg.Lexeme('walk', 'en', [cyg.Wordform('walk')]),
            cyg.Sense('walk-1', 'walk', 'cili.i1'),
        ]))
        assert b.cur.execute('SELECT class FROM concepts').fetchall() == [('noun',)]
        assert b.cur.execute('SELECT COUNT(*) FROM senses').fetchone()[0] == 1

    def _two_wordnets(self, tmp_path, second_forms):
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        b.process_file(_write(tmp_path / 'wn-a.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'), cyg.Concept('cili.i2', 'verb', 'i2'),
            cyg.Lexeme('a-dog', 'en', [cyg.Wordform('dog', pronunciations=[
                cyg.Pronunciation('dɒg', variety='en-GB')])]),
            cyg.Sense('a-dog-1', 'a-dog', 'cili.i1'),
        ]))
        b.process_file(_write(tmp_path / 'wn-b.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'), cyg.Concept('cili.i2', 'verb', 'i2'),
            cyg.Lexeme('b-dog', 'en', [cyg.Wordform(f) for f in second_forms]),
            cyg.Sense('b-dog-1', 'b-dog', 'cili.i1'), cyg.Sense('b-dog-2', 'b-dog', 'cili.i2'),
        ]))
        b.finish_lexemes()
        return b

    def test_identical_lexemes_of_two_wordnets_are_one(self, tmp_path):
        b = self._two_wordnets(tmp_path, ['dog'])
        assert b.cur.execute('SELECT id FROM lexemes').fetchall() == [('en:dog',)]
        assert b.cur.execute('SELECT COUNT(*) FROM senses').fetchone()[0] == 2
        assert b.cur.execute('SELECT variety FROM pronunciations').fetchall() == [('en-GB',)]
        resources = b.prov_cur.execute('''
            SELECT r.code FROM provenance p JOIN prov_tables t ON t.rowid = p.table_rowid
            JOIN prov_resources r ON r.rowid = p.resource_rowid
            WHERE t.name = 'lexemes' ORDER BY r.code''').fetchall()
        assert resources == [('wn-a',), ('wn-b',)]

    def test_same_lemma_other_variants_are_two_lexemes(self, tmp_path):
        b = self._two_wordnets(tmp_path, ['dog', 'dogge'])
        ids = [lid for (lid,) in b.cur.execute('SELECT id FROM lexemes ORDER BY rowid')]
        assert ids == ['en:dog', 'en:dog~' + _hash('dogge')]
        # the index comes from the lexeme's own data: the same in another
        # build, and whatever other lexemes there are
        (tmp_path / 'again').mkdir()
        again = self._two_wordnets(tmp_path / 'again', ['dog', 'dogge'])
        assert [lid for (lid,) in again.cur.execute('SELECT id FROM lexemes ORDER BY rowid')] == ids

    def test_a_lexeme_with_variants_is_suffixed_even_alone(self, tmp_path):
        """No other lexeme's arrival can change an index: en:dog always
        means the lexeme dog with no variants."""
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        b.process_file(_write(tmp_path / 'wn-a.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'),
            cyg.Lexeme('a-dog', 'en', [cyg.Wordform('dog'), cyg.Wordform('dogs')]),
            cyg.Sense('a-dog-1', 'a-dog', 'cili.i1')]))
        b.finish_lexemes()
        assert b.cur.execute('SELECT id FROM lexemes').fetchall() == [('en:dog~' + _hash('dogs'),)]

    def test_lexemes_made_identical_by_a_later_step_are_merged(self, tmp_path):
        b = self._two_wordnets(tmp_path, ['dog', 'dogge'])
        b.process_file(_write(tmp_path / 'wn-c.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'),
            cyg.Lexeme('c-dog', 'en', [cyg.Wordform('dog')]),
            cyg.Sense('c-dog-1', 'c-dog', 'cili.i1')]))
        # As merge_case_variants() can: give the first lexeme the variant
        b.cur.execute("INSERT INTO wordforms (lexeme_rowid, form, rank) VALUES (1, 'dogge', 1)")
        assert b.finish_lexemes() == 1
        # one lexeme is left: dog with the variant dogge
        assert b.cur.execute('SELECT id FROM lexemes').fetchall() == [('en:dog~' + _hash('dogge'),)]
        senses = b.cur.execute('SELECT lexeme_rowid, concept_rowid FROM senses').fetchall()
        assert len(senses) == len(set(senses)) == 2

    def test_a_sense_is_unique_per_lexeme_and_concept(self, tmp_path):
        b = self._two_wordnets(tmp_path, ['dog'])
        b.create_indexes()
        with pytest.raises(sqlite3.IntegrityError):
            b.cur.execute("INSERT INTO senses (id, lexeme_rowid, concept_rowid) "
                          "SELECT 'another', lexeme_rowid, concept_rowid FROM senses LIMIT 1")


class TestWalk:
    """Rowan's example: a lexeme is its language and wordforms, whatever
    the classes of its senses."""

    @staticmethod
    def _build(tmp_path: Path, noun_forms: list[str], verb_forms: list[str]) -> MergeBuilder:
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        b.process_file(_write(tmp_path / 'wn-a.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'), cyg.Concept('wn-a.v', 'verb'),
            cyg.Lexeme('walk-n', 'en', [cyg.Wordform(f) for f in noun_forms]),
            cyg.Lexeme('walk-v', 'en', [cyg.Wordform(f) for f in verb_forms]),
            cyg.Sense('walk-n-1', 'walk-n', 'cili.i1'), cyg.Sense('walk-v-1', 'walk-v', 'wn-a.v'),
        ]))
        b.remove_orphans()
        b.finish_lexemes()
        return b

    @staticmethod
    def _senses(b: MergeBuilder) -> list[tuple[str, str, str]]:
        return b.cur.execute("""SELECT s.id, x.id, c.class FROM senses s
                                JOIN lexemes x ON x.rowid = s.lexeme_rowid
                                JOIN concepts c ON c.rowid = s.concept_rowid
                                ORDER BY s.rowid""").fetchall()

    def test_walk_with_other_variants_is_two_lexemes(self, tmp_path):
        """walk (noun) with walks, and walk (verb) with walking: two lexemes,
        each indexed by a hash of its variants, the same in a second build."""
        b = self._build(tmp_path, ['walk', 'walks'], ['walk', 'walking'])
        noun, verb = f'en:walk~{_hash("walks")}', f'en:walk~{_hash("walking")}'
        assert noun != verb
        assert [lid for (lid,) in b.cur.execute('SELECT id FROM lexemes ORDER BY rowid')] == [
            noun, verb]
        assert self._senses(b) == [(f'{noun}::cili.i1', noun, 'noun'),
                                   (f'{verb}::wn-a.v', verb, 'verb')]
        (tmp_path / 'again').mkdir()
        again = self._build(tmp_path / 'again', ['walk', 'walks'], ['walk', 'walking'])
        assert self._senses(again) == self._senses(b)

    def test_walk_without_variants_is_one_lexeme_with_both_senses(self, tmp_path):
        b = self._build(tmp_path, ['walk'], ['walk'])
        assert b.cur.execute('SELECT id FROM lexemes').fetchall() == [('en:walk',)]
        assert self._senses(b) == [('en:walk::cili.i1', 'en:walk', 'noun'),
                                   ('en:walk::wn-a.v', 'en:walk', 'verb')]
        (tmp_path / 'again').mkdir()
        assert self._senses(self._build(tmp_path / 'again', ['walk'], ['walk'])) == self._senses(b)

    def test_a_sense_index_splits_at_its_last_separator(self, tmp_path):
        """The lemma may hold '::'; a concept id never does."""
        b = self._build(tmp_path, ['a::b'], ['walk'])
        (index, _lexeme, _cls), _verb = self._senses(b)
        assert index == 'en:a::b::cili.i1'
        assert index.rpartition('::')[::2] == ('en:a::b', 'cili.i1')


def _hash(variants: str) -> str:
    import hashlib
    return hashlib.sha256(variants.encode()).hexdigest()[:8]


class TestConceptIds:
    def test_every_concept_has_its_cyg_id(self, tmp_path):
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        b.process_file(_write(tmp_path / 'wn-a.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'), cyg.Concept('wn-a.x', 'noun')]))
        b.process_file(_write(tmp_path / 'wn-b.cyg', [
            cyg.Concept('cili.i1', 'noun', 'i1'), cyg.Concept('wn-b.x', 'noun')]))
        rows = b.cur.execute('SELECT id, ili FROM concepts ORDER BY rowid').fetchall()
        assert rows == [('cili.i1', 'i1'), ('wn-a.x', None), ('wn-b.x', None)]

    def test_concepts_without_an_ili_are_never_joined_by_it(self, tmp_path):
        """Two synsets with ili="in" (the cleaner drops it) stay two concepts,
        each with its own id; so do two with the same local id in two files."""
        lmf = '''<?xml version="1.0" encoding="UTF-8"?>
<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">
  <Lexicon id="{lid}" label="{lid}" language="en" email="a@b.c" license="CC BY 4.0" version="1.0">
    <LexicalEntry id="{lid}-e"><Lemma writtenForm="{form}" partOfSpeech="n"/>
      <Sense id="{lid}-s" synset="{lid}-new"/></LexicalEntry>
    <Synset id="{lid}-new" ili="in" partOfSpeech="n"><Definition>{form}</Definition></Synset>
  </Lexicon>
</LexicalResource>'''
        paths = []
        for lid, form in (('wn-a', 'zorb'), ('wn-b', 'blip')):
            path = tmp_path / f'{lid}-1.0.xml'
            path.write_text(lmf.format(lid=lid, form=form), encoding='utf-8')
            paths.append(path)
        build_test_db(tmp_path / 'c.db', tmp_path / 'p.db', paths)
        conn = sqlite3.connect(str(tmp_path / 'c.db'))
        rows = conn.execute("SELECT id, ili FROM concepts WHERE id LIKE 'wn-%'").fetchall()
        assert sorted(rows) == [('wn-a.wn-a-new', None), ('wn-b.wn-b-new', None)]


def test_a_resource_that_contributes_nothing_is_removed(tmp_path, capsys):
    """A resource all of whose items cascade_delete() leaves out (as the
    Cantonese Wordnet's cantown-en: English labels of concepts no wordnet
    glosses) is not a row of resources, so it is not listed or counted as
    a wordnet; its provenance stays, naming the wordnet of the items left
    out.  A resource with something kept stays."""
    d = tmp_path / 'cyg'
    d.mkdir()
    cyg.write_cyg(d / 'fw-1.cyg', cyg.Header('fw', 'F', '1', 'fi', citation='F 2026'), [
        cyg.Concept('fw.c1', 'noun'), cyg.Gloss('fw.c1', 'fi', 'koira'),
        cyg.Lexeme('fw.l1', 'fi', [cyg.Wordform('koira')]),
        cyg.Sense('fw.s1', 'fw.l1', 'fw.c1')])
    cyg.write_cyg(d / 'fw-en-1.cyg', cyg.Header('fw-en', 'F (English)', '1', 'en'), [
        cyg.Concept('fw-en.c9', 'noun'),
        cyg.Lexeme('fw-en.l9', 'en', [cyg.Wordform('label')]),
        cyg.Sense('fw-en.s9', 'fw-en.l9', 'fw-en.c9')])
    build_test_db(tmp_path / 'c.db', tmp_path / 'p.db', [d / 'fw-1.cyg', d / 'fw-en-1.cyg'])
    assert 'Removed a resource that contributes nothing: fw-en' in capsys.readouterr().out
    conn = sqlite3.connect(str(tmp_path / 'c.db'))
    conn.execute(f"ATTACH '{tmp_path / 'p.db'}' AS p")
    assert sorted(c for (c,) in conn.execute('SELECT code FROM resources')) == ['fw']
    assert conn.execute("SELECT COUNT(*) FROM p.provenance pv JOIN p.prov_resources pr "
                        "ON pr.rowid = pv.resource_rowid WHERE pr.code = 'fw-en'").fetchone()[0] > 0
    builder = MergeBuilder.__new__(MergeBuilder)
    builder.cur = conn.cursor()
    builder.write_manifest(tmp_path / 'data', '1')
    manifest = json.loads((tmp_path / 'data' / 'manifest.json').read_text())
    assert [r['code'] for r in manifest['resources']] == ['fw']
    assert manifest['stats']['wordnets'] == 1
    assert not (tmp_path / 'summaries' / 'fw-en.json').exists()

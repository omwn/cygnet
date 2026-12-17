"""DanNet (Phase 3): a DanNet-like WN-LMF 1.1 release whose glosses are cut
short with "…" or "...", through Step 1 (clean -> .cyg), Step 4 (the
translation file), the merge (glosses.truncated) and the web data."""

import gzip
import sqlite3

import pytest
from conftest import build_test_db
from test_mtg import StubTranslator
from test_multilex import batch

from cygnet_build.format import cyg
from cygnet_build.mtg import update_translations
from cygnet_build.pack import load_index, pack_get

_DANNET = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE LexicalResource SYSTEM "http://globalwordnet.github.io/schemas/WN-LMF-1.1.dtd">
<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">
  <Lexicon id="dn" label="DanNet" language="da" email="dannet@example.org"
           license="https://creativecommons.org/licenses/by-sa/4.0/" version="2026-10-02"
           url="https://wordnet.dk/dannet">
    <LexicalEntry id="word-1">
      <Lemma writtenForm="hund" partOfSpeech="n"/>
      <Sense id="sense-1" synset="synset-1"/>
    </LexicalEntry>
    <LexicalEntry id="word-2">
      <Lemma writtenForm="kat" partOfSpeech="n"/>
      <Sense id="sense-2" synset="synset-2"/>
    </LexicalEntry>
    <LexicalEntry id="word-3">
      <Lemma writtenForm="dyr" partOfSpeech="n"/>
      <Sense id="sense-3" synset="synset-3"/>
    </LexicalEntry>
    <Synset id="synset-1" ili="i100" partOfSpeech="n" lexfile="noun.animal">
      <Definition>pattedyr som holdes som husdyr, og som gør…</Definition>
      <SynsetRelation relType="hypernym" target="synset-3"/>
    </Synset>
    <Synset id="synset-2" ili="" partOfSpeech="n" lexfile="noun.animal">
      <Definition>lille rovdyr med bløde poter og...</Definition>
      <SynsetRelation relType="hypernym" target="synset-3"/>
      <SynsetRelation relType="domain_topic" target="synset-3"/>
    </Synset>
    <Synset id="synset-3" ili="" partOfSpeech="n" lexfile="noun.animal">
      <Definition>levende væsen</Definition>
      <SynsetRelation relType="hyponym" target="synset-1"/>
      <SynsetRelation relType="hyponym" target="synset-2"/>
    </Synset>
  </Lexicon>
</LexicalResource>
"""
_TOML = """\
[[wordnet]]
url = "https://github.com/kuhumcst/DanNet/releases/download/v2026-10-02/dannet-wn-lmf.xml.gz"
gloss_language = "da"
truncated_suffixes = ["...", "…"]
"""
_CILI = ("ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n"
         "i100\t1\t\tpwn-3.0:02084071-n\ta domesticated canine\n")
VERSION = '20260101000000'


@pytest.fixture(scope='module')
def build(tmp_path_factory):
    d = tmp_path_factory.mktemp('dannet')
    raw = d / 'raw_wns'
    raw.mkdir()
    with gzip.open(raw / 'dannet-wn-lmf.xml.gz', 'wt', encoding='utf-8') as f:
        f.write(_DANNET)
    (d / 'wordnets.toml').write_text(_TOML, encoding='utf-8')
    (d / 'cili.tsv').write_text(_CILI, encoding='utf-8')
    cyg_dir = d / 'cyg'
    errors = batch.clean_all(cili_file=d / 'cili.tsv', toml_path=d / 'wordnets.toml',
                             raw_wns_dir=raw, output_dir=d / 'presynth', cyg_dir=cyg_dir)
    assert errors == 0
    report = update_translations(cyg_dir, translator=StubTranslator(), log=lambda _m: None)
    assert report.complete and report.wordnets['dn'] == {'glosses': 2, 'translated': 2}
    build_test_db(d / 'cygnet.db', d / 'provenance.db',
                  [cyg_dir / 'cili.cyg', cyg_dir / 'dn-2026-10-02.cyg',
                   cyg_dir / 'translations.cyg.gz'])
    return d


def _db(build):
    return sqlite3.connect(str(build / 'cygnet.db'))


def test_cleaned_with_its_lexicon_id_language_and_licence(build):
    header, records = cyg.read_cyg(build / 'cyg' / 'dn-2026-10-02.cyg')
    assert (header.id, header.language, header.version) == ('dn', 'da', '2026-10-02')
    assert header.licence == 'CC BY-SA 4.0'
    concepts = {r.id: r.ili for r in records if isinstance(r, cyg.Concept)}
    # the unlinked synsets become concepts of their own
    assert concepts == {'cili.i100': 'i100', 'dn.synset-2': None, 'dn.synset-3': None}


def test_both_suffixes_mark_a_gloss_truncated(build):
    records = cyg.read_cyg(build / 'cyg' / 'dn-2026-10-02.cyg')[1]
    glosses = {r.definiendum: (r.text, r.truncated) for r in records if isinstance(r, cyg.Gloss)}
    assert glosses == {
        'cili.i100': ('pattedyr som holdes som husdyr, og som gør…', True),
        'dn.synset-2': ('lille rovdyr med bløde poter og...', True),
        'dn.synset-3': ('levende væsen', False)}


def test_the_translations_carry_the_flag(build):
    glosses = [r for r in cyg.iter_records(build / 'cyg' / 'translations.cyg.gz')
               if isinstance(r, cyg.Gloss)]
    # the CILI concept has CILI's English gloss and is not translated
    assert [(g.definiendum, g.translated_from, g.truncated) for g in glosses] == [
        ('dn.synset-2', 'da', True), ('dn.synset-3', 'da', False)]


def test_the_database_marks_a_truncated_gloss_and_its_translation(build):
    rows = _db(build).execute('''
        SELECT c.ili, l.code, g.gloss, g.truncated, tf.code FROM glosses g
        JOIN concepts c ON c.rowid = g.concept_rowid
        JOIN languages l ON l.rowid = g.language_rowid
        LEFT JOIN languages tf ON tf.rowid = g.translated_from_rowid
        ORDER BY g.gloss''').fetchall()
    assert rows == [
        (None, 'en', 'LEVENDE VÆSEN', 0, 'da'),
        (None, 'en', 'LILLE ROVDYR MED BLØDE POTER OG...', 1, 'da'),
        ('i100', 'en', 'a domesticated canine', 0, None),
        (None, 'da', 'levende væsen', 0, None),
        (None, 'da', 'lille rovdyr med bløde poter og...', 1, None),
        ('i100', 'da', 'pattedyr som holdes som husdyr, og som gør…', 1, None)]


def test_the_web_data_marks_them(build):
    rowid, = _db(build).execute('''SELECT s.concept_rowid FROM senses s
        JOIN wordforms w ON w.lexeme_rowid = s.lexeme_rowid WHERE w.form = 'kat' ''').fetchone()
    data = build / 'data'
    concept = pack_get(data, load_index(data, 'concepts', VERSION), rowid)
    assert concept['truncated'] == {'da': True, 'en': True}
    assert concept['gtf'] == {'en': 'da'}


def test_a_relation_outside_table_5_is_dropped(build):
    rows = _db(build).execute('''SELECT t.type FROM concept_relations r
        JOIN relation_types t ON t.rowid = r.type_rowid''').fetchall()
    assert sorted(name for (name,) in rows) == ['class_hyponym_of', 'class_hyponym_of']

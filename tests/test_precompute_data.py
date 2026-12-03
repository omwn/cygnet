"""Tests for the static search-index / concept-detail precompute methods
(MergeBuilder.write_search_index, write_concept_details, write_labels_index,
write_sense_index, write_ili_index, write_manifest).

These replace the browser's synchronous queryConcept()/querySense()/
searchWordform() SQL (web/index.html) with build-time precomputed JSON, so
the dominant search-and-browse path never needs the full database loaded.
Field names and behavioral quirks (raw relation types, no inverse
suppression, definition-overwrite-on-collision, etc.) are asserted exactly
against what those live functions do -- see the architecture plan at
~/.claude/plans/optimized-wondering-lighthouse.md for the full rationale.
Concepts are written to a pack (cyg.pack); its own tests are in test_pack.py.
"""

import json
from pathlib import Path

import pytest
from conftest import wn_xml

from cyg.pack import PackLayout, load_index, pack_get, read_pack

# Two concepts: "dog" (hyponym) under "animal" (hypernym), one resource,
# two languages (en + fr) on "dog" so labels.json's byLang/fallback shape
# is actually exercised. A SenseRelation and an annotated Example exercise
# the remaining fields; "animal" is marked core after build.
_BODY = """\
<Concept id="cili.animal" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Concept id="cili.dog" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Gloss definiendum="cili.animal" language="en">
  <AnnotatedSentence>a living organism</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.dog" language="en">
  <AnnotatedSentence>a domesticated canine</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Lexeme id="lex.en.animal" language="en" grammatical_category="NOUN">
  <Wordform form="animal"/>
  <Provenance resource="wn-a" version="1.0"/>
</Lexeme>
<Lexeme id="lex.en.dog" language="en" grammatical_category="NOUN">
  <Wordform form="dog"/>
  <Provenance resource="wn-a" version="1.0"/>
</Lexeme>
<Lexeme id="lex.fr.chien" language="fr" grammatical_category="NOUN">
  <Wordform form="chien"/>
  <Provenance resource="wn-a" version="1.0"/>
</Lexeme>
<Sense id="sense.animal" signifier="lex.en.animal" signified="cili.animal">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.dog" signifier="lex.en.dog" signified="cili.dog">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.chien" signifier="lex.fr.chien" signified="cili.dog">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<ConceptRelation relation_type="hypernym" source="cili.dog" target="cili.animal">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
<SenseRelation relation_type="similar" source="sense.dog" target="sense.animal">
  <Provenance resource="wn-a" version="1.0"/>
</SenseRelation>
<Example>
  <AnnotatedSentence>The <AnnotatedToken sense="sense.dog">dog</AnnotatedToken> barked.</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Example>
"""


@pytest.fixture()
def builder_precompute(builder, tmp_path):
    (tmp_path / 'wn.xml').write_text(wn_xml('wn-a', _BODY))
    builder.process_file(tmp_path / 'wn.xml')
    builder.create_indexes()
    builder.merge_case_variants()
    builder.cascade_delete()
    builder.remove_orphans()
    builder.compute_sense_indices()
    builder.insert_resources()
    builder.load_core_synsets()

    animal_rowid = builder.cur.execute(
        "SELECT rowid FROM synsets WHERE ili = 'animal'"
    ).fetchone()[0]
    builder.cur.execute(
        'INSERT INTO core_synsets (synset_rowid) VALUES (?)', (animal_rowid,)
    )
    builder.animal_rowid = animal_rowid
    builder.dog_rowid = builder.cur.execute(
        "SELECT rowid FROM synsets WHERE ili = 'dog'"
    ).fetchone()[0]
    return builder


VERSION = '20260101000000'


def _concept_files(data_dir: Path) -> dict[str, dict]:
    """Every concept in the concepts pack, by synset rowid as a string."""
    index = load_index(data_dir, 'concepts', VERSION)
    return {str(key): concept for key, concept in read_pack(data_dir, index)}


def _concept(data_dir: Path, synset_rowid: int) -> dict:
    """One concept, looked up through the pack's index as the page does."""
    return pack_get(data_dir, load_index(data_dir, 'concepts', VERSION), synset_rowid)


class TestWriteSearchIndex:
    def test_shard_and_manifest_written(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'search'
        stats = builder_precompute.write_search_index(out_dir, n_shards=2)
        assert (out_dir / 'manifest.json').exists()
        assert stats['forms'] >= 2  # at least "animal", "dog" (and "chien")
        assert stats['rows'] == stats['forms']  # one sense each here

    def test_shard_boundary_never_splits_a_form(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'search'
        builder_precompute.write_search_index(out_dir, n_shards=100)
        manifest = json.loads((out_dir / 'manifest.json').read_text())
        all_keys_per_shard = []
        for shard in manifest['shards']:
            data = json.loads((out_dir / shard['file']).read_text())
            all_keys_per_shard.append(set(data.keys()))
        # No form key appears in more than one shard.
        seen = set()
        for keys in all_keys_per_shard:
            assert not (keys & seen)
            seen |= keys

    def test_row_shape_matches_compact_contract(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'search'
        builder_precompute.write_search_index(out_dir, n_shards=1)
        manifest = json.loads((out_dir / 'manifest.json').read_text())
        data = json.loads((out_dir / manifest['shards'][0]['file']).read_text())
        row = data['dog'][0]
        assert set(row.keys()) == {'sid', 'syn', 'lg', 'pos', 'ind', 'l', 'rk'}
        assert row['l'] == 'dog'
        assert row['lg'] == 'en'
        assert row['pos'] == 'NOUN'
        assert row['rk'] == 0

    def test_stale_shards_cleared(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'search'
        out_dir.mkdir()
        stale = out_dir / '9999.json'
        stale.write_text('{}')
        builder_precompute.write_search_index(out_dir, n_shards=1)
        assert not stale.exists()


class TestWriteConceptDetails:
    def test_writes_one_record_per_concept(self, builder_precompute, tmp_path):
        pack = builder_precompute.write_concept_details(tmp_path, VERSION)
        assert pack['records'] == 2
        assert pack['index'] == f'concepts-{VERSION}.idx.json'
        assert pack['files'] == [f'concepts-{VERSION}-01.gz']
        assert set(_concept_files(tmp_path)) == {
            str(builder_precompute.animal_rowid), str(builder_precompute.dog_rowid)}

    def test_concepts_are_grouped_by_the_layout(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION, PackLayout(max_records=1))
        index = load_index(tmp_path, 'concepts', VERSION)
        assert index['keyType'] == 'int'
        assert index['first'] == sorted(
            [builder_precompute.animal_rowid, builder_precompute.dog_rowid])

    def test_basic_fields(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        assert dog['oc'] == 'NOUN'
        assert dog['ili'] == 'dog'
        assert dog['d'] == {'en': 'a domesticated canine'}
        assert 'en' in dog['dr']
        assert dog['core'] is False

    def test_core_flag(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        assert animal['core'] is True

    def test_concept_relation_raw_type_and_rid(self, builder_precompute, tmp_path):
        """cr entries store the raw relation_types.type, not a short code,
        and must carry rid (needed for provenance display)."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        assert len(dog['cr']) == 1
        rel = dog['cr'][0]
        assert rel['type'] == 'hypernym'
        assert rel['to'] == builder_precompute.animal_rowid
        assert isinstance(rel['rid'], int)

    def test_inverse_relations_not_suppressed(self, builder_precompute, tmp_path):
        """Unlike write_wordnet_summaries(), queryConcept() returns every
        stored relation live -- the precompute must match that, not filter
        out the inverse direction."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        # hyponym is hypernym's auto-generated inverse, stored on "animal".
        assert animal['cr'] is not None
        assert any(r['type'] == 'hyponym' for r in animal['cr'])

    def test_sense_relation_embeds_target_form_and_concept(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        dog_sense = next(s for s in dog['senses'].values() if s['l'] == 'dog')
        assert len(dog_sense['sr']) == 1
        rel = dog_sense['sr'][0]
        assert rel['type'] == 'similar'
        assert rel['toForm'] == 'animal'
        assert rel['toConcept'] == builder_precompute.animal_rowid
        assert isinstance(rel['rid'], int)

    def test_senses_grouped_by_language(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        assert set(dog['s'].keys()) == {'en', 'fr'}
        assert len(dog['senses']) == 2

    def test_example_segments_bold_only_the_owning_sense(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        dog_sense = next(s for s in dog['senses'].values() if s['l'] == 'dog')
        assert dog_sense['ex'] is not None
        segments = dog_sense['ex'][0]
        bold_texts = [seg['text'] for seg in segments if seg['bold']]
        assert bold_texts == ['dog']

    def test_sense_id_is_string_synset_is_int(self, builder_precompute, tmp_path):
        """querySense() returns id as a string (r.id.toString()) and c as
        a number -- the precomputed shape must match exactly."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        dog_sense = next(s for s in dog['senses'].values() if s['l'] == 'dog')
        assert isinstance(dog_sense['id'], str)
        assert isinstance(dog_sense['c'], int)

    def test_replaces_the_files_of_earlier_builds(self, builder_precompute, tmp_path):
        """An older build's pack, and the one-file-per-concept directory
        that builds before the pack wrote, are both removed."""
        builder_precompute.write_concept_details(tmp_path, '20250101000000')
        loose = tmp_path / 'concepts'
        loose.mkdir()
        (loose / '1.json').write_text('{}')

        builder_precompute.write_concept_details(tmp_path, VERSION)

        assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith('concepts')) == [
            f'concepts-{VERSION}-01.gz', f'concepts-{VERSION}.idx.json']
        assert _concept(tmp_path, builder_precompute.dog_rowid)['ili'] == 'dog'


class TestWriteLabelsIndex:
    def test_multilingual_by_lang_and_fallback(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'labels'
        n = builder_precompute.write_labels_index(out_dir, bucket_size=1000)
        assert n == 2
        bucket = builder_precompute.dog_rowid // 1000
        data = json.loads((out_dir / f'{bucket}.json').read_text())
        dog = data[str(builder_precompute.dog_rowid)]
        assert dog['byLang'] == {'en': 'dog', 'fr': 'chien'}
        assert dog['fallback']['lang'] in ('en', 'fr')
        assert dog['fallback']['label'] in ('dog', 'chien')

    def test_bucket_matches_rowid_div_bucket_size(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'labels'
        builder_precompute.write_labels_index(out_dir, bucket_size=1)
        # With bucket_size=1, every synset is its own bucket file.
        assert (out_dir / f'{builder_precompute.dog_rowid}.json').exists()
        assert (out_dir / f'{builder_precompute.animal_rowid}.json').exists()


class TestWriteSenseIndex:
    def test_sense_resolves_to_owning_synset(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'sense-index'
        n = builder_precompute.write_sense_index(out_dir, bucket_size=1000)
        assert n == 3  # animal, dog, chien senses
        dog_sense_id = builder_precompute.cur.execute(
            "SELECT s.rowid FROM senses s JOIN entries e ON s.entry_rowid = e.rowid "
            "JOIN forms f ON f.entry_rowid = e.rowid WHERE f.form = 'dog'"
        ).fetchone()[0]
        bucket = dog_sense_id // 1000
        data = json.loads((out_dir / f'{bucket}.json').read_text())
        assert data[str(dog_sense_id)] == builder_precompute.dog_rowid


class TestWriteIliIndex:
    def test_ili_maps_to_synset_rowid(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'ili'
        n = builder_precompute.write_ili_index(out_dir)
        assert n == 2
        data = json.loads((out_dir / 'ili-index.json').read_text())
        assert data['dog'] == builder_precompute.dog_rowid
        assert data['animal'] == builder_precompute.animal_rowid


class TestWriteManifest:
    def test_manifest_shape(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'manifest_dir'
        builder_precompute.write_manifest(out_dir, '20260101000000')
        manifest = json.loads((out_dir / 'manifest.json').read_text())
        assert manifest['version'] == '20260101000000'
        assert manifest['hasCoreTable'] is True
        assert manifest['hasTranslatedFrom'] is True
        assert manifest['stats']['synsets'] == 2
        codes = {lang['code'] for lang in manifest['languages']}
        assert {'en', 'fr'} <= codes
        resource_codes = {r['code'] for r in manifest['resources']}
        assert 'wn-a' in resource_codes
        assert 'packs' not in manifest

    def test_manifest_lists_the_packs(self, builder_precompute, tmp_path):
        concepts = builder_precompute.write_concept_details(tmp_path, VERSION)
        builder_precompute.write_manifest(tmp_path, VERSION, {'concepts': concepts})
        manifest = json.loads((tmp_path / 'manifest.json').read_text())
        assert manifest['packs'] == {'format': 1, 'concepts': concepts}
        assert all((tmp_path / f).exists() for f in [concepts['index'], *concepts['files']])


class TestFinalizeWritesBuildInfo:
    def test_build_info_written_to_both_databases(self, builder_precompute, tmp_path):
        # finalize() writes to the paths MergeBuilder was constructed with
        # (the `builder` fixture uses tmp_path/'cygnet.db' and
        # tmp_path/'provenance.db') -- its db_path/prov_db_path args are
        # only used for the final size-print line, not to redirect output.
        db_path = tmp_path / 'cygnet.db'
        prov_path = tmp_path / 'provenance.db'
        builder_precompute.write_manifest(tmp_path / 'data', '20260101000000')
        builder_precompute.finalize(db_path, prov_path, '20260101000000')

        import sqlite3
        conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        assert conn.execute('SELECT version FROM build_info').fetchone() == (
            '20260101000000',
        )
        prov_conn = sqlite3.connect(f'file:{prov_path}?mode=ro', uri=True)
        assert prov_conn.execute('SELECT version FROM build_info').fetchone() == (
            '20260101000000',
        )


class TestConceptDetailsSubtype:
    """cr/sr entries carry subtype/subtypeLabel when the relation has one
    (see cyg.converters.WordNetToCygnetConverter._relation_subtype()) --
    plWordnet's dc:type on a recognized relType, not just its 'other' case.
    """

    _BODY = """\
<Concept id="cili.dog" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Concept id="cili.doggie" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Gloss definiendum="cili.dog" language="en">
  <AnnotatedSentence>dog</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.doggie" language="en">
  <AnnotatedSentence>doggie</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Lexeme id="lex.en.dog" language="en" grammatical_category="NOUN">
  <Wordform form="dog"/>
  <Provenance resource="wn-a" version="1.0"/>
</Lexeme>
<Lexeme id="lex.en.doggie" language="en" grammatical_category="NOUN">
  <Wordform form="doggie"/>
  <Provenance resource="wn-a" version="1.0"/>
</Lexeme>
<Sense id="sense.dog" signifier="lex.en.dog" signified="cili.dog">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.doggie" signifier="lex.en.doggie" signified="cili.doggie">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<ConceptRelation relation_type="diminutive" source="cili.dog" target="cili.doggie"
    subtype="plwn:56" subtype_label="deminutywność">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
<SenseRelation relation_type="antonym" source="sense.dog" target="sense.doggie"
    subtype="plwn:99" subtype_label="przeciwstawność">
  <Provenance resource="wn-a" version="1.0"/>
</SenseRelation>
"""

    @pytest.fixture()
    def builder_subtype(self, builder, tmp_path):
        (tmp_path / 'wn.xml').write_text(wn_xml('wn-a', self._BODY))
        builder.process_file(tmp_path / 'wn.xml')
        builder.create_indexes()
        builder.insert_resources()
        builder.dog_rowid = builder.cur.execute(
            "SELECT rowid FROM synsets WHERE ili = 'dog'"
        ).fetchone()[0]
        return builder

    def test_concept_relation_subtype(self, builder_subtype, tmp_path):
        builder_subtype.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_subtype.dog_rowid)
        rel = next(r for r in dog['cr'] if r['type'] == 'diminutive')
        assert rel['subtype'] == 'plwn:56'
        assert rel['subtypeLabel'] == 'deminutywność'

    def test_sense_relation_subtype(self, builder_subtype, tmp_path):
        builder_subtype.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_subtype.dog_rowid)
        dog_sense = next(s for s in dog['senses'].values() if s['l'] == 'dog')
        rel = next(r for r in dog_sense['sr'] if r['type'] == 'antonym')
        assert rel['subtype'] == 'plwn:99'
        assert rel['subtypeLabel'] == 'przeciwstawność'

    def test_relation_without_subtype_omits_the_keys(self, builder_precompute, tmp_path):
        """The common case (no subtype) must not bloat every relation
        entry with null subtype/subtypeLabel fields."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        rel = next(r for r in dog['cr'] if r['type'] == 'hypernym')
        assert 'subtype' not in rel
        assert 'subtypeLabel' not in rel


class TestLoadArasaac:
    """Pictogram ids are loaded before the concept files are written, so
    that the files the web UI reads carry them."""

    def _mapping(self, tmp_path, data) -> Path:
        path = tmp_path / 'araasac-ili.json'
        path.write_text(json.dumps(data))
        return path

    def test_pictograms_reach_the_concept_files(self, builder_precompute, tmp_path):
        mapping = self._mapping(tmp_path, {
            'dog': {'dog': [2253, 9999], 'hound': [7]},   # the first id is used
            'nosuch': {'thing': [1]},                      # no synset has this ILI
            'animal': {'animal': []},                      # no pictogram after all
        })
        assert builder_precompute.load_arasaac(mapping) == 1
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        assert dog['ara'] == [2253]
        assert animal['ara'] is None

    def test_loading_again_replaces_the_rows(self, builder_precompute, tmp_path):
        builder_precompute.load_arasaac(self._mapping(tmp_path, {'dog': {'dog': [1]}}))
        builder_precompute.load_arasaac(self._mapping(tmp_path, {'dog': {'dog': [2]}}))
        rows = builder_precompute.cur.execute('SELECT arasaac_id FROM arasaac').fetchall()
        assert rows == [(2,)]

    def test_missing_mapping_is_not_an_error(self, builder_precompute, tmp_path):
        assert builder_precompute.load_arasaac(tmp_path / 'absent.json') == 0


def test_synthesise_loads_pictograms_before_writing_concept_files():
    """The order in Step 6: the pictogram ids must be in the database when
    write_concept_details() copies them into the concept files."""
    script = (Path(__file__).parent.parent / 'conversion_scripts' / '6_synthesise.py').read_text()
    assert 0 < script.index('builder.load_arasaac(') < script.index('builder.write_concept_details(')

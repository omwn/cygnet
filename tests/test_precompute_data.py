"""Tests for the static search-index / concept-detail precompute methods
(MergeBuilder.write_search_index, write_concept_details, write_labels_index,
write_sense_index, write_ili_index, write_manifest).

These replace the browser's synchronous queryConcept()/querySense()/
searchWordform() SQL (web/index.html) with build-time precomputed JSON, so
the dominant search-and-browse path never needs the full database loaded.
Field names (docs/WEB_UI.md: registry relation names, outgoing and
incoming relations kept apart, gloss-overwrite-on-collision, etc.) are
asserted exactly against what those live functions read.
Search rows, concepts and the sense index are written to packs (cygnet_build.pack);
the packs' own tests are in test_pack.py.
"""

import gzip
import json
from pathlib import Path

import pytest
from conftest import wn_xml

from cygnet_build.graph import REVERSED as GRAPH_REVERSED
from cygnet_build.graph import read_relation_graph, shortest_path
from cygnet_build.merge import CONCEPT_IDS, NOT_WORDNETS, WEB_DATA_FORMAT, _pictograms_via
from cygnet_build.pack import PackLayout, load_index, pack_get, read_pack

# Two concepts: "dog" (hyponym) under "animal" (hypernym), one resource,
# two languages (en + fr) on "dog" so the per-language label files
# are actually exercised. A SenseRelation and an annotated Example exercise
# the remaining fields; "animal" is marked core after build.
_BODY = """\
<Concept id="cili.i101" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Concept id="cili.i102" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Gloss definiendum="cili.i101" language="en">
  <AnnotatedSentence>a living organism</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.i102" language="en">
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
<Sense id="sense.animal" signifier="lex.en.animal" signified="cili.i101">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.dog" signifier="lex.en.dog" signified="cili.i102">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.chien" signifier="lex.fr.chien" signified="cili.i102">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<ConceptRelation relation_type="hypernym" source="cili.i102" target="cili.i101">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
<SenseRelation relation_type="antonym" source="sense.dog" target="sense.animal">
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
    builder.finish_lexemes()
    builder.compute_sense_numbers()
    builder.insert_resources()
    builder.load_core_concepts()

    animal_rowid = builder.cur.execute(
        "SELECT rowid FROM concepts WHERE ili = 'i101'"
    ).fetchone()[0]
    builder.cur.execute('UPDATE concepts SET core = 1 WHERE rowid = ?', (animal_rowid,))
    builder.animal_rowid = animal_rowid
    builder.dog_rowid = builder.cur.execute(
        "SELECT rowid FROM concepts WHERE ili = 'i102'"
    ).fetchone()[0]
    return builder


VERSION = '20260101000000'


def _concept_files(data_dir: Path) -> dict[str, dict]:
    """Every concept in the concepts pack, by concept rowid as a string."""
    index = load_index(data_dir, 'concepts', VERSION)
    return {str(key): concept for key, concept in read_pack(data_dir, index)}


def _concept(data_dir: Path, concept_rowid: int) -> dict:
    """One concept, looked up through the pack's index as the page does."""
    return pack_get(data_dir, load_index(data_dir, 'concepts', VERSION), concept_rowid)


def _pack(data_dir: Path, name: str) -> dict:
    """Every record of a pack, by key."""
    return dict(read_pack(data_dir, load_index(data_dir, name, VERSION)))


class TestWriteSearchIndex:
    def test_writes_one_record_per_normalized_form(self, builder_precompute, tmp_path):
        pack = builder_precompute.write_search_index(tmp_path, VERSION)

        assert pack['index'] == f'search-{VERSION}.idx.json'
        assert pack['files'] == [f'search-{VERSION}-01.gz']
        assert pack['records'] == 3 and pack['rows'] == 3  # one sense each here
        assert list(_pack(tmp_path, 'search')) == ['animal', 'chien', 'dog']

    def test_row_shape_matches_compact_contract(self, builder_precompute, tmp_path):
        builder_precompute.write_search_index(tmp_path, VERSION)

        row, = _pack(tmp_path, 'search')['dog']
        assert set(row.keys()) == {'sid', 'c', 'lg', 'cl', 'ind', 'l', 'rk'}
        assert row['l'] == 'dog'
        assert row['lg'] == 'en'
        assert row['cl'] == 'noun'
        assert row['rk'] == 0
        assert row['c'] == builder_precompute.dog_rowid

    def test_a_form_is_found_through_the_index(self, builder_precompute, tmp_path):
        builder_precompute.write_search_index(tmp_path, VERSION, PackLayout(max_records=1))

        index = load_index(tmp_path, 'search', VERSION)
        assert index['keyType'] == 'str' and index['first'] == ['animal', 'chien', 'dog']
        assert pack_get(tmp_path, index, 'chien')[0]['lg'] == 'fr'
        assert pack_get(tmp_path, index, 'cat') is None

    def test_all_the_matches_of_a_form_are_one_record(self, builder_precompute, tmp_path):
        """Forms that differ only in accents or case share a key."""
        cur = builder_precompute.cur
        cur.execute("UPDATE wordforms SET form = 'Dög' WHERE form = 'chien'")
        cur.execute("UPDATE wordforms SET normalized_form = 'dog' WHERE form = 'Dög'")

        pack = builder_precompute.write_search_index(tmp_path, VERSION, PackLayout(max_records=1))

        assert pack['records'] == 2 and pack['rows'] == 3
        assert sorted(row['l'] for row in _pack(tmp_path, 'search')['dog']) == ['Dög', 'dog']

    def test_replaces_the_shards_of_earlier_builds(self, builder_precompute, tmp_path):
        loose = tmp_path / 'search'
        loose.mkdir()
        (loose / '0000.json').write_text('{}')
        (loose / 'manifest.json').write_text('{"shards": []}')

        builder_precompute.write_search_index(tmp_path, VERSION)

        assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith('search')) == [
            f'search-{VERSION}-01.gz', f'search-{VERSION}.idx.json']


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
        assert dog['class'] == 'noun'
        assert dog['ili'] == 'i102'
        assert dog['g'] == {'en': 'a domesticated canine'}
        assert 'en' in dog['gr']
        assert dog['core'] is False
        assert 'truncated' not in dog

    def test_a_truncated_gloss_is_marked(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute(
            'UPDATE glosses SET truncated = 1 WHERE concept_rowid = ?', (builder_precompute.dog_rowid,))
        builder_precompute.write_concept_details(tmp_path, VERSION)
        assert _concept(tmp_path, builder_precompute.dog_rowid)['truncated'] == {'en': True}
        assert 'truncated' not in _concept(tmp_path, builder_precompute.animal_rowid)

    def test_core_flag(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        assert animal['core'] is True

    def test_an_outgoing_relation_has_its_registry_name(self, builder_precompute, tmp_path):
        """cr is what the concept is the source of: {type, to}."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        assert dog['cr'] == [{'type': 'class_hyponym_of', 'to': builder_precompute.animal_rowid}]
        assert dog['ci'] is None

    def test_an_incoming_relation_is_listed_at_its_target(self, builder_precompute, tmp_path):
        """A relation is stored once; its target lists it in ci, with
        the same name and the source as the other end."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        assert animal['cr'] is None
        assert animal['ci'] == [{'type': 'class_hyponym_of', 'to': builder_precompute.dog_rowid}]

    def test_a_symmetric_relation_is_outgoing_at_both_ends(self, builder_precompute, tmp_path):
        builder = builder_precompute
        similar = builder.cur.execute("SELECT rowid FROM relation_types WHERE type = 'similar'").fetchone()
        if similar is None:
            builder.cur.execute("INSERT INTO relation_types (type, symmetric) VALUES ('similar', 1)")
            similar = (builder.cur.lastrowid,)
        builder.cur.execute(
            'INSERT INTO concept_relations (source_rowid, target_rowid, type_rowid) VALUES (?, ?, ?)',
            (min(builder.dog_rowid, builder.animal_rowid), max(builder.dog_rowid, builder.animal_rowid), similar[0]))
        builder.write_concept_details(tmp_path, VERSION)
        dog, animal = _concept(tmp_path, builder.dog_rowid), _concept(tmp_path, builder.animal_rowid)
        assert {'type': 'similar', 'to': builder.animal_rowid} in dog['cr']
        assert {'type': 'similar', 'to': builder.dog_rowid} in animal['cr']
        assert not any(r['type'] == 'similar' for r in (dog['ci'] or []) + (animal['ci'] or []))

    def test_sense_relation_embeds_target_form_and_concept(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        dog_sense = next(s for s in dog['senses'].values() if s['l'] == 'dog')
        assert len(dog_sense['sr']) == 1
        rel = dog_sense['sr'][0]
        assert rel['type'] == 'antonym'
        assert rel['toForm'] == 'animal'
        assert rel['toConcept'] == builder_precompute.animal_rowid

    def test_a_sense_relation_is_listed_at_both_senses(self, builder_precompute, tmp_path):
        """antonym is symmetric: outgoing (sr) from both senses, never in si."""
        builder_precompute.write_concept_details(tmp_path, VERSION)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        animal_sense, = animal['senses'].values()
        assert [(r['type'], r['toForm']) for r in animal_sense['sr']] == [('antonym', 'dog')]
        assert animal_sense['si'] is None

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

    def test_sense_id_is_string_concept_is_int(self, builder_precompute, tmp_path):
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
        assert _concept(tmp_path, builder_precompute.dog_rowid)['ili'] == 'i102'


class TestBorrowedPictograms:
    """A concept with no pictogram is given that of a related concept
    (``arv``), so the page need not read its hypernyms to find one."""

    def _add_pictogram(self, builder, concept_rowid: int, arasaac_id: int) -> None:
        builder.cur.execute(
            'UPDATE concepts SET arasaac_id = ? WHERE rowid = ?', (arasaac_id, concept_rowid))

    def test_a_concept_borrows_its_hypernyms_pictogram(self, builder_precompute, tmp_path):
        self._add_pictogram(builder_precompute, builder_precompute.animal_rowid, 2351)

        builder_precompute.write_concept_details(tmp_path, VERSION)

        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        assert dog['ara'] is None and dog['arv'] == [2351]
        assert 'arv' not in _concept(tmp_path, builder_precompute.animal_rowid)

    def test_a_concept_with_its_own_pictogram_borrows_none(self, builder_precompute, tmp_path):
        self._add_pictogram(builder_precompute, builder_precompute.animal_rowid, 2351)
        self._add_pictogram(builder_precompute, builder_precompute.dog_rowid, 7202)

        builder_precompute.write_concept_details(tmp_path, VERSION)

        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        assert dog['ara'] == [7202] and 'arv' not in dog

    def test_no_related_pictogram_means_no_key(self, builder_precompute, tmp_path):
        builder_precompute.write_concept_details(tmp_path, VERSION)

        assert 'arv' not in _concept(tmp_path, builder_precompute.dog_rowid)

    @pytest.mark.parametrize(('relations', 'expected'), [
        ([('similar', 3), ('class_hyponym_of', 1)], [10]),                # a hypernym first,
        ([('similar', 3), ('class_hyponym_of', 9)], [30]),                # then a similar concept
        ([('class_hyponym_of', 9), ('instance_hyponym_of', 2), ('hyponym_of', 1)], [20]),  # in the order given
        ([('part_meronym_of', 1), ('causes', 2)], None),
        ([], None),
    ])
    def test_which_related_concept_is_borrowed_from(self, relations, expected):
        pictograms = {1: [10], 2: [20], 3: [30]}

        borrowed = _pictograms_via([{'type': t, 'to': to} for t, to in relations], pictograms)

        assert borrowed == expected


class TestWriteLabelsIndex:
    def _add_concept_without_english(self, builder) -> int:
        """A third concept, with a French lemma only."""
        cur = builder.cur
        french = cur.execute("SELECT rowid FROM languages WHERE code = 'fr'").fetchone()[0]
        cur.execute("INSERT INTO concepts (id, ili, class) VALUES ('t.chat', 'chat', 'noun')")
        synset = cur.lastrowid
        cur.execute("INSERT INTO lexemes (id, language_rowid) VALUES ('fr:chat', ?)", (french,))
        entry = cur.lastrowid
        cur.execute("INSERT INTO wordforms (lexeme_rowid, form, normalized_form, rank) "
                    "VALUES (?, 'chat', 'chat', 0)", (entry,))
        cur.execute("INSERT INTO senses (id, lexeme_rowid, concept_rowid, sense_number) "
                    "VALUES ('fr:chat::t.chat', ?, ?, 1)", (entry, synset))
        return synset

    def test_one_file_per_language(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'labels'

        languages = builder_precompute.write_labels_index(out_dir)

        dog, animal = str(builder_precompute.dog_rowid), str(builder_precompute.animal_rowid)
        assert languages == ['en', 'fr']
        assert sorted(p.name for p in out_dir.iterdir()) == ['en.json', 'fallback.json', 'fr.json']
        assert json.loads((out_dir / 'en.json').read_text()) == {animal: 'animal', dog: 'dog'}
        assert json.loads((out_dir / 'fr.json').read_text()) == {dog: 'chien'}

    def test_fallback_has_the_concepts_with_no_english_label(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'labels'
        cat = self._add_concept_without_english(builder_precompute)

        builder_precompute.write_labels_index(out_dir)

        assert json.loads((out_dir / 'fallback.json').read_text()) == {str(cat): ['fr', 'chat']}
        assert json.loads((out_dir / 'fr.json').read_text())[str(cat)] == 'chat'

    def test_a_language_label_is_its_lowest_sense_number(self, builder_precompute, tmp_path):
        """A second English lemma for "dog", with a higher sense number."""
        cur = builder_precompute.cur
        english = cur.execute("SELECT rowid FROM languages WHERE code = 'en'").fetchone()[0]
        cur.execute("INSERT INTO lexemes (id, language_rowid) VALUES ('en:hound', ?)", (english,))
        entry = cur.lastrowid
        cur.execute("INSERT INTO wordforms (lexeme_rowid, form, normalized_form, rank) "
                    "VALUES (?, 'hound', 'hound', 0)", (entry,))
        cur.execute("INSERT INTO senses (id, lexeme_rowid, concept_rowid, sense_number) "
                    "VALUES ('en:hound::dog', ?, ?, 7)", (entry, builder_precompute.dog_rowid))

        builder_precompute.write_labels_index(tmp_path / 'labels')

        english_labels = json.loads((tmp_path / 'labels' / 'en.json').read_text())
        assert english_labels[str(builder_precompute.dog_rowid)] == 'dog'

    def test_replaces_the_files_of_earlier_builds(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'labels'
        out_dir.mkdir()
        (out_dir / '0.json').write_text('{}')
        (out_dir / 'de.json').write_text('{}')

        builder_precompute.write_labels_index(out_dir)

        assert sorted(p.name for p in out_dir.iterdir()) == ['en.json', 'fallback.json', 'fr.json']

    def test_a_language_code_that_cannot_name_a_file_is_refused(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute("UPDATE languages SET code = '../fr' WHERE code = 'fr'")

        with pytest.raises(ValueError, match='cannot name a labels file'):
            builder_precompute.write_labels_index(tmp_path / 'labels')


class TestWriteSenseIndex:
    def test_sense_resolves_to_owning_synset(self, builder_precompute, tmp_path):
        pack = builder_precompute.write_sense_index(tmp_path, VERSION)

        assert pack['records'] == 3  # animal, dog, chien senses
        assert pack['index'] == f'senses-{VERSION}.idx.json'
        dog_sense_id = builder_precompute.cur.execute(
            "SELECT s.rowid FROM senses s JOIN lexemes e ON s.lexeme_rowid = e.rowid "
            "JOIN wordforms f ON f.lexeme_rowid = e.rowid WHERE f.form = 'dog'"
        ).fetchone()[0]
        index = load_index(tmp_path, 'senses', VERSION)
        assert pack_get(tmp_path, index, dog_sense_id) == builder_precompute.dog_rowid
        assert pack_get(tmp_path, index, 987654) is None

    def test_replaces_the_buckets_of_earlier_builds(self, builder_precompute, tmp_path):
        loose = tmp_path / 'sense-index'
        loose.mkdir()
        (loose / '0.json').write_text('{}')

        builder_precompute.write_sense_index(tmp_path, VERSION)

        assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith('sense')) == [
            f'senses-{VERSION}-01.gz', f'senses-{VERSION}.idx.json']


class TestWriteRelationGraph:
    """The relation graph the path finder reads (see cygnet_build.graph)."""

    def _relate(self, builder, source: int, target: int, name: str) -> None:
        cur = builder.cur
        type_rowid = cur.execute('SELECT rowid FROM relation_types WHERE type = ?', (name,)).fetchone()[0]
        cur.execute('INSERT INTO concept_relations (source_rowid, target_rowid, type_rowid) '
                    'VALUES (?, ?, ?)', (source, target, type_rowid))

    def _graph(self, builder, tmp_path):
        entry = builder.write_relation_graph(tmp_path, VERSION)
        return entry, read_relation_graph(tmp_path / entry['file'])

    def _only_dog_to_animal(self, builder) -> None:
        builder.cur.execute('DELETE FROM concept_relations')
        self._relate(builder, builder.dog_rowid, builder.animal_rowid, 'class_hyponym_of')

    def test_every_concept_is_a_node(self, builder_precompute, tmp_path):
        entry, graph = self._graph(builder_precompute, tmp_path)

        assert entry['file'] == f'graph-{VERSION}.bin.gz'
        assert entry['bytes'] == (tmp_path / entry['file']).stat().st_size
        assert list(graph.ids) == sorted([builder_precompute.animal_rowid, builder_precompute.dog_rowid])
        assert entry['nodes'] == 2 and entry['links'] == len(graph.targets)

    def test_a_relation_links_both_concepts_by_its_name(self, builder_precompute, tmp_path):
        """A relation is stored once; the graph has it from each end under
        its registry name, marked REVERSED from its target."""
        self._only_dog_to_animal(builder_precompute)

        entry, graph = self._graph(builder_precompute, tmp_path)

        dog = list(graph.ids).index(builder_precompute.dog_rowid)
        animal = list(graph.ids).index(builder_precompute.animal_rowid)
        hyponym_of = entry['types'].index('class_hyponym_of')
        assert entry['types'] == ['class_hyponym_of']
        assert graph.links(dog) == [(animal, hyponym_of)]
        assert graph.links(animal) == [(dog, hyponym_of | GRAPH_REVERSED)]

    def test_a_symmetric_relation_has_one_name_both_ways(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute('DELETE FROM concept_relations')
        self._relate(builder_precompute, builder_precompute.animal_rowid,
                     builder_precompute.dog_rowid, 'similar')

        entry, graph = self._graph(builder_precompute, tmp_path)

        dog = list(graph.ids).index(builder_precompute.dog_rowid)
        animal = list(graph.ids).index(builder_precompute.animal_rowid)
        similar = entry['types'].index('similar')
        assert graph.links(dog) == [(animal, similar)]
        assert graph.links(animal) == [(dog, similar)]

    def test_a_shortest_path_follows_relations_either_way(self, builder_precompute, tmp_path):
        self._only_dog_to_animal(builder_precompute)
        dog, animal = builder_precompute.dog_rowid, builder_precompute.animal_rowid

        entry, graph = self._graph(builder_precompute, tmp_path)

        hyponym_of = entry['types'].index('class_hyponym_of')
        assert shortest_path(graph, dog, animal) == [(dog, None), (animal, hyponym_of)]
        assert shortest_path(graph, animal, dog) == [(animal, None), (dog, hyponym_of | GRAPH_REVERSED)]
        assert shortest_path(graph, dog, dog) == [(dog, None)]
        assert shortest_path(graph, dog, 987654) is None

    def test_unrelated_concepts_have_no_path(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute('DELETE FROM concept_relations')

        _, graph = self._graph(builder_precompute, tmp_path)

        assert shortest_path(graph, builder_precompute.dog_rowid, builder_precompute.animal_rowid) is None

    def test_replaces_the_file_of_an_earlier_build(self, builder_precompute, tmp_path):
        (tmp_path / 'graph-20250101000000.bin.gz').write_bytes(b'old')

        builder_precompute.write_relation_graph(tmp_path, VERSION)

        assert [p.name for p in tmp_path.glob('graph-*')] == [f'graph-{VERSION}.bin.gz']

    def test_a_file_that_is_not_a_graph_is_refused(self, tmp_path):
        (tmp_path / 'graph.bin.gz').write_bytes(gzip.compress(b'not a graph at all'))

        with pytest.raises(ValueError, match='not a relation graph'):
            read_relation_graph(tmp_path / 'graph.bin.gz')


class TestWriteFormsList:
    def _lines(self, tmp_path, entry) -> list[str]:
        return gzip.decompress((tmp_path / entry['file']).read_bytes()).decode().splitlines()

    def test_one_line_per_form_with_its_languages(self, builder_precompute, tmp_path):
        entry = builder_precompute.write_forms_list(tmp_path, VERSION)

        assert entry['file'] == f'forms-{VERSION}.txt.gz' and entry['forms'] == 3
        assert entry['bytes'] == (tmp_path / entry['file']).stat().st_size
        assert self._lines(tmp_path, entry) == ['animal\ten', 'chien\tfr', 'dog\ten']

    def test_a_form_of_two_languages_lists_both(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute("UPDATE wordforms SET normalized_form = 'dog' WHERE form = 'chien'")

        entry = builder_precompute.write_forms_list(tmp_path, VERSION)

        assert self._lines(tmp_path, entry) == ['animal\ten', 'dog\ten,fr']

    def test_the_forms_are_the_keys_of_the_search_pack(self, builder_precompute, tmp_path):
        builder_precompute.write_search_index(tmp_path, VERSION)

        entry = builder_precompute.write_forms_list(tmp_path, VERSION)

        assert [line.split('\t')[0] for line in self._lines(tmp_path, entry)] == list(_pack(tmp_path, 'search'))

    def test_a_form_with_a_tab_is_left_out(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute("UPDATE wordforms SET normalized_form = 'chi\ten' WHERE form = 'chien'")

        entry = builder_precompute.write_forms_list(tmp_path, VERSION)

        assert entry['forms'] == 2
        assert self._lines(tmp_path, entry) == ['animal\ten', 'dog\ten']

    def test_replaces_the_file_of_an_earlier_build(self, builder_precompute, tmp_path):
        (tmp_path / 'forms-20250101000000.txt.gz').write_bytes(b'old')

        builder_precompute.write_forms_list(tmp_path, VERSION)

        assert [p.name for p in tmp_path.glob('forms-*')] == [f'forms-{VERSION}.txt.gz']


class TestWriteGlosses:
    def test_one_file_per_language(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'glosses'

        sizes = builder_precompute.write_glosses(out_dir)

        assert list(sizes) == ['en'] and sizes['en'] > 0
        assert json.loads((out_dir / 'en.json').read_text()) == {
            str(builder_precompute.animal_rowid): 'a living organism',
            str(builder_precompute.dog_rowid): 'a domesticated canine',
        }

    def test_several_glosses_of_a_concept_are_joined(self, builder_precompute, tmp_path):
        cur = builder_precompute.cur
        english = cur.execute("SELECT rowid FROM languages WHERE code = 'en'").fetchone()[0]
        french = cur.execute("SELECT rowid FROM languages WHERE code = 'fr'").fetchone()[0]
        cur.executemany(
            'INSERT INTO glosses (concept_rowid, language_rowid, gloss) VALUES (?, ?, ?)',
            [(builder_precompute.dog_rowid, english, 'a pet that barks'),
             (builder_precompute.dog_rowid, french, 'un animal domestique')])

        sizes = builder_precompute.write_glosses(tmp_path / 'glosses')

        dog = str(builder_precompute.dog_rowid)
        assert sorted(sizes) == ['en', 'fr']
        assert json.loads((tmp_path / 'glosses' / 'en.json').read_text())[dog] == (
            'a domesticated canine\na pet that barks')
        assert json.loads((tmp_path / 'glosses' / 'fr.json').read_text()) == {dog: 'un animal domestique'}

    def test_replaces_the_files_of_earlier_builds(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'glosses'
        out_dir.mkdir()
        (out_dir / 'de.json').write_text('{}')

        builder_precompute.write_glosses(out_dir)

        assert [p.name for p in out_dir.iterdir()] == ['en.json']

    def test_a_language_code_that_cannot_name_a_file_is_refused(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute("UPDATE languages SET code = '../en' WHERE code = 'en'")

        with pytest.raises(ValueError, match='cannot name a glosses file'):
            builder_precompute.write_glosses(tmp_path / 'glosses')


class TestWriteSources:
    """The sources pack: what *Show sources* reads for a concept."""

    def _rowid(self, builder, query: str) -> int:
        return builder.cur.execute(query).fetchone()[0]

    def test_a_record_has_the_sources_of_the_concept_and_its_parts(self, builder_precompute, tmp_path):
        b = builder_precompute
        dog_sense = self._rowid(b, "SELECT s.rowid FROM senses s JOIN wordforms f ON f.lexeme_rowid = s.lexeme_rowid "
                                   "WHERE f.form = 'dog'")
        chien_sense = self._rowid(b, "SELECT s.rowid FROM senses s JOIN wordforms f ON f.lexeme_rowid = s.lexeme_rowid "
                                     "WHERE f.form = 'chien'")
        animal_sense = self._rowid(b, "SELECT s.rowid FROM senses s JOIN wordforms f ON f.lexeme_rowid = s.lexeme_rowid "
                                      "WHERE f.form = 'animal'")
        dog_gloss = self._rowid(b, f'SELECT rowid FROM glosses WHERE concept_rowid = {b.dog_rowid}')

        entry = b.write_sources(tmp_path, VERSION)

        # The French sense is recorded under the wordnet's French lexicon.
        assert sorted(entry['names']) == [['wn-a', '1.0'], ['wn-a-fr', '1.0']]
        a, fr = entry['names'].index(['wn-a', '1.0']), entry['names'].index(['wn-a-fr', '1.0'])
        assert entry['records'] == 2
        assert _pack(tmp_path, 'sources')[b.dog_rowid] == {
            's': [a],
            'n': {str(dog_sense): [a], str(chien_sense): [fr]},
            'g': {str(dog_gloss): [a]},
            'r': {str(b.animal_rowid): [a]},
            't': {str(animal_sense): [a]},
        }

    def test_a_part_with_nothing_in_it_is_left_out(self, builder_precompute, tmp_path):
        builder_precompute.cur.execute('DELETE FROM concept_relations')
        builder_precompute.cur.execute('DELETE FROM sense_relations')

        builder_precompute.write_sources(tmp_path, VERSION)

        assert sorted(_pack(tmp_path, 'sources')[builder_precompute.animal_rowid]) == ['g', 'n', 's']

    def test_an_item_of_two_wordnets_lists_both_once(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov('concepts', b.dog_rowid, [('wn-b', '2.0', 'b-dog'), ('wn-b', '2.0', 'b-hound'),
                                               ('wn-c', None, None)])

        entry = b.write_sources(tmp_path, VERSION)

        numbers = [entry['names'].index(name) for name in (['wn-a', '1.0'], ['wn-b', '2.0'], ['wn-c', None])]
        assert _pack(tmp_path, 'sources')[b.dog_rowid]['s'] == numbers
        assert _pack(tmp_path, 'sources')[b.animal_rowid]['r'] == {str(b.dog_rowid): numbers}

    def test_a_concept_with_no_recorded_source_has_no_record(self, builder_precompute, tmp_path):
        builder_precompute._flush_prov()
        builder_precompute.prov_cur.execute('DELETE FROM provenance')

        entry = builder_precompute.write_sources(tmp_path, VERSION)

        assert entry['records'] == 0 and entry['names'] == []


def _original_ids(data_dir: Path, entry: dict) -> dict[tuple[str, str], int]:
    """The ids pack spelled out: (wordnet, original id) -> concept."""
    ids = {}
    for key, concepts in _pack(data_dir, 'ids').items():
        for concept, stripped, *whole in concepts:
            ids.update({(entry['names'][n], f"{entry['names'][n]}-{key}"): concept for n in stripped})
            ids.update({(entry['names'][n], key): concept for n in (whole[0] if whole else [])})
    return ids


class TestWriteOriginalIds:
    """The ids pack: what a ``?id=`` link is resolved with."""

    def test_every_recorded_id_gives_its_concept(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov(CONCEPT_IDS, b.dog_rowid, [('wn-b', '2.0', 'wn-b-dog'), ('wn-c', '1.0', 'chien')])

        entry = b.write_original_ids(tmp_path, VERSION)

        recorded = {(code, original): rowid for code, original, rowid in b.prov_cur.execute(
            "SELECT r.code, p.original_id, p.item_rowid FROM provenance p "
            "JOIN prov_tables t ON t.rowid = p.table_rowid JOIN prov_resources r ON r.rowid = p.resource_rowid "
            "WHERE t.name IN ('concepts', 'concept_ids')")}
        assert len(recorded) == 4 and _original_ids(tmp_path, entry) == recorded
        assert sorted(entry['names']) == ['wn-a', 'wn-b', 'wn-c']
        assert load_index(tmp_path, 'ids', VERSION)['keyType'] == 'str'

    def test_wordnets_share_the_key_their_ids_end_in(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov('concepts', b.animal_rowid, [('pwn', '3.0', '0042-n'), ('wn-d', '1.0', 'wn-d-0042-n')])
        b._insert_prov(CONCEPT_IDS, b.dog_rowid, [('wn-b', '2.0', 'wn-b-0042-n'), ('wn-c', '1.0', 'wn-c-0042-n')])

        entry = b.write_original_ids(tmp_path, VERSION)

        pwn, wn_b, wn_c, wn_d = (entry['names'].index(code) for code in ('pwn', 'wn-b', 'wn-c', 'wn-d'))
        assert _pack(tmp_path, 'ids')['0042-n'] == sorted(
            [[b.animal_rowid, [wn_d], [pwn]], [b.dog_rowid, sorted([wn_b, wn_c])]])

    def test_an_id_that_does_not_begin_with_its_wordnet_is_keyed_whole(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov(CONCEPT_IDS, b.dog_rowid, [('wn-b', '2.0', 'wn-c-dog'), ('wn-b', '2.0', 'wn-b-')])

        entry = b.write_original_ids(tmp_path, VERSION)

        wn_b = entry['names'].index('wn-b')
        ids = _pack(tmp_path, 'ids')
        assert ids['wn-c-dog'] == [[b.dog_rowid, [], [wn_b]]]
        assert ids['wn-b-'] == [[b.dog_rowid, [], [wn_b]]]

    def test_a_concept_that_was_left_out_is_0(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov('concepts', 987654, [('wn-b', '2.0', 'wn-b-gone')])
        b._insert_prov(CONCEPT_IDS, 987654, [('wn-c', '1.0', 'wn-c-gone')])

        entry = b.write_original_ids(tmp_path, VERSION)

        assert _pack(tmp_path, 'ids')['gone'] == [
            [0, sorted(entry['names'].index(code) for code in ('wn-b', 'wn-c'))]]

    def test_only_concept_ids_are_written(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov('concepts', b.dog_rowid, [('wn-b', '2.0', ''), ('wn-b', '2.0', None)])
        b._insert_prov('senses', b.dog_rowid, [('wn-b', '2.0', 'a-sense')])

        entry = b.write_original_ids(tmp_path, VERSION)

        assert {original for _code, original in _original_ids(tmp_path, entry)}.isdisjoint({'', 'a-sense'})
        assert 'wn-b' not in entry['names']

    def test_an_id_a_wordnet_gave_two_concepts_keeps_the_first(self, builder_precompute, tmp_path):
        b = builder_precompute
        b._insert_prov('concepts', b.dog_rowid, [('wn-b', '2.0', 'wn-b-twice')])
        b._insert_prov(CONCEPT_IDS, b.animal_rowid, [('wn-b', '2.0', 'wn-b-twice')])

        entry = b.write_original_ids(tmp_path, VERSION)

        assert _pack(tmp_path, 'ids')['twice'] == [[b.dog_rowid, [entry['names'].index('wn-b')]]]

    def test_keys_are_in_code_point_order(self, builder_precompute, tmp_path):
        ids = ['b', 'B', 'é', 'a-1', 'a 1', '\U0001f415', '\uffee', 'tab\there']
        builder_precompute._insert_prov(
            'concepts', builder_precompute.dog_rowid, [('wn-b', '2.0', original) for original in ids])

        entry = builder_precompute.write_original_ids(tmp_path, VERSION, PackLayout(max_records=2))

        index = load_index(tmp_path, 'ids', VERSION)
        keys = [key for key, _ in read_pack(tmp_path, index)]
        assert keys == sorted(keys) and set(ids) <= set(keys)
        for original in ids:
            assert pack_get(tmp_path, index, original) == [
                [builder_precompute.dog_rowid, [], [entry['names'].index('wn-b')]]]


class TestWriteIliIndex:
    def test_ili_maps_to_concept_rowid(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'ili'
        n = builder_precompute.write_ili_index(out_dir)
        assert n == 2
        data = json.loads((out_dir / 'ili-index.json').read_text())
        assert data['i102'] == builder_precompute.dog_rowid
        assert data['i101'] == builder_precompute.animal_rowid


class TestWriteManifest:
    def test_manifest_shape(self, builder_precompute, tmp_path):
        out_dir = tmp_path / 'manifest_dir'
        builder_precompute.write_manifest(out_dir, '20260101000000')
        manifest = json.loads((out_dir / 'manifest.json').read_text())
        assert manifest['format'] == WEB_DATA_FORMAT == 2
        assert manifest['version'] == '20260101000000'
        assert manifest['stats'] == {
            'concepts': 2, 'lexemes': 3, 'senses': 3, 'glosses': 2, 'languages': 2, 'wordnets': 2}
        codes = {lang['code'] for lang in manifest['languages']}
        assert {'en', 'fr'} <= codes
        resource = next(r for r in manifest['resources'] if r['code'] == 'wn-a')
        assert set(resource) == {
            'code', 'version', 'label', 'language', 'url', 'citation',
            'licence', 'licenceUrl', 'email', 'conceptCount', 'senseCount'}
        assert 'packs' not in manifest and 'labels' not in manifest

    def test_the_wordnet_count_leaves_out_the_resources_that_are_not_wordnets(
            self, builder_precompute, tmp_path):
        """CILI, PWN, the GlossTag layer and the machine-translated glosses
        (resource mtg, one however many translation files) are not counted
        as wordnets."""
        builder_precompute.write_manifest(tmp_path / 'before', VERSION)
        before = json.loads((tmp_path / 'before' / 'manifest.json').read_text())['stats']['wordnets']
        for code in ('cili', 'pwn', 'glosstag', 'mtg'):
            builder_precompute.cur.execute('INSERT INTO resources (code, version, label) VALUES (?, ?, ?)',
                                           (code, '1', code))
        builder_precompute.write_manifest(tmp_path / 'after', VERSION)
        manifest = json.loads((tmp_path / 'after' / 'manifest.json').read_text())
        assert manifest['stats']['wordnets'] == before
        assert {'cili', 'pwn', 'glosstag', 'mtg'} <= {r['code'] for r in manifest['resources']}
        assert set(NOT_WORDNETS) == {'cili', 'glosstag', 'pwn', 'mtg'}

    def test_the_page_leaves_out_the_same_resources(self):
        """web/index.html counts without a manifest (database mode) as the
        manifest does."""
        import re
        page = (Path(__file__).parent.parent / 'web' / 'index.html').read_text(encoding='utf-8')
        found = re.search(r"const NOT_WORDNETS = \[([^\]]*)\]", page)
        assert found
        assert set(re.findall(r"'([^']+)'", found.group(1))) == set(NOT_WORDNETS)

    def test_manifest_lists_the_packs(self, builder_precompute, tmp_path):
        concepts = builder_precompute.write_concept_details(tmp_path, VERSION)
        builder_precompute.write_manifest(tmp_path, VERSION, {'concepts': concepts})
        manifest = json.loads((tmp_path / 'manifest.json').read_text())
        assert manifest['packs'] == {'format': 1, 'concepts': concepts}
        assert all((tmp_path / f).exists() for f in [concepts['index'], *concepts['files']])

    def test_manifest_lists_the_other_static_data(self, builder_precompute, tmp_path):
        files = {
            'graph': builder_precompute.write_relation_graph(tmp_path, VERSION),
            'forms': builder_precompute.write_forms_list(tmp_path, VERSION),
            'glosses': builder_precompute.write_glosses(tmp_path / 'glosses'),
        }
        builder_precompute.write_manifest(tmp_path, VERSION, files=files)
        manifest = json.loads((tmp_path / 'manifest.json').read_text())
        assert {key: manifest[key] for key in files} == files
        assert 'class_hyponym_of' in manifest['graph']['types']

    def test_manifest_lists_the_label_languages(self, builder_precompute, tmp_path):
        languages = builder_precompute.write_labels_index(tmp_path / 'labels')
        builder_precompute.write_manifest(tmp_path, VERSION, files={'labels': languages})
        manifest = json.loads((tmp_path / 'manifest.json').read_text())
        assert manifest['labels'] == ['en', 'fr']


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
<Concept id="cili.i102" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Concept id="cili.i103" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Gloss definiendum="cili.i102" language="en">
  <AnnotatedSentence>dog</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.i103" language="en">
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
<Sense id="sense.dog" signifier="lex.en.dog" signified="cili.i102">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.doggie" signifier="lex.en.doggie" signified="cili.i103">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<ConceptRelation relation_type="similar" source="cili.i102" target="cili.i103"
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
            "SELECT rowid FROM concepts WHERE ili = 'i102'"
        ).fetchone()[0]
        return builder

    def test_concept_relation_subtype(self, builder_subtype, tmp_path):
        builder_subtype.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_subtype.dog_rowid)
        rel = next(r for r in dog['cr'] if r['type'] == 'similar')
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
        rel = next(r for r in dog['cr'] if r['type'] == 'class_hyponym_of')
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
            'i102': {'dog': [2253, 9999], 'hound': [7]},   # the first id is used
            'nosuch': {'thing': [1]},                      # no synset has this ILI
            'i101': {'animal': []},                         # no pictogram after all
        })
        assert builder_precompute.load_arasaac(mapping) == 1
        builder_precompute.write_concept_details(tmp_path, VERSION)
        dog = _concept(tmp_path, builder_precompute.dog_rowid)
        animal = _concept(tmp_path, builder_precompute.animal_rowid)
        assert dog['ara'] == [2253]
        assert animal['ara'] is None

    def test_loading_again_replaces_the_pictograms(self, builder_precompute, tmp_path):
        builder_precompute.load_arasaac(self._mapping(tmp_path, {'i102': {'dog': [1]}}))
        builder_precompute.load_arasaac(self._mapping(tmp_path, {'i102': {'dog': [2]}}))
        rows = builder_precompute.cur.execute(
            'SELECT arasaac_id FROM concepts WHERE arasaac_id IS NOT NULL').fetchall()
        assert rows == [(2,)]

    def test_missing_mapping_is_not_an_error(self, builder_precompute, tmp_path):
        assert builder_precompute.load_arasaac(tmp_path / 'absent.json') == 0


def test_synthesise_loads_pictograms_before_writing_concept_files():
    """The order in Step 5: the pictogram ids must be in the database when
    write_concept_details() copies them into the concept files."""
    script = (Path(__file__).parent.parent / 'cygnet_build' / 'steps' / '05_merge.py').read_text()
    assert 0 < script.index('builder.load_arasaac(') < script.index('builder.write_concept_details(')

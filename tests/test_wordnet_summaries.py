"""Tests for MergeBuilder.write_resource_summaries().

Covers the precomputed per-resource JSON summaries that power the
resource pages of the Wordnets tab: what every resource contributes, and
for a wordnet its pos/ILI coverage, example lemmas and relation-type
distributions -- these used to be computed live in the browser.
"""

import json
from pathlib import Path

import pytest
from conftest import build_test_db, wn_xml

from cygnet_build.format import cyg
from cygnet_build.merge import cleaning_losses

# Two concepts: "dog" (hyponym) under "animal" (hypernym), one resource.
# A SenseRelation and an annotated Example exercise the remaining fields.
_SUMMARY_BODY = """\
<Concept id="cili.i301" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Concept id="cili.i302" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Gloss definiendum="cili.i301" language="en">
  <AnnotatedSentence>a living organism</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.i302" language="en">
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
<Sense id="sense.animal" signifier="lex.en.animal" signified="cili.i301">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.dog" signifier="lex.en.dog" signified="cili.i302">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<ConceptRelation relation_type="hypernym" source="cili.i302" target="cili.i301">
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
def builder_summaries(builder, tmp_path):
    (tmp_path / 'wn.xml').write_text(wn_xml('wn-a', _SUMMARY_BODY))
    builder.process_file(tmp_path / 'wn.xml')
    builder.create_indexes()
    builder.merge_case_variants()
    builder.cascade_delete()
    builder.remove_orphans()
    builder.finish_lexemes()
    builder.compute_sense_numbers()
    builder.insert_resources()
    builder.load_core_concepts()
    return builder


def _write_and_load(builder, out_dir: Path) -> dict:
    builder.write_resource_summaries(out_dir)
    return json.loads((out_dir / 'wn-a.json').read_text())


# A third concept with a word and a hypernym but no definition: the build
# leaves it out (cascade_delete()), with its sense and its relation.
_UNDEFINED = """\
<Concept id="cili.i303" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0"/>
</Concept>
<Lexeme id="lex.en.ghost" language="en" grammatical_category="NOUN">
  <Wordform form="ghost"/>
  <Provenance resource="wn-a" version="1.0"/>
</Lexeme>
<Sense id="sense.ghost" signifier="lex.en.ghost" signified="cili.i303">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<ConceptRelation relation_type="hypernym" source="cili.i303" target="cili.i301">
  <Provenance resource="wn-a" version="1.0"/>
</ConceptRelation>
"""


class TestLeftOut:
    """What a wordnet loses with its concepts that have no definition."""

    def test_a_wordnet_that_lost_nothing_has_no_entry(self, builder_summaries, tmp_path):
        assert 'leftOut' not in _write_and_load(builder_summaries, tmp_path / 'summaries')

    def test_concepts_senses_and_relations_left_out_are_counted(self, builder, tmp_path):
        (tmp_path / 'wn.xml').write_text(wn_xml('wn-a', _SUMMARY_BODY + _UNDEFINED))
        builder.process_file(tmp_path / 'wn.xml')
        builder.create_indexes()
        builder.merge_case_variants()
        removed = builder.cascade_delete()
        builder.remove_orphans()
        builder.finish_lexemes()
        builder.compute_sense_numbers()
        builder.insert_resources()

        summary = _write_and_load(builder, tmp_path / 'summaries')

        assert (removed['concepts'], removed['senses']) == (1, 1)
        assert summary['leftOut'] == {
            'concepts': 1, 'ofConcepts': 3, 'senses': 1, 'ofSenses': 3, 'relations': 1}
        assert {r['class']: r['count'] for r in summary['classStats']} == {'noun': 2}

    def test_a_synset_that_joined_a_concept_counts_for_its_wordnet(self, builder, tmp_path):
        """wn-b has no definition of its own for its second synset, which
        no other wordnet defines either; its first joined wn-a's concept."""
        (tmp_path / 'a.xml').write_text(wn_xml('wn-a', _SUMMARY_BODY))
        (tmp_path / 'b.xml').write_text(wn_xml('wn-b', """\
            <Concept id="cili.i302" ontological_category="NOUN" status="1">
              <Provenance resource="wn-b" version="1.0"/>
            </Concept>
            <Concept id="cili.i303" ontological_category="NOUN" status="1">
              <Provenance resource="wn-b" version="1.0"/>
            </Concept>
            <Lexeme id="lex.fr.chien" language="fr" grammatical_category="NOUN">
              <Wordform form="chien"/>
              <Provenance resource="wn-b" version="1.0"/>
            </Lexeme>
            <Sense id="sense.chien" signifier="lex.fr.chien" signified="cili.i302">
              <Provenance resource="wn-b" version="1.0"/>
            </Sense>
        """, language='fr'))
        for name in ('a.xml', 'b.xml'):
            builder.process_file(tmp_path / name)
        builder.create_indexes()
        builder.cascade_delete()
        builder.insert_resources()

        builder.write_resource_summaries(tmp_path / 'summaries')

        lost = json.loads((tmp_path / 'summaries' / 'wn-b.json').read_text())['leftOut']
        assert lost == {'concepts': 1, 'ofConcepts': 2, 'senses': 0, 'ofSenses': 1, 'relations': 0}
        assert 'leftOut' not in json.loads((tmp_path / 'summaries' / 'wn-a.json').read_text())


# A lexicon's entry in a cleaning log's left_out (see cygnet_build.clean.LmfCleaner).
_CLEANED_OUT = {'synsets': 90, 'senses': 150, 'examples': 40,
                'low_confidence': {'synsets': 60, 'senses_of_synsets': 95, 'senses': 2,
                                   'definitions': 3, 'relations': 4},
                'examples_without_sense': 17}


class TestCleaningLosses:
    """What the cleaner left out of a wordnet, from the log beside its file."""

    def _sources(self, tmp_path: Path, log: dict | None) -> Path:
        sources = tmp_path / 'sources.json'
        sources.write_text(json.dumps({'wn-a': {'file': 'wn-a-1.0.xml', 'url': 'https://x/wn-a.xml',
                                                'extras': 'wn-a', 'requires': None}}))
        if log is not None:
            (tmp_path / 'wn-a-1.0_log.json').write_text(json.dumps(log))
        return sources

    def test_low_confidence_and_examples_go_in_the_summary(self, builder_summaries, tmp_path):
        sources = self._sources(tmp_path, {'left_out': {'wn-a': _CLEANED_OUT, 'other': _CLEANED_OUT}})

        builder_summaries.write_resource_summaries(tmp_path / 'summaries', sources_path=sources)

        summary = json.loads((tmp_path / 'summaries' / 'wn-a.json').read_text())
        assert summary['leftOut'] == {
            'lowConfidence': {'threshold': 0.6, 'concepts': 60, 'ofConcepts': 90, 'sensesOfConcepts': 95,
                              'senses': 2, 'ofSenses': 150, 'glosses': 3, 'relations': 4},
            'examples': 17, 'ofExamples': 40}

    def test_a_log_with_nothing_left_out_adds_nothing(self, builder_summaries, tmp_path):
        nothing = {'synsets': 90, 'senses': 150, 'examples': 40,
                   'low_confidence': {'synsets': 0, 'senses_of_synsets': 0, 'senses': 0,
                                      'definitions': 0, 'relations': 0},
                   'examples_without_sense': 0}
        sources = self._sources(tmp_path, {'left_out': {'wn-a': nothing}})

        builder_summaries.write_resource_summaries(tmp_path / 'summaries', sources_path=sources)

        assert 'leftOut' not in json.loads((tmp_path / 'summaries' / 'wn-a.json').read_text())

    def test_a_missing_or_older_log_adds_nothing(self, builder_summaries, tmp_path):
        builder_summaries.write_resource_summaries(
            tmp_path / 'none', sources_path=self._sources(tmp_path, None))
        builder_summaries.write_resource_summaries(
            tmp_path / 'older', sources_path=self._sources(tmp_path, {'format': 'wn-lmf-1.4'}))

        assert 'leftOut' not in json.loads((tmp_path / 'none' / 'wn-a.json').read_text())
        assert 'leftOut' not in json.loads((tmp_path / 'older' / 'wn-a.json').read_text())

    def test_they_are_added_to_what_the_no_definition_rule_left_out(self, builder, tmp_path):
        (tmp_path / 'wn.xml').write_text(wn_xml('wn-a', _SUMMARY_BODY + _UNDEFINED))
        builder.process_file(tmp_path / 'wn.xml')
        builder.create_indexes()
        builder.cascade_delete()
        builder.insert_resources()
        only_examples = {'synsets': 3, 'senses': 3, 'examples': 5, 'low_confidence': {},
                         'examples_without_sense': 1}
        sources = self._sources(tmp_path, {'left_out': {'wn-a': only_examples}})

        builder.write_resource_summaries(tmp_path / 'summaries', sources_path=sources)

        lost = json.loads((tmp_path / 'summaries' / 'wn-a.json').read_text())['leftOut']
        assert lost['concepts'] == 1 and lost['examples'] == 1 and lost['ofExamples'] == 5
        assert 'lowConfidence' not in lost

    def test_no_record_is_no_loss(self):
        assert cleaning_losses({}) == {}


class TestWriteWordnetSummaries:
    def test_source_url_and_archive_name_come_from_sources_json(self, builder_summaries, tmp_path):
        sources = tmp_path / 'sources.json'
        sources.write_text(json.dumps({'wn-a': {'file': 'wn-a-1.0.xml', 'url': 'https://x/wn-a-1.0.tar.xz',
                                                'extras': 'wn-a', 'requires': None}}))
        out_dir = tmp_path / 'summaries'
        builder_summaries.write_resource_summaries(out_dir, sources_path=sources, with_lmf=True)
        summary = json.loads((out_dir / 'wn-a.json').read_text())
        assert summary['sourceUrl'] == 'https://x/wn-a-1.0.tar.xz'
        assert summary['lmfFile'] == 'wn-a-1.0.tar.gz'

        plain = _write_and_load(builder_summaries, tmp_path / 'plain')
        assert 'sourceUrl' not in plain and 'lmfFile' not in plain

    def test_publications_go_to_the_summary_and_the_manifest(self, builder_summaries, tmp_path):
        sources = tmp_path / 'sources.json'
        sources.write_text(json.dumps({'wn-a': {
            'file': 'wn-a-1.0.xml', 'url': 'https://x/wn-a-1.0.tar.xz', 'extras': 'wn-a',
            'requires': None, 'publications': ['bond2013linking', 'bond2012survey']}}))
        builder_summaries.write_resource_summaries(tmp_path / 'summaries', sources_path=sources)
        summary = json.loads((tmp_path / 'summaries' / 'wn-a.json').read_text())
        assert summary['publications'] == ['bond2013linking', 'bond2012survey']

        builder_summaries.write_manifest(tmp_path / 'data', '1', sources_path=sources)
        manifest = json.loads((tmp_path / 'data' / 'manifest.json').read_text())
        by_code = {r['code']: r for r in manifest['resources']}
        assert by_code['wn-a']['publications'] == ['bond2013linking', 'bond2012survey']
        assert 'publications' not in by_code['cili']

    def test_a_resource_with_no_senses_still_names_its_source(self, builder_summaries, tmp_path):
        """A wordnet that gave the merge no sense of its own (a few of the
        kinship wordnets) keeps its download link and publications."""
        sources = tmp_path / 'sources.json'
        sources.write_text(json.dumps({'cili': {
            'file': 'c-1.xml', 'url': 'https://x/c-1.tar.xz', 'extras': 'c', 'requires': None,
            'publications': ['bond2016cili']}}))
        builder_summaries.write_resource_summaries(tmp_path / 'summaries', sources_path=sources)
        summary = json.loads((tmp_path / 'summaries' / 'cili.json').read_text())
        assert summary['sourceUrl'] == 'https://x/c-1.tar.xz'
        assert summary['publications'] == ['bond2016cili']

    def test_no_archive_name_unless_the_build_packages_the_cleaned_files(
            self, builder_summaries, tmp_path):
        """Without build.sh --with-lmf no archive is made (Step 6 does not
        run), so the summary must not name one for the page to link to; the
        original release is still named."""
        sources = tmp_path / 'sources.json'
        sources.write_text(json.dumps({'wn-a': {'file': 'wn-a-1.0.xml', 'url': 'https://x/wn-a-1.0.tar.xz',
                                                'extras': 'wn-a', 'requires': None}}))
        out_dir = tmp_path / 'summaries'
        builder_summaries.write_resource_summaries(out_dir, sources_path=sources)
        summary = json.loads((out_dir / 'wn-a.json').read_text())
        assert summary['sourceUrl'] == 'https://x/wn-a-1.0.tar.xz'
        assert 'lmfFile' not in summary

    def test_writes_one_file_per_resource(self, builder_summaries, tmp_path):
        """wn-a, and CILI, which insert_resources() always lists."""
        out_dir = tmp_path / 'summaries'
        n = builder_summaries.write_resource_summaries(out_dir)
        assert n == 2
        assert sorted(f.name for f in out_dir.iterdir()) == ['cili.json', 'wn-a.json']

    def test_class_stats_and_ili_coverage(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        assert summary['classStats'] == [{'class': 'noun', 'count': 2, 'iliCount': 2}]
        assert summary['iliPct'] == 100

    def test_gloss_and_example_counts(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        assert summary['glossCount'] == 2
        assert summary['exampleCount'] == 1

    def test_example_lemmas_name_their_class_and_concept(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        assert {(e['class'], e['form']) for e in summary['examples']} == {('noun', 'animal'), ('noun', 'dog')}
        assert all(isinstance(e['concept'], int) for e in summary['examples'])

    def test_example_lemmas_include_both_forms(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        forms = {e['form'] for e in summary['examples']}
        assert forms == {'animal', 'dog'}

    def test_concept_relation_distribution(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        assert len(summary['conceptRelations']) == 1
        rel = summary['conceptRelations'][0]
        assert rel['type'] == 'class_hyponym_of'
        assert rel['count'] == 1
        assert {'source', 'target'} <= set(rel)

    def test_a_relation_is_counted_once_in_its_stored_direction(self, builder_summaries, tmp_path):
        """A relation is stored once; there is no inverse type to count."""
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        types = [r['type'] for r in summary['conceptRelations']]
        assert types == ['class_hyponym_of']

    def test_sense_relation_distribution_with_forms(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        assert len(summary['senseRelations']) == 1
        rel = summary['senseRelations'][0]
        assert rel['type'] == 'antonym'
        # 'antonym' is symmetric: stored once, and counted once.
        assert rel['count'] == 1
        # stored from the sense with the lower rowid
        assert {rel['sourceForm'], rel['targetForm']} == {'dog', 'animal'}

    def test_stale_summary_files_are_cleared(self, builder_summaries, tmp_path):
        out_dir = tmp_path / 'summaries'
        out_dir.mkdir()
        stale = out_dir / 'stale-resource.json'
        stale.write_text('{}')
        builder_summaries.write_resource_summaries(out_dir)
        assert not stale.exists()

    def test_no_resources_no_files(self, builder, tmp_path):
        """Nothing merged, no resources: no file."""
        n = builder.write_resource_summaries(tmp_path / 'summaries')
        assert n == 0

    def test_direction_swaps_empty_without_config_path(self, builder_summaries, tmp_path):
        summary = _write_and_load(builder_summaries, tmp_path / 'summaries')
        assert summary['directionSwaps'] == []

    def test_direction_swaps_empty_when_config_missing(self, builder_summaries, tmp_path):
        out_dir = tmp_path / 'summaries'
        builder_summaries.write_resource_summaries(out_dir, tmp_path / 'nope.json')
        summary = json.loads((out_dir / 'wn-a.json').read_text())
        assert summary['directionSwaps'] == []

    def test_direction_swaps_populated_from_config(self, builder_summaries, tmp_path):
        swaps_path = tmp_path / 'relation_direction_swaps.json'
        swaps_path.write_text(json.dumps({
            'wn-a': {
                'hypernym': {'reversed': 30496, 'comparable': 30498,
                             'reversed_share': 0.9999, 'swapped': True},
                'hyponym': {'reversed': None, 'comparable': None,
                            'reversed_share': None, 'swapped': True},
            },
            'other-resource': {
                'mero_part': {'reversed': 10, 'comparable': 10,
                              'reversed_share': 1.0, 'swapped': True},
            },
        }))
        out_dir = tmp_path / 'summaries'
        builder_summaries.write_resource_summaries(out_dir, swaps_path)
        summary = json.loads((out_dir / 'wn-a.json').read_text())
        assert summary['directionSwaps'] == [
            {'relationType': 'hypernym', 'reversed': 30496, 'comparable': 30498,
             'reversedShare': 0.9999},
        ]


class TestWhatAResourceContributes:
    """Every resource in the resources table gets a summary of what it
    contributes, a wordnet or not: a wordnet (here OEWN), the GlossTag
    layer, the machine-translated glosses (mtg), CILI and PWN."""

    @pytest.fixture(scope='class')
    def summaries(self, tmp_path_factory):
        d = tmp_path_factory.mktemp('contributions')
        concepts = [cyg.Concept(f'cili.i{n}', 'noun', f'i{n}') for n in (1, 2, 3)]
        oewn = cyg.write_cyg(d / 'oewn.cyg', cyg.Header('oewn', 'OEWN', '2025', 'en'), [
            *concepts,
            cyg.Lexeme('oewn-dog-n', 'en', [cyg.Wordform('dog')]),
            cyg.Lexeme('oewn-pet-n', 'en', [cyg.Wordform('pet')]),
            cyg.Sense('oewn-dog__1.05.00..', 'oewn-dog-n', 'cili.i1'),
            cyg.Sense('oewn-pet__1.05.00..', 'oewn-pet-n', 'cili.i2'),
            cyg.Gloss('cili.i1', 'en', 'a domesticated canine'),
            cyg.Gloss('cili.i2', 'en', 'an animal kept at home')])
        layer = cyg.write_cyg(d / 'glosstag.cyg', cyg.Header('glosstag', 'GlossTag', '1', 'en'), [
            cyg.Gloss('cili.i1', 'en', 'a member of the genus Canis, a pet',
                      [(28, 31, 'oewn-pet__1.05.00..')],
                      provenance=[cyg.Provenance('glosstag', '1', '02084071-n')])])
        mtg = cyg.write_cyg(d / 'mtg.cyg', cyg.Header('mtg', 'MT', 'm', 'en'), [
            cyg.Concept('cili.i3', 'noun', 'i3'),
            cyg.Gloss('cili.i3', 'en', 'a cat', translated_from='fi',
                      provenance=[cyg.Provenance('mtg', 'm')], source_text='kissa')])
        build_test_db(d / 'c.db', d / 'p.db', [oewn, layer, mtg])
        return {f.stem: json.loads(f.read_text()) for f in (d / 'summaries').iterdir()}

    def test_every_resource_has_a_summary(self, summaries):
        assert set(summaries) == {'oewn', 'glosstag', 'mtg', 'cili'}

    def test_the_glosstag_layer(self, summaries):
        gt = summaries['glosstag']
        assert gt['glossCount'] == gt['glossesShown'] == 1
        assert gt['glossAnnotations'] == 1
        assert gt['provenance'] == {'glosses': 1}
        assert 'classStats' not in gt               # not a wordnet

    def test_the_machine_translations(self, summaries):
        assert summaries['mtg']['translations'] == {'fi': 1}
        assert summaries['mtg']['glossesShown'] == 1

    def test_a_wordnet_has_both_parts(self, summaries):
        """OEWN's gloss of dog lost to GlossTag's but is its provenance:
        it glosses two concepts, and one gloss is its text."""
        oewn = summaries['oewn']
        assert oewn['glossCount'] == 2 and oewn['glossesShown'] == 1
        assert oewn['provenance']['senses'] == 2
        assert 'glossAnnotations' not in oewn and 'translations' not in oewn
        assert oewn['classStats'] == [{'class': 'noun', 'count': 2, 'iliCount': 2}]

    def test_cili_without_a_file(self, summaries):
        """No cili.cyg was merged: CILI's row is there, with nothing of its own."""
        assert summaries['cili'] == {}

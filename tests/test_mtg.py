"""Tests for cygnet_build/mtg.py, the machine-translated glosses (mtg.cyg)."""

from pathlib import Path

from cygnet_fixtures import cygnet_to_lmf, lmf_to_cyg

from cygnet_build.format import cyg
from cygnet_build.mtg import (
    MTG_TSV_COLUMNS,
    glosses_to_translate,
    mtg_tsv_to_cyg,
    write_mtg_cyg,
)

_WORDNETS = Path(__file__).parent / 'wordnets'


class TestGlossesToTranslate:
    def test_lmf_definitions_of_non_cili_concepts_in_other_languages(self, tmp_path):
        lmf_to_cyg(_WORDNETS / 'lmf-xx.xml', tmp_path / 'lmf-xx-1.0.cyg', language='fi')
        glosses = glosses_to_translate(tmp_path)
        # xx-ghost is the only local concept; its gloss is in the
        # lexicon's language (written as fi).  The English gloss of xx-dog
        # and every CILI concept are left out.
        assert glosses == [{'definition': 'paikallinen käsite', 'definiendum_id': 'lmf-xx.xx-ghost',
                            'language': 'fi'}]

    def test_definition_language_defaults_to_the_lexicon(self, tmp_path):
        (tmp_path / 'wn-zz-1.0.xml').write_text(cygnet_to_lmf(
            '<CygnetResource id="wn-zz" language="zz" version="1.0">'
            '<Concept id="wn-zz.i1" ontological_category="NOUN"/>'
            '<Gloss definiendum="wn-zz.i1" language="zz"><AnnotatedSentence>un  chien</AnnotatedSentence></Gloss>'
            '<Gloss definiendum="wn-zz.i1" language="en"><AnnotatedSentence>a dog</AnnotatedSentence></Gloss>'
            '<Gloss definiendum="cili.i3" language="zz"><AnnotatedSentence>chien</AnnotatedSentence></Gloss>'
            '</CygnetResource>'), encoding='utf-8')
        lmf_to_cyg(tmp_path / 'wn-zz-1.0.xml', tmp_path / 'wn-zz-1.0.cyg', language='fi')
        assert glosses_to_translate(tmp_path) == [
            {'definition': 'un chien', 'definiendum_id': 'wn-zz.wn-zz.i1', 'language': 'fi'}]


    def test_linked_wordnet_definition_goes_to_the_shared_concept(self, tmp_path):
        """A wordnet outside a 'mul' release names its concepts by
        dc:identifier; its definition is of the release's concept, as in
        the merge.  The file names sort the wordnet before the release."""
        head = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">\n')
        (tmp_path / 'zkin-0.2.xml').write_text(
            head + '<Lexicon id="zkin" label="K" language="mul" email="e" license="l" version="0.2">'
            '<Synset id="zkin-Fa" ili="in" partOfSpeech="n" dc:identifier="k:Fa">'
            '<Definition language="en">father</Definition></Synset>'
            '</Lexicon></LexicalResource>', encoding='utf-8')
        (tmp_path / 'wn-cs-1.0.xml').write_text(
            head + '<Lexicon id="wn-cs" label="C" language="cs" email="e" license="l" version="1.0">'
            '<Synset id="wn-cs-Fa" ili="" partOfSpeech="n" dc:identifier="k:Fa">'
            '<Definition>mužský rodič</Definition></Synset>'
            '<Synset id="wn-cs-dog" ili="" partOfSpeech="n" dc:identifier="other:dog">'
            '<Definition>psovitá šelma</Definition></Synset>'
            '</Lexicon></LexicalResource>', encoding='utf-8')
        for name in ('zkin-0.2', 'wn-cs-1.0'):
            lmf_to_cyg(tmp_path / f'{name}.xml', tmp_path / f'{name}.cyg')
        assert glosses_to_translate(tmp_path) == [
            {'definition': 'mužský rodič', 'definiendum_id': 'zkin.zkin-Fa', 'language': 'cs'},
            {'definition': 'psovitá šelma', 'definiendum_id': 'wn-cs.wn-cs-dog', 'language': 'cs'}]


class TestWriteMtgCyg:
    def test_glosses_and_blank_translations_skipped(self, tmp_path):
        path = tmp_path / 'mtg.cyg'
        n = write_mtg_cyg([
            {'definiendum_id': 'cili.i3', 'source_language': 'fr', 'translated_definition': ' a  dog '},
            {'definiendum_id': 'lmf-xx.xx-ghost', 'source_language': 'xx', 'translated_definition': ''},
        ], path)
        assert n == 1
        assert cyg.validate(path) == []
        header, records = cyg.read_cyg(path)
        assert header.id == 'mtg'
        assert records == [cyg.Gloss('cili.i3', 'en', 'a dog', translated_from='fr',
                                     provenance=[cyg.Provenance('mtg', '1.0')])]

    def test_tsv_of_an_earlier_release_converted(self, tmp_path):
        tsv = tmp_path / 'mtg.tsv'
        tsv.write_text('\t'.join(MTG_TSV_COLUMNS) + '\ncili.i3\ten\tfr\ta dog\n',
                       encoding='utf-8')
        assert mtg_tsv_to_cyg(tsv, tmp_path / 'mtg.cyg') == 1
        records = cyg.read_cyg(tmp_path / 'mtg.cyg')[1]
        assert [(r.definiendum, r.text, r.translated_from) for r in records] == [
            ('cili.i3', 'a dog', 'fr')]

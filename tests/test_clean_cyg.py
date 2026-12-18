"""Tests for the .cyg output of the cleaner (pass C of cygnet_build/clean.py)."""

import json
from pathlib import Path

import pytest

from cygnet_build.cili import CiliIndex
from cygnet_build.clean import (
    CHANGED_SUFFIX,
    CleanOptions,
    LmfCleaner,
    source_version,
)
from cygnet_build.format.cyg import (
    Concept,
    Example,
    Gloss,
    Lexeme,
    Relation,
    Sense,
    read_cyg,
    validate,
)
from cygnet_build.multilex import SharedConcepts
from cygnet_build.wordnets import LABELLED

from test_clean import _entry, _lexicon, _sense, _synset

_WORDNETS = Path(__file__).parent / 'wordnets'
_CILI = CiliIndex({'i1': 'NOUN', 'i2': 'NOUN', 'i3': 'VERB', 'i4': 'ADJ', 'i5': 'NOUN'})


class _Linker:
    """Stands in for the example linker (whose NLP models take seconds to
    load): a sense's word is where its written form occurs in the text."""

    def __init__(self, language):
        self.model = 'test'
        self.prefetched_docs = {}

    def load(self):
        pass

    def prefetch_docs(self, items):
        pass

    def locate(self, text, candidates):
        for sense, form in candidates:
            at = text.find(form)
            if at >= 0:
                return sense, at, at + len(form)
        return None


@pytest.fixture(autouse=True)
def _fast_linker(monkeypatch):
    monkeypatch.setattr('cygnet_build.clean.ExampleLinker', _Linker)


def _cyg(tmp_path: Path, text: str, options=None, cili=_CILI):
    """Clean *text* writing a .cyg file; (result, header, records by type, log)."""
    src = tmp_path / 'src.xml'
    src.write_text(text, encoding='utf-8')
    result = LmfCleaner(src, cili, options).clean(tmp_path / 'out', tmp_path / 'cyg')
    assert validate(result.cyg) == []
    header, records = read_cyg(result.cyg)
    by_type: dict[type, list] = {}
    for record in records:
        by_type.setdefault(type(record), []).append(record)
    log = json.loads(result.log.read_text(encoding='utf-8'))
    return result, header, by_type, log


def _rels(by_type, kind='concept'):
    return {(r.relation_type, r.source, r.target)
            for r in by_type.get(Relation, []) if r.kind == kind}


def test_fixture_is_written_and_valid(tmp_path):
    result = LmfCleaner(_WORDNETS / 'lmf-xx.xml', _CILI, CleanOptions(language='fi')).clean(
        tmp_path / 'out', tmp_path / 'cyg')
    assert result.cyg == tmp_path / 'cyg' / 'lmf-xx-1.0.cyg'
    assert validate(result.cyg) == []
    assert result.languages == ('en', 'fi')     # a gloss is in English
    # the LMF output is still written beside it, as before
    assert result.output.exists()


def test_header(tmp_path):
    text = _lexicon(_entry('e1', 'dog', _sense('s1', 'tt-1')) + _synset('tt-1', 'i1'),
                    language='arb', version='2.0' + CHANGED_SUFFIX,
                    extra=' citation="Cite me"')
    options = CleanOptions(built_by='cygnet-clean abc')
    result, header, _by, _log = _cyg(tmp_path, text, options)
    assert result.cyg.name == 'tt-2.0.cyg'
    assert (header.id, header.label, header.version, header.language) == ('tt', 'Test', '2.0', 'ar')
    assert (header.licence, header.licence_url) == (
        'CC BY 4.0', 'https://creativecommons.org/licenses/by/4.0/')
    assert header.citation == 'Cite me' and header.built_by == 'cygnet-clean abc'


def test_source_version_strips_the_old_suffixes():
    assert source_version('1.0' + CHANGED_SUFFIX) == '1.0'
    assert source_version('1.0.\U0001f9a2') == '1.0'
    assert source_version('1.0') == '1.0'
    assert CHANGED_SUFFIX == '.cyg-lmf'


@pytest.mark.parametrize('code, expected', [
    ('cmn-Hans', 'zh'), ('zsm', 'ms'), ('tl', 'fil'), ('en', 'en'), ('pt-BR', 'pt-BR'),
])
def test_language_is_normalised(tmp_path, code, expected):
    text = _lexicon(_entry('e1', 'w', _sense('s1', 'tt-1')) + _synset('tt-1', 'i1'),
                    language=code)
    _result, header, by_type, _log = _cyg(tmp_path, text)
    assert header.language == expected
    assert {lx.language for lx in by_type[Lexeme]} == {expected}


def test_invalid_language_fails_the_file(tmp_path):
    src = tmp_path / 'bad-src.xml'
    src.write_text(_lexicon(_entry('e1', 'w', _sense('s1', 'tt-1')) + _synset('tt-1', 'i1'),
                            language='xx-not-a-tag'), encoding='utf-8')
    with pytest.raises(ValueError, match=r'bad-src\.xml: lexicon tt: invalid'):
        LmfCleaner(src, _CILI).clean(tmp_path / 'out', tmp_path / 'cyg')
    # without a .cyg directory the LMF is cleaned as before
    assert LmfCleaner(src, _CILI).clean(tmp_path / 'out').output.exists()


def test_classes_in_order(tmp_path):
    """CILI first, then the synset's part of speech, then the lemmas'
    majority, then hyponymy neighbours; a concept left without one is
    dropped, with its senses, and counted."""
    body = (
        _entry('e1', 'a', _sense('s1', 'tt-cili')) +           # i3 is a VERB in CILI
        _entry('e2', 'b', _sense('s2', 'tt-pos'), pos='v') +
        _entry('e3', 'c', _sense('s3', 'tt-lem'), pos='r') +
        _entry('e4', 'd', _sense('s4', 'tt-lem'), pos='r') +
        _entry('e5', 'e', _sense('s5', 'tt-lem'), pos='n') +
        _entry('e6', 'f', _sense('s6', 'tt-nb'), pos='u') +
        _entry('e7', 'g', _sense('s7', 'tt-none'), pos='u') +
        _synset('tt-cili', 'i3', pos='n') +
        _synset('tt-pos', '', pos='v') +
        _synset('tt-lem', '', pos='u') +
        _synset('tt-nb', '', '    <SynsetRelation relType="hypernym" target="tt-pos"/>\n',
                pos='u') +
        _synset('tt-none', '', pos='u')
    )
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body))
    classes = {c.id: c.cls for c in by_type[Concept]}
    assert classes == {'cili.i3': 'verb', 'tt.tt-pos': 'verb', 'tt.tt-lem': 'adv',
                       'tt.tt-nb': 'verb'}
    cyg_log = log['cyg']
    assert cyg_log['class_from'] == {'cili': 1, 'synset': 1, 'lemmas': 1, 'neighbours': 1}
    assert cyg_log['without_class'] == {'concepts': 1, 'senses': 1, 'lexemes': 1}
    assert 's7' not in {s.id for s in by_type[Sense]}
    assert 'g' not in {w.form for lx in by_type[Lexeme] for w in lx.wordforms}


def test_relations_are_mapped(tmp_path):
    """Through the registry: flipped where the LMF name reads the other
    way, a symmetric one written once, the rest dropped and counted."""
    body = (
        _entry('e1', 'dog', _sense('s1', 'tt-1',
               '      <SenseRelation relType="antonym" target="s2"/>\n'
               '      <SenseRelation relType="derivation" target="s2"/>\n'
               '      <SenseRelation relType="has_metaphor" target="s2"/>\n')) +
        _entry('e2', 'cat', _sense('s2', 'tt-2',
               '      <SenseRelation relType="antonym" target="s1"/>\n')) +
        _entry('e3', 'tail', _sense('s3', 'tt-3')) +
        _entry('e4', 'big', _sense('s4', 'tt-4'), pos='a') +
        _entry('e5', 'size', _sense('s5', 'tt-5')) +
        _synset('tt-1', 'i1', '    <SynsetRelation relType="hypernym" target="tt-2"/>\n'
                              '    <SynsetRelation relType="mero_part" target="tt-3"/>\n'
                              '    <SynsetRelation relType="domain_topic" target="tt-2"/>\n'
                              '    <SynsetRelation relType="similar" target="tt-2"/>\n') +
        _synset('tt-2', 'i2', '    <SynsetRelation relType="similar" target="tt-1"/>\n') +
        _synset('tt-3', 'i5') +
        _synset('tt-4', 'i4', pos='a') +
        _synset('tt-5', '', '    <SynsetRelation relType="attribute" target="tt-4"/>\n')
    )
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body))
    assert _rels(by_type) == {
        ('class_hyponym_of', 'cili.i1', 'cili.i2'),
        ('part_meronym_of', 'cili.i5', 'cili.i1'),     # mero_part flipped
        ('similar', 'cili.i1', 'cili.i2'),             # symmetric: once
        ('value_of', 'cili.i4', 'tt.tt-5'),            # adj -> noun
    }
    assert _rels(by_type, 'sense') == {
        ('antonym', 's1', 's2'),
        ('morphological_derivation', 's1', 's2'),      # dog / cat: lemmas differ
        ('metaphor_of', 's2', 's1'),                   # has_metaphor flipped
    }
    dropped = log['cyg']['relations_dropped']
    assert dropped['concept'] == {'domain_topic': 1}
    assert dropped['sense'] == {}


def test_derivation_is_zero_or_morphological(tmp_path):
    """A WN-LMF derivation link becomes zero_derivation between senses of
    the same lemma (ignoring case; different lexemes, classes), else
    morphological_derivation; undirected, so written once from the lower
    id however many directions the source gives it."""
    body = (
        _entry('e1', 'fish', _sense('s1', 'tt-1',
               '      <SenseRelation relType="derivation" target="s2"/>\n'
               '      <SenseRelation relType="derivation" target="s3"/>\n')) +
        _entry('e2', 'fish', _sense('s2', 'tt-2',
               '      <SenseRelation relType="derivation" target="s1"/>\n'), pos='v') +
        _entry('e3', 'fisher', _sense('s3', 'tt-1',
               '      <SenseRelation relType="derivation" target="s1"/>\n')) +
        _entry('e4', 'Braille', _sense('s4', 'tt-1')) +
        _entry('e5', 'braille', _sense('s5', 'tt-2',
               '      <SenseRelation relType="derivation" target="s4"/>\n'), pos='v') +
        _synset('tt-1', 'i1') + _synset('tt-2', 'i3', pos='v')
    )
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body))
    assert _rels(by_type, 'sense') == {
        ('zero_derivation', 's1', 's2'),
        ('morphological_derivation', 's1', 's3'),
        ('zero_derivation', 's4', 's5'),               # Braille / braille: case ignored
    }
    assert log['cyg']['derivations'] == {'zero_derivation': 2, 'morphological_derivation': 1}


def test_pertainym_and_sense_similar(tmp_path):
    """pertainym is kept as written (atomic pertainym_of atom); sense-level
    similar is kept, symmetric, once."""
    body = (
        _entry('e1', 'atomic', _sense('s1', 'tt-4',
               '      <SenseRelation relType="pertainym" target="s2"/>\n'
               '      <SenseRelation relType="similar" target="s3"/>\n'), pos='a') +
        _entry('e2', 'atom', _sense('s2', 'tt-1')) +
        _entry('e3', 'nuclear', _sense('s3', 'tt-4',
               '      <SenseRelation relType="similar" target="s1"/>\n'), pos='a') +
        _synset('tt-1', 'i1') + _synset('tt-4', 'i4', pos='a')
    )
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body))
    assert _rels(by_type, 'sense') == {
        ('pertainym_of', 's1', 's2'),
        ('similar', 's1', 's3'),
    }
    assert log['cyg']['relations_dropped']['sense'] == {}


def test_ili_and_provenance_are_kept(tmp_path):
    body = (_entry('e1', 'dog', _sense('s1', 'tt-1')) + _synset('tt-1', 'i1') +
            _entry('e2', 'x', _sense('s2', 'tt-2')) + _synset('tt-2', ''))
    _r, _h, by_type, _log = _cyg(tmp_path, _lexicon(body, version='3.1'))
    concepts = {c.id: c for c in by_type[Concept]}
    assert concepts['cili.i1'].ili == 'i1'
    assert concepts['tt.tt-2'].ili is None
    prov = concepts['cili.i1'].provenance[0]
    assert (prov.resource, prov.version, prov.original_id) == ('tt', '3.1', 'tt-1')
    sense = next(s for s in by_type[Sense] if s.id == 's1')
    assert sense.signified == 'cili.i1'
    assert sense.provenance[0].original_id == 's1'


def test_glosses_examples_and_truncation(tmp_path):
    body = (
        _entry('e1', 'dog', _sense('s1', 'tt-1',
               '      <Example>the dog barked</Example>\n')) +
        _synset('tt-1', 'i1',
                '    <Definition>a domestic animal...</Definition>\n'
                '    <Definition language="de">ein Haustier</Definition>\n'
                '    <Example>a dog moved to its sense</Example>\n'
                '    <Example>left on the concept</Example>\n')
    )
    options = CleanOptions(truncated_suffixes=('...',))
    _r, _h, by_type, _log = _cyg(tmp_path, _lexicon(body, language='en'), options)
    glosses = {(g.language, g.text, g.truncated) for g in by_type[Gloss]}
    assert glosses == {('en', 'a domestic animal...', True), ('de', 'ein Haustier', False)}
    examples = {e.text: e.annotations for e in by_type[Example]}
    # A synset example goes to the sense whose word it contains; one in
    # which no sense's word is found is discarded and logged.
    assert examples == {'the dog barked': [(4, 7, 's1')],
                        'a dog moved to its sense': [(2, 5, 's1')]}
    assert _log['cyg']['examples']['discarded_by_reason']['wordform_not_found'] == 1


def test_gloss_language_follows_the_wordnets_toml_value(tmp_path):
    """A Definition without a language of its own (or with one that cannot
    be made valid) takes the source's gloss_language, not its lexicon's;
    one with a valid language keeps it."""
    body = (
        _entry('e1', 'koira', _sense('s1', 'tt-1')) +
        _synset('tt-1', 'i1',
                '    <Definition>a domesticated carnivorous mammal</Definition>\n'
                '    <Definition language="fi">kotieläin, joka haukkuu</Definition>\n'
                '    <Definition language="!!">a member of the genus Canis</Definition>\n')
    )
    _r, header, by_type, log = _cyg(tmp_path, _lexicon(body, language='fi'),
                                    CleanOptions(gloss_language='en'))
    assert header.language == 'fi'
    assert [(g.language, g.text) for g in by_type[Gloss]] == [
        ('en', 'a domesticated carnivorous mammal'),
        ('fi', 'kotieläin, joka haukkuu'),
        ('en', 'a member of the genus Canis')]
    assert log['cyg']['invalid_gloss_languages'] == {'!!': 1}
    assert log['cyg']['languages'] == ['en', 'fi']
    # where each language came from, counted per language
    assert log['cyg']['gloss_language_from'] == {
        'labelled': {'fi': 1}, 'gloss_language': {'en': 2}, 'lexicon': {}}


def test_gloss_language_labelled_uses_the_sources_labels(tmp_path):
    """gloss_language = "labelled": every Definition's own label is used,
    and the log says they all came from the source."""
    body = (
        _entry('e1', 'pes', _sense('s1', 'tt-1')) +
        _synset('tt-1', 'i1',
                '    <Definition language="sl">domača žival</Definition>\n'
                '    <Definition language="en">a domestic animal</Definition>\n')
    )
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body, language='sl'),
                                CleanOptions(gloss_language=LABELLED))
    assert [(g.language, g.text) for g in by_type[Gloss]] == [
        ('sl', 'domača žival'), ('en', 'a domestic animal')]
    assert log['cyg']['gloss_language_from'] == {
        'labelled': {'en': 1, 'sl': 1}, 'gloss_language': {}, 'lexicon': {}}
    assert log['gloss_language'] == LABELLED


@pytest.mark.parametrize('definition, what', [
    ('<Definition>domača žival</Definition>', 'no language label'),
    ('<Definition language="!!">domača žival</Definition>', "an invalid language label '!!'"),
])
def test_gloss_language_labelled_refuses_an_unlabelled_gloss(tmp_path, definition, what):
    """A source said to label every gloss that leaves one unlabelled (or
    labels it with an invalid code) fails to clean, naming the synset."""
    body = (_entry('e1', 'pes', _sense('s1', 'tt-1')) +
            _synset('tt-1', 'i1', f'    {definition}\n'))
    with pytest.raises(ValueError, match='labels every gloss') as info:
        _cyg(tmp_path, _lexicon(body, language='sl'), CleanOptions(gloss_language=LABELLED))
    assert 'tt-1' in str(info.value) and what in str(info.value)


def test_without_a_gloss_language_glosses_take_their_lexicons(tmp_path):
    """No gloss_language (a wordnets.toml of the old format): the lexicon's."""
    body = _entry('e1', 'koira', _sense('s1', 'tt-1')) + _synset(
        'tt-1', 'i1', '    <Definition>kotieläin</Definition>\n')
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body, language='fi'))
    assert [(g.language, g.text) for g in by_type[Gloss]] == [('fi', 'kotieläin')]
    assert log['cyg']['gloss_language_from']['lexicon'] == {'fi': 1}


def test_mul_release_concepts_file(tmp_path):
    """The concepts lexicon of a multi-lexicon release has concepts named
    by its dc:identifier, and no lexemes (its entries are placeholders)."""
    text = _lexicon(
        _entry('e1', 'brother', _sense('s1', 'k-1')) +
        _synset('k-1', '', attrs=' dc:identifier="KIN:brother"'),
        lid='k', language='mul')
    options = CleanOptions(shared=SharedConcepts({'KIN:brother': None}, 'concepts'))
    _r, header, by_type, log = _cyg(tmp_path, text, options)
    assert header.language == 'mul'
    assert [c.id for c in by_type[Concept]] == ['k.KINx003Abrother']
    assert Lexeme not in by_type and Sense not in by_type
    assert log['cyg']['gaps_and_placeholders'] == 1


def test_a_synset_example_goes_to_the_sense_it_contains(tmp_path):
    """Every sense of the synset is tried; the example is attached to the
    one whose word is in it."""
    body = (_entry('e1', 'hound', _sense('s1', 'tt-1')) +
            _entry('e2', 'dog', _sense('s2', 'tt-1')) +
            _synset('tt-1', 'i1', '    <Example>a dog barked</Example>\n'))
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body))
    (example,) = by_type[Example]
    assert (example.text, example.annotations) == ('a dog barked', [(2, 5, 's2')])
    assert log['cyg']['examples']['kept'] == 1


def test_one_sentence_of_several_senses_is_stored_once(tmp_path):
    body = (_entry('e1', 'dog', _sense('s1', 'tt-1', '      <Example>the dog and the cat</Example>\n')) +
            _entry('e2', 'cat', _sense('s2', 'tt-2')) +
            _synset('tt-1', 'i1') +
            _synset('tt-2', 'i2', '    <Example>the dog and the cat</Example>\n'))
    _r, _h, by_type, _log = _cyg(tmp_path, _lexicon(body))
    (example,) = by_type[Example]
    assert example.annotations == [(4, 7, 's1'), (16, 19, 's2')]


def test_a_bad_span_is_discarded_and_logged(tmp_path, monkeypatch):
    """A span that does not index the example's text (the Galnet crash:
    (20, 37) in a 35-character text) drops the example; cleaning goes on."""
    monkeypatch.setattr(_Linker, 'locate', lambda self, text, candidates: (candidates[0][0], 20, 37))
    text = 'a brusquidade dos seus antagonistas'
    body = (_entry('e1', 'antagonista', _sense('s1', 'tt-1', f'      <Example>{text}</Example>\n')) +
            _synset('tt-1', 'i1'))
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body, language='gl'))
    assert Example not in by_type
    examples = log['cyg']['examples']
    assert examples['discarded_by_reason']['bad_span'] == 1
    assert examples['bad_spans'][0]['text'] == text


@pytest.mark.parametrize('ili', ['', 'in', ' i1', 'i1 ', 'I1', 'x7', 'ili-1'])
def test_a_value_that_is_not_an_ili_means_no_ili(tmp_path, ili):
    """ili="" and ili="in" (WN-LMF's 'propose a new ILI') mean the synset has
    no ILI; so does any other value that is not i and digits, which is
    logged.  The concept keeps its own id."""
    body = _entry('e1', 'dog', _sense('s1', 'tt-1')) + _synset('tt-1', ili)
    _r, _h, by_type, log = _cyg(tmp_path, _lexicon(body))
    (concept,) = by_type[Concept]
    assert (concept.id, concept.ili) == ('tt.tt-1', None)
    junk = ili not in ('', 'in')
    assert log['junk_ili']['count'] == junk
    assert log['junk_ili']['synsets'] == ({'tt-1': ili} if junk else {})

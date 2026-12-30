"""Tests for cygnet_build/clean.py, the per-source WN-LMF cleaner."""

import json
from pathlib import Path

import pytest
from lxml import etree

from cygnet_build.cili import CiliIndex
from cygnet_build.clean import (
    CHANGED_SUFFIX,
    DOCTYPE,
    XML_DECL,
    CleanOptions,
    LmfCleaner,
    normalise_text,
    validate_lmf,
)
from cygnet_build.multilex import SharedConcepts

_WORDNETS = Path(__file__).parent / 'wordnets'
_DC = 'https://globalwordnet.github.io/schemas/dc/'
_HEADER = f'{XML_DECL}\n{DOCTYPE}\n<LexicalResource xmlns:dc="{_DC}">\n'
_CILI = CiliIndex({f'i{n}': 'NOUN' for n in range(1, 20)})


def _lexicon(body: str, lid: str = 'tt', language: str = 'tt', version: str = '1.0',
             extra: str = '') -> str:
    return (f'{_HEADER}<Lexicon id="{lid}" label="Test" language="{language}" email="e" '
            f'license="https://creativecommons.org/licenses/by/4.0/" version="{version}" '
            f'url="u"{extra}>\n{body}</Lexicon>\n</LexicalResource>\n')


def _entry(eid: str, form: str, senses: str, pos: str = 'n') -> str:
    return (f'  <LexicalEntry id="{eid}">\n    <Lemma writtenForm="{form}" partOfSpeech="{pos}"/>\n'
            f'{senses}  </LexicalEntry>\n')


def _sense(sid: str, synset: str, inner: str = '', attrs: str = '') -> str:
    if inner:
        return f'    <Sense id="{sid}" synset="{synset}"{attrs}>\n{inner}    </Sense>\n'
    return f'    <Sense id="{sid}" synset="{synset}"{attrs}/>\n'


def _synset(sid: str, ili: str, inner: str = '', attrs: str = '', pos: str = 'n') -> str:
    return f'  <Synset id="{sid}" ili="{ili}" partOfSpeech="{pos}"{attrs}>\n{inner}  </Synset>\n'


def _clean(tmp_path: Path, text: str, cili=_CILI, options=None, name='src.xml'):
    src = tmp_path / name
    src.write_text(text, encoding='utf-8')
    result = LmfCleaner(src, cili, options).clean(tmp_path / 'out')
    tree = etree.parse(str(result.output))
    log = json.loads(result.log.read_text(encoding='utf-8'))
    return result, tree, log


class TestNormaliseText:
    def test_nfc_whitespace_and_entities(self):
        assert normalise_text('  a\u0301   b\n c &#39;d ') == "á b c 'd"
        assert normalise_text(None) == ''
        assert normalise_text('   ') == ''


class TestFixtureEndToEnd:
    """tests/wordnets/lmf-xx.xml through the cleaner (the merge fixture,
    which carries one of everything the cleaner handles)."""

    @pytest.fixture(scope='class')
    def cleaned(self, tmp_path_factory):
        out = tmp_path_factory.mktemp('clean_fixture')
        result = LmfCleaner(_WORDNETS / 'lmf-xx.xml', _CILI).clean(out)
        return result, etree.parse(str(result.output)), json.loads(result.log.read_text())

    def test_header_version_and_note(self, cleaned):
        result, tree, _log = cleaned
        head = result.output.read_text(encoding='utf-8').splitlines()[:2]
        assert head == [XML_DECL, DOCTYPE]
        lexicon = tree.getroot()[0]
        assert lexicon.get('version') == '1.0' + CHANGED_SUFFIX
        assert 'cleaned by Cygnet' in lexicon.get('note')
        assert result.output.name == 'lmf-xx-1.0.xml'
        assert result.changed

    def test_duplicate_entry_merged_with_its_id_noted(self, cleaned):
        _r, tree, log = cleaned
        ids = [e.get('id') for e in tree.iter('LexicalEntry')]
        assert 'xx-koira-n' in ids and 'xx-koira-n-dup' not in ids
        koira = tree.find('.//LexicalEntry[@id="xx-koira-n"]')
        assert koira.get('note') == 'merged=xx-koira-n-dup'
        assert [s.get('id') for s in koira.iter('Sense')] == ['xx-koira-n-1']
        assert koira.find('Lemma/Pronunciation').text == 'ˈkoi̯rɑ'
        assert log['lexeme_merging']['total_merges'] == 1
        assert log['duplicate_senses']['count'] == 1

    def test_entry_whose_only_sense_dangles_is_dropped_gap_kept(self, cleaned):
        _r, tree, log = cleaned
        ids = [e.get('id') for e in tree.iter('LexicalEntry')]
        assert 'xx-orpo-n' not in ids
        assert tree.find('.//Sense[@id="xx-gap-n-1"]').get('lexicalized') == 'false'
        assert log['synset_not_found']['count'] == 1

    def test_every_definition_has_a_language(self, cleaned):
        _r, tree, _log = cleaned
        langs = {d.get('language') for d in tree.iter('Definition')}
        assert None not in langs and langs == {'xx', 'en'}

    def test_relations_forward_only_symmetric_once(self, cleaned):
        _r, tree, log = cleaned
        def rels(sid):
            return [(r.get('relType'), r.get('target')) for r in
                    tree.find(f'.//Synset[@id="{sid}"]').iter('SynsetRelation')]
        assert ('hypernym', 'xx-animal') in rels('xx-dog')
        assert all(t != 'hyponym' for t, _ in rels('xx-animal'))
        assert rels('xx-animal') == [('mero_part', 'xx-cat')]       # was cat holo_part animal
        assert ('hypernym', 'xx-nowhere') not in rels('xx-dog')       # dangling
        kissa = tree.find('.//Sense[@id="xx-kissa-n-1"]')
        koira = tree.find('.//Sense[@id="xx-koira-n-1"]')
        assert sorted(r.get('relType') for r in kissa.iter('SenseRelation')) == ['antonym', 'derivation']
        assert list(koira.iter('SenseRelation')) == []                # lower id keeps symmetric ones
        rp = log['relation_processing']
        assert rp['inverse_direction_turned']['concept_relations']['count'] == 2
        assert rp['dangling_removed']['concept_relations']['count'] == 1
        assert rp['duplicates_removed']['concept_relations']['count'] == 1

    def test_dc_type_attributes_survive(self, cleaned):
        _r, tree, _log = cleaned
        cat = tree.find('.//Synset[@id="xx-cat"]')
        dim = next(r for r in cat.iter('SynsetRelation') if r.get('relType') == 'diminutive')
        assert dim.get(f'{{{_DC}}}type') == 'xx:56'
        assert dim.get(f'{{{_DC}}}description') == 'pikku'
        dog = tree.find('.//Synset[@id="xx-dog"]')
        other = next(r for r in dog.iter('SynsetRelation') if r.get('relType') == 'other')
        assert other.get(f'{{{_DC}}}type') == 'https://example.org/schema/pet'

    def test_sense_examples_get_offsets_source_notes_kept(self, cleaned):
        _r, tree, _log = cleaned
        koira = tree.find('.//Sense[@id="xx-koira-n-1"]')
        notes = [(e.text, e.get('note')) for e in koira.iter('Example')]
        assert notes == [('Koira haukkuu.', 'offsets=0,5'), ('Se on eläin.', None),
                         ('Iso koira juoksee.', 'R=1;offsets=4,9')]

    def test_unlinkable_synset_example_stays(self, cleaned):
        _r, tree, log = cleaned
        dog = tree.find('.//Synset[@id="xx-dog"]')
        assert [e.text for e in dog.iter('Example')] == ['Tämä esimerkki jää synsetille.']
        assert log['statistics']['examples']['left_on_synset'] == 1
        lost = log['left_out']['lmf-xx']
        # The synset example, and the sense example 'Se on eläin.', in which
        # the sense's word is not found: neither goes into the .cyg file.
        assert lost['examples_without_sense'] == 2
        assert lost['examples'] == len(etree.parse(str(_WORDNETS / 'lmf-xx.xml')).findall('.//Example'))

    def test_output_validates_with_wn(self, cleaned):
        result, _tree, _log = cleaned
        errors, _warnings = validate_lmf(result.output)
        assert errors == []

    def test_cleaning_the_output_again_changes_nothing(self, cleaned, tmp_path):
        result, _tree, _log = cleaned
        again = LmfCleaner(result.output, _CILI).clean(tmp_path)
        assert not again.changed
        assert again.output.read_bytes() == result.output.read_bytes()
        again_tree = etree.parse(str(again.output))
        assert again_tree.getroot()[0].get('version') == '1.0' + CHANGED_SUFFIX  # not appended twice


class TestSynsetExamples:
    def test_blank_example_does_not_shift_the_moved_ones(self, tmp_path):
        """Pass A numbers the non-blank examples of a synset; pass B must
        count the same way, or a blank example before one that moved under
        a sense leaves the moved one duplicated on the synset and drops
        the wrong one after it."""
        text = _lexicon(
            _entry('e1', 'koira', _sense('s1', 'y1'))
            + _synset('y1', 'i1',
                      '    <Definition>d</Definition>\n'
                      '    <Example> </Example>\n'
                      '    <Example>Koira haukkuu.</Example>\n'
                      '    <Example>Ei vastaavaa sanaa.</Example>\n'))
        _r, tree, log = _clean(tmp_path, text)
        assert [e.text for e in tree.find('.//Synset').iter('Example')] == ['Ei vastaavaa sanaa.']
        assert [e.text for e in tree.find('.//Sense').iter('Example')] == ['Koira haukkuu.']
        assert log['changes']['examples.blank'] == 1
        assert log['changes']['examples.moved_to_sense'] == 1


class TestPassThrough:
    def test_clean_source_is_copied_byte_for_byte(self, tmp_path):
        text = _lexicon(_entry('e1', 'word', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="tt">a word</Definition>\n'))
        result, _tree, log = _clean(tmp_path, text)
        assert not result.changed
        assert log['unchanged'] is True and log['changes'] == {}
        assert result.output.read_text(encoding='utf-8') == text

    def test_header_alone_forces_a_rewrite(self, tmp_path):
        text = _lexicon(_entry('e1', 'word', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="tt">a word</Definition>\n'))
        text = text.replace(XML_DECL, "<?xml version='1.0' encoding='UTF-8'?>")
        result, tree, log = _clean(tmp_path, text)
        assert result.changed
        assert 'header' in log['metadata_changes']
        assert result.output.read_text(encoding='utf-8').startswith(XML_DECL)
        assert tree.getroot()[0].get('version') == '1.0' + CHANGED_SUFFIX

    @pytest.mark.parametrize('old', ['http://purl.org/dc/elements/1.1/',
                                     'http://globalwordnet.github.io/schemas/dc/'])
    def test_an_older_dc_namespace_is_replaced_by_the_one_of_wn_lmf_1_4(self, tmp_path, old):
        # WN-LMF 1.0 files declare Dublin Core's own namespace; the 1.4 DTD
        # the cleaned file names fixes another, so the old one must not stay
        # on the root nor come back on the elements written under it.
        d = '    <Definition language="tt" dc:source="a book">a word</Definition>\n'
        text = _lexicon(
            _entry('e1', 'word', _sense('s1', 'y1', '      <SenseRelation relType="antonym" '
                                                    'target="s2" dc:type="direct"/>\n'))
            + _entry('e2', 'other', _sense('s2', 'y2'))
            + _synset('y1', 'i1', d, attrs=' dc:identifier="k:1"')
            + _synset('y2', 'i2', d + '    <SynsetRelation relType="hyponym" target="y1" '
                                      'dc:source="x"/>\n'),
            extra=' dc:publisher="P"').replace(_DC, old)
        result, tree, log = _clean(tmp_path, text)
        written = result.output.read_text(encoding='utf-8')
        assert result.changed
        assert log['metadata_changes']['dc_namespace'] == {'from': old, 'to': _DC}
        assert log['changes']['metadata.dc_namespace'] == 1
        assert written.count('xmlns:dc=') == 1 and old not in written
        assert tree.getroot().nsmap == {'dc': _DC}
        assert tree.getroot()[0].get(f'{{{_DC}}}publisher') == 'P'
        assert tree.find('.//Synset[@id="y1"]').get(f'{{{_DC}}}identifier') == 'k:1'
        assert tree.find('.//Definition').get(f'{{{_DC}}}source') == 'a book'
        assert tree.find('.//SenseRelation').get(f'{{{_DC}}}type') == 'direct'
        # the hyponym is turned into a hypernym on y1: an element made here
        assert tree.find('.//Synset[@id="y1"]/SynsetRelation').get(f'{{{_DC}}}source') == 'x'
        assert result.dtd_errors == ()
        assert validate_lmf(result.output)[0] == []
        # and the cleaned file is clean
        again = LmfCleaner(result.output, _CILI).clean(tmp_path / 'again')
        assert not again.changed


class TestDtdCheck:
    def test_a_cleaned_file_is_checked_against_the_dtd(self, tmp_path):
        text = _lexicon(_entry('e1', 'w', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'))
        result, _tree, log = _clean(tmp_path, text)
        assert result.dtd_errors == ()
        assert log['dtd'] == {'valid': True, 'errors': 0, 'first': []}

    def test_a_fault_of_the_source_that_is_left_is_reported_and_the_file_written(self, tmp_path):
        # an id has to be an XML name; no pass repairs one that is not
        text = _lexicon(_entry("e'1", 'w', _sense('s 1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'))
        result, tree, log = _clean(tmp_path, text)
        assert tree.find('.//LexicalEntry').get('id') == "e'1"
        assert len(result.dtd_errors) == 2
        assert log['dtd']['valid'] is False and log['dtd']['errors'] == 2
        assert log['dtd']['first'] == list(result.dtd_errors)
        assert 'attribute id of LexicalEntry is not valid' in log['dtd']['first'][0]
        assert log['dtd']['first'][0].startswith('line 5: ')

    def test_the_log_keeps_only_the_first_messages(self, tmp_path):
        text = _lexicon(''.join(_entry(f"e'{n}", f'w{n}', _sense(f's{n}', 'y1')) for n in range(15))
                        + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'))
        result, _tree, log = _clean(tmp_path, text)
        assert len(result.dtd_errors) == log['dtd']['errors'] == 15
        assert len(log['dtd']['first']) == 10

    def test_no_check_when_no_wn_lmf_file_is_written(self, tmp_path):
        src = tmp_path / 'src.xml'
        src.write_text(_lexicon(_entry('e1', 'w', _sense('s1', 'y1')) + _synset('y1', 'i1')),
                       encoding='utf-8')
        result = LmfCleaner(src, _CILI).clean(tmp_path / 'out', write_lmf=False)
        assert result.dtd_errors is None and not result.output.exists()
        assert 'dtd' not in json.loads(result.log.read_text(encoding='utf-8'))


class TestMetadata:
    def test_language_fix_and_known_licence_error(self, tmp_path):
        text = _lexicon(_entry('e1', 'w', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="uk">d</Definition>\n'),
                        lid='wordnet_lv', language='ua')
        _r, tree, log = _clean(tmp_path, text)
        lexicon = tree.getroot()[0]
        assert lexicon.get('language') == 'uk'
        assert lexicon.get('license') == 'https://creativecommons.org/licenses/by-sa/4.0/'
        assert log['metadata_changes']['language'] == {'from': 'ua', 'to': 'uk'}
        assert 'license' in log['metadata_changes']

    def test_language_override(self, tmp_path):
        text = _lexicon(_entry('e1', 'w', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="ar">d</Definition>\n'),
                        language='ar')
        _r, tree, _log = _clean(tmp_path, text, options=CleanOptions(language='arb'))
        assert tree.getroot()[0].get('language') == 'ar'   # made canonical


class TestLmfFixes:
    """What the cleaned WN-LMF file takes from Cygnet's decisions: the clean
    licence and language code, and a partOfSpeech where there is none."""

    def test_the_licence_and_language_are_made_clean(self, tmp_path):
        text = _lexicon(_entry('e1', 'w', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition>d</Definition>\n'),
                        language='cmn-Hans')
        text = text.replace('license="https://creativecommons.org/licenses/by/4.0/"',
                            'license="CC BY 4.0"')
        result, tree, log = _clean(tmp_path, text)
        lexicon = tree.getroot()[0]
        assert lexicon.get('language') == 'zh'
        assert lexicon.get('license') == 'https://creativecommons.org/licenses/by/4.0/'
        assert lexicon.get(f'{{{_DC}}}rights') == 'CC BY 4.0'
        assert tree.find('.//Definition').get('language') == 'zh'
        assert log['metadata_changes']['language'] == {'from': 'cmn-Hans', 'to': 'zh'}
        assert log['metadata_changes']['license'] == {
            'from': 'CC BY 4.0', 'to': 'https://creativecommons.org/licenses/by/4.0/'}
        assert lexicon.get('version') == '1.0' + CHANGED_SUFFIX
        assert validate_lmf(result.output)[0] == []

    def test_definitions_say_their_gloss_language(self, tmp_path):
        """Each Definition says its language: its own, else the source's
        gloss_language (wordnets.toml), not its lexicon's."""
        text = _lexicon(_entry('e1', 'w', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition>a word</Definition>\n'
                                              '    <Definition language="tt">sana</Definition>\n'),
                        language='fi')
        result, tree, log = _clean(tmp_path, text, options=CleanOptions(gloss_language='en'))
        assert [(d.get('language'), d.text) for d in tree.iter('Definition')] == [
            ('en', 'a word'), ('tt', 'sana')]
        assert log['gloss_language'] == 'en'
        assert validate_lmf(result.output)[0] == []

    def test_a_missing_part_of_speech_is_inferred_and_a_given_one_kept(self, tmp_path):
        """y1 ('u') takes CILI's class, y2 (none) its lemma's; y3 keeps 's'
        and y4 keeps 'v' although CILI says noun; y5 keeps 't' (phrase),
        which the database does not know.  The entries with none take
        their synsets' class."""
        d = '    <Definition language="tt">d</Definition>\n'
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1'), pos='u')
            + _entry('e2', 'b', _sense('s2', 'y2'), pos='v')
            + _entry('e3', 'c', _sense('s3', 'y3') + _sense('s6', 'y6'), pos='')
            + _entry('e4', 'd', _sense('s4', 'y4'))
            + _entry('e5', 'e f', _sense('s5', 'y5'), pos='t')
            + _synset('y1', 'i1', d, pos='u') + _synset('y2', '', d, pos='')
            + _synset('y3', 'i3', d, pos='s') + _synset('y4', 'i4', d, pos='v')
            + _synset('y5', '', d, pos='t') + _synset('y6', '', d, pos='a'))
        _r, tree, log = _clean(tmp_path, text)
        synsets = {s.get('id'): s.get('partOfSpeech') for s in tree.iter('Synset')}
        assert synsets == {'y1': 'n', 'y2': 'v', 'y3': 's', 'y4': 'v', 'y5': 't', 'y6': 'a'}
        lemmas = {e.get('id'): e.find('Lemma').get('partOfSpeech')
                  for e in tree.iter('LexicalEntry')}
        assert lemmas == {'e1': 'n', 'e2': 'v', 'e3': 'a', 'e4': 'n', 'e5': 't'}
        assert log['changes']['synsets.pos_inferred'] == 2
        assert log['changes']['entries.pos_inferred'] == 2

    def test_an_entry_whose_synsets_disagree_stays_unknown(self, tmp_path):
        d = '    <Definition language="tt">d</Definition>\n'
        text = _lexicon(_entry('e1', 'a', _sense('s1', 'y1') + _sense('s2', 'y2'), pos='u')
                        + _synset('y1', '', d, pos='n') + _synset('y2', '', d, pos='v'))
        _r, tree, _log = _clean(tmp_path, text)
        assert tree.find('.//Lemma').get('partOfSpeech') == 'u'
        assert [s.get('partOfSpeech') for s in tree.iter('Synset')] == ['n', 'v']

    def test_a_synset_with_no_class_goes_with_its_senses(self, tmp_path):
        """No ILI, no partOfSpeech, a lemma of none and no hyponymy: no
        class, so it is left out (as in the .cyg file), and its entry too."""
        d = '    <Definition language="tt">d</Definition>\n'
        text = _lexicon(_entry('e1', 'a', _sense('s1', 'y1'))
                        + _entry('e2', 'b', _sense('s2', 'y2', '      <SenseRelation relType="antonym" target="s1"/>\n'), pos='u')
                        + _synset('y1', 'i1', d)
                        + _synset('y2', '', d + '    <SynsetRelation relType="similar" target="y1"/>\n', pos='u'))
        result, tree, log = _clean(tmp_path, text)
        assert [s.get('id') for s in tree.iter('Synset')] == ['y1']
        assert [e.get('id') for e in tree.iter('LexicalEntry')] == ['e1']
        assert list(tree.iter('SenseRelation')) == [] and list(tree.iter('SynsetRelation')) == []
        assert log['changes']['synsets.no_class'] == 1
        assert validate_lmf(result.output)[0] == []


class TestTrimming:
    def test_low_confidence_elements_dropped(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'w', _sense('s1', 'y1')
                   + _sense('s2', 'y2', attrs=' confidenceScore="0.3"'))
            + _entry('e2', 'v', _sense('s3', 'y2', '      <SenseRelation relType="antonym" target="s1" confidenceScore="0.1"/>\n'))
            + _synset('y1', 'i1', '    <Definition language="tt">keep</Definition>\n'
                                  '    <Definition language="tt" confidenceScore="0.2">drop</Definition>\n'
                                  '    <SynsetRelation relType="hypernym" target="y3"/>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">d</Definition>\n')
            + _synset('y3', 'i3', '    <Definition language="tt">gone</Definition>\n', attrs=' confidenceScore="0.5"'))
        _r, tree, log = _clean(tmp_path, text)
        assert [s.get('id') for s in tree.iter('Synset')] == ['y1', 'y2']
        assert [s.get('id') for s in tree.iter('Sense')] == ['s1', 's3']
        assert [d.text for d in tree.find('.//Synset[@id="y1"]').iter('Definition')] == ['keep']
        assert list(tree.iter('SynsetRelation')) == [] and list(tree.iter('SenseRelation')) == []
        assert log['low_confidence_skipped'] == {'synsets': 1, 'senses': 1, 'definitions': 1,
                                                 'relations': 1}
        assert log['left_out'] == {'tt': {
            'synsets': 3, 'senses': 3, 'examples': 0,
            'low_confidence': {'synsets': 1, 'senses_of_synsets': 0, 'senses': 1,
                               'definitions': 1, 'relations': 1},
            'examples_without_sense': 0}}

    def test_members_that_name_senses_lose_the_ones_that_are_gone(self, tmp_path):
        d = '    <Definition language="tt">d</Definition>\n'
        low = ' confidenceScore="0.3"'
        text = _lexicon(
            _entry('e1', 'w', _sense('s1', 'y1'))
            + _entry('e2', 'v', _sense('s2', 'y1', attrs=low) + _sense('s4', 'y2', attrs=low))
            + _entry('e3', 'u', _sense('s3', 'y1'))
            + _synset('y1', 'i1', d, attrs=' members="s3 s2 s1"')
            + _synset('y2', 'i2', d, attrs=' members="s4"'))
        result, tree, _log = _clean(tmp_path, text)
        assert tree.find('.//Synset[@id="y1"]').get('members') == 's3 s1'
        # IDREFS cannot be empty: the attribute goes with its last member
        assert 'members' not in tree.find('.//Synset[@id="y2"]').attrib
        assert result.dtd_errors == ()
        assert validate_lmf(result.output)[0] == []

    def test_members_that_name_entries_are_kept_in_their_order(self, tmp_path):
        # WN-LMF lets members name entries (as OEWN's do) as well as senses
        d = '    <Definition language="tt">d</Definition>\n'
        low = ' confidenceScore="0.3"'
        text = _lexicon(
            _entry('e1', 'w', _sense('s1', 'y1'))
            + _entry('e1b', 'w', _sense('s1b', 'y2'))                       # merged into e1
            + _entry('e2', 'v', _sense('s2', 'y1', attrs=low) + _sense('s2b', 'y3'))
            + _entry('e3', 'u', _sense('s3', 'y1'))
            + _entry('e9', 'z', _sense('s9', 'y4', attrs=low))             # dropped with its sense
            + _synset('y1', 'i1', d, attrs=' members="e3 e2 e1"')
            + _synset('y2', 'i2', d, attrs=' members="e1b"')
            + _synset('y3', 'i3', d, attrs=' members="e2"')
            + _synset('y4', 'i4', d, attrs=' members="e9"'))
        result, tree, log = _clean(tmp_path, text)
        assert log['changes']['entries.merged'] == 1
        members = {s.get('id'): s.get('members') for s in tree.iter('Synset')}
        # e2 has no sense of y1 left; e1b is named by the entry it merged into
        assert members == {'y1': 'e3 e1', 'y2': 'e1', 'y3': 'e2', 'y4': None}
        assert result.dtd_errors == ()
        assert validate_lmf(result.output)[0] == []
        again = LmfCleaner(result.output, _CILI).clean(tmp_path / 'again')
        assert not again.changed

    def test_senses_of_a_low_confidence_synset_are_counted_with_it(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'w', _sense('s1', 'y1') + _sense('s2', 'y2'))
            + _entry('e2', 'v', _sense('s3', 'y2'))
            + _synset('y1', 'i1', '    <Definition language="tt">keep</Definition>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">gone</Definition>\n',
                      attrs=' confidenceScore="0.5"'))
        _r, tree, log = _clean(tmp_path, text)
        assert [s.get('id') for s in tree.iter('Sense')] == ['s1']
        low = log['left_out']['tt']['low_confidence']
        assert (low['synsets'], low['senses_of_synsets'], low['senses']) == (1, 2, 0)

    def test_an_example_under_a_low_confidence_element_is_one_of_the_sources(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'w', _sense('s1', 'y1')
                   + _sense('s2', 'y1', '      <Example>w once</Example>\n', attrs=' confidenceScore="0.3"'))
            + _synset('y1', 'i1', '    <Definition language="tt">keep</Definition>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">gone</Definition>\n'
                                  '    <Example>w twice</Example>\n    <Example> </Example>\n',
                      attrs=' confidenceScore="0.5"'))
        _r, tree, log = _clean(tmp_path, text)
        assert list(tree.iter('Example')) == []
        assert log['left_out']['tt']['examples'] == 2
        assert log['left_out']['tt']['examples_without_sense'] == 0

    def test_what_is_left_out_is_counted_for_each_lexicon(self, tmp_path):
        one = _lexicon(_entry('e1', 'w', _sense('s1', 'y1', attrs=' confidenceScore="0.3"')
                              + _sense('s2', 'y1'))
                       + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'))
        two = ('<Lexicon id="uu" label="Other" language="tt" email="e" '
               'license="https://creativecommons.org/licenses/by/4.0/" version="1.0" url="u">\n'
               + _entry('f1', 'x', _sense('t1', 'z1'))
               + _synset('z1', 'i2', '    <Definition language="tt" confidenceScore="0.2">d</Definition>\n')
               + '</Lexicon>\n')
        text = one.replace('</LexicalResource>', two + '</LexicalResource>')
        _r, _tree, log = _clean(tmp_path, text)
        lost = log['left_out']
        assert lost['tt']['senses'] == 2 and lost['tt']['low_confidence']['senses'] == 1
        assert lost['tt']['low_confidence']['definitions'] == 0
        assert lost['uu']['senses'] == 1 and lost['uu']['low_confidence']['senses'] == 0
        assert lost['uu']['low_confidence']['definitions'] == 1

    def test_repeated_and_unknown_ilis_are_cleared(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1')) + _entry('e2', 'b', _sense('s2', 'y2'))
            + _entry('e3', 'c', _sense('s3', 'y3'))
            + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n')
            + _synset('y2', 'i1', '    <Definition language="tt">d</Definition>\n')
            + _synset('y3', 'i999', '    <Definition language="tt">d</Definition>\n'))
        _r, tree, log = _clean(tmp_path, text)
        assert [s.get('ili') for s in tree.iter('Synset')] == ['', '', '']
        assert log['repeated_ili']['synsets'] == {'i1': ['y1', 'y2']}
        assert log['missing_cili_concepts']['count'] == 1

    def test_ili_definition_on_a_real_ili_is_dropped(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1')) + _entry('e2', 'b', _sense('s2', 'y2'))
            + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'
                                  '    <ILIDefinition>spurious</ILIDefinition>\n')
            + _synset('y2', 'in', '    <Definition language="tt">d</Definition>\n'
                                  '    <ILIDefinition>a proposed  concept</ILIDefinition>\n'))
        _r, tree, log = _clean(tmp_path, text)
        assert [d.text for d in tree.iter('ILIDefinition')] == ['a proposed concept']
        assert log['changes']['synsets.ili_definition_spurious'] == 1

    def test_invalid_pos_is_inferred_and_blank_text_goes(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'w', _sense('s1', 'y1', '      <Example>   </Example>\n'), pos='')
            + _synset('y1', 'i1', '    <Definition language="tt">  spaced   out </Definition>\n'
                                  '    <Definition language="tt"></Definition>\n', pos='q'))
        _r, tree, log = _clean(tmp_path, text)
        # recorded as invalid, then inferred from CILI's class (noun)
        assert tree.find('.//Lemma').get('partOfSpeech') == 'n'
        assert tree.find('.//Synset').get('partOfSpeech') == 'n'
        assert [d.text for d in tree.iter('Definition')] == ['spaced out']
        assert list(tree.iter('Example')) == []
        assert log['invalid_pos_values'] == {'': 1, 'q': 1}
        assert log['blank_removed'] == {'definitions': 1, 'examples': 1}


class TestRelations:
    def test_direction_swap_moves_the_relation(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1')) + _entry('e2', 'b', _sense('s2', 'y2'))
            + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'
                                  '    <SynsetRelation relType="mero_part" target="y2"/>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">d</Definition>\n'))
        options = CleanOptions(direction_swaps=frozenset({'mero_part', 'holo_part'}),
                               swap_stats={'mero_part': {'reversed': 9, 'comparable': 9}})
        _r, tree, log = _clean(tmp_path, text, options=options)
        assert list(tree.find('.//Synset[@id="y1"]').iter('SynsetRelation')) == []
        y2 = [(r.get('relType'), r.get('target')) for r in tree.find('.//Synset[@id="y2"]').iter('SynsetRelation')]
        assert y2 == [('mero_part', 'y1')]
        assert log['statistics']['direction_swaps'] == {'holo_part': None,
                                                        'mero_part': {'reversed': 9, 'comparable': 9}}

    def test_swapped_pair_declared_both_ways_yields_one_relation(self, tmp_path):
        """A source that declares both mero_part and holo_part the wrong way
        round ends up with one correct mero_part, not a reversed pair."""
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1')) + _entry('e2', 'b', _sense('s2', 'y2'))
            + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'
                                  '    <SynsetRelation relType="mero_part" target="y2"/>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">d</Definition>\n'
                                  '    <SynsetRelation relType="holo_part" target="y1"/>\n'))
        options = CleanOptions(direction_swaps=frozenset({'mero_part', 'holo_part'}))
        _r, tree, _log = _clean(tmp_path, text, options=options)
        rels = [(s.get('id'), r.get('relType'), r.get('target'))
                for s in tree.iter('Synset') for r in s.iter('SynsetRelation')]
        assert rels == [('y2', 'mero_part', 'y1')]

    def test_drop_relations_leaves_a_type_out(self, tmp_path):
        """wordnets.toml drop_relations (plWordNet's "attribute"): the
        type goes, the others stay, and the log counts it."""
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1')) + _entry('e2', 'b', _sense('s2', 'y2'))
            + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'
                                  '    <SynsetRelation relType="attribute" target="y2"/>\n'
                                  '    <SynsetRelation relType="hypernym" target="y2"/>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">d</Definition>\n'))
        options = CleanOptions(drop_relations=frozenset({'attribute'}))
        _r, tree, log = _clean(tmp_path, text, options=options)
        assert [r.get('relType') for r in tree.iter('SynsetRelation')] == ['hypernym']
        assert log['relation_processing']['dropped_by_config']['concept_relations'] == {
            'count': 1, 'by_type': {'attribute': 1}}

    def test_self_loop_removed_unknown_type_kept(self, tmp_path):
        text = _lexicon(
            _entry('e1', 'a', _sense('s1', 'y1')) + _entry('e2', 'b', _sense('s2', 'y2'))
            + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'
                                  '    <SynsetRelation relType="hypernym" target="y1"/>\n'
                                  '    <SynsetRelation relType="other" dc:type="plwn:19" target="y2"/>\n')
            + _synset('y2', 'i2', '    <Definition language="tt">d</Definition>\n'))
        _r, tree, log = _clean(tmp_path, text)
        rels = [(r.get('relType'), r.get(f'{{{_DC}}}type')) for r in tree.iter('SynsetRelation')]
        assert rels == [('other', 'plwn:19')]
        assert log['relation_processing']['self_loops_removed']['concept_relations']['count'] == 1


class TestMulRelease:
    def test_member_gets_requires_and_ili_from_the_concepts(self, tmp_path):
        shared = SharedConcepts({'k:Fa': 'i7', 'k:Mo': None}, 'member')
        text = _lexicon(
            _entry('e1', 'isä', _sense('s1', 'y1')) + _entry('e2', 'äiti', _sense('s2', 'y2'))
            + _synset('y1', '', '', attrs=' dc:identifier="k:Fa"')
            + _synset('y2', '', '', attrs=' dc:identifier="k:Mo"'),
            lid='kin-fi', language='fi')
        options = CleanOptions(shared=shared, requires=('kin', '0.2'))
        _r, tree, log = _clean(tmp_path, text, options=options)
        lexicon = tree.getroot()[0]
        assert lexicon[0].tag == 'Requires' and lexicon[0].get('ref') == 'kin'
        assert [s.get('ili') for s in tree.iter('Synset')] == ['i7', '']
        assert log['changes']['synsets.ili_filled'] == 1
        assert log['changes']['metadata.requires'] == 1

    def test_existing_requires_takes_the_cleaned_concepts_version(self, tmp_path):
        """A member's own Requires names the upstream version; the cleaned
        concepts lexicon may carry CHANGED_SUFFIX, and the member must
        require that, once."""
        shared = SharedConcepts({'k:Mo': None}, 'member')
        text = _lexicon('  <Requires ref="kin" version="0.2"/>\n'
                        + _entry('e1', 'äiti', _sense('s1', 'y1'))
                        + _synset('y1', '', '    <Definition language="fi">d</Definition>\n',
                                  attrs=' dc:identifier="k:Mo"'),
                        lid='kin-fi', language='fi')
        cleaned = CleanOptions(shared=shared, requires=('kin', '0.2' + CHANGED_SUFFIX))
        _r, tree, log = _clean(tmp_path, text, options=cleaned)
        requires = tree.findall('.//Requires')
        assert [(r.get('ref'), r.get('version')) for r in requires] == [('kin', '0.2' + CHANGED_SUFFIX)]
        assert log['changes']['metadata.requires'] == 1
        assert log['metadata_changes']['requires'] == {'from': 'kin 0.2', 'to': 'kin 0.2' + CHANGED_SUFFIX}

        same = CleanOptions(shared=shared, requires=('kin', '0.2'))
        _r, tree, log = _clean(tmp_path, text, options=same, name='same.xml')
        assert [r.get('version') for r in tree.findall('.//Requires')] == ['0.2']
        assert 'metadata.requires' not in log['changes']

    def test_requires_with_the_id_of_wn_lmf_1_1_is_written_with_ref(self, tmp_path):
        # WN-LMF 1.1 to 1.3 name the required lexicon by id, 1.4 by ref, and
        # the cleaned file is a 1.4 file
        text = _lexicon('  <Requires id="omw-en" version="1.4" url="http://x"/>\n'
                        + _entry('e1', 'w', _sense('s1', 'y1'))
                        + _synset('y1', 'i1', '    <Definition language="tt">d</Definition>\n'))
        result, tree, log = _clean(tmp_path, text)
        assert result.changed and log['changes']['metadata.requires_ref'] == 1
        assert dict(tree.find('.//Requires').attrib) == {'ref': 'omw-en', 'version': '1.4', 'url': 'http://x'}
        assert result.dtd_errors == ()
        again = LmfCleaner(result.output, _CILI).clean(tmp_path / 'again')
        assert not again.changed

    def test_requires_with_id_is_replaced_by_the_cleaned_concepts_version(self, tmp_path):
        shared = SharedConcepts({'k:Mo': None}, 'member')
        text = _lexicon('  <Requires id="kin" version="0.2"/>\n'
                        + _entry('e1', 'äiti', _sense('s1', 'y1'))
                        + _synset('y1', '', '    <Definition language="fi">d</Definition>\n',
                                  attrs=' dc:identifier="k:Mo"'),
                        lid='kin-fi', language='fi')
        cleaned = CleanOptions(shared=shared, requires=('kin', '0.2' + CHANGED_SUFFIX))
        _r, tree, log = _clean(tmp_path, text, options=cleaned)
        assert [dict(r.attrib) for r in tree.findall('.//Requires')] == [
            {'ref': 'kin', 'version': '0.2' + CHANGED_SUFFIX}]
        assert log['metadata_changes']['requires'] == {'from': 'kin 0.2', 'to': 'kin 0.2' + CHANGED_SUFFIX}

    def test_member_that_needs_only_requires_is_still_rewritten(self, tmp_path):
        """A member whose only edit is the Requires element must not pass
        through unchanged, or the merge cannot tell whose concepts it uses."""
        shared = SharedConcepts({'k:Mo': None}, 'member')
        text = _lexicon(_entry('e1', 'äiti', _sense('s1', 'y1'))
                        + _synset('y1', '', '    <Definition language="fi">d</Definition>\n',
                                  attrs=' dc:identifier="k:Mo"'),
                        lid='kin-fi', language='fi')
        result, tree, log = _clean(tmp_path, text, options=CleanOptions(shared=shared, requires=('kin', '0.2')))
        assert result.changed
        assert tree.getroot()[0][0].tag == 'Requires'
        assert log['changes'] == {'metadata.requires': 1}


class TestCiliIndex:
    def test_from_tsv_and_lookup(self, tmp_path):
        tsv = tmp_path / 'cili.tsv'
        tsv.write_text('ili_id\tstatus\tsuperseded_by\torigin\tdefinition\n'
                       'i1\t1\t\tpwn-3.0:00001740-a\tgloss one\n'
                       'i2\t1\t\tpwn-3.0:00002098-n\tgloss  two\n', encoding='utf-8')
        index = CiliIndex.from_tsv(tsv)
        assert 'i1' in index and 'i2' in index and 'i3' not in index
        assert index.pos('i1') == 'ADJ' and index.pos('i2') == 'NOUN'
        assert len(index) == 2

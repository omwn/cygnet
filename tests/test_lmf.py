"""Tests for cygnet_build/lmf.py: the relation tables and helpers shared by the
cleaning, merge and export sides."""

import json

import pytest
from lxml import etree

from cygnet_build import lmf
from cygnet_build.lmf import (
    CONCEPT_INVERSE_ONLY_TYPES,
    CONCEPT_REVERSE_RELATIONS,
    CONCEPT_SYMMETRIC_TYPES,
    SENSE_INVERSE_ONLY_TYPES,
    SENSE_REVERSE_RELATIONS,
    below_confidence_threshold,
    inverse_only_types,
    is_forward_relation,
    load_direction_swap_config,
    symmetric_types,
)


class TestRelationTables:
    def test_inverse_dicts_drop_only_the_none_entries(self):
        assert lmf.INVERSE_CONCEPT_RELATIONS['hypernym'] == 'hyponym'
        assert lmf.INVERSE_CONCEPT_RELATIONS['antonym'] == 'antonym'
        assert 'other' not in lmf.INVERSE_CONCEPT_RELATIONS
        assert 'pertainym' not in lmf.INVERSE_SENSE_RELATIONS

    def test_inverse_only_types_are_values_that_are_not_keys(self):
        reverse = {'hypernym': 'hyponym', 'antonym': 'antonym', 'other': None,
                   'both': 'ways', 'ways': 'both'}
        assert inverse_only_types(reverse) == {'hyponym'}
        assert symmetric_types(reverse) == {'antonym'}

    def test_known_inverse_only_and_symmetric_types(self):
        assert {'hyponym', 'holo_part', 'is_caused_by', 'has_domain_topic'} <= CONCEPT_INVERSE_ONLY_TYPES
        assert not {'hypernym', 'mero_part', 'antonym', 'other'} & CONCEPT_INVERSE_ONLY_TYPES
        assert {'antonym', 'similar', 'eq_synonym', 'derivation'} <= CONCEPT_SYMMETRIC_TYPES
        assert {'has_feminine', 'is_exemplified_by'} <= SENSE_INVERSE_ONLY_TYPES


class TestIsForwardRelation:
    def test_forward_type_is_written_whatever_the_ids(self):
        assert is_forward_relation('hypernym', 5, 2, CONCEPT_REVERSE_RELATIONS)
        assert is_forward_relation('mero_part', 2, 5, CONCEPT_REVERSE_RELATIONS)

    def test_inverse_only_type_is_never_written(self):
        assert not is_forward_relation('hyponym', 2, 5, CONCEPT_REVERSE_RELATIONS)
        assert not is_forward_relation('has_feminine', 2, 5, SENSE_REVERSE_RELATIONS)

    def test_symmetric_type_is_written_once_from_the_lower_id(self):
        assert is_forward_relation('antonym', 2, 5, CONCEPT_REVERSE_RELATIONS)
        assert not is_forward_relation('antonym', 5, 2, CONCEPT_REVERSE_RELATIONS)
        assert not is_forward_relation('similar', 3, 3, CONCEPT_REVERSE_RELATIONS)

    def test_type_without_inverse_and_unknown_type_are_written(self):
        assert is_forward_relation('other', 5, 2, CONCEPT_REVERSE_RELATIONS)
        assert is_forward_relation('pertainym', 5, 2, SENSE_REVERSE_RELATIONS)
        assert is_forward_relation('plwn:19', 5, 2, CONCEPT_REVERSE_RELATIONS)


class TestBelowConfidenceThreshold:
    @pytest.mark.parametrize('xml, expected', [
        ('<Synset id="s"/>', False),
        ('<Synset id="s" confidenceScore="1.0"/>', False),
        ('<Synset id="s" confidenceScore="0.6"/>', False),
        ('<Synset id="s" confidenceScore="0.5"/>', True),
        ('<Synset id="s" confidenceScore="high"/>', False),
        ('<Synset id="s" xmlns:dc="https://globalwordnet.github.io/schemas/dc/" dc:confidence="0.2"/>', True),
    ])
    def test_threshold(self, xml, expected):
        assert below_confidence_threshold(etree.fromstring(xml)) is expected


class TestLoadDirectionSwapConfig:
    def test_missing_file_means_no_swaps(self, tmp_path):
        assert load_direction_swap_config(tmp_path / 'none.json') == ({}, {})

    def test_swapped_types_and_measured_stats(self, tmp_path):
        path = tmp_path / 'swaps.json'
        path.write_text(json.dumps({
            'plwn': {
                'mero_part': {'reversed': 925, 'comparable': 935, 'reversed_share': 0.989, 'swapped': True},
                'holo_part': {'reversed': None, 'comparable': None, 'reversed_share': None, 'swapped': True},
                'hypernym': {'reversed': 1, 'comparable': 900, 'reversed_share': 0.001, 'swapped': False},
            },
        }))
        swaps, stats = load_direction_swap_config(path)
        assert swaps == {'plwn': frozenset({'mero_part', 'holo_part'})}
        assert stats == {'plwn': {
            'mero_part': {'reversed': 925, 'comparable': 935, 'reversed_share': 0.989},
            'hypernym': {'reversed': 1, 'comparable': 900, 'reversed_share': 0.001},
        }}


_LMF = (lmf.XML_DECL + '\n{doctype}\n<LexicalResource xmlns:dc="{dc}">\n'
        '<Lexicon id="tt" label="t" language="tt" email="e" license="l" version="1">\n'
        '{requires}'
        '<LexicalEntry id="{entry}"><Lemma writtenForm="w" partOfSpeech="n"/>'
        '<Sense id="s1" synset="{synset}"/></LexicalEntry>\n'
        '<Synset id="y1" ili="" partOfSpeech="n"><Definition>{text}</Definition></Synset>\n'
        '</Lexicon>\n</LexicalResource>\n')


class TestDtdErrors:
    def _file(self, tmp_path, **parts):
        fields = {'doctype': lmf.DOCTYPE, 'dc': lmf.DC_NS, 'requires': '', 'entry': 'e1',
                  'synset': 'y1', 'text': 'd', **parts}
        path = tmp_path / 'wn.xml'
        path.write_text(_LMF.format(**fields), encoding='utf-8')
        return path

    def test_a_valid_file_has_none(self, tmp_path):
        assert lmf.dtd_errors(self._file(tmp_path)) == []
        http = lmf.DOCTYPE.replace('https://', 'http://')
        assert lmf.dtd_errors(str(self._file(tmp_path, doctype=http))) == []

    @pytest.mark.parametrize('parts, message', [
        ({'entry': "e'1"}, 'line 5: Syntax of value for attribute id of LexicalEntry is not valid'),
        ({'entry': 'e 1'}, 'line 5: Syntax of value for attribute id of LexicalEntry is not valid'),
        ({'entry': 's1'}, 'line 5: ID s1 already defined'),
        ({'synset': 'y2'}, 'line 5: IDREF attribute synset references an unknown ID "y2"'),
        ({'requires': '<Requires id="x" version="1"/>'},
         'line 5: Element Requires does not carry attribute ref'),
        ({'dc': 'http://purl.org/dc/elements/1.1/'},
         'line 3: Value for attribute xmlns:dc of LexicalResource must be '
         '"https://globalwordnet.github.io/schemas/dc/"'),
    ])
    def test_what_the_dtd_does_not_allow_is_reported_with_its_line(self, tmp_path, parts, message):
        assert message in lmf.dtd_errors(self._file(tmp_path, **parts))

    def test_a_file_that_names_no_dtd_or_another_one_is_not_valid(self, tmp_path):
        assert lmf.dtd_errors(self._file(tmp_path, doctype=''))
        other = lmf.DOCTYPE.replace('WN-LMF-1.4.dtd', 'WN-LMF-9.9.dtd')
        assert lmf.dtd_errors(self._file(tmp_path, doctype=other))

    def test_nothing_else_the_file_names_is_read(self, tmp_path):
        other = tmp_path / 'other.txt'
        other.write_text('text of another file', encoding='utf-8')
        doctype = lmf.DOCTYPE[:-1] + f' [<!ENTITY x SYSTEM "{other.as_uri()}">]>'
        path = self._file(tmp_path, doctype=doctype, text='&x;')
        assert lmf.dtd_errors(path) == []

        def definition(resolver) -> str:
            parser = etree.XMLParser(resolve_entities=True, no_network=True)
            if resolver:
                parser.resolvers.add(resolver)
            return etree.parse(str(path), parser).findtext('.//Definition')

        # a parser that puts entities in reads the file, unless it has the resolver
        assert definition(None) == 'text of another file'
        assert not definition(lmf._LocalDtd(str(path)))


class TestSerialise:
    _NEW = 'https://globalwordnet.github.io/schemas/dc/'
    _OLD = 'http://purl.org/dc/elements/1.1/'

    def test_the_declaration_of_a_detached_element_is_removed(self):
        root = etree.fromstring(f'<R xmlns:dc="{self._NEW}"><Synset id="y" dc:source="s"/></R>')
        assert lmf.serialise(root[0]) == '    <Synset id="y" dc:source="s"/>\n'

    def test_no_declaration_of_an_older_or_nested_dc_namespace_stays(self):
        root = etree.fromstring(f'<R xmlns:dc="{self._OLD}"><Synset id="y" dc:source="s"/></R>')
        synset = root[0]
        synset.append(lmf.relation_element('SynsetRelation', 'other', 't', subtype='kind'))
        assert f'xmlns:dc="{self._NEW}"' in etree.tostring(synset, encoding='unicode')
        assert lmf.serialise(synset) == ('    <Synset id="y" dc:source="s">'
                                         '<SynsetRelation relType="other" dc:type="kind" '
                                         'target="t"/></Synset>\n')

    def test_text_and_attribute_values_that_look_like_a_declaration_are_left(self):
        looks = f' xmlns:dc="{self._OLD}"'
        root = etree.fromstring(f'<R xmlns:dc="{self._OLD}"><Synset id="y"><Definition/>'
                                '<Example/></Synset></R>')
        synset = root[0]
        synset[0].text = f'a > b{looks}'
        synset[1].set('note', f'x > y{looks}')
        again = etree.fromstring(f'<R xmlns:dc="{self._NEW}">{lmf.serialise(synset)}</R>')[0]
        assert again[0].text == f'a > b{looks}'
        assert again[1].get('note') == f'x > y{looks}'
        assert 'xmlns:dc' not in lmf.serialise(synset).split('>')[0]


class TestLmfReadingHelpers:
    def test_pos_label(self):
        assert [lmf.pos_label(p) for p in ('n', 's', 'u', '', None, 'zz')] == [
            'NOUN', 'ADJ', 'UNK', 'UNK', 'UNK', 'UNK']

    def test_entry_written_forms_lemma_first_then_sorted_distinct(self):
        entry = etree.fromstring(
            '<LexicalEntry id="e"><Lemma writtenForm="zebra" partOfSpeech="n"/>'
            '<Form writtenForm="zebras"/><Form writtenForm="Zebra"/><Form writtenForm="zebra"/>'
            '<Form/></LexicalEntry>')
        assert lmf.entry_written_forms(entry) == ['zebra', 'Zebra', 'zebras']
        assert lmf.entry_written_forms(etree.fromstring('<LexicalEntry id="e"/>')) == []

    def test_relation_type_and_subtype(self):
        dc = 'xmlns:dc="https://globalwordnet.github.io/schemas/dc/"'
        plain = etree.fromstring(f'<SynsetRelation {dc} relType="hypernym" target="t"/>')
        other = etree.fromstring(
            f'<SynsetRelation {dc} relType="other" dc:type="https://w3id.org/own/schema/agent" target="t"/>')
        finer = etree.fromstring(
            f'<SynsetRelation {dc} relType="diminutive" dc:type="plwn:56" dc:description="x" target="t"/>')
        assert lmf.relation_type(plain) == 'hypernym'
        assert lmf.relation_type(other) == 'agent'
        assert lmf.relation_subtype(other, 'agent') == (None, None)
        assert lmf.relation_type(finer) == 'diminutive'
        assert lmf.relation_subtype(finer, 'diminutive') == ('plwn:56', 'x')

    def test_parse_note_keeps_source_keys_and_ignores_bare_notes(self):
        assert lmf.parse_note('R=1;F=2;offsets=0,3') == {'R': '1', 'F': '2', 'offsets': '0,3'}
        assert lmf.parse_note('@is_primary') == {}
        assert lmf.parse_note('offsets=0,3;offsets=5,8') == {'offsets': '0,3'}
        assert lmf.parse_note(None) == {}

    @pytest.mark.parametrize('note, expected', [
        ('offsets=0,5', [(0, 5)]),
        ('offsets=0,5 6,8', [(0, 5), (6, 8)]),
        ('R=1;offsets=6,8', [(6, 8)]),
        ('offsets=5,0', []),          # reversed
        ('offsets=0,99', []),         # past the end
        ('offsets=3,3', []),          # empty span
        ('offsets=a,b', []),          # malformed
        ('offsets=', []),
        (None, []),
    ])
    def test_note_offsets(self, note, expected):
        assert lmf.note_offsets(note, 'Koira haukkuu.') == expected


class TestCanonicalRelation:
    def test_inverse_only_type_is_turned_round(self):
        assert lmf.canonical_relation('hyponym', 'a', 'b', lmf.CONCEPT_FORWARD_OF_INVERSE) == ('hypernym', 'b', 'a')
        assert lmf.canonical_relation('has_feminine', 1, 2, lmf.SENSE_FORWARD_OF_INVERSE) == ('feminine', 2, 1)

    def test_forward_symmetric_and_unknown_types_are_kept(self):
        for rel in ('hypernym', 'antonym', 'other', 'plwn:19'):
            assert lmf.canonical_relation(rel, 'a', 'b', lmf.CONCEPT_FORWARD_OF_INVERSE) == (rel, 'a', 'b')

    def test_forward_of_inverse_covers_exactly_the_inverse_only_types(self):
        assert set(lmf.CONCEPT_FORWARD_OF_INVERSE) == lmf.CONCEPT_INVERSE_ONLY_TYPES
        assert lmf.CONCEPT_FORWARD_OF_INVERSE['is_caused_by'] == 'causes'

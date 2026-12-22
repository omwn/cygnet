"""Tests for the relation registry (cygnet_build/relations.toml, relations.py)."""

import json
from pathlib import Path

import pytest

from cygnet_build.lmf import (
    CONCEPT_REVERSE_RELATIONS,
    DTD_SENSE_RELATION_TYPES,
    DTD_SYNSET_RELATION_TYPES,
    SENSE_REVERSE_RELATIONS,
)
from cygnet_build.relations import (
    KINDS,
    WEB_RELATIONS_FORMAT,
    Mapping,
    load_registry,
    registry,
    web_relations,
    write_web_relations,
)

# Table 5 of the WN-LMF 2026 paper, in lowercase.
TABLE5_CONCEPT = {
    'hyponym_of', 'class_hyponym_of', 'instance_hyponym_of',
    'meronym_of', 'member_meronym_of', 'part_meronym_of', 'substance_meronym_of',
    'location_meronym_of', 'portion_meronym_of',
    'opposite', 'gradable_opposite', 'complementary_opposite', 'converse_opposite',
    'similar', 'see_also', 'value_of', 'state_of', 'distinguished_by',
    'causes', 'entails', 'subevent_of', 'classifier_of', 'restrictor_of',
}
TABLE5_SENSE = {
    'antonym', 'gradable_antonym', 'complementary_antonym', 'converse_antonym',
    'extension_of', 'metaphor_of', 'metonym_of', 'synecdoche_of',
    'generalisation_of', 'specialisation_of', 'see_also',
}
# Kept beyond Table 5: sense similar, derivation (zero or morphological,
# undirected) and pertainym_of.
BEYOND_TABLE5_SENSE = {'similar', 'derivation', 'zero_derivation',
                       'morphological_derivation', 'pertainym_of'}
SYMMETRIC = {
    'concept': {'opposite', 'gradable_opposite', 'complementary_opposite',
                'converse_opposite', 'similar', 'see_also'},
    'sense': {'antonym', 'gradable_antonym', 'complementary_antonym',
              'converse_antonym', 'see_also', 'similar', 'derivation',
              'zero_derivation', 'morphological_derivation'},
}


def test_names_are_table5():
    reg = registry()
    assert set(reg.names('concept')) == TABLE5_CONCEPT
    assert set(reg.names('sense')) == TABLE5_SENSE | BEYOND_TABLE5_SENSE
    assert 'other' not in reg.names('concept') + reg.names('sense')


@pytest.mark.parametrize('kind', KINDS)
def test_symmetric_flags(kind):
    reg = registry()
    assert {n for n in reg.names(kind) if reg.get(kind, n).symmetric} == SYMMETRIC[kind]


@pytest.mark.parametrize('kind', KINDS)
def test_hierarchy_has_no_cycles_and_known_parents(kind):
    reg = registry()
    for name in reg.names(kind):
        parent = reg.get(kind, name).parent
        assert parent is None or parent in reg.relations[kind]
        reg.ancestors(kind, name)   # raises on a cycle


def test_hierarchy_is_table5():
    reg = registry()
    assert set(reg.subtree('concept', 'hyponym_of')) == {
        'hyponym_of', 'class_hyponym_of', 'instance_hyponym_of'}
    assert len(reg.subtree('concept', 'meronym_of')) == 6
    assert set(reg.subtree('concept', 'opposite')) == {
        'opposite', 'gradable_opposite', 'complementary_opposite', 'converse_opposite'}
    assert set(reg.subtree('sense', 'antonym')) == {
        'antonym', 'gradable_antonym', 'complementary_antonym', 'converse_antonym'}
    assert set(reg.subtree('sense', 'extension_of')) == {
        'extension_of', 'metaphor_of', 'metonym_of', 'synecdoche_of',
        'generalisation_of', 'specialisation_of'}
    assert reg.ancestors('sense', 'synecdoche_of') == ['metonym_of', 'extension_of']
    assert reg.subtree('concept', 'part_meronym_of') == ['part_meronym_of']


@pytest.mark.parametrize('kind', KINDS)
def test_a_symmetric_parent_has_symmetric_children(kind):
    reg = registry()
    for name in reg.names(kind):
        rel = reg.get(kind, name)
        if rel.parent and reg.get(kind, rel.parent).symmetric:
            assert rel.symmetric, name


def test_cycle_is_detected(tmp_path):
    path = tmp_path / 'r.toml'
    path.write_text('[concept.a]\nparent = "b"\n[concept.b]\nparent = "a"\n')
    with pytest.raises(ValueError, match='cycle'):
        load_registry(path).ancestors('concept', 'a')


def test_one_name_two_meanings_is_refused(tmp_path):
    path = tmp_path / 'r.toml'
    path.write_text('[concept.a]\nlmf = ["x"]\n[concept.b]\nlmf_inverse = ["x"]\n')
    with pytest.raises(ValueError, match="'x'"):
        load_registry(path)


@pytest.mark.parametrize('kind, dtd, reverse', [
    ('concept', DTD_SYNSET_RELATION_TYPES, CONCEPT_REVERSE_RELATIONS),
    ('sense', DTD_SENSE_RELATION_TYPES, SENSE_REVERSE_RELATIONS),
])
def test_every_known_lmf_type_is_mapped_or_dropped(kind, dtd, reverse):
    """Every relType the WN-LMF 1.4 DTD allows, and every type the cleaner's
    direction tables know, is either mapped or explicitly listed as dropped."""
    reg = registry()
    known = set(dtd) | set(reverse) | {inv for inv in reverse.values() if inv}
    mapped = reg.lmf_names(kind)
    unaccounted = known - mapped - reg.dropped[kind]
    assert not unaccounted
    assert not (mapped & reg.dropped[kind])


@pytest.mark.parametrize('kind, rel_type, expected', [
    # LMF names and the direction they read in
    ('concept', 'hypernym', Mapping('class_hyponym_of', False)),
    ('concept', 'hyponym', Mapping('class_hyponym_of', True)),
    ('concept', 'instance_hypernym', Mapping('instance_hyponym_of', False)),
    ('concept', 'instance_hyponym', Mapping('instance_hyponym_of', True)),
    ('concept', 'mero_part', Mapping('part_meronym_of', True)),
    ('concept', 'holo_part', Mapping('part_meronym_of', False)),
    ('concept', 'mero_member', Mapping('member_meronym_of', True)),
    ('concept', 'holo_substance', Mapping('substance_meronym_of', False)),
    ('concept', 'mero_location', Mapping('location_meronym_of', True)),
    ('concept', 'holo_portion', Mapping('portion_meronym_of', False)),
    ('concept', 'meronym', Mapping('meronym_of', True)),
    ('concept', 'holonym', Mapping('meronym_of', False)),
    ('concept', 'antonym', Mapping('opposite', False)),
    ('concept', 'anto_gradable', Mapping('gradable_opposite', False)),
    ('concept', 'anto_simple', Mapping('complementary_opposite', False)),
    ('concept', 'anto_converse', Mapping('converse_opposite', False)),
    ('concept', 'also', Mapping('see_also', False)),
    ('concept', 'similar', Mapping('similar', False)),
    ('concept', 'attribute', Mapping('value_of', False)),
    ('concept', 'state_of', Mapping('state_of', False)),
    ('concept', 'be_in_state', Mapping('state_of', True)),
    ('concept', 'in_manner', Mapping('distinguished_by', False)),
    ('concept', 'manner_of', Mapping('distinguished_by', True)),
    ('concept', 'causes', Mapping('causes', False)),
    ('concept', 'is_caused_by', Mapping('causes', True)),
    ('concept', 'entails', Mapping('entails', False)),
    ('concept', 'is_entailed_by', Mapping('entails', True)),
    ('concept', 'is_subevent_of', Mapping('subevent_of', False)),
    ('concept', 'subevent', Mapping('subevent_of', True)),
    ('concept', 'classifies', Mapping('classifier_of', False)),
    ('concept', 'classified_by', Mapping('classifier_of', True)),
    ('concept', 'restricts', Mapping('restrictor_of', False)),
    ('concept', 'restricted_by', Mapping('restrictor_of', True)),
    # legacy aliases seen in sources
    ('concept', 'class_hypernym', Mapping('class_hyponym_of', False)),
    ('concept', 'part_meronym', Mapping('part_meronym_of', True)),
    ('concept', 'member_meronym', Mapping('member_meronym_of', True)),
    ('concept', 'opposite', Mapping('opposite', False)),
    # a Cygnet name in its own direction
    ('concept', 'part_meronym_of', Mapping('part_meronym_of', False)),
    # sense relations
    ('sense', 'antonym', Mapping('antonym', False)),
    ('sense', 'anto_gradable', Mapping('gradable_antonym', False)),
    ('sense', 'anto_simple', Mapping('complementary_antonym', False)),
    ('sense', 'anto_converse', Mapping('converse_antonym', False)),
    ('sense', 'metaphor', Mapping('metaphor_of', False)),
    ('sense', 'has_metaphor', Mapping('metaphor_of', True)),
    ('sense', 'metonym', Mapping('metonym_of', False)),
    ('sense', 'has_metonym', Mapping('metonym_of', True)),
    ('sense', 'also', Mapping('see_also', False)),
    ('sense', 'similar', Mapping('similar', False)),
    ('sense', 'derivation', Mapping('derivation', False)),     # the cleaner picks the subtype
    ('sense', 'pertainym', Mapping('pertainym_of', False)),    # atomic pertainym atom
])
def test_lmf_mapping(kind, rel_type, expected):
    assert registry().map_lmf(kind, rel_type) == expected


@pytest.mark.parametrize('kind, rel_type', [
    ('concept', 'other'), ('concept', 'domain_topic'), ('concept', 'eq_synonym'),
    ('concept', 'agent'), ('concept', 'xpos_near_antonym'), ('concept', 'feminine'),
    ('concept', 'derivation'), ('concept', 'pertainym'),
    ('sense', 'other'), ('sense', 'participle'), ('sense', 'domain_topic'),
])
def test_outside_table5_is_dropped(kind, rel_type):
    assert registry().map_lmf(kind, rel_type) is None


@pytest.mark.parametrize('a, b, subtype', [
    ('fish', 'fish', 'zero_derivation'),
    ('Braille', 'braille', 'zero_derivation'),          # case is ignored
    ('deliver', 'delivery', 'morphological_derivation'),
    ('run', 'runner', 'morphological_derivation'),
])
def test_derivation_subtype(a, b, subtype):
    from cygnet_build.relations import derivation_subtype
    assert derivation_subtype(a, b) == derivation_subtype(b, a) == subtype


def test_value_of_is_oriented_by_class():
    rel = registry().get('concept', 'value_of')
    assert (rel.source_class, rel.target_class) == ('adj', 'noun')


def test_every_relation_has_labels():
    reg = registry()
    for kind in KINDS:
        for name in reg.names(kind):
            rel = reg.get(kind, name)
            assert rel.label and rel.inverse_label


# ---------------------------------------------------------------------------
# web/relations.json, the registry as the page reads it.

WEB_RELATIONS = Path(__file__).resolve().parent.parent / 'web' / 'relations.json'


class TestWebRelations:
    def test_every_relation_is_there_in_registry_order(self):
        web, reg = web_relations(), registry()
        assert web['format'] == WEB_RELATIONS_FORMAT
        for kind in KINDS:
            assert list(web[kind]) == reg.names(kind)

    def test_an_entry_has_its_parent_top_and_labels(self):
        part = web_relations()['concept']['part_meronym_of']
        assert part['parent'] == 'meronym_of' and part['top'] == 'meronym_of'
        assert (part['label'], part['inverse_label']) == ('part of', 'has part')
        assert part['symmetric'] is False

    def test_a_top_level_relation_is_its_own_top(self):
        meronym = web_relations()['concept']['meronym_of']
        assert meronym['parent'] is None and meronym['top'] == 'meronym_of'
        assert (meronym['label'], meronym['inverse_label']) == ('meronym of', 'holonym of')

    def test_category_and_colour_come_from_the_parent_if_not_given(self):
        web = web_relations()['concept']
        assert web['part_meronym_of']['category'] == web['meronym_of']['category'] == 'parts'
        assert all(entry['colour'] for entry in web.values())
        assert all(entry['category'] for entry in web.values())

    # Every relation's label and inverse label: how it reads from its
    # source and from its target ("dog hyponym of animal", "animal
    # hypernym of dog").  Chosen one by one to read naturally as a pair.
    LABEL_PAIRS = {
        'concept': {
            'hyponym_of': ('hyponym of', 'hypernym of'),
            'class_hyponym_of': ('hyponym of', 'hypernym of'),
            'instance_hyponym_of': ('instance of', 'has instance'),
            'meronym_of': ('meronym of', 'holonym of'),
            'member_meronym_of': ('member of', 'has member'),
            'part_meronym_of': ('part of', 'has part'),
            'substance_meronym_of': ('substance of', 'made of'),
            'location_meronym_of': ('located in', 'contains'),
            'portion_meronym_of': ('portion of', 'has portion'),
            'opposite': ('opposite of', 'opposite of'),
            'gradable_opposite': ('gradable opposite of', 'gradable opposite of'),
            'complementary_opposite': ('complementary opposite of', 'complementary opposite of'),
            'converse_opposite': ('converse opposite of', 'converse opposite of'),
            'similar': ('similar', 'similar'),
            'see_also': ('see also', 'see also'),
            'value_of': ('value of', 'has value'),
            'state_of': ('state of', 'has state'),
            'distinguished_by': ('distinguished by', 'distinguishes'),
            'causes': ('causes', 'caused by'),
            'entails': ('entails', 'entailed by'),
            'subevent_of': ('subevent of', 'has subevent'),
            'classifier_of': ('classifier of', 'classified by'),
            'restrictor_of': ('restrictor of', 'restricted by'),
        },
        'sense': {
            'antonym': ('antonym of', 'antonym of'),
            'gradable_antonym': ('gradable antonym of', 'gradable antonym of'),
            'complementary_antonym': ('complementary antonym of', 'complementary antonym of'),
            'converse_antonym': ('converse antonym of', 'converse antonym of'),
            'similar': ('similar', 'similar'),
            'extension_of': ('extension of', 'extension to'),
            'metaphor_of': ('metaphor of', 'metaphor to'),
            'metonym_of': ('metonym of', 'metonym to'),
            'synecdoche_of': ('synecdoche of', 'synecdoche to'),
            'generalisation_of': ('generalisation of', 'generalisation to'),
            'specialisation_of': ('specialisation of', 'specialisation to'),
            'derivation': ('derivation', 'derivation'),
            'zero_derivation': ('derivation (zero)', 'derivation (zero)'),
            'morphological_derivation': ('derivation (morphological)', 'derivation (morphological)'),
            'pertainym_of': ('pertainym of', 'has pertainym'),
            'see_also': ('see also', 'see also'),
        },
    }

    def test_every_relation_has_its_label_pair(self):
        web = web_relations()
        for kind in KINDS:
            assert {name: (e['label'], e['inverse_label']) for name, e in web[kind].items()} \
                == self.LABEL_PAIRS[kind]

    def test_a_symmetric_relation_reads_the_same_both_ways(self):
        for kind in KINDS:
            for name, e in web_relations()[kind].items():
                if e['symmetric']:
                    assert e['label'] == e['inverse_label'], name

    @staticmethod
    def _lab(hex_colour):
        """CIE L*a*b* (D65) of '#rrggbb'."""
        def lin(c):
            c /= 255
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = (lin(int(hex_colour[i:i + 2], 16)) for i in (1, 3, 5))
        x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
        f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116
        return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))

    def test_every_relation_has_its_own_clearly_different_colour(self):
        """Each relation of a kind is drawn in its own colour (none taken
        from its parent), each far from every other (CIE76 distance over
        20), and dark enough on white for its label (contrast over 3:1)."""
        import itertools
        import math
        reg = registry()
        for kind in KINDS:
            for name in reg.names(kind):
                assert reg.get(kind, name).colour, f'{kind}.{name} has no colour of its own'
            colours = {name: e['colour'] for name, e in web_relations()[kind].items()}
            for (a, ca), (b, cb) in itertools.combinations(colours.items(), 2):
                assert math.dist(self._lab(ca), self._lab(cb)) > 20, (kind, a, ca, b, cb)
            for name, colour in colours.items():
                lum = (self._lab(colour)[0] + 16) / 116
                lum = lum ** 3 if lum ** 3 > 0.008856 else (lum - 16 / 116) / 7.787
                assert 1.05 / (lum + 0.05) > 3, (kind, name, colour)

    def test_derivation_has_two_undirected_subtypes(self):
        web = web_relations()['sense']
        assert web['derivation']['category'] == 'morphology'
        for name in ('zero_derivation', 'morphological_derivation'):
            assert web[name]['parent'] == 'derivation' and web[name]['symmetric'] is True
        assert web['zero_derivation']['colour'] != web['morphological_derivation']['colour']
        assert web['pertainym_of']['symmetric'] is False

    def test_labels_in_other_languages(self):
        hyponym = web_relations()['concept']['class_hyponym_of']
        assert hyponym['labels'] == {'ja': '下位語'} and hyponym['inverse_labels'] == {'ja': '上位語'}
        assert 'labels' not in web_relations()['concept']['part_meronym_of']

    def test_a_symmetric_relation_is_marked(self):
        web = web_relations()
        assert web['concept']['similar']['symmetric'] is True
        assert web['sense']['similar']['symmetric'] is True
        assert web['sense']['zero_derivation']['symmetric'] is True
        assert web['sense']['antonym']['symmetric'] is True

    def test_written_as_json(self, tmp_path):
        write_web_relations(tmp_path / 'relations.json')
        assert json.loads((tmp_path / 'relations.json').read_text(encoding='utf-8')) == web_relations()

    def test_the_checked_in_file_is_up_to_date(self):
        """web/relations.json is written by the build (Step 5); the copy in
        the repository must match the registry, or the page shows stale
        labels.  Regenerate it with write_web_relations()."""
        assert json.loads(WEB_RELATIONS.read_text(encoding='utf-8')) == web_relations()

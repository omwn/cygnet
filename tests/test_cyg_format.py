"""Tests for the .cyg format: the schema (docs/cygnet.xsd) and its reader,
writer and validator (cygnet_build/format/cyg.py)."""

import gzip
import re
from pathlib import Path

import pytest
from lxml import etree

from cygnet_build.format.cyg import (
    CLASS_OF_POS,
    CLASSES,
    SCHEMA_FILE,
    Concept,
    CygWriter,
    Example,
    Gloss,
    Header,
    Lexeme,
    Pronunciation,
    Provenance,
    Relation,
    Sense,
    Wordform,
    is_cyg,
    iter_records,
    languages,
    read_cyg,
    read_header,
    validate,
    write_cyg,
)
from cygnet_build.relations import registry

FIXTURE = Path(__file__).parent / 'wordnets' / 'cyg-zz.cyg'
_XS = '{http://www.w3.org/2001/XMLSchema}'

HEADER = Header('tt', 'Test', '2.0+', 'en', licence='CC BY 4.0',
                licence_url='https://creativecommons.org/licenses/by/4.0/',
                url='https://example.org', citation='A & B', email='a@example.org',
                built_by='cygnet-clean 0123456789abcdef')
RECORDS = [
    Concept('cili.i1', 'noun', ili='i1', provenance=[Provenance('tt', '2.0+', 'tt-1-n')]),
    Concept('tt.x', 'verb', identifier='K:x'),
    Lexeme('e1', 'en', [Wordform('dog', pronunciations=[
        Pronunciation('dɒɡ', 'GB', 'ipa', True, 'dog.mp3')]), Wordform('dogs', script='Latn')],
        [Provenance('tt', '2.0+', 'e1'), Provenance('tt', '2.0+', 'e1-dup')]),
    Sense('s1', 'e1', 'cili.i1', [Provenance('tt', '2.0+', 's1')]),
    Sense('s2', 'e1', 'tt.x'),
    Gloss('cili.i1', 'en', 'a dog & a cat <3', annotations=[(2, 5, 's1')]),
    Gloss('tt.x', 'en', 'to bark at…', truncated=True),
    Gloss('tt.x', 'fr', 'aboyer', translated_from='en'),
    Example('the dog barks', sense='s1', annotations=[(4, 7, 's1')]),
    Example('  spaced  ', sense='s2'),
    Example('left on the concept', concept='tt.x', language='en'),
    Relation('concept', 'class_hyponym_of', 'tt.x', 'cili.i1', 'xx:56', 'small'),
    Relation('sense', 'antonym', 's1', 's2'),
]


def _key(record):
    return repr(record)


def test_enumerations_match_the_registry_and_classes():
    """The schema's relation types are the registry's, and its classes
    are CLASSES (no unknown class)."""
    schema = etree.parse(str(SCHEMA_FILE))

    def enum(name):
        st = schema.find(f'{_XS}simpleType[@name="{name}"]')
        return [e.get('value') for e in st.iter(f'{_XS}enumeration')]

    reg = registry()
    assert enum('ConceptRelationType') == reg.names('concept')
    assert enum('SenseRelationType') == reg.names('sense')
    assert enum('Class') == list(CLASSES)
    assert 'unk' not in CLASSES
    assert set(CLASS_OF_POS.values()) == set(CLASSES)


@pytest.mark.parametrize('name', ['r.cyg', 'r.cyg.gz', 'r.cyg.xz'])
def test_round_trip(tmp_path, name):
    path = write_cyg(tmp_path / name, HEADER, list(reversed(RECORDS)))
    assert validate(path) == []
    header, records = read_cyg(path)
    assert header == HEADER
    assert sorted(map(_key, records)) == sorted(map(_key, RECORDS))
    if name.endswith('.gz'):
        with gzip.open(path, 'rb') as f:
            assert f.read(5) == b'<?xml'


def test_layers_in_schema_order(tmp_path):
    path = write_cyg(tmp_path / 'r.cyg', HEADER, list(reversed(RECORDS)))
    root = etree.parse(str(path)).getroot()
    assert [c.tag for c in root] == ['ConceptLayer', 'LexemeLayer', 'SenseLayer', 'GlossLayer',
                                     'ExampleLayer', 'SenseRelationLayer', 'ConceptRelationLayer']
    gloss = root.find('GlossLayer/Gloss[@definiendum="cili.i1"]')
    token = gloss.find('AnnotatedSentence/AnnotatedToken')
    assert (token.get('sense'), token.text) == ('s1', 'dog')


def test_empty_layers_are_left_out(tmp_path):
    path = write_cyg(tmp_path / 'r.cyg', HEADER, [Concept('c', 'noun')])
    root = etree.parse(str(path)).getroot()
    assert [c.tag for c in root] == ['ConceptLayer']
    assert validate(path) == []


def test_writer_leaves_no_temporary_files(tmp_path):
    write_cyg(tmp_path / 'r.cyg', HEADER, RECORDS)
    assert sorted(p.name for p in tmp_path.iterdir()) == ['r.cyg']


def test_failed_write_leaves_nothing(tmp_path):
    with pytest.raises(RuntimeError):
        with CygWriter(tmp_path / 'r.cyg', HEADER) as out:
            out.write(Concept('c', 'noun'))
            raise RuntimeError('stop')
    assert list(tmp_path.iterdir()) == []


def test_overlapping_spans_are_refused(tmp_path):
    with pytest.raises(ValueError):
        write_cyg(tmp_path / 'r.cyg', HEADER,
                  [Gloss('c', 'en', 'abcdef', annotations=[(0, 3, 's'), (2, 4, 's')])])


@pytest.mark.parametrize('change, message', [
    (('class="noun"', 'class="unk"'), "'unk'"),
    (('relation_type="class_hyponym_of"', 'relation_type="hypernym"'), "'hypernym'"),
    (('relation_type="antonym"', 'relation_type="other"'), "'other'"),
    (('signified="cili.i1"', 'signified="nowhere"'), 'SenseSignifiedRef'),
    (('target="cili.i1"', 'target="nowhere"'), 'ConceptRelationTargetRef'),
    (('language="en"', 'language="English"'), 'English'),
    (('<Concept id="tt.x"', '<Concept id="cili.i1"'), 'ConceptKey'),
])
def test_invalid_files_are_reported(tmp_path, change, message):
    path = write_cyg(tmp_path / 'r.cyg', HEADER, RECORDS)
    bad = tmp_path / 'bad.cyg'
    bad.write_text(path.read_text(encoding='utf-8').replace(*change, 1), encoding='utf-8')
    errors = validate(bad)
    assert errors and any(message in e for e in errors), errors


def test_not_xml_is_reported(tmp_path):
    bad = tmp_path / 'bad.cyg'
    bad.write_text('<CygnetResource')
    assert validate(bad)


def test_reader_streams(tmp_path):
    """iter_records() yields records one at a time, in file order."""
    path = write_cyg(tmp_path / 'r.cyg', HEADER, RECORDS)
    kinds = [type(r).__name__ for r in iter_records(path)]
    assert kinds[0] == 'Concept' and kinds[-1] == 'Relation'
    assert len(kinds) == len(RECORDS)


def test_languages(tmp_path):
    path = write_cyg(tmp_path / 'r.cyg', HEADER, RECORDS)
    assert languages(path) == {'en', 'fr'}


def test_fixture_is_valid():
    """tests/wordnets/cyg-zz.cyg, the .cyg source fixture, is valid."""
    assert validate(FIXTURE) == []
    assert read_header(FIXTURE).id == 'cyg-zz'


def _doc_examples() -> list[str]:
    """The complete files among the XML blocks of docs/CYG_FORMAT.md."""
    doc = (SCHEMA_FILE.parent / 'CYG_FORMAT.md').read_text(encoding='utf-8')
    blocks = re.findall(r'```xml\n(.*?)```', doc, flags=re.S)
    return [b for b in blocks if b.startswith('<?xml')]


def test_doc_examples_are_valid(tmp_path):
    """The example files of docs/CYG_FORMAT.md validate, and read back as
    the document says."""
    examples = _doc_examples()
    assert len(examples) == 2
    for i, text in enumerate(examples):
        path = tmp_path / f'example{i}.cyg'
        path.write_text(text, encoding='utf-8')
        assert validate(path) == [], text[:200]
    _header, records = read_cyg(tmp_path / 'example0.cyg')
    gloss = next(r for r in records if isinstance(r, Gloss) and r.annotations)
    assert gloss.annotations == [(24, 30, 'ex-en-hound-90000001-n')]
    assert gloss.text[24:30] == 'person'
    header, records = read_cyg(tmp_path / 'example1.cyg')
    assert (header.id, header.version) == ('mtg', 'argos-1')
    assert all(isinstance(r, Gloss) and r.translated_from and r.source_text for r in records)


@pytest.mark.parametrize('name, expected', [
    ('x.cyg', True), ('x.cyg.gz', True), ('https://e.org/x.cyg.xz?raw=1', True),
    ('x.xml', False), ('x.cyg.tar.xz', False),
])
def test_is_cyg(name, expected):
    assert is_cyg(name) == expected

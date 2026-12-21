"""Tests for cygnet_build/library_docs.py: the site's pages on the cyg classes."""

import importlib.util
import sqlite3
from pathlib import Path

import pytest

from cygnet_build import library_docs

core = library_docs._core()


def _fixture_db(path: Path) -> Path:
    """The library's own test database, with the words and ids the examples use."""
    spec = importlib.util.spec_from_file_location(
        'cyg_conftest', library_docs.ROOT / 'lib' / 'tests' / 'conftest.py')
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    fixtures.LANGUAGES = [*fixtures.LANGUAGES, ('ja', 'Japanese'), ('zh', 'Chinese')]
    fixtures.CONCEPTS = {
        name: ({'dog': 'i46360', 'car': 'i51496'}.get(name, ili), cls)
        for name, (ili, cls) in fixtures.CONCEPTS.items()
    } | {
        'tangible': ('i3230', 'adj'), 'intangible': ('i3231', 'adj'),
        'fast': ('i5342', 'adj'), 'quick': ('i5343', 'adj'),
        'temperature': ('i63340', 'noun'), 'cat': ('i46593', 'noun'),
        'bank': ('i85041', 'noun'), 'act': ('i33603', 'verb'),
        'deliver': ('i29000', 'verb'), 'delivery': ('i29001', 'noun'),
    }
    new = [w for w in fixtures.CONCEPTS if w not in {lex[1][0] for lex in fixtures.LEXEMES}
           and w not in ('rex', 'run_n', 'run_v')]
    fixtures.LEXEMES = [(lang, forms[:1] if forms[0] == 'dog' else forms, concepts)
                        for lang, forms, concepts in fixtures.LEXEMES] + [
        ('en', [word], [word]) for word in new]
    fixtures.CONCEPT_RELATIONS = fixtures.CONCEPT_RELATIONS + [
        ('tangible', 'opposite', 'intangible'), ('fast', 'similar', 'quick'),
        ('hot', 'value_of', 'temperature')]
    fixtures.SENSE_RELATIONS = fixtures.SENSE_RELATIONS + [
        ('en', 'deliver', 'derivation', 'en', 'delivery'), ('en', 'act', 'see_also', 'en', 'kill')]
    fixtures.make_db(path)
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO example_annotations (example_rowid, start_offset, end_offset, sense_rowid)"
                     " SELECT 1, 0, 3, rowid FROM senses WHERE id = 'en:bank::cili.i85041'")
    return path


def test_the_pages_are_up_to_date_with_the_library():
    """web/python-docs.json has every public member of the three classes,
    with its signature and docstring as they are in lib/."""
    assert library_docs.main(['--check']) == 0


@pytest.mark.parametrize('name', ['Concept', 'Lexeme', 'Sense'])
def test_every_member_is_documented(name):
    page = next(p for p in library_docs.build()['classes'] if p['name'] == name)
    documented = [m['name'] for s in page['sections'] for m in s['members']]
    assert sorted(documented) == sorted(library_docs.members(getattr(core, name)))
    assert all(m['text'][0] for s in page['sections'] for m in s['members'])


def test_a_member_left_out_is_an_error(monkeypatch):
    title, note, names, example = library_docs.CLASSES['Lexeme']['sections'][0]
    sections = [(title, note, names[1:], example), *library_docs.CLASSES['Lexeme']['sections'][1:]]
    monkeypatch.setitem(library_docs.CLASSES['Lexeme'], 'sections', sections)
    with pytest.raises(ValueError, match=r"Lexeme: missing \['index'\]"):
        library_docs.build()


def test_the_examples_run(tmp_path):
    db = core.Cygnet(db_path=str(_fixture_db(tmp_path / 'cygnet.db')))
    printed = library_docs.run_examples(db)
    expected = {c: {t for t, _, _, example in page['sections'] if example}
                for c, page in library_docs.CLASSES.items()}
    assert {c: set(p) for c, p in printed.items()} == expected
    assert not [(c, t) for c, p in printed.items() for t, lines in p.items() if lines == ['']]

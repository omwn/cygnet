"""Tests for scripts/wnmap.py.

The classes and country styles are tested here; draw() needs the 'maps'
extra and the Natural Earth shapes, and is checked by looking at the maps.
"""

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

pytest.importorskip('babel')

_SCRIPT_PATH = Path(__file__).parent.parent / 'scripts' / 'wnmap.py'
_spec = importlib.util.spec_from_file_location('wnmap', _SCRIPT_PATH)
wnmap = importlib.util.module_from_spec(_spec)
sys.modules['wnmap'] = wnmap
_spec.loader.exec_module(wnmap)


class TestLinguaFranca:
    def test_english_in_africa(self):
        assert wnmap.is_lingua_franca('en', 'NG', 'Africa')

    def test_english_in_europe(self):
        assert not wnmap.is_lingua_franca('en', 'IE', 'Europe')

    def test_russian_outside_russia(self):
        assert wnmap.is_lingua_franca('ru', 'KZ', 'Asia')
        assert wnmap.is_lingua_franca('ru', 'BY', 'Europe')

    def test_russian_in_russia(self):
        assert not wnmap.is_lingua_franca('ru', 'RU', 'Europe')


class TestClasses:
    def test_base_language(self):
        assert wnmap.base_language('cmn-Hans') == 'zh'
        assert wnmap.base_language('zsm') == 'ms'

    def test_size_class(self):
        assert wnmap.size_class(60_000) == 'Free L'
        assert wnmap.size_class(10_000) == 'Free M'
        assert wnmap.size_class(999) == 'Basic vocab.'

    def test_hand_keeps_best_class(self):
        # Korean is listed as both research-only and non-free in 2008
        assert wnmap.classes_from_hand(2008)['ko'] == 'Research only'

    def test_best(self):
        assert wnmap.best(['Non-free', 'Free S']) == 'Free S'
        assert wnmap.best([]) is None

    def test_from_cygnet(self, tmp_path):
        db_path = tmp_path / 'cygnet.db'
        with sqlite3.connect(db_path) as db:
            db.executescript("""
                CREATE TABLE languages (rowid INTEGER PRIMARY KEY, code TEXT);
                CREATE TABLE entries (rowid INTEGER PRIMARY KEY,
                                      language_rowid INTEGER);
                CREATE TABLE senses (entry_rowid INTEGER, synset_rowid INTEGER);
                INSERT INTO languages VALUES (1, 'en'), (2, 'cmn-Hans'), (3, 'la');
                INSERT INTO entries VALUES (1, 1), (2, 2), (3, 3);
            """)
            db.executemany('INSERT INTO senses VALUES (?, ?)',
                           [(1, i) for i in range(1500)] + [(2, 1), (3, 1)])
        classes = wnmap.classes_from_cygnet(str(db_path))
        assert classes['en'] == 'Free S'
        assert classes['zh'] == 'Basic vocab.'
        assert 'la' not in classes
        assert classes['ko'] == 'Non-free'


class TestCountryStyle:
    def test_second_official_language_hatched(self):
        classes = {'en': 'Free L', 'fr': 'Free M'}
        assert wnmap.country_style('CA', 'North America', classes) == (
            'Free L', 'Free M', None)

    def test_lingua_franca_dotted(self):
        classes = {'ru': 'Free M', 'kk': 'Free S'}
        fill, _, dots = wnmap.country_style('KZ', 'Asia', classes)
        assert (fill, dots) == ('Free S', 'Free M')

    def test_no_wordnet(self):
        assert wnmap.country_style('KZ', 'Asia', {}) == (None, None, None)

    def test_hatch_colour(self):
        assert wnmap.hatch_colour('Free L', 'Free L') == wnmap.SAME_CLASS_HATCH
        assert wnmap.hatch_colour('Free L', 'Free M') == wnmap.CLASSES['Free M']
        assert wnmap.hatch_colour('Free L', None) is None

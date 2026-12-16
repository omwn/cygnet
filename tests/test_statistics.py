"""Tests for paper/db_statistics.py — database size/coverage statistics."""

import importlib.util
import sqlite3
import sys
from pathlib import Path

from cygnet_build.merge import SCHEMA

_STATISTICS_PATH = Path(__file__).parent.parent / "paper" / "db_statistics.py"
_spec = importlib.util.spec_from_file_location("db_statistics", _STATISTICS_PATH)
_mod = importlib.util.module_from_spec(_spec)
sys.modules["statistics_report"] = _mod
_spec.loader.exec_module(_mod)

fetch_overview = _mod.fetch_overview
fetch_column_breakdown = _mod.fetch_column_breakdown
fetch_senses_by_class = _mod.fetch_senses_by_class
fetch_lexemes_by_class = _mod.fetch_lexemes_by_class
fetch_relation_breakdown = _mod.fetch_relation_breakdown
fetch_senses_by_language = _mod.fetch_senses_by_language
format_statistics = _mod.format_statistics


def _build_db(tmp_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(tmp_path / "cygnet.db")
    con.executescript(SCHEMA)
    return con


def _seed_minimal(con: sqlite3.Connection) -> None:
    """One English noun concept with a gloss, example, and self-antonym relation."""
    con.execute("INSERT INTO languages (rowid, code, name) VALUES (1, 'en', 'English')")
    con.execute("INSERT INTO resources (rowid, code) VALUES (1, 'wn-test')")
    con.execute("INSERT INTO concepts (rowid, id, ili, class) VALUES (1, 'cili.i1', 'i1', 'noun')")
    con.execute("INSERT INTO concepts (rowid, id, ili, class) VALUES (2, 'cili.i2', 'i2', 'noun')")
    con.execute("INSERT INTO lexemes (rowid, id, language_rowid) VALUES (1, 'x1', 1)")
    con.execute("INSERT INTO wordforms (rowid, lexeme_rowid, form) VALUES (1, 1, 'dog')")
    con.execute(
        "INSERT INTO senses (rowid, id, lexeme_rowid, concept_rowid) VALUES (1, 's1', 1, 1)"
    )
    con.execute("INSERT INTO glosses (rowid, concept_rowid, language_rowid, gloss) VALUES (1, 1, 1, 'a dog')")
    con.execute("INSERT INTO examples (rowid, example) VALUES (1, 'the dog barked')")
    con.execute("INSERT INTO example_annotations (rowid, example_rowid, start_offset, end_offset, sense_rowid) "
                "VALUES (1, 1, 4, 7, 1)")
    con.execute("INSERT INTO relation_types (rowid, type) VALUES (1, 'class_hyponym_of')")
    con.execute("INSERT INTO relation_types (rowid, type) VALUES (2, 'antonym')")
    con.execute(
        "INSERT INTO concept_relations (rowid, source_rowid, target_rowid, type_rowid) "
        "VALUES (1, 1, 2, 1)"
    )
    con.execute(
        "INSERT INTO sense_relations (rowid, source_rowid, target_rowid, type_rowid) "
        "VALUES (1, 1, 1, 2)"
    )
    con.commit()


# ---------------------------------------------------------------------------
# fetch_overview
# ---------------------------------------------------------------------------

class TestFetchOverview:
    def test_counts_match_seeded_rows(self, tmp_path):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        overview = dict(fetch_overview(con.cursor()))
        assert overview["Languages"] == 1
        assert overview["Source resources"] == 1
        assert overview["Concepts"] == 2
        assert overview["Lexemes"] == 1
        assert overview["Wordforms"] == 1
        assert overview["Senses"] == 1
        assert overview["Glosses"] == 1
        assert overview["Examples"] == 1
        assert overview["Concept relations"] == 1
        assert overview["Sense relations"] == 1

    def test_empty_db_reports_zeros(self, tmp_path):
        con = _build_db(tmp_path)
        overview = dict(fetch_overview(con.cursor()))
        assert all(n == 0 for n in overview.values())


# ---------------------------------------------------------------------------
# fetch_column_breakdown / fetch_senses_by_pos
# ---------------------------------------------------------------------------

class TestBreakdowns:
    def test_concepts_by_class(self, tmp_path):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        rows = fetch_column_breakdown(con.cursor(), "concepts", "class")
        assert rows == [("noun", 2)]

    def test_ranked_most_common_first(self, tmp_path):
        con = _build_db(tmp_path)
        con.execute("INSERT INTO concepts (rowid, id, ili, class) VALUES (1, 'cili.i1', 'i1', 'verb')")
        con.execute("INSERT INTO concepts (rowid, id, ili, class) VALUES (2, 'cili.i2', 'i2', 'noun')")
        con.execute("INSERT INTO concepts (rowid, id, ili, class) VALUES (3, 'cili.i3', 'i3', 'noun')")
        con.commit()
        rows = fetch_column_breakdown(con.cursor(), "concepts", "class")
        assert rows[0] == ("noun", 2)
        assert rows[1] == ("verb", 1)

    def test_senses_and_lexemes_by_the_class_of_their_concepts(self, tmp_path):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        assert fetch_senses_by_class(con.cursor()) == [("noun", 1)]
        assert fetch_lexemes_by_class(con.cursor()) == [("noun", 1)]

    def test_relation_breakdown_joins_type_name(self, tmp_path):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        rows = fetch_relation_breakdown(con.cursor(), "concept_relations")
        assert rows == [("class_hyponym_of", 1)]

    def test_sense_relation_breakdown(self, tmp_path):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        rows = fetch_relation_breakdown(con.cursor(), "sense_relations")
        assert rows == [("antonym", 1)]


# ---------------------------------------------------------------------------
# fetch_senses_by_language
# ---------------------------------------------------------------------------

class TestFetchSensesByLanguage:
    def test_counts_per_language(self, tmp_path):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        rows = fetch_senses_by_language(con.cursor())
        assert rows == [("en", "English", 1)]

    def test_ranked_by_sense_count(self, tmp_path):
        con = _build_db(tmp_path)
        con.execute("INSERT INTO languages (rowid, code, name) VALUES (1, 'en', 'English')")
        con.execute("INSERT INTO languages (rowid, code, name) VALUES (2, 'fr', 'French')")
        con.execute("INSERT INTO lexemes (rowid, id, language_rowid) VALUES (1, 'x1', 1)")
        con.execute("INSERT INTO lexemes (rowid, id, language_rowid) VALUES (2, 'x2', 2)")
        con.execute("INSERT INTO concepts (rowid, id, ili, class) VALUES (1, 'cili.i1', 'i1', 'noun')")
        con.execute("INSERT INTO senses (rowid, id, lexeme_rowid, concept_rowid) VALUES (1, 's1', 1, 1)")
        con.execute("INSERT INTO senses (rowid, id, lexeme_rowid, concept_rowid) VALUES (2, 's2', 2, 1)")
        con.execute("INSERT INTO senses (rowid, id, lexeme_rowid, concept_rowid) VALUES (3, 's3', 2, 1)")
        con.commit()
        rows = fetch_senses_by_language(con.cursor())
        assert rows[0] == ("fr", "French", 2)
        assert rows[1] == ("en", "English", 1)


# ---------------------------------------------------------------------------
# format_statistics
# ---------------------------------------------------------------------------

class TestFormatStatistics:
    def test_plain_text_has_headline_sections(self, tmp_path, monkeypatch):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        con.close()
        monkeypatch.setattr(_mod, "DB_PATH", tmp_path / "cygnet.db")
        output = format_statistics(markdown=False)
        assert "Overview" in output
        assert "Senses by language" in output
        assert "Concepts by class" in output
        assert "Concept relations by type" in output
        assert "Sense relations by type" in output

    def test_markdown_has_tables(self, tmp_path, monkeypatch):
        con = _build_db(tmp_path)
        _seed_minimal(con)
        con.close()
        monkeypatch.setattr(_mod, "DB_PATH", tmp_path / "cygnet.db")
        output = format_statistics(markdown=True)
        assert "# Cygnet Database Statistics" in output
        assert "| Metric | Count |" in output
        assert "| Concepts | 2 |" in output

    def test_zero_rows_produce_no_crash(self, tmp_path, monkeypatch):
        con = _build_db(tmp_path)
        con.close()
        monkeypatch.setattr(_mod, "DB_PATH", tmp_path / "cygnet.db")
        output = format_statistics(markdown=False)
        assert "Languages" in output

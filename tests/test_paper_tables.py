"""Tests for the paper's table scripts (paper/make_table_*.py): their
counts come from Cygnet's data (.cyg files, database), not WN-LMF files."""

import sys
from pathlib import Path

from cygnet_build.format import cyg

sys.path.insert(0, str(Path(__file__).parent.parent / "paper"))

import make_table_examples  # noqa: E402


def _write(path: Path, of_sense: int, of_concept: int, code: str = "x") -> None:
    records: list = [cyg.Concept("cili.i1", "noun", "i1"),
                     cyg.Lexeme("x", "en", [cyg.Wordform("x")]),
                     cyg.Sense("x-1", "x", "cili.i1")]
    records += [cyg.Example(f"x {n}", sense="x-1") for n in range(of_sense)]
    records += [cyg.Example(f"y {n}", concept="cili.i1") for n in range(of_concept)]
    cyg.write_cyg(path, cyg.Header(code, code, "1.0", "en"), records)


def test_example_counts_split_sense_and_concept_examples(tmp_path):
    _write(tmp_path / "a.cyg", 4, 2)
    assert cyg.example_counts(tmp_path / "a.cyg") == (4, 2)


def test_examples_table_counts_from_the_cyg_files_of_the_manifest(tmp_path):
    """Included: examples of a sense; excluded: of a concept only.  A file
    without examples, and one the manifest does not list, are left out."""
    (tmp_path / "manifest.txt").write_text(
        "# converter x\noewn-2025+.cyg\nwnja-2.1.cyg\nempty-1.0.cyg\n")
    _write(tmp_path / "oewn-2025+.cyg", 10, 1, "oewn")
    _write(tmp_path / "wnja-2.1.cyg", 0, 3, "wnja")
    _write(tmp_path / "empty-1.0.cyg", 0, 0)
    _write(tmp_path / "stale-1.0.cyg", 5, 5)
    assert make_table_examples.example_rows(tmp_path) == [
        ("Japanese Wordnet", 0, 3), ("Open English Wordnet", 10, 1)]

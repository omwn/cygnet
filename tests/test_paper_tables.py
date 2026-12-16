"""Tests for the paper's table scripts (paper/make_table_*.py): their
counts come from Cygnet's data (.cyg files, Step 1's logs, database), not
WN-LMF files."""

import json
import sys
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.presynth import example_counts

sys.path.insert(0, str(Path(__file__).parent.parent / "paper"))

import make_table_examples  # noqa: E402


def _write(path: Path, kept: int, discarded: int | None = None, code: str = "x") -> None:
    """A .cyg file with *kept* examples and, unless *discarded* is None, the
    cleaning log that says how many Step 1 discarded."""
    records: list = [cyg.Concept("cili.i1", "noun", "i1"),
                     cyg.Lexeme("x", "en", [cyg.Wordform("x")]),
                     cyg.Sense("x-1", "x", "cili.i1")]
    records += [cyg.Example(f"x {n}", annotations=[(0, 1, "x-1")]) for n in range(kept)]
    cyg.write_cyg(path, cyg.Header(code, code, "1.0", "en"), records)
    if discarded is not None:
        presynth = path.parent.parent / "cygnets_presynth"
        presynth.mkdir(exist_ok=True)
        log = {"cyg": {"examples": {"in_source": kept + discarded, "kept": kept,
                                    "discarded": discarded}}}
        (presynth / f"{path.name.split('.cyg')[0]}_log.json").write_text(json.dumps(log))


def test_example_counts_come_from_the_cleaning_log(tmp_path):
    (tmp_path / "cyg").mkdir()
    _write(tmp_path / "cyg" / "a.cyg", 4, 2)
    _write(tmp_path / "cyg" / "b.cyg", 3)
    assert example_counts(tmp_path / "cyg" / "a.cyg") == (4, 2)
    assert example_counts(tmp_path / "cyg" / "b.cyg") == (3, 0)  # no log: a .cyg source
    assert cyg.count_examples(tmp_path / "cyg" / "a.cyg") == 4


def test_examples_table_counts_from_the_cyg_files_of_the_manifest(tmp_path):
    """Included: the examples Step 1 kept; excluded: those it discarded.  A
    file that had no examples, and one the manifest does not list, are left
    out."""
    cyg_dir = tmp_path / "cyg"
    cyg_dir.mkdir()
    (cyg_dir / "manifest.txt").write_text(
        "# converter x\noewn-2025+.cyg\nwnja-2.1.cyg\nempty-1.0.cyg\n")
    _write(cyg_dir / "oewn-2025+.cyg", 10, 1, "oewn")
    _write(cyg_dir / "wnja-2.1.cyg", 0, 3, "wnja")
    _write(cyg_dir / "empty-1.0.cyg", 0, 0)
    _write(cyg_dir / "stale-1.0.cyg", 5, 5)
    assert make_table_examples.example_rows(cyg_dir) == [
        ("Japanese Wordnet", 0, 3), ("Open English Wordnet", 10, 1)]

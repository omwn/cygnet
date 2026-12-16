"""Tests for scripts/log_summary.py: its sizes are those of the .cyg files."""

import importlib.util
import json
from pathlib import Path

_PATH = Path(__file__).parent.parent / "scripts" / "log_summary.py"
_spec = importlib.util.spec_from_file_location("log_summary", _PATH)
log_summary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(log_summary)


def test_sizes_come_from_what_the_cyg_writer_wrote(tmp_path, capsys):
    """'concepts' is the .cyg file's ConceptLayer count, not the cleaner's
    count of the source's synsets (statistics.concepts.total)."""
    for name, concepts in (("a-1.0", 7), ("b-2.0", 3)):
        (tmp_path / f"{name}_log.json").write_text(json.dumps({
            "statistics": {"concepts": {"total": 1000}},
            "cyg": {"written": {"ConceptLayer": concepts, "SenseLayer": 1},
                    "without_class": {"concepts": 2, "senses": 4}},
        }))
    log_summary.print_summary(log_summary.load_logs(tmp_path), 3, tmp_path)
    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if line.strip().startswith("concepts "))
    assert line.split()[1] == "10" and "a-1.0 (7)" in line
    assert "1,000" not in out
    assert "concepts with no class" in out

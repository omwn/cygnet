#!/usr/bin/env python3
"""Report summary statistics for the merged Cygnet database.

Answers "how big is this wordnet and what's it made of" — languages,
concepts, lexemes, senses, relations, glosses, examples, with breakdowns by
class and relation type. Complements scripts/report.py, which
reports data-quality *issues* rather than overall size.

Usage:
    uv run python paper/db_statistics.py                # plain text
    uv run python paper/db_statistics.py --md > reports/_statistics.md
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "web" / "cygnet.db"


def _fmt(n: int) -> str:
    return f"{n:,}"


def fetch_overview(cur: sqlite3.Cursor) -> list[tuple[str, int]]:
    """Headline counts, in the order they should be displayed."""

    def count(table: str) -> int:
        return cur.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    return [
        ("Languages", count("languages")),
        ("Source resources", count("resources")),
        ("Concepts", count("concepts")),
        ("Lexemes", count("lexemes")),
        ("Wordforms", count("wordforms")),
        ("Senses", count("senses")),
        ("Glosses", count("glosses")),
        ("Examples", count("examples")),
        ("Concept relations", count("concept_relations")),
        ("Sense relations", count("sense_relations")),
    ]


def fetch_column_breakdown(
    cur: sqlite3.Cursor, table: str, column: str
) -> list[tuple[str, int]]:
    """(value, count) for *column* in *table*, ranked most-common first."""
    return cur.execute(
        f"SELECT {column}, COUNT(*) FROM {table} "
        f"GROUP BY {column} ORDER BY COUNT(*) DESC"
    ).fetchall()


def fetch_senses_by_class(cur: sqlite3.Cursor) -> list[tuple[str, int]]:
    """Senses grouped by their concept's class."""
    return cur.execute("""
        SELECT c.class, COUNT(*)
        FROM senses se
        JOIN concepts c ON c.rowid = se.concept_rowid
        GROUP BY c.class
        ORDER BY COUNT(*) DESC
    """).fetchall()


def fetch_lexemes_by_class(cur: sqlite3.Cursor) -> list[tuple[str, int]]:
    """Lexemes grouped by the class of their senses' concepts.  A lexeme
    whose senses have concepts of several classes counts in each, so the
    counts may add up to more than the number of lexemes."""
    return cur.execute("""
        SELECT c.class, COUNT(DISTINCT se.lexeme_rowid)
        FROM senses se
        JOIN concepts c ON c.rowid = se.concept_rowid
        GROUP BY c.class
        ORDER BY COUNT(DISTINCT se.lexeme_rowid) DESC
    """).fetchall()


def fetch_relation_breakdown(cur: sqlite3.Cursor, table: str) -> list[tuple[str, int]]:
    """Relation counts grouped by type, for concept_relations or sense_relations."""
    return cur.execute(f"""
        SELECT rt.type, COUNT(*)
        FROM {table} r
        JOIN relation_types rt ON rt.rowid = r.type_rowid
        GROUP BY rt.type
        ORDER BY COUNT(*) DESC
    """).fetchall()


def fetch_senses_by_language(cur: sqlite3.Cursor) -> list[tuple[str, str, int]]:
    """(code, name, sense_count) per language, ranked most-senses first."""
    return cur.execute("""
        SELECT l.code, l.name, COUNT(*)
        FROM senses se
        JOIN lexemes x ON x.rowid = se.lexeme_rowid
        JOIN languages l ON l.rowid = x.language_rowid
        GROUP BY l.rowid
        ORDER BY COUNT(*) DESC
    """).fetchall()


def _section(lines: list[str], title: str, markdown: bool) -> None:
    lines.append(f"\n## {title}" if markdown else f"\n{title}\n{'-' * len(title)}")


def _table(
    lines: list[str],
    headers: list[str],
    rows: list[tuple],
    markdown: bool,
) -> None:
    str_rows = [[_fmt(c) if isinstance(c, int) else str(c) for c in row] for row in rows]
    if markdown:
        lines.append(f"\n| {' | '.join(headers)} |")
        aligns = ["---"] + ["---:"] * (len(headers) - 1)
        lines.append(f"|{'|'.join(aligns)}|")
        lines += [f"| {' | '.join(row)} |" for row in str_rows]
    else:
        widths = [
            max(len(headers[i]), *(len(row[i]) for row in str_rows)) if str_rows
            else len(headers[i])
            for i in range(len(headers))
        ]
        lines.append("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
        lines += [
            "  ".join(c.ljust(w) for c, w in zip(row, widths)) for row in str_rows
        ]


def format_statistics(markdown: bool) -> str:
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    try:
        overview = fetch_overview(cur)
        languages = fetch_senses_by_language(cur)
        concepts_by_class = fetch_column_breakdown(cur, "concepts", "class")
        lexemes_by_class = fetch_lexemes_by_class(cur)
        senses_by_class = fetch_senses_by_class(cur)
        concept_rel_by_type = fetch_relation_breakdown(cur, "concept_relations")
        sense_rel_by_type = fetch_relation_breakdown(cur, "sense_relations")
    finally:
        con.close()

    lines: list[str] = []
    if markdown:
        lines.append("# Cygnet Database Statistics")
        lines.append("\nGenerated from `web/cygnet.db`.")
    else:
        lines += ["CYGNET DATABASE STATISTICS", "=" * 26]

    _section(lines, "Overview", markdown)
    _table(lines, ["Metric", "Count"], overview, markdown)

    _section(lines, "Senses by language", markdown)
    _table(
        lines, ["Language", "Code", "Senses"],
        [(name or code, code, n) for code, name, n in languages],
        markdown,
    )

    _section(lines, "Concepts by class", markdown)
    _table(lines, ["Class", "Concepts"], concepts_by_class, markdown)

    _section(lines, "Lexemes by class", markdown)
    _table(lines, ["Class", "Lexemes"], lexemes_by_class, markdown)

    _section(lines, "Senses by class (of their concept)", markdown)
    _table(lines, ["Class", "Senses"], senses_by_class, markdown)

    _section(lines, "Concept relations by type", markdown)
    _table(lines, ["Relation type", "Count"], concept_rel_by_type, markdown)

    _section(lines, "Sense relations by type", markdown)
    _table(lines, ["Relation type", "Count"], sense_rel_by_type, markdown)

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report summary statistics for the merged Cygnet database.",
    )
    parser.add_argument("--md", action="store_true", help="Output in Markdown format")
    args = parser.parse_args()

    if not DB_PATH.exists():
        raise SystemExit(f"{DB_PATH} not found — run a build first.")

    print(format_statistics(args.md))


if __name__ == "__main__":
    main()

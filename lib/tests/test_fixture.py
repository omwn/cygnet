"""The fixture database matches the build: its schema DDL is
``cygnet_build/merge.py``'s ``SCHEMA``, its indexes those a released
database has, its relation types are ``cygnet_build/relations.toml``'s, and
cyg normalises forms as the build does.  Skipped outside the Cygnet
repository.

The files are read as text, so ``cygnet_build`` (and its dependencies) is
never imported.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

from conftest import INDEXES, RELATION_TYPES, SCHEMA
from cyg.core import _normalise as cyg_normalise

REPO = Path(__file__).resolve().parents[2]
MERGE = REPO / "cygnet_build" / "merge.py"
RELATIONS = REPO / "cygnet_build" / "relations.toml"


def _normalise(ddl: str) -> list[str]:
    """The statements of ``ddl``, without comments or layout."""
    ddl = re.sub(r"--[^\n]*", "", ddl)
    return [" ".join(stmt.split()) for stmt in ddl.split(";") if stmt.strip()]


def _merge_constant(name: str) -> object:
    """The value of the constant ``name`` assigned at the top of merge.py."""
    tree = ast.parse(MERGE.read_text(encoding="utf-8"))
    (value,) = [
        node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
        and isinstance(node.value, ast.Constant)
    ]
    return value


@pytest.mark.skipif(not MERGE.exists(), reason="not in the Cygnet repository")
def test_schema_is_the_merge_schema() -> None:
    assert _normalise(SCHEMA) == _normalise(str(_merge_constant("SCHEMA")))


@pytest.mark.skipif(not MERGE.exists(), reason="not in the Cygnet repository")
def test_indexes_are_those_of_a_release() -> None:
    source = MERGE.read_text(encoding="utf-8")
    # finalise() drops idx_wordforms_lower; the other two are made with the tables.
    assert "DROP INDEX IF EXISTS idx_wordforms_lower" in source
    made_early = [
        stmt
        for stmt in _normalise(INDEXES)
        if "idx_wordforms_lexeme" in stmt or "idx_pronunciations_wordform" in stmt
    ]
    for stmt in made_early:
        assert stmt in source
    shipped = [
        stmt
        for stmt in _normalise(str(_merge_constant("INDEXES")))
        if "idx_wordforms_lower" not in stmt
    ]
    assert _normalise(INDEXES) == made_early + shipped


@pytest.mark.skipif(not MERGE.exists(), reason="not in the Cygnet repository")
def test_normalise_is_the_builds() -> None:
    """cyg's _normalise() is the build's remove_accents(form.lower())."""
    import re
    import unicodedata

    tree = ast.parse(MERGE.read_text(encoding="utf-8"))
    nodes = [
        node
        for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name == "remove_accents")
        or (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "_COMBINING_RE" for t in node.targets)
        )
    ]
    assert len(nodes) == 2
    namespace: dict[str, object] = {"re": re, "unicodedata": unicodedata}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MERGE), "exec"), namespace)
    remove_accents = namespace["remove_accents"]
    samples = [
        "dog",
        "Dog",
        "café",
        "CAFÉ",
        "cafe\u0301",
        "Ångström",
        "ΟΔΟΣ",
        "Straße",
        "İstanbul",
        "ｶﾞｽ",
        "한국어",
        "a\u20d7b",
        "x\ufe20y",
        "ṩ",
        "Ǆ",
        "e\u1dc0",
    ]
    for text in samples:
        assert cyg_normalise(text) == remove_accents(text.lower()), text  # type: ignore[operator]


@pytest.mark.skipif(
    not RELATIONS.exists() or sys.version_info < (3, 11),
    reason="needs the Cygnet repository and tomllib",
)
def test_relation_types_are_the_registry() -> None:
    import tomllib  # type: ignore[import-not-found,unused-ignore]

    with RELATIONS.open("rb") as fh:
        registry = tomllib.load(fh)
    expected: list[tuple[str, str | None, bool]] = []
    for kind in ("concept", "sense"):  # relations.KINDS; see_also is both
        for name, rel in registry[kind].items():
            if name not in [e[0] for e in expected]:
                expected.append((name, rel.get("parent"), bool(rel["symmetric"])))
    assert expected == RELATION_TYPES

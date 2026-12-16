"""The fixture database matches the build: its schema DDL is
``cygnet_build/merge.py``'s ``SCHEMA`` and its relation types are
``cygnet_build/relations.toml``'s.  Skipped outside the Cygnet repository.

The files are read as text, so ``cygnet_build`` (and its dependencies) is
never imported.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

from conftest import RELATION_TYPES, SCHEMA

REPO = Path(__file__).resolve().parents[2]
MERGE = REPO / "cygnet_build" / "merge.py"
RELATIONS = REPO / "cygnet_build" / "relations.toml"


def _normalise(ddl: str) -> list[str]:
    """The statements of ``ddl``, without comments or layout."""
    ddl = re.sub(r"--[^\n]*", "", ddl)
    return [" ".join(stmt.split()) for stmt in ddl.split(";") if stmt.strip()]


@pytest.mark.skipif(not MERGE.exists(), reason="not in the Cygnet repository")
def test_schema_is_the_merge_schema() -> None:
    tree = ast.parse(MERGE.read_text(encoding="utf-8"))
    (merge_schema,) = [
        node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in node.targets)
        and isinstance(node.value, ast.Constant)
    ]
    assert _normalise(SCHEMA) == _normalise(merge_schema)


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

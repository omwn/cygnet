"""Searches: normalized forms, prefixes and wildcards, glosses and examples;
and that the word searches read an index."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from conftest import make_db
from cyg import AnnotatedString, Cygnet, Gloss
from cyg.core import _literal_prefix, _normalize, _safe_prefix, _successor

# ---------------------------------------------------------------------------
# Normalized forms and prefix keys
# ---------------------------------------------------------------------------


def test_normalize() -> None:
    assert _normalize("Dog") == "dog"
    assert _normalize("Café") == "cafe"
    assert _normalize("café") == "cafe"
    assert _normalize("ΟΔΟΣ") == "οδος"  # final sigma
    assert _normalize("한") == "한"  # NFD: Hangul as jamo


def test_safe_prefix() -> None:
    assert _safe_prefix("Ca") == "ca"
    assert _safe_prefix("café") == "cafe"
    # a final capital sigma lower-cases by what follows: cut before it
    assert _safe_prefix("ΟΔΟΣ") == "οδο"
    assert _safe_prefix("ΟΣΑ") == "οσα"
    # trailing combining marks (not stripped) may be reordered: dropped
    assert _safe_prefix("aְ") == "a"
    assert _safe_prefix("ְ") == ""


def test_successor() -> None:
    assert _successor("ab") == "ac"
    assert _successor("") is None
    assert _successor("\U0010ffff") is None
    assert _successor("a\U0010ffff") == "b"
    assert _successor("퟿") == ""  # past the surrogates


def test_literal_prefix() -> None:
    assert _literal_prefix("hot*") == "hot"
    assert _literal_prefix("c?t") == "c"
    assert _literal_prefix("*ness") == ""
    assert _literal_prefix("dog") == "dog"


@pytest.fixture()
def greek(tmp_path: Path) -> Iterator[Cygnet]:
    """The fixture database with a lexeme "ΟΔΟΣΑ" (normalized "οδοσα")."""
    path = make_db(tmp_path / "cygnet.db")
    with sqlite3.connect(str(path)) as conn:
        conn.execute("INSERT INTO lexemes (id, language_rowid) VALUES ('en:ΟΔΟΣΑ', 1)")
        conn.execute(
            "INSERT INTO wordforms (lexeme_rowid, form, normalized_form, rank)"
            " SELECT rowid, 'ΟΔΟΣΑ', ?, 0 FROM lexemes WHERE id = 'en:ΟΔΟΣΑ'",
            (_normalize("ΟΔΟΣΑ"),),
        )
    conn.close()
    with Cygnet(db_path=str(path), download=False) as client:
        yield client


def test_prefix_across_a_final_sigma(greek: Cygnet) -> None:
    assert [lx.lemma for lx in greek.lexemes(startswith="ΟΔΟΣ")] == ["ΟΔΟΣΑ"]
    assert [lx.lemma for lx in greek.lexemes(pattern="ΟΔΟΣ*")] == ["ΟΔΟΣΑ"]
    assert [lx.lemma for lx in greek.lexemes(startswith="οδοσ", normalized=True)] == ["ΟΔΟΣΑ"]
    assert greek.lexemes(startswith="ΟΔΟΣΑΣ") == []


# ---------------------------------------------------------------------------
# Glosses and examples
# ---------------------------------------------------------------------------


def test_gloss_search(db: Cygnet) -> None:
    glosses = db.glosses("canid")
    assert all(isinstance(g, Gloss) for g in glosses)
    assert [(g.concept().ili, g.lang) for g in glosses] == [("i3", "en"), ("i3", "fr")]
    assert [g.lang for g in db.glosses("CANID", langs="fr")] == ["fr"]  # ASCII case ignored
    assert [g.concept().ili for g in db.glosses("vehicle")] == ["i5"]
    assert [g.text for g in db.glosses("vier", langs=["de", "en"])] == [
        "ein Kraftfahrzeug mit vier"
    ]
    assert db.glosses("%") == []  # literal, not a LIKE wildcard
    assert db.glosses("a_d") == []
    assert db.glosses("canid", langs="de") == []
    with pytest.raises(ValueError, match="Invalid language code"):
        db.glosses("x", langs="xx")


def test_gloss_concept(db: Cygnet) -> None:
    dog = db.concept("i3")
    assert dog is not None
    for gloss in dog.glosses():
        assert gloss.concept() == dog


def test_example_search(db: Cygnet) -> None:
    (example,) = db.examples("BARKED")
    assert isinstance(example, AnnotatedString)
    assert example.text == "the dog barked at the dogs"
    assert example.lang == "en"
    assert [example.text[s:e] for _, s, e in example.sense_offsets()] == ["dog", "dogs"]
    assert [e.text for e in db.examples("dog")] == [
        "the dog barked at the dogs",
        "a car hit the dog",
    ]
    (car,) = db.examples("car")
    assert {sense.lemma for sense, _, _ in car.sense_offsets()} == {"car", "dog"}
    assert len(db.examples("dog", langs="en")) == 2
    assert db.examples("dog", langs=["fr", "de"]) == []
    assert db.examples("%") == []


# ---------------------------------------------------------------------------
# Query plans: the word searches read an index
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def big(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cygnet]:
    """The fixture database with 5,000 more lexemes, analysed as a release is."""
    path = make_db(tmp_path_factory.mktemp("big") / "cygnet.db")
    with sqlite3.connect(str(path)) as conn:
        for i in range(5000):
            form = f"w{i:05d}x"
            conn.execute("INSERT INTO lexemes (id, language_rowid) VALUES (?, 1)", (f"en:{form}",))
            conn.execute(
                "INSERT INTO wordforms (lexeme_rowid, form, normalized_form, rank)"
                " VALUES (last_insert_rowid(), ?, ?, 0)",
                (form, form),
            )
            conn.execute(
                "INSERT INTO senses (id, lexeme_rowid, concept_rowid, sense_number)"
                " SELECT 'en:' || form || '::' || (1 + rowid % 20), lexeme_rowid, 1 + rowid % 20, 1"
                " FROM wordforms WHERE rowid = last_insert_rowid()"
            )
        conn.execute("ANALYZE")
    conn.close()
    with Cygnet(db_path=str(path), download=False) as client:
        yield client


def plans(db: Cygnet, search: str, **kwargs: object) -> list[str]:
    """The query plan of each statement that ``db.<search>(**kwargs)`` runs."""
    statements: list[tuple[str, object]] = []
    execute = db._storage.execute

    def record(sql: str, params: object = ()) -> sqlite3.Cursor:
        statements.append((sql, params))
        return execute(sql, params)  # type: ignore[arg-type]

    db._storage.execute = record  # type: ignore[method-assign]
    try:
        getattr(db, search)(**kwargs)
    finally:
        del db._storage.execute
    return [
        " / ".join(row[3] for row in execute("EXPLAIN QUERY PLAN " + sql, params))  # type: ignore[arg-type]
        for sql, params in statements
        if "wordforms f " in sql
    ]


@pytest.mark.parametrize("search", ["concepts", "senses", "lexemes"])
@pytest.mark.parametrize(
    "kwargs",
    [
        {"form": "w01234x"},
        {"form": "W01234X", "normalized": True},
        {"startswith": "w0123"},
        {"startswith": "W0123", "normalized": True},
        {"pattern": "w0123?x"},
        {"pattern": "W012*", "normalized": True},
        {"form": "w01234x", "langs": "en", "pos": "noun"},
    ],
    ids=lambda kwargs: ",".join(f"{k}={v}" for k, v in kwargs.items()),
)
def test_word_search_uses_an_index(big: Cygnet, search: str, kwargs: dict[str, object]) -> None:
    (plan,) = plans(big, search, **kwargs)
    assert "SEARCH f USING INDEX idx_wordforms_normalized (normalized_form" in plan, plan
    assert "SCAN f" not in plan, plan


def test_word_search_results(big: Cygnet) -> None:
    assert [lx.lemma for lx in big.lexemes(startswith="w0123")] == [f"w0123{i}x" for i in range(10)]
    assert [lx.lemma for lx in big.lexemes(pattern="w0123?x")] == [f"w0123{i}x" for i in range(10)]
    assert len(big.concepts(form="w01234x")) == 1


def test_contains_cannot_use_an_index(big: Cygnet) -> None:
    """A substring search reads every lexeme: there is no index for it."""
    (plan,) = plans(big, "lexemes", contains="1234")
    assert plan.startswith("SCAN ") and "idx_wordforms_normalized" not in plan

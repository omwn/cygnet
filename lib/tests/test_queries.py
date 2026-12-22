"""The number of queries: relations, senses and annotations are read in one
query each, however many there are."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from conftest import make_db
from cyg import Concept, Cygnet

#: Concepts made hyponyms of "entity", each with an English and a French sense.
MANY = 50


@pytest.fixture(scope="module")
def many(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cygnet]:
    """The fixture database where "entity" has 50 more class hyponyms, and
    each has two senses and a sense relation."""
    path = make_db(tmp_path_factory.mktemp("many") / "cygnet.db")
    with sqlite3.connect(str(path)) as conn:
        for i in range(MANY):
            cur = conn.execute(
                "INSERT INTO concepts (id, ili, class) VALUES (?, ?, 'noun')",
                (f"test.thing{i}", None),
            )
            concept = cur.lastrowid
            conn.execute(
                "INSERT INTO concept_relations (source_rowid, target_rowid, type_rowid)"
                " SELECT ?, c.rowid, t.rowid FROM concepts c, relation_types t"
                " WHERE c.ili = 'i1' AND t.type = 'class_hyponym_of'",
                (concept,),
            )
            for lang in (1, 2):
                cur = conn.execute(
                    "INSERT INTO lexemes (id, language_rowid) VALUES (?, ?)",
                    (f"{lang}:thing{i}", lang),
                )
                lexeme = cur.lastrowid
                conn.execute(
                    "INSERT INTO wordforms (lexeme_rowid, form, normalised_form, rank)"
                    " VALUES (?, ?, ?, 0)",
                    (lexeme, f"thing{i}", f"thing{i}"),
                )
                conn.execute(
                    "INSERT INTO senses (id, lexeme_rowid, concept_rowid)"
                    " SELECT ? || '::' || id, ?, rowid FROM concepts WHERE rowid = ?",
                    (f"{lang}:thing{i}", lexeme, concept),
                )
            # an antonym between this thing's two senses
            conn.execute(
                "INSERT INTO sense_relations (source_rowid, target_rowid, type_rowid)"
                " SELECT MIN(s.rowid), MAX(s.rowid), t.rowid FROM senses s, relation_types t"
                " WHERE s.concept_rowid = ? AND t.type = 'antonym'",
                (concept,),
            )
        # an English gloss of "entity" with every English thing tagged
        conn.execute(
            "INSERT INTO glosses (concept_rowid, language_rowid, gloss)"
            " SELECT rowid, 1, ? FROM concepts WHERE ili = 'i1'",
            ("x" * MANY,),
        )
        conn.execute(
            "INSERT INTO gloss_annotations (gloss_rowid, start_offset, end_offset, sense_rowid)"
            " SELECT g.rowid, s.rowid % ?, s.rowid % ? + 1, s.rowid"
            " FROM glosses g, concepts e, senses s JOIN lexemes x ON x.rowid = s.lexeme_rowid"
            " WHERE e.ili = 'i1' AND g.concept_rowid = e.rowid AND g.language_rowid = 1"
            " AND x.id LIKE '1:thing%'",
            (MANY, MANY),
        )
        # one example with every thing's English sense tagged
        conn.execute("INSERT INTO examples (example) VALUES (?)", ("y" * MANY,))
        conn.execute(
            "INSERT INTO example_annotations (example_rowid, start_offset, end_offset,"
            " sense_rowid) SELECT (SELECT MAX(rowid) FROM examples), 0, 1, s.rowid"
            " FROM senses s JOIN lexemes x ON x.rowid = s.lexeme_rowid"
            " WHERE x.id LIKE '1:thing%'"
        )
    conn.close()
    with Cygnet(db_path=str(path), download=False) as client:
        client.relation_types()  # loaded once per client
        client.langs()
        client._check_langs("en")
        yield client


def queries(db: Cygnet, action: Callable[[], object]) -> int:
    """The number of SQL statements ``action()`` runs."""
    statements: list[str] = []
    conn = db._storage._conn
    assert conn is not None
    conn.set_trace_callback(statements.append)
    try:
        action()
    finally:
        conn.set_trace_callback(None)
    return len(statements)


def entity(db: Cygnet) -> Concept:
    concept = db.concept("i1")
    assert concept is not None
    return concept


def test_concept_relations_in_one_query(many: Cygnet) -> None:
    concept = entity(many)
    assert len(concept.relations()) == MANY + 2  # animal, car and the things
    assert queries(many, concept.relations) == 1
    assert queries(many, concept.hyponyms) == 1
    assert queries(many, lambda: concept.related("class_hyponym_of", inverse=True)) == 1
    # the targets need no queries of their own
    hyponyms = concept.hyponyms()
    assert queries(many, lambda: [(c.pos, c.index, c.ili, c.is_core) for c in hyponyms]) == 0


def test_sense_relations_in_one_query(many: Cygnet) -> None:
    senses = many.senses(startswith="thing", langs="en")
    assert len(senses) == MANY
    assert queries(many, senses[0].relations) == 1
    antonyms = senses[0].antonyms()
    assert [s.lang for s in antonyms] == ["fr"]
    assert queries(many, lambda: [(s.lemma, s.pos, s.index, s.lang) for s in antonyms]) == 0


def test_sense_properties_need_no_query(many: Cygnet) -> None:
    senses = entity(many).hyponyms()[-1].senses()
    things = many.senses(startswith="thing")
    assert len(things) == 2 * MANY
    assert queries(many, lambda: [(s.lemma, s.pos, s.index, s.sense_number) for s in things]) == 0
    assert queries(many, lambda: senses[0].lexeme()) == 1
    assert queries(many, lambda: senses[0].concept()) == 1


def test_lexeme_concepts_in_one_query(many: Cygnet) -> None:
    (lexeme,) = many.lexemes(form="thing0", langs="en")
    assert queries(many, lexeme.concepts) == 1
    assert queries(many, lexeme.poses) == 1


def test_annotations_in_one_query(many: Cygnet) -> None:
    gloss = entity(many).gloss("en")
    assert gloss is not None
    assert queries(many, gloss.sense_offsets) == 1
    assert len(gloss.sense_offsets()) == MANY
    assert queries(many, lambda: [s.lemma for s, _, _ in gloss.sense_offsets()]) == 0
    (sense,) = many.senses(form="thing0", langs="en")
    assert queries(many, sense.examples) == 1
    (example,) = sense.examples()
    assert len(example.sense_offsets()) == MANY
    assert queries(many, lambda: [s.lemma for s, _, _ in example.sense_offsets()]) == 0


def test_concept_properties_need_no_query(many: Cygnet) -> None:
    dog = many.concept("i3")
    assert dog is not None
    assert queries(many, lambda: (dog.is_core, dog.pictograms(), dog.pos, dog.index)) == 0

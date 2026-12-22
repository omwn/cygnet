"""Shared fixtures: a small Cygnet database of schema version 3.

The database is made here, from a copy of the schema DDL of
``cygnet_build/merge.py`` (``SCHEMA``), of the indexes a released database
has (``INDEXES``) and of the relation registry
(``cygnet_build/relations.toml``); ``test_fixture.py`` checks the copies
against the repository when it is there.  The library never imports
``cygnet_build``.

The data (``python -c`` friendly names are the lemmas)::

    entity <-class_hyponym_of- animal <-class_hyponym_of- dog <-class_hyponym_of- puppy
    entity <-hyponym_of (untyped)- car                    dog <-instance_hyponym_of- Rex
    wheel  part_meronym_of      car        car member_meronym_of fleet
    steel  substance_meronym_of car        door meronym_of (untyped) car
    hot gradable_opposite cold (stored once, hot < cold)   warm similar hot (stored hot, warm)
    car see_also wheel    kill causes die    snore entails sleep
    coffee: en coffee, fr café, de Kaffee (an accent and a capital for normalised search)
    senses: hot/en antonym cold/en;  chaud/fr gradable_antonym froid/fr;
            dog/en synecdoche_of animal/en (synecdoche_of < metonym_of < extension_of)
"""

from __future__ import annotations

import gzip
import hashlib
import io
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from cyg import Cygnet
from cyg.core import _normalise

# A copy of cygnet_build.merge.SCHEMA (comments left out).
SCHEMA = """
CREATE TABLE relation_types (
    rowid        INTEGER PRIMARY KEY,
    type         TEXT NOT NULL UNIQUE,
    parent_rowid INTEGER REFERENCES relation_types(rowid),
    symmetric    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE languages (
    rowid INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE,
    name  TEXT
);
CREATE TABLE concepts (
    rowid      INTEGER PRIMARY KEY,
    id         TEXT NOT NULL UNIQUE,
    ili        TEXT,
    class      TEXT NOT NULL,
    core       INTEGER NOT NULL DEFAULT 0,
    arasaac_id INTEGER
);
CREATE TABLE lexemes (
    rowid          INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    language_rowid INTEGER NOT NULL REFERENCES languages(rowid)
);
CREATE TABLE wordforms (
    rowid           INTEGER PRIMARY KEY,
    lexeme_rowid    INTEGER NOT NULL REFERENCES lexemes(rowid),
    form            TEXT NOT NULL,
    normalised_form TEXT,
    rank            INTEGER DEFAULT 1
);
CREATE TABLE pronunciations (
    rowid          INTEGER PRIMARY KEY,
    wordform_rowid INTEGER NOT NULL REFERENCES wordforms(rowid),
    variety        TEXT,
    pronunciation  TEXT NOT NULL,
    audio          TEXT
);
CREATE TABLE senses (
    rowid         INTEGER PRIMARY KEY,
    id            TEXT NOT NULL UNIQUE,
    lexeme_rowid  INTEGER NOT NULL REFERENCES lexemes(rowid),
    concept_rowid INTEGER NOT NULL REFERENCES concepts(rowid),
    sense_number  INTEGER DEFAULT 1
);
CREATE TABLE glosses (
    rowid                 INTEGER PRIMARY KEY,
    concept_rowid         INTEGER NOT NULL REFERENCES concepts(rowid),
    language_rowid        INTEGER NOT NULL REFERENCES languages(rowid),
    gloss                 TEXT NOT NULL,
    translated_from_rowid INTEGER REFERENCES languages(rowid),
    truncated             INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE gloss_annotations (
    rowid        INTEGER PRIMARY KEY,
    gloss_rowid  INTEGER NOT NULL REFERENCES glosses(rowid),
    start_offset INTEGER NOT NULL,
    end_offset   INTEGER NOT NULL,
    sense_rowid  INTEGER NOT NULL REFERENCES senses(rowid)
);
CREATE TABLE examples (
    rowid   INTEGER PRIMARY KEY,
    example TEXT NOT NULL
);
CREATE TABLE example_annotations (
    rowid         INTEGER PRIMARY KEY,
    example_rowid INTEGER NOT NULL REFERENCES examples(rowid),
    start_offset  INTEGER NOT NULL,
    end_offset    INTEGER NOT NULL,
    sense_rowid   INTEGER NOT NULL REFERENCES senses(rowid)
);
CREATE TABLE concept_relations (
    rowid         INTEGER PRIMARY KEY,
    source_rowid  INTEGER NOT NULL REFERENCES concepts(rowid),
    target_rowid  INTEGER NOT NULL REFERENCES concepts(rowid),
    type_rowid    INTEGER NOT NULL REFERENCES relation_types(rowid),
    subtype       TEXT,
    subtype_label TEXT
);
CREATE TABLE sense_relations (
    rowid         INTEGER PRIMARY KEY,
    source_rowid  INTEGER NOT NULL REFERENCES senses(rowid),
    target_rowid  INTEGER NOT NULL REFERENCES senses(rowid),
    type_rowid    INTEGER NOT NULL REFERENCES relation_types(rowid),
    subtype       TEXT,
    subtype_label TEXT
);
CREATE TABLE resources (
    rowid          INTEGER PRIMARY KEY,
    code           TEXT NOT NULL,
    version        TEXT,
    label          TEXT,
    language_rowid INTEGER REFERENCES languages(rowid),
    url            TEXT,
    citation       TEXT,
    licence        TEXT,
    licence_url    TEXT,
    email          TEXT,
    concept_count  INTEGER,
    sense_count    INTEGER
);
CREATE TABLE build_info (
    version        TEXT NOT NULL,
    schema_version INTEGER NOT NULL
);
"""

# The indexes of a released database: cygnet_build.merge.INDEXES without
# idx_wordforms_lower (dropped by finalise()), and the two made with the
# tables (comments left out).
INDEXES = """
CREATE INDEX idx_wordforms_lexeme ON wordforms(lexeme_rowid);
CREATE INDEX idx_pronunciations_wordform ON pronunciations(wordform_rowid);
CREATE INDEX idx_wordforms_normalised  ON wordforms(normalised_form);
CREATE UNIQUE INDEX idx_senses_lexeme_concept ON senses(lexeme_rowid, concept_rowid);
CREATE INDEX idx_senses_concept        ON senses(concept_rowid);
CREATE INDEX idx_glosses_concept       ON glosses(concept_rowid);
CREATE INDEX idx_concept_relations_source ON concept_relations(source_rowid);
CREATE INDEX idx_concept_relations_target ON concept_relations(target_rowid);
CREATE INDEX idx_sense_relations_source   ON sense_relations(source_rowid);
CREATE INDEX idx_sense_relations_target   ON sense_relations(target_rowid);
CREATE INDEX idx_example_annotations_example ON example_annotations(example_rowid);
CREATE INDEX idx_example_annotations_sense ON example_annotations(sense_rowid);
CREATE INDEX idx_gloss_annotations_gloss  ON gloss_annotations(gloss_rowid);
CREATE INDEX idx_gloss_annotations_sense  ON gloss_annotations(sense_rowid);
"""

# A copy of cygnet_build/relations.toml, as the merge writes it to
# relation_types: (type, parent, symmetric), parents first, rowids from 1.
RELATION_TYPES = [
    ("hyponym_of", None, False),
    ("class_hyponym_of", "hyponym_of", False),
    ("instance_hyponym_of", "hyponym_of", False),
    ("meronym_of", None, False),
    ("member_meronym_of", "meronym_of", False),
    ("part_meronym_of", "meronym_of", False),
    ("substance_meronym_of", "meronym_of", False),
    ("location_meronym_of", "meronym_of", False),
    ("portion_meronym_of", "meronym_of", False),
    ("opposite", None, True),
    ("gradable_opposite", "opposite", True),
    ("complementary_opposite", "opposite", True),
    ("converse_opposite", "opposite", True),
    ("similar", None, True),
    ("see_also", None, True),
    ("value_of", None, False),
    ("state_of", None, False),
    ("distinguished_by", None, False),
    ("causes", None, False),
    ("entails", None, False),
    ("subevent_of", None, False),
    ("classifier_of", None, False),
    ("restrictor_of", None, False),
    ("antonym", None, True),
    ("gradable_antonym", "antonym", True),
    ("complementary_antonym", "antonym", True),
    ("converse_antonym", "antonym", True),
    ("extension_of", None, False),
    ("metaphor_of", "extension_of", False),
    ("metonym_of", "extension_of", False),
    ("synecdoche_of", "metonym_of", False),
    ("generalisation_of", "extension_of", False),
    ("specialisation_of", "extension_of", False),
    ("derivation", None, True),
    ("zero_derivation", "derivation", True),
    ("morphological_derivation", "derivation", True),
    ("pertainym_of", None, False),
]

LANGUAGES = [("en", "English"), ("fr", "French"), ("de", None)]

# name: (ili, class); rowids in this order from 1.
CONCEPTS = {
    "entity": ("i1", "noun"),
    "animal": ("i2", "noun"),
    "dog": ("i3", "noun"),
    "puppy": ("i4", "noun"),
    "rex": (None, "noun"),
    "car": ("i5", "noun"),
    "wheel": ("i6", "noun"),
    "fleet": ("i7", "noun"),
    "steel": ("i8", "noun"),
    "door": ("i9", "noun"),
    "hot": ("i10", "adj"),
    "cold": ("i11", "adj"),
    "warm": ("i12", "adj"),
    "kill": ("i13", "verb"),
    "die": ("i14", "verb"),
    "snore": ("i15", "verb"),
    "sleep": ("i16", "verb"),
    "run_n": ("i17", "noun"),
    "run_v": ("i18", "verb"),
    "and": ("i19", "cconj"),
    "coffee": ("i20", "noun"),
}

# (language, [forms], [concepts]); the first form is the lemma (rank 0).
LEXEMES = [
    ("en", ["entity"], ["entity"]),
    ("en", ["animal"], ["animal"]),
    ("en", ["dog", "dogs"], ["dog"]),
    ("en", ["puppy"], ["puppy"]),
    ("en", ["Rex"], ["rex"]),
    ("en", ["car", "cars"], ["car"]),
    ("en", ["wheel"], ["wheel"]),
    ("en", ["fleet"], ["fleet"]),
    ("en", ["steel"], ["steel"]),
    ("en", ["door"], ["door"]),
    ("en", ["hot"], ["hot"]),
    ("en", ["cold"], ["cold"]),
    ("en", ["warm"], ["warm"]),
    ("en", ["kill"], ["kill"]),
    ("en", ["die"], ["die"]),
    ("en", ["snore"], ["snore"]),
    ("en", ["sleep"], ["sleep"]),
    ("en", ["run", "runs"], ["run_n"]),
    ("en", ["run", "ran", "runs"], ["run_v"]),
    ("en", ["and"], ["and"]),
    ("fr", ["chien"], ["dog"]),
    ("fr", ["chaud"], ["hot"]),
    ("fr", ["froid"], ["cold"]),
    ("fr", ["voiture"], ["car"]),
    ("de", ["Auto"], ["car"]),
    ("de", ["Hund"], []),  # a lexeme without senses
    ("en", ["coffee"], ["coffee"]),
    ("fr", ["café"], ["coffee"]),
    ("de", ["Kaffee"], ["coffee"]),
]


def _lexeme_index(code: str, forms: list[str]) -> str:
    """The lexeme's index as the build makes it (cygnet_build.merge.lexeme_index())."""
    index = f"{code}:{forms[0]}"
    if len(forms) > 1:
        index += "~" + hashlib.sha256("\x1f".join(forms[1:]).encode()).hexdigest()[:8]
    return index


CONCEPT_RELATIONS = [
    ("animal", "class_hyponym_of", "entity"),
    ("dog", "class_hyponym_of", "animal"),
    ("puppy", "class_hyponym_of", "dog"),
    ("rex", "instance_hyponym_of", "dog"),
    ("car", "hyponym_of", "entity"),
    ("wheel", "part_meronym_of", "car"),
    ("car", "member_meronym_of", "fleet"),
    ("steel", "substance_meronym_of", "car"),
    ("door", "meronym_of", "car"),
    ("hot", "gradable_opposite", "cold"),
    ("hot", "similar", "warm"),
    ("car", "see_also", "wheel"),
    ("kill", "causes", "die"),
    ("snore", "entails", "sleep"),
]

# (language, lemma, relation, language, lemma), between the lexemes' only senses.
SENSE_RELATIONS = [
    ("en", "hot", "antonym", "en", "cold"),
    ("fr", "chaud", "gradable_antonym", "fr", "froid"),
    ("en", "dog", "synecdoche_of", "en", "animal"),
]


SENSE_ID_COLUMN = "    id            TEXT NOT NULL UNIQUE,\n    lexeme_rowid"


def make_db(
    path: Path, *, schema_version: object = 3, build_info: bool = True, sense_ids: bool = True
) -> Path:
    """Write the fixture database to ``path``; with ``sense_ids=False``, one
    without ``senses.id`` (a database built before the column)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.executescript(SCHEMA if sense_ids else SCHEMA.replace(SENSE_ID_COLUMN, "    lexeme_rowid"))
    cur.executescript(INDEXES)
    if not build_info:
        cur.execute("DROP TABLE build_info")
    elif schema_version is not None:
        cur.execute("INSERT INTO build_info VALUES ('20261215000000', ?)", (schema_version,))

    type_rowid = {name: i for i, (name, _p, _s) in enumerate(RELATION_TYPES, 1)}
    cur.executemany(
        "INSERT INTO relation_types (rowid, type, parent_rowid, symmetric) VALUES (?, ?, ?, ?)",
        [
            (type_rowid[n], n, type_rowid.get(p) if p else None, int(s))
            for n, p, s in RELATION_TYPES
        ],
    )
    lang = {code: i for i, (code, _n) in enumerate(LANGUAGES, 1)}
    cur.executemany("INSERT INTO languages (code, name) VALUES (?, ?)", LANGUAGES)
    concept = {name: i for i, name in enumerate(CONCEPTS, 1)}
    cur.executemany(
        "INSERT INTO concepts (id, ili, class) VALUES (?, ?, ?)",
        [
            (f"cili.{ili}" if ili else f"test.{name}", ili, cls)
            for name, (ili, cls) in CONCEPTS.items()
        ],
    )

    sense: dict[tuple[str, str], int] = {}
    index: dict[tuple[str, str, str], int] = {}
    for code, forms, concepts in LEXEMES:
        cur.execute(
            "INSERT INTO lexemes (id, language_rowid) VALUES (?, ?)",
            (_lexeme_index(code, forms), lang[code]),
        )
        lexeme = cur.lastrowid
        for rank, form in enumerate(forms):
            cur.execute(
                "INSERT INTO wordforms (lexeme_rowid, form, normalised_form, rank)"
                " VALUES (?, ?, ?, ?)",
                (lexeme, form, _normalise(form), rank),
            )
        for name in concepts:
            key = (code, forms[0], CONCEPTS[name][1])
            index[key] = index.get(key, 0) + 1
            row = {
                "lexeme_rowid": lexeme,
                "concept_rowid": concept[name],
                "sense_number": index[key],
            }
            if sense_ids:
                ili = CONCEPTS[name][0]
                concept_id = f"cili.{ili}" if ili else f"test.{name}"
                row["id"] = f"{_lexeme_index(code, forms)}::{concept_id}"
            cur.execute(
                f"INSERT INTO senses ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                tuple(row.values()),
            )
            sense[(code, forms[0])] = int(cur.lastrowid or 0)

    # "dog" (rank 0, en) has a pronunciation; "dogs" has none.
    cur.execute(
        "INSERT INTO pronunciations (wordform_rowid, variety, pronunciation, audio)"
        " SELECT rowid, 'GB', 'dɒɡ', 'dog.mp3' FROM wordforms WHERE form = 'dog'"
    )
    cur.execute(
        "INSERT INTO pronunciations (wordform_rowid, variety, pronunciation, audio)"
        " SELECT rowid, NULL, 'dɔɡ', NULL FROM wordforms WHERE form = 'dog'"
    )

    for source, rel, target in CONCEPT_RELATIONS:
        cur.execute(
            "INSERT INTO concept_relations (source_rowid, target_rowid, type_rowid)"
            " VALUES (?, ?, ?)",
            (concept[source], concept[target], type_rowid[rel]),
        )
    for sl, s, rel, tl, t in SENSE_RELATIONS:
        cur.execute(
            "INSERT INTO sense_relations (source_rowid, target_rowid, type_rowid) VALUES (?, ?, ?)",
            (sense[(sl, s)], sense[(tl, t)], type_rowid[rel]),
        )

    glosses = [
        ("dog", "en", "a domesticated canid kept as a pet", None, 0),
        ("dog", "fr", "un canidé domestique", None, 0),
        ("animal", "en", "a living organism that moves", None, 0),
        ("car", "en", "a motor vehicle with four wheels", None, 0),
        ("car", "de", "ein Kraftfahrzeug mit vier", None, 1),
        ("rex", "en", "a famous dog", "fr", 0),
    ]
    for name, code, text, translated_from, truncated in glosses:
        cur.execute(
            "INSERT INTO glosses (concept_rowid, language_rowid, gloss, translated_from_rowid,"
            " truncated) VALUES (?, ?, ?, ?, ?)",
            (concept[name], lang[code], text, lang.get(translated_from or ""), truncated),
        )
    # "a domesticated canid kept as a pet": "canid" tagged as animal/en, "pet" as dog/en.
    cur.execute(
        "INSERT INTO gloss_annotations (gloss_rowid, start_offset, end_offset, sense_rowid)"
        " VALUES (1, 31, 34, ?), (1, 15, 20, ?)",
        (sense[("en", "dog")], sense[("en", "animal")]),
    )

    # An example belongs to the senses its annotations name: the first is
    # a dog/en example, the second a car/en one that also shows dog/en.
    cur.execute("INSERT INTO examples (example) VALUES ('the dog barked at the dogs')")
    cur.execute("INSERT INTO examples (example) VALUES ('a car hit the dog')")
    cur.execute(
        "INSERT INTO example_annotations (example_rowid, start_offset, end_offset, sense_rowid)"
        " VALUES (1, 22, 26, ?), (1, 4, 7, ?), (2, 2, 5, ?), (2, 14, 17, ?)",
        (sense[("en", "dog")], sense[("en", "dog")], sense[("en", "car")], sense[("en", "dog")]),
    )

    cur.executemany(
        "INSERT INTO resources (code, version, label, language_rowid, url, citation, licence,"
        " licence_url, email, concept_count, sense_count) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                "cili",
                "1.0",
                "Collaborative Interlingual Index",
                None,
                None,
                None,
                "CC BY 4.0",
                "https://creativecommons.org/licenses/by/4.0/",
                None,
                19,
                0,
            ),
            (
                "wn-en",
                "1.0",
                "Test English Wordnet",
                lang["en"],
                "https://example.org/",
                "Test 2026",
                "CC BY 4.0",
                "https://creativecommons.org/licenses/by/4.0/",
                "test@example.org",
                20,
                21,
            ),
        ],
    )
    cur.execute(
        "UPDATE concepts SET core = 1, arasaac_id = 2253 WHERE rowid = ?", (concept["dog"],)
    )
    conn.commit()
    conn.close()
    return path


def gzipped(path: Path) -> bytes:
    """The file at ``path``, gzipped (as a release asset)."""
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb") as gz:
        gz.write(path.read_bytes())
    return buffer.getvalue()


@pytest.fixture(scope="session")
def db_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The fixture database, made once per session."""
    return make_db(tmp_path_factory.mktemp("cygnet") / "cygnet.db")


@pytest.fixture(scope="session")
def db(db_file: Path) -> Iterator[Cygnet]:
    """A Cygnet client on the fixture database."""
    client = Cygnet(db_path=str(db_file), download=False)
    yield client
    client.close()


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that reaches the network without mocking urlopen."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access in a test")

    monkeypatch.setattr("cyg.storage.urllib.request.urlopen", refuse)

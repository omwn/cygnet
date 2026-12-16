"""Core implementation: the Cygnet client, the domain model and its SQL.

The vocabulary is the Cygnet paper's (Maudslay & Bond, LREC 2026): a
**concept** is a meaning shared across languages and has one **class**; a
**lexeme** is a word of one language, written as one or more
**wordforms**; a **sense** pairs a lexeme with a concept; a concept has
**glosses** (at most one per language) and a sense has **examples**.
Concepts are linked by **concept relations**, senses by **sense
relations**.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from enum import Enum
from typing import Any, NamedTuple, Union

from .storage import SCHEMA_VERSION, Storage


class Class(str, Enum):
    """The class of a concept (and so of its lexemes): the Cygnet paper's
    ontological categories, with the closed classes of WN-LMF 2026.

    The members are strings, so ``concept.class_ == "noun"`` holds.
    """

    NOUN = "noun"
    VERB = "verb"
    ADJ = "adj"
    ADV = "adv"
    ADP = "adp"
    CCONJ = "cconj"
    SCONJ = "sconj"
    NREF = "nref"
    NUM = "num"
    DET = "det"
    PROPN = "propn"
    AUX = "aux"
    PRON = "pron"
    PART = "part"
    PUNCT = "punct"
    SYM = "sym"
    PHRASE = "phrase"

    def __str__(self) -> str:
        return self.value


Langs = Union[str, Iterable[str], None]
ClassArg = Union[Class, str, None]


class RelationType(NamedTuple):
    """A relation type of the registry (``relation_types``).

    Attributes:
        name: The type, e.g. ``"part_meronym_of"``; "X name Y" reads as English.
        parent: The type it is a subtype of (``"meronym_of"``), or ``None``.
        symmetric: Whether X r Y implies Y r X.
    """

    name: str
    parent: str | None
    symmetric: bool


class Relation(NamedTuple):
    """One relation of a concept or sense, seen from it.

    Attributes:
        type: The relation type as stored, e.g. ``"class_hyponym_of"``.
        target: The concept or sense at the other end.
        inverse: ``True`` if the relation is stored the other way round
            (``target type self``); always ``False`` for a symmetric type.
    """

    type: str
    target: Any  # Concept or Sense
    inverse: bool


class Pronunciation(NamedTuple):
    """A pronunciation of a wordform."""

    pronunciation: str
    variety: str | None
    audio: str | None


class Resource(NamedTuple):
    """A resource (wordnet, CILI, machine-translated glosses) merged into Cygnet."""

    code: str
    version: str | None
    label: str | None
    lang: str | None
    url: str | None
    citation: str | None
    licence: str | None
    licence_url: str | None
    email: str | None
    concept_count: int | None
    sense_count: int | None


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_CONCEPT_COLUMNS = "c.rowid AS rowid, c.id AS cid, c.ili AS ili, c.class AS class"
_SENSE_COLUMNS = (
    "s.rowid AS rowid, s.lexeme_rowid AS lexeme_rowid, s.concept_rowid AS concept_rowid, "
    "s.sense_number AS sense_index, l.code AS lang"
)
_LEMMA = (
    "(SELECT f0.form FROM wordforms f0 WHERE f0.lexeme_rowid = x.rowid "
    "ORDER BY f0.rank, f0.rowid LIMIT 1) AS lemma"
)
_LEXEME_COLUMNS = f"x.rowid AS rowid, x.id AS lid, l.code AS lang, {_LEMMA}"

_SQL_CONCEPT_BY_ILI = f"SELECT {_CONCEPT_COLUMNS} FROM concepts c WHERE c.ili = ?"
_SQL_CONCEPT_BY_ROWID = f"SELECT {_CONCEPT_COLUMNS} FROM concepts c WHERE c.rowid = ?"

_SQL_SENSE_BY_ROWID = f"""
    SELECT {_SENSE_COLUMNS}
    FROM senses s
    JOIN lexemes x ON x.rowid = s.lexeme_rowid
    JOIN languages l ON l.rowid = x.language_rowid
    WHERE s.rowid = ?
"""

_SQL_LEXEME_BY_ROWID = f"""
    SELECT {_LEXEME_COLUMNS}
    FROM lexemes x JOIN languages l ON l.rowid = x.language_rowid
    WHERE x.rowid = ?
"""

_SQL_LEXEME_CLASS = """
    SELECT c.class FROM senses s JOIN concepts c ON c.rowid = s.concept_rowid
    WHERE s.lexeme_rowid = ? ORDER BY s.rowid LIMIT 1
"""

_SQL_WORDFORMS = """
    SELECT rowid, form, normalized_form, rank FROM wordforms
    WHERE lexeme_rowid = ? ORDER BY rank, rowid
"""

_SQL_PRONUNCIATIONS = """
    SELECT pronunciation, variety, audio FROM pronunciations
    WHERE wordform_rowid = ? ORDER BY rowid
"""

_SQL_GLOSSES = """
    SELECT g.rowid AS rowid, g.gloss AS gloss, l.code AS lang,
           tf.code AS translated_from, g.truncated AS truncated
    FROM glosses g
    JOIN languages l ON l.rowid = g.language_rowid
    LEFT JOIN languages tf ON tf.rowid = g.translated_from_rowid
    WHERE g.concept_rowid = ?
"""

_SQL_GLOSS_ANNOTATIONS = """
    SELECT sense_rowid, start_offset, end_offset FROM gloss_annotations
    WHERE gloss_rowid = ? ORDER BY start_offset, end_offset, rowid
"""

# An example belongs to the senses its annotations name; each example of the
# sense comes with all its annotations (those of other senses too).
_SQL_EXAMPLES = """
    SELECT e.rowid AS rowid, e.example AS example, l.code AS lang,
           a.sense_rowid AS sense_rowid, a.start_offset AS start_offset,
           a.end_offset AS end_offset
    FROM senses s
    JOIN lexemes x ON x.rowid = s.lexeme_rowid
    JOIN languages l ON l.rowid = x.language_rowid
    JOIN examples e
      ON e.rowid IN (SELECT example_rowid FROM example_annotations WHERE sense_rowid = s.rowid)
    JOIN example_annotations a ON a.example_rowid = e.rowid
    WHERE s.rowid = ?
    ORDER BY e.rowid, a.start_offset, a.end_offset, a.rowid
"""

_SQL_CORE = "SELECT 1 FROM concepts WHERE rowid = ? AND core = 1"
_SQL_PICTOGRAMS = "SELECT arasaac_id FROM concepts WHERE rowid = ? AND arasaac_id IS NOT NULL"

# Relations are stored once: a symmetric one with source < target, any other
# in the direction its name reads.  Both columns are read; a relation found
# through target_rowid is an inverse unless its type is symmetric.
_SQL_RELATIONS = """
    SELECT x.other AS other, x.type_rowid AS type_rowid, x.inverse AS inverse
    FROM (
        SELECT r.target_rowid AS other, r.type_rowid AS type_rowid, 0 AS inverse, r.rowid AS r
        FROM {table} r WHERE r.source_rowid = :id
        UNION ALL
        SELECT r.source_rowid, r.type_rowid, 1, r.rowid
        FROM {table} r WHERE r.target_rowid = :id
    ) x
    {where}
    ORDER BY x.other, x.type_rowid, x.r
"""
# A type and every type below it in the registry's hierarchy.
_SQL_SUBTREE_WHERE = """
    WHERE x.type_rowid IN (
        WITH RECURSIVE sub(rowid) AS (
            SELECT rowid FROM relation_types WHERE type = :type
            UNION
            SELECT t.rowid FROM relation_types t JOIN sub ON t.parent_rowid = sub.rowid
        )
        SELECT rowid FROM sub
    )
"""

_SQL_RELATION_TYPES = """
    SELECT t.rowid AS rowid, t.type AS type, p.type AS parent, t.symmetric AS symmetric
    FROM relation_types t LEFT JOIN relation_types p ON p.rowid = t.parent_rowid
    ORDER BY t.rowid
"""

_SQL_RESOURCES = """
    SELECT r.code, r.version, r.label, l.code AS lang, r.url, r.citation, r.licence,
           r.licence_url, r.email, r.concept_count, r.sense_count
    FROM resources r LEFT JOIN languages l ON l.rowid = r.language_rowid
    ORDER BY r.rowid
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _lang_list(langs: Langs) -> list[str] | None:
    if langs is None:
        return None
    return [langs] if isinstance(langs, str) else list(langs)


def _to_class(value: ClassArg) -> Class | None:
    if value is None:
        return None
    try:
        return Class(value)
    except ValueError:
        names = ", ".join(c.value for c in Class)
        raise ValueError(f"Invalid class {value!r}; the classes are: {names}") from None


class _Filter:
    """WHERE conditions (and the joins they need) for a search."""

    def __init__(self) -> None:
        self.conditions: list[str] = []
        self.params: list[object] = []

    def forms(
        self, alias: str, form: str | None, startswith: str | None, contains: str | None
    ) -> bool:
        """Conditions on the wordforms ``alias``; whether any was added."""
        if form is not None:
            self.conditions.append(f"{alias}.form = ?")
            self.params.append(form)
        if startswith is not None:
            self.conditions.append(f"substr({alias}.form, 1, length(?)) = ?")
            self.params.extend([startswith, startswith])
        if contains is not None:
            self.conditions.append(f"instr({alias}.form, ?) > 0")
            self.params.append(contains)
        return form is not None or startswith is not None or contains is not None

    def langs(self, langs: list[str] | None) -> bool:
        if not langs:
            return False
        self.conditions.append(f"l.code IN ({','.join('?' * len(langs))})")
        self.params.extend(langs)
        return True

    def equals(self, column: str, value: object) -> None:
        self.conditions.append(f"{column} = ?")
        self.params.append(value)

    def sql(self) -> str:
        return " WHERE " + " AND ".join(self.conditions) if self.conditions else ""


# ---------------------------------------------------------------------------
# Domain model
# ---------------------------------------------------------------------------


class _Item:
    """Something with a rowid in a Cygnet database."""

    __slots__ = ("_rowid", "_db")

    def __init__(self, rowid: int, db: Cygnet) -> None:
        self._rowid = rowid
        self._db = db

    @property
    def id(self) -> int:
        """The rowid in the database (stable within one release only)."""
        return self._rowid

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        assert isinstance(other, _Item)
        return self._rowid == other._rowid and self._db is other._db

    def __hash__(self) -> int:
        return hash((type(self).__name__, self._rowid))


class _Related(_Item):
    """Shared relation queries of concepts and senses."""

    __slots__ = ()
    _table = ""

    def _make(self, rowid: int) -> Any:
        raise NotImplementedError  # pragma: no cover

    def _relation_rows(self, type: str | None) -> list[tuple[int, RelationType, bool]]:
        """(other rowid, relation type, inverse) for each relation, both ways."""
        params: dict[str, object] = {"id": self._rowid}
        if type is None:
            where = ""
        else:
            self._db._relation_type(type)  # raises for an unknown type
            where, params["type"] = _SQL_SUBTREE_WHERE, type
        sql = _SQL_RELATIONS.format(table=self._table, where=where)
        types = self._db._relation_types_by_rowid()
        rows = []
        for row in self._db._storage.execute(sql, params):
            rel = types[int(row["type_rowid"])]
            rows.append((int(row["other"]), rel, bool(row["inverse"]) and not rel.symmetric))
        return rows

    def related(self, type: str, inverse: bool = False) -> list[Any]:
        """The concepts (or senses) related to this one by ``type``.

        ``type`` is any name of the relation registry (``relation_types()``).
        A type covers its subtypes: ``"meronym_of"`` includes
        ``"part_meronym_of"``, ``"member_meronym_of"``, ... and the untyped
        ``"meronym_of"`` relations, while ``"part_meronym_of"`` is only itself.

        Args:
            type: A relation type, read as "self type result":
                ``dog.related("class_hyponym_of")`` gives ``[animal]``.
            inverse: Read the relation the other way round ("result type
                self"): ``animal.related("class_hyponym_of", inverse=True)``
                gives ``[dog, ...]``.  A symmetric relation is the same
                either way.

        Raises:
            ValueError: If ``type`` is not a relation type.
        """
        seen: dict[int, None] = {}
        for other, rel, inv in self._relation_rows(type):
            if rel.symmetric or inv == inverse:
                seen.setdefault(other)
        return [self._make(rowid) for rowid in seen]

    def relations(self, type: str | None = None) -> list[Relation]:
        """All relations of this concept (or sense), in both directions.

        Args:
            type: Only relations of this type and its subtypes.

        Returns:
            One :class:`Relation` per stored relation, as seen from here.
        """
        return [
            Relation(rel.name, self._make(other), inv)
            for other, rel, inv in self._relation_rows(type)
        ]


class Concept(_Related):
    """A meaning, shared across languages, with one class."""

    __slots__ = ("_index", "_ili", "_class")
    _table = "concept_relations"

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(int(row["rowid"]), db)
        self._index = str(row["cid"])
        self._ili: str | None = row["ili"]
        self._class = Class(row["class"])

    def __repr__(self) -> str:
        return f"Concept(id={self._rowid}, ili={self._ili!r}, class_={self._class.value!r})"

    def _make(self, rowid: int) -> Concept:
        return self._db._concept_by_rowid(rowid)

    @property
    def ili(self) -> str | None:
        """The concept's ILI (``"i46360"``), or ``None`` for a concept of one wordnet."""
        return self._ili

    @property
    def class_(self) -> Class:
        """The concept's class (``Class.NOUN``, ...)."""
        return self._class

    @property
    def index(self) -> str:
        """The concept's Cygnet index, stable across builds: ``"cili.i46360"``
        for a concept with an ILI, else its id in its wordnet's .cyg file
        (``"<wordnet>.<synset id>"``, or the shared concept of a
        multi-lexicon release)."""
        return self._index

    def glosses(self, langs: Langs = None) -> list[Gloss]:
        """The glosses of this concept, by language code (at most one per language)."""
        langs = self._db._check_langs(langs)
        sql, params = _SQL_GLOSSES, [self._rowid]
        if langs:
            sql += f" AND l.code IN ({','.join('?' * len(langs))})"
            params.extend(langs)  # type: ignore[arg-type]
        rows = self._db._storage.execute(sql + " ORDER BY l.code", params).fetchall()
        return [Gloss(row, self._db) for row in rows]

    def gloss(self, lang: str = "en") -> Gloss | None:
        """The gloss of this concept in ``lang``, or ``None`` if it has none."""
        glosses = self.glosses(lang)
        return glosses[0] if glosses else None

    def senses(self, langs: Langs = None) -> list[Sense]:
        """The senses of this concept, optionally only in the given language(s)."""
        return self._db._senses(_Filter(), langs, concept=self._rowid)

    def lexemes(self, langs: Langs = None) -> list[Lexeme]:
        """The lexemes with a sense of this concept, optionally only in the given language(s)."""
        return self._db._lexemes(_Filter(), langs, concept=self._rowid)

    @property
    def is_core(self) -> bool:
        """Whether this is one of the ~5,000 core concepts."""
        return self._db._storage.execute(_SQL_CORE, (self._rowid,)).fetchone() is not None

    def pictograms(self) -> list[int]:
        """The ARASAAC pictogram ids of this concept (https://arasaac.org):
        none, or the one the build gave it."""
        rows = self._db._storage.execute(_SQL_PICTOGRAMS, (self._rowid,)).fetchall()
        return [int(row[0]) for row in rows]

    # --- relations: "X class_hyponym_of Y" makes Y a hypernym of X, and
    # "X part_meronym_of Y" makes X a part of Y, so Y a holonym of X.

    def hypernyms(self) -> list[Concept]:
        """More general concepts: ``hyponym_of``, class and instance hyponymy included."""
        return self.related("hyponym_of")

    def hyponyms(self) -> list[Concept]:
        """More specific concepts: the inverse of ``hyponym_of`` and its subtypes."""
        return self.related("hyponym_of", inverse=True)

    def class_hypernyms(self) -> list[Concept]:
        """The concepts this is a class hyponym of (``class_hyponym_of``)."""
        return self.related("class_hyponym_of")

    def class_hyponyms(self) -> list[Concept]:
        """The class hyponyms of this concept."""
        return self.related("class_hyponym_of", inverse=True)

    def instance_hypernyms(self) -> list[Concept]:
        """The concepts this is an instance of (``instance_hyponym_of``)."""
        return self.related("instance_hyponym_of")

    def instance_hyponyms(self) -> list[Concept]:
        """The instances of this concept."""
        return self.related("instance_hyponym_of", inverse=True)

    def holonyms(self) -> list[Concept]:
        """The wholes this is a part, member, ... of (``meronym_of`` and its subtypes)."""
        return self.related("meronym_of")

    def meronyms(self) -> list[Concept]:
        """The parts, members, ... of this concept (``meronym_of`` and its subtypes, inverted)."""
        return self.related("meronym_of", inverse=True)

    def part_holonyms(self) -> list[Concept]:
        """The wholes this is a part of (``part_meronym_of``)."""
        return self.related("part_meronym_of")

    def part_meronyms(self) -> list[Concept]:
        """The parts of this concept."""
        return self.related("part_meronym_of", inverse=True)

    def member_holonyms(self) -> list[Concept]:
        """The groups this is a member of (``member_meronym_of``)."""
        return self.related("member_meronym_of")

    def member_meronyms(self) -> list[Concept]:
        """The members of this concept."""
        return self.related("member_meronym_of", inverse=True)

    def substance_holonyms(self) -> list[Concept]:
        """What this is a substance of (``substance_meronym_of``)."""
        return self.related("substance_meronym_of")

    def substance_meronyms(self) -> list[Concept]:
        """The substances this concept is made of."""
        return self.related("substance_meronym_of", inverse=True)

    def location_holonyms(self) -> list[Concept]:
        """The places this is a location in (``location_meronym_of``)."""
        return self.related("location_meronym_of")

    def location_meronyms(self) -> list[Concept]:
        """The locations in this concept."""
        return self.related("location_meronym_of", inverse=True)

    def portion_holonyms(self) -> list[Concept]:
        """What this is a portion of (``portion_meronym_of``)."""
        return self.related("portion_meronym_of")

    def portion_meronyms(self) -> list[Concept]:
        """The portions of this concept."""
        return self.related("portion_meronym_of", inverse=True)

    def opposites(self) -> list[Concept]:
        """Opposite concepts (``opposite`` and its subtypes; symmetric)."""
        return self.related("opposite")

    def similar(self) -> list[Concept]:
        """Similar concepts (``similar``; symmetric)."""
        return self.related("similar")

    def see_also(self) -> list[Concept]:
        """Related concepts (``see_also``; symmetric)."""
        return self.related("see_also")

    def causes(self) -> list[Concept]:
        """What this concept causes (``causes``)."""
        return self.related("causes")

    def caused_by(self) -> list[Concept]:
        """What causes this concept."""
        return self.related("causes", inverse=True)

    def entails(self) -> list[Concept]:
        """What this concept entails (``entails``)."""
        return self.related("entails")

    def entailed_by(self) -> list[Concept]:
        """What entails this concept."""
        return self.related("entails", inverse=True)


class Sense(_Related):
    """A lexeme in one of its meanings: a pairing of a lexeme and a concept."""

    __slots__ = ("_lexeme_rowid", "_concept_rowid", "_sense_index", "_lang")
    _table = "sense_relations"

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(int(row["rowid"]), db)
        self._lexeme_rowid = int(row["lexeme_rowid"])
        self._concept_rowid = int(row["concept_rowid"])
        self._sense_index = int(row["sense_index"] or 1)
        self._lang = str(row["lang"])

    def __repr__(self) -> str:
        return f"Sense(id={self._rowid})"

    def _make(self, rowid: int) -> Sense:
        return self._db._sense_by_rowid(rowid)

    @property
    def index(self) -> str:
        """The sense's id in the database, as a string."""
        return str(self._rowid)

    @property
    def sense_index(self) -> int:
        """The sense's number among its lemma's senses of its class (bank₁, bank₂, ...)."""
        return self._sense_index

    @property
    def class_(self) -> Class:
        """The class of the sense's concept."""
        return self.concept().class_

    @property
    def lang(self) -> str:
        """The language code of the sense's lexeme."""
        return self._lang

    def concept(self) -> Concept:
        """The concept of this sense (the signified)."""
        return self._db._concept_by_rowid(self._concept_rowid)

    def lexeme(self) -> Lexeme:
        """The lexeme of this sense (the signifier)."""
        return self._db._lexeme_by_rowid(self._lexeme_rowid)

    @property
    def lemma(self) -> str:
        """The lemma of the sense's lexeme."""
        return self.lexeme().lemma

    def examples(self) -> list[AnnotatedString]:
        """Example sentences of this sense, with their sense annotations."""
        rows = self._db._storage.execute(_SQL_EXAMPLES, (self._rowid,)).fetchall()
        examples: dict[int, AnnotatedString] = {}
        for row in rows:
            example = examples.get(int(row["rowid"]))
            if example is None:
                example = AnnotatedString(str(row["example"]), str(row["lang"]), [], self._db)
                examples[int(row["rowid"])] = example
            example._offsets.append(
                (int(row["sense_rowid"]), int(row["start_offset"]), int(row["end_offset"]))
            )
        return list(examples.values())

    def antonyms(self) -> list[Sense]:
        """Antonymous senses (``antonym`` and its subtypes; symmetric)."""
        return self.related("antonym")

    def see_also(self) -> list[Sense]:
        """Related senses (``see_also``; symmetric)."""
        return self.related("see_also")


class Lexeme(_Item):
    """A word of one language, with its wordforms.  No two lexemes have the
    same language and wordforms; a lexeme's senses may have concepts of
    several classes."""

    __slots__ = ("_index", "_lang", "_lemma")

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(int(row["rowid"]), db)
        self._index = str(row["lid"])
        self._lang = str(row["lang"])
        self._lemma = str(row["lemma"]) if row["lemma"] is not None else ""

    def __repr__(self) -> str:
        return f"Lexeme(id={self._rowid}, lemma={self._lemma!r}, lang={self._lang!r})"

    @property
    def index(self) -> str:
        """The lexeme's Cygnet index, made from its data: ``"en:dog"``, with
        ``~`` and a hash of its variants when another lexeme of the language
        has the same lemma (``"en:colour~1a2b3c4d"``)."""
        return self._index

    @property
    def lang(self) -> str:
        """The language code of this lexeme."""
        return self._lang

    @property
    def lemma(self) -> str:
        """The citation form of this lexeme."""
        return self._lemma

    @property
    def class_(self) -> Class | None:
        """The class of its first sense's concept (``None`` if it has no
        senses).  A lexeme whose senses have concepts of several classes has
        several; this gives one."""
        row = self._db._storage.execute(_SQL_LEXEME_CLASS, (self._rowid,)).fetchone()
        return Class(row[0]) if row else None

    def wordforms(self) -> list[Wordform]:
        """The wordforms of this lexeme, lemma first."""
        rows = self._db._storage.execute(_SQL_WORDFORMS, (self._rowid,)).fetchall()
        return [Wordform(row, self._db) for row in rows]

    def all_forms(self) -> list[str]:
        """The written forms of this lexeme, lemma first."""
        return [wordform.form for wordform in self.wordforms()]

    def senses(self) -> list[Sense]:
        """The senses of this lexeme, in sense-index order."""
        return self._db._senses(_Filter(), None, lexeme=self._rowid)

    def concepts(self) -> list[Concept]:
        """The concepts of this lexeme's senses, in sense-index order."""
        return [sense.concept() for sense in self.senses()]


class Wordform(_Item):
    """A written form of a lexeme: its lemma (rank 0) or a variant."""

    __slots__ = ("_form", "_normalized_form", "_rank")

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(int(row["rowid"]), db)
        self._form = str(row["form"])
        self._normalized_form: str | None = row["normalized_form"]
        self._rank = int(row["rank"] if row["rank"] is not None else 1)

    def __repr__(self) -> str:
        return f"Wordform({self._form!r})"

    @property
    def form(self) -> str:
        """The written form."""
        return self._form

    @property
    def normalized_form(self) -> str | None:
        """The form as Cygnet's search folds it (lower case), if stored."""
        return self._normalized_form

    @property
    def rank(self) -> int:
        """0 for the lemma, higher for variants."""
        return self._rank

    @property
    def is_lemma(self) -> bool:
        """Whether this is the lexeme's lemma."""
        return self._rank == 0

    def pronunciations(self) -> list[Pronunciation]:
        """The pronunciations of this wordform."""
        rows = self._db._storage.execute(_SQL_PRONUNCIATIONS, (self._rowid,)).fetchall()
        return [Pronunciation(str(r[0]), r[1], r[2]) for r in rows]


class AnnotatedString:
    """A text (an example or a gloss) whose spans may be tagged with senses."""

    __slots__ = ("_text", "_lang", "_offsets", "_db")

    def __init__(
        self, text: str, lang: str, offsets: list[tuple[int, int, int]], db: Cygnet
    ) -> None:
        self._text = text
        self._lang = lang
        self._offsets = offsets
        self._db = db

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._text!r})"

    def __str__(self) -> str:
        return self._text

    @property
    def text(self) -> str:
        """The plain text."""
        return self._text

    @property
    def lang(self) -> str:
        """The language code of the text."""
        return self._lang

    def sense_offsets(self) -> list[tuple[Sense, int, int]]:
        """The sense-tagged spans: ``(sense, start, end)``, with ``text[start:end]``
        the tagged token."""
        return [(self._db._sense_by_rowid(s), start, end) for s, start, end in self._offsets]


class Gloss(AnnotatedString):
    """The gloss (definition) of a concept in one language."""

    __slots__ = ("_rowid", "_truncated", "_translated_from", "_loaded")

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(str(row["gloss"]), str(row["lang"]), [], db)
        self._rowid = int(row["rowid"])
        self._truncated = bool(row["truncated"])
        self._translated_from: str | None = row["translated_from"]
        self._loaded = False

    @property
    def truncated(self) -> bool:
        """Whether the source wordnet cut this gloss short."""
        return self._truncated

    @property
    def translated_from(self) -> str | None:
        """The language code this gloss was machine-translated from, or ``None``."""
        return self._translated_from

    def sense_offsets(self) -> list[tuple[Sense, int, int]]:
        if not self._loaded:
            rows = self._db._storage.execute(_SQL_GLOSS_ANNOTATIONS, (self._rowid,)).fetchall()
            self._offsets = [(int(r[0]), int(r[1]), int(r[2])) for r in rows]
            self._loaded = True
        return super().sense_offsets()


# ---------------------------------------------------------------------------
# Cygnet client (top-level entry point)
# ---------------------------------------------------------------------------


class Cygnet:
    """Top-level access point for querying the Cygnet database.

    The database is resolved from an explicit ``db_path``, the ``CYG_DB``
    environment variable or the per-user cache directory, and downloaded
    on first use.  It must have schema version 2.

    Args:
        db_path: Path to a ``cygnet.db`` file.
        download: When ``True`` (default) a missing database is downloaded.
            Set to ``False`` to require an existing file.
        version: The release tag (e.g. ``"2026.12.20"``) to use; by default
            the newest.

    Raises:
        DatabaseError: If the database is missing, invalid or of another
            schema version.

    Example:
        >>> from cyg import Cygnet
        >>> db = Cygnet()
        >>> dog = db.concepts(form="dog", langs="en", class_="noun")[0]
        >>> dog.hypernyms()
        [Concept(id=..., ili='i46360', class_='noun')]
    """

    def __init__(
        self,
        db_path: str | None = None,
        *,
        download: bool = True,
        version: str | None = None,
    ) -> None:
        self._storage = Storage(db_path=db_path, download=download, version=version)
        self._lang_codes: frozenset[str] | None = None
        self._rel_types: dict[int, RelationType] | None = None
        self._rel_by_name: dict[str, RelationType] = {}

    def __repr__(self) -> str:
        return f"Cygnet(storage={self._storage!r})"

    @property
    def db_path(self) -> str:
        """The path of the local database file."""
        return str(self._storage.path)

    @property
    def build_version(self) -> str:
        """The build of the database (``build_info.version``, e.g. ``"20261215093000"``)."""
        return str(self._storage.execute("SELECT version FROM build_info").fetchone()[0])

    @property
    def schema_version(self) -> int:
        """The database schema version (always 2 for this version of cyg)."""
        return SCHEMA_VERSION

    @property
    def release(self) -> str | None:
        """The release tag of the database, if it was downloaded."""
        return self._storage.release

    def upgrade(self, version: str | None = None) -> str:
        """Install the newest release (or ``version``) and switch to it.

        Returns:
            The release tag now in use.
        """
        tag = self._storage.upgrade(version)
        self._lang_codes = None
        self._rel_types = None
        return tag

    # --- lookups used by the model

    def _check_langs(self, langs: Langs) -> list[str] | None:
        codes = _lang_list(langs)
        if codes:
            if self._lang_codes is None:
                rows = self._storage.execute("SELECT code FROM languages").fetchall()
                self._lang_codes = frozenset(str(row[0]) for row in rows)
            for code in codes:
                if code not in self._lang_codes:
                    raise ValueError(f"Invalid language code: {code!r}")
        return codes

    def _relation_types_by_rowid(self) -> dict[int, RelationType]:
        if self._rel_types is None:
            rows = self._storage.execute(_SQL_RELATION_TYPES).fetchall()
            self._rel_types = {
                int(r["rowid"]): RelationType(str(r["type"]), r["parent"], bool(r["symmetric"]))
                for r in rows
            }
            self._rel_by_name = {t.name: t for t in self._rel_types.values()}
        return self._rel_types

    def _relation_type(self, name: str) -> RelationType:
        self._relation_types_by_rowid()
        try:
            return self._rel_by_name[name]
        except KeyError:
            raise ValueError(
                f"Unknown relation type {name!r}; see Cygnet.relation_types()"
            ) from None

    def _concept_by_rowid(self, rowid: int) -> Concept:
        row = self._storage.execute(_SQL_CONCEPT_BY_ROWID, (rowid,)).fetchone()
        if row is None:
            raise LookupError(f"No concept with id {rowid}")
        return Concept(row, self)

    def _sense_by_rowid(self, rowid: int) -> Sense:
        row = self._storage.execute(_SQL_SENSE_BY_ROWID, (rowid,)).fetchone()
        if row is None:
            raise LookupError(f"No sense with id {rowid}")
        return Sense(row, self)

    def _lexeme_by_rowid(self, rowid: int) -> Lexeme:
        row = self._storage.execute(_SQL_LEXEME_BY_ROWID, (rowid,)).fetchone()
        if row is None:
            raise LookupError(f"No lexeme with id {rowid}")
        return Lexeme(row, self)

    def _senses(
        self,
        flt: _Filter,
        langs: Langs,
        *,
        class_: ClassArg = None,
        concept: int | None = None,
        lexeme: int | None = None,
    ) -> list[Sense]:
        cls = _to_class(class_)
        joins = " JOIN wordforms f ON f.lexeme_rowid = x.rowid" if flt.conditions else ""
        flt.langs(self._check_langs(langs))
        if cls is not None:
            joins += " JOIN concepts c ON c.rowid = s.concept_rowid"
            flt.equals("c.class", cls.value)
        if concept is not None:
            flt.equals("s.concept_rowid", concept)
        if lexeme is not None:
            flt.equals("s.lexeme_rowid", lexeme)
        sql = (
            f"SELECT DISTINCT {_SENSE_COLUMNS} FROM senses s"
            " JOIN lexemes x ON x.rowid = s.lexeme_rowid"
            " JOIN languages l ON l.rowid = x.language_rowid"
            f"{joins}{flt.sql()} ORDER BY s.sense_number, s.rowid"
        )
        return [Sense(row, self) for row in self._storage.execute(sql, flt.params)]

    def _lexemes(
        self,
        flt: _Filter,
        langs: Langs,
        *,
        class_: ClassArg = None,
        concept: int | None = None,
    ) -> list[Lexeme]:
        cls = _to_class(class_)
        joins = " JOIN wordforms f ON f.lexeme_rowid = x.rowid" if flt.conditions else ""
        flt.langs(self._check_langs(langs))
        if cls is not None or concept is not None:
            joins += " JOIN senses s ON s.lexeme_rowid = x.rowid"
        if cls is not None:
            joins += " JOIN concepts c ON c.rowid = s.concept_rowid"
            flt.equals("c.class", cls.value)
        if concept is not None:
            flt.equals("s.concept_rowid", concept)
        sql = (
            f"SELECT DISTINCT {_LEXEME_COLUMNS} FROM lexemes x"
            " JOIN languages l ON l.rowid = x.language_rowid"
            f"{joins}{flt.sql()} ORDER BY x.rowid"
        )
        return [Lexeme(row, self) for row in self._storage.execute(sql, flt.params)]

    # --- public queries

    def concepts(
        self,
        form: str | None = None,
        langs: Langs = None,
        class_: ClassArg = None,
        startswith: str | None = None,
        contains: str | None = None,
    ) -> list[Concept]:
        """Find concepts, by their lexemes' forms and languages and by class.

        Args:
            form: A written form (exact, case-sensitive match) of one of the
                concept's lexemes.
            langs: A language code or codes the lexeme must be in.
            class_: The concept's class (``"noun"`` or ``Class.NOUN``, ...).
            startswith: A prefix of a written form.
            contains: A substring of a written form.

        Raises:
            ValueError: For an unknown language code or class.
        """
        cls = _to_class(class_)
        flt = _Filter()
        joins = ""
        has_forms = flt.forms("f", form, startswith, contains)
        codes = self._check_langs(langs)
        if has_forms or codes:
            joins = (
                " JOIN senses s ON s.concept_rowid = c.rowid"
                " JOIN lexemes x ON x.rowid = s.lexeme_rowid"
            )
            if has_forms:
                joins += " JOIN wordforms f ON f.lexeme_rowid = x.rowid"
            if flt.langs(codes):
                joins += " JOIN languages l ON l.rowid = x.language_rowid"
        if cls is not None:
            flt.equals("c.class", cls.value)
        sql = (
            f"SELECT DISTINCT {_CONCEPT_COLUMNS} FROM concepts c{joins}{flt.sql()} ORDER BY c.rowid"
        )
        return [Concept(row, self) for row in self._storage.execute(sql, flt.params)]

    def concept(self, ili: str) -> Concept | None:
        """The concept with the ILI ``ili`` (``"i46360"``), or ``None``."""
        row = self._storage.execute(_SQL_CONCEPT_BY_ILI, (ili,)).fetchone()
        return Concept(row, self) if row is not None else None

    def senses(
        self,
        form: str | None = None,
        langs: Langs = None,
        class_: ClassArg = None,
        startswith: str | None = None,
        contains: str | None = None,
    ) -> list[Sense]:
        """Find senses, by their lexemes' forms and languages and by class
        (arguments as for :meth:`concepts`)."""
        flt = _Filter()
        flt.forms("f", form, startswith, contains)
        return self._senses(flt, langs, class_=class_)

    def lexemes(
        self,
        form: str | None = None,
        langs: Langs = None,
        class_: ClassArg = None,
        startswith: str | None = None,
        contains: str | None = None,
    ) -> list[Lexeme]:
        """Find lexemes, by their forms, language and class (arguments as
        for :meth:`concepts`)."""
        flt = _Filter()
        flt.forms("f", form, startswith, contains)
        return self._lexemes(flt, langs, class_=class_)

    def langs(self) -> dict[str, str | None]:
        """The languages of the database: a dict from language code to name."""
        rows = self._storage.execute("SELECT code, name FROM languages ORDER BY code")
        return {str(row[0]): row[1] for row in rows}

    def relation_types(self) -> list[RelationType]:
        """The relation types, parents before their subtypes."""
        return list(self._relation_types_by_rowid().values())

    def resources(self) -> list[Resource]:
        """The resources merged into this database, with their licences."""
        return [Resource(*row) for row in self._storage.execute(_SQL_RESOURCES)]

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._storage.close()

    def __enter__(self) -> Cygnet:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


__all__: Sequence[str] = (
    "AnnotatedString",
    "Class",
    "Concept",
    "Cygnet",
    "Gloss",
    "Lexeme",
    "Pronunciation",
    "Relation",
    "RelationType",
    "Resource",
    "Sense",
    "Wordform",
)

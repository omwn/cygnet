"""Core implementation: the Cygnet client, the domain model and its SQL.

The vocabulary is the Cygnet paper's (Maudslay & Bond, LREC 2026): a
**concept** is a meaning shared across languages and has one class, its
**pos**; a **lexeme** is a word of one language, written as one or more
**wordforms**; a **sense** pairs a lexeme with a concept; a concept has
**glosses** (at most one per language) and a sense has **examples**.
Concepts are linked by **concept relations**, senses by **sense
relations**.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Sequence
from enum import Enum
from typing import Any, NamedTuple, Union

from .storage import SCHEMA_VERSION, Storage


class Class(str, Enum):
    """The class of a concept (and so of its senses), given as ``pos``: the
    Cygnet paper's ontological categories, with the closed classes of
    WN-LMF 2026.

    The members are strings, so ``concept.pos == "noun"`` holds.

    Attributes:
        NOUN: A noun.
        VERB: A verb.
        ADJ: An adjective.
        ADV: An adverb.
        ADP: An adposition (a preposition or postposition).
        CCONJ: A coordinating conjunction.
        SCONJ: A subordinating conjunction.
        NREF: A non-referential word.
        NUM: A numeral.
        DET: A determiner.
        PROPN: A proper noun.
        AUX: An auxiliary.
        PRON: A pronoun.
        PART: A particle.
        PUNCT: Punctuation.
        SYM: A symbol.
        PHRASE: A phrase.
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
PosArg = Union[Class, str, None]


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
    target: Concept | Sense
    inverse: bool


class Pronunciation(NamedTuple):
    """A pronunciation of a wordform.

    Attributes:
        pronunciation: The pronunciation, as its wordnet writes it (often IPA).
        variety: The variety it is of (a region or dialect, e.g. ``"GB"``), or ``None``.
        audio: The URL or file name of a recording, or ``None``.
    """

    pronunciation: str
    variety: str | None
    audio: str | None


class Resource(NamedTuple):
    """A resource (wordnet, CILI, machine-translated glosses) merged into Cygnet.

    Attributes:
        code: Its code, e.g. ``"oewn"`` or ``"cili"``.
        version: Its version.
        label: Its name.
        lang: The language code of a wordnet of one language, else ``None``.
        url: Its home page.
        citation: How to cite it.
        licence: Its licence, e.g. ``"CC BY 4.0"``.
        licence_url: The URL of its licence.
        email: Its contact address.
        concept_count: The number of concepts it gives.
        sense_count: The number of senses it gives.
    """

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
# Normalised forms
# ---------------------------------------------------------------------------

# The combining marks the build strips (cygnet_build.merge._COMBINING_RE).
_COMBINING_RE = re.compile("[̀-ͯ᷀-᷿⃐-⃿︠-︯]")
# The highest code point, and the surrogates (which SQLite cannot store).
_MAX_CHAR = 0x10FFFF
_SURROGATES = (0xD800, 0xDFFF)


def _normalise(text: str) -> str:
    """``text`` as the build writes ``wordforms.normalised_form``: lower case,
    without accents (``cygnet_build.merge``: ``remove_accents(form.lower())``)."""
    text = text.lower()
    if text.isascii():
        return text
    return _COMBINING_RE.sub("", unicodedata.normalize("NFD", text))


def _safe_prefix(prefix: str) -> str:
    """A prefix of the normalised form of every form that starts with ``prefix``.

    ``_normalise(prefix)`` is not always one: lower-casing a final capital
    sigma gives ``ς`` or ``σ`` by what follows it, and combining marks that
    follow may be reordered with the prefix's last ones.  So the result
    stops before the first ``ς`` and drops trailing combining marks.
    """
    key = _normalise(prefix)
    sigma = key.find("ς")
    if sigma >= 0:
        key = key[:sigma]
    while key and unicodedata.combining(key[-1]):
        key = key[:-1]
    return key


def _successor(key: str) -> str | None:
    """The least string greater than every string that starts with ``key``,
    or ``None`` if there is none (``key`` is empty or all U+10FFFF)."""
    while key:
        last = ord(key[-1])
        if last < _MAX_CHAR:
            following = last + 1
            if _SURROGATES[0] <= following <= _SURROGATES[1]:
                following = _SURROGATES[1] + 1
            return key[:-1] + chr(following)
        key = key[:-1]
    return None


def _glob_escape(text: str) -> str:
    """``text`` with ``[`` escaped for GLOB; ``*`` and ``?`` stay wildcards."""
    return text.replace("[", "[[]")


def _like_escape(text: str) -> str:
    """``text`` as a LIKE pattern matching it literally (with ``ESCAPE '\\'``)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _literal_prefix(pattern: str) -> str:
    """The part of a wildcard pattern before its first ``*`` or ``?``."""
    match = re.search(r"[*?]", pattern)
    return pattern[: match.start()] if match else pattern


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_CONCEPT_COLUMNS = (
    "c.rowid AS rowid, c.id AS cid, c.ili AS ili, c.class AS class, "
    "c.core AS core, c.arasaac_id AS arasaac_id"
)
_LEMMA = (
    "(SELECT f0.form FROM wordforms f0 WHERE f0.lexeme_rowid = x.rowid "
    "ORDER BY f0.rank, f0.rowid LIMIT 1) AS lemma"
)
# A sense's index: the stored senses.id where the database has it, else
# computed from its lexeme's and concept's (Cygnet._execute fills it in).
_SENSE_INDEX = "@sense_index@"
_SENSE_INDEX_STORED = "s.id"
_SENSE_INDEX_COMPUTED = "(x.id || '::' || c.id)"
# A sense row carries what its properties need: no query per sense.
_SENSE_COLUMNS = (
    "s.rowid AS rowid, s.lexeme_rowid AS lexeme_rowid, s.concept_rowid AS concept_rowid, "
    f"s.sense_number AS sense_number, l.code AS lang, {_SENSE_INDEX} AS sid, "
    f"c.class AS class, {_LEMMA}"
)
_SENSE_JOINS = (
    " JOIN lexemes x ON x.rowid = s.lexeme_rowid"
    " JOIN languages l ON l.rowid = x.language_rowid"
    " JOIN concepts c ON c.rowid = s.concept_rowid"
)
_LEXEME_COLUMNS = f"x.rowid AS rowid, x.id AS lid, l.code AS lang, {_LEMMA}"

_SQL_CONCEPT_BY = f"SELECT {_CONCEPT_COLUMNS} FROM concepts c WHERE c.{{column}} = ?"
_SQL_SENSE_BY_INDEX = f"SELECT {_SENSE_COLUMNS} FROM senses s{_SENSE_JOINS} WHERE s.id = ?"
_SQL_SENSE_BY_PAIR = (
    f"SELECT {_SENSE_COLUMNS} FROM senses s{_SENSE_JOINS} WHERE x.id = ? AND c.id = ?"
)
_SQL_LEXEME_BY = f"""
    SELECT {_LEXEME_COLUMNS}
    FROM lexemes x JOIN languages l ON l.rowid = x.language_rowid
    WHERE x.{{column}} = ?
"""

_SQL_LEXEME_CONCEPTS = f"""
    SELECT {_CONCEPT_COLUMNS}
    FROM senses s JOIN concepts c ON c.rowid = s.concept_rowid
    WHERE s.lexeme_rowid = ? ORDER BY s.sense_number, s.rowid
"""

_SQL_LEXEME_POS = """
    SELECT c.class FROM senses s JOIN concepts c ON c.rowid = s.concept_rowid
    WHERE s.lexeme_rowid = ? ORDER BY s.sense_number, s.rowid
"""

_SQL_WORDFORMS = """
    SELECT rowid, form, normalised_form, rank FROM wordforms
    WHERE lexeme_rowid = ? ORDER BY rank, rowid
"""

_SQL_PRONUNCIATIONS = """
    SELECT pronunciation, variety, audio FROM pronunciations
    WHERE wordform_rowid = ? ORDER BY rowid
"""

_SQL_GLOSSES = """
    SELECT g.rowid AS rowid, g.concept_rowid AS concept_rowid, g.gloss AS gloss,
           l.code AS lang, tf.code AS translated_from, g.truncated AS truncated
    FROM glosses g
    JOIN languages l ON l.rowid = g.language_rowid
    LEFT JOIN languages tf ON tf.rowid = g.translated_from_rowid
"""

_SQL_GLOSS_ANNOTATIONS = f"""
    SELECT {_SENSE_COLUMNS}, a.start_offset AS start_offset, a.end_offset AS end_offset
    FROM gloss_annotations a
    JOIN senses s ON s.rowid = a.sense_rowid{_SENSE_JOINS}
    WHERE a.gloss_rowid = ?
    ORDER BY a.start_offset, a.end_offset, a.rowid
"""

# An example belongs to the senses its annotations name; each example comes
# with all its annotations (those of other senses too), with their senses.
_SQL_EXAMPLES = f"""
    SELECT e.rowid AS example_rowid, e.example AS example, {_SENSE_COLUMNS},
           a.start_offset AS start_offset, a.end_offset AS end_offset
    FROM examples e
    JOIN example_annotations a ON a.example_rowid = e.rowid
    JOIN senses s ON s.rowid = a.sense_rowid{_SENSE_JOINS}
    WHERE {{where}}
    ORDER BY e.rowid, a.start_offset, a.end_offset, a.rowid
"""

# Relations are stored once: a symmetric one with source < target, any other
# in the direction its name reads.  Both columns are read; a relation found
# through target_rowid is an inverse unless its type is symmetric.  The item
# at the other end is joined in, so that one query gives every relation.
_SQL_RELATIONS = """
    SELECT {columns}, rel.type_rowid AS type_rowid, rel.inverse AS inverse
    FROM (
        SELECT r.target_rowid AS other, r.type_rowid AS type_rowid, 0 AS inverse, r.rowid AS r
        FROM {table} r WHERE r.source_rowid = :id
        UNION ALL
        SELECT r.source_rowid, r.type_rowid, 1, r.rowid
        FROM {table} r WHERE r.target_rowid = :id
    ) rel
    {joins}
    {where}
    ORDER BY rel.other, rel.type_rowid, rel.r
"""
# A type and every type below it in the registry's hierarchy.
_SQL_SUBTREE_WHERE = """
    WHERE rel.type_rowid IN (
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

#: The separator of a sense's index: ``"<lexeme index>::<concept index>"``.
#: A concept index never contains it (it is an XML id, without colons); a
#: lemma may, so an index is split at its last one.
SENSE_INDEX_SEPARATOR = "::"
_ILI_RE = re.compile(r"i\d+")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _lang_list(langs: Langs) -> list[str] | None:
    if langs is None:
        return None
    return [langs] if isinstance(langs, str) else list(langs)


def _to_pos(value: PosArg) -> Class | None:
    if value is None:
        return None
    try:
        return Class(value)
    except ValueError:
        names = ", ".join(c.value for c in Class)
        raise ValueError(f"Invalid pos {value!r}; the classes are: {names}") from None


def _in(column: str, values: Sequence[object]) -> str:
    return f"{column} IN ({','.join('?' * len(values))})"


class _Filter:
    """WHERE conditions (and the joins they need) for a search."""

    def __init__(self) -> None:
        self.conditions: list[str] = []
        self.params: list[object] = []

    def _add(self, condition: str, *params: object) -> None:
        self.conditions.append(condition)
        self.params.extend(params)

    def _prefix_range(self, alias: str, key: str) -> None:
        """Forms whose normalised form starts with ``key``: an index range."""
        self._add(f"{alias}.normalised_form >= ?", key)
        upper = _successor(key)
        if upper is not None:
            self._add(f"{alias}.normalised_form < ?", upper)

    def forms(
        self,
        alias: str,
        form: str | None,
        startswith: str | None,
        contains: str | None,
        pattern: str | None,
        normalised: bool,
    ) -> bool:
        """Conditions on the wordforms ``alias``; whether any was added.

        Exact and prefix matches (and a pattern's literal prefix) are read
        through the index on ``normalised_form``; a match on ``form`` is
        then checked on the form itself.
        """
        if form is not None:
            if normalised:
                self._add(f"{alias}.normalised_form = ?", _normalise(form))
            else:
                self._add(
                    f"{alias}.normalised_form = ? AND {alias}.form = ?", _normalise(form), form
                )
        if startswith is not None:
            if normalised:
                self._prefix_range(alias, _normalise(startswith))
            else:
                self._prefix_range(alias, _safe_prefix(startswith))
                self._add(f"substr({alias}.form, 1, length(?)) = ?", startswith, startswith)
        if contains is not None:
            column, text = (
                ("normalised_form", _normalise(contains)) if normalised else ("form", contains)
            )
            self._add(f"instr({alias}.{column}, ?) > 0", text)
        if pattern is not None:
            if normalised:
                folded = _normalise(pattern)
                self._prefix_range(alias, _literal_prefix(folded))
                self._add(f"{alias}.normalised_form GLOB ?", _glob_escape(folded))
            else:
                self._prefix_range(alias, _safe_prefix(_literal_prefix(pattern)))
                self._add(f"{alias}.form GLOB ?", _glob_escape(pattern))
        return any(arg is not None for arg in (form, startswith, contains, pattern))

    def langs(self, langs: list[str] | None, column: str = "l.code") -> bool:
        if not langs:
            return False
        self._add(_in(column, langs), *langs)
        return True

    def equals(self, column: str, value: object) -> None:
        self._add(f"{column} = ?", value)

    def sql(self) -> str:
        return " WHERE " + " AND ".join(self.conditions) if self.conditions else ""


# ---------------------------------------------------------------------------
# Domain model
# ---------------------------------------------------------------------------


class _Item:
    """Something with a rowid in a Cygnet database.  The rowid is internal
    (it differs between builds); an item's identifier is its ``index``."""

    __slots__ = ("_rowid", "_db")

    def __init__(self, rowid: int, db: Cygnet) -> None:
        self._rowid = rowid
        self._db = db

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
    _columns = ""
    _joins = ""

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        raise NotImplementedError  # pragma: no cover

    def _relation_rows(self, type: str | None) -> list[tuple[Any, RelationType, bool]]:
        """(other item, relation type, inverse) for each relation, both ways,
        in one query."""
        params: dict[str, object] = {"id": self._rowid}
        if type is None:
            where = ""
        else:
            self._db._relation_type(type)  # raises for an unknown type
            where, params["type"] = _SQL_SUBTREE_WHERE, type
        sql = _SQL_RELATIONS.format(
            columns=self._columns, table=self._table, joins=self._joins, where=where
        )
        types = self._db._relation_types_by_rowid()
        rows = []
        for row in self._db._execute(sql, params):
            rel = types[int(row["type_rowid"])]
            inverse = bool(row["inverse"]) and not rel.symmetric
            rows.append((self.__class__(row, self._db), rel, inverse))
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
        seen: dict[int, Any] = {}
        for other, rel, inv in self._relation_rows(type):
            if rel.symmetric or inv == inverse:
                seen.setdefault(other._rowid, other)
        return list(seen.values())

    def relations(self, type: str | None = None) -> list[Relation]:
        """All relations of this concept (or sense), in both directions.

        Args:
            type: Only relations of this type and its subtypes.

        Returns:
            One :class:`Relation` per stored relation, as seen from here.
        """
        return [Relation(rel.name, other, inv) for other, rel, inv in self._relation_rows(type)]


class Concept(_Related):
    """A meaning, shared across languages, with one class (its ``pos``)."""

    __slots__ = ("_index", "_ili", "_pos", "_core", "_arasaac_id")
    _table = "concept_relations"
    _columns = _CONCEPT_COLUMNS
    _joins = "JOIN concepts c ON c.rowid = rel.other"

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        _Item.__init__(self, int(row["rowid"]), db)
        self._index = str(row["cid"])
        self._ili: str | None = row["ili"]
        self._pos = Class(row["class"])
        self._core = bool(row["core"])
        self._arasaac_id: int | None = row["arasaac_id"]

    def __repr__(self) -> str:
        return f"Concept({self._index!r}, pos={self._pos.value!r})"

    @property
    def ili(self) -> str | None:
        """The concept's ILI (``"i46360"``), or ``None`` for a concept of one wordnet."""
        return self._ili

    @property
    def pos(self) -> Class:
        """The concept's class (``Class.NOUN``, ...)."""
        return self._pos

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
        flt = _Filter()
        flt.equals("g.concept_rowid", self._rowid)
        flt.langs(langs)
        rows = self._db._storage.execute(_SQL_GLOSSES + flt.sql() + " ORDER BY l.code", flt.params)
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
        return self._core

    def pictograms(self) -> list[int]:
        """The ARASAAC pictogram ids of this concept (https://arasaac.org):
        none, or the one the build gave it."""
        return [] if self._arasaac_id is None else [int(self._arasaac_id)]

    # --- relation shortcuts.  Each is related() with one registry type;
    # every type has one, and every asymmetric type one for each direction.
    # "X class_hyponym_of Y" makes Y a hypernym of X; "X part_meronym_of Y"
    # makes X a part of Y, so Y a holonym of X.

    # taxonomy
    def hypernyms(self) -> list[Concept]:
        """The concepts this one is a hyponym of: ``hyponym_of``, with its subtypes."""
        return self.related("hyponym_of")

    def hyponyms(self) -> list[Concept]:
        """The hyponyms of this concept: ``hyponym_of``, with its subtypes, inverted."""
        return self.related("hyponym_of", inverse=True)

    def class_hypernyms(self) -> list[Concept]:
        """The concepts this one is a class hyponym of: ``class_hyponym_of``."""
        return self.related("class_hyponym_of")

    def class_hyponyms(self) -> list[Concept]:
        """The class hyponyms of this concept: ``class_hyponym_of``, inverted."""
        return self.related("class_hyponym_of", inverse=True)

    def instance_hypernyms(self) -> list[Concept]:
        """The concepts this one is an instance of: ``instance_hyponym_of``."""
        return self.related("instance_hyponym_of")

    def instance_hyponyms(self) -> list[Concept]:
        """The instances of this concept: ``instance_hyponym_of``, inverted."""
        return self.related("instance_hyponym_of", inverse=True)

    # parts
    def holonyms(self) -> list[Concept]:
        """The wholes this concept is a part, member, ... of: ``meronym_of``,
        with its subtypes."""
        return self.related("meronym_of")

    def meronyms(self) -> list[Concept]:
        """The parts, members, ... of this concept: ``meronym_of``, with its
        subtypes, inverted."""
        return self.related("meronym_of", inverse=True)

    def part_holonyms(self) -> list[Concept]:
        """The wholes this concept is a part of: ``part_meronym_of``."""
        return self.related("part_meronym_of")

    def part_meronyms(self) -> list[Concept]:
        """The parts of this concept: ``part_meronym_of``, inverted."""
        return self.related("part_meronym_of", inverse=True)

    def member_holonyms(self) -> list[Concept]:
        """The groups this concept is a member of: ``member_meronym_of``."""
        return self.related("member_meronym_of")

    def member_meronyms(self) -> list[Concept]:
        """The members of this concept: ``member_meronym_of``, inverted."""
        return self.related("member_meronym_of", inverse=True)

    def substance_holonyms(self) -> list[Concept]:
        """What this concept is a substance of: ``substance_meronym_of``."""
        return self.related("substance_meronym_of")

    def substance_meronyms(self) -> list[Concept]:
        """The substances this concept is made of: ``substance_meronym_of``, inverted."""
        return self.related("substance_meronym_of", inverse=True)

    def location_holonyms(self) -> list[Concept]:
        """The places this concept is a location in: ``location_meronym_of``."""
        return self.related("location_meronym_of")

    def location_meronyms(self) -> list[Concept]:
        """The locations in this concept: ``location_meronym_of``, inverted."""
        return self.related("location_meronym_of", inverse=True)

    def portion_holonyms(self) -> list[Concept]:
        """What this concept is a portion of: ``portion_meronym_of``."""
        return self.related("portion_meronym_of")

    def portion_meronyms(self) -> list[Concept]:
        """The portions of this concept: ``portion_meronym_of``, inverted."""
        return self.related("portion_meronym_of", inverse=True)

    # opposites (symmetric)
    def opposites(self) -> list[Concept]:
        """The opposites of this concept: ``opposite``, with its subtypes (symmetric)."""
        return self.related("opposite")

    def gradable_opposites(self) -> list[Concept]:
        """The gradable opposites of this concept: ``gradable_opposite`` (symmetric)."""
        return self.related("gradable_opposite")

    def complementary_opposites(self) -> list[Concept]:
        """The complementary opposites of this concept: ``complementary_opposite``
        (symmetric)."""
        return self.related("complementary_opposite")

    def converse_opposites(self) -> list[Concept]:
        """The converse opposites of this concept: ``converse_opposite`` (symmetric)."""
        return self.related("converse_opposite")

    # similarity (symmetric)
    def similar(self) -> list[Concept]:
        """The concepts similar to this one: ``similar`` (symmetric)."""
        return self.related("similar")

    def see_also(self) -> list[Concept]:
        """The concepts to see also: ``see_also`` (symmetric)."""
        return self.related("see_also")

    # attributes
    def value_of(self) -> list[Concept]:
        """The attributes this concept is a value of: ``value_of``."""
        return self.related("value_of")

    def values(self) -> list[Concept]:
        """The values of this attribute: ``value_of``, inverted."""
        return self.related("value_of", inverse=True)

    def state_of(self) -> list[Concept]:
        """The concepts this one is a state of: ``state_of``."""
        return self.related("state_of")

    def states(self) -> list[Concept]:
        """The states of this concept: ``state_of``, inverted."""
        return self.related("state_of", inverse=True)

    def distinguished_by(self) -> list[Concept]:
        """The concepts that distinguish this one: ``distinguished_by``."""
        return self.related("distinguished_by")

    def distinguishes(self) -> list[Concept]:
        """The concepts this one distinguishes: ``distinguished_by``, inverted."""
        return self.related("distinguished_by", inverse=True)

    # events
    def causes(self) -> list[Concept]:
        """What this concept causes: ``causes``."""
        return self.related("causes")

    def caused_by(self) -> list[Concept]:
        """What causes this concept: ``causes``, inverted."""
        return self.related("causes", inverse=True)

    def entails(self) -> list[Concept]:
        """What this concept entails: ``entails``."""
        return self.related("entails")

    def entailed_by(self) -> list[Concept]:
        """What entails this concept: ``entails``, inverted."""
        return self.related("entails", inverse=True)

    def subevent_of(self) -> list[Concept]:
        """The events this concept is a subevent of: ``subevent_of``."""
        return self.related("subevent_of")

    def subevents(self) -> list[Concept]:
        """The subevents of this concept: ``subevent_of``, inverted."""
        return self.related("subevent_of", inverse=True)

    # classifiers
    def classifier_of(self) -> list[Concept]:
        """The concepts this classifier classifies: ``classifier_of``."""
        return self.related("classifier_of")

    def classified_by(self) -> list[Concept]:
        """The classifiers of this concept: ``classifier_of``, inverted."""
        return self.related("classifier_of", inverse=True)

    def restrictor_of(self) -> list[Concept]:
        """The concepts this one restricts: ``restrictor_of``."""
        return self.related("restrictor_of")

    def restricted_by(self) -> list[Concept]:
        """The restrictors of this concept: ``restrictor_of``, inverted."""
        return self.related("restrictor_of", inverse=True)


class Sense(_Related):
    """A lexeme in one of its meanings: a pairing of a lexeme and a concept."""

    __slots__ = (
        "_lexeme_rowid",
        "_concept_rowid",
        "_sense_number",
        "_lang",
        "_index",
        "_pos",
        "_lemma",
    )
    _table = "sense_relations"
    _columns = _SENSE_COLUMNS
    _joins = "JOIN senses s ON s.rowid = rel.other" + _SENSE_JOINS

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        _Item.__init__(self, int(row["rowid"]), db)
        self._lexeme_rowid = int(row["lexeme_rowid"])
        self._concept_rowid = int(row["concept_rowid"])
        self._sense_number = int(row["sense_number"] or 1)
        self._lang = str(row["lang"])
        self._index = str(row["sid"])
        self._pos = Class(row["class"])
        self._lemma = str(row["lemma"]) if row["lemma"] is not None else ""

    def __repr__(self) -> str:
        return f"Sense({self._index!r})"

    @property
    def index(self) -> str:
        """The sense's index, stable across builds: its lexeme's index and its
        concept's, joined by ``::`` (``"en:dog::cili.i46360"``): ``senses.id``
        where the database stores it, else computed from the two."""
        return self._index

    @property
    def sense_number(self) -> int:
        """The sense's number among the senses of its lemma, language and
        class (bank₁, bank₂, ...)."""
        return self._sense_number

    @property
    def pos(self) -> Class:
        """The class of the sense's concept."""
        return self._pos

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
        return self._lemma

    def examples(self) -> list[AnnotatedString]:
        """Example sentences of this sense: those with an annotation of it,
        each with all its sense annotations."""
        where = "e.rowid IN (SELECT example_rowid FROM example_annotations WHERE sense_rowid = ?)"
        return self._db._examples(where, [self._rowid], lang=self._lang)

    # --- relation shortcuts, as on Concept.

    # opposites (symmetric)
    def antonyms(self) -> list[Sense]:
        """The antonyms of this sense: ``antonym``, with its subtypes (symmetric)."""
        return self.related("antonym")

    def gradable_antonyms(self) -> list[Sense]:
        """The gradable antonyms of this sense: ``gradable_antonym`` (symmetric)."""
        return self.related("gradable_antonym")

    def complementary_antonyms(self) -> list[Sense]:
        """The complementary antonyms of this sense: ``complementary_antonym``
        (symmetric)."""
        return self.related("complementary_antonym")

    def converse_antonyms(self) -> list[Sense]:
        """The converse antonyms of this sense: ``converse_antonym`` (symmetric)."""
        return self.related("converse_antonym")

    # similarity (symmetric)
    def similar(self) -> list[Sense]:
        """The senses similar to this one: ``similar`` (symmetric)."""
        return self.related("similar")

    def see_also(self) -> list[Sense]:
        """The senses to see also: ``see_also`` (symmetric)."""
        return self.related("see_also")

    # extensions
    def extension_of(self) -> list[Sense]:
        """The senses this one is an extension of: ``extension_of``, with its subtypes."""
        return self.related("extension_of")

    def extensions(self) -> list[Sense]:
        """The extensions of this sense: ``extension_of``, with its subtypes, inverted."""
        return self.related("extension_of", inverse=True)

    def metaphor_of(self) -> list[Sense]:
        """The senses this one is a metaphor of: ``metaphor_of``."""
        return self.related("metaphor_of")

    def metaphors(self) -> list[Sense]:
        """The metaphors of this sense: ``metaphor_of``, inverted."""
        return self.related("metaphor_of", inverse=True)

    def metonym_of(self) -> list[Sense]:
        """The senses this one is a metonym of: ``metonym_of``, with its subtype
        ``synecdoche_of``."""
        return self.related("metonym_of")

    def metonyms(self) -> list[Sense]:
        """The metonyms of this sense: ``metonym_of``, with its subtype, inverted."""
        return self.related("metonym_of", inverse=True)

    def synecdoche_of(self) -> list[Sense]:
        """The senses this one is a synecdoche of: ``synecdoche_of``."""
        return self.related("synecdoche_of")

    def synecdoches(self) -> list[Sense]:
        """The synecdoches of this sense: ``synecdoche_of``, inverted."""
        return self.related("synecdoche_of", inverse=True)

    def generalisation_of(self) -> list[Sense]:
        """The senses this one is a generalisation of: ``generalisation_of``."""
        return self.related("generalisation_of")

    def generalisations(self) -> list[Sense]:
        """The generalisations of this sense: ``generalisation_of``, inverted."""
        return self.related("generalisation_of", inverse=True)

    def specialisation_of(self) -> list[Sense]:
        """The senses this one is a specialisation of: ``specialisation_of``."""
        return self.related("specialisation_of")

    def specialisations(self) -> list[Sense]:
        """The specialisations of this sense: ``specialisation_of``, inverted."""
        return self.related("specialisation_of", inverse=True)

    # morphology
    def derivations(self) -> list[Sense]:
        """The senses this one is derivationally related to: ``derivation``,
        with its subtypes (symmetric)."""
        return self.related("derivation")

    def zero_derivations(self) -> list[Sense]:
        """Derivations with the same lemma (fish n / fish v):
        ``zero_derivation`` (symmetric)."""
        return self.related("zero_derivation")

    def morphological_derivations(self) -> list[Sense]:
        """Derivations with another lemma (deliver / delivery):
        ``morphological_derivation`` (symmetric)."""
        return self.related("morphological_derivation")

    def pertainym_of(self) -> list[Sense]:
        """The senses this one (an adjective or adverb) pertains to:
        ``pertainym_of`` (atomic pertainym_of atom)."""
        return self.related("pertainym_of")

    def pertainyms(self) -> list[Sense]:
        """The adjectives and adverbs that pertain to this sense:
        ``pertainym_of``, inverted."""
        return self.related("pertainym_of", inverse=True)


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
        return f"Lexeme({self._index!r})"

    @property
    def index(self) -> str:
        """The lexeme's Cygnet index, made from its data: ``"en:dog"``, with
        ``~`` and a hash of its variants if it has any
        (``"en:colour~1a2b3c4d"``)."""
        return self._index

    @property
    def lang(self) -> str:
        """The language code of this lexeme."""
        return self._lang

    @property
    def lemma(self) -> str:
        """The citation form of this lexeme."""
        return self._lemma

    def poses(self) -> list[Class]:
        """The classes of this lexeme's senses, each once, in sense order
        (``[]`` if it has no senses)."""
        rows = self._db._storage.execute(_SQL_LEXEME_POS, (self._rowid,))
        return list(dict.fromkeys(Class(row[0]) for row in rows))

    def wordforms(self) -> list[Wordform]:
        """The wordforms of this lexeme, lemma first."""
        rows = self._db._storage.execute(_SQL_WORDFORMS, (self._rowid,)).fetchall()
        return [Wordform(row, self._db) for row in rows]

    def all_forms(self) -> list[str]:
        """The written forms of this lexeme, lemma first."""
        return [wordform.form for wordform in self.wordforms()]

    def senses(self) -> list[Sense]:
        """The senses of this lexeme, in sense-number order."""
        return self._db._senses(_Filter(), None, lexeme=self._rowid)

    def concepts(self) -> list[Concept]:
        """The concepts of this lexeme's senses, in sense-number order."""
        rows = self._db._storage.execute(_SQL_LEXEME_CONCEPTS, (self._rowid,))
        return [Concept(row, self._db) for row in rows]


class Wordform(_Item):
    """A written form of a lexeme: its lemma (rank 0) or a variant."""

    __slots__ = ("_form", "_normalised_form", "_rank")

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(int(row["rowid"]), db)
        self._form = str(row["form"])
        self._normalised_form: str | None = row["normalised_form"]
        self._rank = int(row["rank"] if row["rank"] is not None else 1)

    def __repr__(self) -> str:
        return f"Wordform({self._form!r})"

    @property
    def form(self) -> str:
        """The written form."""
        return self._form

    @property
    def normalised_form(self) -> str | None:
        """The form as Cygnet's search folds it (lower case, without
        accents), if stored."""
        return self._normalised_form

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
        self, text: str, lang: str, offsets: list[tuple[Sense, int, int]], db: Cygnet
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
        return list(self._offsets)


class Gloss(AnnotatedString):
    """The gloss (definition) of a concept in one language."""

    __slots__ = ("_rowid", "_concept_rowid", "_truncated", "_translated_from", "_loaded")

    def __init__(self, row: sqlite3.Row, db: Cygnet) -> None:
        super().__init__(str(row["gloss"]), str(row["lang"]), [], db)
        self._rowid = int(row["rowid"])
        self._concept_rowid = int(row["concept_rowid"])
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

    def concept(self) -> Concept:
        """The concept this gloss defines."""
        return self._db._concept_by_rowid(self._concept_rowid)

    def sense_offsets(self) -> list[tuple[Sense, int, int]]:
        if not self._loaded:
            rows = self._db._execute(_SQL_GLOSS_ANNOTATIONS, (self._rowid,))
            self._offsets = [
                (Sense(row, self._db), int(row["start_offset"]), int(row["end_offset"]))
                for row in rows
            ]
            self._loaded = True
        return super().sense_offsets()


# ---------------------------------------------------------------------------
# Cygnet client (top-level entry point)
# ---------------------------------------------------------------------------


class Cygnet:
    """Top-level access point for querying the Cygnet database.

    The database is resolved from an explicit ``db_path``, the ``CYG_DB``
    environment variable or the per-user cache directory, and downloaded
    on first use.  It must have schema version 3.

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
        >>> dog = db.concepts(form="dog", langs="en", pos="noun")[0]
        >>> dog.hypernyms()
        [Concept('cili.i46360', pos='noun')]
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
        self._sense_index_stored = self._has_sense_ids()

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
        """The database schema version (always 3 for this version of cyg)."""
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
        self._sense_index_stored = self._has_sense_ids()
        return tag

    # --- lookups used by the model

    def _has_sense_ids(self) -> bool:
        """Whether the database stores the senses' index (``senses.id``)."""
        rows = self._storage.execute("SELECT name FROM pragma_table_info('senses')")
        return any(row[0] == "id" for row in rows)

    def _execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        """Execute ``sql``, with the senses' index read or computed."""
        index = _SENSE_INDEX_STORED if self._sense_index_stored else _SENSE_INDEX_COMPUTED
        return self._storage.execute(sql.replace(_SENSE_INDEX, index), params)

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
        row = self._storage.execute(_SQL_CONCEPT_BY.format(column="rowid"), (rowid,)).fetchone()
        if row is None:
            raise LookupError(f"No concept with rowid {rowid}")
        return Concept(row, self)

    def _lexeme_by_rowid(self, rowid: int) -> Lexeme:
        row = self._storage.execute(_SQL_LEXEME_BY.format(column="rowid"), (rowid,)).fetchone()
        if row is None:
            raise LookupError(f"No lexeme with rowid {rowid}")
        return Lexeme(row, self)

    def _senses(
        self,
        flt: _Filter,
        langs: Langs,
        *,
        pos: PosArg = None,
        concept: int | None = None,
        lexeme: int | None = None,
    ) -> list[Sense]:
        cls = _to_pos(pos)
        joins = " JOIN wordforms f ON f.lexeme_rowid = x.rowid" if flt.conditions else ""
        flt.langs(self._check_langs(langs))
        if cls is not None:
            flt.equals("c.class", cls.value)
        if concept is not None:
            flt.equals("s.concept_rowid", concept)
        if lexeme is not None:
            flt.equals("s.lexeme_rowid", lexeme)
        sql = (
            f"SELECT DISTINCT {_SENSE_COLUMNS} FROM senses s{_SENSE_JOINS}"
            f"{joins}{flt.sql()} ORDER BY s.sense_number, s.rowid"
        )
        return [Sense(row, self) for row in self._execute(sql, flt.params)]

    def _lexemes(
        self,
        flt: _Filter,
        langs: Langs,
        *,
        pos: PosArg = None,
        concept: int | None = None,
    ) -> list[Lexeme]:
        cls = _to_pos(pos)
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

    def _examples(
        self, where: str, params: list[object], *, lang: str | None = None
    ) -> list[AnnotatedString]:
        """The examples ``where`` selects, each with all its annotations; the
        language is ``lang``, or that of the example's first annotation."""
        rows = self._execute(_SQL_EXAMPLES.format(where=where), params)
        examples: dict[int, AnnotatedString] = {}
        for row in rows:
            example = examples.get(int(row["example_rowid"]))
            if example is None:
                text = str(row["example"])
                example = AnnotatedString(text, lang or str(row["lang"]), [], self)
                examples[int(row["example_rowid"])] = example
            example._offsets.append(
                (Sense(row, self), int(row["start_offset"]), int(row["end_offset"]))
            )
        return list(examples.values())

    # --- public queries

    def concepts(
        self,
        form: str | None = None,
        langs: Langs = None,
        pos: PosArg = None,
        startswith: str | None = None,
        contains: str | None = None,
        *,
        pattern: str | None = None,
        normalised: bool = False,
        core: bool | None = None,
    ) -> list[Concept]:
        """Find concepts, by their lexemes' forms and languages, by class and
        by being core.

        Args:
            form: A written form (exact, case-sensitive match) of one of the
                concept's lexemes.
            langs: A language code or codes the lexeme must be in.
            pos: The concept's class (``"noun"`` or ``Class.NOUN``, ...).
            startswith: A prefix of a written form.
            contains: A substring of a written form.
            pattern: A written form with wildcards: ``*`` for any characters,
                ``?`` for one (``"hot*"``, ``"*ness"``, ``"c?t"``).
            normalised: Match ``form``, ``startswith``, ``contains`` and
                ``pattern`` as Cygnet's search does, ignoring case and
                accents (against ``Wordform.normalised_form``).
            core: ``True`` for the core concepts only, ``False`` for the others.

        Raises:
            ValueError: For an unknown language code or class.
        """
        cls = _to_pos(pos)
        flt = _Filter()
        joins = ""
        has_forms = flt.forms("f", form, startswith, contains, pattern, normalised)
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
        if core is not None:
            flt.equals("c.core", int(core))
        sql = (
            f"SELECT DISTINCT {_CONCEPT_COLUMNS} FROM concepts c{joins}{flt.sql()} ORDER BY c.rowid"
        )
        return [Concept(row, self) for row in self._storage.execute(sql, flt.params)]

    def concept(self, index: str) -> Concept | None:
        """The concept with the Cygnet index ``index`` (``"cili.i46360"``,
        ``"<wordnet>.<synset id>"``) or the ILI ``index`` (``"i46360"``), or
        ``None``."""
        column = "ili" if _ILI_RE.fullmatch(index) else "id"
        row = self._storage.execute(_SQL_CONCEPT_BY.format(column=column), (index,)).fetchone()
        return Concept(row, self) if row is not None else None

    def lexeme(self, index: str) -> Lexeme | None:
        """The lexeme with the Cygnet index ``index`` (``"en:dog"``,
        ``"en:colour~1a2b3c4d"``), or ``None``."""
        row = self._storage.execute(_SQL_LEXEME_BY.format(column="id"), (index,)).fetchone()
        return Lexeme(row, self) if row is not None else None

    def sense(self, index: str) -> Sense | None:
        """The sense with the index ``index``, ``"<lexeme index>::<concept
        index>"`` (``Sense.index``: ``"en:dog::cili.i46360"``), or ``None``."""
        if self._sense_index_stored:
            row = self._execute(_SQL_SENSE_BY_INDEX, (index,)).fetchone()
        else:
            lexeme, sep, concept = index.rpartition(SENSE_INDEX_SEPARATOR)
            if not sep:
                return None
            row = self._execute(_SQL_SENSE_BY_PAIR, (lexeme, concept)).fetchone()
        return Sense(row, self) if row is not None else None

    def senses(
        self,
        form: str | None = None,
        langs: Langs = None,
        pos: PosArg = None,
        startswith: str | None = None,
        contains: str | None = None,
        *,
        pattern: str | None = None,
        normalised: bool = False,
    ) -> list[Sense]:
        """Find senses, by their lexemes' forms and languages and by class
        (arguments as for :meth:`concepts`)."""
        flt = _Filter()
        flt.forms("f", form, startswith, contains, pattern, normalised)
        return self._senses(flt, langs, pos=pos)

    def lexemes(
        self,
        form: str | None = None,
        langs: Langs = None,
        pos: PosArg = None,
        startswith: str | None = None,
        contains: str | None = None,
        *,
        pattern: str | None = None,
        normalised: bool = False,
    ) -> list[Lexeme]:
        """Find lexemes, by their forms, language and the classes of their
        senses (arguments as for :meth:`concepts`)."""
        flt = _Filter()
        flt.forms("f", form, startswith, contains, pattern, normalised)
        return self._lexemes(flt, langs, pos=pos)

    def glosses(self, contains: str, langs: Langs = None) -> list[Gloss]:
        """Find glosses by their text, as the site's ``def:`` search does.

        Args:
            contains: A substring of the gloss, matched ignoring the case of
                ASCII letters (SQLite's ``LIKE``).
            langs: A language code or codes of the gloss.

        Returns:
            The glosses, by concept and language; ``gloss.concept()`` is the
            concept each defines.
        """
        flt = _Filter()
        flt._add("g.gloss LIKE ? ESCAPE '\\'", f"%{_like_escape(contains)}%")
        flt.langs(self._check_langs(langs))
        sql = _SQL_GLOSSES + flt.sql() + " ORDER BY g.concept_rowid, l.code"
        return [Gloss(row, self) for row in self._storage.execute(sql, flt.params)]

    def examples(self, contains: str, langs: Langs = None) -> list[AnnotatedString]:
        """Find examples by their text.

        Args:
            contains: A substring of the example, matched ignoring the case
                of ASCII letters (SQLite's ``LIKE``).
            langs: A language code or codes: only examples with a sense of
                a lexeme in one of them.

        Returns:
            The examples, each with all its sense annotations
            (``sense_offsets()``: the senses it is an example of).
        """
        where = "e.example LIKE ? ESCAPE '\\'"
        params: list[object] = [f"%{_like_escape(contains)}%"]
        codes = self._check_langs(langs)
        if codes:
            where += (
                " AND e.rowid IN (SELECT a2.example_rowid FROM example_annotations a2"
                " JOIN senses s2 ON s2.rowid = a2.sense_rowid"
                " JOIN lexemes x2 ON x2.rowid = s2.lexeme_rowid"
                " JOIN languages l2 ON l2.rowid = x2.language_rowid"
                f" WHERE {_in('l2.code', codes)})"
            )
            params.extend(codes)
        return self._examples(where, params)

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

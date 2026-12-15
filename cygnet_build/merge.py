"""
The merge: stream the ``.cyg`` files of a build into ``cygnet.db`` and
``provenance.db`` (schema v2, docs/SCHEMA.md), and write the static web
data from the database.

The inputs are the ``.cyg`` files of ``bin/cyg``: one per cleaned source
(Step 1), any ``.cyg`` source copied there unchanged, ``cili.cyg`` (the
CILI concepts and their English glosses, sense-tagged when GlossTag is
used) and ``mtg.cyg`` (the machine-translated glosses).  Each file is
streamed twice and freed before the next: once for its concepts and the
concepts of each lexeme's senses, once for everything else.

Concepts are unified by their id (``cili.<ili>`` for an ILI concept, the
shared concept of a multi-lexicon release, else the source's own), and the
first file to bring a concept in gives its class.  Lexemes are unified by
(language, class, wordforms): a lexeme's senses all point to concepts of
one class, so a source entry whose senses are of two classes becomes two
lexemes.  Relations are stored once, in the direction the relation
registry gives (cygnet_build/relations.toml); a symmetric one with the
lower concept or sense rowid as its source.  No inverse is stored.
"""

import gzip
import itertools
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import unicodedata
from array import array
from collections import defaultdict, deque
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import langcodes
from lxml import etree as ET

from cygnet_build.format import cyg
from cygnet_build.graph import FORMAT as GRAPH_FORMAT
from cygnet_build.graph import MAGIC as GRAPH_MAGIC
from cygnet_build.graph import REVERSED as GRAPH_REVERSED
from cygnet_build.licences import normalise_licence
from cygnet_build.lmf import (
    CONCEPT_REVERSE_RELATIONS,
    CONFIDENCE_THRESHOLD,
    INVERSE_CONCEPT_RELATIONS,
    INVERSE_SENSE_RELATIONS,
    PARSER_OPTIONS,
    SENSE_REVERSE_RELATIONS,
    lexeme_id,
)
from cygnet_build.multilex import open_xml
from cygnet_build.pack import FORMAT as PACK_FORMAT
from cygnet_build.pack import PackLayout, PackWriter, gzip_member
from cygnet_build.package import package_name
from cygnet_build.presynth import read_left_out
from cygnet_build.relations import KINDS, registry

logger = logging.getLogger(__name__)

_COMBINING_RE = re.compile(r'[̀-ͯ᷀-᷿⃐-⃿︠-︯]')
# Full-width ASCII and half-width katakana: the only ranges fold_lemma()
# NFKC-normalises, so that compatibility characters elsewhere (ρ/ϱ, m²/㎡)
# stay distinct.
_WIDTH_RE = re.compile(r'[！-～｡-ﾟ]+')

# ---------------------------------------------------------------------------
# Schema constants
# ---------------------------------------------------------------------------

# build_info.schema_version: what a reader (the cyg library) checks first.
SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE relation_types (
    rowid        INTEGER PRIMARY KEY,
    type         TEXT NOT NULL UNIQUE,
    -- The relation this one is a subtype of (relations.toml, Table 5):
    -- a query for a type covers the types below it.
    parent_rowid INTEGER REFERENCES relation_types(rowid),
    -- 1 if X r Y implies Y r X; such a relation is stored once, with the
    -- lower rowid as its source.
    symmetric    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE languages (
    rowid INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE,
    name  TEXT
);
CREATE TABLE concepts (
    rowid INTEGER PRIMARY KEY,
    ili   TEXT,
    class TEXT NOT NULL
);
CREATE TABLE lexemes (
    rowid          INTEGER PRIMARY KEY,
    language_rowid INTEGER NOT NULL REFERENCES languages(rowid)
);
CREATE TABLE wordforms (
    rowid           INTEGER PRIMARY KEY,
    lexeme_rowid    INTEGER NOT NULL REFERENCES lexemes(rowid),
    form            TEXT NOT NULL,
    normalized_form TEXT,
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
    lexeme_rowid  INTEGER NOT NULL REFERENCES lexemes(rowid),
    concept_rowid INTEGER NOT NULL REFERENCES concepts(rowid),
    sense_index   INTEGER DEFAULT 1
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
CREATE TABLE sense_examples (
    rowid         INTEGER PRIMARY KEY,
    sense_rowid   INTEGER NOT NULL REFERENCES senses(rowid),
    example_rowid INTEGER NOT NULL REFERENCES examples(rowid)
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
    -- A finer sub-relation code the source gives beyond type_rowid (e.g.
    -- plWordnet's dc:type="plwn:56"), and its label in the source's own
    -- language; NULL for most relations.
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
CREATE TABLE arasaac (
    concept_rowid INTEGER NOT NULL REFERENCES concepts(rowid),
    arasaac_id    INTEGER NOT NULL
);
CREATE TABLE core_concepts (
    concept_rowid INTEGER NOT NULL REFERENCES concepts(rowid)
);
CREATE TABLE build_info (
    version        TEXT NOT NULL,
    schema_version INTEGER NOT NULL
);
"""

PROV_SCHEMA = """
CREATE TABLE prov_resources (
    rowid INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE
);
CREATE TABLE prov_tables (
    rowid INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE
);
CREATE TABLE provenance (
    rowid          INTEGER PRIMARY KEY,
    table_rowid    INTEGER NOT NULL REFERENCES prov_tables(rowid),
    item_rowid     INTEGER NOT NULL,
    resource_rowid INTEGER NOT NULL REFERENCES prov_resources(rowid),
    version        TEXT,
    original_id    TEXT
);
CREATE TABLE build_info (
    version        TEXT NOT NULL,
    schema_version INTEGER NOT NULL
);
"""

INDEXES = """
CREATE INDEX idx_wordforms_normalized  ON wordforms(normalized_form);
CREATE INDEX idx_wordforms_lower       ON wordforms(LOWER(form), rank, lexeme_rowid);
CREATE INDEX idx_senses_lexeme         ON senses(lexeme_rowid);
CREATE INDEX idx_senses_concept        ON senses(concept_rowid);
CREATE INDEX idx_glosses_concept       ON glosses(concept_rowid);
CREATE INDEX idx_concept_relations_source ON concept_relations(source_rowid);
CREATE INDEX idx_concept_relations_target ON concept_relations(target_rowid);
CREATE INDEX idx_sense_relations_source   ON sense_relations(source_rowid);
CREATE INDEX idx_sense_relations_target   ON sense_relations(target_rowid);
CREATE INDEX idx_sense_examples_sense     ON sense_examples(sense_rowid);
CREATE INDEX idx_example_annotations_example ON example_annotations(example_rowid);
CREATE INDEX idx_example_annotations_sense ON example_annotations(sense_rowid);
CREATE INDEX idx_gloss_annotations_gloss  ON gloss_annotations(gloss_rowid);
CREATE INDEX idx_gloss_annotations_sense  ON gloss_annotations(sense_rowid);
CREATE INDEX idx_arasaac_concept ON arasaac(concept_rowid);
CREATE INDEX idx_core_concepts ON core_concepts(concept_rowid);
"""

# The resources of the build's own making: CILI and the machine-translated
# glosses.  They are not wordnets, and have no language of their own in
# the resources table.
BOOKKEEPING_RESOURCES = ('cili', 'mtg')

# Resources named in provenance that no .cyg header describes.
IMPLICIT_RESOURCES = {
    'pwn': {
        'version': '3.0',
        'label': 'Princeton WordNet',
        'language': 'en',
        'url': 'https://wordnet.princeton.edu/',
        'licence': 'wordnet',
        'citation': (
            'Christiane Fellbaum (Ed.) 1998 '
            'WordNet: An electronic lexical database. MIT Press.'
        ),
    },
}

# Resources with a documented, systematic hypernym-direction bug in their
# source data, ordered WORST FIRST, that ISN'T corrected automatically by
# cygnet_build.lmf.load_direction_swap_config() (e.g. a resource whose
# reversal rate falls short of that mechanism's threshold, or some other
# low-trust reason unrelated to a clean directional swap). Per-file cycle
# removal already catches most direction bugs when the reversed edge
# closes a cycle against relations from files merged before it; this list
# only affects the merge order, for the cases that only become cyclic once
# a later file supplies the correct-direction edge for the same concept
# pair.
#
# Previously held ('UzWordnet-uz', 'own-pt'): both had ~100% reversed
# hypernym/instance_hypernym vs OEWN. Once cygnet_build/steps/
# 00_check_relation_directions.py's pre-merge check and the automatic
# swap it drives were built (2026-10), both resources' hypernym direction is corrected before
# this stage ever runs, and a full rebuild confirmed neither originates a
# single cycle any more (bin/relation_conflicts.json: 0 entries in
# "cycles" for either, down from thousands) -- so they were removed.
#
# This list is curated by hand, not derived automatically: a resource's
# raw cycle/conflict count is not a reliable trust signal on its own, since
# a resource can rack up a high count simply by frequently intersecting
# with one genuinely bad resource (see paper/trust_report.py's
# module docstring for a worked example of this trap). Add an entry only
# after reviewing that script's report across multiple builds and manually
# confirming the direction error via the per-SCC edge dump, not from the
# aggregate rate table alone -- and check first whether the automatic
# swap (above) should fix it at the source instead.
LOW_TRUST_RESOURCES: tuple[str, ...] = ()

BATCH_SIZE = 50_000

# The relation types that make up the hyponymy hierarchy, which must stay
# acyclic and join concepts of one class: hyponym_of and its subtypes.  X
# r Y reads "X is a kind (or an instance) of Y".
HYPONYM_TYPES = frozenset(registry().subtree('concept', 'hyponym_of'))

# A non-English definition identical to an English one for the same concept is
# an untranslated copy (e.g. FinnWordNet keeps the PWN glosses) and is dropped.
# One-word definitions are kept: words such as Romanian 'secret' or Spanish
# 'guppies' are spelled the same in both languages.
MIN_ENGLISH_COPY_WORDS = 2

# Static data layouts (see cygnet_build.pack).  A search group holds the forms of
# about 32 KB of match rows, whatever their number; a group of the sense
# index is some 4,000 "sense<TAB>concept" lines.
SEARCH_LAYOUT = PackLayout(max_records=100_000, max_raw=32_000)
SENSES_LAYOUT = PackLayout(max_records=4_096, max_raw=64_000)
IDS_LAYOUT = PackLayout(max_records=512, max_raw=16_000)

# The provenance tables whose items the page shows the sources of, as the
# page names them in the sources pack (see write_sources()).
SOURCE_TABLES = {'synsets': 'concepts', 'senses': 'senses', 'definitions': 'glosses'}
# The provenance "table" of a source's concept that joined a concept another
# source had already brought in: the row keeps the source's id for it (its
# synset id), and item_rowid is the concept's rowid.  The source that
# brought the concept in has an ordinary 'concepts' row, and only that one
# is shown as the concept's source.
CONCEPT_IDS = 'concept_ids'
# A language code that can name a labels file, <code>.json.
LABEL_FILE_LANGUAGE = re.compile(r'[A-Za-z0-9]+(-[A-Za-z0-9]+)*')

# ---------------------------------------------------------------------------
# The static web data keeps the shape of schema 1 until the page reads
# schema 2 (Phase 2b): the WN-LMF relation names, both directions of each
# relation, and the old part-of-speech labels.
# ---------------------------------------------------------------------------

# A concept's class -> the part-of-speech label the page knows.  The classes
# WN-LMF 1.4 had no letter for were "unknown" there.
WEB_POS = {'noun': 'NOUN', 'verb': 'VERB', 'adj': 'ADJ', 'adv': 'ADV', 'cconj': 'CONJ',
           'adp': 'ADP', 'nref': 'NREF'}


def web_pos(cls: str | None) -> str:
    """The page's part-of-speech label for a class ('noun' -> 'NOUN')."""
    return WEB_POS.get(cls or '', 'UNK')


# Relations with no WN-LMF name of their own, shown as their subtypes are.
_WEB_RELATION_OVERRIDES = {'hyponym_of': ('hypernym', 'hyponym')}


def web_relation_names(name: str) -> tuple[str, str | None]:
    """The WN-LMF names the page shows a relation under.

    Args:
        name: A relation of the registry, e.g. 'part_meronym_of'.

    Returns:
        (the name of the relation from its source to its target, the name
        of the inverse from its target to its source, or None when it has
        none), e.g. ('holo_part', 'mero_part'); a symmetric relation has
        its own name both ways.
    """
    if name in _WEB_RELATION_OVERRIDES:
        return _WEB_RELATION_OVERRIDES[name]
    reg = registry()
    kind = next(k for k in KINDS if name in reg.relations[k])
    rel = reg.get(kind, name)
    reverse = CONCEPT_REVERSE_RELATIONS if kind == 'concept' else SENSE_REVERSE_RELATIONS
    forward = rel.lmf[0] if rel.lmf else name
    if rel.lmf_inverse:
        return forward, rel.lmf_inverse[0]
    if rel.symmetric:
        return forward, forward
    return forward, reverse.get(forward)


# A concept with no pictogram of its own shows that of a related concept,
# marked as indirect: the first of its hypernyms that has one, else of its
# equivalent synonyms, else of its similar concepts.
PICTOGRAM_VIA = (('hypernym', 'instance_hypernym'), ('eq_synonym',), ('similar',))


def _pictograms_via(relations: list[dict], pictograms: dict[int, list[int]]) -> list[int] | None:
    """The pictograms a concept borrows from a related one, or ``None``."""
    for types in PICTOGRAM_VIA:
        for relation in relations:
            if relation['type'] in types and relation['to'] in pictograms:
                return pictograms[relation['to']]
    return None


class _Runs:
    """Rows ``(key, value)`` in key order, handed out one key at a time."""

    def __init__(self, rows: Iterable[tuple]) -> None:
        self._groups = itertools.groupby(rows, key=lambda row: row[0])
        self._next = next(self._groups, None)

    def take(self, key: int) -> list:
        """Return the values of a key.

        Args:
            key: The key; larger than every key asked for before.

        Returns:
            The key's values in row order; empty if it has no rows.
        """
        while self._next is not None and self._next[0] < key:
            self._next = next(self._groups, None)
        if self._next is None or self._next[0] != key:
            return []
        values = [value for _, value in self._next[1]]
        self._next = next(self._groups, None)
        return values


def _replace_versioned(directory: Path, name: str, pattern: str, data: bytes) -> None:
    """Write a file named for its build, and remove those of other builds.

    The file has a temporary name until it is whole, so a build that
    stops leaves no half-written file under a name the page would read.

    Args:
        directory: Where the file goes.
        name: The file's name, with the build version in it.
        pattern: A glob for the same file of any build.
        data: The file's contents.
    """
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / (name + '.tmp')
    temporary.write_bytes(data)
    os.replace(temporary, directory / name)
    for other in directory.glob(pattern):
        if other.name != name:
            other.unlink()


def _remove_loose(directory: Path) -> None:
    """Remove a directory of per-record files, written before the packs."""
    if directory.is_dir():
        shutil.rmtree(directory)


def remove_accents(text: str) -> str:
    """Strip combining diacritics for accent-insensitive search."""
    if text.isascii():
        return text
    return _COMBINING_RE.sub('', unicodedata.normalize('NFD', text))


def normalize_form(text: str) -> str:
    """Canonicalize a wordform to NFC so byte-distinct encodings of the same
    text (e.g. precomposed vs. combining-mark diacritics from different
    source wordnets) are treated as identical for storage and deduplication.
    """
    if text.isascii():
        return text
    return unicodedata.normalize('NFC', text)


def fold_lemma(form: str) -> str:
    """Fold a lemma for case/width-variant matching.

    Lower-cases with full Unicode rules (Cyrillic, Greek and accented Latin
    included) and maps full-width ASCII and half-width katakana to their
    usual forms.  Nothing else is folded: accents, hyphens, spaces, kana
    spelling and kanji variants all distinguish forms.

    Args:
        form: The written form.

    Returns:
        The folded form, e.g. 'vip' for 'ＶＩＰ' and 'ガス' for 'ｶﾞｽ'.
    """
    form = _WIDTH_RE.sub(lambda m: unicodedata.normalize('NFKC', m.group()), form)
    return form.lower()


def is_english(code: str | None) -> bool:
    """Return whether a language code is English ('en', 'en-GB', ...).

    Args:
        code: A BCP 47 language code, or None.

    Returns:
        True for 'en' and its regional variants.
    """
    return code == 'en' or (code or '').startswith('en-')


def fold_gloss(text: str) -> str:
    """Fold a gloss for comparison: case-folded, whitespace collapsed.

    Args:
        text: The gloss.

    Returns:
        The folded text, e.g. 'a pet dog' for '  A pet\\tDog '.
    """
    return ' '.join(text.casefold().split())


def reading_clusters(signatures: dict[int, frozenset]) -> list[list[int]]:
    """Partition lexemes into groups whose readings are compatible.

    A lexeme's signature is its set of non-lemma forms and pronunciations.
    Two signatures are compatible when one contains the other (an empty
    signature is compatible with any).  Each lexeme joins the one maximal
    signature that contains its own; a lexeme compatible with several
    maximal signatures (e.g. a bare 物 beside 物/もの and 物/ぶつ) is
    ambiguous and only groups with lexemes of the same signature.

    Args:
        signatures: Lexeme rowid -> signature.

    Returns:
        Lists of lexeme rowids, each sorted, in order of their first rowid.
    """
    distinct = set(signatures.values())
    maximal = [s for s in distinct if not any(s < t for t in distinct)]
    clusters: dict[frozenset, list[int]] = {}
    for lexeme, sig in sorted(signatures.items()):
        homes = [m for m in maximal if sig <= m]
        clusters.setdefault(homes[0] if len(homes) == 1 else sig, []).append(lexeme)
    return sorted(clusters.values())


def root_tag(xml_file: Path) -> str | None:
    """The local name of an XML file's root element, read without parsing
    the rest.

    Args:
        xml_file: An XML file (compressed or not).

    Returns:
        The tag, or None for an empty file.
    """
    with open_xml(xml_file) as f:
        for _event, elem in ET.iterparse(f, events=('start',), **PARSER_OPTIONS):
            return ET.QName(elem).localname
    return None


def shared_concept_ids(cyg_files: Iterable[Path]) -> dict[str, str]:
    """The concepts of the multi-lexicon releases' concepts files, by the
    release's identifier (``Concept@identifier``, a ``dc:identifier``).

    A concept of any other resource that has no ILI joins the concept
    whose identifier it carries (see MergeBuilder.process_cyg_file()).  If
    two releases use the same identifier, the file listed first wins.

    Args:
        cyg_files: .cyg files; those whose language is not "mul" are
            passed over.

    Returns:
        identifier -> concept id.
    """
    shared: dict[str, str] = {}
    for path in cyg_files:
        header = cyg.read_header(path)
        if header.language != 'mul' or header.id in BOOKKEEPING_RESOURCES:
            continue
        for rec in cyg.iter_records(path):
            if not isinstance(rec, cyg.Concept):
                break
            if rec.identifier:
                shared.setdefault(rec.identifier, rec.id)
    return shared


def concept_of(concept: 'cyg.Concept', shared: Mapping[str, str]) -> str:
    """The id of the merged concept a .cyg concept is: its own, or the
    shared concept its identifier names when it has no ILI."""
    if concept.ili is None and concept.identifier and concept.identifier in shared:
        return shared[concept.identifier]
    return concept.id


def cleaning_losses(record: Mapping) -> dict:
    """What the cleaner left out of a lexicon, as a wordnet summary says it.

    Args:
        record: The lexicon's entry in its cleaning log's ``left_out`` (see
            cygnet_build.clean.LmfCleaner), or {} if there is none.

    Returns:
        ``lowConfidence`` if anything was dropped for a confidence score
        under CONFIDENCE_THRESHOLD: the ``threshold``, the ``synsets`` of
        the source's ``ofSynsets``, the ``sensesOfSynsets`` that went with
        them, the ``senses`` of its ``ofSenses`` dropped for their own
        score, and the ``definitions`` and ``relations``.  ``examples`` of
        ``ofExamples`` if examples were left on a synset because no sense
        could be found for them.  {} if neither.
    """
    losses: dict = {}
    low = record.get('low_confidence', {})
    if any(low.values()):
        losses['lowConfidence'] = {
            'threshold': CONFIDENCE_THRESHOLD,
            'synsets': low.get('synsets', 0), 'ofSynsets': record.get('synsets', 0),
            'sensesOfSynsets': low.get('senses_of_synsets', 0),
            'senses': low.get('senses', 0), 'ofSenses': record.get('senses', 0),
            'definitions': low.get('definitions', 0), 'relations': low.get('relations', 0),
        }
    if record.get('examples_without_sense'):
        losses['examples'] = record['examples_without_sense']
        losses['ofExamples'] = record.get('examples', 0)
    return losses


def _prov(provenance: Iterable['cyg.Provenance'], default: tuple) -> list[tuple]:
    """Provenance rows of a .cyg record: its own, else *default*."""
    rows = [(p.resource, p.version, p.original_id) for p in provenance]
    return rows or [default]


class _CygFileState:
    """What process_cyg_file() carries through one file."""

    def __init__(self, header: 'cyg.Header') -> None:
        self.resource = header.id
        self.version = header.version
        self.remap: dict[str, str] = {}               # .cyg concept id -> merged, where they differ
        self.sense_concepts: dict[str, list[str]] = defaultdict(list)  # lexeme id -> concept ids
        self.lexemes: dict[tuple[str, str], str] = {}  # (lexeme id, class) -> merged lexeme id
        self.senses: dict[str, str] = {}              # .cyg sense id -> merged sense id
        self.linked = 0
        self.skipped: dict[str, int] = defaultdict(int)

    def concept(self, cid: str) -> str:
        return self.remap.get(cid, cid)

    def default(self, original_id: str | None = None) -> tuple:
        return (self.resource, self.version, original_id)


# ---------------------------------------------------------------------------
# Main builder class
# ---------------------------------------------------------------------------

class MergeBuilder:
    """
    Merges .cyg files into a single SQLite database (and its provenance
    database).  Each file is streamed, inserted, and freed before the next.
    """

    def __init__(self, db_path: Path, prov_db_path: Path) -> None:
        for p in (db_path, prov_db_path):
            if p.exists():
                p.unlink()

        self.conn = sqlite3.connect(str(db_path))
        self.cur = self.conn.cursor()
        for pragma in ('PRAGMA journal_mode=OFF',
                       'PRAGMA synchronous=OFF',
                       'PRAGMA cache_size=-200000'):
            self.cur.execute(pragma)
        self.cur.executescript(SCHEMA)
        # Create this index immediately (empty table = zero cost) so that
        # the duplicate-lexeme lookup 'SELECT form FROM wordforms WHERE lexeme_rowid=?'
        # is O(log n) rather than O(n) for all subsequent duplicate checks.
        self.cur.execute('CREATE INDEX idx_wordforms_lexeme ON wordforms(lexeme_rowid)')
        # Likewise for the pronunciations of an existing form when a lexeme
        # from a later wordnet merges into one already loaded.
        self.cur.execute(
            'CREATE INDEX idx_pronunciations_wordform ON pronunciations(wordform_rowid)'
        )

        self.prov_conn = sqlite3.connect(str(prov_db_path))
        self.prov_cur = self.prov_conn.cursor()
        for pragma in ('PRAGMA journal_mode=OFF',
                       'PRAGMA synchronous=OFF',
                       'PRAGMA cache_size=-100000'):
            self.prov_cur.execute(pragma)
        self.prov_cur.executescript(PROV_SCHEMA)

        # Lookup caches (string → rowid)
        self._lang_cache: dict[str, int] = {}
        self._rel_type_cache: dict[str, int] = {}
        self._prov_resource_cache: dict[str, int] = {}
        self._prov_table_cache: dict[str, int] = {}
        self._symmetric: set[int] = set()
        self._insert_relation_types()
        self._web_views()

        # Cross-file ID → rowid maps (persist for the entire build)
        self.concept_id_to_rowid: dict[str, int] = {}
        self.lexeme_id_to_rowid: dict[str, int] = {}
        self.sense_id_to_rowid: dict[str, int] = {}
        # The class of each concept, by rowid, as an index into cyg.CLASSES
        self._classes = array('B', [0])

        # Deduplication sets (avoid re-inserting identical rows)
        self._gloss_keys: dict[tuple[int, int], int] = {}
        self._sense_keys: set[tuple[int, int]] = set()
        # Maps (source, target, type_rowid) → resource_code
        self._concept_rel_keys: dict[tuple[int, int, int], str] = {}
        self._sense_rel_keys: dict[tuple[int, int, int], str] = {}

        # Reverse maps for human-readable log messages
        self._concept_rowid_to_id: dict[int, str] = {}
        self._sense_rowid_to_id: dict[int, str] = {}

        # (resource code, original id) of every concept id in the provenance
        self._concept_ids: set[tuple[str, str]] = set()
        # Rowids of what cascade_delete() removed because a concept had no
        # gloss, by table; the wordnet summaries say what each lost.
        self.left_out: dict[str, set[int]] = {
            'concepts': set(), 'senses': set(), 'concept_relations': set()}

        # The header of each resource merged, by code
        self._resources: dict[str, cyg.Header] = {}
        # identifier -> concept id, for the "mul" concepts files (share_concepts())
        self._shared_concepts: dict[str, str] = {}

        # Pre-assigned rowid counters (avoid lastrowid round-trips)
        self._next_concept_id = 1
        self._next_lexeme_id = 1
        self._next_wordform_id = 1
        self._next_pronunciation_id = 1
        self._next_sense_id = 1
        self._next_gloss_id = 1
        self._next_example_id = 1
        self._next_sense_rel_id = 1
        self._next_concept_rel_id = 1

        # Per-file INSERT buffers (flushed via executemany after each file)
        self._concepts_buf: list[tuple] = []
        self._lexemes_buf: list[tuple] = []
        self._wordforms_buf: list[tuple] = []
        self._pronunciations_buf: list[tuple] = []
        self._senses_buf: list[tuple] = []
        self._glosses_buf: list[tuple] = []
        self._gloss_ann_buf: list[tuple] = []
        self._examples_buf: list[tuple] = []
        self._ex_ann_buf: list[tuple] = []
        self._sense_ex_buf: list[tuple] = []
        self._sense_rels_buf: list[tuple] = []
        self._concept_rels_buf: list[tuple] = []
        self._prov_buf: list[tuple] = []

        # The hyponymy graph, kept in memory so that the per-file cycle check
        # only has to search from the new edges (see check_and_remove_new_cycles).
        # Hyponymy rows are deleted during Phase 1 only by that check.
        self._hyp_children: dict[int, list[int]] = {}
        # One concept pair can have several rows (e.g. both 'class_hyponym_of'
        # and 'instance_hyponym_of'): (src, tgt) -> [(rowid, type_rowid), ...]
        self._hyp_pair_rows: dict[tuple[int, int], list[tuple[int, int]]] = {}
        # Hyponymy rows buffered since the last cycle check:
        # (rowid, src, tgt, type_rowid)
        self._hyp_new: list[tuple[int, int, int, int]] = []

        # Structured conflict records (written to JSON at the end of synthesis)
        self._conflicts: dict[str, list] = {
            'reversed_relations': [],
            'cycles': [],
        }
        # What remove_cross_class_hyponymy() did, by resource
        self.class_report: dict[str, dict[str, list]] = {}

        # Gloss annotations waiting for their senses: (gloss rowid, start,
        # end, the sense's original id)
        self._pending_gloss_annotations: list[tuple[int, int, int, str]] = []

        # Folded English glosses of each concept, and the number of
        # non-English glosses dropped as copies of them, by resource.
        self._english_glosses: dict[int, set[str]] = {}
        self.english_glosses_dropped: dict[str, int] = {}

        # Counters for progress reporting
        self.n_concepts = self.n_lexemes = self.n_wordforms = self.n_pronunciations = 0
        self.n_senses = self.n_glosses = self.n_examples = 0
        self.n_sense_rels = self.n_concept_rels = self.n_prov = self.n_rel_conflicts = 0

    # --- Lookup helpers ---

    def _insert_relation_types(self) -> None:
        """Fill relation_types from the relation registry, parents first."""
        reg = registry()
        rows: list[tuple] = []
        parents: dict[str, str | None] = {}
        for kind in KINDS:
            for name in reg.names(kind):
                rel = reg.get(kind, name)
                if name in parents:
                    continue   # see_also is both a concept and a sense relation
                parents[name] = rel.parent
                self._rel_type_cache[name] = len(parents)
                rows.append((len(parents), name, int(rel.symmetric)))
        self.cur.executemany(
            'INSERT INTO relation_types (rowid, type, symmetric) VALUES (?, ?, ?)', rows)
        self.cur.executemany(
            'UPDATE relation_types SET parent_rowid = ? WHERE rowid = ?',
            [(self._rel_type_cache[parent], self._rel_type_cache[name])
             for name, parent in parents.items() if parent])
        self._symmetric = {rowid for rowid, _name, symmetric in rows if symmetric}

    @staticmethod
    def _get_or_insert_rowid(
        cache: dict, cur: sqlite3.Cursor,
        table: str, col: str, value: str,
    ) -> int:
        """Return the rowid for *value* in *table.col*, inserting if absent.

        Uses INSERT OR IGNORE so concurrent or repeated inserts are safe.
        Results are cached in *cache* to avoid repeated round-trips.
        """
        if value not in cache:
            cur.execute(f'INSERT OR IGNORE INTO {table} ({col}) VALUES (?)', (value,))
            cur.execute(f'SELECT rowid FROM {table} WHERE {col} = ?', (value,))
            cache[value] = cur.fetchone()[0]
        return cache[value]

    def _lang_rowid(self, code: str) -> int:
        if code not in self._lang_cache:
            try:
                name = langcodes.Language.get(code).display_name()
                # langcodes doesn't raise for a code it can't resolve — it
                # returns a descriptive placeholder string instead (e.g.
                # "Unknown language [ua]"). Treat that the same as an
                # exception rather than storing it as if it were a real
                # name.
                if name == f'Unknown language [{code}]':
                    name = None
            except Exception:
                name = None
            self.cur.execute(
                'INSERT INTO languages (code, name) VALUES (?, ?)', (code, name)
            )
            self._lang_cache[code] = self.cur.lastrowid
        return self._lang_cache[code]

    def _rel_type_rowid(self, rel_type: str) -> int:
        """The rowid of a relation type of the registry.

        Raises:
            KeyError: If the registry has no such type.
        """
        return self._rel_type_cache[rel_type]

    def _prov_resource_rowid(self, code: str) -> int:
        return self._get_or_insert_rowid(
            self._prov_resource_cache, self.prov_cur, 'prov_resources', 'code', code,
        )

    def _prov_table_rowid(self, name: str) -> int:
        return self._get_or_insert_rowid(
            self._prov_table_cache, self.prov_cur, 'prov_tables', 'name', name,
        )

    def _class_of(self, concept_rowid: int) -> str:
        """The class of a concept, by its rowid."""
        return cyg.CLASSES[self._classes[concept_rowid]]

    def _insert_prov(
        self, table_name: str, item_rowid: int,
        prov: list[tuple[str, str | None, str | None]],
    ) -> int:
        """Record where an item came from.

        Args:
            table_name: The item's table ('concepts', 'senses', ...).
            item_rowid: Its rowid.
            prov: (resource code, version, original id) per contributing
                source; version and original id may be None.

        Returns:
            The number of rows recorded.
        """
        # Called once per item (~10M times), so look the caches up directly.
        table_rowid = (self._prov_table_cache.get(table_name)
                       or self._prov_table_rowid(table_name))
        resources = self._prov_resource_cache
        append = self._prov_buf.append
        for resource, version, original_id in prov:
            append((
                table_rowid, item_rowid,
                resources.get(resource) or self._prov_resource_rowid(resource),
                version, original_id,
            ))
        if len(self._prov_buf) >= BATCH_SIZE:
            self._flush_prov()
        return len(prov)

    # --- Element workers (called by process_cyg_file) ---

    def _add_concept(self, cid: str, ili: str | None, cls: str, prov: list[tuple]) -> None:
        """Create a concept.

        Args:
            cid: Its id: 'cili.<ili>' for an ILI concept, else a local id.
            ili: Its ILI, if it has one.
            cls: Its class (cyg.CLASSES).
            prov: Provenance rows (see _insert_prov).

        Raises:
            ValueError: If the id was already created.
        """
        if cid in self.concept_id_to_rowid:
            raise ValueError(f'Duplicate concept id: {cid}')
        if ili is None and cid.startswith('cili.'):
            ili = cid.removeprefix('cili.')
        rowid = self._next_concept_id
        self._next_concept_id += 1
        self._concepts_buf.append((rowid, ili, cls))
        self._classes.append(cyg.CLASSES.index(cls))
        self.concept_id_to_rowid[cid] = rowid
        self._concept_rowid_to_id[rowid] = cid
        self.n_prov += self._insert_prov('concepts', rowid, prov)
        self._concept_ids.update((resource, original_id) for resource, _version, original_id in prov)
        self.n_concepts += 1

    def _add_lexeme(
        self, lid: str, language: str,
        forms: list[tuple[str, list[tuple[str | None, str, str | None]]]],
        prov: list[tuple],
    ) -> None:
        """Create a lexeme, or merge into the one with the same id.

        Args:
            lid: The id lexemes are unified by (see cygnet_build.lmf.lexeme_id,
                given the class).
            language: Language code.
            forms: (written form, [(variety, pronunciation, audio), ...]) in
                rank order; a form seen twice keeps its first occurrence.
            prov: Provenance rows (see _insert_prov).
        """
        if lid in self.lexeme_id_to_rowid:
            # Merge: same lexeme in a second wordnet -- add new wordforms and
            # any new pronunciations (including audio) for existing wordforms.
            lexeme_rowid = self.lexeme_id_to_rowid[lid]
            # The first lexeme's forms may still be buffered (same file).
            self._flush_wordforms()
            existing_rows = self.cur.execute(
                'SELECT rowid, form, rank FROM wordforms WHERE lexeme_rowid = ?', (lexeme_rowid,)
            ).fetchall()
            existing = {form: rowid for rowid, form, _rank in existing_rows}
            new_rank = (max(r for _, _, r in existing_rows) + 1) if existing_rows else 0
            for form, prons in forms:
                form = normalize_form(form)
                if form not in existing:
                    fid = self._next_wordform_id
                    self._next_wordform_id += 1
                    self._wordforms_buf.append(
                        (fid, lexeme_rowid, form, remove_accents(form.lower()), new_rank)
                    )
                    existing[form] = fid
                    new_rank += 1
                    self.n_wordforms += 1
                    for variety, ptext, audio in prons:
                        pid = self._next_pronunciation_id
                        self._next_pronunciation_id += 1
                        self._pronunciations_buf.append((pid, fid, variety, ptext, audio))
                        self.n_pronunciations += 1
                else:
                    # Form exists -- add any pronunciations not already present.
                    # Audio-only records attach to the single existing IPA entry
                    # when unambiguous, rather than adding a redundant record.
                    fid = existing[form]
                    self._flush_pronunciations()
                    existing_prons = self.cur.execute(
                        'SELECT variety, pronunciation, audio FROM pronunciations'
                        ' WHERE wordform_rowid = ?', (fid,)
                    ).fetchall()
                    for variety, ptext, audio in prons:
                        if any(ev == variety and ep == ptext for ev, ep, _ in existing_prons):
                            continue
                        if audio and not ptext:
                            without_audio = [(ev, ep, ea) for ev, ep, ea in existing_prons
                                             if not ea]
                            if len(without_audio) == 1:
                                self.cur.execute(
                                    'UPDATE pronunciations SET audio = ?'
                                    ' WHERE wordform_rowid = ? AND variety IS ? AND pronunciation = ?',
                                    (audio, fid, without_audio[0][0], without_audio[0][1])
                                )
                                ev, ep, _ = without_audio[0]
                                existing_prons = [(v, t, a if (v != ev or t != ep) else audio)
                                                  for v, t, a in existing_prons]
                                continue
                        pid = self._next_pronunciation_id
                        self._next_pronunciation_id += 1
                        self._pronunciations_buf.append((pid, fid, variety, ptext, audio))
                        existing_prons.append((variety, ptext, audio))
                        self.n_pronunciations += 1
            self.n_prov += self._insert_prov('lexemes', lexeme_rowid, prov)
            return

        # Build form rows first; skip the lexeme entirely if it has no form.
        seen: set[str] = set()
        form_rows: list[tuple] = []
        pron_rows: list[tuple] = []  # (fid, variety, text, audio)
        for form, prons in forms:
            form = normalize_form(form)
            if form in seen:
                continue
            seen.add(form)
            fid = self._next_wordform_id
            self._next_wordform_id += 1
            form_rows.append((fid, form, remove_accents(form.lower()), len(form_rows)))
            pron_rows.extend((fid, variety, ptext, audio) for variety, ptext, audio in prons)
        if not form_rows:
            return

        lang_rowid = self._lang_rowid(language)
        lexeme_rowid = self._next_lexeme_id
        self._next_lexeme_id += 1
        self._lexemes_buf.append((lexeme_rowid, lang_rowid))
        self.lexeme_id_to_rowid[lid] = lexeme_rowid
        self.n_prov += self._insert_prov('lexemes', lexeme_rowid, prov)
        self.n_lexemes += 1

        for fid, form, norm, rank in form_rows:
            self._wordforms_buf.append((fid, lexeme_rowid, form, norm, rank))
        self.n_wordforms += len(form_rows)
        if len(self._wordforms_buf) >= BATCH_SIZE:
            self._flush_wordforms()

        for fid, variety, text, audio in pron_rows:
            pid = self._next_pronunciation_id
            self._next_pronunciation_id += 1
            self._pronunciations_buf.append((pid, fid, variety, text, audio))
        self.n_pronunciations += len(pron_rows)

    def _add_sense(self, sid: str, lexeme: str, concept: str, prov: list[tuple]) -> None:
        """Create a sense, unless its lexeme or concept is unknown or the pair
        already has one.

        Args:
            sid: The merged sense id later relations and examples refer to.
            lexeme: The lexeme's id (see _add_lexeme).
            concept: The concept's id (see _add_concept).
            prov: Provenance rows (see _insert_prov).
        """
        lexeme_rowid = self.lexeme_id_to_rowid.get(lexeme)
        concept_rowid = self.concept_id_to_rowid.get(concept)
        if not lexeme_rowid or not concept_rowid:
            return
        key = (lexeme_rowid, concept_rowid)
        if key in self._sense_keys:
            return
        self._sense_keys.add(key)
        sense_rowid = self._next_sense_id
        self._next_sense_id += 1
        self._senses_buf.append((sense_rowid, lexeme_rowid, concept_rowid))
        self.sense_id_to_rowid[sid] = sense_rowid
        self._sense_rowid_to_id[sense_rowid] = sid
        self.n_prov += self._insert_prov('senses', sense_rowid, prov)
        self.n_senses += 1
        if len(self._senses_buf) >= BATCH_SIZE:
            self._flush_senses()

    def _add_gloss(
        self, concept: str, language: str, text: str,
        annotations: list[tuple[int, int, int | str]],
        translated_from: str | None, truncated: bool, prov: list[tuple],
    ) -> None:
        """Add a gloss: the first per (concept, language) is kept, a later
        one only adds its provenance, and a non-English copy of an English
        one is dropped.

        Args:
            concept: The defined concept's id.
            language: The gloss's language code.
            text: The gloss.
            annotations: (start, end, sense) per annotated span: the sense's
                rowid, or its original id when it is not merged yet (it is
                then resolved by resolve_pending_annotations()).
            translated_from: Source language of a machine translation, if any.
            truncated: The source cut the gloss short.
            prov: Provenance rows (see _insert_prov).
        """
        concept_rowid = self.concept_id_to_rowid.get(concept)
        if not concept_rowid:
            return
        if self._is_english_copy(concept_rowid, language, text):
            resource = prov[0][0] if prov else ''
            self.english_glosses_dropped[resource] = (
                self.english_glosses_dropped.get(resource, 0) + 1)
            return
        lang_rowid = self._lang_rowid(language)
        key = (concept_rowid, lang_rowid)
        if key in self._gloss_keys:
            self.n_prov += self._insert_prov('glosses', self._gloss_keys[key], prov)
            return
        gloss_rowid = self._next_gloss_id
        self._next_gloss_id += 1
        self._gloss_keys[key] = gloss_rowid
        translated_from_rowid = self._lang_rowid(translated_from) if translated_from else None
        self._glosses_buf.append(
            (gloss_rowid, concept_rowid, text, lang_rowid, translated_from_rowid, int(truncated))
        )
        self.n_prov += self._insert_prov('glosses', gloss_rowid, prov)
        self.n_glosses += 1

        for start, end, sense in annotations:
            if isinstance(sense, int):
                self._gloss_ann_buf.append((gloss_rowid, start, end, sense))
            else:
                self._pending_gloss_annotations.append((gloss_rowid, start, end, sense))

    def _is_english_copy(
        self, concept_rowid: int, language: str | None, text: str,
    ) -> bool:
        """Record an English gloss, or spot an untranslated copy of one.

        English glosses are remembered (folded) for their concept.  A gloss
        in another language is a copy if, folded, it equals one of them and
        has at least MIN_ENGLISH_COPY_WORDS words.  CILI and OEWN are merged
        first, so the English glosses are already known.

        Args:
            concept_rowid: The defined concept.
            language: The gloss's language code.
            text: The gloss.

        Returns:
            True if the gloss should be dropped.
        """
        folded = fold_gloss(text)
        if is_english(language):
            self._english_glosses.setdefault(concept_rowid, set()).add(folded)
            return False
        return (len(folded.split()) >= MIN_ENGLISH_COPY_WORDS
                and folded in self._english_glosses.get(concept_rowid, ()))

    def _add_example(
        self, text: str, annotations: list[dict], owners: set[str], prov: list[tuple],
    ) -> None:
        """Add an example sentence to the senses it illustrates.

        Args:
            text: The sentence.
            annotations: {'sense', 'start', 'end'} per span marking a sense's
                word (merged sense ids); each annotated sense is an owner too.
            owners: Merged ids of further senses the example belongs to.
            prov: Provenance rows (see _insert_prov).
        """
        referenced = {
            self.sense_id_to_rowid[sid]
            for sid in owners | {a['sense'] for a in annotations}
            if sid in self.sense_id_to_rowid
        }
        if not referenced:
            return

        ex_rowid = self._next_example_id
        self._next_example_id += 1
        self._examples_buf.append((ex_rowid, text))
        self.n_prov += self._insert_prov('examples', ex_rowid, prov)
        self.n_examples += 1

        for sense_rowid in referenced:
            self._sense_ex_buf.append((sense_rowid, ex_rowid))
        for ann in annotations:
            sense_rowid = self.sense_id_to_rowid.get(ann['sense'])
            if sense_rowid:
                self._ex_ann_buf.append(
                    (ex_rowid, ann['start'], ann['end'], sense_rowid)
                )

    def _add_relation(
        self, kind: str, rel_type: str, source: int, target: int,
        subtype: str | None, subtype_label: str | None, prov: list[tuple],
    ) -> None:
        """Add a concept or sense relation, once, in the registry's direction.

        A symmetric relation is stored with the lower rowid as its source.
        A relation whose reverse (same type, source and target swapped) is
        already there is a conflict: it is skipped and recorded.  A second
        copy of a relation is skipped.

        Args:
            kind: 'concept' or 'sense'.
            rel_type: The relation type, a name of the registry.
            source: The source's rowid.
            target: The target's rowid.
            subtype: A finer sub-relation code, if the source gives one.
            subtype_label: Its label.
            prov: Provenance rows (see _insert_prov); the first names the
                resource the relation is attributed to.
        """
        if source == target:
            return
        type_rowid = self._rel_type_cache[rel_type]
        symmetric = type_rowid in self._symmetric
        if symmetric and target < source:
            source, target = target, source
        current_resource = prov[0][0] if prov else ''
        keys = self._concept_rel_keys if kind == 'concept' else self._sense_rel_keys
        names = self._concept_rowid_to_id if kind == 'concept' else self._sense_rowid_to_id

        if not symmetric and (target, source, type_rowid) in keys:
            src_id = names.get(source, f'#{source}')
            tgt_id = names.get(target, f'#{target}')
            prior = keys[(target, source, type_rowid)]
            logger.warning(
                'Reversed %s relation skipped [%s]: %s %s %s '
                '(conflicts with %s %s %s from [%s])',
                kind, current_resource, src_id, rel_type, tgt_id,
                tgt_id, rel_type, src_id, prior,
            )
            self._conflicts['reversed_relations'].append({
                'resource_id': current_resource,
                'kind': kind,
                'src': src_id,
                'rel': rel_type,
                'tgt': tgt_id,
                'prior_resource': prior,
            })
            self.n_rel_conflicts += 1
            return

        key = (source, target, type_rowid)
        if key in keys:
            return
        keys[key] = current_resource
        if kind == 'concept':
            rowid = self._next_concept_rel_id
            self._next_concept_rel_id += 1
            self._concept_rels_buf.append(
                (rowid, source, target, type_rowid, subtype, subtype_label))
            self.n_prov += self._insert_prov('concept_relations', rowid, prov)
            self.n_concept_rels += 1
            if rel_type in HYPONYM_TYPES:
                self._hyp_new.append((rowid, source, target, type_rowid))
        else:
            rowid = self._next_sense_rel_id
            self._next_sense_rel_id += 1
            self._sense_rels_buf.append(
                (rowid, source, target, type_rowid, subtype, subtype_label))
            self.n_prov += self._insert_prov('sense_relations', rowid, prov)
            self.n_sense_rels += 1

    def _add_concept_relation(
        self, rel_type: str, source_id: str, target_id: str,
        subtype: str | None, subtype_label: str | None, prov: list[tuple],
    ) -> None:
        """Add a concept relation by the concepts' ids; see _add_relation."""
        source = self.concept_id_to_rowid.get(source_id)
        target = self.concept_id_to_rowid.get(target_id)
        if source and target:
            self._add_relation('concept', rel_type, source, target, subtype, subtype_label, prov)

    def _add_sense_relation(
        self, rel_type: str, source_id: str, target_id: str,
        subtype: str | None, subtype_label: str | None, prov: list[tuple],
    ) -> None:
        """Add a sense relation by the senses' merged ids; see _add_relation."""
        source = self.sense_id_to_rowid.get(source_id)
        target = self.sense_id_to_rowid.get(target_id)
        if source and target:
            self._add_relation('sense', rel_type, source, target, subtype, subtype_label, prov)

    # --- Flush helpers ---

    def _flush_concepts(self) -> None:
        if self._concepts_buf:
            self.cur.executemany(
                'INSERT INTO concepts (rowid, ili, class) VALUES (?, ?, ?)',
                self._concepts_buf,
            )
            self._concepts_buf.clear()

    def _flush_lexemes(self) -> None:
        if self._lexemes_buf:
            self.cur.executemany(
                'INSERT INTO lexemes (rowid, language_rowid) VALUES (?, ?)',
                self._lexemes_buf,
            )
            self._lexemes_buf.clear()

    def _flush_wordforms(self) -> None:
        if self._wordforms_buf:
            self.cur.executemany(
                'INSERT INTO wordforms '
                '(rowid, lexeme_rowid, form, normalized_form, rank) VALUES (?, ?, ?, ?, ?)',
                self._wordforms_buf,
            )
            self._wordforms_buf.clear()

    def _flush_pronunciations(self) -> None:
        if self._pronunciations_buf:
            self.cur.executemany(
                'INSERT INTO pronunciations '
                '(rowid, wordform_rowid, variety, pronunciation, audio) VALUES (?, ?, ?, ?, ?)',
                self._pronunciations_buf,
            )
            self._pronunciations_buf.clear()

    def _flush_senses(self) -> None:
        if self._senses_buf:
            self.cur.executemany(
                'INSERT INTO senses (rowid, lexeme_rowid, concept_rowid) VALUES (?, ?, ?)',
                self._senses_buf,
            )
            self._senses_buf.clear()

    def _flush_glosses(self) -> None:
        if self._glosses_buf:
            self.cur.executemany(
                'INSERT INTO glosses '
                '(rowid, concept_rowid, gloss, language_rowid, translated_from_rowid, truncated) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                self._glosses_buf,
            )
            self._glosses_buf.clear()

    def _flush_gloss_ann(self) -> None:
        if self._gloss_ann_buf:
            self.cur.executemany(
                'INSERT INTO gloss_annotations '
                '(gloss_rowid, start_offset, end_offset, sense_rowid) '
                'VALUES (?, ?, ?, ?)',
                self._gloss_ann_buf,
            )
            self._gloss_ann_buf.clear()

    def _flush_examples(self) -> None:
        if self._examples_buf:
            self.cur.executemany(
                'INSERT INTO examples (rowid, example) VALUES (?, ?)',
                self._examples_buf,
            )
            self._examples_buf.clear()

    def _flush_ex_ann(self) -> None:
        if self._ex_ann_buf:
            self.cur.executemany(
                'INSERT INTO example_annotations '
                '(example_rowid, start_offset, end_offset, sense_rowid) '
                'VALUES (?, ?, ?, ?)',
                self._ex_ann_buf,
            )
            self._ex_ann_buf.clear()

    def _flush_sense_ex(self) -> None:
        if self._sense_ex_buf:
            self.cur.executemany(
                'INSERT INTO sense_examples (sense_rowid, example_rowid) VALUES (?, ?)',
                self._sense_ex_buf,
            )
            self._sense_ex_buf.clear()

    def _flush_sense_rels(self) -> None:
        if self._sense_rels_buf:
            self.cur.executemany(
                'INSERT INTO sense_relations '
                '(rowid, source_rowid, target_rowid, type_rowid, subtype, subtype_label) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                self._sense_rels_buf,
            )
            self._sense_rels_buf.clear()

    def _flush_concept_rels(self) -> None:
        if self._concept_rels_buf:
            self.cur.executemany(
                'INSERT INTO concept_relations '
                '(rowid, source_rowid, target_rowid, type_rowid, subtype, subtype_label) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                self._concept_rels_buf,
            )
            self._concept_rels_buf.clear()

    def _flush_prov(self) -> None:
        if self._prov_buf:
            self.prov_cur.executemany(
                'INSERT INTO provenance '
                '(table_rowid, item_rowid, resource_rowid, version, original_id) '
                'VALUES (?, ?, ?, ?, ?)',
                self._prov_buf,
            )
            self._prov_buf.clear()

    def _flush_all(self) -> None:
        """Flush all per-file INSERT buffers using executemany."""
        self._flush_concepts()
        self._flush_lexemes()
        self._flush_wordforms()
        self._flush_pronunciations()
        self._flush_senses()
        self._flush_glosses()
        self._flush_gloss_ann()
        self._flush_examples()
        self._flush_ex_ann()
        self._flush_sense_ex()
        self._flush_sense_rels()
        self._flush_concept_rels()
        self._flush_prov()

    # --- File processing ---

    def process_file(self, path: Path) -> None:
        """Stream one .cyg file (.cyg, .cyg.gz or .cyg.xz) into the DB.

        Args:
            path: The file to merge.

        Raises:
            ValueError: If the file is not a .cyg file: the merge reads
                nothing else (a WN-LMF source is cleaned into one first).
        """
        path = Path(path)
        if not cyg.is_cyg(path) and root_tag(path) != 'CygnetResource':
            raise ValueError(f'{path.name}: not a .cyg file (the merge reads .cyg only)')
        self.process_cyg_file(path)

    def share_concepts(self, cyg_files: Iterable[Path]) -> None:
        """Let concepts of any resource join the multi-lexicon releases'
        shared concepts by their identifier.

        Call it with every file before merging: a concept joins the concept
        its identifier names however the files are ordered, as in the
        MT-gloss step (cygnet_build.mtg), so the two name the concepts alike.

        Args:
            cyg_files: .cyg files; only their "mul" concepts files are read.
        """
        for identifier, cid in shared_concept_ids(cyg_files).items():
            self._shared_concepts.setdefault(identifier, cid)

    def process_cyg_file(self, path: Path) -> None:
        """Stream one .cyg file into the DB.

        The file is trusted (the cleaner wrote it, or it was validated
        against the schema): only the cross-resource work happens here.

        A first pass creates the file's concepts (a concept already there
        leaves the source's id for it, see CONCEPT_IDS) and notes the
        concepts of each lexeme's senses; a second merges everything else.
        A concept without an ILI whose identifier names a shared concept of
        a multi-lexicon release (share_concepts()) joins that concept.  A
        lexeme becomes one merged lexeme per class of its senses' concepts
        (as merged: the first file to bring a concept in gives its class).
        An example that names only a concept (no sense) is not merged.  A
        gloss annotation naming a sense of another file waits for that
        file (resolve_pending_annotations()).

        Args:
            path: The .cyg file.
        """
        header = cyg.read_header(path)
        self._resources.setdefault(header.id, header)
        state = _CygFileState(header)
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Concept):
                self._cyg_concept(rec, state)
            elif isinstance(rec, cyg.Sense):
                state.sense_concepts[rec.signifier].append(state.concept(rec.signified))
            elif not isinstance(rec, cyg.Lexeme):
                break
        self._flush_concepts()
        if state.linked:
            logger.info('  %s: %d concepts joined shared concepts by identifier',
                        header.id, state.linked)
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Concept):
                continue
            if isinstance(rec, cyg.Lexeme):
                self._cyg_lexeme(rec, state)
            elif isinstance(rec, cyg.Sense):
                self._cyg_sense(rec, state)
            elif isinstance(rec, cyg.Gloss):
                self._cyg_gloss(rec, state)
            elif isinstance(rec, cyg.Example):
                self._cyg_example(rec, state)
            elif isinstance(rec, cyg.Relation):
                self._cyg_relation(rec, state)
        self._flush_all()
        for what, n in sorted(state.skipped.items()):
            if n:
                logger.info('  %s: %d %s', path.name, n, what)

    def _cyg_concept(self, rec: 'cyg.Concept', state: _CygFileState) -> None:
        cid = concept_of(rec, self._shared_concepts)
        if cid != rec.id:
            state.remap[rec.id] = cid
            state.linked += 1
        prov = _prov(rec.provenance, state.default(rec.id))
        if cid not in self.concept_id_to_rowid:
            self._add_concept(cid, rec.ili, rec.cls, prov)
            return
        rowid = self.concept_id_to_rowid[cid]
        for row in prov:
            if (row[0], row[2]) not in self._concept_ids:
                self._concept_ids.add((row[0], row[2]))
                self.n_prov += self._insert_prov(CONCEPT_IDS, rowid, [row])

    def _cyg_lexeme(self, rec: 'cyg.Lexeme', state: _CygFileState) -> None:
        concepts = state.sense_concepts.pop(rec.id, None)
        if not concepts:
            state.skipped['lexemes without senses'] += 1
            return
        written = [wf.form for wf in rec.wordforms if wf.form]
        if not rec.wordforms or not rec.wordforms[0].form:
            state.skipped['lexemes without a lemma'] += 1
            return
        lemma = written[0]
        forms = [lemma, *sorted(set(written[1:]) - {lemma})]
        prons: dict[str, list] = defaultdict(list)
        for wf in rec.wordforms:
            prons[wf.form].extend((p.variety, p.text, p.audio) for p in wf.pronunciations
                                  if p.text or p.audio)
        classes = {self._class_of(rowid) for rowid in
                   (self.concept_id_to_rowid.get(c) for c in concepts) if rowid}
        prov = _prov(rec.provenance, state.default(rec.id))
        for cls in sorted(classes):
            lid = lexeme_id(rec.language, cls, forms)
            self._add_lexeme(lid, rec.language, [(f, prons.get(f, [])) for f in forms], prov)
            state.lexemes[(rec.id, cls)] = lid

    def _cyg_sense(self, rec: 'cyg.Sense', state: _CygFileState) -> None:
        cid = state.concept(rec.signified)
        rowid = self.concept_id_to_rowid.get(cid)
        lid = state.lexemes.get((rec.signifier, self._class_of(rowid))) if rowid else None
        if lid is None:
            state.skipped['senses of an unknown lexeme or concept'] += 1
            return
        sid = f'{lid}.{cid}'
        state.senses[rec.id] = sid
        self._add_sense(sid, lid, cid, _prov(rec.provenance, state.default(rec.id)))

    def _cyg_gloss(self, rec: 'cyg.Gloss', state: _CygFileState) -> None:
        annotations: list[tuple[int, int, int | str]] = []
        for start, end, sense in rec.annotations:
            merged = state.senses.get(sense)
            rowid = self.sense_id_to_rowid.get(merged) if merged else None
            annotations.append((start, end, rowid or sense))
        self._add_gloss(state.concept(rec.definiendum), rec.language, rec.text, annotations,
                        rec.translated_from, rec.truncated,
                        _prov(rec.provenance, state.default()))

    def _cyg_example(self, rec: 'cyg.Example', state: _CygFileState) -> None:
        if rec.sense is None:
            state.skipped['examples of a concept (no sense)'] += 1
            return
        owner = state.senses.get(rec.sense)
        if owner is None:
            state.skipped['examples of an unknown sense'] += 1
            return
        annotations = [{'sense': state.senses[sense], 'start': start, 'end': end}
                       for start, end, sense in rec.annotations if sense in state.senses]
        self._add_example(rec.text, annotations, {owner},
                          _prov(rec.provenance, state.default()))

    def _cyg_relation(self, rec: 'cyg.Relation', state: _CygFileState) -> None:
        prov = _prov(rec.provenance, state.default())
        if rec.relation_type not in self._rel_type_cache:
            state.skipped[f'relations of an unknown type ({rec.relation_type})'] += 1
            return
        if rec.kind == 'concept':
            self._add_concept_relation(rec.relation_type, state.concept(rec.source),
                                       state.concept(rec.target), rec.subtype,
                                       rec.subtype_label, prov)
            return
        source, target = state.senses.get(rec.source), state.senses.get(rec.target)
        if source is None or target is None:
            state.skipped['sense relations to an unknown sense'] += 1
            return
        self._add_sense_relation(rec.relation_type, source, target, rec.subtype,
                                 rec.subtype_label, prov)

    def resolve_pending_annotations(self) -> int:
        """Write the gloss annotations whose senses were not merged yet
        when their glosses were (CILI's GlossTag annotations name OEWN's
        senses): the senses are looked up by their original ids in the
        provenance written since.

        Returns:
            The number of annotations written.
        """
        if not self._pending_gloss_annotations:
            return 0
        self._flush_prov()
        wanted = {sense_id for _g, _s, _e, sense_id in self._pending_gloss_annotations}
        self.prov_cur.execute('CREATE TEMP TABLE wanted_senses (original_id TEXT PRIMARY KEY)')
        self.prov_cur.executemany('INSERT OR IGNORE INTO wanted_senses VALUES (?)',
                                  [(w,) for w in wanted])
        rowids = dict(self.prov_cur.execute(
            'SELECT p.original_id, p.item_rowid FROM provenance p '
            'JOIN wanted_senses w ON w.original_id = p.original_id '
            'WHERE p.table_rowid = ?', (self._prov_table_rowid('senses'),)))
        self.prov_cur.execute('DROP TABLE wanted_senses')
        n = 0
        for gloss_rowid, start, end, sense_id in self._pending_gloss_annotations:
            rowid = rowids.get(sense_id)
            if gloss_rowid and rowid:
                self._gloss_ann_buf.append((gloss_rowid, start, end, rowid))
                n += 1
        self._pending_gloss_annotations.clear()
        self._flush_gloss_ann()
        return n

    # --- Post-processing (run after all files are loaded) ---

    def merge_case_variants(self) -> dict[str, int]:
        """
        Consolidate senses where variant lexemes map to the same concept.

        Lexemes in the same language whose lemmas are equal under
        fold_lemma() (e.g. 'Bank'/'bank', 'ＶＩＰ'/'VIP') and that have a
        sense for the same concept (so of the same class) are merged: all
        wordforms move to the lowest-rowid lexeme, the duplicate sense is
        deleted, and all references are updated.  Lexemes whose readings
        differ (homographs such as 物 もの/ぶつ) are left apart; see
        reading_clusters().

        Returns:
            Senses removed, as {'identical': n, 'variant': n}: 'identical'
            for lexemes with exactly the same lemma, 'variant' for case or
            width variants.
        """
        self.conn.create_function('fold_lemma', 1, fold_lemma, deterministic=True)
        groups = self.cur.execute("""
            SELECT GROUP_CONCAT(s.rowid || ':' || x.rowid)
            FROM senses s
            JOIN lexemes   x ON s.lexeme_rowid = x.rowid
            JOIN wordforms f ON f.lexeme_rowid = x.rowid AND f.rank = 0
            GROUP BY fold_lemma(f.form), x.language_rowid, s.concept_rowid
            HAVING COUNT(*) > 1
        """).fetchall()

        removed = {'identical': 0, 'variant': 0}
        for (members,) in groups:
            sense_of: dict[int, int] = {}
            for pair in members.split(','):
                sense_rowid, lexeme_rowid = map(int, pair.split(':'))
                if sense_rowid < sense_of.get(lexeme_rowid, sense_rowid + 1):
                    sense_of[lexeme_rowid] = sense_rowid
            if len(sense_of) < 2:
                continue
            for cluster in reading_clusters(self._reading_signatures(list(sense_of))):
                if len(cluster) < 2:
                    continue
                keep_lexeme, *others = cluster
                identical, variant = self._merge_variant_senses(
                    keep_lexeme, sense_of[keep_lexeme],
                    [(sense_of[x], x) for x in others],
                )
                removed['identical'] += identical
                removed['variant'] += variant

        # Dedup any sense_relations that became identical after the redirect
        self._dedup_sense_relations()
        return removed

    def _dedup_sense_relations(self) -> None:
        """Remove sense relations that became copies of others (or loops)
        when senses were merged; a symmetric one is put back in its order."""
        if self._symmetric:
            marks = ','.join('?' * len(self._symmetric))
            self.cur.execute(f"""
                UPDATE sense_relations
                SET source_rowid = target_rowid, target_rowid = source_rowid
                WHERE type_rowid IN ({marks}) AND source_rowid > target_rowid
            """, sorted(self._symmetric))
        self.cur.execute('DELETE FROM sense_relations WHERE source_rowid = target_rowid')
        self.cur.execute("""
            DELETE FROM sense_relations WHERE rowid NOT IN (
                SELECT MIN(rowid)
                FROM sense_relations
                GROUP BY source_rowid, target_rowid, type_rowid
            )
        """)

    def _reading_signatures(self, lexemes: list[int]) -> dict[int, frozenset]:
        """Return each lexeme's non-lemma forms and pronunciations.

        Forms that only vary the lemma (e.g. 'bank' moved onto 'Bank' by an
        earlier merge) are not readings and are left out.

        Args:
            lexemes: Lexeme rowids.

        Returns:
            Lexeme rowid -> frozenset of ('form', text) and ('pron', text) items.
        """
        sigs: dict[int, set] = {x: set() for x in lexemes}
        marks = ','.join('?' * len(lexemes))
        rows = self.cur.execute(f"""
            SELECT f.lexeme_rowid, f.form, f.rank, p.pronunciation
            FROM wordforms f
            LEFT JOIN pronunciations p ON p.wordform_rowid = f.rowid
            WHERE f.lexeme_rowid IN ({marks})
        """, lexemes).fetchall()
        lemma_folds = {(x, fold_lemma(form)) for x, form, rank, _ in rows if rank == 0}
        for lexeme_rowid, form, rank, pron in rows:
            if rank > 0 and (lexeme_rowid, fold_lemma(form)) not in lemma_folds:
                sigs[lexeme_rowid].add(('form', form))
            if pron:
                sigs[lexeme_rowid].add(('pron', pron))
        return {x: frozenset(s) for x, s in sigs.items()}

    def _copy_wordforms(self, source_lexeme: int, target_lexeme: int,
                        existing_forms: set[str], next_rank: int) -> int:
        """Copy a lexeme's wordforms (and their pronunciations) that another
        lexeme lacks onto it, ranked after its own.

        Returns:
            The next free rank of the target lexeme.
        """
        for old_form_rowid, form, norm_form in self.cur.execute(
            'SELECT rowid, form, normalized_form FROM wordforms '
            'WHERE lexeme_rowid = ? ORDER BY rank', (source_lexeme,),
        ).fetchall():
            if form in existing_forms:
                continue
            self.cur.execute(
                'INSERT INTO wordforms (lexeme_rowid, form, normalized_form, rank) '
                'VALUES (?, ?, ?, ?)', (target_lexeme, form, norm_form, next_rank))
            next_rank += 1
            existing_forms.add(form)
            self.cur.execute(
                'INSERT INTO pronunciations (wordform_rowid, variety, pronunciation, audio)'
                ' SELECT ?, variety, pronunciation, audio'
                ' FROM pronunciations WHERE wordform_rowid = ?',
                (self.cur.lastrowid, old_form_rowid),
            )
        return next_rank

    def _merge_sense_into(self, keep_sense: int, sense_rowid: int) -> None:
        """Merge one sense into another: its provenance joins the kept
        sense's, every reference to it is redirected, and it is deleted."""
        prov_senses_rowid = self._prov_table_rowid('senses')
        existing_prov = set(
            r[0] for r in self.prov_cur.execute(
                'SELECT original_id FROM provenance '
                'WHERE table_rowid = ? AND item_rowid = ?',
                (prov_senses_rowid, keep_sense),
            ).fetchall()
        )
        for res_rowid, version, orig_id in self.prov_cur.execute(
            'SELECT resource_rowid, version, original_id FROM provenance '
            'WHERE table_rowid = ? AND item_rowid = ?',
            (prov_senses_rowid, sense_rowid),
        ).fetchall():
            if orig_id not in existing_prov:
                self.prov_cur.execute(
                    'INSERT INTO provenance '
                    '(table_rowid, item_rowid, resource_rowid, version, original_id) '
                    'VALUES (?, ?, ?, ?, ?)',
                    (prov_senses_rowid, keep_sense, res_rowid, version, orig_id),
                )
                existing_prov.add(orig_id)

        for table, col in [
            ('sense_relations',     'source_rowid'),
            ('sense_relations',     'target_rowid'),
            ('example_annotations', 'sense_rowid'),
            ('gloss_annotations',   'sense_rowid'),
            ('sense_examples',      'sense_rowid'),
        ]:
            self.cur.execute(
                f'UPDATE {table} SET {col} = ? WHERE {col} = ?',
                (keep_sense, sense_rowid),
            )
        self.cur.execute('DELETE FROM senses WHERE rowid = ?', (sense_rowid,))
        self.prov_cur.execute(
            'DELETE FROM provenance WHERE table_rowid = ? AND item_rowid = ?',
            (prov_senses_rowid, sense_rowid),
        )

    def _merge_variant_senses(
        self, keep_lexeme: int, keep_sense: int,
        variants: list[tuple[int, int]],
    ) -> tuple[int, int]:
        """Merge variant lexemes' senses into one surviving sense.

        Args:
            keep_lexeme: Lexeme that receives the variants' wordforms.
            keep_sense: keep_lexeme's sense, which survives.
            variants: (sense rowid, lexeme rowid) pairs to merge and delete.

        Returns:
            Senses removed whose lemma was identical to keep_lexeme's, and
            those that were case or width variants of it.
        """
        identical_count = 0
        rows = self.cur.execute(
            'SELECT form, rank FROM wordforms WHERE lexeme_rowid = ?', (keep_lexeme,)
        ).fetchall()
        existing_forms = {form for form, _ in rows}
        lemmas = {form for form, rank in rows if rank == 0}
        next_rank = max(rank for _, rank in rows) + 1

        for sense_rowid, lexeme_rowid in variants:
            identical_count += any(form in lemmas for (form,) in self.cur.execute(
                'SELECT form FROM wordforms WHERE lexeme_rowid = ? AND rank = 0', (lexeme_rowid,)))
            # Move wordforms from the non-canonical lexeme to keep_lexeme,
            # ranked after its own so that it keeps a single lemma
            next_rank = self._copy_wordforms(lexeme_rowid, keep_lexeme, existing_forms, next_rank)
            self._merge_sense_into(keep_sense, sense_rowid)
        return identical_count, len(variants) - identical_count

    # --- No cross-class hyponymy ---

    def remove_cross_class_hyponymy(self) -> dict[str, int]:
        """Make every hyponymy relation join two concepts of one class.

        The Cygnet paper's relabelling (§5.1, "Merging Ontologies"), run
        once the concepts are unified and the cycles removed:

        1. A CILI concept's class is fixed: CILI is the reference.
        2. The hyponymy hierarchy (hyponym_of and its subtypes) is walked
           from its roots down.  A concept without an ILI whose hypernyms
           all have one class, other than its own, takes that class.  As
           its hypernyms are relabelled before it, a chain of mislabelled
           concepts is fixed in one pass.
        3. A hyponymy relation that still joins two classes (two CILI
           concepts, a concept whose hypernyms disagree) is removed.
        4. A relabelled concept's senses move to the lexeme of its new
           class (see _move_senses_to_class()).

        Each relabelling and removal is logged and kept, by the resource
        it came from, in ``class_report`` (write_class_report()).

        Returns:
            {'relabelled': concepts relabelled, 'removed': relations removed}.
        """
        self._flush_all()
        family = [self._rel_type_cache[name] for name in HYPONYM_TYPES]
        marks = ','.join('?' * len(family))
        edges = self.cur.execute(
            f'SELECT rowid, source_rowid, target_rowid, type_rowid FROM concept_relations '
            f'WHERE type_rowid IN ({marks}) ORDER BY rowid', family).fetchall()
        hypernyms: dict[int, list[int]] = defaultdict(list)
        hyponyms: dict[int, list[int]] = defaultdict(list)
        for _rowid, src, tgt, _type in edges:
            hypernyms[src].append(tgt)
            hyponyms[tgt].append(src)
        nodes = set(hypernyms) | set(hyponyms)
        fixed = {rowid for (rowid,) in self.cur.execute(
            'SELECT rowid FROM concepts WHERE ili IS NOT NULL')} & nodes

        # Top-down: a concept is reached once all its hypernyms have been.
        waiting = {n: len(hypernyms.get(n, ())) for n in nodes}
        queue = deque(sorted(n for n, k in waiting.items() if k == 0))
        relabelled: list[tuple[int, str, str]] = []
        while queue:
            node = queue.popleft()
            if node in hypernyms and node not in fixed:
                found = {self._classes[h] for h in hypernyms[node]}
                if len(found) == 1:
                    new = found.pop()
                    if new != self._classes[node]:
                        relabelled.append((node, self._class_of(node), cyg.CLASSES[new]))
                        self._classes[node] = new
            for child in hyponyms.get(node, ()):
                waiting[child] -= 1
                if waiting[child] == 0:
                    queue.append(child)

        self.cur.executemany('UPDATE concepts SET class = ? WHERE rowid = ?',
                             [(new, node) for node, _old, new in relabelled])
        removed = [(rowid, src, tgt, type_rowid) for rowid, src, tgt, type_rowid in edges
                   if self._classes[src] != self._classes[tgt]]
        self.cur.executemany('DELETE FROM concept_relations WHERE rowid = ?',
                             [(rowid,) for rowid, *_ in removed])
        for rowid, src, tgt, type_rowid in removed:
            self._concept_rel_keys.pop((src, tgt, type_rowid), None)
            rows = self._hyp_pair_rows.get((src, tgt), [])
            if (rowid, type_rowid) in rows:
                rows.remove((rowid, type_rowid))
                if not rows:
                    del self._hyp_pair_rows[(src, tgt)]
                    self._hyp_children[src].remove(tgt)
        self.n_concept_rels -= len(removed)
        self._move_senses_to_class({node: new for node, _old, new in relabelled})
        self._report_cross_class(relabelled, removed)
        return {'relabelled': len(relabelled), 'removed': len(removed)}

    def _resources_of(self, table: str, rowids: Collection[int]) -> dict[int, list[str]]:
        """The resources the provenance names for some items of a table."""
        if not rowids:
            return {}
        self._flush_prov()
        table_rowid = self._prov_table_rowid(table)
        found: dict[int, list[str]] = defaultdict(list)
        wanted = sorted(set(rowids))
        for start in range(0, len(wanted), 500):
            chunk = wanted[start:start + 500]
            for item, code in self.prov_cur.execute(
                'SELECT p.item_rowid, r.code FROM provenance p '
                'JOIN prov_resources r ON r.rowid = p.resource_rowid '
                f'WHERE p.table_rowid = ? AND p.item_rowid IN ({",".join("?" * len(chunk))}) '
                'ORDER BY p.rowid', (table_rowid, *chunk)):
                if code not in found[item]:
                    found[item].append(code)
        return found

    def _report_cross_class(self, relabelled: list[tuple[int, str, str]],
                            removed: list[tuple[int, int, int, int]]) -> None:
        """Log what remove_cross_class_hyponymy() did, by resource."""
        names = {rowid: name for name, rowid in self._rel_type_cache.items()}
        concept_sources = self._resources_of('concepts', [node for node, _o, _n in relabelled])
        relation_sources = self._resources_of('concept_relations', [r[0] for r in removed])
        cid = self._concept_rowid_to_id.get
        for node, old, new in relabelled:
            for code in concept_sources.get(node) or ['']:
                self.class_report.setdefault(code, {'relabelled': [], 'removed': []})[
                    'relabelled'].append({'concept': cid(node, f'#{node}'), 'from': old, 'to': new})
                logger.warning('Relabelled [%s]: %s %s -> %s (its hypernyms are %s)',
                               code, cid(node, f'#{node}'), old, new, new)
        for rowid, src, tgt, type_rowid in removed:
            for code in relation_sources.get(rowid) or ['']:
                self.class_report.setdefault(code, {'relabelled': [], 'removed': []})[
                    'removed'].append({'source': cid(src, f'#{src}'), 'type': names[type_rowid],
                                       'target': cid(tgt, f'#{tgt}'),
                                       'classes': [self._class_of(src), self._class_of(tgt)]})
                logger.warning('Cross-class hyponymy removed [%s]: %s (%s) %s %s (%s)',
                               code, cid(src, f'#{src}'), self._class_of(src), names[type_rowid],
                               cid(tgt, f'#{tgt}'), self._class_of(tgt))

    def write_class_report(self, path: Path) -> None:
        """Write what remove_cross_class_hyponymy() did, by resource, as JSON:
        {resource: {'relabelled': [{'concept', 'from', 'to'}], 'removed':
        [{'source', 'type', 'target', 'classes'}]}}.

        Args:
            path: Where to write it (beside the cleaning logs).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(sorted(self.class_report.items())), indent=1,
                                   ensure_ascii=False), encoding='utf-8')

    def _move_senses_to_class(self, new_class: dict[int, str]) -> int:
        """Move the senses of relabelled concepts to the lexemes of their
        new class: the lexeme of the same language and wordforms, made (as a
        copy of the old one) when there is none.  A lexeme left with no
        senses goes in remove_orphans().

        Args:
            new_class: Concept rowid -> its new class.

        Returns:
            The number of senses moved.
        """
        if not new_class:
            return 0
        rows: list[tuple[int, int, int]] = []
        concepts = sorted(new_class)
        for start in range(0, len(concepts), 500):
            chunk = concepts[start:start + 500]
            rows += self.cur.execute(
                'SELECT rowid, lexeme_rowid, concept_rowid FROM senses '
                f'WHERE concept_rowid IN ({",".join("?" * len(chunk))}) ORDER BY rowid',
                chunk).fetchall()
        wanted = {lexeme for _s, lexeme, _c in rows}
        lexeme_ids = {rowid: lid for lid, rowid in self.lexeme_id_to_rowid.items()
                      if rowid in wanted}
        moved = 0
        for sense, lexeme, concept in rows:
            language, _cls, forms = lexeme_ids[lexeme].split('.', 2)
            lid = f'{language}.{new_class[concept]}.{forms}'
            target = self.lexeme_id_to_rowid.get(lid) or self._copy_lexeme(lexeme, lid)
            self._sense_keys.discard((lexeme, concept))
            if (target, concept) in self._sense_keys:
                (keep,) = self.cur.execute(
                    'SELECT rowid FROM senses WHERE lexeme_rowid = ? AND concept_rowid = ?',
                    (target, concept)).fetchone()
                self._merge_sense_into(keep, sense)
            else:
                self._sense_keys.add((target, concept))
                self.cur.execute('UPDATE senses SET lexeme_rowid = ? WHERE rowid = ?',
                                 (target, sense))
            moved += 1
        self._dedup_sense_relations()
        return moved

    def _copy_lexeme(self, lexeme: int, lid: str) -> int:
        """A new lexeme with the language, wordforms, pronunciations and
        provenance of another; returns its rowid."""
        rowid = self._next_lexeme_id
        self._next_lexeme_id += 1
        self.cur.execute('INSERT INTO lexemes (rowid, language_rowid) '
                         'SELECT ?, language_rowid FROM lexemes WHERE rowid = ?', (rowid, lexeme))
        self._copy_wordforms(lexeme, rowid, set(), 0)
        table = self._prov_table_rowid('lexemes')
        self.prov_cur.execute(
            'INSERT INTO provenance (table_rowid, item_rowid, resource_rowid, version, original_id) '
            'SELECT table_rowid, ?, resource_rowid, version, original_id FROM provenance '
            'WHERE table_rowid = ? AND item_rowid = ?', (rowid, table, lexeme))
        self.lexeme_id_to_rowid[lid] = rowid
        self.n_lexemes += 1
        return rowid

    def _leave_out(self, table: str, where: str) -> int:
        """Delete the rows of a table that match, remembering their rowids
        in ``left_out``.

        Args:
            table: 'concepts', 'senses' or 'concept_relations'.
            where: The SQL condition for a row to go.

        Returns:
            The number of rows deleted.
        """
        gone = {rowid for (rowid,) in self.cur.execute(f'SELECT rowid FROM {table} WHERE {where}')}
        self.cur.execute(f'DELETE FROM {table} WHERE {where}')
        self.left_out[table] |= gone
        return len(gone)

    def cascade_delete(self) -> dict[str, int]:
        """Remove concepts with no gloss and cascade to dependent rows.

        Returns:
            The number of rows removed, by table.  The rowids of the
            concepts, senses and concept relations removed stay in
            ``left_out``, for write_wordnet_summaries().
        """
        counts: dict[str, int] = {}

        counts['concepts'] = self._leave_out(
            'concepts', 'rowid NOT IN (SELECT concept_rowid FROM glosses)')
        counts['senses'] = self._leave_out(
            'senses', 'concept_rowid NOT IN (SELECT rowid FROM concepts)')
        self.cur.execute("""
            DELETE FROM sense_relations
            WHERE source_rowid NOT IN (SELECT rowid FROM senses)
               OR target_rowid NOT IN (SELECT rowid FROM senses)
        """)
        counts['sense_relations'] = self.cur.rowcount
        counts['concept_relations'] = self._leave_out(
            'concept_relations', 'source_rowid NOT IN (SELECT rowid FROM concepts) '
            'OR target_rowid NOT IN (SELECT rowid FROM concepts)')
        self.cur.execute("""
            DELETE FROM sense_examples
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        self.cur.execute("""
            DELETE FROM example_annotations
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        self.cur.execute("""
            DELETE FROM gloss_annotations
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        self.cur.execute("""
            DELETE FROM glosses
            WHERE concept_rowid NOT IN (SELECT rowid FROM concepts)
        """)
        counts['glosses'] = self.cur.rowcount
        self.cur.execute("""
            DELETE FROM examples
            WHERE rowid NOT IN (SELECT example_rowid FROM sense_examples)
        """)
        counts['examples'] = self.cur.rowcount
        self.cur.execute("""
            DELETE FROM example_annotations
            WHERE example_rowid NOT IN (SELECT rowid FROM examples)
        """)
        return counts

    def remove_orphans(self) -> int:
        """Remove lexemes (and their wordforms/pronunciations) that have no remaining senses."""
        self.cur.execute("""
            DELETE FROM lexemes
            WHERE rowid NOT IN (SELECT DISTINCT lexeme_rowid FROM senses)
        """)
        n = self.cur.rowcount
        self.cur.execute("""
            DELETE FROM wordforms
            WHERE lexeme_rowid NOT IN (SELECT rowid FROM lexemes)
        """)
        self.cur.execute("""
            DELETE FROM pronunciations
            WHERE wordform_rowid NOT IN (SELECT rowid FROM wordforms)
        """)
        return n

    def compute_sense_indices(self) -> None:
        """Assign sense_index: position among senses sharing (language, lemma_lower, class)."""
        self.cur.execute("""
            UPDATE senses SET sense_index = sub.idx FROM (
                SELECT s.rowid AS sid,
                       ROW_NUMBER() OVER (
                           PARTITION BY x.language_rowid, LOWER(f.form), c.class
                           ORDER BY s.rowid
                       ) AS idx
                FROM senses s
                JOIN lexemes   x ON s.lexeme_rowid  = x.rowid
                JOIN wordforms f ON f.lexeme_rowid  = x.rowid AND f.rank = 0
                JOIN concepts  c ON s.concept_rowid = c.rowid
            ) sub WHERE senses.rowid = sub.sid
        """)

    @staticmethod
    def _tarjan_cyclic_sccs(
        nodes: set[int], children: dict[int, list[int]]
    ) -> list[list[int]]:
        """Iterative Tarjan's SCC; returns only SCCs that contain a cycle."""
        index_counter = [0]
        index: dict[int, int] = {}
        lowlink: dict[int, int] = {}
        on_stack: dict[int, bool] = {}
        scc_stack: list[int] = []
        cyclic_sccs: list[list[int]] = []

        for start in nodes:
            if start in index:
                continue
            dfs_stack: list[tuple[int, object]] = [
                (start, iter(children.get(start, [])))
            ]
            index[start] = lowlink[start] = index_counter[0]
            index_counter[0] += 1
            on_stack[start] = True
            scc_stack.append(start)

            while dfs_stack:
                v, nbrs = dfs_stack[-1]
                advanced = False
                for w in nbrs:
                    if w not in index:
                        index[w] = lowlink[w] = index_counter[0]
                        index_counter[0] += 1
                        on_stack[w] = True
                        scc_stack.append(w)
                        dfs_stack.append((w, iter(children.get(w, []))))
                        advanced = True
                        break
                    elif on_stack.get(w):
                        lowlink[v] = min(lowlink[v], index[w])
                if not advanced:
                    dfs_stack.pop()
                    if dfs_stack:
                        lowlink[dfs_stack[-1][0]] = min(
                            lowlink[dfs_stack[-1][0]], lowlink[v]
                        )
                    if lowlink[v] == index[v]:
                        scc: list[int] = []
                        while True:
                            w = scc_stack.pop()
                            on_stack[w] = False
                            scc.append(w)
                            if w == v:
                                break
                        if len(scc) > 1 or (
                            scc[0] in children and scc[0] in children[scc[0]]
                        ):
                            cyclic_sccs.append(scc)
        return cyclic_sccs

    @staticmethod
    def _bfs_path(
        start: int,
        end: int,
        scc_set: set[int],
        children: dict[int, list[int]],
        exclude_edge: tuple[int, int],
    ) -> list[int]:
        """BFS from start to end within scc_set, skipping one specific edge."""
        queue: deque[list[int]] = deque([[start]])
        visited = {start}
        while queue:
            path = queue.popleft()
            node = path[-1]
            for nbr in children.get(node, []):
                if (node, nbr) == exclude_edge:
                    continue
                if nbr == end:
                    return path + [end]
                if nbr in scc_set and nbr not in visited:
                    visited.add(nbr)
                    queue.append(path + [nbr])
        return [start, end]

    def check_and_remove_new_cycles(
        self, resource_code: str, first_new_rowid: int
    ) -> int:
        """Remove hyponymy relations introduced by a file that create cycles.

        Identifies edges with rowid >= first_new_rowid that lie within a cyclic
        SCC, removes them, and logs a human-readable description suitable for
        filing upstream bug reports.

        The graph was acyclic before the file, so every new cycle contains one
        of its edges, and the SCC of that edge is reachable from the edge's
        source.  Tarjan therefore only starts from the new edges' sources,
        rather than covering the whole graph.

        Args:
            resource_code: Resource identifier for logging.
            first_new_rowid: Lowest concept_relation rowid assigned to this file.

        Returns:
            Number of cycle-causing edges removed.
        """
        children, pair_rows = self._hyp_children, self._hyp_pair_rows
        for rowid, src, tgt, type_rowid in self._hyp_new:
            if (src, tgt) not in pair_rows:
                children.setdefault(src, []).append(tgt)
            pair_rows.setdefault((src, tgt), []).append((rowid, type_rowid))
        starts = {src for rowid, src, _, _ in self._hyp_new if rowid >= first_new_rowid}
        self._hyp_new.clear()
        if not starts:
            return 0

        # Log every removal against the graph as it was, then update it.
        doomed: list[tuple[int, int, int, int]] = []
        for scc in self._tarjan_cyclic_sccs(starts, children):
            scc_set = set(scc)
            for src in scc_set:
                for tgt in children.get(src, []):
                    if tgt not in scc_set:
                        continue
                    for edge_rowid, type_rowid in pair_rows[(src, tgt)]:
                        if edge_rowid < first_new_rowid:
                            continue
                        chain = self._bfs_path(tgt, src, scc_set, children, (src, tgt))
                        edge = (edge_rowid, src, tgt, type_rowid)
                        self._remove_cycle_edge(resource_code, edge, chain)
                        doomed.append(edge)
        for edge_rowid, src, tgt, type_rowid in doomed:
            rows = pair_rows[(src, tgt)]
            rows.remove((edge_rowid, type_rowid))
            if not rows:
                del pair_rows[(src, tgt)]
                children[src].remove(tgt)
        return len(doomed)

    def _remove_cycle_edge(
        self, resource_code: str, edge: tuple[int, int, int, int], chain: list[int],
    ) -> None:
        """Delete one cycle-closing hyponymy row; log it.

        Args:
            resource_code: Resource identifier for logging.
            edge: (rowid, source, target, type_rowid) of the row to delete.
            chain: The existing path from target back to source.
        """
        edge_rowid, src, tgt, type_rowid = edge
        rel_type = next(name for name, rowid in self._rel_type_cache.items() if rowid == type_rowid)
        src_id = self._concept_rowid_to_id.get(src, f'#{src}')
        tgt_id = self._concept_rowid_to_id.get(tgt, f'#{tgt}')
        chain_ids = [self._concept_rowid_to_id.get(n) or f'#{n}' for n in chain]
        logger.warning(
            'Cycle removed [%s]: %s %s %s (existing chain: %s → %s)',
            resource_code, src_id, rel_type, tgt_id,
            ' → '.join(chain_ids), src_id,
        )
        self._conflicts['cycles'].append({
            'xml_stem': resource_code,
            'src': src_id,
            'rel': rel_type,
            'tgt': tgt_id,
            'chain': chain_ids,
        })
        self._flush_concept_rels()
        self.cur.execute(
            'DELETE FROM concept_relations WHERE rowid = ?', (edge_rowid,)
        )
        self._concept_rel_keys.pop((src, tgt, type_rowid), None)
        self.n_concept_rels -= 1

    def write_conflicts_json(self, path: Path) -> None:
        """Write all collected conflict records to a structured JSON file.

        Args:
            path: Destination path (e.g. ``bin/relation_conflicts.json``).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(self._conflicts, fh, indent=2, ensure_ascii=False)

    def detect_cycles(self) -> int:
        """Validate that no cycles remain in the hyponymy hierarchy.

        Runs Tarjan's SCC on all hyponymy edges; logs a WARNING per cyclic SCC.
        Returns the number of cyclic SCCs found. This should always be 0
        after check_and_remove_new_cycles() has run for every file: if the
        graph was acyclic before a file, any new cycle uses one of that
        file's rows, and all such rows are removed.
        """
        family = [self._rel_type_cache[name] for name in HYPONYM_TYPES]
        ph = ','.join('?' * len(family))
        edges = self.cur.execute(
            f"SELECT source_rowid, target_rowid FROM concept_relations "
            f"WHERE type_rowid IN ({ph})",
            family,
        ).fetchall()

        children: dict[int, list[int]] = {}
        nodes: set[int] = set()
        for src, tgt in edges:
            children.setdefault(src, []).append(tgt)
            nodes.add(src)
            nodes.add(tgt)

        cyclic_sccs = self._tarjan_cyclic_sccs(nodes, children)
        for scc in cyclic_sccs:
            nodes_str = ', '.join(self._concept_rowid_to_id.get(n) or str(n) for n in scc)
            logger.warning('Cyclic SCC remaining after cleanup (%d nodes): %s',
                           len(scc), nodes_str)
        return len(cyclic_sccs)

    def insert_resources(self) -> None:
        """Write the resources: one per .cyg file merged (its header), plus
        those only named in provenance (IMPLICIT_RESOURCES), with the
        number of concepts and senses each contributes."""
        for header in self._resources.values():
            language = None if header.id in BOOKKEEPING_RESOURCES else header.language
            self.cur.execute(
                'INSERT INTO resources '
                '(code, version, label, language_rowid, url, citation, '
                'licence, licence_url, email) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (header.id, header.version, header.label,
                 self._lang_rowid(language) if language else None,
                 header.url, header.citation, header.licence, header.licence_url,
                 header.email),
            )

        # Back-fill resources that appear in provenance but have no header
        self._flush_prov()
        self.prov_cur.execute('SELECT code FROM prov_resources')
        prov_codes = {r[0] for r in self.prov_cur.fetchall()}
        self.cur.execute('SELECT code FROM resources')
        existing = {r[0] for r in self.cur.fetchall()}
        for code in sorted(prov_codes - existing):
            meta = IMPLICIT_RESOURCES.get(code, {})
            lang = meta.get('language')
            licence = licence_url = None
            if meta.get('licence'):
                licence, licence_url = normalise_licence(meta['licence'])
            self.cur.execute(
                'INSERT INTO resources '
                '(code, version, label, language_rowid, url, licence, licence_url, citation) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (code, meta.get('version'), meta.get('label'),
                 self._lang_rowid(lang) if lang else None,
                 meta.get('url'), licence, licence_url, meta.get('citation')),
            )
            print(f'  Added implicit resource: {code}')

        # Compute per-resource concept and sense coverage
        prov_senses_table = self._prov_table_rowid('senses')
        resource_senses: dict[str, set[int]] = {}
        for code, sense_rowid in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ?',
            (prov_senses_table,),
        ):
            resource_senses.setdefault(code, set()).add(sense_rowid)

        if resource_senses:
            sense_to_concept = dict(self.cur.execute(
                'SELECT rowid, concept_rowid FROM senses'
            ).fetchall())
            for code, sense_rowids in resource_senses.items():
                kept = [r for r in sense_rowids if r in sense_to_concept]
                self.cur.execute(
                    'UPDATE resources SET concept_count = ?, sense_count = ? '
                    'WHERE code = ?',
                    (len({sense_to_concept[r] for r in kept}), len(kept), code),
                )
        for code, concept_rowids in self._concept_lexicon_concepts(resource_senses).items():
            self.cur.execute(
                'UPDATE resources SET concept_count = ?, sense_count = 0 WHERE code = ?',
                (len(concept_rowids), code),
            )

        # CILI's row counts every ILI concept, and is there even when no
        # cili.cyg was merged.
        from cygnet_build.cili import CILI_HEADER
        cili_count = self.cur.execute(
            'SELECT COUNT(*) FROM concepts WHERE ili IS NOT NULL').fetchone()[0]
        if self.cur.execute("SELECT COUNT(*) FROM resources WHERE code = 'cili'").fetchone()[0]:
            self.cur.execute("UPDATE resources SET concept_count = ? WHERE code = 'cili'",
                             (cili_count,))
        else:
            h = CILI_HEADER
            self.cur.execute(
                'INSERT INTO resources '
                '(code, version, label, url, licence, licence_url, citation, concept_count) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (h.id, h.version, h.label, h.url, h.licence, h.licence_url, h.citation,
                 cili_count))

    def load_core_concepts(self, tab_path: Path | None = None) -> int:
        """Populate core_concepts from a tab file of ILI codes (one per line).

        Args:
            tab_path: Path to the ILI tab file. Defaults to
                      ``cygnet_build/data/wn-core-ili.tab`` relative to this file.

        Returns:
            Number of core concepts inserted.
        """
        if tab_path is None:
            tab_path = Path(__file__).parent / 'data' / 'wn-core-ili.tab'
        if not tab_path.exists():
            logger.warning('Core ILI file not found: %s', tab_path)
            return 0
        ilis = {
            line.strip() for line in tab_path.read_text().splitlines() if line.strip()
        }
        rows = self.cur.execute(
            'SELECT rowid FROM concepts WHERE ili IN (%s)' % ','.join('?' * len(ilis)),
            list(ilis),
        ).fetchall()
        self.cur.executemany(
            'INSERT INTO core_concepts (concept_rowid) VALUES (?)',
            rows,
        )
        return len(rows)

    def load_arasaac(self, mapping_path: Path) -> int:
        """Populate the arasaac table: the pictogram of each concept whose
        ILI has one.

        This must run before write_concept_details(), which copies the
        pictogram ids into the concept files the web UI reads.

        Args:
            mapping_path: data/araasac-ili.json, {ILI: {lemma: [ARASAAC
                pictogram ids]}}; the first id of an ILI is used.

        Returns:
            The number of concepts given a pictogram; 0 if the file is missing.
        """
        if not mapping_path.exists():
            logger.warning('ARASAAC mapping not found: %s', mapping_path)
            return 0
        with open(mapping_path, encoding='utf-8') as f:
            raw = json.load(f)
        first_id = {ili: next((ids[0] for ids in by_lemma.values() if ids), None)
                    for ili, by_lemma in raw.items()}
        rows = [(rowid, first_id[ili]) for rowid, ili in self.cur.execute(
                    'SELECT rowid, ili FROM concepts WHERE ili IS NOT NULL')
                if first_id.get(ili) is not None]
        self.cur.execute('DELETE FROM arasaac')
        self.cur.executemany('INSERT INTO arasaac (concept_rowid, arasaac_id) VALUES (?, ?)', rows)
        return len(rows)

    def _concept_lexicon_concepts(self, with_senses: Collection[str]) -> dict[str, set[int]]:
        """The concepts of the concepts lexicons: those of language "mul",
        which state concepts for their member lexicons and have no senses
        of their own, so nothing counted through senses finds them.

        Args:
            with_senses: Codes of the resources that have senses.

        Returns:
            {resource code: rowids of the concepts in the build that the
            lexicon has a concept for}, for each "mul" resource without
            senses.
        """
        codes = {code for (code,) in self.cur.execute(
            'SELECT r.code FROM resources r JOIN languages l ON l.rowid = r.language_rowid '
            "WHERE l.code = 'mul'")} - set(with_senses)
        if not codes:
            return {}
        self._flush_prov()
        kept = {rowid for (rowid,) in self.cur.execute('SELECT rowid FROM concepts')}
        found: dict[str, set[int]] = {code: set() for code in codes}
        for code, concept in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'JOIN prov_tables pt ON pt.rowid = p.table_rowid '
            "WHERE pt.name IN ('concepts', ?)", (CONCEPT_IDS,),
        ):
            if code in found and concept in kept:
                found[code].add(concept)
        return found

    def _left_out_by_resource(self) -> dict[str, dict[str, int]]:
        """What each wordnet lost when cascade_delete() removed the concepts
        that have no gloss.

        Returns:
            {resource code: {'synsets': its concepts that were removed,
            'ofSynsets': all its concepts, 'relations': the concept relations
            it states that were removed with them}}, for the wordnets that
            lost a concept (the keys are the web data's).
        """
        if not self.left_out['concepts']:
            return {}
        self._flush_prov()
        lost: dict[str, dict[str, int]] = {}
        gone = self.left_out['concepts']
        for code, concept in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'JOIN prov_tables pt ON pt.rowid = p.table_rowid '
            "WHERE pt.name IN ('concepts', ?)", (CONCEPT_IDS,),
        ):
            counts = lost.setdefault(code, {'synsets': 0, 'ofSynsets': 0, 'relations': 0})
            counts['ofSynsets'] += 1
            counts['synsets'] += concept in gone
        lost = {code: counts for code, counts in lost.items() if counts['synsets']}
        gone = self.left_out['concept_relations']
        for code, relation in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ?', (self._prov_table_rowid('concept_relations'),),
        ):
            if code in lost and relation in gone:
                lost[code]['relations'] += 1
        return lost

    # --- Static web data (still in the shape of schema 1; see web_relation_names()) ---

    def _web_views(self) -> None:
        """Make the temporary views the web-data writers read relations
        from, as schema 1 had them: ``_web_concept_relations`` and
        ``_web_sense_relations`` hold each relation in both directions,
        typed by ``_web_relation_types``, whose names are WN-LMF's (see
        web_relation_names()).  A relation's row has rowid 2n, its inverse
        2n + 1 (with the subtype only if the relation is symmetric).  The views read the tables as they are
        when queried; the SQL function web_pos() gives a class's
        part-of-speech label (web_pos())."""
        self.conn.create_function('web_pos', 1, web_pos, deterministic=True)
        names: dict[str, int] = {}
        rows: list[tuple[int, int, int | None]] = []
        for name, rowid in self._rel_type_cache.items():
            forward, inverse = web_relation_names(name)
            fwd = names.setdefault(forward, len(names) + 1)
            inv = names.setdefault(inverse, len(names) + 1) if inverse else None
            rows.append((rowid, fwd, inv))
        self.cur.execute('CREATE TEMP TABLE _web_relation_types '
                         '(rowid INTEGER PRIMARY KEY, type TEXT NOT NULL UNIQUE)')
        self.cur.executemany('INSERT INTO _web_relation_types VALUES (?, ?)',
                             [(rowid, name) for name, rowid in names.items()])
        self.cur.execute('CREATE TEMP TABLE _web_relation_names '
                         '(type_rowid INTEGER PRIMARY KEY, fwd INTEGER NOT NULL, inv INTEGER)')
        self.cur.executemany('INSERT INTO _web_relation_names VALUES (?, ?, ?)', rows)
        for table in ('concept_relations', 'sense_relations'):
            self.cur.execute(f"""
                CREATE TEMP VIEW _web_{table} AS
                SELECT r.rowid * 2 AS rowid, r.source_rowid, r.target_rowid, w.fwd AS type_rowid,
                       r.subtype, r.subtype_label
                FROM main.{table} r JOIN _web_relation_names w ON w.type_rowid = r.type_rowid
                UNION ALL
                SELECT r.rowid * 2 + 1, r.target_rowid, r.source_rowid, w.inv,
                       CASE WHEN w.inv = w.fwd THEN r.subtype END,
                       CASE WHEN w.inv = w.fwd THEN r.subtype_label END
                FROM main.{table} r JOIN _web_relation_names w ON w.type_rowid = r.type_rowid
                WHERE w.inv IS NOT NULL
            """)

    def write_wordnet_summaries(
        self, out_dir: Path, direction_swaps_path: Path | None = None,
        sources_path: Path | None = None, with_clmf: bool = False,
    ) -> int:
        """Precompute per-resource stats for the Wordnets-tab detail view.

        This used to be a live query the browser ran every time a visitor
        opened a wordnet's detail page: build a temp table of that
        resource's sense rowids inside the WASM-loaded cygnet.db, having
        first fetched them from the separately-loaded provenance.db, then
        run several window-function queries against it. For a large
        resource (millions of provenance rows) that was slow, and it
        forced loading the (large) provenance database just to view a
        handful of summary numbers that are rarely even looked at.

        Doing it once here, natively, removes both costs: one JSON file
        per resource is written to *out_dir*, and the browser no longer
        needs provenance.db at all for this view.

        Args:
            out_dir: Directory to write ``<resource_code>.json`` files into.
            direction_swaps_path: Optional path to the swap config written
                by cygnet_build/steps/00_check_relation_directions.py
                --write-swap-config (see cygnet_build.lmf.
                load_direction_swap_config). When given, each resource's
                summary gets a ``directionSwaps`` list disclosing which
                relation types were auto-corrected before merging, and
                why (reversed/comparable counts vs. OEWN).
            sources_path: Optional sources.json written by Step 1 (see
                cygnet_build.presynth.SOURCES_NAME).  When given, a resource's
                summary gets ``sourceUrl``, the release its project
                published, for the download links.
            with_clmf: The build packages the cleaned files (``build.sh
                --with-clmf``, Step 6).  Only then does a resource's
                summary (with *sources_path*) get ``lmfFile``, the archive
                its cleaned file is packaged as, so the page never links
                to an archive that was not made.

        A wordnet the build leaves something out of gets ``leftOut``.  If
        it lost synsets to cascade_delete() (their concepts have no
        definition): how many of its synsets (``synsets`` of
        ``ofSynsets``), of its senses (``senses`` of ``ofSenses``) and of
        the synset relations it states (``relations``) are not in the
        build.  From the cleaning log beside its file, where sources_path
        is given: ``lowConfidence``, what the cleaner dropped for a
        confidence score under ``threshold``, and ``examples`` of
        ``ofExamples``, the examples no sense could be found for (see
        cleaning_losses()).

        Returns:
            Number of summary files written.
        """
        sources: dict[str, dict] = {}
        if sources_path is not None and sources_path.exists():
            sources = json.loads(sources_path.read_text(encoding='utf-8'))
        direction_swaps_by_code: dict[str, list[dict]] = {}
        if direction_swaps_path is not None and direction_swaps_path.exists():
            swap_data = json.loads(direction_swaps_path.read_text(encoding='utf-8'))
            for res_code, relations in swap_data.items():
                direction_swaps_by_code[res_code] = [
                    {
                        'relationType': rel_type,
                        'reversed': info['reversed'],
                        'comparable': info['comparable'],
                        'reversedShare': info['reversed_share'],
                    }
                    for rel_type, info in relations.items()
                    if info.get('comparable') is not None
                ]
        # Symmetric relations (e.g. 'similar': 'similar') map to themselves
        # and must be kept -- only exclude the *other* side of a genuinely
        # directional pair (e.g. 'hypernym': 'hyponym' excludes 'hyponym').
        inverse_synset_rels = {
            v for k, v in INVERSE_CONCEPT_RELATIONS.items() if k != v
        }
        inverse_sense_rels = {
            v for k, v in INVERSE_SENSE_RELATIONS.items() if k != v
        }
        has_core = self.cur.execute(
            'SELECT COUNT(*) FROM core_concepts'
        ).fetchone()[0] > 0
        core_ex_join = (
            'LEFT JOIN core_concepts cs ON cs.concept_rowid = syn.rowid' if has_core else ''
        )
        core_ex_order = '(cs.concept_rowid IS NULL),' if has_core else ''
        core_rel_join = (
            'LEFT JOIN core_concepts cs ON cs.concept_rowid = sr.source_rowid' if has_core else ''
        )
        core_rel_order = '(cs.concept_rowid IS NULL),' if has_core else ''

        senses_table = self._prov_table_rowid('senses')
        defs_table = self._prov_table_rowid('glosses')

        # One pass over each provenance subset, grouped by resource in
        # Python -- avoids re-scanning provenance.db once per resource
        # (there is no index on resource_rowid).
        resource_senses: dict[str, set[int]] = {}
        for code, item_rowid in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ?',
            (senses_table,),
        ):
            resource_senses.setdefault(code, set()).add(item_rowid)

        def_counts: dict[str, int] = dict(self.prov_cur.execute(
            'SELECT pr.code, COUNT(*) FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ? GROUP BY pr.code',
            (defs_table,),
        ).fetchall())

        lang_by_code: dict[str, str] = dict(self.cur.execute(
            'SELECT r.code, l.code FROM resources r '
            'LEFT JOIN languages l ON l.rowid = r.language_rowid'
        ).fetchall())
        left_out = self._left_out_by_resource()
        cleaned_out = read_left_out(sources_path.parent, sources) if sources else {}

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for stale in out_dir.glob('*.json'):
            stale.unlink()
        # The resource being summarised: its senses, and its synsets (those
        # of its senses, or what a concepts lexicon states: it has no senses).
        self.cur.execute('CREATE TEMP TABLE _sum_senses (id INTEGER PRIMARY KEY)')
        self.cur.execute('CREATE TEMP TABLE _sum_concepts (id INTEGER PRIMARY KEY)')
        concept_lexicons = self._concept_lexicon_concepts(resource_senses)
        resource_senses.update((code, set()) for code in concept_lexicons)
        n_written = 0

        for code, sense_rowids in resource_senses.items():
            self.cur.execute('DELETE FROM _sum_senses')
            self.cur.execute('DELETE FROM _sum_concepts')
            self.cur.executemany(
                'INSERT OR IGNORE INTO _sum_senses VALUES (?)',
                [(r,) for r in sense_rowids],
            )
            if code in concept_lexicons:
                self.cur.executemany(
                    'INSERT OR IGNORE INTO _sum_concepts VALUES (?)',
                    [(r,) for r in concept_lexicons[code]],
                )
            else:
                self.cur.execute(
                    'INSERT OR IGNORE INTO _sum_concepts '
                    'SELECT DISTINCT s.concept_rowid FROM senses s '
                    'WHERE s.rowid IN (SELECT id FROM _sum_senses)')

            pos_rows = self.cur.execute("""
                WITH src AS (
                    SELECT id AS synset_rowid FROM _sum_concepts
                )
                SELECT web_pos(syn.class), COUNT(*) AS cnt,
                       SUM(CASE WHEN syn.ili IS NOT NULL THEN 1 ELSE 0 END) AS with_ili
                FROM src JOIN concepts syn ON syn.rowid = src.synset_rowid
                GROUP BY web_pos(syn.class) ORDER BY cnt DESC
            """).fetchall()
            pos_stats = [
                {'pos': pos, 'cnt': cnt, 'withIli': with_ili}
                for pos, cnt, with_ili in pos_rows
            ]
            total = sum(r['cnt'] for r in pos_stats)
            with_ili_total = sum(r['withIli'] for r in pos_stats)
            ili_pct = round(100 * with_ili_total / total) if total else None

            ex_count = self.cur.execute("""
                SELECT COUNT(*) FROM sense_examples se
                WHERE se.sense_rowid IN (SELECT id FROM _sum_senses)
            """).fetchone()[0]

            lang_code = lang_by_code.get(code) or 'en'

            example_rows = self.cur.execute(f"""
                WITH src_senses AS (
                    SELECT s.rowid, s.concept_rowid, s.sense_index, s.lexeme_rowid
                    FROM senses s WHERE s.rowid IN (SELECT id FROM _sum_senses)
                ),
                ranked AS (
                    SELECT web_pos(syn.class) AS pos, f.form, syn.rowid AS synset_rowid,
                           ROW_NUMBER() OVER (
                               PARTITION BY web_pos(syn.class)
                               ORDER BY {core_ex_order}
                                        (CASE WHEN UNICODE(SUBSTR(f.form,1,1)) BETWEEN 97 AND 122
                                                   OR UNICODE(SUBSTR(f.form,1,1)) >= 128 THEN 0 ELSE 1 END),
                                        ss.sense_index, f.form
                           ) AS rn
                    FROM src_senses ss
                    JOIN concepts syn ON syn.rowid = ss.concept_rowid
                    JOIN lexemes e ON e.rowid = ss.lexeme_rowid
                    JOIN wordforms f ON f.lexeme_rowid = e.rowid AND f.rank = 0
                    JOIN languages l ON l.rowid = e.language_rowid
                    {core_ex_join}
                    WHERE l.code = ?
                )
                SELECT pos, form, synset_rowid FROM ranked WHERE rn <= 5 ORDER BY pos, rn
            """, (lang_code,)).fetchall()
            examples = [
                {'pos': pos, 'form': form, 'synset_rowid': syn_rowid}
                for pos, form, syn_rowid in example_rows
            ]

            rel_rows = self.cur.execute(f"""
                WITH src AS (
                    SELECT id AS synset_rowid FROM _sum_concepts
                ),
                rels AS (
                    SELECT rt.type, sr.source_rowid, sr.target_rowid,
                           COUNT(*) OVER (PARTITION BY rt.type) AS cnt,
                           ROW_NUMBER() OVER (
                               PARTITION BY rt.type
                               ORDER BY {core_rel_order}
                                        (CASE WHEN NOT EXISTS(
                                            SELECT 1 FROM senses s2
                                            JOIN lexemes e2 ON e2.rowid = s2.lexeme_rowid
                                            JOIN languages l2 ON l2.rowid = e2.language_rowid
                                            WHERE s2.concept_rowid = sr.target_rowid AND l2.code = ?
                                        ) THEN 1 ELSE 0 END),
                                        sr.rowid
                           ) AS rn
                    FROM _web_concept_relations sr
                    JOIN src ON src.synset_rowid = sr.source_rowid
                    JOIN _web_relation_types rt ON rt.rowid = sr.type_rowid
                    {core_rel_join}
                )
                SELECT type, cnt, source_rowid, target_rowid
                FROM rels WHERE rn = 1
                ORDER BY cnt DESC
            """, (lang_code,)).fetchall()
            rel_dist = [
                {'type': t, 'cnt': cnt, 'ex_src_rowid': src, 'ex_tgt_rowid': tgt}
                for t, cnt, src, tgt in rel_rows if t not in inverse_synset_rels
            ]

            sense_rel_rows = self.cur.execute("""
                WITH rels AS (
                    SELECT rt.type,
                           sr.source_rowid, sr.target_rowid,
                           COUNT(*) OVER (PARTITION BY rt.type) AS cnt,
                           ROW_NUMBER() OVER (PARTITION BY rt.type ORDER BY sr.rowid) AS rn
                    FROM _web_sense_relations sr
                    JOIN _sum_senses ws ON ws.id = sr.source_rowid
                    JOIN _web_relation_types rt ON rt.rowid = sr.type_rowid
                )
                SELECT r.type, r.cnt, r.source_rowid, r.target_rowid,
                       (SELECT f.form FROM wordforms f WHERE f.lexeme_rowid =
                           (SELECT lexeme_rowid FROM senses WHERE rowid = r.source_rowid) AND f.rank = 0 LIMIT 1) AS src_form,
                       (SELECT f.form FROM wordforms f WHERE f.lexeme_rowid =
                           (SELECT lexeme_rowid FROM senses WHERE rowid = r.target_rowid) AND f.rank = 0 LIMIT 1) AS tgt_form
                FROM rels r WHERE rn = 1
                ORDER BY r.cnt DESC
            """).fetchall()
            sense_rel_dist = [
                {
                    'type': t, 'cnt': cnt, 'ex_src_rowid': src, 'ex_tgt_rowid': tgt,
                    'src_form': src_form, 'tgt_form': tgt_form,
                }
                for t, cnt, src, tgt, src_form, tgt_form in sense_rel_rows
                if t not in inverse_sense_rels
            ]

            summary = {
                'posStats': pos_stats,
                'iliPct': ili_pct,
                'defCount': def_counts.get(code),
                'exCount': ex_count,
                'examples': examples,
                'relDist': rel_dist,
                'senseRelDist': sense_rel_dist,
                'directionSwaps': direction_swaps_by_code.get(code, []),
            }
            not_included: dict = {}
            if code in left_out:
                lost_senses = len(sense_rowids & self.left_out['senses'])
                not_included = {**left_out[code], 'senses': lost_senses,
                                'ofSenses': len(sense_rowids)}
            not_included.update(cleaning_losses(cleaned_out.get(code, {})))
            if not_included:
                summary['leftOut'] = not_included
            if code in sources:
                summary['sourceUrl'] = sources[code].get('url')
                if with_clmf:
                    summary['lmfFile'] = package_name(sources[code]['file'])
            (out_dir / f'{code}.json').write_text(
                json.dumps(summary, ensure_ascii=False, separators=(',', ':')),
                encoding='utf-8',
            )
            n_written += 1

        self.cur.execute('DROP TABLE _sum_senses')
        self.cur.execute('DROP TABLE _sum_concepts')
        return n_written

    def write_search_index(self, data_dir: Path, version: str,
                           layout: PackLayout | None = None) -> dict:
        """Precompute the word-search index: the ``search`` pack (see
        ``cygnet_build.pack``), keyed by ``normalized_form``.

        A key's value is the list of its matches, as compact rows (see
        ``adaptStaticSearchRow()`` in web/index.html for the read-time
        adapter back to ``performSearch()``'s full field names): ``sid``
        (sense rowid), ``syn`` (synset rowid), ``lg`` (language code),
        ``pos``, ``ind`` (sense_index), ``l`` (lemma), ``rk`` (rank).

        Keys are in code-point order, so the forms that start with a
        prefix are one run of records: an exact search reads one group,
        and ``prefix*`` reads the groups that run crosses.

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which goes into the file names.
            layout: Group and part sizes; ``SEARCH_LAYOUT`` if ``None``.

        Returns:
            The pack's manifest entry (see ``PackWriter.close()``), with
            the number of match rows added as ``rows``.
        """
        writer = PackWriter(Path(data_dir), 'search', version, layout or SEARCH_LAYOUT)
        form: str | None = None
        matches: list[dict] = []
        total_rows = 0
        # SQLite's default collation compares UTF-8 bytes, which is
        # code-point order: the order the pack's keys must be in.
        for norm_form, sid, syn, lg, pos, ind, lemma, rank in self.cur.execute("""
            SELECT f.normalized_form, s.rowid, syn.rowid, l.code, web_pos(syn.class),
                   s.sense_index, f.form, f.rank
            FROM wordforms f
            JOIN lexemes e ON f.lexeme_rowid = e.rowid
            JOIN senses s ON s.lexeme_rowid = e.rowid
            JOIN concepts syn ON s.concept_rowid = syn.rowid
            JOIN languages l ON e.language_rowid = l.rowid
            ORDER BY f.normalized_form, s.rowid, f.rank, f.rowid
        """):
            if norm_form != form:
                if matches:
                    writer.add(form, matches)
                form, matches = norm_form, []
            matches.append({
                'sid': sid, 'syn': syn, 'lg': lg, 'pos': pos,
                'ind': ind, 'l': lemma, 'rk': rank,
            })
            total_rows += 1
        if matches:
            writer.add(form, matches)

        _remove_loose(Path(data_dir) / 'search')
        return {**writer.close(), 'rows': total_rows}

    def write_concept_details(self, data_dir: Path, version: str,
                              layout: PackLayout | None = None) -> dict:
        """Precompute one JSON record per concept (synset), covering
        everything the live ``queryConcept()``/``querySense()`` functions
        in web/index.html compute via synchronous SQL, so the browser's
        dominant search-and-browse path never needs the full database.

        Relation types are stored **raw** (``relation_types.type``), not
        mapped to ``RELATION_TO_SHORT``'s short codes -- the client
        applies that mapping at read time, matching
        ``write_wordnet_summaries()``'s existing convention. Inverse
        relations are **not** suppressed here (unlike
        ``write_wordnet_summaries()``) -- ``queryConcept()`` returns
        every stored relation live, so the precomputed version must too.

        Sense-relation entries embed the target sense's lemma
        (``toForm``) and owning concept (``toConcept``) directly,
        mirroring ``write_wordnet_summaries()``'s ``src_form``/``tgt_form``
        pattern, so rendering a sense relation never needs a separate
        sense-index lookup on the hot path.

        Generation is set-oriented (a handful of bulk queries grouped in
        Python), not one query per concept -- avoids ~10 round trips x
        hundreds of thousands of concepts.

        A concept with no pictogram (``ara``) may have ``arv``, the
        pictograms of a related concept (see ``PICTOGRAM_VIA``), so the
        page need not read its hypernyms to find one.

        The records go into the ``concepts`` pack (see ``cygnet_build.pack``),
        keyed by synset rowid: a few files the page reads one small group
        at a time, where one file per concept was hundreds of thousands
        of files.

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which names the pack's files.
            layout: Group and part sizes of the pack; the defaults if ``None``.

        Returns:
            The pack's entry for the build manifest (see
            ``PackWriter.close()``); ``records`` is the number of concepts.
        """
        lang_code: dict[int, str] = dict(
            self.cur.execute('SELECT rowid, code FROM languages').fetchall()
        )

        forms_by_entry: dict[int, list[tuple[int, str, int]]] = {}
        for entry_rowid, form_rowid, form, rank in self.cur.execute(
            'SELECT lexeme_rowid, rowid, form, rank FROM wordforms ORDER BY lexeme_rowid, rank'
        ):
            forms_by_entry.setdefault(entry_rowid, []).append((form_rowid, form, rank))

        def lemma_variants_formrowid(entry_rowid: int) -> tuple[str, list[str], int | None]:
            flist = forms_by_entry.get(entry_rowid, [])
            lemma_row = next((f for f in flist if f[2] == 0), None)
            lemma = lemma_row[1] if lemma_row else ''
            lemma_form_rowid = lemma_row[0] if lemma_row else None
            variants = [f[1] for f in flist if f[2] > 0]
            return lemma, variants, lemma_form_rowid

        pron_by_form: dict[int, list[dict]] = {}
        for form_rowid, variety, pronunciation, audio in self.cur.execute(
            'SELECT wordform_rowid, variety, pronunciation, audio FROM pronunciations ORDER BY rowid'
        ):
            pron_by_form.setdefault(form_rowid, []).append({
                'variety': variety, 'pronunciation': pronunciation, 'audio': audio,
            })

        # Base sense rows, grouped by synset -- and a global sense_rowid ->
        # (synset_rowid, lemma) lookup, since sense relations can target a
        # sense in a different concept.
        sense_base: dict[int, list[tuple]] = {}
        sense_to_synset: dict[int, int] = {}
        sense_to_lemma: dict[int, str] = {}
        for sid, entry_rowid, synset_rowid, sense_index, lang_rowid in self.cur.execute("""
            SELECT s.rowid, s.lexeme_rowid, s.concept_rowid, s.sense_index, e.language_rowid
            FROM senses s JOIN lexemes e ON s.lexeme_rowid = e.rowid
            ORDER BY s.rowid  -- a concept's senses in a fixed order, whatever the query plan
        """):
            sense_base.setdefault(synset_rowid, []).append(
                (sid, entry_rowid, sense_index, lang_rowid)
            )
            sense_to_synset[sid] = synset_rowid
            lemma, _variants, _form_rowid = lemma_variants_formrowid(entry_rowid)
            sense_to_lemma[sid] = lemma

        # Examples per sense -- the same example can be shared by several
        # senses (via sense_examples), with different bold-token offsets
        # per sense, so segments are built per (sense, example) pair, not
        # cached across senses.
        examples_by_sense: dict[int, list[int]] = {}
        example_text: dict[int, str] = {}
        for sense_rowid, example_rowid, example in self.cur.execute("""
            SELECT se.sense_rowid, e.rowid, e.example
            FROM sense_examples se JOIN examples e ON se.example_rowid = e.rowid
        """):
            examples_by_sense.setdefault(sense_rowid, []).append(example_rowid)
            example_text[example_rowid] = example

        anns_by_example: dict[int, list[tuple[int, int, int]]] = {}
        for example_rowid, start_offset, end_offset, ann_sense in self.cur.execute(
            'SELECT example_rowid, start_offset, end_offset, sense_rowid '
            'FROM example_annotations ORDER BY example_rowid, start_offset'
        ):
            anns_by_example.setdefault(example_rowid, []).append(
                (start_offset, end_offset, ann_sense)
            )

        def build_segments(example_rowid: int, owning_sense: int) -> list[dict]:
            text = example_text[example_rowid]
            segments = []
            last_idx = 0
            for start, end, ann_sense in anns_by_example.get(example_rowid, []):
                if start > last_idx:
                    segments.append({'text': text[last_idx:start], 'bold': False})
                segments.append({'text': text[start:end], 'bold': ann_sense == owning_sense})
                last_idx = end
            if last_idx < len(text):
                segments.append({'text': text[last_idx:], 'bold': False})
            return segments

        sense_rels: dict[int, list[dict]] = {}
        for source_rowid, rel_type, target_rowid, rid, subtype, subtype_label in self.cur.execute("""
            SELECT sr.source_rowid, rt.type, sr.target_rowid, sr.rowid,
                   sr.subtype, sr.subtype_label
            FROM _web_sense_relations sr JOIN _web_relation_types rt ON sr.type_rowid = rt.rowid
        """):
            entry = {
                'type': rel_type, 'to': target_rowid, 'rid': rid,
                'toForm': sense_to_lemma.get(target_rowid, ''),
                'toConcept': sense_to_synset.get(target_rowid),
            }
            if subtype:
                entry['subtype'] = subtype
            if subtype_label:
                entry['subtypeLabel'] = subtype_label
            sense_rels.setdefault(source_rowid, []).append(entry)

        concept_rels: dict[int, list[dict]] = {}
        for source_rowid, rel_type, target_rowid, rid, subtype, subtype_label in self.cur.execute("""
            SELECT sr.source_rowid, rt.type, sr.target_rowid, sr.rowid,
                   sr.subtype, sr.subtype_label
            FROM _web_concept_relations sr JOIN _web_relation_types rt ON sr.type_rowid = rt.rowid
        """):
            entry = {'type': rel_type, 'to': target_rowid, 'rid': rid}
            if subtype:
                entry['subtype'] = subtype
            if subtype_label:
                entry['subtypeLabel'] = subtype_label
            concept_rels.setdefault(source_rowid, []).append(entry)

        defs_by_synset: dict[int, list[tuple]] = {}
        for def_rowid, synset_rowid, definition, def_lang_rowid, translated_from in self.cur.execute(
            'SELECT rowid, concept_rowid, gloss, language_rowid, translated_from_rowid '
            'FROM glosses ORDER BY language_rowid'
        ):
            defs_by_synset.setdefault(synset_rowid, []).append(
                (def_rowid, definition, def_lang_rowid, translated_from)
            )

        def_anns_by_def: dict[int, list[dict]] = {}
        for definition_rowid, start_offset, end_offset, ann_sense in self.cur.execute(
            'SELECT gloss_rowid, start_offset, end_offset, sense_rowid '
            'FROM gloss_annotations'
        ):
            def_anns_by_def.setdefault(definition_rowid, []).append(
                {'so': start_offset, 'eo': end_offset, 's': ann_sense}
            )

        arasaac_by_synset: dict[int, list[int]] = {}
        for synset_rowid, arasaac_id in self.cur.execute(
            'SELECT concept_rowid, arasaac_id FROM arasaac'
        ):
            arasaac_by_synset.setdefault(synset_rowid, []).append(arasaac_id)

        core_synsets = {
            r[0] for r in self.cur.execute('SELECT concept_rowid FROM core_concepts')
        }

        writer = PackWriter(Path(data_dir), 'concepts', version, layout or PackLayout())
        for synset_rowid, oc, ili in self.cur.execute(
                'SELECT rowid, web_pos(class), ili FROM concepts ORDER BY rowid'):
            senses_out: dict[str, dict] = {}
            s_by_lang: dict[str, list[int]] = {}
            for sid, entry_rowid, sense_index, lang_rowid in sense_base.get(synset_rowid, []):
                lemma, variants, lemma_form_rowid = lemma_variants_formrowid(entry_rowid)
                lg = lang_code.get(lang_rowid)
                prons = pron_by_form.get(lemma_form_rowid, []) if lemma_form_rowid else []
                ex_out = [
                    build_segments(ex_rowid, sid)
                    for ex_rowid in examples_by_sense.get(sid, [])
                ]
                sr_out = sense_rels.get(sid, [])

                senses_out[str(sid)] = {
                    'id': str(sid), 'l': lemma,
                    'v': variants or None,
                    'p': prons or None,
                    'lg': lg, 'c': synset_rowid, 'ind': sense_index,
                    'ex': ex_out or None,
                    'sr': sr_out or None,
                    'ontological_category': oc,
                }
                s_by_lang.setdefault(lg, []).append(sid)

            d: dict[str, str] = {}
            dr: dict[str, int] = {}
            dtf: dict[str, str] = {}
            da = None
            for def_rowid, definition, def_lang_rowid, translated_from in defs_by_synset.get(synset_rowid, []):
                lang = lang_code.get(def_lang_rowid)
                if lang is None:
                    continue
                d[lang] = definition
                dr[lang] = def_rowid
                if translated_from is not None:
                    tf_code = lang_code.get(translated_from)
                    if tf_code:
                        dtf[lang] = tf_code
                if lang == 'en':
                    anns = def_anns_by_def.get(def_rowid)
                    if anns:
                        da = anns

            concept = {
                'oc': oc,
                'ili': ili,
                'd': d or None,
                'dr': dr or None,
                'dtf': dtf or None,
                'da': da,
                's': s_by_lang or None,
                'senses': senses_out or None,
                'cr': concept_rels.get(synset_rowid) or None,
                'ara': arasaac_by_synset.get(synset_rowid) or None,
                'core': synset_rowid in core_synsets,
            }
            if not concept['ara']:
                borrowed = _pictograms_via(concept['cr'] or [], arasaac_by_synset)
                if borrowed:
                    concept['arv'] = borrowed
            writer.add(synset_rowid, concept)

        # One file per concept, as builds before the pack wrote them.
        _remove_loose(Path(data_dir) / 'concepts')
        return writer.close()

    def write_labels_index(self, out_dir: Path) -> list[str]:
        """Precompute concept labels, one file per language, so a list of
        related concepts can show their names without fetching each one.

        ``<language>.json`` maps a synset rowid to that language's label
        for the concept: the rank-0 lemma of its sense with the lowest
        ``sense_index``.  The page shows the label in the display
        language, else the English one, else the concept's label in any
        language, as ``getConceptLabel()`` does on the live database.
        The last comes from ``fallback.json``, which maps a synset rowid
        to ``[language, label]`` for every concept with no English label
        (one with an English label never needs it).

        A page so reads the files of the display language and of English,
        and not the labels of every other language.

        Args:
            out_dir: Directory to write the files into (``web/data/labels``).

        Returns:
            The codes of the languages that have a file, sorted.

        Raises:
            ValueError: If a language code cannot be a file name.
        """
        lang_code: dict[int, str] = dict(
            self.cur.execute('SELECT rowid, code FROM languages').fetchall()
        )

        # Ordered by sense_index, so the first row seen for a (synset,
        # language) and for a synset are getConceptLabel()'s
        # requested-language and any-language picks.
        by_lang: dict[str, dict[int, str]] = {}
        fallback: dict[int, list[str]] = {}
        for synset_rowid, lang_rowid, form in self.cur.execute("""
            SELECT s.concept_rowid, e.language_rowid, f.form
            FROM senses s
            JOIN lexemes e ON s.lexeme_rowid = e.rowid
            JOIN wordforms f ON f.lexeme_rowid = e.rowid AND f.rank = 0
            ORDER BY s.concept_rowid, s.sense_index, s.rowid
        """):
            lang = lang_code.get(lang_rowid)
            if lang is None:
                continue
            by_lang.setdefault(lang, {}).setdefault(synset_rowid, form)
            fallback.setdefault(synset_rowid, [lang, form])

        for lang in by_lang:
            if not LABEL_FILE_LANGUAGE.fullmatch(lang) or lang == 'fallback':
                raise ValueError(f'language code {lang!r} cannot name a labels file')
        english = by_lang.get('en', {})
        files = {lang: labels for lang, labels in by_lang.items()}
        files['fallback'] = {
            synset_rowid: label for synset_rowid, label in fallback.items()
            if synset_rowid not in english
        }

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for stale in out_dir.glob('*.json'):
            stale.unlink()
        for name, labels in files.items():
            (out_dir / f'{name}.json').write_text(
                json.dumps(labels, ensure_ascii=False, separators=(',', ':')),
                encoding='utf-8',
            )

        return sorted(by_lang)

    def write_sense_index(self, data_dir: Path, version: str,
                          layout: PackLayout | None = None) -> dict:
        """Precompute the sense rowid -> synset rowid index, as the
        ``senses`` pack (see ``cygnet_build.pack``), for the one case that needs
        it: a direct ``#/search?sense=<id>`` URL with no concept ID
        already in hand.  Search results and sense-relation entries both
        carry their owning concept id, so this stays off the hot render
        path.

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which goes into the file names.
            layout: Group and part sizes; ``SENSES_LAYOUT`` if ``None``.

        Returns:
            The pack's manifest entry (see ``PackWriter.close()``).
        """
        writer = PackWriter(Path(data_dir), 'senses', version, layout or SENSES_LAYOUT)
        for sense_rowid, synset_rowid in self.cur.execute(
            'SELECT rowid, concept_rowid FROM senses ORDER BY rowid'
        ):
            writer.add(sense_rowid, synset_rowid)
        _remove_loose(Path(data_dir) / 'sense-index')
        return writer.close()

    def write_relation_graph(self, data_dir: Path, version: str) -> dict:
        """Write the concept-relation graph as flat arrays, for the page's
        path finder: ``graph-<version>.bin.gz``, read whole.

        The path finder walks relations in either direction, so the graph
        is stored undirected: a node's neighbours are the concepts it has
        a relation to and those that have one to it.  Each (node,
        neighbour) pair is kept once, with the type of the relation from
        the node to the neighbour if there is one, else of the one back
        (marked, so the page can say which way it reads).

        ``cygnet_build.graph`` describes the file and reads it back.

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which goes into the file name.

        Returns:
            The manifest's entry for the graph: ``file``, ``bytes``,
            ``nodes``, ``links`` and ``types`` (relation type names, by
            index).

        Raises:
            ValueError: If there are too many relation types for the
                format.
        """
        ids = [rowid for (rowid,) in self.cur.execute('SELECT rowid FROM concepts ORDER BY rowid')]
        index = {rowid: n for n, rowid in enumerate(ids)}
        types: list[str] = []
        type_index: dict[str, int] = {}
        neighbours: list[dict[int, int]] = [{} for _ in ids]
        for source, target, name in self.cur.execute("""
            SELECT sr.source_rowid, sr.target_rowid, rt.type
            FROM _web_concept_relations sr
            JOIN _web_relation_types rt ON sr.type_rowid = rt.rowid
            ORDER BY sr.source_rowid, sr.target_rowid, rt.type
        """):
            if source not in index or target not in index or source == target:
                continue
            if name not in type_index:
                type_index[name] = len(types)
                types.append(name)
            a, b, code = index[source], index[target], type_index[name]
            if neighbours[a].get(b, GRAPH_REVERSED) >= GRAPH_REVERSED:
                neighbours[a][b] = code                      # a relation from a to b
            neighbours[b].setdefault(a, code | GRAPH_REVERSED)   # known to b only from a's side
        if len(types) >= GRAPH_REVERSED:
            raise ValueError(f'{len(types)} relation types: the graph format holds {GRAPH_REVERSED - 1}')

        starts = array('I', [0])
        targets = array('I')
        codes = array('H')
        for links in neighbours:
            for target in sorted(links):
                targets.append(target)
                codes.append(links[target])
            starts.append(len(targets))
        header = array('I', [GRAPH_MAGIC, GRAPH_FORMAT, len(ids), len(targets)])
        arrays = [header, array('I', ids), starts, targets, codes]
        if sys.byteorder != 'little':
            for values in arrays:
                values.byteswap()
        data = gzip_member(b''.join(values.tobytes() for values in arrays))

        name = f'graph-{version}.bin.gz'
        _replace_versioned(Path(data_dir), name, 'graph-*.bin.gz*', data)
        return {'file': name, 'bytes': len(data), 'nodes': len(ids),
                'links': len(targets), 'types': types}

    def write_forms_list(self, data_dir: Path, version: str) -> dict:
        """Write every normalized form with the languages it is a form
        in, for the searches a sorted index cannot answer (``*ness``,
        ``a*b``, ``h?t``): ``forms-<version>.txt.gz``, read whole and
        scanned.

        One line per form, in the order of the search pack's keys::

            <normalized form>\t<language>,<language>,...\n

        The languages let the page apply its language filter before it
        fetches any matches from the search pack.

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which goes into the file name.

        Returns:
            The manifest's entry for the list: ``file``, ``bytes`` and
            ``forms``.  A form that contains a tab or a line break is
            left out (it is still found by an exact search).
        """
        lines: list[str] = []
        form: str | None = None
        languages: list[str] = []

        def flush() -> None:
            if form is not None and '\t' not in form and '\n' not in form and '\r' not in form:
                lines.append(f'{form}\t{",".join(languages)}\n')

        for norm_form, language in self.cur.execute("""
            SELECT DISTINCT f.normalized_form, l.code
            FROM wordforms f
            JOIN lexemes e ON f.lexeme_rowid = e.rowid
            JOIN senses s ON s.lexeme_rowid = e.rowid
            JOIN languages l ON e.language_rowid = l.rowid
            ORDER BY f.normalized_form, l.code
        """):
            if norm_form != form:
                flush()
                form, languages = norm_form, []
            languages.append(language)
        flush()
        data = gzip_member(''.join(lines).encode())

        name = f'forms-{version}.txt.gz'
        _replace_versioned(Path(data_dir), name, 'forms-*.txt.gz*', data)
        return {'file': name, 'bytes': len(data), 'forms': len(lines)}

    def write_definitions(self, out_dir: Path) -> dict[str, int]:
        """Write the definitions of each language, for ``def:`` search:
        ``<language>.json``, a map from synset rowid to the concept's
        definition in that language (its definitions joined by line
        breaks, if it has several).

        A ``def:`` search reads the files of the languages it searches
        and nothing else, where it used to need the whole database.

        Args:
            out_dir: Directory to write the files into
                (``web/data/definitions``).

        Returns:
            The size of each language's file as a host would send it
            (gzip-compressed), in bytes, by language code.

        Raises:
            ValueError: If a language code cannot be a file name.
        """
        lang_code: dict[int, str] = dict(
            self.cur.execute('SELECT rowid, code FROM languages').fetchall()
        )
        by_lang: dict[str, dict[int, str]] = {}
        for synset_rowid, lang_rowid, definition in self.cur.execute("""
            SELECT concept_rowid, language_rowid, gloss
            FROM glosses
            WHERE gloss != ''
            ORDER BY concept_rowid, rowid
        """):
            lang = lang_code.get(lang_rowid)
            if lang is None:
                continue
            definitions = by_lang.setdefault(lang, {})
            earlier = definitions.get(synset_rowid)
            definitions[synset_rowid] = f'{earlier}\n{definition}' if earlier else definition

        for lang in by_lang:
            if not LABEL_FILE_LANGUAGE.fullmatch(lang):
                raise ValueError(f'language code {lang!r} cannot name a definitions file')

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for stale in out_dir.glob('*.json'):
            stale.unlink()
        sizes: dict[str, int] = {}
        for lang in sorted(by_lang):
            data = json.dumps(by_lang[lang], ensure_ascii=False, separators=(',', ':')).encode()
            (out_dir / f'{lang}.json').write_bytes(data)
            sizes[lang] = len(gzip.compress(data, 6))
        return sizes

    def _item_sources(self, table: str,
                      names: dict[tuple[str, str | None], int]) -> dict[int, tuple[int, ...]]:
        """Return the sources of each item of a table, from the provenance.

        Args:
            table: The table's name, as in ``prov_tables``.
            names: ``(resource code, version)`` -> its number.  Sources not
                yet in it are added, numbered in the order they are met.

        Returns:
            Item rowid -> the numbers of its sources, each once, in the
            order they were recorded.
        """
        self._flush_prov()
        found = self.prov_cur.execute('SELECT rowid FROM prov_tables WHERE name = ?', (table,)).fetchone()
        if found is None:
            return {}
        codes = dict(self.prov_cur.execute('SELECT rowid, code FROM prov_resources').fetchall())
        rows = self.prov_cur.execute(
            'SELECT item_rowid, resource_rowid, version FROM provenance '
            'WHERE table_rowid = ? ORDER BY item_rowid, rowid', found)
        shared: dict[tuple[int, ...], tuple[int, ...]] = {}
        sources: dict[int, tuple[int, ...]] = {}
        for item, group in itertools.groupby(rows, key=lambda row: row[0]):
            numbers = tuple(dict.fromkeys(
                names.setdefault((codes[resource], version), len(names))
                for _, resource, version in group))
            sources[item] = shared.setdefault(numbers, numbers)
        return sources

    def write_sources(self, data_dir: Path, version: str,
                      layout: PackLayout | None = None) -> dict:
        """Write which wordnets each concept's parts come from, as the
        ``sources`` pack (see ``cygnet_build.pack``), for the page's *Show sources*.

        A record has everything the page shows sources for while one
        concept is open, so that it needs no other::

            {"s": [0],                the concept's own sources
             "n": {"<sense>": [0, 3]},        its senses'
             "d": {"<definition>": [0]},      its definitions'
             "r": {"<synset>": [1]},  the concepts its relations point to
             "t": {"<sense>": [2]}}   the senses its senses' relations point to

        A source is a number: its place in the ``names`` the manifest
        entry carries, each a ``[resource code, version]`` pair.  A part
        with nothing in it is left out, and so is a concept with no part.

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which goes into the file names.
            layout: Group and part sizes; the defaults if ``None``.

        Returns:
            The pack's manifest entry (see ``PackWriter.close()``), with
            ``names``.
        """
        names: dict[tuple[str, str | None], int] = {}
        of = {part: self._item_sources(table, names) for part, table in SOURCE_TABLES.items()}
        targets = ('SELECT DISTINCT source_rowid, target_rowid FROM _web_concept_relations '
                   'ORDER BY source_rowid, target_rowid')
        sense_targets = ('SELECT DISTINCT s.concept_rowid, sr.target_rowid '
                         'FROM _web_sense_relations sr JOIN senses s ON s.rowid = sr.source_rowid '
                         'ORDER BY s.concept_rowid, sr.target_rowid')
        parts = [
            ('n', 'senses', 'SELECT concept_rowid, rowid FROM senses ORDER BY concept_rowid, rowid'),
            ('d', 'definitions', 'SELECT concept_rowid, rowid FROM glosses ORDER BY concept_rowid, rowid'),
            ('r', 'synsets', targets),
            ('t', 'senses', sense_targets),
        ]
        runs = [(key, of[table], _Runs(self.conn.cursor().execute(query)))
                for key, table, query in parts]
        writer = PackWriter(Path(data_dir), 'sources', version, layout)
        for (synset,) in self.conn.cursor().execute('SELECT rowid FROM concepts ORDER BY rowid'):
            record: dict[str, object] = {}
            if synset in of['synsets']:
                record['s'] = of['synsets'][synset]
            for key, sources, items in runs:
                found = {item: sources[item] for item in items.take(synset) if item in sources}
                if found:
                    record[key] = found
            if record:
                writer.add(synset, record)
        return {**writer.close(), 'names': [list(name) for name in names]}

    def write_original_ids(self, data_dir: Path, version: str,
                           layout: PackLayout | None = None) -> dict:
        """Write the ids the source wordnets gave their synsets, as the
        ``ids`` pack (see ``cygnet_build.pack``).  A ``#/search?id=<original id>``
        link, which stays valid across builds, is resolved with it.

        Most ids begin with their wordnet's id, and many wordnets share
        the rest (``omw-fr-00001740-a``, ``wnja-00001740-a``).  The key is
        therefore the id without ``<wordnet>-``, or the whole id if it does
        not begin so, and a record says whose id it is::

            "00001740-a": [[<concept>, [3, 17], [0]], ...]

        one item per concept: the wordnets whose id is ``<wordnet>-<key>``,
        then (if any) those whose id is the key as it stands.  A wordnet is
        a number, its place in the ``names`` the manifest entry carries.
        The concept is its synset rowid, or 0 if the build left it out
        (cascade_delete(): it has no definition).

        Args:
            data_dir: The static data directory (``web/data``).
            version: The build version, which goes into the file names.
            layout: Group and part sizes; ``IDS_LAYOUT`` if ``None``.

        Returns:
            The pack's manifest entry (see ``PackWriter.close()``), with
            ``names``.
        """
        self._flush_prov()
        existing = {rowid for (rowid,) in self.cur.execute('SELECT rowid FROM concepts')}
        codes = dict(self.prov_cur.execute('SELECT rowid, code FROM prov_resources').fetchall())
        names: dict[str, int] = {}
        rows: list[tuple[str, bool, int, int]] = []  # key, whole, wordnet, concept
        for original_id, resource, synset in self.prov_cur.execute("""
            SELECT p.original_id, p.resource_rowid, p.item_rowid
            FROM provenance p JOIN prov_tables t ON t.rowid = p.table_rowid
            WHERE t.name IN ('concepts', ?) AND p.original_id IS NOT NULL AND p.original_id != ''
            ORDER BY p.rowid
        """, (CONCEPT_IDS,)):
            code = codes[resource]
            rest = original_id.removeprefix(f'{code}-')
            whole = rest == original_id or not rest
            rows.append((original_id if whole else rest, whole,
                         names.setdefault(code, len(names)), synset if synset in existing else 0))
        # A stable sort: of two concepts a wordnet gave one id, the first stays.
        rows.sort(key=lambda row: row[:3])
        writer = PackWriter(Path(data_dir), 'ids', version, layout or IDS_LAYOUT)
        for key, group in itertools.groupby(rows, key=lambda row: row[0]):
            concepts: dict[int, tuple[list[int], list[int]]] = {}
            seen: set[tuple[bool, int]] = set()
            for _key, whole, wordnet, concept in group:
                if (whole, wordnet) not in seen:
                    seen.add((whole, wordnet))
                    concepts.setdefault(concept, ([], []))[whole].append(wordnet)
            writer.add(key, [[concept, stripped, *([whole] if whole else [])]
                             for concept, (stripped, whole) in sorted(concepts.items())])
        return {**writer.close(), 'names': list(names)}

    def write_ili_index(self, out_dir: Path) -> int:
        """Precompute a flat ILI -> synset_rowid index for ``i123``/
        ``cili.i123`` search queries. Small enough (one entry per
        ILI-mapped synset) to ship as a single file, fetched lazily on
        first use.

        Args:
            out_dir: Directory to write ``ili-index.json`` into.

        Returns:
            Number of ILI-mapped synsets indexed.
        """
        rows = self.cur.execute(
            'SELECT ili, rowid FROM concepts WHERE ili IS NOT NULL'
        ).fetchall()
        index = {ili: rowid for ili, rowid in rows}

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / 'ili-index.json').write_text(
            json.dumps(index, ensure_ascii=False, separators=(',', ':')),
            encoding='utf-8',
        )
        return len(index)

    def write_manifest(self, out_dir: Path, version: str,
                       packs: dict[str, dict] | None = None,
                       files: dict[str, object] | None = None) -> None:
        """Write the top-level ``manifest.json`` the browser fetches
        first: the one build-version value (see ``build_info``, written
        to both databases by ``finalize()``) plus everything the browser
        used to populate from an eager DB load -- languages, resources,
        DB-wide stats, and the ``core_synsets``/``translated_from_rowid``
        feature flags -- so dropping eager DB loading doesn't also drop
        the Wordnets tab, About-page stats, language filters, core-concept
        stars, or translated-definition handling.

        ``packs`` lists the packed data files (see ``cygnet_build.pack``).  The page
        reads static data only when the manifest has it, and otherwise
        loads the whole database, as it does with no manifest at all.

        Args:
            out_dir: Directory to write ``manifest.json`` into.
            version: The build version string also written to
                ``build_info`` in both databases.
            packs: Each pack's manifest entry, by pack name, as
                ``PackWriter.close()`` returns it.
            files: The other static data, by manifest key, as the
                writers return it: ``labels`` (``write_labels_index()``),
                ``graph`` (``write_relation_graph()``), ``forms``
                (``write_forms_list()``) and ``definitions``
                (``write_definitions()``).
        """
        languages = [
            {'code': code, 'name': name, 'rowid': rowid}
            for rowid, code, name in self.cur.execute(
                'SELECT rowid, code, name FROM languages ORDER BY code'
            )
        ]

        # The keys of schema 1, which the page reads; 'licence' is the
        # licence's URL where there is one, as the page links it.
        resources = [
            dict(zip((
                'code', 'version', 'label', 'language', 'url', 'citation',
                'licence', 'email', 'status', 'confidence_score', 'extra',
                'synset_count', 'sense_count',
            ), row))
            for row in self.cur.execute("""
                SELECT r.code, r.version, r.label, l.code AS language,
                       r.url, r.citation, COALESCE(r.licence_url, r.licence), r.email,
                       NULL, NULL, NULL, r.concept_count, r.sense_count
                FROM resources r
                LEFT JOIN languages l ON r.language_rowid = l.rowid
                ORDER BY r.label
            """)
        ]

        def count(sql: str) -> int:
            return self.cur.execute(sql).fetchone()[0]

        stats = {
            'synsets': count('SELECT COUNT(*) FROM concepts'),
            'entries': count('SELECT COUNT(*) FROM lexemes'),
            'senses': count('SELECT COUNT(*) FROM senses'),
            'languages': count('SELECT COUNT(DISTINCT language_rowid) FROM lexemes'),
            'wordnets': count(
                # 'mtg' is the synthetic machine-translated-glosses pseudo-resource
                # 04_translate.py writes (see cygnet_build/steps/04_translate.py)
                # -- not a contributed wordnet in its own right, so it's excluded
                # alongside the 'cili'/'pwn' bookkeeping resources.
                "SELECT COUNT(*) FROM resources WHERE code NOT IN ('cili', 'pwn', 'mtg')"
            ),
        }

        has_core_table = True
        has_translated_from = True

        manifest = {
            'version': version,
            'languages': languages,
            'resources': resources,
            'stats': stats,
            'hasCoreTable': has_core_table,
            'hasTranslatedFrom': has_translated_from,
        }
        if packs:
            manifest['packs'] = {'format': PACK_FORMAT, **packs}
        manifest.update(files or {})

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / 'manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, separators=(',', ':')),
            encoding='utf-8',
        )

    def create_indexes(self) -> None:
        """Create indexes before post-processing queries (critical for performance)."""
        self.cur.executescript(INDEXES)
        # Built here rather than in PROV_SCHEMA: nothing reads provenance
        # during Phase 1, and maintaining the index through ~10M inserts
        # costs more than building it once.
        self.prov_cur.execute(
            'CREATE INDEX IF NOT EXISTS idx_provenance_lookup '
            'ON provenance(table_rowid, item_rowid)'
        )

    def finalize(self, db_path: Path, prov_db_path: Path, version: str) -> None:
        """Drop build-only indexes, run ANALYZE/VACUUM, and commit both databases.

        Args:
            db_path: Path the main database is written to.
            prov_db_path: Path the provenance database is written to.
            version: Build version string, written into both databases'
                ``build_info`` table -- lets the browser validate a cached
                database (same-origin or cross-origin, where response
                headers may not be readable) against ``manifest.json``'s
                ``version`` without depending on HTTP headers at all.
        """
        # idx_wordforms_lower only speeds up merge_case_variants()/compute_sense_indices()
        # during the build itself -- the shipped web UI never queries LOWER(form)
        # (it uses the normalized_form column instead), so keeping this index in
        # the exported database just costs ~87MB for every visitor to download.
        print('Dropping build-only indexes...')
        self.cur.execute('DROP INDEX IF EXISTS idx_wordforms_lower')

        for cur in (self.cur, self.prov_cur):
            cur.execute('DELETE FROM build_info')
            cur.execute('INSERT INTO build_info (version, schema_version) VALUES (?, ?)',
                        (version, SCHEMA_VERSION))

        print('Running ANALYZE...')
        self.cur.execute('ANALYZE')
        self.conn.commit()
        self.prov_conn.commit()

        print('Running VACUUM...')
        self.conn.isolation_level = None
        self.conn.execute('VACUUM')
        self.prov_conn.isolation_level = None
        self.prov_conn.execute('VACUUM')

        self.conn.close()
        self.prov_conn.close()

        for path in (db_path, prov_db_path):
            size = path.stat().st_size / 1024 ** 2
            print(f'  {path} ({size:.1f} MB)')


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


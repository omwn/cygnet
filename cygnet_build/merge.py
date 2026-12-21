"""
The merge: stream the ``.cyg`` files of a build into ``cygnet.db`` and
``provenance.db`` (schema v2, docs/SCHEMA.md), and write the static web
data from the database.

The inputs are the ``.cyg`` files of ``bin/cyg``: one per cleaned source
(Step 1), any ``.cyg`` source copied there unchanged, ``cili.cyg`` (the
CILI concepts and their English glosses), ``glosstag.cyg`` (the GlossTag
layer: sense-tagged English glosses, Step 3, cygnet_build.glosstag) and
the machine-translated glosses of the build's wordnets
(resource ``mtg``, selected from ``translations.cyg.gz`` by
cygnet_build.mtg).  Each file is streamed twice and freed before the next: once for its concepts and the
concepts of each lexeme's senses, once for everything else.

Concepts are unified by their id (``cili.<ili>`` for an ILI concept, the
shared concept of a multi-lexicon release, else the source's own), which
is stored as ``concepts.id``, and the first file to bring a concept in
gives its class.  Lexemes are unified by (language, wordforms): no two
lexemes hold the same data, and a lexeme's senses may have concepts of
several classes.  Each lexeme's index, ``lexemes.id``, is made from its
data (lexeme_index()); a sense is one per (lexeme, concept).  Relations
are stored once, in the direction the relation registry gives
(cygnet_build/relations.toml); a symmetric one with the lower concept or
sense rowid as its source.  No inverse is stored.
"""

import gzip
import hashlib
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
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path

import langcodes
from lxml import etree as ET

from cygnet_build.format import cyg
from cygnet_build.graph import FORMAT as GRAPH_FORMAT
from cygnet_build.graph import MAGIC as GRAPH_MAGIC
from cygnet_build.graph import REVERSED as GRAPH_REVERSED
from cygnet_build.lmf import (
    CONFIDENCE_THRESHOLD,
    PARSER_OPTIONS,
)
from cygnet_build.multilex import ili_or_none, open_xml
from cygnet_build.pack import FORMAT as PACK_FORMAT
from cygnet_build.pack import PackLayout, PackWriter, gzip_member
from cygnet_build.package import package_name
from cygnet_build.presynth import read_left_out, read_sources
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
    rowid      INTEGER PRIMARY KEY,
    -- The concept's Cygnet index, its id in the .cyg files: 'cili.<ili>'
    -- for a CILI concept, else '<resource>.<source synset id>' or the id of
    -- the shared concept of a multi-lexicon release.  Stable across builds.
    id         TEXT NOT NULL UNIQUE,
    ili        TEXT,
    class      TEXT NOT NULL,
    -- 1 for the concepts of the OMW core set (cygnet_build/data/wn-core-ili.tab)
    core       INTEGER NOT NULL DEFAULT 0,
    -- The concept's ARASAAC pictogram (https://arasaac.org), if it has one
    arasaac_id INTEGER
);
CREATE TABLE lexemes (
    rowid          INTEGER PRIMARY KEY,
    -- The lexeme's Cygnet index, '<language>:<lemma>', with '~' and a hash
    -- of its variants if it has any (lexeme_index()).  No two lexemes
    -- have the same language and wordforms (finish_lexemes()).
    id             TEXT NOT NULL UNIQUE,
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
    -- The sense's Cygnet index, '<lexeme id>::<concept id>'
    -- (en:dog::cili.i46360): a sense is one lexeme with one concept, so it
    -- is unique, and as stable as the lexeme's index (finish_lexemes()).
    -- Split it at the last '::'.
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
-- An example belongs to the senses its annotations name (at least one).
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
-- A sense is one lexeme with one concept: at most one per pair.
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

# The resources of the build's own making: CILI, the sense-tagged glosses
# (GlossTag, cygnet_build.glosstag) and the machine-translated glosses.
# They are not wordnets, and have no language of their own in the
# resources table.
GLOSSTAG_RESOURCE = 'glosstag'
BOOKKEEPING_RESOURCES = ('cili', GLOSSTAG_RESOURCE, 'mtg')

# Which English gloss of a concept is kept, by the resource (.cyg header
# id) that brings it, best first: GlossTag's, CILI's, OEWN's; any other
# resource comes after these, and of two of the same rank the first
# merged is kept.  A gloss that loses is recorded as provenance of the
# kept one, whether its text is the same (fold_gloss()) or not: the
# provenance of a gloss names every resource that glosses the concept in
# that language, not only those with its wording.  The exception is a
# machine translation (translated_from) of another text, which is dropped:
# it is no resource's own gloss of the concept.
# (MergeBuilder.english_glosses_superseded counts them all.)  Glosses in
# other languages are not ranked: the first is kept, and later ones add
# their provenance, whatever their text.
ENGLISH_GLOSS_PRIORITY = (GLOSSTAG_RESOURCE, 'cili', 'oewn')


def english_gloss_rank(resource: str) -> int:
    """The rank of a resource's English glosses (ENGLISH_GLOSS_PRIORITY),
    lower first."""
    try:
        return ENGLISH_GLOSS_PRIORITY.index(resource)
    except ValueError:
        return len(ENGLISH_GLOSS_PRIORITY)

# The resources that are not wordnets, which the manifest's stats.wordnets
# leaves out: the build's own (CILI, the sense-tagged glosses, and the
# machine-translated glosses, one resource however many translation files
# there are).  web/index.html has the same list (NOT_WORDNETS).
NOT_WORDNETS = BOOKKEEPING_RESOURCES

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
# an untranslated copy and is dropped.  (A wordnet whose glosses are all
# English, such as FinnWordNet, which keeps PWN's, says so with gloss_language
# in wordnets.toml: they are English glosses, and merge as such.)
# One-word definitions are kept: words such as Romanian 'secret' or Spanish
# 'guppies' are spelled the same in both languages.
MIN_ENGLISH_COPY_WORDS = 2

# Static data layouts (see cygnet_build.pack).  A search group holds the forms of
# about 32 KB of match rows, whatever their number; a group of the sense
# index is some 4,000 "sense<TAB>concept" lines.
SEARCH_LAYOUT = PackLayout(max_records=100_000, max_raw=32_000)
SENSES_LAYOUT = PackLayout(max_records=4_096, max_raw=64_000)
IDS_LAYOUT = PackLayout(max_records=512, max_raw=16_000)

# The provenance tables whose items the page shows the sources of (see
# write_sources()).
SOURCE_TABLES = ('concepts', 'senses', 'glosses')
# The provenance "table" of a source's concept that joined a concept another
# source had already brought in: the row keeps the source's id for it (its
# synset id), and item_rowid is the concept's rowid.  The source that
# brought the concept in has an ordinary 'concepts' row, and only that one
# is shown as the concept's source.
CONCEPT_IDS = 'concept_ids'
# A language code that can name a labels file, <code>.json.
LABEL_FILE_LANGUAGE = re.compile(r'[A-Za-z0-9]+(-[A-Za-z0-9]+)*')

# The format of the static web data (the manifest, packs, labels, glosses,
# graph and summaries), written to the manifest as ``format``.  A page
# reads only data of the format it knows: 2 is schema 2's vocabulary
# (concepts, lexemes, glosses, classes, relations stored once).
WEB_DATA_FORMAT = 2

# A concept with no pictogram of its own shows that of a related concept,
# marked as indirect: the first of its hypernyms (the targets of its
# hyponym_of relations) that has one, else of its similar concepts.
PICTOGRAM_VIA = (tuple(registry().subtree('concept', 'hyponym_of')), ('similar',))


def first_pictograms(mapping: Mapping[str, Mapping[str, list[int]]]) -> dict[str, int]:
    """The pictogram of each ILI: the first ARASAAC id given for it.

    The mapping (data/araasac-ili.json, Step 8) can give an ILI several
    pictograms, by the lemma ARASAAC lists them under; a concept has one,
    the first (``concepts.arasaac_id``).

    Args:
        mapping: {ILI: {lemma: [ARASAAC pictogram ids]}}.

    Returns:
        {ILI: pictogram id}, for the ILIs that have one.
    """
    first: dict[str, int] = {}
    for ili, by_lemma in mapping.items():
        pictogram = next((ids[0] for ids in by_lemma.values() if ids), None)
        if pictogram is not None:
            first[ili] = pictogram
    return first


def _pictograms_via(relations: list[dict], pictograms: dict[int, list[int]]) -> list[int] | None:
    """The pictograms a concept borrows from a related one, or ``None``.

    Args:
        relations: The concept's outgoing relations (``cr`` of its record:
            a symmetric relation is outgoing from both its concepts).
        pictograms: Concept rowid -> its pictograms.
    """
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


def lexeme_forms(written: Iterable[str]) -> list[str]:
    """A lexeme's wordforms as the merge stores them: the lemma (the first
    form) and then its variants, each once, in code-point order, all
    normalised (normalize_form()).  Empty forms are dropped."""
    forms = [normalize_form(form) for form in written if form]
    if not forms:
        return []
    lemma = forms[0]
    return [lemma, *sorted(set(forms[1:]) - {lemma})]


def lexeme_key(language: str, forms: Sequence[str]) -> str:
    """The key the merge unifies lexemes by: the language and the wordforms,
    lemma first, in rank order.  Two lexemes with the same key hold the
    same data, so they are one lexeme."""
    return '\x1f'.join([language, *forms])


def lexeme_index(language: str, forms: Sequence[str]) -> str:
    """A lexeme's Cygnet index: '<language>:<lemma>' (``en:dog``) for a
    lexeme with no variants; for one with variants, '~' and the first 8 hex
    digits of the SHA-256 of the variants (joined by U+001F) follow
    (``en:colour~1a2b3c4d``).  Made from the lexeme's own data alone, so it
    is the same in every build, whatever other lexemes there are:
    ``en:x`` always means the lexeme *x* with no variants.

    Args:
        language: The language code.
        forms: The wordforms, lemma first, in rank order.
    """
    index = f'{language}:{forms[0]}'
    if len(forms) > 1:
        digest = hashlib.sha256('\x1f'.join(forms[1:]).encode('utf-8')).hexdigest()
        index += f'~{digest[:8]}'
    return index


def sense_index(lexeme: str, concept: str) -> str:
    """A sense's Cygnet index: its lexeme's index and its concept's, joined
    by '::' (``en:dog::cili.i46360``, ``en:walk~1a2b3c4d::omw-ja.123-n``).
    A concept id never contains '::', so the index splits at the last one."""
    assert '::' not in concept, f'a concept id with "::": {concept}'
    return f'{lexeme}::{concept}'


def concept_of(concept: 'cyg.Concept', shared: Mapping[str, str]) -> str:
    """The id of the merged concept a .cyg concept is: its own, or the
    shared concept its identifier names when it has no ILI."""
    if ili_or_none(concept.ili) is None and concept.identifier and concept.identifier in shared:
        return shared[concept.identifier]
    return concept.id


def kept_concepts(concepts: Iterable[str], glossed: Iterable[str]) -> set[str]:
    """The concepts the merge keeps: those with a gloss in some language
    (a source's, CILI's, GlossTag's or a machine translation).
    MergeBuilder.cascade_delete() leaves out the rest, with what depends
    on them; this is its rule, for counting before the merge (Step 4).

    Args:
        concepts: Concept ids (merged ids: concept_of()).
        glossed: The ids of the concepts that have a gloss.
    """
    return set(concepts) & set(glossed)


def cleaning_losses(record: Mapping) -> dict:
    """What the cleaner left out of a lexicon, as a wordnet summary says it.

    Args:
        record: The lexicon's entry in its cleaning log's ``left_out`` (see
            cygnet_build.clean.LmfCleaner), or {} if there is none.

    Returns:
        ``lowConfidence`` if anything was dropped for a confidence score
        under CONFIDENCE_THRESHOLD: the ``threshold``, the ``concepts`` of
        the source's ``ofConcepts`` (its synsets), the ``sensesOfConcepts``
        that went with them, the ``senses`` of its ``ofSenses`` dropped for
        their own score, and the ``glosses`` and ``relations``.
        ``examples`` of ``ofExamples`` if examples were left out because
        no sense's word could be found in them.  {} if neither.
    """
    losses: dict = {}
    low = record.get('low_confidence', {})
    if any(low.values()):
        losses['lowConfidence'] = {
            'threshold': CONFIDENCE_THRESHOLD,
            'concepts': low.get('synsets', 0), 'ofConcepts': record.get('synsets', 0),
            'sensesOfConcepts': low.get('senses_of_synsets', 0),
            'senses': low.get('senses', 0), 'ofSenses': record.get('senses', 0),
            'glosses': low.get('definitions', 0), 'relations': low.get('relations', 0),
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
        self.lexemes: dict[str, str] = {}             # .cyg lexeme id -> merged lexeme key
        self.senses: dict[str, str] = {}              # .cyg sense id -> merged sense id
        self.linked = 0
        self.skipped: dict[str, int] = defaultdict(int)
        self.examples: set[int] = set()               # rowids of the examples it brought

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

        # Cross-file ID → rowid maps (persist for the entire build)
        self.concept_id_to_rowid: dict[str, int] = {}
        self.lexeme_id_to_rowid: dict[str, int] = {}
        self.sense_id_to_rowid: dict[str, int] = {}
        # The class of each concept, by rowid, as an index into cyg.CLASSES
        self._classes = array('B', [0])

        # Deduplication sets (avoid re-inserting identical rows)
        self._gloss_keys: dict[tuple[int, int], int] = {}
        # (concept rowid, language rowid) of an English gloss -> (its rank,
        # its folded text), for ENGLISH_GLOSS_PRIORITY
        self._english_gloss_kept: dict[tuple[int, int], tuple[int, str]] = {}
        self._english_gloss_resource: dict[int, str] = {}     # gloss rowid -> resource
        self._english_gloss_translated: set[int] = set()     # machine translations
        # Glosses replaced by a better English gloss: old rowid -> (new
        # rowid, whether its provenance moves to it: not for a machine
        # translation of another text), applied after each file
        # (_apply_gloss_replacements())
        self._gloss_replaced: dict[int, tuple[int, bool]] = {}
        self._glosses_removed: set[int] = set()
        # The resource whose text each gloss is, by gloss rowid, as an
        # index into _gloss_resource_codes (0: none), for the resource
        # summaries (write_resource_summaries())
        self._gloss_resource_codes: list[str] = ['']
        self._gloss_resource_index: dict[str, int] = {'': 0}
        self._gloss_resource = array('H', [0])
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
        # Each example text's rowid, so that a sentence is stored once
        # whichever files and senses bring it; and the (example, start, end,
        # sense rowid) annotations stored, so that none is stored twice.
        self._example_rowids: dict[str, int] = {}
        self._example_annotations: set[tuple[int, int, int, int]] = set()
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
            'transitive': [],
            'subsumed': [],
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
        # English glosses that lost to a better one (ENGLISH_GLOSS_PRIORITY),
        # by resource: {'same text': n, 'other text': n} (now provenance of
        # the kept gloss), {'translation of other text': n} (dropped)
        self.english_glosses_superseded: dict[str, dict[str, int]] = {}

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
        # The .cyg file is valid (Concept@ili is an ILI or absent: the
        # cleaner drops '', 'in' and junk), so the value is taken as it is.
        if ili is None and cid.startswith('cili.'):
            ili = cid.removeprefix('cili.')
        rowid = self._next_concept_id
        self._next_concept_id += 1
        self._concepts_buf.append((rowid, cid, ili, cls))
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
            lid: The key lexemes are unified by (lexeme_key()).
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
        # A provisional id: finish_lexemes() gives the lexeme its index
        # once no lexeme will change any more.
        self._lexemes_buf.append((lexeme_rowid, f'#{lexeme_rowid}', lang_rowid))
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
        # A provisional id: finish_lexemes() gives the sense its index.
        self._senses_buf.append((sense_rowid, f'#{sense_rowid}', lexeme_rowid, concept_rowid))
        self.sense_id_to_rowid[sid] = sense_rowid
        # For log messages: 'en:dog::cili.i3' (a sense id is the lexeme's key
        # and the concept's id, see _cyg_sense())
        parts = sid.split('\x1f')
        self._sense_rowid_to_id[sense_rowid] = f'{parts[0]}:{parts[1]}::{parts[-1]}' if len(parts) > 2 else sid
        self.n_prov += self._insert_prov('senses', sense_rowid, prov)
        self.n_senses += 1
        if len(self._senses_buf) >= BATCH_SIZE:
            self._flush_senses()

    def _add_gloss(
        self, concept: str, language: str, text: str,
        annotations: list[tuple[int, int, int | str]],
        translated_from: str | None, truncated: bool, prov: list[tuple],
        resource: str = '',
    ) -> None:
        """Add a gloss: one per (concept, language) is kept.  Of English
        glosses the best by ENGLISH_GLOSS_PRIORITY (of *resource*) is kept,
        replacing one already merged; a gloss that loses becomes the
        kept one's provenance, whatever its text, but for a machine
        translation of another text, which is dropped.  Of other languages
        the first is kept, and a later one only adds its provenance.  A
        non-English copy of an English gloss is dropped.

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
            resource: The .cyg file's resource (its header id).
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
        english = is_english(language)
        rank, folded = (english_gloss_rank(resource), fold_gloss(text)) if english else (0, '')
        replaced = None
        if key in self._gloss_keys:
            if not english:
                self.n_prov += self._insert_prov('glosses', self._gloss_keys[key], prov)
                return
            kept_rank, kept_folded = self._english_gloss_kept[key]
            if rank >= kept_rank:
                if self._supersede(resource, folded == kept_folded, bool(translated_from)):
                    self.n_prov += self._insert_prov('glosses', self._gloss_keys[key], prov)
                return
            replaced = self._gloss_keys[key]
            loser = self._english_gloss_resource.get(replaced, '')
            keep = self._supersede(loser, folded == kept_folded,
                                   replaced in self._english_gloss_translated)
        gloss_rowid = self._next_gloss_id
        self._next_gloss_id += 1
        self._gloss_keys[key] = gloss_rowid
        self._note_gloss_resource(gloss_rowid, resource)
        if english:
            self._english_gloss_kept[key] = (rank, folded)
            self._english_gloss_resource[gloss_rowid] = resource
            if replaced is not None:
                self._gloss_replaced[replaced] = (gloss_rowid, keep)
                del self._english_gloss_resource[replaced]
                self._english_gloss_translated.discard(replaced)
                self.n_glosses -= 1
            if translated_from:
                self._english_gloss_translated.add(gloss_rowid)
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

    def _note_gloss_resource(self, gloss_rowid: int, resource: str) -> None:
        """Record that the gloss *gloss_rowid* is *resource*'s text."""
        index = self._gloss_resource_index.get(resource)
        if index is None:
            index = self._gloss_resource_index[resource] = len(self._gloss_resource_codes)
            self._gloss_resource_codes.append(resource)
        while len(self._gloss_resource) <= gloss_rowid:
            self._gloss_resource.append(0)
        self._gloss_resource[gloss_rowid] = index

    def _supersede(self, resource: str, same_text: bool, translation: bool) -> bool:
        """Count an English gloss of *resource* that lost to a better one.

        Returns:
            Whether it becomes the kept gloss's provenance: unless it is a
            machine translation of another text.
        """
        counts = self.english_glosses_superseded.setdefault(resource, {})
        what = ('same text' if same_text else
                'translation of other text' if translation else 'other text')
        counts[what] = counts.get(what, 0) + 1
        return what != 'translation of other text'

    def _apply_gloss_replacements(self) -> None:
        """Remove the English glosses a better one replaced (_add_gloss()),
        with their annotations; move their provenance to the gloss that
        replaced them, but for a machine translation of another text's,
        which is dropped."""
        if not self._gloss_replaced:
            return
        self._flush_glosses()
        self._flush_gloss_ann()
        self._flush_prov()
        moves = list(self._gloss_replaced.items())
        self._gloss_replaced.clear()
        old = [(o,) for o, _ in moves]
        self.cur.executemany('DELETE FROM glosses WHERE rowid = ?', old)
        self.cur.executemany('DELETE FROM gloss_annotations WHERE gloss_rowid = ?', old)
        self._glosses_removed.update(o for o, _ in moves)
        table = self._prov_table_rowid('glosses')
        self.prov_cur.execute('CREATE TEMP TABLE gloss_moves '
                              '(old INTEGER PRIMARY KEY, new INTEGER, keep INTEGER)')
        self.prov_cur.executemany('INSERT INTO gloss_moves VALUES (?, ?, ?)',
                                  [(o, n, int(keep)) for o, (n, keep) in moves])
        self.prov_cur.execute(
            'DELETE FROM provenance WHERE table_rowid = ? AND item_rowid IN '
            '(SELECT old FROM gloss_moves WHERE keep = 0)', (table,))
        self.prov_cur.execute(
            'UPDATE provenance SET item_rowid = '
            '(SELECT new FROM gloss_moves WHERE old = provenance.item_rowid) '
            'WHERE table_rowid = ? AND item_rowid IN (SELECT old FROM gloss_moves)', (table,))
        self.prov_cur.execute('DROP TABLE gloss_moves')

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
        self, text: str, annotations: list[tuple[int, int, int]], prov: list[tuple],
        state: '_CygFileState',
    ) -> None:
        """Add an example sentence, with an annotation per sense it illustrates.

        A sentence is stored once: a text already stored (from this file or
        an earlier one) takes the new annotations, and the provenance of
        each file it comes from.

        Args:
            text: The sentence.
            annotations: (start, end, sense rowid) per span marking a
                sense's words; at least one.
            prov: Provenance rows (see _insert_prov).
            state: The file being merged.
        """
        ex_rowid = self._example_rowids.get(text)
        if ex_rowid is None:
            ex_rowid = self._example_rowids[text] = self._next_example_id
            self._next_example_id += 1
            self._examples_buf.append((ex_rowid, text))
            self.n_examples += 1
        if ex_rowid not in state.examples:
            state.examples.add(ex_rowid)
            self.n_prov += self._insert_prov('examples', ex_rowid, prov)
        for start, end, sense_rowid in annotations:
            key = (ex_rowid, start, end, sense_rowid)
            if key not in self._example_annotations:
                self._example_annotations.add(key)
                self._ex_ann_buf.append(key)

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
                'INSERT INTO concepts (rowid, id, ili, class) VALUES (?, ?, ?, ?)',
                self._concepts_buf,
            )
            self._concepts_buf.clear()

    def _flush_lexemes(self) -> None:
        if self._lexemes_buf:
            self.cur.executemany(
                'INSERT INTO lexemes (rowid, id, language_rowid) VALUES (?, ?, ?)',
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
                'INSERT INTO senses (rowid, id, lexeme_rowid, concept_rowid) VALUES (?, ?, ?, ?)',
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
        lexeme joins the merged lexeme with the same language and wordforms
        (lexeme_key()), whatever the classes of its senses' concepts; a
        concept's class is the one the first file to bring it in gives it.
        An example is merged with the annotations of the senses it
        illustrates; one with none that names a merged sense is not.  A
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
        self._apply_gloss_replacements()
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
        if not rec.wordforms or not rec.wordforms[0].form:
            state.skipped['lexemes without a lemma'] += 1
            return
        if not any(c in self.concept_id_to_rowid for c in concepts):
            return
        forms = lexeme_forms(wf.form for wf in rec.wordforms)
        prons: dict[str, list] = defaultdict(list)
        for wf in rec.wordforms:
            prons[normalize_form(wf.form)].extend(
                (p.variety, p.text, p.audio) for p in wf.pronunciations if p.text or p.audio)
        # One lexeme, whatever the classes of its senses' concepts
        lid = lexeme_key(rec.language, forms)
        self._add_lexeme(lid, rec.language, [(f, prons.get(f, [])) for f in forms],
                         _prov(rec.provenance, state.default(rec.id)))
        state.lexemes[rec.id] = lid

    def _cyg_sense(self, rec: 'cyg.Sense', state: _CygFileState) -> None:
        cid = state.concept(rec.signified)
        lid = state.lexemes.get(rec.signifier)
        if lid is None or cid not in self.concept_id_to_rowid:
            state.skipped['senses of an unknown lexeme or concept'] += 1
            return
        sid = f'{lid}\x1f{cid}'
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
                        _prov(rec.provenance, state.default()), state.resource)

    def _cyg_example(self, rec: 'cyg.Example', state: _CygFileState) -> None:
        annotations = []
        for start, end, sense in rec.annotations:
            rowid = self.sense_id_to_rowid.get(state.senses.get(sense, ''))
            if rowid is None:
                state.skipped['example annotations of an unknown sense'] += 1
            elif cyg.span_error(rec.text, start, end) is None:
                annotations.append((start, end, rowid))
        if not annotations:
            state.skipped['examples of no merged sense'] += 1
            return
        self._add_example(rec.text, annotations, _prov(rec.provenance, state.default()), state)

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
        when their glosses were (the GlossTag layer's annotations name
        OEWN's senses): the senses are looked up by their original ids in the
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
            if gloss_rowid and rowid and gloss_rowid not in self._glosses_removed:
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
        A lexeme has no class of its own, so a relabelled concept's senses
        stay with their lexemes.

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

    def _source_ids(self, rowids: Collection[int]) -> dict[int, dict[str, list[str]]]:
        """Where some concepts came from: each concept's resources (from the
        provenance of ``concepts`` and ``concept_ids``) with the ids it has
        in each (a WN-LMF source's synset ids).

        Args:
            rowids: Concept rowids.

        Returns:
            {concept rowid: {resource: [its ids there]}}; a resource whose
            provenance names no id has an empty list.
        """
        if not rowids:
            return {}
        self._flush_prov()
        found: dict[int, dict[str, list[str]]] = defaultdict(dict)
        wanted = sorted(set(rowids))
        for table in ('concepts', CONCEPT_IDS):
            table_rowid = self._prov_table_rowid(table)
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                for item, code, original_id in self.prov_cur.execute(
                    'SELECT p.item_rowid, r.code, p.original_id FROM provenance p '
                    'JOIN prov_resources r ON r.rowid = p.resource_rowid '
                    f'WHERE p.table_rowid = ? AND p.item_rowid IN ({",".join("?" * len(chunk))}) '
                    'ORDER BY p.rowid', (table_rowid, *chunk)):
                    ids = found[item].setdefault(code, [])
                    if original_id and original_id not in ids:
                        ids.append(original_id)
        return found

    def _class_changes(self, code: str) -> dict[str, list]:
        """A resource's entry in ``class_report``."""
        return self.class_report.setdefault(code, {'relabelled': [], 'removed': []})

    def _report_cross_class(self, relabelled: list[tuple[int, str, str]],
                            removed: list[tuple[int, int, int, int]]) -> None:
        """Log what remove_cross_class_hyponymy() did, by resource.

        A relabelled concept is listed under the resources it came from, a
        removed relation under the resource that stated it, with ``ids``:
        for every resource that has both its concepts, their ids there
        (``source`` and ``target``, its source's synset ids), so that Step 6
        (cygnet_build.lmf_fix) can leave the relation out of each cleaned
        WN-LMF file that states it.
        """
        names = {rowid: name for name, rowid in self._rel_type_cache.items()}
        concept_sources = self._resources_of('concepts', [node for node, _o, _n in relabelled])
        relation_sources = self._resources_of('concept_relations', [r[0] for r in removed])
        ends = self._source_ids([end for _r, src, tgt, _t in removed for end in (src, tgt)])
        cid = self._concept_rowid_to_id.get
        for node, old, new in relabelled:
            for code in concept_sources.get(node) or ['']:
                self._class_changes(code)['relabelled'].append(
                    {'concept': cid(node, f'#{node}'), 'from': old, 'to': new})
                logger.warning('Relabelled [%s]: %s %s -> %s (its hypernyms are %s)',
                               code, cid(node, f'#{node}'), old, new, new)
        for rowid, src, tgt, type_rowid in removed:
            for code in relation_sources.get(rowid) or ['']:
                self._class_changes(code)['removed'].append(
                    {'source': cid(src, f'#{src}'), 'type': names[type_rowid],
                     'target': cid(tgt, f'#{tgt}'),
                     'classes': [self._class_of(src), self._class_of(tgt)],
                     'ids': {resource: {'source': ids, 'target': ends[tgt][resource]}
                             for resource, ids in ends.get(src, {}).items()
                             if resource in ends.get(tgt, {})}})
                logger.warning('Cross-class hyponymy removed [%s]: %s (%s) %s %s (%s)',
                               code, cid(src, f'#{src}'), self._class_of(src), names[type_rowid],
                               cid(tgt, f'#{tgt}'), self._class_of(tgt))

    def write_class_report(self, path: Path) -> None:
        """Write what remove_cross_class_hyponymy() did, by resource, as JSON:
        {resource: {'relabelled': [{'concept', 'from', 'to'}], 'removed':
        [{'source', 'type', 'target', 'classes', 'ids'}]}}, where a removed
        relation's ``ids`` are {resource: {'source': [ids], 'target':
        [ids]}}, the ids its concepts have in each resource that has both
        (see _report_cross_class()), for Step 6 (cygnet_build.lmf_fix).

        Args:
            path: Where to write it (beside the cleaning logs).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(sorted(self.class_report.items())), indent=1,
                                   ensure_ascii=False), encoding='utf-8')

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
        """Remove concepts with no gloss and cascade to dependent rows
        (the rule of kept_concepts()).

        Returns:
            The number of rows removed, by table.  The rowids of the
            concepts, senses and concept relations removed stay in
            ``left_out``, for write_resource_summaries().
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
            DELETE FROM example_annotations
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        # Senses joined into one (merge_case_variants()) may leave an
        # example with the same annotation twice.
        self._dedup_annotations()
        self.cur.execute("""
            DELETE FROM gloss_annotations
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        self.cur.execute("""
            DELETE FROM glosses
            WHERE concept_rowid NOT IN (SELECT rowid FROM concepts)
        """)
        counts['glosses'] = self.cur.rowcount
        # An example belongs to the senses its annotations name: one with
        # none left goes.
        self.cur.execute("""
            DELETE FROM examples
            WHERE rowid NOT IN (SELECT example_rowid FROM example_annotations)
        """)
        counts['examples'] = self.cur.rowcount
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

    def finish_lexemes(self) -> int:
        """Make the lexemes unique, and give each its index.

        No two lexemes may hold the same data: the same language and the
        same wordforms (the lemma, then the variants in rank order).  The
        merge unifies lexemes by that key (lexeme_key()), but
        merge_case_variants() copies wordforms onto a lexeme, which can make
        it identical to another.  Such lexemes become one (the lowest
        rowid): their senses join (a sense for the same concept is merged,
        see _merge_sense_into()), and their pronunciations and provenance
        are kept.  Then every lexeme gets its index (lexeme_index()): the
        language and lemma, with a hash of the variants if it has any; and
        every sense its index, '<lexeme index>::<concept index>'
        (sense_index()).  Run after remove_orphans().

        Returns:
            The number of lexemes merged into another.

        Raises:
            AssertionError: If two lexemes still hold the same data, or two
                senses have the same index.
        """
        self._flush_all()
        languages = dict(self.cur.execute('SELECT rowid, code FROM languages'))
        forms: dict[int, list[str]] = defaultdict(list)
        for lexeme, form in self.cur.execute(
                'SELECT lexeme_rowid, form FROM wordforms ORDER BY lexeme_rowid, rank, rowid'):
            forms[lexeme].append(form)
        by_key: dict[str, list[int]] = defaultdict(list)
        language_of: dict[int, str] = {}
        for lexeme, language in self.cur.execute(
                'SELECT rowid, language_rowid FROM lexemes ORDER BY rowid'):
            language_of[lexeme] = languages[language]
            by_key[lexeme_key(languages[language], forms[lexeme])].append(lexeme)
        merged = 0
        for keep, *others in by_key.values():
            for other in others:
                self._merge_lexeme_into(keep, other)
                merged += 1
        if merged:
            self._dedup_sense_relations()
            self._dedup_annotations()
        rows = [(lexeme_index(language_of[lexeme], forms[lexeme]), lexeme)
                for lexeme, *_same in by_key.values()]
        indexes = [index for index, _rowid in rows]
        assert len(set(indexes)) == len(indexes), 'two lexemes have the same index'
        self.cur.executemany('UPDATE lexemes SET id = ? WHERE rowid = ?', rows)
        # A sense is one lexeme with one concept (UNIQUE), so its index is too.
        senses = [(sense_index(lexeme, concept), rowid) for rowid, lexeme, concept in self.cur.execute(
            'SELECT s.rowid, x.id, c.id FROM senses s JOIN lexemes x ON x.rowid = s.lexeme_rowid '
            'JOIN concepts c ON c.rowid = s.concept_rowid')]
        assert len({index for index, _rowid in senses}) == len(senses), \
            'two senses have the same index'
        self.cur.executemany('UPDATE senses SET id = ? WHERE rowid = ?', senses)
        self.n_lexemes -= merged
        return merged

    def _merge_lexeme_into(self, keep: int, other: int) -> None:
        """Merge a lexeme into one with the same data: its senses (one for
        a concept *keep* already has merges into that sense), the
        pronunciations its wordforms have that *keep*'s lack, and its
        provenance; then delete it."""
        for sense, concept in self.cur.execute(
                'SELECT rowid, concept_rowid FROM senses WHERE lexeme_rowid = ?',
                (other,)).fetchall():
            row = self.cur.execute(
                'SELECT rowid FROM senses WHERE lexeme_rowid = ? AND concept_rowid = ?',
                (keep, concept)).fetchone()
            self._sense_keys.discard((other, concept))
            if row:
                self._merge_sense_into(row[0], sense)
            else:
                self.cur.execute('UPDATE senses SET lexeme_rowid = ? WHERE rowid = ?',
                                 (keep, sense))
                self._sense_keys.add((keep, concept))
        targets = dict(self.cur.execute(
            'SELECT form, rowid FROM wordforms WHERE lexeme_rowid = ?', (keep,)))
        for wordform, form in self.cur.execute(
                'SELECT rowid, form FROM wordforms WHERE lexeme_rowid = ?', (other,)).fetchall():
            target = targets[form]
            self.cur.execute("""
                INSERT INTO pronunciations (wordform_rowid, variety, pronunciation, audio)
                SELECT ?, p.variety, p.pronunciation, p.audio FROM pronunciations p
                WHERE p.wordform_rowid = ? AND NOT EXISTS (
                    SELECT 1 FROM pronunciations q WHERE q.wordform_rowid = ?
                    AND q.variety IS p.variety AND q.pronunciation = p.pronunciation)
            """, (target, wordform, target))
            self.cur.execute('DELETE FROM pronunciations WHERE wordform_rowid = ?', (wordform,))
        self.cur.execute('DELETE FROM wordforms WHERE lexeme_rowid = ?', (other,))
        self.cur.execute('DELETE FROM lexemes WHERE rowid = ?', (other,))
        table = self._prov_table_rowid('lexemes')
        self.prov_cur.execute("""
            INSERT INTO provenance (table_rowid, item_rowid, resource_rowid, version, original_id)
            SELECT p.table_rowid, ?, p.resource_rowid, p.version, p.original_id
            FROM provenance p WHERE p.table_rowid = ? AND p.item_rowid = ? AND NOT EXISTS (
                SELECT 1 FROM provenance q WHERE q.table_rowid = p.table_rowid
                AND q.item_rowid = ? AND q.resource_rowid = p.resource_rowid
                AND q.original_id IS p.original_id)
        """, (keep, table, other, keep))
        self.prov_cur.execute('DELETE FROM provenance WHERE table_rowid = ? AND item_rowid = ?',
                              (table, other))

    def _dedup_annotations(self) -> None:
        """Remove example and gloss annotations that became copies of
        others when senses were merged."""
        for table, owner in (('example_annotations', 'example_rowid'),
                             ('gloss_annotations', 'gloss_rowid')):
            self.cur.execute(f"""
                DELETE FROM {table} WHERE rowid NOT IN (
                    SELECT MIN(rowid) FROM {table}
                    GROUP BY {owner}, start_offset, end_offset, sense_rowid)
            """)

    def compute_sense_numbers(self) -> None:
        """Assign sense_number: position among senses sharing (language, lemma_lower, class)."""
        self.cur.execute("""
            UPDATE senses SET sense_number = sub.idx FROM (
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
    def _transitive_edges(
        hypernyms: Mapping[int, Collection[int]],
    ) -> list[tuple[int, int, list[int]]]:
        """The edges of an acyclic hyponymy graph that a longer path implies.

        An edge A -> C (A a hyponym of C) is redundant when C is also
        reachable from A by a path of two or more edges, A -> B -> ... -> C.
        Only a concept with two or more hypernyms can have one, so the
        search starts from those alone: a depth-first walk up from its
        hypernyms, and a hypernym the walk reaches is redundant.

        The walk is kept short by a topological order: every concept is
        given its depth (the longest path down to it from a root), and a
        hypernym is shallower than its hyponyms.  A concept no deeper than
        the shallowest of the starting concept's hypernyms cannot lead up
        to any of them, so the walk does not go past it.  Each search thus
        covers only the part of the concept's ancestors between it and its
        hypernyms.  In a DAG, removing every edge found at once keeps the
        same reachability (the transitive reduction is unique).

        Args:
            hypernyms: {concept: its hypernyms}; must be acyclic (a
                concept on a cycle is left alone).

        Returns:
            (hyponym, hypernym, path) for each redundant edge, where path
            is one longer path from the hyponym to the hypernym, both ends
            included; sorted.
        """
        # Depth by Kahn's algorithm, from the roots down.
        hyponyms: dict[int, list[int]] = defaultdict(list)
        waiting: dict[int, int] = {}
        for node, ups in hypernyms.items():
            waiting[node] = len(ups)
            for up in ups:
                hyponyms[up].append(node)
                waiting.setdefault(up, len(hypernyms.get(up, ())))
        depth = dict.fromkeys((n for n, k in waiting.items() if k == 0), 0)
        queue = deque(depth)
        while queue:
            node = queue.popleft()
            for child in hyponyms.get(node, ()):
                depth[child] = max(depth.get(child, 0), depth[node] + 1)
                waiting[child] -= 1
                if waiting[child] == 0:
                    queue.append(child)

        found: list[tuple[int, int, list[int]]] = []
        for node in sorted(hypernyms):
            direct = hypernyms[node]
            if len(direct) < 2 or node not in depth or any(d not in depth for d in direct):
                continue
            floor = min(depth[d] for d in direct)
            # via[x]: the concept x was reached from, walking up
            via: dict[int, int] = {}
            stack: list[int] = []
            for start in direct:
                for up in hypernyms.get(start, ()):
                    if up not in via and depth[up] >= floor:
                        via[up] = start
                        stack.append(up)
            while stack:
                here = stack.pop()
                for up in hypernyms.get(here, ()):
                    if up not in via and depth[up] >= floor:
                        via[up] = here
                        stack.append(up)
            for target in sorted(set(direct) & via.keys()):
                path = [target]
                while path[-1] in via:
                    path.append(via[path[-1]])
                path.append(node)
                found.append((node, target, path[::-1]))
        return found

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

        A removed cycle-closing relation, a skipped reversed hyponymy
        relation, and a relation removed as transitive
        (remove_transitive_hyponymy()) also get ``src_ids`` and ``tgt_ids``: the ids its
        concepts have in the resource that stated it (its source's synset
        ids), so that Step 6 can leave it out of that source's cleaned
        WN-LMF file (cygnet_build.lmf_fix).

        Args:
            path: Destination path (e.g. ``bin/relation_conflicts.json``).
        """
        records = [(rec, rec['xml_stem']) for rec in self._conflicts['cycles']]
        records += [(rec, rec['resource_id']) for rec in self._conflicts['reversed_relations']
                    if rec['kind'] == 'concept' and rec['rel'] in HYPONYM_TYPES]
        records += [(rec, rec['resource_id']) for rec in self._conflicts['transitive']]
        rowid = self.concept_id_to_rowid.get
        ids = self._source_ids([r for rec, _code in records
                                for r in (rowid(rec['src']), rowid(rec['tgt'])) if r])
        for rec, code in records:
            rec['src_ids'] = ids.get(rowid(rec['src']), {}).get(code, [])
            rec['tgt_ids'] = ids.get(rowid(rec['tgt']), {}).get(code, [])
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

    def remove_transitive_hyponymy(self) -> int:
        """Remove the hyponymy relations a longer hyponymy path implies.

        The Cygnet paper (§4, "Merging Ontologies"): "if concept A is
        connected to B, and B is connected to C, then if an edge exists
        directly from A to C we remove it."  Run once the graph is a DAG
        (check_and_remove_new_cycles(), detect_cycles()), the cross-class
        relations are gone (remove_cross_class_hyponymy()) and the concepts
        without a gloss have been left out (cascade_delete()), so that no
        path through a relation or concept removed later justifies the
        removal of a direct one.

        The hyponymy family (hyponym_of and its subtypes class_hyponym_of
        and instance_hyponym_of, relations.toml) is reduced as one graph:
        an edge of any of the three types goes when a longer path of edges
        of any of the three types joins its two concepts.  So A
        instance_hyponym_of B, B class_hyponym_of C makes a direct
        A class_hyponym_of C (or instance_hyponym_of C) redundant.  Every
        row joining the pair goes (a pair can have a row of each type).

        Each removal is logged and recorded in the conflicts (``transitive``
        in relation_conflicts.json, see write_conflicts_json()) under the
        resource that stated it, with ``chain``, the longer path, and
        ``within_resource``: whether that resource's own hyponymy relations
        give a longer path (otherwise the relation is redundant only with
        another wordnet's relations).  As the merge keeps the provenance of
        a relation stated by several wordnets only for the first,
        ``within_resource`` can be False where another wordnet's relations
        would have made it True.

        Returns:
            The number of relations (rows) removed.
        """
        self._flush_all()
        family = [self._rel_type_cache[name] for name in HYPONYM_TYPES]
        marks = ','.join('?' * len(family))
        edges = self.cur.execute(
            f'SELECT rowid, source_rowid, target_rowid, type_rowid FROM concept_relations '
            f'WHERE type_rowid IN ({marks}) ORDER BY rowid', family).fetchall()
        hypernyms: dict[int, list[int]] = defaultdict(list)
        rows: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
        for rowid, src, tgt, type_rowid in edges:
            if (src, tgt) not in rows:
                hypernyms[src].append(tgt)
            rows[(src, tgt)].append((rowid, type_rowid))
        redundant = self._transitive_edges(hypernyms)
        if not redundant:
            return 0
        removed = [(rowid, src, tgt, type_rowid, path)
                   for src, tgt, path in redundant for rowid, type_rowid in rows[(src, tgt)]]
        self.cur.executemany('DELETE FROM concept_relations WHERE rowid = ?',
                             [(rowid,) for rowid, *_ in removed])
        for rowid, src, tgt, type_rowid, _path in removed:
            self._concept_rel_keys.pop((src, tgt, type_rowid), None)
            pair = self._hyp_pair_rows.get((src, tgt))
            if pair and (rowid, type_rowid) in pair:
                pair.remove((rowid, type_rowid))
                if not pair:
                    del self._hyp_pair_rows[(src, tgt)]
                    self._hyp_children[src].remove(tgt)
        self.n_concept_rels -= len(removed)
        self._report_transitive(removed, edges)
        return len(removed)

    def remove_subsumed_relations(self) -> dict[str, int]:
        """Remove a relation that a subtype of it repeats on the same pair.

        A pair joined by a relation and by one of its subtypes (relations.toml:
        ``parent``) in the same direction states the general relation twice,
        once with less detail: bulgur meronym_of tabbouleh (from a wordnet
        that does not say which kind) beside bulgur part_meronym_of tabbouleh.
        The general row goes; the subtype's row stays.  Two different
        subtypes of a pair (part_meronym_of and substance_meronym_of from
        two wordnets) both stay: they disagree, and each has its source.

        Covers every relation with subtypes, of concepts and of senses
        (hyponym_of, meronym_of, opposite, antonym, derivation, ...).  A
        symmetric general relation is matched by a subtype in either
        direction.  Run in the merged database only, after
        remove_transitive_hyponymy(); each removal is logged and recorded in
        the conflicts (``subsumed``) under the resource that stated it.

        Returns:
            The number of rows removed, by kind ('concept', 'sense').
        """
        self._flush_all()
        parents = dict(self.cur.execute(
            'SELECT rowid, parent_rowid FROM relation_types WHERE parent_rowid IS NOT NULL'))
        names = {rowid: name for name, rowid in self._rel_type_cache.items()}

        def ancestors(type_rowid: int) -> list[int]:
            found = []
            while type_rowid in parents:
                type_rowid = parents[type_rowid]
                found.append(type_rowid)
            return found

        counts = {}
        for kind in ('concept', 'sense'):
            table = f'{kind}_relations'
            pairs: dict[tuple[int, int], dict[int, int]] = defaultdict(dict)
            for rowid, src, tgt, type_rowid in self.cur.execute(
                    f'SELECT rowid, source_rowid, target_rowid, type_rowid FROM {table}'):
                pairs[(src, tgt)][type_rowid] = rowid
            removed: dict[int, tuple[int, int, int, int]] = {}
            for (src, tgt), types in pairs.items():
                for type_rowid in types:
                    for general in ancestors(type_rowid):
                        if general in self._symmetric:
                            # Stored lower rowid first: either direction.
                            key = (min(src, tgt), max(src, tgt))
                            candidates = [(key, pairs.get(key, {}).get(general))]
                        else:
                            candidates = [((src, tgt), types.get(general))]
                        for (a, b), rowid in candidates:
                            if rowid is not None and rowid not in removed:
                                removed[rowid] = (a, b, general, type_rowid)
            if removed:
                self.cur.executemany(f'DELETE FROM {table} WHERE rowid = ?',
                                     [(rowid,) for rowid in removed])
            keys = self._concept_rel_keys if kind == 'concept' else self._sense_rel_keys
            for rowid, (src, tgt, general, _subtype) in removed.items():
                keys.pop((src, tgt, general), None)
                if kind == 'concept':
                    rows = self._hyp_pair_rows.get((src, tgt), [])
                    if (rowid, general) in rows:
                        rows.remove((rowid, general))
                        if not rows:
                            del self._hyp_pair_rows[(src, tgt)]
                            self._hyp_children[src].remove(tgt)
            if kind == 'concept':
                self.n_concept_rels -= len(removed)
            else:
                self.n_sense_rels -= len(removed)
            stated = self._resources_of(table, list(removed))
            ids = self._concept_rowid_to_id if kind == 'concept' else self._sense_rowid_to_id
            for rowid, (src, tgt, general, subtype) in removed.items():
                for code in stated.get(rowid) or ['']:
                    self._conflicts['subsumed'].append({
                        'resource_id': code, 'kind': kind,
                        'src': ids.get(src, f'#{src}'), 'rel': names[general],
                        'tgt': ids.get(tgt, f'#{tgt}'), 'by': names[subtype],
                    })
                    logger.info('Subsumed %s relation removed [%s]: %s %s %s (by %s)',
                                kind, code, ids.get(src, f'#{src}'), names[general],
                                ids.get(tgt, f'#{tgt}'), names[subtype])
            counts[kind] = len(removed)
        return counts

    def _report_transitive(self, removed: list[tuple[int, int, int, int, list[int]]],
                           edges: list[tuple[int, int, int, int]]) -> None:
        """Log and record what remove_transitive_hyponymy() removed: one
        record per relation and resource that stated it, with
        ``within_resource`` (see there).

        Args:
            removed: (rowid, hyponym, hypernym, type rowid, longer path).
            edges: Every hyponymy row before the removal: (rowid, hyponym,
                hypernym, type rowid).
        """
        names = {rowid: name for name, rowid in self._rel_type_cache.items()}
        stated = self._resources_of('concept_relations', [r[0] for r in removed])
        codes = {code for found in stated.values() for code in found}
        # Each such resource's own hyponymy graph, before the removal.
        mine: dict[str, dict[int, set[int]]] = {code: defaultdict(set) for code in codes}
        everyone = self._resources_of('concept_relations', [r[0] for r in edges])
        for rowid, src, tgt, _type in edges:
            for code in everyone.get(rowid, ()):
                if code in mine:
                    mine[code][src].add(tgt)
        cid = self._concept_rowid_to_id.get
        for rowid, src, tgt, type_rowid, path in removed:
            for code in stated.get(rowid) or ['']:
                within = code in mine and self._longer_path(mine[code], src, tgt)
                self._conflicts['transitive'].append({
                    'resource_id': code,
                    'src': cid(src, f'#{src}'),
                    'rel': names[type_rowid],
                    'tgt': cid(tgt, f'#{tgt}'),
                    'chain': [cid(n, f'#{n}') for n in path],
                    'within_resource': within,
                })
                logger.info('Transitive hyponymy removed [%s]: %s %s %s (via %s)',
                            code, cid(src, f'#{src}'), names[type_rowid], cid(tgt, f'#{tgt}'),
                            ' → '.join(cid(n, f'#{n}') for n in path))

    @staticmethod
    def _longer_path(hypernyms: Mapping[int, Collection[int]], src: int, tgt: int) -> bool:
        """Whether *tgt* is reachable from *src* by two or more edges."""
        stack = [up for up in hypernyms.get(src, ()) if up != tgt]
        seen = set(stack)
        while stack:
            here = stack.pop()
            for up in hypernyms.get(here, ()):
                if up == tgt:
                    return True
                if up not in seen:
                    seen.add(up)
                    stack.append(up)
        return False

    def insert_resources(self) -> None:
        """Write the resources: one per .cyg file merged (its header), plus
        a bare row for any resource named in provenance that no header
        describes, with the number of concepts and senses each contributes."""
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
            self.cur.execute('INSERT INTO resources (code) VALUES (?)', (code,))
            print(f'  Added a resource named only in provenance: {code}')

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

        for code in self.remove_empty_resources():
            print(f'  Removed a resource that contributes nothing: {code}')

    # The table of the main database each provenance table's items are in.
    PROV_ITEM_TABLES = {
        'concepts': 'concepts', CONCEPT_IDS: 'concepts', 'glosses': 'glosses',
        'lexemes': 'lexemes', 'senses': 'senses', 'examples': 'examples',
        'concept_relations': 'concept_relations', 'sense_relations': 'sense_relations',
    }

    def remove_empty_resources(self) -> list[str]:
        """Remove the resources that contribute nothing: those none of
        whose provenance rows names an item the database still has.

        cascade_delete() can leave out all a resource brought: the
        Cantonese Wordnet's file has a second lexicon, cantown-en, of five
        English labels for concepts no wordnet glosses, and nothing of it
        is kept.  Such a resource would otherwise be listed (and counted)
        as a wordnet with no metadata and nothing in it.  Its provenance
        rows stay: they name the wordnet whose items were left out (an
        original-id link to one says so).  Run at the end of
        insert_resources(), once the counts are in.

        Returns:
            The codes of the resources removed, sorted.
        """
        self._flush_prov()
        tables = dict(self.prov_cur.execute('SELECT rowid, name FROM prov_tables'))
        prov_rowids = dict(self.prov_cur.execute('SELECT code, rowid FROM prov_resources'))
        # Only a resource with no concepts and no senses counted can be
        # empty; its provenance is read until an item still there is found.
        candidates = [code for (code,) in self.cur.execute(
            'SELECT code FROM resources '
            'WHERE COALESCE(concept_count, 0) = 0 AND COALESCE(sense_count, 0) = 0')]
        removed = []
        for code in candidates:
            rows = self.prov_cur.execute(
                'SELECT table_rowid, item_rowid FROM provenance WHERE resource_rowid = ?',
                (prov_rowids.get(code, -1),))
            if not any(
                    tables.get(table) in self.PROV_ITEM_TABLES and self.cur.execute(
                        f'SELECT 1 FROM {self.PROV_ITEM_TABLES[tables[table]]} WHERE rowid = ?',
                        (item,)).fetchone()
                    for table, item in rows):
                removed.append(code)
        self.cur.executemany('DELETE FROM resources WHERE code = ?', [(c,) for c in removed])
        return sorted(removed)

    def load_core_concepts(self, tab_path: Path | None = None) -> int:
        """Mark the core concepts (``concepts.core``) from a tab file of ILI
        codes (one per line).

        Args:
            tab_path: Path to the ILI tab file. Defaults to
                      ``cygnet_build/data/wn-core-ili.tab`` relative to this file.

        Returns:
            Number of concepts marked core.
        """
        if tab_path is None:
            tab_path = Path(__file__).parent / 'data' / 'wn-core-ili.tab'
        if not tab_path.exists():
            logger.warning('Core ILI file not found: %s', tab_path)
            return 0
        ilis = sorted({
            line.strip() for line in tab_path.read_text().splitlines() if line.strip()
        })
        self.cur.execute('UPDATE concepts SET core = 0')
        self.cur.execute(
            'UPDATE concepts SET core = 1 WHERE ili IN (%s)' % ','.join('?' * len(ilis)),
            ilis,
        )
        return self.cur.rowcount

    def load_arasaac(self, mapping_path: Path) -> int:
        """Give each concept whose ILI has an ARASAAC pictogram its id
        (``concepts.arasaac_id``).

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
        first_id = first_pictograms(raw)
        rows = [(first_id[ili], rowid) for rowid, ili in self.cur.execute(
                    'SELECT rowid, ili FROM concepts WHERE ili IS NOT NULL')
                if ili in first_id]
        self.cur.execute('UPDATE concepts SET arasaac_id = NULL')
        self.cur.executemany('UPDATE concepts SET arasaac_id = ? WHERE rowid = ?', rows)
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
            {resource code: {'concepts': its concepts that were removed,
            'ofConcepts': all its concepts, 'relations': the concept relations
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
            counts = lost.setdefault(code, {'concepts': 0, 'ofConcepts': 0, 'relations': 0})
            counts['ofConcepts'] += 1
            counts['concepts'] += concept in gone
        lost = {code: counts for code, counts in lost.items() if counts['concepts']}
        gone = self.left_out['concept_relations']
        for code, relation in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ?', (self._prov_table_rowid('concept_relations'),),
        ):
            if code in lost and relation in gone:
                lost[code]['relations'] += 1
        return lost

    # --- Static web data (format WEB_DATA_FORMAT; docs/WEB_UI.md) ---

    def _relations_by_end(self, table: str) -> tuple[dict[int, list[tuple]], dict[int, list[tuple]]]:
        """Every relation of a table, at both its ends, for the web data.

        A relation is stored once (docs/SCHEMA.md); the web data lists it
        with each of its two items: as outgoing at its source and as
        incoming at its target.  A symmetric relation reads the same
        either way, so it is outgoing at both ends.

        Args:
            table: 'concept_relations' or 'sense_relations'.

        Returns:
            (outgoing, incoming): item rowid -> its relations, each
            ``(type name, the item at the other end, subtype,
            subtype label)``, in rowid order of the relations.
        """
        outgoing: dict[int, list[tuple]] = {}
        incoming: dict[int, list[tuple]] = {}
        for source, target, name, symmetric, subtype, label in self.cur.execute(f"""
            SELECT r.source_rowid, r.target_rowid, t.type, t.symmetric, r.subtype, r.subtype_label
            FROM {table} r JOIN relation_types t ON t.rowid = r.type_rowid
            ORDER BY r.rowid
        """):
            outgoing.setdefault(source, []).append((name, target, subtype, label))
            ends = outgoing if symmetric else incoming
            ends.setdefault(target, []).append((name, source, subtype, label))
        return outgoing, incoming

    @staticmethod
    def _relation_entry(name: str, other: int, subtype: str | None, label: str | None) -> dict:
        """A relation as the web data writes it: its ``type`` (the
        registry name) and ``to``, the item at the other end."""
        entry: dict = {'type': name, 'to': other}
        if subtype:
            entry['subtype'] = subtype
        if label:
            entry['subtypeLabel'] = label
        return entry

    def write_resource_summaries(
        self, out_dir: Path, direction_swaps_path: Path | None = None,
        sources_path: Path | None = None, with_lmf: bool = False,
    ) -> int:
        """Precompute the summary of each resource (each row of the
        resources table), for its page on the Wordnets tab.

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
                published, for the download links, and ``publications``,
                the keys (publications.bib) of what to cite for it.
            with_lmf: The build packages the cleaned files (``build.sh
                --with-lmf``, Step 6).  Only then does a resource's
                summary (with *sources_path*) get ``lmfFile``, the archive
                its cleaned file is packaged as, so the page never links
                to an archive that was not made.

        Every resource's summary says what it contributes
        (resource_contributions()): ``glossCount``, the glosses its
        provenance is on; ``provenance``, its provenance rows by table
        (``concepts``, ``concept_ids``, ``senses``, ``glosses``,
        ``examples``, ...); and, where there are any, ``glossesShown``,
        the glosses whose text is its own, ``glossAnnotations``, the
        tagged words of those glosses, and ``translations``, those of them
        that are machine translations, by the language translated from.
        Those three are known only to the builder that merged the files.

        A wordnet (a resource with senses, or a concepts lexicon) also has
        ``classStats`` (``class``, ``count`` of concepts and
        ``iliCount`` of those with an ILI, per class), ``iliPct``,
        ``glossCount``, ``exampleCount``, ``examples`` (up to five lemmas
        per class: ``class``, ``form``, ``concept``), and the relations of
        its concepts and senses by type, ``conceptRelations`` and
        ``senseRelations`` (``type``, the registry name; ``count``; an
        example ``source`` and ``target``, and for senses their
        ``sourceForm`` and ``targetForm``).  A relation is counted once,
        in its stored direction; a symmetric one whichever end the
        wordnet has.

        A wordnet the build leaves something out of gets ``leftOut``.  If
        it lost concepts to cascade_delete() (they have no gloss): how
        many of its concepts (``concepts`` of ``ofConcepts``), of its
        senses (``senses`` of ``ofSenses``) and of the concept relations
        it states (``relations``) are not in the build.  From the cleaning
        log beside its file, where sources_path is given:
        ``lowConfidence``, what the cleaner dropped for a confidence score
        under ``threshold``, and ``examples`` of ``ofExamples``, the
        examples no sense could be found for (see cleaning_losses()).

        Returns:
            Number of summary files written.
        """
        contributions = self.resource_contributions()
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
        # Core concepts first, where there are any
        core_ex_order = '(c.core = 0),'
        core_rel_join = 'JOIN concepts cs ON cs.rowid = sr.source_rowid'
        core_rel_order = '(cs.core = 0),'

        senses_table = self._prov_table_rowid('senses')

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
        # The resource being summarised: its senses, and its concepts (those
        # of its senses, or what a concepts lexicon states: it has no senses).
        self.cur.execute('CREATE TEMP TABLE _sum_senses (id INTEGER PRIMARY KEY)')
        self.cur.execute('CREATE TEMP TABLE _sum_concepts (id INTEGER PRIMARY KEY)')
        concept_lexicons = self._concept_lexicon_concepts(resource_senses)
        resource_senses.update((code, set()) for code in concept_lexicons)
        n_written = 0

        for code, sense_rowids in resource_senses.items():
            # A resource that contributes nothing has no row, and no page
            # (remove_empty_resources()).
            if code not in lang_by_code:
                continue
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

            class_rows = self.cur.execute("""
                SELECT c.class, COUNT(*) AS cnt,
                       SUM(CASE WHEN c.ili IS NOT NULL THEN 1 ELSE 0 END) AS with_ili
                FROM _sum_concepts src JOIN concepts c ON c.rowid = src.id
                GROUP BY c.class ORDER BY cnt DESC, c.class
            """).fetchall()
            class_stats = [
                {'class': cls, 'count': cnt, 'iliCount': with_ili}
                for cls, cnt, with_ili in class_rows
            ]
            total = sum(r['count'] for r in class_stats)
            with_ili_total = sum(r['iliCount'] for r in class_stats)
            ili_pct = round(100 * with_ili_total / total) if total else None

            ex_count = self.cur.execute("""
                SELECT COUNT(DISTINCT a.example_rowid) FROM example_annotations a
                WHERE a.sense_rowid IN (SELECT id FROM _sum_senses)
            """).fetchone()[0]

            lang_code = lang_by_code.get(code) or 'en'

            example_rows = self.cur.execute(f"""
                WITH src_senses AS (
                    SELECT s.rowid, s.concept_rowid, s.sense_number, s.lexeme_rowid
                    FROM senses s WHERE s.rowid IN (SELECT id FROM _sum_senses)
                ),
                ranked AS (
                    SELECT c.class AS cls, f.form, c.rowid AS concept_rowid,
                           ROW_NUMBER() OVER (
                               PARTITION BY c.class
                               ORDER BY {core_ex_order}
                                        (CASE WHEN UNICODE(SUBSTR(f.form,1,1)) BETWEEN 97 AND 122
                                                   OR UNICODE(SUBSTR(f.form,1,1)) >= 128 THEN 0 ELSE 1 END),
                                        ss.sense_number, f.form
                           ) AS rn
                    FROM src_senses ss
                    JOIN concepts c ON c.rowid = ss.concept_rowid
                    JOIN lexemes x ON x.rowid = ss.lexeme_rowid
                    JOIN wordforms f ON f.lexeme_rowid = x.rowid AND f.rank = 0
                    JOIN languages l ON l.rowid = x.language_rowid
                    WHERE l.code = ?
                )
                SELECT cls, form, concept_rowid FROM ranked WHERE rn <= 5 ORDER BY cls, rn
            """, (lang_code,)).fetchall()
            examples = [
                {'class': cls, 'form': form, 'concept': concept_rowid}
                for cls, form, concept_rowid in example_rows
            ]

            # Each relation once, in its stored direction: those from the
            # wordnet's concepts, and the symmetric ones to them.
            rel_rows = self.cur.execute(f"""
                WITH edges AS (
                    SELECT r.rowid, r.source_rowid, r.target_rowid, r.type_rowid
                    FROM concept_relations r
                    WHERE r.source_rowid IN (SELECT id FROM _sum_concepts)
                    UNION
                    SELECT r.rowid, r.source_rowid, r.target_rowid, r.type_rowid
                    FROM concept_relations r JOIN relation_types t ON t.rowid = r.type_rowid
                    WHERE t.symmetric = 1 AND r.target_rowid IN (SELECT id FROM _sum_concepts)
                ),
                rels AS (
                    SELECT rt.type, sr.source_rowid, sr.target_rowid,
                           COUNT(*) OVER (PARTITION BY rt.type) AS cnt,
                           ROW_NUMBER() OVER (
                               PARTITION BY rt.type
                               ORDER BY {core_rel_order}
                                        (CASE WHEN NOT EXISTS(
                                            SELECT 1 FROM senses s2
                                            JOIN lexemes x2 ON x2.rowid = s2.lexeme_rowid
                                            JOIN languages l2 ON l2.rowid = x2.language_rowid
                                            WHERE s2.concept_rowid = sr.target_rowid AND l2.code = ?
                                        ) THEN 1 ELSE 0 END),
                                        sr.rowid
                           ) AS rn
                    FROM edges sr
                    JOIN relation_types rt ON rt.rowid = sr.type_rowid
                    {core_rel_join}
                )
                SELECT type, cnt, source_rowid, target_rowid
                FROM rels WHERE rn = 1
                ORDER BY cnt DESC, type
            """, (lang_code,)).fetchall()
            concept_relations = [
                {'type': t, 'count': cnt, 'source': src, 'target': tgt}
                for t, cnt, src, tgt in rel_rows
            ]

            sense_rel_rows = self.cur.execute("""
                WITH edges AS (
                    SELECT r.rowid, r.source_rowid, r.target_rowid, r.type_rowid
                    FROM sense_relations r
                    WHERE r.source_rowid IN (SELECT id FROM _sum_senses)
                    UNION
                    SELECT r.rowid, r.source_rowid, r.target_rowid, r.type_rowid
                    FROM sense_relations r JOIN relation_types t ON t.rowid = r.type_rowid
                    WHERE t.symmetric = 1 AND r.target_rowid IN (SELECT id FROM _sum_senses)
                ),
                rels AS (
                    SELECT rt.type,
                           sr.source_rowid, sr.target_rowid,
                           COUNT(*) OVER (PARTITION BY rt.type) AS cnt,
                           ROW_NUMBER() OVER (PARTITION BY rt.type ORDER BY sr.rowid) AS rn
                    FROM edges sr
                    JOIN relation_types rt ON rt.rowid = sr.type_rowid
                )
                SELECT r.type, r.cnt, r.source_rowid, r.target_rowid,
                       (SELECT f.form FROM wordforms f WHERE f.lexeme_rowid =
                           (SELECT lexeme_rowid FROM senses WHERE rowid = r.source_rowid) AND f.rank = 0 LIMIT 1) AS src_form,
                       (SELECT f.form FROM wordforms f WHERE f.lexeme_rowid =
                           (SELECT lexeme_rowid FROM senses WHERE rowid = r.target_rowid) AND f.rank = 0 LIMIT 1) AS tgt_form
                FROM rels r WHERE rn = 1
                ORDER BY r.cnt DESC, r.type
            """).fetchall()
            sense_relations = [
                {
                    'type': t, 'count': cnt, 'source': src, 'target': tgt,
                    'sourceForm': src_form, 'targetForm': tgt_form,
                }
                for t, cnt, src, tgt, src_form, tgt_form in sense_rel_rows
            ]

            summary = {
                **contributions.get(code, {}),
                'classStats': class_stats,
                'iliPct': ili_pct,
                'exampleCount': ex_count,
                'examples': examples,
                'conceptRelations': concept_relations,
                'senseRelations': sense_relations,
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
                if with_lmf:
                    summary['lmfFile'] = package_name(sources[code]['file'])
                if sources[code].get('publications'):
                    summary['publications'] = sources[code]['publications']
            (out_dir / f'{code}.json').write_text(
                json.dumps(summary, ensure_ascii=False, separators=(',', ':')),
                encoding='utf-8',
            )
            n_written += 1

        self.cur.execute('DROP TABLE _sum_senses')
        self.cur.execute('DROP TABLE _sum_concepts')
        # The other resources (CILI, GlossTag, the machine translations):
        # what they contribute, and nothing else.
        for (code,) in self.cur.execute('SELECT code FROM resources').fetchall():
            if code in resource_senses:
                continue
            summary = dict(contributions.get(code, {}))
            # A wordnet with no senses left after the merge comes here too:
            # it is still a release to download and to cite.
            source = sources.get(code, {})
            if source.get('url'):
                summary['sourceUrl'] = source['url']
            if source.get('publications'):
                summary['publications'] = source['publications']
            (out_dir / f'{code}.json').write_text(
                json.dumps(summary, ensure_ascii=False,
                           separators=(',', ':')),
                encoding='utf-8',
            )
            n_written += 1
        return n_written

    def resource_contributions(self) -> dict[str, dict]:
        """What each resource contributes, for its summary
        (write_resource_summaries()): {code: {'glossCount', 'provenance',
        and where there are any 'glossesShown', 'glossAnnotations',
        'translations'}}.
        """
        out: dict[str, dict] = {}
        for code, table, n in self.prov_cur.execute(
            'SELECT pr.code, pt.name, COUNT(*) FROM provenance p '
            'JOIN prov_resources pr ON pr.rowid = p.resource_rowid '
            'JOIN prov_tables pt ON pt.rowid = p.table_rowid '
            'GROUP BY p.resource_rowid, p.table_rowid'
        ):
            out.setdefault(code, {'glossCount': None, 'provenance': {}})['provenance'][table] = n
        for entry in out.values():
            entry['glossCount'] = entry['provenance'].get('glosses')
            entry['provenance'] = dict(sorted(entry['provenance'].items()))

        # Whose text each gloss is (_note_gloss_resource()), as merged by
        # this builder; nothing if it merged no files.
        codes, of_gloss = self._gloss_resource_codes, self._gloss_resource

        def resource_of(rowid: int) -> str:
            return codes[of_gloss[rowid]] if rowid < len(of_gloss) else ''

        def add(code: str, field: str, n: int = 1, key: str | None = None) -> None:
            if not code:
                return
            entry = out.setdefault(code, {'glossCount': None, 'provenance': {}})
            if key is None:
                entry[field] = entry.get(field, 0) + n
            else:
                counts = entry.setdefault(field, {})
                counts[key] = counts.get(key, 0) + n

        if len(of_gloss) > 1:
            for rowid, translated_from in self.cur.execute(
                'SELECT g.rowid, l.code FROM glosses g '
                'LEFT JOIN languages l ON l.rowid = g.translated_from_rowid'
            ):
                code = resource_of(rowid)
                add(code, 'glossesShown')
                if translated_from:
                    add(code, 'translations', key=translated_from)
            for rowid, n in self.cur.execute(
                'SELECT gloss_rowid, COUNT(*) FROM gloss_annotations GROUP BY gloss_rowid'
            ):
                add(resource_of(rowid), 'glossAnnotations', n)
        return out

    def write_search_index(self, data_dir: Path, version: str,
                           layout: PackLayout | None = None) -> dict:
        """Precompute the word-search index: the ``search`` pack (see
        ``cygnet_build.pack``), keyed by ``normalized_form``.

        A key's value is the list of its matches, as compact rows (see
        ``adaptStaticSearchRow()`` in web/index.html for the read-time
        adapter back to ``performSearch()``'s full field names): ``sid``
        (sense rowid), ``c`` (concept rowid), ``lg`` (language code),
        ``cl`` (the concept's class), ``ind`` (sense_number), ``l``
        (lemma), ``rk`` (rank).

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
        for norm_form, sid, concept, lg, cls, ind, lemma, rank in self.cur.execute("""
            SELECT f.normalized_form, s.rowid, c.rowid, l.code, c.class,
                   s.sense_number, f.form, f.rank
            FROM wordforms f
            JOIN lexemes x ON f.lexeme_rowid = x.rowid
            JOIN senses s ON s.lexeme_rowid = x.rowid
            JOIN concepts c ON s.concept_rowid = c.rowid
            JOIN languages l ON x.language_rowid = l.rowid
            ORDER BY f.normalized_form, s.rowid, f.rank, f.rowid
        """):
            if norm_form != form:
                if matches:
                    writer.add(form, matches)
                form, matches = norm_form, []
            matches.append({
                'sid': sid, 'c': concept, 'lg': lg, 'cl': cls,
                'ind': ind, 'l': lemma, 'rk': rank,
            })
            total_rows += 1
        if matches:
            writer.add(form, matches)

        _remove_loose(Path(data_dir) / 'search')
        return {**writer.close(), 'rows': total_rows}

    def write_concept_details(self, data_dir: Path, version: str,
                              layout: PackLayout | None = None) -> dict:
        """Precompute one record per concept, with everything the page's
        live ``queryConcept()``/``querySense()`` (web/index.html) read from
        the database, so the search-and-browse path never needs it.

        A record (docs/WEB_UI.md)::

            {"class": "noun", "ili": "i123",
             "g": {lang: gloss}, "gr": {lang: gloss rowid},
             "gtf": {lang: the language a machine-translated gloss is from},
             "truncated": {lang: true},       only if a gloss is truncated
             "ga": [annotations of the English gloss (GlossTag)],
             "s": {lang: [sense rowid, ...]}, "senses": {sense rowid: sense},
             "cr": [outgoing relations], "ci": [incoming relations],
             "ara": [pictograms], "arv": [borrowed pictograms], "core": bool}

        A sense is ``{"id", "l" (lemma), "v" (variants), "p"
        (pronunciations), "lg", "c" (concept), "ind" (sense index), "ex"
        (examples, as segments), "sr" (outgoing), "si" (incoming),
        "class"}``.

        Relations are stored once; a record lists the relations its
        concept (or sense) is the source of as outgoing (``cr``, ``sr``)
        and those it is the target of as incoming (``ci``, ``si``), each
        ``{"type": registry name, "to": the other end}`` (plus
        ``subtype``/``subtypeLabel``; a sense relation also ``toForm``, the
        other sense's lemma, and ``toConcept``, its concept).  A symmetric
        relation is outgoing at both ends.  The page labels an incoming
        relation with the registry's inverse label (web/relations.json).

        A concept with no pictogram (``ara``) may have ``arv``, the
        pictograms of a related concept (see ``PICTOGRAM_VIA``).

        The records go into the ``concepts`` pack (see
        ``cygnet_build.pack``), keyed by concept rowid.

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

        forms_by_lexeme: dict[int, list[tuple[int, str, int]]] = {}
        for lexeme_rowid, wordform_rowid, form, rank in self.cur.execute(
            'SELECT lexeme_rowid, rowid, form, rank FROM wordforms ORDER BY lexeme_rowid, rank'
        ):
            forms_by_lexeme.setdefault(lexeme_rowid, []).append((wordform_rowid, form, rank))

        def lemma_variants_wordform(lexeme_rowid: int) -> tuple[str, list[str], int | None]:
            flist = forms_by_lexeme.get(lexeme_rowid, [])
            lemma_row = next((f for f in flist if f[2] == 0), None)
            lemma = lemma_row[1] if lemma_row else ''
            lemma_wordform = lemma_row[0] if lemma_row else None
            variants = [f[1] for f in flist if f[2] > 0]
            return lemma, variants, lemma_wordform

        pron_by_wordform: dict[int, list[dict]] = {}
        for wordform_rowid, variety, pronunciation, audio in self.cur.execute(
            'SELECT wordform_rowid, variety, pronunciation, audio FROM pronunciations ORDER BY rowid'
        ):
            pron_by_wordform.setdefault(wordform_rowid, []).append({
                'variety': variety, 'pronunciation': pronunciation, 'audio': audio,
            })

        # Base sense rows, grouped by concept -- and a global sense rowid ->
        # (concept rowid, lemma) lookup, since sense relations can reach a
        # sense of another concept.
        sense_base: dict[int, list[tuple]] = {}
        sense_to_concept: dict[int, int] = {}
        sense_to_lemma: dict[int, str] = {}
        for sid, lexeme_rowid, concept_rowid, sense_number, lang_rowid in self.cur.execute("""
            SELECT s.rowid, s.lexeme_rowid, s.concept_rowid, s.sense_number, x.language_rowid
            FROM senses s JOIN lexemes x ON s.lexeme_rowid = x.rowid
            ORDER BY s.rowid  -- a concept's senses in a fixed order, whatever the query plan
        """):
            sense_base.setdefault(concept_rowid, []).append(
                (sid, lexeme_rowid, sense_number, lang_rowid)
            )
            sense_to_concept[sid] = concept_rowid
            lemma, _variants, _wordform = lemma_variants_wordform(lexeme_rowid)
            sense_to_lemma[sid] = lemma

        # Examples per sense: an example belongs to the senses its
        # annotations name, and one sentence can illustrate several senses,
        # so segments are built per (sense, example) pair, with that
        # sense's words in bold.
        examples_by_sense: dict[int, list[int]] = {}
        spans_by_sense_example: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for example_rowid, start_offset, end_offset, sense_rowid in self.cur.execute(
            'SELECT example_rowid, start_offset, end_offset, sense_rowid '
            'FROM example_annotations ORDER BY example_rowid, start_offset, end_offset'
        ):
            key = (sense_rowid, example_rowid)
            if key not in spans_by_sense_example:
                examples_by_sense.setdefault(sense_rowid, []).append(example_rowid)
            spans_by_sense_example.setdefault(key, []).append((start_offset, end_offset))
        example_text: dict[int, str] = dict(
            self.cur.execute('SELECT rowid, example FROM examples').fetchall())

        def build_segments(example_rowid: int, owning_sense: int) -> list[dict]:
            text = example_text[example_rowid]
            segments = []
            last_idx = 0
            for start, end in spans_by_sense_example[(owning_sense, example_rowid)]:
                if start < last_idx:
                    continue   # overlaps the span before it
                if start > last_idx:
                    segments.append({'text': text[last_idx:start], 'bold': False})
                segments.append({'text': text[start:end], 'bold': True})
                last_idx = end
            if last_idx < len(text):
                segments.append({'text': text[last_idx:], 'bold': False})
            return segments

        def sense_relation(rel: tuple) -> dict:
            entry = self._relation_entry(*rel)
            entry['toForm'] = sense_to_lemma.get(rel[1], '')
            entry['toConcept'] = sense_to_concept.get(rel[1])
            return entry

        sense_out_rels, sense_in_rels = self._relations_by_end('sense_relations')
        concept_out_rels, concept_in_rels = self._relations_by_end('concept_relations')

        glosses_by_concept: dict[int, list[tuple]] = {}
        for gloss_rowid, concept_rowid, gloss, gloss_lang_rowid, translated_from, truncated in self.cur.execute(
            'SELECT rowid, concept_rowid, gloss, language_rowid, translated_from_rowid, truncated '
            'FROM glosses ORDER BY language_rowid'
        ):
            glosses_by_concept.setdefault(concept_rowid, []).append(
                (gloss_rowid, gloss, gloss_lang_rowid, translated_from, truncated)
            )

        gloss_anns: dict[int, list[dict]] = {}
        for gloss_rowid, start_offset, end_offset, ann_sense in self.cur.execute(
            'SELECT gloss_rowid, start_offset, end_offset, sense_rowid '
            'FROM gloss_annotations'
        ):
            gloss_anns.setdefault(gloss_rowid, []).append(
                {'so': start_offset, 'eo': end_offset, 's': ann_sense}
            )

        arasaac_by_concept: dict[int, list[int]] = {
            concept_rowid: [arasaac_id] for concept_rowid, arasaac_id in self.cur.execute(
                'SELECT rowid, arasaac_id FROM concepts WHERE arasaac_id IS NOT NULL')
        }

        writer = PackWriter(Path(data_dir), 'concepts', version, layout or PackLayout())
        for concept_rowid, cls, ili, core in self.cur.execute(
                'SELECT rowid, class, ili, core FROM concepts ORDER BY rowid'):
            senses_out: dict[str, dict] = {}
            s_by_lang: dict[str, list[int]] = {}
            for sid, lexeme_rowid, sense_number, lang_rowid in sense_base.get(concept_rowid, []):
                lemma, variants, lemma_wordform = lemma_variants_wordform(lexeme_rowid)
                lg = lang_code.get(lang_rowid)
                prons = pron_by_wordform.get(lemma_wordform, []) if lemma_wordform else []
                ex_out = [
                    build_segments(ex_rowid, sid)
                    for ex_rowid in examples_by_sense.get(sid, [])
                ]
                senses_out[str(sid)] = {
                    'id': str(sid), 'l': lemma,
                    'v': variants or None,
                    'p': prons or None,
                    'lg': lg, 'c': concept_rowid, 'ind': sense_number,
                    'ex': ex_out or None,
                    'sr': [sense_relation(r) for r in sense_out_rels.get(sid, [])] or None,
                    'si': [sense_relation(r) for r in sense_in_rels.get(sid, [])] or None,
                    'class': cls,
                }
                s_by_lang.setdefault(lg, []).append(sid)

            g: dict[str, str] = {}
            gr: dict[str, int] = {}
            gtf: dict[str, str] = {}
            truncated_in: dict[str, bool] = {}
            ga = None
            for gloss_rowid, gloss, gloss_lang_rowid, translated_from, truncated in glosses_by_concept.get(concept_rowid, []):
                lang = lang_code.get(gloss_lang_rowid)
                if lang is None:
                    continue
                g[lang] = gloss
                gr[lang] = gloss_rowid
                if truncated:
                    truncated_in[lang] = True
                if translated_from is not None:
                    tf_code = lang_code.get(translated_from)
                    if tf_code:
                        gtf[lang] = tf_code
                if lang == 'en':
                    anns = gloss_anns.get(gloss_rowid)
                    if anns:
                        ga = anns

            outgoing = [self._relation_entry(*r) for r in concept_out_rels.get(concept_rowid, [])]
            incoming = [self._relation_entry(*r) for r in concept_in_rels.get(concept_rowid, [])]
            concept = {
                'class': cls,
                'ili': ili,
                'g': g or None,
                'gr': gr or None,
                'gtf': gtf or None,
                'ga': ga,
                's': s_by_lang or None,
                'senses': senses_out or None,
                'cr': outgoing or None,
                'ci': incoming or None,
                'ara': arasaac_by_concept.get(concept_rowid) or None,
                'core': bool(core),
            }
            if truncated_in:
                concept['truncated'] = truncated_in
            if not concept['ara']:
                borrowed = _pictograms_via(outgoing, arasaac_by_concept)
                if borrowed:
                    concept['arv'] = borrowed
            writer.add(concept_rowid, concept)

        # One file per concept, as builds before the pack wrote them.
        _remove_loose(Path(data_dir) / 'concepts')
        return writer.close()

    def write_labels_index(self, out_dir: Path) -> list[str]:
        """Precompute concept labels, one file per language, so a list of
        related concepts can show their names without fetching each one.

        ``<language>.json`` maps a concept rowid to that language's label
        for the concept: the rank-0 lemma of its sense with the lowest
        ``sense_number``.  The page shows the label in the display
        language, else the English one, else the concept's label in any
        language, as ``getConceptLabel()`` does on the live database.
        The last comes from ``fallback.json``, which maps a concept rowid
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

        # Ordered by sense_number, so the first row seen for a (concept,
        # language) and for a concept are getConceptLabel()'s
        # requested-language and any-language picks.
        by_lang: dict[str, dict[int, str]] = {}
        fallback: dict[int, list[str]] = {}
        for concept_rowid, lang_rowid, form in self.cur.execute("""
            SELECT s.concept_rowid, x.language_rowid, f.form
            FROM senses s
            JOIN lexemes x ON s.lexeme_rowid = x.rowid
            JOIN wordforms f ON f.lexeme_rowid = x.rowid AND f.rank = 0
            ORDER BY s.concept_rowid, s.sense_number, s.rowid
        """):
            lang = lang_code.get(lang_rowid)
            if lang is None:
                continue
            by_lang.setdefault(lang, {}).setdefault(concept_rowid, form)
            fallback.setdefault(concept_rowid, [lang, form])

        for lang in by_lang:
            if not LABEL_FILE_LANGUAGE.fullmatch(lang) or lang == 'fallback':
                raise ValueError(f'language code {lang!r} cannot name a labels file')
        english = by_lang.get('en', {})
        files = {lang: labels for lang, labels in by_lang.items()}
        files['fallback'] = {
            concept_rowid: label for concept_rowid, label in fallback.items()
            if concept_rowid not in english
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
        """Precompute the sense rowid -> concept rowid index, as the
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
        for sense_rowid, concept_rowid in self.cur.execute(
            'SELECT rowid, concept_rowid FROM senses ORDER BY rowid'
        ):
            writer.add(sense_rowid, concept_rowid)
        _remove_loose(Path(data_dir) / 'sense-index')
        return writer.close()

    def write_relation_graph(self, data_dir: Path, version: str) -> dict:
        """Write the concept-relation graph as flat arrays, for the page's
        path finder: ``graph-<version>.bin.gz``, read whole.

        The path finder walks relations in either direction, so the graph
        is stored undirected: a node's neighbours are the concepts it has
        a relation to and those that have one to it.  Each (node,
        neighbour) pair is kept once, with the type (the registry name) of
        the relation from the node to the neighbour if there is one, else
        of the one back, marked REVERSED so that the page labels it with
        the inverse label.  A symmetric relation reads from both ends.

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
        for source, target, name, symmetric in self.cur.execute("""
            SELECT r.source_rowid, r.target_rowid, t.type, t.symmetric
            FROM concept_relations r
            JOIN relation_types t ON r.type_rowid = t.rowid
            ORDER BY r.source_rowid, r.target_rowid, t.rowid
        """):
            if source not in index or target not in index or source == target:
                continue
            if name not in type_index:
                type_index[name] = len(types)
                types.append(name)
            a, b, code = index[source], index[target], type_index[name]
            if neighbours[a].get(b, GRAPH_REVERSED) >= GRAPH_REVERSED:
                neighbours[a][b] = code                      # a relation from a to b
            if symmetric:
                if neighbours[b].get(a, GRAPH_REVERSED) >= GRAPH_REVERSED:
                    neighbours[b][a] = code                  # reads the same from b
            else:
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

    def write_glosses(self, out_dir: Path) -> dict[str, int]:
        """Write the glosses of each language, for ``def:`` search:
        ``<language>.json``, a map from concept rowid to the concept's
        gloss in that language.

        A ``def:`` search reads the files of the languages it searches
        and nothing else, where it used to need the whole database.

        Args:
            out_dir: Directory to write the files into (``web/data/glosses``).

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
        for concept_rowid, lang_rowid, gloss in self.cur.execute("""
            SELECT concept_rowid, language_rowid, gloss
            FROM glosses
            WHERE gloss != ''
            ORDER BY concept_rowid, rowid
        """):
            lang = lang_code.get(lang_rowid)
            if lang is None:
                continue
            glosses = by_lang.setdefault(lang, {})
            earlier = glosses.get(concept_rowid)
            glosses[concept_rowid] = f'{earlier}\n{gloss}' if earlier else gloss

        for lang in by_lang:
            if not LABEL_FILE_LANGUAGE.fullmatch(lang):
                raise ValueError(f'language code {lang!r} cannot name a glosses file')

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

            {"s": [0],                     the concept's own sources
             "n": {"<sense>": [0, 3]},     its senses'
             "g": {"<gloss>": [0]},        its glosses'
             "r": {"<concept>": [1]},      the concepts at the other end of its relations
             "t": {"<sense>": [2]}}        the senses at the other end of its senses' relations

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
        of = {table: self._item_sources(table, names) for table in SOURCE_TABLES}
        # A relation is stored once: the other end of each, from either end.
        targets = ('SELECT source_rowid, target_rowid FROM concept_relations '
                   'UNION SELECT target_rowid, source_rowid FROM concept_relations '
                   'ORDER BY 1, 2')
        sense_targets = ('SELECT DISTINCT s.concept_rowid, e.other FROM ('
                         'SELECT source_rowid AS one, target_rowid AS other FROM sense_relations '
                         'UNION ALL SELECT target_rowid, source_rowid FROM sense_relations) e '
                         'JOIN senses s ON s.rowid = e.one ORDER BY 1, 2')
        parts = [
            ('n', 'senses', 'SELECT concept_rowid, rowid FROM senses ORDER BY concept_rowid, rowid'),
            ('g', 'glosses', 'SELECT concept_rowid, rowid FROM glosses ORDER BY concept_rowid, rowid'),
            ('r', 'concepts', targets),
            ('t', 'senses', sense_targets),
        ]
        runs = [(key, of[table], _Runs(self.conn.cursor().execute(query)))
                for key, table, query in parts]
        writer = PackWriter(Path(data_dir), 'sources', version, layout)
        for (concept,) in self.conn.cursor().execute('SELECT rowid FROM concepts ORDER BY rowid'):
            record: dict[str, object] = {}
            if concept in of['concepts']:
                record['s'] = of['concepts'][concept]
            for key, sources, items in runs:
                found = {item: sources[item] for item in items.take(concept) if item in sources}
                if found:
                    record[key] = found
            if record:
                writer.add(concept, record)
        return {**writer.close(), 'names': [list(name) for name in names]}

    def write_original_ids(self, data_dir: Path, version: str,
                           layout: PackLayout | None = None) -> dict:
        """Write the ids the source wordnets gave their concepts (their synset ids), as the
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
        The concept is its rowid, or 0 if the build left it out
        (cascade_delete(): it has no gloss).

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
        for original_id, resource, concept in self.prov_cur.execute("""
            SELECT p.original_id, p.resource_rowid, p.item_rowid
            FROM provenance p JOIN prov_tables t ON t.rowid = p.table_rowid
            WHERE t.name IN ('concepts', ?) AND p.original_id IS NOT NULL AND p.original_id != ''
            ORDER BY p.rowid
        """, (CONCEPT_IDS,)):
            code = codes[resource]
            rest = original_id.removeprefix(f'{code}-')
            whole = rest == original_id or not rest
            rows.append((original_id if whole else rest, whole,
                         names.setdefault(code, len(names)), concept if concept in existing else 0))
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
        """Precompute a flat ILI -> concept rowid index for ``i123``/
        ``cili.i123`` search queries. Small enough (one entry per
        ILI concept) to ship as a single file, fetched lazily on
        first use.

        Args:
            out_dir: Directory to write ``ili-index.json`` into.

        Returns:
            Number of ILI concepts indexed.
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
                       files: dict[str, object] | None = None,
                       sources_path: Path | None = None) -> None:
        """Write the top-level ``manifest.json`` the browser fetches
        first: the web-data ``format`` (WEB_DATA_FORMAT), the build
        ``version`` (also written to ``build_info`` in both databases by
        ``finalize()``), the languages, the resources and the counts the
        About tab shows, so the page needs no database for them.

        A resource is ``{code, version, label, language, url, citation,
        licence (its name), licenceUrl, email, conceptCount,
        senseCount}``, and ``publications``, the keys (publications.bib)
        of what to cite for it, where wordnets.toml gives any; ``stats`` has ``concepts``, ``lexemes``,
        ``senses``, ``glosses``, ``languages`` and ``wordnets``.

        ``packs`` lists the packed data files (see ``cygnet_build.pack``).
        The page reads static data only when the manifest has them in a
        format it knows, and otherwise loads the whole database, as it
        does with no manifest at all.

        Args:
            out_dir: Directory to write ``manifest.json`` into.
            version: The build version string also written to
                ``build_info`` in both databases.
            packs: Each pack's manifest entry, by pack name, as
                ``PackWriter.close()`` returns it.
            files: The other static data, by manifest key, as the
                writers return it: ``labels`` (``write_labels_index()``),
                ``graph`` (``write_relation_graph()``), ``forms``
                (``write_forms_list()``) and ``glosses``
                (``write_glosses()``).
            sources_path: The sources.json of Step 1, which has each
                resource's ``publications``.
        """
        languages = [
            {'code': code, 'name': name, 'rowid': rowid}
            for rowid, code, name in self.cur.execute(
                'SELECT rowid, code, name FROM languages ORDER BY code'
            )
        ]

        resources = [
            dict(zip((
                'code', 'version', 'label', 'language', 'url', 'citation',
                'licence', 'licenceUrl', 'email', 'conceptCount', 'senseCount',
            ), row))
            for row in self.cur.execute("""
                SELECT r.code, r.version, r.label, l.code AS language,
                       r.url, r.citation, r.licence, r.licence_url, r.email,
                       r.concept_count, r.sense_count
                FROM resources r
                LEFT JOIN languages l ON r.language_rowid = l.rowid
                ORDER BY r.label
            """)
        ]
        sources = read_sources(sources_path.parent) if sources_path is not None else {}
        for resource in resources:
            if keys := sources.get(resource['code'], {}).get('publications'):
                resource['publications'] = keys

        def count(sql: str) -> int:
            return self.cur.execute(sql).fetchone()[0]

        stats = {
            'concepts': count('SELECT COUNT(*) FROM concepts'),
            'lexemes': count('SELECT COUNT(*) FROM lexemes'),
            'senses': count('SELECT COUNT(*) FROM senses'),
            'glosses': count('SELECT COUNT(*) FROM glosses'),
            'languages': count('SELECT COUNT(DISTINCT language_rowid) FROM lexemes'),
            'wordnets': self.cur.execute(
                'SELECT COUNT(*) FROM resources WHERE code NOT IN '
                f'({", ".join("?" * len(NOT_WORDNETS))})', NOT_WORDNETS,
            ).fetchone()[0],
        }

        manifest = {
            'format': WEB_DATA_FORMAT,
            'version': version,
            'languages': languages,
            'resources': resources,
            'stats': stats,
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
        # idx_wordforms_lower only speeds up merge_case_variants()/compute_sense_numbers()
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


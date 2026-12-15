"""
Core merge logic for synthesising the cleaned WN-LMF files and TSV sidecars
of bin/cygnets_presynth into SQLite.
"""

import csv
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
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import langcodes
from lxml import etree as ET

from cygnet_build.cili import read_cili_tsv
from cygnet_build.graph import FORMAT as GRAPH_FORMAT
from cygnet_build.graph import MAGIC as GRAPH_MAGIC
from cygnet_build.graph import REVERSED as GRAPH_REVERSED
from cygnet_build.lmf import (
    CONCEPT_FORWARD_OF_INVERSE,
    CONFIDENCE_THRESHOLD,
    INVERSE_CONCEPT_RELATIONS,
    INVERSE_SENSE_RELATIONS,
    LEXICON_TAGS,
    PARSER_OPTIONS,
    SENSE_FORWARD_OF_INVERSE,
    canonical_relation,
    entry_written_forms,
    iter_lmf,
    lexeme_id,
    note_offsets,
    parse_note,
    pos_label,
    relation_subtype,
    relation_type,
)
from cygnet_build.multilex import dc_identifier, encode_for_xml_id, open_xml
from cygnet_build.pack import FORMAT as PACK_FORMAT
from cygnet_build.pack import PackLayout, PackWriter, gzip_member
from cygnet_build.package import package_name
from cygnet_build.presynth import read_left_out

logger = logging.getLogger(__name__)

_COMBINING_RE = re.compile(r'[\u0300-\u036f\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]')
# Full-width ASCII and half-width katakana: the only ranges fold_lemma()
# NFKC-normalises, so that compatibility characters elsewhere (\u03c1/\u03f1, m\u00b2/\u33a1)
# stay distinct.
_WIDTH_RE = re.compile(r'[\uff01-\uff5e\uff61-\uff9f]+')

# ---------------------------------------------------------------------------
# Schema constants
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE relation_types (
    rowid INTEGER PRIMARY KEY,
    type  TEXT NOT NULL UNIQUE
);
CREATE TABLE languages (
    rowid INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE,
    name  TEXT
);
CREATE TABLE synsets (
    rowid INTEGER PRIMARY KEY,
    ili   TEXT,
    pos   TEXT NOT NULL
);
CREATE TABLE entries (
    rowid          INTEGER PRIMARY KEY,
    language_rowid INTEGER NOT NULL REFERENCES languages(rowid),
    pos            TEXT NOT NULL
);
CREATE TABLE forms (
    rowid           INTEGER PRIMARY KEY,
    entry_rowid     INTEGER NOT NULL REFERENCES entries(rowid),
    form            TEXT NOT NULL,
    normalized_form TEXT,
    rank            INTEGER DEFAULT 1
);
CREATE TABLE pronunciations (
    rowid         INTEGER PRIMARY KEY,
    form_rowid    INTEGER NOT NULL REFERENCES forms(rowid),
    variety       TEXT,
    pronunciation TEXT NOT NULL,
    audio         TEXT
);
CREATE TABLE senses (
    rowid        INTEGER PRIMARY KEY,
    entry_rowid  INTEGER NOT NULL REFERENCES entries(rowid),
    synset_rowid INTEGER NOT NULL REFERENCES synsets(rowid),
    sense_index  INTEGER DEFAULT 1
);
CREATE TABLE definitions (
    rowid                 INTEGER PRIMARY KEY,
    synset_rowid          INTEGER NOT NULL REFERENCES synsets(rowid),
    definition            TEXT,
    language_rowid        INTEGER REFERENCES languages(rowid),
    translated_from_rowid INTEGER REFERENCES languages(rowid)
);
CREATE TABLE synset_relations (
    rowid         INTEGER PRIMARY KEY,
    source_rowid  INTEGER NOT NULL REFERENCES synsets(rowid),
    target_rowid  INTEGER NOT NULL REFERENCES synsets(rowid),
    type_rowid    INTEGER NOT NULL REFERENCES relation_types(rowid),
    -- A finer-grained sub-relation code the source gives beyond type_rowid
    -- (e.g. plWordnet's dc:type="plwn:56" on a relType="diminutive"
    -- relation), when there is one. NULL for the vast majority of
    -- relations, and for an inverse this builder generated itself.
    subtype       TEXT,
    -- Human-readable label for subtype (dc:description, or dc:relation for
    -- the one case that names the general relation family instead of the
    -- specific sub-code -- see plWordnet's "unresolved aspect orientation"
    -- export-compatibility relations), in the source's own language.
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
CREATE TABLE examples (
    rowid   INTEGER PRIMARY KEY,
    example TEXT NOT NULL
);
CREATE TABLE sense_examples (
    rowid         INTEGER PRIMARY KEY,
    sense_rowid   INTEGER NOT NULL REFERENCES senses(rowid),
    example_rowid INTEGER NOT NULL REFERENCES examples(rowid)
);
CREATE TABLE definition_annotations (
    rowid            INTEGER PRIMARY KEY,
    definition_rowid INTEGER NOT NULL REFERENCES definitions(rowid),
    start_offset     INTEGER NOT NULL,
    end_offset       INTEGER NOT NULL,
    sense_rowid      INTEGER NOT NULL REFERENCES senses(rowid)
);
CREATE TABLE example_annotations (
    rowid         INTEGER PRIMARY KEY,
    example_rowid INTEGER NOT NULL REFERENCES examples(rowid),
    start_offset  INTEGER NOT NULL,
    end_offset    INTEGER NOT NULL,
    sense_rowid   INTEGER NOT NULL REFERENCES senses(rowid)
);
CREATE TABLE resources (
    rowid            INTEGER PRIMARY KEY,
    code             TEXT NOT NULL,
    version          TEXT,
    label            TEXT,
    language_rowid   INTEGER REFERENCES languages(rowid),
    url              TEXT,
    citation         TEXT,
    licence          TEXT,
    email            TEXT,
    status           TEXT,
    confidence_score REAL,
    extra            TEXT,
    synset_count     INTEGER,
    sense_count      INTEGER
);
CREATE TABLE arasaac (
    synset_rowid INTEGER NOT NULL REFERENCES synsets(rowid),
    arasaac_id   INTEGER NOT NULL
);
CREATE TABLE core_synsets (
    synset_rowid INTEGER NOT NULL REFERENCES synsets(rowid)
);
CREATE TABLE build_info (
    version TEXT NOT NULL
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
CREATE INDEX idx_provenance_lookup ON provenance(table_rowid, item_rowid);
CREATE TABLE build_info (
    version TEXT NOT NULL
);
"""

INDEXES = """
CREATE INDEX idx_forms_normalized  ON forms(normalized_form);
CREATE INDEX idx_forms_lower       ON forms(LOWER(form), rank, entry_rowid);
CREATE INDEX idx_senses_entry      ON senses(entry_rowid);
CREATE INDEX idx_senses_synset    ON senses(synset_rowid);
CREATE INDEX idx_definitions_synset        ON definitions(synset_rowid);
CREATE INDEX idx_synset_relations_source   ON synset_relations(source_rowid);
CREATE INDEX idx_sense_relations_source    ON sense_relations(source_rowid);
CREATE INDEX idx_sense_relations_target    ON sense_relations(target_rowid);
CREATE INDEX idx_sense_examples_sense      ON sense_examples(sense_rowid);
CREATE INDEX idx_example_annotations_example ON example_annotations(example_rowid);
CREATE INDEX idx_example_annotations_sense ON example_annotations(sense_rowid);
CREATE INDEX idx_definition_annotations_sense ON definition_annotations(sense_rowid);
CREATE INDEX idx_arasaac_synset ON arasaac(synset_rowid);
CREATE INDEX idx_core_synsets ON core_synsets(synset_rowid);
"""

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

CILI_RESOURCE = {
    'code':    'cili',
    'version': '1.0',
    'label':   'Collaborative Interlingual Index (CILI)',
    'url':     'https://github.com/globalwordnet/cili',
    'licence':  'https://creativecommons.org/licenses/by/4.0/',
    'citation': (
        'Francis Bond, Piek Vossen, John McCrae, and Christiane Fellbaum. 2016. '
        'CILI: the Collaborative Interlingual Index. '
        'In *Proceedings of the 8th Global WordNet Conference (GWC)*, '
        'pages 50\u201357, Bucharest, Romania. Global Wordnet Association. '
        'DOI: 10.18653/v1/2016.gwc-1.9'	
    ),
}

# Resources with a documented, systematic hypernym-direction bug in their
# source data, ordered WORST FIRST, that ISN'T corrected automatically by
# cygnet_build.lmf.load_direction_swap_config() (e.g. a resource whose
# reversal rate falls short of that mechanism's threshold, or some other
# low-trust reason unrelated to a clean directional swap). Per-file cycle
# removal already catches most direction bugs when the reversed edge
# closes a cycle against relations from files merged before it; this list
# only affects resolve_residual_cycles()'s tie-break, for the cases that
# only become cyclic once a later file supplies the correct-direction edge
# for the same concept pair.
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

# Relation types that make up the IS-A hierarchy, which must stay acyclic.
HYPERNYM_TYPES = frozenset({'hypernym', 'instance_hypernym'})
HYPONYM_TYPES = frozenset({'hyponym', 'instance_hyponym'})

# A non-English definition identical to an English one for the same concept is
# an untranslated copy (e.g. FinnWordNet keeps the PWN glosses) and is dropped.
# One-word definitions are kept: words such as Romanian 'secret' or Spanish
# 'guppies' are spelled the same in both languages.
MIN_ENGLISH_COPY_WORDS = 2

# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

# Static data layouts (see cygnet_build.pack).  A search group holds the forms of
# about 32 KB of match rows, whatever their number; a group of the sense
# index is some 4,000 "sense<TAB>synset" lines.
SEARCH_LAYOUT = PackLayout(max_records=100_000, max_raw=32_000)
SENSES_LAYOUT = PackLayout(max_records=4_096, max_raw=64_000)
IDS_LAYOUT = PackLayout(max_records=512, max_raw=16_000)

# The tables whose items the page shows the sources of.
SOURCE_TABLES = ('synsets', 'senses', 'definitions')
# The provenance "table" of a synset that joined a concept another wordnet
# had already brought in: the row keeps the synset's id, and item_rowid is
# the concept's rowid.  The wordnet that brought the concept in has an
# ordinary 'synsets' row, and only that one is shown as the concept's source.
SYNSET_IDS = 'synset_ids'
# A language code that can name a labels file, <code>.json.
LABEL_FILE_LANGUAGE = re.compile(r'[A-Za-z0-9]+(-[A-Za-z0-9]+)*')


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
    """Fold a definition for comparison: case-folded, whitespace collapsed.

    Args:
        text: The definition.

    Returns:
        The folded text, e.g. 'a pet dog' for '  A pet\\tDog '.
    """
    return ' '.join(text.casefold().split())


def reading_clusters(signatures: dict[int, frozenset]) -> list[list[int]]:
    """Partition entries into groups whose readings are compatible.

    An entry's signature is its set of non-lemma forms and pronunciations.
    Two signatures are compatible when one contains the other (an empty
    signature is compatible with any).  Each entry joins the one maximal
    signature that contains its own; an entry compatible with several
    maximal signatures (e.g. a bare 物 beside 物/もの and 物/ぶつ) is
    ambiguous and only groups with entries of the same signature.

    Args:
        signatures: Entry rowid -> signature.

    Returns:
        Lists of entry rowids, each sorted, in order of their first rowid.
    """
    distinct = set(signatures.values())
    maximal = [s for s in distinct if not any(s < t for t in distinct)]
    clusters: dict[frozenset, list[int]] = {}
    for entry, sig in sorted(signatures.items()):
        homes = [m for m in maximal if sig <= m]
        clusters.setdefault(homes[0] if len(homes) == 1 else sig, []).append(entry)
    return sorted(clusters.values())


def root_tag(xml_file: Path) -> str | None:
    """The local name of an XML file's root element, read without parsing
    the rest.

    Args:
        xml_file: An XML file (.xml, .xml.gz or .xml.xz).

    Returns:
        The tag, or None for an empty file.
    """
    with open_xml(xml_file) as f:
        for _event, elem in ET.iterparse(f, events=('start',), **PARSER_OPTIONS):
            return ET.QName(elem).localname
    return None


def synset_concept_id(elem: ET._Element, lexicon: str, concepts_owner: str | None,
                      shared: Mapping[str, str] | None = None) -> str:
    """The concept a Synset names.

    Its ILI names it ('cili.<ili>'); without one it is a local concept
    '<lexicon id>.<synset id>', except in a multi-lexicon release, where
    the concepts lexicon (language "mul") and the members that Require it
    share a concept per dc:identifier: '<concepts lexicon>.<identifier>'.
    A synset of a wordnet outside the release joins a concept of a release
    whose dc:identifier it carries ('linked'); a dc:identifier that is not
    a concept's is left alone.

    Args:
        elem: The Synset.
        lexicon: Its lexicon's id.
        concepts_owner: The lexicon whose dc:identifiers key the release's
            concepts (itself for a "mul" lexicon, the required lexicon for a
            member), or None.
        shared: dc:identifier -> concept id for the concepts of the "mul"
            lexicons (shared_concept_ids()), for a lexicon outside them.

    Returns:
        The concept id.
    """
    ili = elem.get('ili')
    if ili and ili != 'in':
        return f'cili.{ili}'
    identifier = dc_identifier(elem) if concepts_owner or shared else None
    if identifier and concepts_owner:
        return f'{concepts_owner}.{encode_for_xml_id(identifier)}'
    if identifier and identifier in shared:
        return shared[identifier]
    return f'{lexicon}.{elem.get("id")}'


def shared_concept_ids(xml_files: Iterable[Path]) -> dict[str, str]:
    """The concepts of the "mul" lexicons in some WN-LMF files, by dc:identifier.

    A wordnet outside a multi-lexicon release names one of its concepts by
    giving a synset the concept's dc:identifier (see synset_concept_id()).
    If two releases use the same identifier, the file listed first wins.

    Args:
        xml_files: LMF files; lexicons that are not "mul" are passed over.

    Returns:
        dc:identifier -> concept id.
    """
    shared: dict[str, str] = {}
    for xml_file in xml_files:
        owner: str | None = None
        for event, elem in iter_lmf(xml_file, (*LEXICON_TAGS, 'Synset')):
            if event == 'start':
                if elem.tag in LEXICON_TAGS:
                    owner = elem.get('id') if elem.get('language') == 'mul' else None
            elif elem.tag == 'Synset' and owner:
                identifier = dc_identifier(elem)
                if identifier:
                    shared.setdefault(identifier, synset_concept_id(elem, owner, owner))
    return shared


def lmf_concept_index(xml_file: Path, mul_lexicons: Collection[str] = (),
                      shared: Mapping[str, str] | None = None
                      ) -> tuple[list[dict], dict[str, tuple[str, str, int]]]:
    """The lexicon headers of a WN-LMF file and the concept each of its
    synsets names (synset_concept_id()); the merge and the MT-gloss step
    both use this, so their concept ids agree.

    A "mul" lexicon keys its concepts by dc:identifier, and so does a
    lexicon that Requires a "mul" lexicon, with the required lexicon's id.
    Many wordnets Require an ordinary lexicon (the OMW ones omw-en); that
    makes no release, so only a Requires of a known "mul" lexicon counts.
    A synset of any other lexicon joins the concept in *shared* that its
    dc:identifier names, unless its own ILI says which concept it is.

    Args:
        xml_file: The LMF file.
        mul_lexicons: Ids of the "mul" lexicons of files merged before this
            one; those declared in the file itself are known anyway.
        shared: dc:identifier -> concept id for the concepts of the "mul"
            lexicons merged before this file (shared_concept_ids()).

    Returns:
        ([{'id', 'version', 'language', 'attrib', 'concepts_owner',
           'linked'} per lexicon, concepts_owner being the lexicon whose
          concepts it shares (itself for a "mul" lexicon, the required one
          for a member, else None) and linked the number of its synsets
          that joined a concept in *shared*],
         {synset id: (concept id, POS label, index into the lexicon list)}).
    """
    lexicons: list[dict] = []
    index: dict[str, tuple[str, str, int]] = {}
    known_mul = set(mul_lexicons)
    concepts_owner: str | None = None
    for event, elem in iter_lmf(xml_file, (*LEXICON_TAGS, 'Requires', 'Synset')):
        if event == 'start':
            if elem.tag in LEXICON_TAGS:
                concepts_owner = elem.get('id') if elem.get('language') == 'mul' else None
                if concepts_owner:
                    known_mul.add(concepts_owner)
                lexicons.append({'id': elem.get('id'), 'version': elem.get('version'),
                                 'language': elem.get('language'), 'attrib': dict(elem.attrib),
                                 'concepts_owner': concepts_owner, 'linked': 0})
            continue
        if elem.tag == 'Requires':
            if concepts_owner is None and elem.get('ref') in known_mul:
                concepts_owner = elem.get('ref')
                lexicons[-1]['concepts_owner'] = concepts_owner
        elif elem.tag == 'Synset':
            lexicon = lexicons[-1]['id']
            cid = synset_concept_id(elem, lexicon, concepts_owner, shared)
            # Linked: neither its own ILI's concept nor a local one
            if (shared and concepts_owner is None
                    and cid not in (f'cili.{elem.get("ili")}', f'{lexicon}.{elem.get("id")}')):
                lexicons[-1]['linked'] += 1
            index[elem.get('id')] = (cid, pos_label(elem.get('partOfSpeech')), len(lexicons) - 1)
    return lexicons, index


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


class _LmfFileState:
    """What process_lmf_file() carries through one file."""

    def __init__(self, index: dict[str, tuple[str, str, int]], mul_release: set[str]) -> None:
        self.index = index                       # synset id -> (concept id, POS, lexicon index)
        self.mul_release = mul_release           # lexicons whose lexicalized="false" senses are gaps
        self.lexicon = self.version = self.language = None
        self.sense_ids: dict[str, str] = {}      # source sense id -> merged sense id
        self.sense_relations: list[tuple] = []   # deferred until every sense exists
        self.skipped: dict[str, int] = {
            'entries of a concepts lexicon': 0,
            'entries without a lemma': 0,
            'non-lexicalised senses of a multi-lexicon release': 0,
            'senses of an unknown synset': 0,
            'sense relations to an unknown sense': 0,
            'synset relations to an unknown synset': 0,
            'synset-level examples (no sense)': 0,
        }

    def enter_lexicon(self, elem) -> None:
        """Note the Lexicon (or LexiconExtension) the next elements belong to."""
        self.lexicon = elem.get('id')
        self.version = elem.get('version')
        self.language = elem.get('language')


# ---------------------------------------------------------------------------
# Main builder class
# ---------------------------------------------------------------------------

class MergeBuilder:
    """
    Accumulates the pre-synth WN-LMF files and TSV sidecars into a single
    SQLite DB.  Each file is streamed, inserted, and freed before the next.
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
        # the duplicate-lexeme lookup 'SELECT form FROM forms WHERE entry_rowid=?'
        # is O(log n) rather than O(n) for all subsequent duplicate checks.
        self.cur.execute('CREATE INDEX idx_forms_entry ON forms(entry_rowid)')
        # Likewise for the pronunciations of an existing form when a lexeme
        # from a later wordnet merges into one already loaded.
        self.cur.execute(
            'CREATE INDEX idx_pronunciations_form ON pronunciations(form_rowid)'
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

        # Cross-file ID → rowid maps (persist for the entire build)
        self.synset_id_to_rowid: dict[str, int] = {}
        self.entry_id_to_rowid: dict[str, int] = {}
        self.sense_id_to_rowid: dict[str, int] = {}

        # Deduplication sets (avoid re-inserting identical rows)
        self._gloss_keys: dict[tuple[int, int], int] = {}
        self._sense_keys: set[tuple[int, int]] = set()
        # Maps (source, target, type_rowid) → resource_code ('' for auto-generated)
        self._synset_rel_keys: dict[tuple[int, int, int], str] = {}
        self._sense_rel_keys: dict[tuple[int, int, int], str] = {}

        # Reverse maps for human-readable conflict log messages
        self._synset_rowid_to_ili: dict[int, str] = {}
        self._sense_rowid_to_id: dict[int, str] = {}

        # (resource code, synset id) of every synset id in the provenance
        self._synset_ids: set[tuple[str, str]] = set()
        # Rowids of what cascade_delete() removed because a concept had no
        # definition, by table; the wordnet summaries say what each lost.
        self.left_out: dict[str, set[int]] = {
            'synsets': set(), 'senses': set(), 'synset_relations': set()}

        # Resource metadata collected from file root attributes
        self._resources: dict[str, dict] = {}
        # dc:identifier -> concept id, for the "mul" lexicons (share_concepts())
        self._shared_concepts: dict[str, str] = {}

        # Pre-assigned rowid counters (avoid lastrowid round-trips)
        self._next_synset_id = 1
        self._next_entry_id = 1
        self._next_form_id = 1
        self._next_pronunciation_id = 1
        self._next_sense_id = 1
        self._next_def_id = 1
        self._next_example_id = 1
        self._next_sense_rel_id = 1
        self._next_synset_rel_id = 1

        # Per-file INSERT buffers (flushed via executemany after each file)
        self._synsets_buf: list[tuple] = []
        self._entries_buf: list[tuple] = []
        self._forms_buf: list[tuple] = []
        self._pronunciations_buf: list[tuple] = []
        self._senses_buf: list[tuple] = []
        self._defs_buf: list[tuple] = []
        self._def_ann_buf: list[tuple] = []
        self._examples_buf: list[tuple] = []
        self._ex_ann_buf: list[tuple] = []
        self._sense_ex_buf: list[tuple] = []
        self._sense_rels_buf: list[tuple] = []
        self._synset_rels_buf: list[tuple] = []
        self._prov_buf: list[tuple] = []

        # The hypernym graph, kept in memory so that the per-file cycle check
        # only has to search from the new edges (see check_and_remove_new_cycles).
        # Hypernym rows are deleted during Phase 1 only by that check.
        self._hyp_children: dict[int, list[int]] = {}
        # One concept pair can have several rows (e.g. both 'hypernym' and
        # 'instance_hypernym'): (src, tgt) -> [(rowid, type_rowid), ...]
        self._hyp_pair_rows: dict[tuple[int, int], list[tuple[int, int]]] = {}
        self._hyp_type_names: dict[int, str] = {}
        # Hypernym rows buffered since the last cycle check:
        # (rowid, src, tgt, type_rowid)
        self._hyp_new: list[tuple[int, int, int, int]] = []
        # Rowids of hyponym rows, so that the inverse of a removed hypernym can
        # be deleted by rowid: synset_relations has no index during Phase 1.
        self._hypo_rowids: dict[tuple[int, int, int], int] = {}

        # Structured conflict records (written to JSON at the end of synthesis)
        self._conflicts: dict[str, list] = {
            'reversed_relations': [],
            'cycles': [],
        }

        # Definition annotations waiting for their senses (see process_cili_tsv)
        self._pending_def_annotations: list[tuple[int, int, int, str]] = []

        # Folded English definitions of each synset, and the number of
        # non-English definitions dropped as copies of them, by resource.
        self._english_glosses: dict[int, set[str]] = {}
        self.english_glosses_dropped: dict[str, int] = {}

        # Counters for progress reporting
        self.n_synsets = self.n_entries = self.n_forms = self.n_pronunciations = 0
        self.n_senses = self.n_defs = self.n_examples = 0
        self.n_sense_rels = self.n_synset_rels = self.n_prov = self.n_rel_conflicts = 0

    # --- Lookup helpers ---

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
                # name: a source using an invalid/non-standard code (e.g.
                # 'ua' instead of ISO 639-1 'uk' for Ukrainian) would
                # otherwise have that placeholder displayed everywhere.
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
        return self._get_or_insert_rowid(
            self._rel_type_cache, self.cur, 'relation_types', 'type', rel_type,
        )

    def _prov_resource_rowid(self, code: str) -> int:
        return self._get_or_insert_rowid(
            self._prov_resource_cache, self.prov_cur, 'prov_resources', 'code', code,
        )

    def _prov_table_rowid(self, name: str) -> int:
        return self._get_or_insert_rowid(
            self._prov_table_cache, self.prov_cur, 'prov_tables', 'name', name,
        )

    def _insert_prov(
        self, table_name: str, item_rowid: int,
        prov: list[tuple[str, str | None, str | None]],
    ) -> int:
        """Record where an item came from.

        Args:
            table_name: The item's table ('synsets', 'senses', ...).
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

    # --- Element workers (called by process_lmf_file and the sidecar readers) ---

    def _add_concept(self, cid: str, pos: str | None, prov: list[tuple]) -> None:
        """Create a concept.

        Args:
            cid: Its id: 'cili.<ili>' for an ILI concept, else a local id.
            pos: Its part of speech label.
            prov: Provenance rows (see _insert_prov).

        Raises:
            ValueError: If the id was already created.
        """
        if cid in self.synset_id_to_rowid:
            raise ValueError(f'Duplicate concept id: {cid}')
        ili = cid.removeprefix('cili.') if cid.startswith('cili.') else None
        rowid = self._next_synset_id
        self._next_synset_id += 1
        self._synsets_buf.append((rowid, ili, pos))
        self.synset_id_to_rowid[cid] = rowid
        self._synset_rowid_to_ili[rowid] = cid
        self.n_prov += self._insert_prov('synsets', rowid, prov)
        self._synset_ids.update((resource, original_id) for resource, _version, original_id in prov)
        self.n_synsets += 1

    def _add_lexeme(
        self, lid: str, language: str, pos: str | None,
        forms: list[tuple[str, list[tuple[str | None, str, str | None]]]],
        prov: list[tuple],
    ) -> None:
        """Create a lexical entry, or merge into the one with the same id.

        Args:
            lid: The id entries are unified by (see cygnet_build.lmf.lexeme_id).
            language: Language code.
            pos: Part of speech label.
            forms: (written form, [(variety, pronunciation, audio), ...]) in
                rank order; a form seen twice keeps its first occurrence.
            prov: Provenance rows (see _insert_prov).
        """
        if lid in self.entry_id_to_rowid:
            # Merge: same lexeme in a second wordnet -- add new wordforms and
            # any new pronunciations (including audio) for existing wordforms.
            entry_rowid = self.entry_id_to_rowid[lid]
            # The first entry's forms may still be buffered (same file).
            self._flush_forms()
            existing_rows = self.cur.execute(
                'SELECT rowid, form, rank FROM forms WHERE entry_rowid = ?', (entry_rowid,)
            ).fetchall()
            existing = {form: rowid for rowid, form, _rank in existing_rows}
            new_rank = (max(r for _, _, r in existing_rows) + 1) if existing_rows else 0
            for form, prons in forms:
                form = normalize_form(form)
                if form not in existing:
                    fid = self._next_form_id
                    self._next_form_id += 1
                    self._forms_buf.append(
                        (fid, entry_rowid, form, remove_accents(form.lower()), new_rank)
                    )
                    existing[form] = fid
                    new_rank += 1
                    self.n_forms += 1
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
                        ' WHERE form_rowid = ?', (fid,)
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
                                    ' WHERE form_rowid = ? AND variety IS ? AND pronunciation = ?',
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
            self.n_prov += self._insert_prov('entries', entry_rowid, prov)
            return

        # Build form rows first; skip the entry entirely if it has no form.
        seen: set[str] = set()
        form_rows: list[tuple] = []
        pron_rows: list[tuple] = []  # (fid, variety, text, audio)
        for form, prons in forms:
            form = normalize_form(form)
            if form in seen:
                continue
            seen.add(form)
            fid = self._next_form_id
            self._next_form_id += 1
            form_rows.append((fid, form, remove_accents(form.lower()), len(form_rows)))
            pron_rows.extend((fid, variety, ptext, audio) for variety, ptext, audio in prons)
        if not form_rows:
            return

        lang_rowid = self._lang_rowid(language)
        entry_rowid = self._next_entry_id
        self._next_entry_id += 1
        self._entries_buf.append((entry_rowid, lang_rowid, pos))
        self.entry_id_to_rowid[lid] = entry_rowid
        self.n_prov += self._insert_prov('entries', entry_rowid, prov)
        self.n_entries += 1

        for fid, form, norm, rank in form_rows:
            self._forms_buf.append((fid, entry_rowid, form, norm, rank))
        self.n_forms += len(form_rows)
        if len(self._forms_buf) >= BATCH_SIZE:
            self._flush_forms()

        for fid, variety, text, audio in pron_rows:
            pid = self._next_pronunciation_id
            self._next_pronunciation_id += 1
            self._pronunciations_buf.append((pid, fid, variety, text, audio))
        self.n_pronunciations += len(pron_rows)

    def _add_sense(self, sid: str, lexeme: str, concept: str, prov: list[tuple]) -> None:
        """Create a sense, unless its entry or concept is unknown or the pair
        already has one.

        Args:
            sid: The sense id later relations and examples refer to.
            lexeme: The entry's id (see _add_lexeme).
            concept: The concept's id (see _add_concept).
            prov: Provenance rows (see _insert_prov).
        """
        entry_rowid = self.entry_id_to_rowid.get(lexeme)
        synset_rowid = self.synset_id_to_rowid.get(concept)
        if not entry_rowid or not synset_rowid:
            return
        key = (entry_rowid, synset_rowid)
        if key in self._sense_keys:
            return
        self._sense_keys.add(key)
        sense_rowid = self._next_sense_id
        self._next_sense_id += 1
        self._senses_buf.append((sense_rowid, entry_rowid, synset_rowid))
        self.sense_id_to_rowid[sid] = sense_rowid
        self._sense_rowid_to_id[sense_rowid] = sid
        self.n_prov += self._insert_prov('senses', sense_rowid, prov)
        self.n_senses += 1
        if len(self._senses_buf) >= BATCH_SIZE:
            self._flush_senses()

    def _add_gloss(
        self, concept: str, language: str | None, text: str, annotations: list[dict],
        translated_from: str | None, prov: list[tuple],
    ) -> None:
        """Add a definition: the first per (concept, language) is kept, a
        later one only adds its provenance, and a non-English copy of an
        English one is dropped.

        Args:
            concept: The defined concept's id.
            language: The definition's language code.
            text: The definition.
            annotations: {'sense', 'start', 'end'} per annotated span.
            translated_from: Source language of a machine translation, if any.
            prov: Provenance rows (see _insert_prov).
        """
        synset_rowid = self.synset_id_to_rowid.get(concept)
        if not synset_rowid:
            return
        if self._is_english_copy(synset_rowid, language, text):
            resource = prov[0][0] if prov else ''
            self.english_glosses_dropped[resource] = (
                self.english_glosses_dropped.get(resource, 0) + 1)
            return
        lang_rowid = self._lang_rowid(language)
        key = (synset_rowid, lang_rowid)
        if key in self._gloss_keys:
            self.n_prov += self._insert_prov('definitions', self._gloss_keys[key], prov)
            return
        def_rowid = self._next_def_id
        self._next_def_id += 1
        self._gloss_keys[key] = def_rowid
        translated_from_rowid = self._lang_rowid(translated_from) if translated_from else None
        self._defs_buf.append(
            (def_rowid, synset_rowid, text, lang_rowid, translated_from_rowid)
        )
        self.n_prov += self._insert_prov('definitions', def_rowid, prov)
        self.n_defs += 1

        for ann in annotations:
            sense_rowid = self.sense_id_to_rowid.get(ann['sense'])
            if sense_rowid:
                self._def_ann_buf.append(
                    (def_rowid, ann['start'], ann['end'], sense_rowid)
                )

    def _is_english_copy(
        self, synset_rowid: int, language: str | None, text: str,
    ) -> bool:
        """Record an English definition, or spot an untranslated copy of one.

        English definitions are remembered (folded) for their synset.  A
        definition in another language is a copy if, folded, it equals one of
        them and has at least MIN_ENGLISH_COPY_WORDS words.  CILI and OEWN are
        merged first, so the English definitions are already known.

        Args:
            synset_rowid: The defined synset.
            language: The definition's language code.
            text: The definition.

        Returns:
            True if the definition should be dropped.
        """
        folded = fold_gloss(text)
        if is_english(language):
            self._english_glosses.setdefault(synset_rowid, set()).add(folded)
            return False
        return (len(folded.split()) >= MIN_ENGLISH_COPY_WORDS
                and folded in self._english_glosses.get(synset_rowid, ()))

    def _add_example(
        self, text: str, annotations: list[dict], owners: set[str], prov: list[tuple],
    ) -> None:
        """Add an example sentence to the senses it illustrates.

        Args:
            text: The sentence.
            annotations: {'sense', 'start', 'end'} per span marking a sense's
                word; each annotated sense is an owner too.
            owners: Ids of further senses the example belongs to (an LMF
                Example sits under its Sense whether or not a word in it
                could be located).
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

    def _add_sense_relation(
        self, rel_type: str, source_id: str, target_id: str,
        subtype: str | None, subtype_label: str | None, prov: list[tuple],
    ) -> None:
        """Add a sense relation and its inverse, unless the reversed relation
        is already there (a conflict, recorded) or either sense is unknown.
        A relation given as its inverse-only type ('has_feminine') is
        stored the forward way round.

        Args:
            rel_type: The relation type.
            source_id: The source sense's id.
            target_id: The target sense's id.
            subtype: A finer sub-relation code, if the source gives one.
            subtype_label: Its label.
            prov: Provenance rows (see _insert_prov); the first names the
                resource the relation is attributed to.
        """
        rel_type, source_id, target_id = canonical_relation(
            rel_type, source_id, target_id, SENSE_FORWARD_OF_INVERSE)
        source = self.sense_id_to_rowid.get(source_id)
        target = self.sense_id_to_rowid.get(target_id)
        if not source or not target:
            return

        current_resource = prov[0][0] if prov else ''
        type_rowid = self._rel_type_rowid(rel_type)
        # Unknown types (e.g. a resource's own relType="other" + dc:type
        # subtype, like plWordnet's "fuzzynimia"/"bliskoznaczność") default
        # to symmetric, same as 'other' itself (mapped to None -- no fixed
        # inverse -- in SENSE_REVERSE_RELATIONS) -- a type we have no
        # curated inverse for is far more often a resource's own reciprocal
        # sub-relation (declared both ways on purpose) than a genuinely
        # directional one we just haven't catalogued yet.
        inv = INVERSE_SENSE_RELATIONS.get(rel_type, rel_type)

        # Conflict: same relation type exists with source/target reversed
        if inv != rel_type:
            reverse_key = (target, source, type_rowid)
            if reverse_key in self._sense_rel_keys:
                src_id = self._sense_rowid_to_id.get(source, f'#{source}')
                tgt_id = self._sense_rowid_to_id.get(target, f'#{target}')
                prior = self._sense_rel_keys[reverse_key] or 'auto-generated'
                logger.warning(
                    'Reversed sense_relation skipped [%s]: %s %s %s '
                    '(conflicts with %s %s %s from [%s])',
                    current_resource, src_id, rel_type, tgt_id,
                    tgt_id, rel_type, src_id, prior,
                )
                self._conflicts['reversed_relations'].append({
                    'resource_id': current_resource,
                    'kind': 'sense',
                    'src': src_id,
                    'rel': rel_type,
                    'tgt': tgt_id,
                    'prior_resource': prior,
                })
                self.n_rel_conflicts += 1
                return

        key = (source, target, type_rowid)
        if key not in self._sense_rel_keys:
            self._sense_rel_keys[key] = current_resource
            sr_rowid = self._next_sense_rel_id
            self._next_sense_rel_id += 1
            self._sense_rels_buf.append(
                (sr_rowid, source, target, type_rowid, subtype, subtype_label))
            self.n_prov += self._insert_prov('sense_relations', sr_rowid, prov)
            self.n_sense_rels += 1

        if inv:
            inv_type = self._rel_type_rowid(inv)
            inv_key = (target, source, inv_type)
            if inv_key not in self._sense_rel_keys:
                self._sense_rel_keys[inv_key] = ''
                inv_rowid = self._next_sense_rel_id
                self._next_sense_rel_id += 1
                self._sense_rels_buf.append(
                    (inv_rowid, target, source, inv_type, None, None))
                self.n_sense_rels += 1

    def _add_concept_relation(
        self, rel_type: str, source_id: str, target_id: str,
        subtype: str | None, subtype_label: str | None, prov: list[tuple],
    ) -> None:
        """Add a concept relation and its inverse; see _add_sense_relation.

        Args:
            rel_type: The relation type.
            source_id: The source concept's id.
            target_id: The target concept's id.
            subtype: A finer sub-relation code, if the source gives one.
            subtype_label: Its label.
            prov: Provenance rows (see _insert_prov); the first names the
                resource the relation is attributed to.
        """
        rel_type, source_id, target_id = canonical_relation(
            rel_type, source_id, target_id, CONCEPT_FORWARD_OF_INVERSE)
        source = self.synset_id_to_rowid.get(source_id)
        target = self.synset_id_to_rowid.get(target_id)
        if not source or not target:
            return

        current_resource = prov[0][0] if prov else ''
        type_rowid = self._rel_type_rowid(rel_type)
        # See the matching comment in _add_sense_relation: unknown types
        # default to symmetric rather than directional.
        inv = INVERSE_CONCEPT_RELATIONS.get(rel_type, rel_type)

        if inv != rel_type:
            reverse_key = (target, source, type_rowid)
            if reverse_key in self._synset_rel_keys:
                src_ili = self._synset_rowid_to_ili.get(source, f'#{source}')
                tgt_ili = self._synset_rowid_to_ili.get(target, f'#{target}')
                prior = self._synset_rel_keys[reverse_key] or 'auto-generated'
                logger.warning(
                    'Reversed synset_relation skipped [%s]: %s %s %s '
                    '(conflicts with %s %s %s from [%s])',
                    current_resource, src_ili, rel_type, tgt_ili,
                    tgt_ili, rel_type, src_ili, prior,
                )
                self._conflicts['reversed_relations'].append({
                    'resource_id': current_resource,
                    'kind': 'synset',
                    'src': src_ili,
                    'rel': rel_type,
                    'tgt': tgt_ili,
                    'prior_resource': prior,
                })
                self.n_rel_conflicts += 1
                return

        key = (source, target, type_rowid)
        if key not in self._synset_rel_keys:
            self._synset_rel_keys[key] = current_resource
            cr_rowid = self._next_synset_rel_id
            self._next_synset_rel_id += 1
            self._synset_rels_buf.append(
                (cr_rowid, source, target, type_rowid, subtype, subtype_label))
            self.n_prov += self._insert_prov('synset_relations', cr_rowid, prov)
            self.n_synset_rels += 1
            if rel_type in HYPERNYM_TYPES:
                self._track_hypernym(cr_rowid, source, target, type_rowid, rel_type)
            elif rel_type in HYPONYM_TYPES:
                self._hypo_rowids[key] = cr_rowid

        if inv:
            inv_type = self._rel_type_rowid(inv)
            inv_key = (target, source, inv_type)
            if inv_key not in self._synset_rel_keys:
                self._synset_rel_keys[inv_key] = ''
                inv_rowid = self._next_synset_rel_id
                self._next_synset_rel_id += 1
                self._synset_rels_buf.append(
                    (inv_rowid, target, source, inv_type, None, None))
                self.n_synset_rels += 1
                if inv in HYPERNYM_TYPES:
                    self._track_hypernym(inv_rowid, target, source, inv_type, inv)
                elif inv in HYPONYM_TYPES:
                    self._hypo_rowids[inv_key] = inv_rowid

    # --- Flush helpers ---

    def _flush_synsets(self) -> None:
        if self._synsets_buf:
            self.cur.executemany(
                'INSERT INTO synsets (rowid, ili, pos) VALUES (?, ?, ?)',
                self._synsets_buf,
            )
            self._synsets_buf.clear()

    def _flush_entries(self) -> None:
        if self._entries_buf:
            self.cur.executemany(
                'INSERT INTO entries (rowid, language_rowid, pos) VALUES (?, ?, ?)',
                self._entries_buf,
            )
            self._entries_buf.clear()

    def _flush_forms(self) -> None:
        if self._forms_buf:
            self.cur.executemany(
                'INSERT INTO forms '
                '(rowid, entry_rowid, form, normalized_form, rank) VALUES (?, ?, ?, ?, ?)',
                self._forms_buf,
            )
            self._forms_buf.clear()

    def _flush_pronunciations(self) -> None:
        if self._pronunciations_buf:
            self.cur.executemany(
                'INSERT INTO pronunciations '
                '(rowid, form_rowid, variety, pronunciation, audio) VALUES (?, ?, ?, ?, ?)',
                self._pronunciations_buf,
            )
            self._pronunciations_buf.clear()

    def _flush_senses(self) -> None:
        if self._senses_buf:
            self.cur.executemany(
                'INSERT INTO senses (rowid, entry_rowid, synset_rowid) VALUES (?, ?, ?)',
                self._senses_buf,
            )
            self._senses_buf.clear()

    def _flush_defs(self) -> None:
        if self._defs_buf:
            self.cur.executemany(
                'INSERT INTO definitions '
                '(rowid, synset_rowid, definition, language_rowid, translated_from_rowid) '
                'VALUES (?, ?, ?, ?, ?)',
                self._defs_buf,
            )
            self._defs_buf.clear()

    def _flush_def_ann(self) -> None:
        if self._def_ann_buf:
            self.cur.executemany(
                'INSERT INTO definition_annotations '
                '(definition_rowid, start_offset, end_offset, sense_rowid) '
                'VALUES (?, ?, ?, ?)',
                self._def_ann_buf,
            )
            self._def_ann_buf.clear()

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

    def _flush_synset_rels(self) -> None:
        if self._synset_rels_buf:
            self.cur.executemany(
                'INSERT INTO synset_relations '
                '(rowid, source_rowid, target_rowid, type_rowid, subtype, subtype_label) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                self._synset_rels_buf,
            )
            self._synset_rels_buf.clear()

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
        self._flush_synsets()
        self._flush_entries()
        self._flush_forms()
        self._flush_pronunciations()
        self._flush_senses()
        self._flush_defs()
        self._flush_def_ann()
        self._flush_examples()
        self._flush_ex_ann()
        self._flush_sense_ex()
        self._flush_sense_rels()
        self._flush_synset_rels()
        self._flush_prov()

    # --- File processing ---

    def process_file(self, xml_file: Path) -> None:
        """Stream one pre-synth file into the DB: a WN-LMF file, or one of
        the TSV sidecars (cili.tsv, mtg.tsv).

        Args:
            xml_file: The file to merge.

        Raises:
            ValueError: If the file is neither.
        """
        if xml_file.suffix == '.tsv':
            if xml_file.stem.startswith('cili'):
                self.process_cili_tsv(xml_file)
            elif xml_file.stem.startswith('mtg'):
                self.process_mtg_tsv(xml_file)
            else:
                raise ValueError(f'unknown sidecar {xml_file.name}')
            return
        if root_tag(xml_file) != 'LexicalResource':
            raise ValueError(f'{xml_file.name}: not a WN-LMF file')
        self.process_lmf_file(xml_file)

    # --- Sidecars ---

    def process_cili_tsv(self, tsv_file: Path) -> None:
        """Merge the CILI release file: one concept per ILI, with its English
        definition, both attributed to PWN 3.0 as the CILI XML was.

        A ``cili_glosstag.json`` beside it ({ili: [[start, end, sense id],
        ...]}, sense ids as the annotating wordnet writes them) annotates
        the definitions; those senses only exist once that wordnet is
        merged, so the annotations wait for resolve_pending_annotations().

        Args:
            tsv_file: bin/cili.tsv.
        """
        glosstag_path = tsv_file.with_name('cili_glosstag.json')
        glosstag = json.loads(glosstag_path.read_text(encoding='utf-8')) \
            if glosstag_path.exists() else {}
        self._resources.setdefault(CILI_RESOURCE['code'], {
            'id': CILI_RESOURCE['code'], 'version': CILI_RESOURCE['version'],
            'label': CILI_RESOURCE['label']})
        for row in read_cili_tsv(tsv_file):
            cid = f'cili.{row.ili}'
            prov = [(row.resource, row.version, row.original_id)]
            self._add_concept(cid, row.pos, prov)
            if not row.definition:
                continue
            self._add_gloss(cid, 'en', row.definition, [], None, prov)
            def_rowid = self._gloss_keys.get((self.synset_id_to_rowid[cid], self._lang_rowid('en')))
            for start, end, sense_id in glosstag.get(row.ili, ()):
                self._pending_def_annotations.append((def_rowid, start, end, sense_id))
        self._flush_all()

    def process_mtg_tsv(self, tsv_file: Path) -> None:
        """Merge the machine-translated glosses (columns concept, language,
        translated_from, definition), attributed to the 'mtg' resource.

        Args:
            tsv_file: The mtg.tsv Step 4 wrote.
        """
        prov = [('mtg', '1.0', None)]
        with open(tsv_file, encoding='utf-8', newline='') as f:
            reader = csv.DictReader(f, delimiter='\t')
            for row in reader:
                text = (row.get('definition') or '').strip()
                if text:
                    self._add_gloss(row['concept'], row['language'], text, [],
                                    row.get('translated_from') or None, prov)
        self._flush_all()

    def resolve_pending_annotations(self) -> int:
        """Write the definition annotations whose senses were not merged yet
        when their definitions were: the senses are looked up by their
        original ids in the provenance written since.

        Returns:
            The number of annotations written.
        """
        if not self._pending_def_annotations:
            return 0
        self._flush_prov()
        wanted = {sense_id for _d, _s, _e, sense_id in self._pending_def_annotations}
        self.prov_cur.execute('CREATE TEMP TABLE wanted_senses (original_id TEXT PRIMARY KEY)')
        self.prov_cur.executemany('INSERT OR IGNORE INTO wanted_senses VALUES (?)',
                                  [(w,) for w in wanted])
        rowids = dict(self.prov_cur.execute(
            'SELECT p.original_id, p.item_rowid FROM provenance p '
            'JOIN wanted_senses w ON w.original_id = p.original_id '
            'WHERE p.table_rowid = ?', (self._prov_table_rowid('senses'),)))
        self.prov_cur.execute('DROP TABLE wanted_senses')
        n = 0
        for def_rowid, start, end, sense_id in self._pending_def_annotations:
            rowid = rowids.get(sense_id)
            if def_rowid and rowid:
                self._def_ann_buf.append((def_rowid, start, end, rowid))
                n += 1
        self._pending_def_annotations.clear()
        self._flush_def_ann()
        return n

    # --- WN-LMF input ---

    def process_lmf_file(self, xml_file: Path) -> None:
        """Stream one WN-LMF 1.4 file into the DB.

        The file is a cleaned source (docs/history/2026-11-lmf-migration.md,
        "Replace the Cygnet XML schema with GWA WN-LMF") and is trusted: no
        confidence filtering, within-file dedup or direction swapping
        happens here, only the cross-wordnet work.

        An LMF file lists LexicalEntries before the Synsets their Senses
        point at, so a first pass indexes every Synset and the concepts are
        created from that index; a second pass streams entries and synsets.
        Sense relations may point at a sense declared later, so they are
        added after the second pass.  A Synset's ILI names its concept; a
        synset without one is a local concept '<lexicon id>.<synset id>',
        except in a multi-lexicon release: there the concepts lexicon
        (language "mul") and the member lexicons that Require it share a
        concept per dc:identifier, '<concepts lexicon id>.<identifier>'.
        A synset of any other wordnet whose dc:identifier is that of a
        concept of a release merged earlier joins that concept, unless its
        own ILI says which concept it is; a definition it gives is kept.
        Examples under a Sense belong to it, with the sense's word at the
        spans in note="offsets=..."; Examples left under a Synset have no
        sense and are not merged.  A "mul" lexicon contributes concepts,
        not entries: its LexicalEntries (placeholders the DTD demands) are
        skipped.  A lexicalized="false" Sense in such a release is a gap
        marker (the English kin lexicon puts descriptions like "woman's
        brother" on them) and is skipped; elsewhere the flag is not acted
        on, since COW puts it on 19K ordinary adjective senses.

        Args:
            xml_file: The LMF file (.xml, .xml.gz or .xml.xz).
        """
        lexicons, index = self._index_lmf_synsets(xml_file)
        state = _LmfFileState(index, {lx['id'] for lx in lexicons if lx['concepts_owner']})
        for event, elem in iter_lmf(xml_file, (*LEXICON_TAGS, 'LexicalEntry', 'Synset')):
            if event == 'start':
                if elem.tag in LEXICON_TAGS:
                    state.enter_lexicon(elem)
            elif elem.tag == 'LexicalEntry':
                self._lmf_entry(elem, state)
            elif elem.tag == 'Synset':
                self._lmf_synset(elem, state)
        for old_source, target, rel_type, subtype, label, prov in state.sense_relations:
            source_id = state.sense_ids.get(old_source)
            target_id = state.sense_ids.get(target)
            if source_id and target_id:
                self._add_sense_relation(rel_type, source_id, target_id, subtype, label, prov)
            else:
                state.skipped['sense relations to an unknown sense'] += 1
        self._flush_all()
        for what, n in sorted(state.skipped.items()):
            if n:
                logger.info('  %s: %d %s', xml_file.name, n, what)

    def share_concepts(self, xml_files: Iterable[Path]) -> None:
        """Let synsets of any wordnet join the "mul" lexicons' concepts.

        Call it with every file before merging: a synset joins the concept
        its dc:identifier names however the files are ordered, as in the
        MT-gloss step (cygnet_build.mtg), so the two name the concepts alike.

        Args:
            xml_files: LMF files; only their "mul" lexicons are read.
        """
        for identifier, cid in shared_concept_ids(xml_files).items():
            self._shared_concepts.setdefault(identifier, cid)

    def _index_lmf_synsets(self, xml_file: Path) -> tuple[list[dict], dict[str, tuple[str, str, int]]]:
        """First pass over an LMF file: record each lexicon's header and
        create its concepts (see lmf_concept_index()).  A synset whose
        concept is there already leaves its id (see SYNSET_IDS).

        Args:
            xml_file: The LMF file.

        Returns:
            What lmf_concept_index() returns: the lexicon headers and
            {synset id: (concept id, POS label, lexicon index)} for every Synset.
        """
        lexicons, index = lmf_concept_index(
            xml_file, {rid for rid, attrib in self._resources.items() if attrib.get('language') == 'mul'},
            self._shared_concepts)
        for lexicon in lexicons:
            if lexicon['id'] and lexicon['id'] not in self._resources:
                self._resources[lexicon['id']] = lexicon['attrib']
            if lexicon['linked']:
                logger.info('  %s: %d synsets joined shared concepts by dc:identifier',
                            lexicon['id'], lexicon['linked'])
        for sid, (cid, pos, i) in index.items():
            resource = lexicons[i]['id']
            prov = [(resource, lexicons[i]['version'], sid)]
            if cid not in self.synset_id_to_rowid:
                self._add_concept(cid, pos, prov)
            elif (resource, sid) not in self._synset_ids:
                self._synset_ids.add((resource, sid))
                self.n_prov += self._insert_prov(SYNSET_IDS, self.synset_id_to_rowid[cid], prov)
        return lexicons, index

    def _lmf_entry(self, elem, state: '_LmfFileState') -> None:
        """Merge one LexicalEntry: its entry, senses and sense examples;
        its sense relations are deferred to the end of the file."""
        if state.language == 'mul':
            state.skipped['entries of a concepts lexicon'] += 1
            return
        forms = entry_written_forms(elem)
        if not forms:
            state.skipped['entries without a lemma'] += 1
            return
        lemma = elem.find('Lemma')
        pos = pos_label(lemma.get('partOfSpeech'))
        lid = lexeme_id(state.language, pos, forms)
        prons: dict[str, list] = {}
        for form_elem in elem.iterchildren('Lemma', 'Form', 'ExternalForm'):
            written = form_elem.get('writtenForm')
            if written:
                prons.setdefault(written, []).extend(
                    (p.get('variety'), p.text or '', p.get('audio'))
                    for p in form_elem.iterchildren('Pronunciation')
                    if p.text or p.get('audio'))
        prov = [(state.lexicon, state.version, elem.get('id'))]
        prov.extend((state.lexicon, state.version, merged)
                    for merged in parse_note(elem.get('note')).get('merged', '').split())
        self._add_lexeme(lid, state.language, pos, [(f, prons.get(f, [])) for f in forms], prov)

        gap_marker = state.lexicon in state.mul_release
        for sense in elem.iterchildren('Sense', 'ExternalSense'):
            if gap_marker and sense.get('lexicalized') == 'false':
                state.skipped['non-lexicalised senses of a multi-lexicon release'] += 1
                continue
            old_sid = sense.get('id')
            concept = state.index.get(sense.get('synset'))
            if concept is None:
                state.skipped['senses of an unknown synset'] += 1
                continue
            cid = concept[0]
            sid = f'{lid}.{cid}'
            state.sense_ids[old_sid] = sid
            self._add_sense(sid, lid, cid, [(state.lexicon, state.version, old_sid)])
            rel_prov = [(state.lexicon, state.version, None)]
            for example in sense.iterchildren('Example'):
                text = example.text or ''
                if not text.strip():
                    continue
                spans = note_offsets(example.get('note'), text)
                annotations = [{'sense': sid, 'start': a, 'end': b} for a, b in spans]
                self._add_example(text, annotations, {sid}, rel_prov)
            for rel in sense.iterchildren('SenseRelation'):
                rel_type = relation_type(rel)
                subtype, label = relation_subtype(rel, rel_type)
                state.sense_relations.append(
                    (old_sid, rel.get('target'), rel_type, subtype, label, rel_prov))

    def _lmf_synset(self, elem, state: '_LmfFileState') -> None:
        """Merge one Synset's definitions and relations (its concept was
        created in the first pass)."""
        cid, _pos, _lexicon = state.index[elem.get('id')]
        prov = [(state.lexicon, state.version, None)]
        for definition in elem.iterchildren('Definition'):
            text = definition.text or ''
            if not text.strip():
                continue
            language = definition.get('language') or state.language
            translated_from = parse_note(definition.get('note')).get('translated_from')
            self._add_gloss(cid, language, text, [], translated_from, prov)
        for rel in elem.iterchildren('SynsetRelation'):
            target = state.index.get(rel.get('target'))
            if target is None:
                state.skipped['synset relations to an unknown synset'] += 1
                continue
            rel_type = relation_type(rel)
            subtype, label = relation_subtype(rel, rel_type)
            self._add_concept_relation(rel_type, cid, target[0], subtype, label, prov)
        state.skipped['synset-level examples (no sense)'] += sum(
            1 for _ in elem.iterchildren('Example'))

    # --- Post-processing (run after all files are loaded) ---

    def merge_case_variants(self) -> dict[str, int]:
        """
        Consolidate senses where variant lexemes map to the same synset.

        Entries in the same language and part of speech whose lemmas are
        equal under fold_lemma() (e.g. 'Bank'/'bank', 'ＶＩＰ'/'VIP') and
        that have a sense for the same concept are merged: all wordforms
        move to the lowest-rowid entry, the duplicate sense is deleted, and
        all references are updated.  Entries whose readings differ
        (homographs such as 物 もの/ぶつ) are left apart; see
        reading_clusters().

        Returns:
            Senses removed, as {'identical': n, 'variant': n}: 'identical'
            for entries with exactly the same lemma, 'variant' for case or
            width variants.
        """
        self.conn.create_function('fold_lemma', 1, fold_lemma, deterministic=True)
        groups = self.cur.execute("""
            SELECT GROUP_CONCAT(s.rowid || ':' || e.rowid)
            FROM senses s
            JOIN entries e ON s.entry_rowid = e.rowid
            JOIN forms   f ON f.entry_rowid = e.rowid AND f.rank = 0
            GROUP BY fold_lemma(f.form), e.language_rowid, e.pos, s.synset_rowid
            HAVING COUNT(*) > 1
        """).fetchall()

        removed = {'identical': 0, 'variant': 0}
        for (members,) in groups:
            sense_of: dict[int, int] = {}
            for pair in members.split(','):
                sense_rowid, entry_rowid = map(int, pair.split(':'))
                if sense_rowid < sense_of.get(entry_rowid, sense_rowid + 1):
                    sense_of[entry_rowid] = sense_rowid
            if len(sense_of) < 2:
                continue
            for cluster in reading_clusters(self._reading_signatures(list(sense_of))):
                if len(cluster) < 2:
                    continue
                keep_entry, *others = cluster
                identical, variant = self._merge_variant_senses(
                    keep_entry, sense_of[keep_entry],
                    [(sense_of[e], e) for e in others],
                )
                removed['identical'] += identical
                removed['variant'] += variant

        # Dedup any sense_relations that became identical after the redirect
        self.cur.execute("""
            DELETE FROM sense_relations WHERE rowid NOT IN (
                SELECT MIN(rowid)
                FROM sense_relations
                GROUP BY source_rowid, target_rowid, type_rowid
            )
        """)
        return removed

    def _reading_signatures(self, entries: list[int]) -> dict[int, frozenset]:
        """Return each entry's non-lemma forms and pronunciations.

        Forms that only vary the lemma (e.g. 'bank' moved onto 'Bank' by an
        earlier merge) are not readings and are left out.

        Args:
            entries: Entry rowids.

        Returns:
            Entry rowid -> frozenset of ('form', text) and ('pron', text) items.
        """
        sigs: dict[int, set] = {e: set() for e in entries}
        marks = ','.join('?' * len(entries))
        rows = self.cur.execute(f"""
            SELECT f.entry_rowid, f.form, f.rank, p.pronunciation
            FROM forms f
            LEFT JOIN pronunciations p ON p.form_rowid = f.rowid
            WHERE f.entry_rowid IN ({marks})
        """, entries).fetchall()
        lemma_folds = {(e, fold_lemma(form)) for e, form, rank, _ in rows if rank == 0}
        for entry_rowid, form, rank, pron in rows:
            if rank > 0 and (entry_rowid, fold_lemma(form)) not in lemma_folds:
                sigs[entry_rowid].add(('form', form))
            if pron:
                sigs[entry_rowid].add(('pron', pron))
        return {e: frozenset(s) for e, s in sigs.items()}

    def _merge_variant_senses(
        self, keep_entry: int, keep_sense: int,
        variants: list[tuple[int, int]],
    ) -> tuple[int, int]:
        """Merge variant entries' senses into one surviving sense.

        Args:
            keep_entry: Entry that receives the variants' wordforms.
            keep_sense: keep_entry's sense, which survives.
            variants: (sense rowid, entry rowid) pairs to merge and delete.

        Returns:
            Senses removed whose lemma was identical to keep_entry's, and
            those that were case or width variants of it.
        """
        identical_count = 0
        prov_senses_rowid = self._prov_table_rowid('senses')
        rows = self.cur.execute(
            'SELECT form, rank FROM forms WHERE entry_rowid = ?', (keep_entry,)
        ).fetchall()
        existing_forms = {form for form, _ in rows}
        lemmas = {form for form, rank in rows if rank == 0}
        next_rank = max(rank for _, rank in rows) + 1

        for sense_rowid, entry_rowid in variants:
            forms = self.cur.execute(
                'SELECT rowid, form, normalized_form, rank FROM forms '
                'WHERE entry_rowid = ? ORDER BY rank',
                (entry_rowid,),
            ).fetchall()
            identical_count += any(r == 0 and f in lemmas for _, f, _, r in forms)

            # Move wordforms from the non-canonical entry to keep_entry,
            # ranked after its own so that it keeps a single lemma
            for old_form_rowid, form, norm_form, _rank in forms:
                if form not in existing_forms:
                    self.cur.execute(
                        'INSERT INTO forms '
                        '(entry_rowid, form, normalized_form, rank) '
                        'VALUES (?, ?, ?, ?)',
                        (keep_entry, form, norm_form, next_rank),
                    )
                    next_rank += 1
                    new_form_rowid = self.cur.lastrowid
                    existing_forms.add(form)
                    self.cur.execute(
                        'INSERT INTO pronunciations (form_rowid, variety, pronunciation, audio)'
                        ' SELECT ?, variety, pronunciation, audio'
                        ' FROM pronunciations WHERE form_rowid = ?',
                        (new_form_rowid, old_form_rowid),
                    )

            # Merge provenance into the surviving sense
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

            # Redirect all references to the surviving sense
            for table, col in [
                ('sense_relations',       'source_rowid'),
                ('sense_relations',       'target_rowid'),
                ('example_annotations',   'sense_rowid'),
                ('definition_annotations','sense_rowid'),
                ('sense_examples',        'sense_rowid'),
            ]:
                self.cur.execute(
                    f'UPDATE {table} SET {col} = ? WHERE {col} = ?',
                    (keep_sense, sense_rowid),
                )

            self.cur.execute(
                'DELETE FROM senses WHERE rowid = ?', (sense_rowid,)
            )
            self.prov_cur.execute(
                'DELETE FROM provenance WHERE table_rowid = ? AND item_rowid = ?',
                (prov_senses_rowid, sense_rowid),
            )
        return identical_count, len(variants) - identical_count

    def _leave_out(self, table: str, where: str) -> int:
        """Delete the rows of a table that match, remembering their rowids
        in ``left_out``.

        Args:
            table: 'synsets', 'senses' or 'synset_relations'.
            where: The SQL condition for a row to go.

        Returns:
            The number of rows deleted.
        """
        gone = {rowid for (rowid,) in self.cur.execute(f'SELECT rowid FROM {table} WHERE {where}')}
        self.cur.execute(f'DELETE FROM {table} WHERE {where}')
        self.left_out[table] |= gone
        return len(gone)

    def cascade_delete(self) -> dict[str, int]:
        """Remove synsets with no definitions and cascade to dependent rows.

        Returns:
            The number of rows removed, by table.  The rowids of the
            synsets, senses and synset relations removed stay in
            ``left_out``, for write_wordnet_summaries().
        """
        counts: dict[str, int] = {}

        # Synsets with no definitions
        counts['synsets'] = self._leave_out(
            'synsets', 'rowid NOT IN (SELECT synset_rowid FROM definitions)')

        # Senses pointing to deleted synsets
        counts['senses'] = self._leave_out(
            'senses', 'synset_rowid NOT IN (SELECT rowid FROM synsets)')

        # Sense relations referencing deleted senses
        self.cur.execute("""
            DELETE FROM sense_relations
            WHERE source_rowid NOT IN (SELECT rowid FROM senses)
               OR target_rowid NOT IN (SELECT rowid FROM senses)
        """)
        counts['sense_relations'] = self.cur.rowcount

        # Synset relations referencing deleted synsets
        counts['synset_relations'] = self._leave_out(
            'synset_relations', 'source_rowid NOT IN (SELECT rowid FROM synsets) '
            'OR target_rowid NOT IN (SELECT rowid FROM synsets)')

        # Sense_examples and annotations referencing deleted senses
        self.cur.execute("""
            DELETE FROM sense_examples
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        self.cur.execute("""
            DELETE FROM example_annotations
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)
        self.cur.execute("""
            DELETE FROM definition_annotations
            WHERE sense_rowid NOT IN (SELECT rowid FROM senses)
        """)

        # Definitions referencing deleted synsets
        self.cur.execute("""
            DELETE FROM definitions
            WHERE synset_rowid NOT IN (SELECT rowid FROM synsets)
        """)
        counts['definitions'] = self.cur.rowcount

        # Examples with no remaining sense_examples
        self.cur.execute("""
            DELETE FROM examples
            WHERE rowid NOT IN (SELECT example_rowid FROM sense_examples)
        """)
        counts['examples'] = self.cur.rowcount

        # Clean orphaned example_annotations
        self.cur.execute("""
            DELETE FROM example_annotations
            WHERE example_rowid NOT IN (SELECT rowid FROM examples)
        """)
        return counts

    def remove_orphans(self) -> int:
        """Remove entries (and their forms/pronunciations) that have no remaining senses."""
        self.cur.execute("""
            DELETE FROM entries
            WHERE rowid NOT IN (SELECT DISTINCT entry_rowid FROM senses)
        """)
        n = self.cur.rowcount
        self.cur.execute("""
            DELETE FROM forms
            WHERE entry_rowid NOT IN (SELECT rowid FROM entries)
        """)
        self.cur.execute("""
            DELETE FROM pronunciations
            WHERE form_rowid NOT IN (SELECT rowid FROM forms)
        """)
        return n

    def compute_sense_indices(self) -> None:
        """Assign sense_index: position among senses sharing (language, lemma_lower, pos)."""
        self.cur.execute("""
            UPDATE senses SET sense_index = sub.idx FROM (
                SELECT s.rowid AS sid,
                       ROW_NUMBER() OVER (
                           PARTITION BY e.language_rowid, LOWER(f.form), syn.pos
                           ORDER BY s.rowid
                       ) AS idx
                FROM senses s
                JOIN entries e  ON s.entry_rowid  = e.rowid
                JOIN forms   f  ON f.entry_rowid  = e.rowid AND f.rank = 0
                JOIN synsets syn ON s.synset_rowid = syn.rowid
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
        from collections import deque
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

    def _track_hypernym(
        self, rowid: int, src: int, tgt: int, type_rowid: int, rel_type: str
    ) -> None:
        """Note a buffered hypernym row for the next cycle check."""
        self._hyp_type_names[type_rowid] = rel_type
        self._hyp_new.append((rowid, src, tgt, type_rowid))

    def check_and_remove_new_cycles(
        self, resource_code: str, first_new_rowid: int
    ) -> int:
        """Remove hypernym relations introduced by a file that create cycles.

        Identifies edges with rowid >= first_new_rowid that lie within a cyclic
        SCC, removes them and their auto-inverses, and logs a human-readable
        description suitable for filing upstream bug reports.

        The graph was acyclic before the file, so every new cycle contains one
        of its edges, and the SCC of that edge is reachable from the edge's
        source.  Tarjan therefore only starts from the new edges' sources,
        rather than covering the whole graph.

        Args:
            resource_code: Resource identifier for logging.
            first_new_rowid: Lowest synset_relation rowid assigned to this file.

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
        """Delete one cycle-closing hypernym row and its auto-inverse; log it.

        Args:
            resource_code: Resource identifier for logging.
            edge: (rowid, source, target, type_rowid) of the row to delete.
            chain: The existing path from target back to source.
        """
        edge_rowid, src, tgt, type_rowid = edge
        rel_type = self._hyp_type_names[type_rowid]
        src_ili = self._synset_rowid_to_ili.get(src, f'#{src}')
        tgt_ili = self._synset_rowid_to_ili.get(tgt, f'#{tgt}')
        chain_ilis = [self._synset_rowid_to_ili.get(n) or f'#{n}' for n in chain]
        logger.warning(
            'Cycle removed [%s]: %s %s %s (existing chain: %s → %s)',
            resource_code, src_ili, rel_type, tgt_ili,
            ' → '.join(chain_ilis), src_ili,
        )
        self._conflicts['cycles'].append({
            'xml_stem': resource_code,
            'src': src_ili,
            'rel': rel_type,
            'tgt': tgt_ili,
            'chain': chain_ilis,
        })
        self.cur.execute(
            'DELETE FROM synset_relations WHERE rowid = ?', (edge_rowid,)
        )
        self._synset_rel_keys.pop((src, tgt, type_rowid), None)
        self.n_synset_rels -= 1
        inv_name = INVERSE_CONCEPT_RELATIONS.get(rel_type)
        if not inv_name:
            return
        inv_key = (tgt, src, self._rel_type_rowid(inv_name))
        inv_rowid = self._hypo_rowids.pop(inv_key, None)
        if inv_rowid is not None:
            self.cur.execute(
                'DELETE FROM synset_relations WHERE rowid = ?', (inv_rowid,)
            )
            self.n_synset_rels -= self.cur.rowcount
        self._synset_rel_keys.pop(inv_key, None)

    def write_conflicts_json(self, path: Path) -> None:
        """Write all collected conflict records to a structured JSON file.

        Args:
            path: Destination path (e.g. ``bin/relation_conflicts.json``).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(self._conflicts, fh, indent=2, ensure_ascii=False)

    def detect_cycles(self) -> int:
        """Validate that no cycles remain in the IS-A hierarchy.

        Runs Tarjan's SCC on all hypernym edges; logs a WARNING per cyclic SCC.
        Returns the number of cyclic SCCs found. This should always be 0
        after check_and_remove_new_cycles() has run for every file: if the
        graph was acyclic before a file, any new cycle uses one of that
        file's rows, and all such rows are removed.
        """
        hypernym_types = {r[0] for r in self.cur.execute(
            "SELECT rowid FROM relation_types "
            "WHERE type IN ('hypernym', 'instance_hypernym')"
        ).fetchall()}
        if not hypernym_types:
            return 0

        ph = ','.join('?' * len(hypernym_types))
        edges = self.cur.execute(
            f"SELECT source_rowid, target_rowid FROM synset_relations "
            f"WHERE type_rowid IN ({ph})",
            list(hypernym_types),
        ).fetchall()

        children: dict[int, list[int]] = {}
        nodes: set[int] = set()
        for src, tgt in edges:
            children.setdefault(src, []).append(tgt)
            nodes.add(src)
            nodes.add(tgt)

        cyclic_sccs = self._tarjan_cyclic_sccs(nodes, children)
        for scc in cyclic_sccs:
            ili_map = dict(self.cur.execute(
                f"SELECT rowid, ili FROM synsets "
                f"WHERE rowid IN ({','.join('?' * len(scc))})",
                scc,
            ).fetchall())
            nodes_str = ', '.join(ili_map.get(n) or str(n) for n in scc)
            logger.warning('Cyclic SCC remaining after cleanup (%d nodes): %s',
                           len(scc), nodes_str)
        return len(cyclic_sccs)

    def insert_resources(self) -> None:
        """Write collected resource metadata and back-fill implicit resources."""
        known_lmf = {'id', 'version', 'label', 'language', 'url', 'citation',
                     'license', 'email', 'status', 'confidenceScore'}
        for attrib in self._resources.values():
            extra = {k: v for k, v in attrib.items() if k not in known_lmf}
            lang_code = attrib.get('language')
            score_raw = attrib.get('confidenceScore')
            self.cur.execute(
                'INSERT INTO resources '
                '(code, version, label, language_rowid, url, citation, '
                'licence, email, status, confidence_score, extra) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    attrib.get('id'),
                    attrib.get('version'),
                    attrib.get('label'),
                    self._lang_rowid(lang_code) if lang_code else None,
                    attrib.get('url'),
                    attrib.get('citation'),
                    attrib.get('license'),
                    attrib.get('email'),
                    attrib.get('status'),
                    float(score_raw) if score_raw else None,
                    json.dumps(extra) if extra else None,
                ),
            )

        # Back-fill resources that appear in provenance but have no LMF metadata
        self.prov_cur.execute('SELECT code FROM prov_resources')
        prov_codes = {r[0] for r in self.prov_cur.fetchall()}
        self.cur.execute('SELECT code FROM resources')
        existing = {r[0] for r in self.cur.fetchall()}
        for code in sorted(prov_codes - existing):
            meta = IMPLICIT_RESOURCES.get(code, {})
            lang = meta.get('language')
            self.cur.execute(
                'INSERT INTO resources '
                '(code, version, label, language_rowid, url, licence, citation) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (code, meta.get('version'), meta.get('label'),
                 self._lang_rowid(lang) if lang else None,
                 meta.get('url'), meta.get('licence'), meta.get('citation')),
            )
            print(f'  Added implicit resource: {code}')

        # Compute per-resource synset and sense coverage
        prov_senses_table = self._prov_table_rowid('senses')
        resource_senses: dict[str, list[int]] = {}
        for code, sense_rowid in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ?',
            (prov_senses_table,),
        ):
            resource_senses.setdefault(code, []).append(sense_rowid)

        if resource_senses:
            sense_to_synset = dict(self.cur.execute(
                'SELECT rowid, synset_rowid FROM senses'
            ).fetchall())
            for code, sense_rowids in resource_senses.items():
                synsets = len({
                    sense_to_synset[r] for r in sense_rowids if r in sense_to_synset
                })
                self.cur.execute(
                    'UPDATE resources SET synset_count = ?, sense_count = ? '
                    'WHERE code = ?',
                    (synsets, len(sense_rowids), code),
                )
        for code, synset_rowids in self._concept_lexicon_synsets(resource_senses).items():
            self.cur.execute(
                'UPDATE resources SET synset_count = ?, sense_count = 0 WHERE code = ?',
                (len(synset_rowids), code),
            )

        # Insert or update CILI resource with synset_count = all ILI-mapped concepts.
        # CILI may already appear in self._resources (from the XML header), so use
        # DELETE + INSERT to ensure the canonical metadata from CILI_RESOURCE wins.
        cili_synset_count = self.cur.execute(
            'SELECT COUNT(*) FROM synsets WHERE ili IS NOT NULL'
        ).fetchone()[0]
        self.cur.execute('DELETE FROM resources WHERE code = ?', (CILI_RESOURCE['code'],))
        self.cur.execute(
            'INSERT INTO resources '
            '(code, version, label, url, licence, citation, synset_count) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (CILI_RESOURCE['code'], CILI_RESOURCE['version'], CILI_RESOURCE['label'],
             CILI_RESOURCE['url'], CILI_RESOURCE['licence'], CILI_RESOURCE['citation'],
             cili_synset_count),
        )

    def load_core_synsets(self, tab_path: Path | None = None) -> int:
        """Populate core_synsets from a tab file of ILI codes (one per line).

        Args:
            tab_path: Path to the ILI tab file. Defaults to
                      ``cygnet_build/data/wn-core-ili.tab`` relative to this file.

        Returns:
            Number of core synsets inserted.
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
            'SELECT rowid FROM synsets WHERE ili IN (%s)' % ','.join('?' * len(ilis)),
            list(ilis),
        ).fetchall()
        self.cur.executemany(
            'INSERT INTO core_synsets (synset_rowid) VALUES (?)',
            rows,
        )
        return len(rows)

    def load_arasaac(self, mapping_path: Path) -> int:
        """Populate the arasaac table: the pictogram of each synset whose
        ILI has one.

        This must run before write_concept_details(), which copies the
        pictogram ids into the concept files the web UI reads.

        Args:
            mapping_path: data/araasac-ili.json, {ILI: {lemma: [ARASAAC
                pictogram ids]}}; the first id of an ILI is used.

        Returns:
            The number of synsets given a pictogram; 0 if the file is missing.
        """
        if not mapping_path.exists():
            logger.warning('ARASAAC mapping not found: %s', mapping_path)
            return 0
        with open(mapping_path, encoding='utf-8') as f:
            raw = json.load(f)
        first_id = {ili: next((ids[0] for ids in by_lemma.values() if ids), None)
                    for ili, by_lemma in raw.items()}
        rows = [(rowid, first_id[ili]) for rowid, ili in self.cur.execute(
                    'SELECT rowid, ili FROM synsets WHERE ili IS NOT NULL')
                if first_id.get(ili) is not None]
        self.cur.execute('DELETE FROM arasaac')
        self.cur.executemany('INSERT INTO arasaac (synset_rowid, arasaac_id) VALUES (?, ?)', rows)
        return len(rows)

    def _concept_lexicon_synsets(self, with_senses: Collection[str]) -> dict[str, set[int]]:
        """The concepts of the concepts lexicons: those of language "mul",
        which state concepts for their member lexicons and have no senses
        of their own, so nothing counted through senses finds them.

        Args:
            with_senses: Codes of the resources that have senses.

        Returns:
            {resource code: rowids of the synsets in the build that the
            lexicon has a synset for}, for each "mul" resource without
            senses.
        """
        codes = {code for (code,) in self.cur.execute(
            'SELECT r.code FROM resources r JOIN languages l ON l.rowid = r.language_rowid '
            "WHERE l.code = 'mul'")} - set(with_senses)
        if not codes:
            return {}
        self._flush_prov()
        kept = {rowid for (rowid,) in self.cur.execute('SELECT rowid FROM synsets')}
        found: dict[str, set[int]] = {code: set() for code in codes}
        for code, synset in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'JOIN prov_tables pt ON pt.rowid = p.table_rowid '
            "WHERE pt.name IN ('synsets', ?)", (SYNSET_IDS,),
        ):
            if code in found and synset in kept:
                found[code].add(synset)
        return found

    def _left_out_by_resource(self) -> dict[str, dict[str, int]]:
        """What each wordnet lost when cascade_delete() removed the concepts
        that have no definition.

        Returns:
            {resource code: {'synsets': its synsets that were removed,
            'ofSynsets': all its synsets, 'relations': the synset relations
            it states that were removed with them}}, for the wordnets that
            lost a synset.
        """
        if not self.left_out['synsets']:
            return {}
        self._flush_prov()
        lost: dict[str, dict[str, int]] = {}
        gone = self.left_out['synsets']
        for code, synset in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'JOIN prov_tables pt ON pt.rowid = p.table_rowid '
            "WHERE pt.name IN ('synsets', ?)", (SYNSET_IDS,),
        ):
            counts = lost.setdefault(code, {'synsets': 0, 'ofSynsets': 0, 'relations': 0})
            counts['ofSynsets'] += 1
            counts['synsets'] += synset in gone
        lost = {code: counts for code, counts in lost.items() if counts['synsets']}
        gone = self.left_out['synset_relations']
        for code, relation in self.prov_cur.execute(
            'SELECT pr.code, p.item_rowid FROM provenance p '
            'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
            'WHERE p.table_rowid = ?', (self._prov_table_rowid('synset_relations'),),
        ):
            if code in lost and relation in gone:
                lost[code]['relations'] += 1
        return lost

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
            'SELECT COUNT(*) FROM core_synsets'
        ).fetchone()[0] > 0
        core_ex_join = (
            'LEFT JOIN core_synsets cs ON cs.synset_rowid = syn.rowid' if has_core else ''
        )
        core_ex_order = '(cs.synset_rowid IS NULL),' if has_core else ''
        core_rel_join = (
            'LEFT JOIN core_synsets cs ON cs.synset_rowid = sr.source_rowid' if has_core else ''
        )
        core_rel_order = '(cs.synset_rowid IS NULL),' if has_core else ''

        senses_table = self._prov_table_rowid('senses')
        defs_table = self._prov_table_rowid('definitions')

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
        self.cur.execute('CREATE TEMP TABLE _sum_synsets (id INTEGER PRIMARY KEY)')
        concept_lexicons = self._concept_lexicon_synsets(resource_senses)
        resource_senses.update((code, set()) for code in concept_lexicons)
        n_written = 0

        for code, sense_rowids in resource_senses.items():
            self.cur.execute('DELETE FROM _sum_senses')
            self.cur.execute('DELETE FROM _sum_synsets')
            self.cur.executemany(
                'INSERT OR IGNORE INTO _sum_senses VALUES (?)',
                [(r,) for r in sense_rowids],
            )
            if code in concept_lexicons:
                self.cur.executemany(
                    'INSERT OR IGNORE INTO _sum_synsets VALUES (?)',
                    [(r,) for r in concept_lexicons[code]],
                )
            else:
                self.cur.execute(
                    'INSERT OR IGNORE INTO _sum_synsets '
                    'SELECT DISTINCT s.synset_rowid FROM senses s '
                    'WHERE s.rowid IN (SELECT id FROM _sum_senses)')

            pos_rows = self.cur.execute("""
                WITH src AS (
                    SELECT id AS synset_rowid FROM _sum_synsets
                )
                SELECT syn.pos, COUNT(*) AS cnt,
                       SUM(CASE WHEN syn.ili IS NOT NULL THEN 1 ELSE 0 END) AS with_ili
                FROM src JOIN synsets syn ON syn.rowid = src.synset_rowid
                GROUP BY syn.pos ORDER BY cnt DESC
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
                    SELECT s.rowid, s.synset_rowid, s.sense_index, s.entry_rowid
                    FROM senses s WHERE s.rowid IN (SELECT id FROM _sum_senses)
                ),
                ranked AS (
                    SELECT syn.pos, f.form, syn.rowid AS synset_rowid,
                           ROW_NUMBER() OVER (
                               PARTITION BY syn.pos
                               ORDER BY {core_ex_order}
                                        (CASE WHEN UNICODE(SUBSTR(f.form,1,1)) BETWEEN 97 AND 122
                                                   OR UNICODE(SUBSTR(f.form,1,1)) >= 128 THEN 0 ELSE 1 END),
                                        ss.sense_index, f.form
                           ) AS rn
                    FROM src_senses ss
                    JOIN synsets syn ON syn.rowid = ss.synset_rowid
                    JOIN entries e ON e.rowid = ss.entry_rowid
                    JOIN forms f ON f.entry_rowid = e.rowid AND f.rank = 0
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
                    SELECT id AS synset_rowid FROM _sum_synsets
                ),
                rels AS (
                    SELECT rt.type, sr.source_rowid, sr.target_rowid,
                           COUNT(*) OVER (PARTITION BY rt.type) AS cnt,
                           ROW_NUMBER() OVER (
                               PARTITION BY rt.type
                               ORDER BY {core_rel_order}
                                        (CASE WHEN NOT EXISTS(
                                            SELECT 1 FROM senses s2
                                            JOIN entries e2 ON e2.rowid = s2.entry_rowid
                                            JOIN languages l2 ON l2.rowid = e2.language_rowid
                                            WHERE s2.synset_rowid = sr.target_rowid AND l2.code = ?
                                        ) THEN 1 ELSE 0 END),
                                        sr.rowid
                           ) AS rn
                    FROM synset_relations sr
                    JOIN src ON src.synset_rowid = sr.source_rowid
                    JOIN relation_types rt ON rt.rowid = sr.type_rowid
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
                    FROM sense_relations sr
                    JOIN _sum_senses ws ON ws.id = sr.source_rowid
                    JOIN relation_types rt ON rt.rowid = sr.type_rowid
                )
                SELECT r.type, r.cnt, r.source_rowid, r.target_rowid,
                       (SELECT f.form FROM forms f WHERE f.entry_rowid =
                           (SELECT entry_rowid FROM senses WHERE rowid = r.source_rowid) AND f.rank = 0 LIMIT 1) AS src_form,
                       (SELECT f.form FROM forms f WHERE f.entry_rowid =
                           (SELECT entry_rowid FROM senses WHERE rowid = r.target_rowid) AND f.rank = 0 LIMIT 1) AS tgt_form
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
        self.cur.execute('DROP TABLE _sum_synsets')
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
            SELECT f.normalized_form, s.rowid, syn.rowid, l.code, syn.pos,
                   s.sense_index, f.form, f.rank
            FROM forms f
            JOIN entries e ON f.entry_rowid = e.rowid
            JOIN senses s ON s.entry_rowid = e.rowid
            JOIN synsets syn ON s.synset_rowid = syn.rowid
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
            'SELECT entry_rowid, rowid, form, rank FROM forms ORDER BY entry_rowid, rank'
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
            'SELECT form_rowid, variety, pronunciation, audio FROM pronunciations ORDER BY rowid'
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
            SELECT s.rowid, s.entry_rowid, s.synset_rowid, s.sense_index, e.language_rowid
            FROM senses s JOIN entries e ON s.entry_rowid = e.rowid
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
            FROM sense_relations sr JOIN relation_types rt ON sr.type_rowid = rt.rowid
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
            FROM synset_relations sr JOIN relation_types rt ON sr.type_rowid = rt.rowid
        """):
            entry = {'type': rel_type, 'to': target_rowid, 'rid': rid}
            if subtype:
                entry['subtype'] = subtype
            if subtype_label:
                entry['subtypeLabel'] = subtype_label
            concept_rels.setdefault(source_rowid, []).append(entry)

        defs_by_synset: dict[int, list[tuple]] = {}
        for def_rowid, synset_rowid, definition, def_lang_rowid, translated_from in self.cur.execute(
            'SELECT rowid, synset_rowid, definition, language_rowid, translated_from_rowid '
            'FROM definitions ORDER BY language_rowid'
        ):
            defs_by_synset.setdefault(synset_rowid, []).append(
                (def_rowid, definition, def_lang_rowid, translated_from)
            )

        def_anns_by_def: dict[int, list[dict]] = {}
        for definition_rowid, start_offset, end_offset, ann_sense in self.cur.execute(
            'SELECT definition_rowid, start_offset, end_offset, sense_rowid '
            'FROM definition_annotations'
        ):
            def_anns_by_def.setdefault(definition_rowid, []).append(
                {'so': start_offset, 'eo': end_offset, 's': ann_sense}
            )

        arasaac_by_synset: dict[int, list[int]] = {}
        for synset_rowid, arasaac_id in self.cur.execute(
            'SELECT synset_rowid, arasaac_id FROM arasaac'
        ):
            arasaac_by_synset.setdefault(synset_rowid, []).append(arasaac_id)

        core_synsets = {
            r[0] for r in self.cur.execute('SELECT synset_rowid FROM core_synsets')
        }

        writer = PackWriter(Path(data_dir), 'concepts', version, layout or PackLayout())
        for synset_rowid, oc, ili in self.cur.execute(
                'SELECT rowid, pos, ili FROM synsets ORDER BY rowid'):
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
            SELECT s.synset_rowid, e.language_rowid, f.form
            FROM senses s
            JOIN entries e ON s.entry_rowid = e.rowid
            JOIN forms f ON f.entry_rowid = e.rowid AND f.rank = 0
            ORDER BY s.synset_rowid, s.sense_index, s.rowid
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
            'SELECT rowid, synset_rowid FROM senses ORDER BY rowid'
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
        ids = [rowid for (rowid,) in self.cur.execute('SELECT rowid FROM synsets ORDER BY rowid')]
        index = {rowid: n for n, rowid in enumerate(ids)}
        types: list[str] = []
        type_index: dict[str, int] = {}
        neighbours: list[dict[int, int]] = [{} for _ in ids]
        for source, target, name in self.cur.execute("""
            SELECT sr.source_rowid, sr.target_rowid, rt.type
            FROM synset_relations sr
            JOIN relation_types rt ON sr.type_rowid = rt.rowid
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
            FROM forms f
            JOIN entries e ON f.entry_rowid = e.rowid
            JOIN senses s ON s.entry_rowid = e.rowid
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
            SELECT synset_rowid, language_rowid, definition
            FROM definitions
            WHERE definition IS NOT NULL AND definition != ''
            ORDER BY synset_rowid, rowid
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
        of = {table: self._item_sources(table, names) for table in SOURCE_TABLES}
        targets = ('SELECT DISTINCT source_rowid, target_rowid FROM synset_relations '
                   'ORDER BY source_rowid, target_rowid')
        sense_targets = ('SELECT DISTINCT s.synset_rowid, sr.target_rowid '
                         'FROM sense_relations sr JOIN senses s ON s.rowid = sr.source_rowid '
                         'ORDER BY s.synset_rowid, sr.target_rowid')
        parts = [
            ('n', 'senses', 'SELECT synset_rowid, rowid FROM senses ORDER BY synset_rowid, rowid'),
            ('d', 'definitions', 'SELECT synset_rowid, rowid FROM definitions ORDER BY synset_rowid, rowid'),
            ('r', 'synsets', targets),
            ('t', 'senses', sense_targets),
        ]
        runs = [(key, of[table], _Runs(self.conn.cursor().execute(query)))
                for key, table, query in parts]
        writer = PackWriter(Path(data_dir), 'sources', version, layout)
        for (synset,) in self.conn.cursor().execute('SELECT rowid FROM synsets ORDER BY rowid'):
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
        existing = {rowid for (rowid,) in self.cur.execute('SELECT rowid FROM synsets')}
        codes = dict(self.prov_cur.execute('SELECT rowid, code FROM prov_resources').fetchall())
        names: dict[str, int] = {}
        rows: list[tuple[str, bool, int, int]] = []  # key, whole, wordnet, concept
        for original_id, resource, synset in self.prov_cur.execute("""
            SELECT p.original_id, p.resource_rowid, p.item_rowid
            FROM provenance p JOIN prov_tables t ON t.rowid = p.table_rowid
            WHERE t.name IN ('synsets', ?) AND p.original_id IS NOT NULL AND p.original_id != ''
            ORDER BY p.rowid
        """, (SYNSET_IDS,)):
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
            'SELECT ili, rowid FROM synsets WHERE ili IS NOT NULL'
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

        cols = {row[1] for row in self.cur.execute('PRAGMA table_info(resources)')}
        coverage = (
            ', r.synset_count, r.sense_count'
            if 'synset_count' in cols else
            ', NULL AS synset_count, NULL AS sense_count'
        )
        resources = [
            dict(zip((
                'code', 'version', 'label', 'language', 'url', 'citation',
                'licence', 'email', 'status', 'confidence_score', 'extra',
                'synset_count', 'sense_count',
            ), row))
            for row in self.cur.execute(f"""
                SELECT r.code, r.version, r.label, l.code AS language,
                       r.url, r.citation, r.licence, r.email, r.status,
                       r.confidence_score, r.extra{coverage}
                FROM resources r
                LEFT JOIN languages l ON r.language_rowid = l.rowid
                ORDER BY r.label
            """)
        ]

        def count(sql: str) -> int:
            return self.cur.execute(sql).fetchone()[0]

        stats = {
            'synsets': count('SELECT COUNT(*) FROM synsets'),
            'entries': count('SELECT COUNT(*) FROM entries'),
            'senses': count('SELECT COUNT(*) FROM senses'),
            'languages': count('SELECT COUNT(DISTINCT language_rowid) FROM entries'),
            'wordnets': count(
                # 'mtg' is the synthetic machine-translated-glosses pseudo-resource
                # 04_translate.py writes (see cygnet_build/steps/04_translate.py)
                # -- not a contributed wordnet in its own right, so it's excluded
                # alongside the 'cili'/'pwn' bookkeeping resources.
                "SELECT COUNT(*) FROM resources WHERE code NOT IN ('cili', 'pwn', 'mtg')"
            ),
        }

        has_core_table = count(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='core_synsets'"
        ) > 0
        has_translated_from = any(
            row[1] == 'translated_from_rowid'
            for row in self.cur.execute('PRAGMA table_info(definitions)')
        )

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
        # idx_forms_lower only speeds up merge_case_variants()/compute_sense_indices()
        # during the build itself -- the shipped web UI never queries LOWER(form)
        # (it uses the normalized_form column instead), so keeping this index in
        # the exported database just costs ~87MB for every visitor to download.
        print('Dropping build-only indexes...')
        self.cur.execute('DROP INDEX IF EXISTS idx_forms_lower')

        self.cur.execute('DELETE FROM build_info')
        self.cur.execute('INSERT INTO build_info (version) VALUES (?)', (version,))
        self.prov_cur.execute('DELETE FROM build_info')
        self.prov_cur.execute('INSERT INTO build_info (version) VALUES (?)', (version,))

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


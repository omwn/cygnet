"""Clean one source wordnet into a ``.cyg`` file, and (with ``build.sh
--with-lmf``) into the best WN-LMF 1.4 file we can make of it.

Step 1 of the pipeline (docs/history/2026-11-lmf-migration.md, "Replace
the Cygnet XML schema with GWA WN-LMF").  The cleaner edits the source
rather than rebuilding it: anything it has no opinion on (``status``,
``confidenceScore``, ``dc:*``, ``Tag``,
``Count``, ``SyntacticBehaviour``, existing notes ...) passes through.  It
makes two streaming passes so that a 100 MB source never becomes a 2 GB
tree: pass A (:meth:`LmfCleaner._index`) reads everything a decision needs
and decides, pass B (:meth:`LmfCleaner._write`) re-streams the file and
writes each element out, edited or dropped as decided.  Between them the
examples are linked to senses with :class:`cygnet_build.linker.ExampleLinker`.

The passes, in order of importance (later ones see clean input):

1. metadata (language fix or override, made canonical as in the .cyg
   file; the clean licence URL in ``license``, with its name in
   ``dc:rights`` where the URL replaces the source's value; known licence
   errors; the exact header ``wn`` requires, and with it the ``dc``
   namespace of WN-LMF 1.4 in place of an older one and ``ref`` on a
   ``Requires`` that names its lexicon by ``id``, as WN-LMF 1.1 to 1.3 do);
2. text normalisation (NFC, whitespace, double-encoded HTML entities,
   blank Definitions and Examples);
3. structure (a synset or entry with no partOfSpeech, or ``u``, gets one
   inferred from its concept's class, decided as for the .cyg file below;
   one that has a partOfSpeech keeps it, ``s`` included; a synset with no
   class is left out with its senses; entries without a lemma, senses
   whose synset is missing; explicit, canonical Definition language:
   the source's own label, else the wordnets.toml ``gloss_language``, or,
   when that is ``"labelled"``, an error);
4. dedup and trimming (entries with the same forms merged, duplicate
   senses collapsed, low-confidence elements dropped, repeated or unknown
   ILIs cleared, a mul member's ILIs filled in from its concepts lexicon;
   a synset's ``members``, sense ids or entry ids, keep their order and
   lose the ones that are gone, and the attribute goes with the last);
5. relations (direction swaps, forward direction only, symmetric once,
   duplicates, self-loops and dangling targets removed; the source's own
   relation types, none renamed or dropped);
6. example linking (a synset-level Example moves under the Sense whose
   word it contains, the word's span in ``note="offsets=start,end"``; in
   the .cyg file an example is a sentence whose tokens are the senses it
   illustrates, and one in which no sense's word is found is discarded);
7. version and write (``.cyg-lmf`` appended to the version of a changed file,
   a pass-through copied as-is);
8. check (the file as written is validated against the WN-LMF 1.4 DTD,
   cygnet_build.lmf.dtd_errors(); the result goes in the log as ``dtd``.
   A file that is not valid is still written: what is left is a fault of
   the source that no pass repairs, such as an id that is not an XML name).

The WN-LMF file is written only with ``build.sh --with-lmf``.  The
hyponymy the merge removes (between concepts of two classes, closing a
cycle, or the reverse of an earlier file's) is removed from it by Step 6
(cygnet_build.lmf_fix), as it is known only after the merge.  The classes
the merge gives concepts are not carried back: the WN-LMF file keeps the
source's partOfSpeech letters wherever it has them.

Then, given an output directory for it, the ``.cyg`` writer (pass C,
:meth:`LmfCleaner._write_cyg`) streams the source a third time and writes
the same cleaned content as a ``.cyg`` file (docs/CYG_FORMAT.md), the
source of truth of the build:

* each concept gets a class: CILI's for an ILI-linked concept, else the
  synset's part of speech, else the majority of its lemmas', else that of
  its hyponymy neighbours in the file (its hypernyms' if they agree, else
  its hyponyms'); a concept still without one is left out with its senses,
  and counted in the log;
* relations are mapped to the most specific Table 5 type through the
  relation registry (cygnet_build/relations.toml), turned round where the
  source's name reads the other way, symmetric ones written once; types
  outside Table 5 are dropped and counted per type;
* language codes are made canonical (cygnet_build/languages.py; a file
  whose code cannot be is an error), the licence becomes a clean name and
  URL (cygnet_build/licences.py), and the version is the source's own.
"""

from __future__ import annotations

import argparse
import copy
import functools
import html
import json
import logging
import shutil
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from cygnet_build.cili import CiliIndex
from cygnet_build.linker import EXAMPLE_BATCH_SIZE, ExampleLinker
from cygnet_build.lmf import (
    CONCEPT_FORWARD_OF_INVERSE,
    CONCEPT_REVERSE_RELATIONS,
    DC_NS,
    DOCTYPE,
    LEXICON_TAGS,
    SENSE_FORWARD_OF_INVERSE,
    SENSE_REVERSE_RELATIONS,
    XML_DECL,
    below_confidence_threshold,
    collapse_whitespace,
    dtd_errors,
    entry_written_forms,
    format_offsets,
    is_forward_relation,
    iter_lmf,
    note_offsets,
    parse_note,
    pos_label,
    relation_element,
    serialise,
    set_note_key,
    shorten_uri,
    start_tag,
)
from cygnet_build.multilex import (
    DC_NAMESPACES,
    SharedConcepts,
    dc_attr,
    dc_identifier,
    fix_language,
    open_xml,
)
from cygnet_build.format.cyg import (
    CLASS_OF_POS,
    lmf_pos,
    Concept,
    CygWriter,
    Gloss,
    Header,
    Lexeme,
    Provenance,
    Pronunciation,
    Relation,
    Sense,
    Wordform,
    examples_of,
    span_error,
)
from cygnet_build.languages import LanguageCodeError, normalise_language
from cygnet_build.licences import UnknownLicence, normalise_licence
from cygnet_build.multilex import encode_for_xml_id, is_junk_ili
from cygnet_build.presynth import log_path
from cygnet_build.relations import derivation_subtype, registry
from cygnet_build.wordnets import LABELLED

logger = logging.getLogger(__name__)

# Appended to Lexicon@version when the cleaner changed the file, so a
# cleaned WN-LMF file is never taken for the source (or for its .cyg file,
# whose version is the source's own).
CHANGED_SUFFIX = '.cyg-lmf'
# Version suffixes earlier cleaners wrote, taken off a version read back.
_OLD_SUFFIXES = (CHANGED_SUFFIX, '.\U0001f9a2')
# CILI's part-of-speech labels -> class.
_CLASS_OF_CILI = {'NOUN': 'noun', 'VERB': 'verb', 'ADJ': 'adj', 'ADV': 'adv'}
LEXICON_NOTE = ('cleaned by Cygnet; inverse relations omitted; '
                'changes listed in {stem}_log.json')
FORMAT = 'wn-lmf-1.4'
# Known errors in source headers, by lexicon id.  Remove an entry once the
# source is fixed upstream.
METADATA_FIXES: dict[str, dict[str, str]] = {
    # Confirmed with the authors: CC BY-SA 4.0.
    'wordnet_lv': {'license': 'https://creativecommons.org/licenses/by-sa/4.0/'},
}
# How many of the DTD's messages about a cleaned file its log keeps
# (log['dtd']['first']; 'errors' counts all that were reported).
DTD_ERRORS_LOGGED = 10
# DC attributes the cleaner carries over when it moves a relation.
_REL_KEEP = {'relType', 'target'}


def _required(requires: etree._Element) -> str | None:
    """The id of the lexicon a ``Requires`` names: ``ref`` in WN-LMF 1.4,
    ``id`` in 1.1 to 1.3."""
    return requires.get('ref') or requires.get('id')


def normalise_text(text: str | None) -> str:
    """A text as the cleaned file stores it: NFC, single spaces, no
    double-encoded HTML entities.

    Args:
        text: The source text (None for an empty element).

    Returns:
        The normalised text ('' for nothing).
    """
    if not text:
        return ''
    return collapse_whitespace(html.unescape(unicodedata.normalize('NFC', text)))


@functools.cache
def lmf_language(code: str | None) -> str | None:
    """A language code as the cleaned WN-LMF file writes it: the known
    fixes, then the canonical form the .cyg file has
    (cygnet_build.languages); a code that cannot be made valid is written
    as the known fixes leave it."""
    fixed = fix_language(code)
    if not fixed:
        return fixed
    try:
        return normalise_language(fixed)
    except LanguageCodeError:
        return fixed


@dataclass
class CleanOptions:
    """How one source is cleaned beyond the defaults.

    Attributes:
        language: Language code to write instead of the source's (a member
            of a mul release takes the code the build uses for its language).
        gloss_language: The language of the source's Definitions that give
            none (wordnets.toml); LABELLED if every Definition must give
            its own (one that does not is an error); None for their
            lexicon's.
        shared: The concepts of a mul release, for its concepts lexicon or a
            member.
        requires: (id, version) of the concepts lexicon a member depends on,
            written as a ``Requires`` element.
        direction_swaps: Relation types whose source and target this
            lexicon has systematically reversed.
        swap_stats: The measurements behind *direction_swaps*, for the log.
        truncated_suffixes: Endings of glosses the source cut short
            (wordnets.toml); such glosses are marked truncated in the .cyg.
        drop_relations: Relation types of the source, as it writes them
            (relType, or dc:type for "other"), that are left out
            (wordnets.toml): the source uses them for something else than
            the relation of that name means.
        built_by: What to name as the writer of the .cyg file.
    """

    language: str | None = None
    gloss_language: str | None = None
    shared: SharedConcepts | None = None
    requires: tuple[str, str] | None = None
    direction_swaps: frozenset[str] = frozenset()
    swap_stats: dict[str, dict] = field(default_factory=dict)
    truncated_suffixes: tuple[str, ...] = ()
    drop_relations: frozenset[str] = frozenset()
    built_by: str | None = None


def source_version(version: str | None) -> str:
    """A Lexicon version without the suffix an earlier cleaning appended."""
    version = version or ''
    for suffix in _OLD_SUFFIXES:
        version = version.removesuffix(suffix)
    return version


@dataclass(slots=True)
class _Synset:
    id: str
    ili: str                # as it will be written (decided in pass 4)
    pos: str                # partOfSpeech code as it will be written
    kept: bool
    identifier: str | None
    language: str           # the lexicon's (definitions without one: gloss_language, else this)
    lexicon: str            # the id of the lexicon it is in
    source_pos: str = ''    # partOfSpeech as the source wrote it
    senses: list[str] = field(default_factory=list)   # surviving sense ids


@dataclass(slots=True)
class _Entry:
    id: str
    forms: list[str]        # normalised; lemma first, the rest sorted
    pos: str                # POS code as written in the cleaned file
    survivor: str | None    # this id, the entry it merges into, or None if dropped
    lexicon: str = ''       # the id of the lexicon it is in
    source_pos: str = ''    # partOfSpeech as the source wrote it
    senses: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Sense:
    id: str
    entry: str
    synset: str
    survivor: str | None    # this id, the sense it collapses into, or None
    lexicon: str            # the id of the lexicon it is in
    lexicalised: bool = True


@dataclass(slots=True)
class _Relation:
    rel_type: str           # relType as written
    dc_type: str | None
    target: str
    attrs: dict[str, str] | None   # attributes beyond relType and target, if any
    kept: bool              # above the confidence threshold


@dataclass(slots=True)
class CleanResult:
    """What cleaning one source produced."""

    output: Path
    log: Path
    changed: bool
    cyg: Path | None = None
    languages: tuple[str, ...] = ()   # every language code the .cyg carries
    # what the DTD has against the WN-LMF file (cygnet_build.lmf.dtd_errors());
    # None when no WN-LMF file was written
    dtd_errors: tuple[str, ...] | None = None


class LmfCleaner:
    """Cleans one WN-LMF source file; see the module docstring."""

    def __init__(self, source: Path, cili: CiliIndex,
                 options: CleanOptions | None = None) -> None:
        """Set up a cleaner.

        Args:
            source: The source file (.xml, .xml.gz or .xml.xz).
            cili: The ILIs that exist, with their parts of speech.
            options: Per-source options.
        """
        self.source = Path(source)
        self.cili = cili
        self.options = options or CleanOptions()
        self.log: dict = self._new_log()
        self.changes: dict[str, int] = defaultdict(int)
        # Pass A results
        self.lexicons: list[dict] = []          # one dict of header facts per Lexicon
        # lexicon id -> what its source has and what of that is left out
        # (see _new_left_out()); _lost is the record of the lexicon being read
        self.left_out: dict[str, dict] = {}
        self._lost: dict = self._new_left_out()
        self.synsets: dict[str, _Synset] = {}
        self.entries: dict[str, _Entry] = {}
        self.senses: dict[str, _Sense] = {}
        self.synset_rels: dict[str, list[_Relation]] = defaultdict(list)
        self.sense_rels: dict[str, list[_Relation]] = defaultdict(list)
        self.final_synset_rels: dict[str, dict[tuple, tuple]] = {}
        self.final_sense_rels: dict[str, dict[tuple, tuple]] = {}
        self._entry_survivors: dict[tuple, str] = {}
        self.absorbed_entries: dict[str, list[str]] = defaultdict(list)
        self.collapsed_senses: dict[str, list[str]] = defaultdict(list)
        # Children stashed from absorbed duplicates, for the survivor
        self.extra_senses: dict[str, list[etree._Element]] = defaultdict(list)
        self.extra_sense_children: dict[str, list[tuple[str, etree._Element]]] = defaultdict(list)
        self.extra_form_children: dict[tuple[str, str], list[etree._Element]] = defaultdict(list)
        self.extra_scripts: dict[tuple[str, str], str] = {}
        # Examples: (owner id, index) -> normalised text, and linking results
        self.synset_examples: list[tuple[str, int, str]] = []
        self.sense_examples: list[tuple[str, int, str]] = []
        self.moved_examples: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
        self.moved_from_synset: set[tuple[str, int]] = set()
        self.sense_offsets: dict[tuple[str, int], tuple[int, int]] = {}
        # offsets the source (or an earlier cleaning) already wrote
        self.given_offsets: dict[tuple[str, int], str] = {}
        self.dc_ns = DC_NS
        self.header_ok = False
        # How each concept's class was decided (_decide_classes()), and the
        # class of each kept synset that has one
        self.class_from: dict[str, int] = {'cili': 0, 'synset': 0, 'lemmas': 0, 'neighbours': 0}
        self.classes: dict[str, str] = {}

    # ------------------------------------------------------------------ log

    @staticmethod
    def _new_log() -> dict:
        return {
            'format': FORMAT,
            'unchanged': False,
            'invalid_pos_values': {},
            'synset_concept_pos_mismatches': {'total_count': 0, 'by_pos_pair': {}},
            'lexeme_concept_pos_mismatches': {'total_count': 0, 'by_pos_pair': {}},
            'lexeme_merging': {'total_merges': 0},
            'relation_processing': {
                'unknown_relation_types': {'sense_relations': {'count': 0},
                                           'concept_relations': {'count': 0}},
                'duplicates_removed': {'sense_relations': {'count': 0},
                                       'concept_relations': {'count': 0}},
                'self_loops_removed': {'sense_relations': {'count': 0},
                                       'concept_relations': {'count': 0}},
                'dangling_removed': {'sense_relations': {'count': 0},
                                     'concept_relations': {'count': 0}},
                'inverse_direction_turned': {'sense_relations': {'count': 0},
                                             'concept_relations': {'count': 0}},
                'direction_swapped': {'sense_relations': {'count': 0},
                                      'concept_relations': {'count': 0}},
                # wordnets.toml drop_relations: by kind, then by type
                'dropped_by_config': {'sense_relations': {'count': 0, 'by_type': {}},
                                      'concept_relations': {'count': 0, 'by_type': {}}},
            },
            'missing_cili_concepts': {'count': 0},
            # ili values that are not an ILI, '' or 'in' (cleared): count,
            # and up to 100 of them by synset id
            'junk_ili': {'count': 0, 'synsets': {}},
            'repeated_ili': {'count': 0, 'synsets': {}},
            'missing_lemmas': {'count': 0},
            'entries_without_senses': 0,
            'low_confidence_skipped': {'synsets': 0, 'senses': 0, 'definitions': 0,
                                       'relations': 0},
            'shared_concept_not_found': {'count': 0},
            'sense_missing_synset': {'count': 0},
            'synset_not_found': {'count': 0},
            'duplicate_senses': {'count': 0},
            'blank_removed': {'definitions': 0, 'examples': 0},
            'text_normalised': {'forms': 0, 'definitions': 0, 'examples': 0,
                                'pronunciations': 0},
            'metadata_changes': {},
            'statistics': {
                'concepts': {'newly_created': 0, 'from_cili': 0, 'total': 0},
                'lexemes': {'created': 0},
                'senses': {'created': 0},
                'glosses': {'created': 0},
                'relations': {'sense_relations_created': 0,
                              'concept_relations_created': 0},
                'examples': {'total_found': 0, 'processed': 0, 'skipped': 0,
                             'success_rate_pct': 0.0, 'failed_matches': [],
                             'moved_to_sense': 0, 'left_on_synset': 0,
                             'model': None},
                'html_entity_fixes': {'count': 0},
                'direction_swaps': {},
            },
        }

    @staticmethod
    def _new_left_out() -> dict:
        """One lexicon's entry in the log's ``left_out``: what its source
        has (``synsets``, ``senses``, ``examples`` that are not blank,
        whatever became of the synset or sense they are under) and what of
        that a build does not show.  ``low_confidence`` counts the
        elements below CONFIDENCE_THRESHOLD (``senses_of_synsets`` are the
        senses that went with such a synset); ``examples_without_sense``
        are the examples in which no sense's word could be found (or whose
        span did not fit the text), which the .cyg file leaves out."""
        return {'synsets': 0, 'senses': 0, 'examples': 0,
                'low_confidence': {'synsets': 0, 'senses_of_synsets': 0, 'senses': 0,
                                   'definitions': 0, 'relations': 0},
                'examples_without_sense': 0}

    def _changed(self, what: str, n: int = 1) -> None:
        self.changes[what] += n

    # --------------------------------------------------------------- driver

    def clean(self, out_dir: Path, cyg_dir: Path | None = None,
              write_lmf: bool = True) -> CleanResult:
        """Clean the source into *out_dir*, and into a .cyg file in *cyg_dir*.

        Args:
            out_dir: Where the cleaned WN-LMF file and its log go.
            cyg_dir: Where the .cyg file goes; None writes none.
            write_lmf: Write the cleaned WN-LMF file (``build.sh
                --with-lmf``).  Without it only the log goes in
                *out_dir*, named as if the file were there.

        Returns:
            The paths written (``output`` is where the WN-LMF file is, or
            would be), whether the WN-LMF file changed, and what the DTD
            has against it.

        Raises:
            ValueError: If a .cyg file is wanted and a lexicon's language
                code cannot be made valid (the message names the source).
        """
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        self._index()
        if cyg_dir is not None:
            self._cyg_languages()
        self._decide_synsets()
        self._decide_relations()
        self.classes = self._decide_classes()
        self._decide_lmf()
        self._link_examples()
        lexicon = self.lexicons[0]
        version = source_version(lexicon['version'])
        stem = f"{lexicon['id']}-{version}"
        output = out_dir / f'{stem}.xml'
        changed = bool(self.changes) or not self.header_ok
        if not write_lmf:
            output.unlink(missing_ok=True)
        elif changed:
            self._write(output, stem)
        else:
            with open_xml(self.source) as src, open(output, 'wb') as dst:
                shutil.copyfileobj(src, dst)
        invalid = None
        if write_lmf:
            invalid = tuple(dtd_errors(output))
            self.log['dtd'] = {'valid': not invalid, 'errors': len(invalid),
                               'first': list(invalid[:DTD_ERRORS_LOGGED])}
        cyg = None
        languages: tuple[str, ...] = ()
        if cyg_dir is not None:
            cyg = self._write_cyg(Path(cyg_dir) / f'{stem}.cyg')
            languages = tuple(self.log['cyg']['languages'])
        self.log['unchanged'] = not changed
        self.log['changes'] = dict(sorted(self.changes.items()))
        self.log['left_out'] = self.left_out
        self.log['output'] = output.name
        self.log['gloss_language'] = self.options.gloss_language
        log_file = log_path(output)
        log_file.write_text(json.dumps(self.log, indent=2, ensure_ascii=False),
                            encoding='utf-8')
        return CleanResult(output, log_file, changed, cyg, languages, invalid)

    # --------------------------------------------------------------- pass A

    def _check_header(self) -> None:
        """Note whether the source already has the header wn requires."""
        with open_xml(self.source) as f:
            head = f.read(400).decode('utf-8', 'replace')
        lines = [line.strip() for line in head.splitlines() if line.strip()]
        self.header_ok = (len(lines) >= 2 and lines[0] == XML_DECL
                          and lines[1] in (DOCTYPE, DOCTYPE.replace('https://', 'http://')))
        if not self.header_ok:
            self.log['metadata_changes']['header'] = 'XML declaration and DOCTYPE written as wn requires'

    def _index(self) -> None:
        """Pass A: read the headers, synsets, entries, senses, relations and
        example texts, and decide what merges, moves or goes."""
        self._check_header()
        current: dict | None = None
        requires_version: str | None = None   # of the source's Requires for the concepts lexicon
        for event, elem in iter_lmf(self.source, (*LEXICON_TAGS, 'Requires', 'LexicalEntry', 'Synset')):
            if event == 'start':
                if elem.tag in LEXICON_TAGS:
                    current = self._index_lexicon(elem)
                continue
            if elem.getparent() is None or elem.getparent().tag not in LEXICON_TAGS:
                continue
            if elem.tag == 'Requires':
                if 'ref' not in elem.attrib and 'id' in elem.attrib:
                    self._changed('metadata.requires_ref')   # written as ref, see _rewrite()
                if self.options.requires and _required(elem) == self.options.requires[0]:
                    requires_version = elem.get('version') or ''
            elif elem.tag == 'LexicalEntry':
                self._index_entry(elem, current)
            elif elem.tag == 'Synset':
                self._index_synset(elem, current)
        if not self.lexicons:
            raise ValueError(f'{self.source}: no Lexicon found')
        if self.options.requires and requires_version != self.options.requires[1]:
            self._changed('metadata.requires')
            self.log['metadata_changes']['requires'] = {
                'from': None if requires_version is None else f'{self.options.requires[0]} {requires_version}',
                'to': '%s %s' % self.options.requires}

    def _index_lexicon(self, elem: etree._Element) -> dict:
        for ns in DC_NAMESPACES:
            if ns in elem.nsmap.values():
                self.dc_ns = ns
                break
        if self.dc_ns != DC_NS and 'dc_namespace' not in self.log['metadata_changes']:
            # the WN-LMF 1.4 DTD fixes the namespace; the file is written in it
            self.log['metadata_changes']['dc_namespace'] = {'from': self.dc_ns, 'to': DC_NS}
            self._changed('metadata.dc_namespace')
        lexicon_id = elem.get('id')
        language = fix_language(elem.get('language'))
        if self.options.language:
            language = self.options.language
        attrs = dict(elem.attrib)
        metadata: dict[str, tuple[str | None, str]] = {}
        if language != elem.get('language'):
            metadata['language'] = (elem.get('language'), language)
        for key, value in METADATA_FIXES.get(lexicon_id, {}).items():
            if elem.get(key) != value:
                metadata[key] = (elem.get(key), value)
        for key, (_old, new) in metadata.items():
            attrs[key] = new
            self._changed(f'metadata.{key}')
        if metadata:
            self.log['metadata_changes'].update(
                {k: {'from': old, 'to': new} for k, (old, new) in metadata.items()})
        info = {'id': lexicon_id, 'version': elem.get('version'), 'language': language,
                'attrs': attrs, 'tag': elem.tag}
        self.lexicons.append(info)
        self._lost = self.left_out.setdefault(lexicon_id, self._new_left_out())
        return info

    def _index_synset(self, elem: etree._Element, lexicon: dict) -> None:
        sid = elem.get('id')
        kept = not below_confidence_threshold(elem)
        self._lost['synsets'] += 1
        self._lost['examples'] += self._examples_in(elem)
        if not kept:
            self.log['low_confidence_skipped']['synsets'] += 1
            self._lost['low_confidence']['synsets'] += 1
            self._changed('synsets.low_confidence')
        ili = elem.get('ili') or ''
        if is_junk_ili(ili):
            # Not an ILI: the synset has none, like ili="" and ili="in"
            junk = self.log['junk_ili']
            junk['count'] += 1
            if len(junk['synsets']) < 100:
                junk['synsets'][sid] = ili
            logger.warning('  %s: ili=%r is not an ILI: cleared', sid, ili)
            self._changed('synsets.ili_junk')
            ili = ''
        info = _Synset(sid, ili, elem.get('partOfSpeech') or '', kept,
                       dc_identifier(elem), lexicon['language'], lexicon['id'],
                       elem.get('partOfSpeech') or '')
        self.synsets[sid] = info
        if not kept:
            return
        for definition in elem.iterchildren('Definition'):
            text = definition.text or ''
            norm = normalise_text(text)
            if below_confidence_threshold(definition):
                self.log['low_confidence_skipped']['definitions'] += 1
                self._lost['low_confidence']['definitions'] += 1
                self._changed('definitions.low_confidence')
            elif not norm:
                self.log['blank_removed']['definitions'] += 1
                self._changed('definitions.blank')
            else:
                self._note_normalised(text, norm, 'definitions')
                self.log['statistics']['glosses']['created'] += 1
                if not definition.get('language'):
                    self._changed('definitions.language_added')
                elif lmf_language(definition.get('language')) != definition.get('language'):
                    self._changed('definitions.language_fixed')
        if info.ili not in ('', 'in') and elem.find('ILIDefinition') is not None:
            self._changed('synsets.ili_definition_spurious')
        for rel in elem.iterchildren('SynsetRelation'):
            self.synset_rels[sid].append(self._relation(rel))
        n = 0
        for example in elem.iterchildren('Example'):
            text = example.text or ''
            norm = normalise_text(text)
            if not norm:
                self.log['blank_removed']['examples'] += 1
                self._changed('examples.blank')
                continue
            self._note_normalised(text, norm, 'examples')
            self.synset_examples.append((sid, n, norm))
            n += 1

    @staticmethod
    def _examples_in(elem: etree._Element) -> int:
        """How many Examples that are not blank a Synset or Sense has."""
        return sum(1 for example in elem.iterchildren('Example') if normalise_text(example.text or ''))

    def _relation(self, rel: etree._Element) -> _Relation:
        kept = not below_confidence_threshold(rel)
        if not kept:
            self._lost['low_confidence']['relations'] += 1
        attrs = {k: v for k, v in rel.attrib.items() if k not in _REL_KEEP}
        return _Relation(rel.get('relType') or '', dc_attr(rel, 'type'),
                         rel.get('target') or '', attrs or None, kept)

    def _note_normalised(self, text: str, norm: str, what: str) -> None:
        if text == norm:
            return
        self.log['text_normalised'][what] += 1
        self._changed(f'{what}.normalised')
        if html.unescape(text) != text:
            self.log['statistics']['html_entity_fixes']['count'] += 1

    def _index_entry(self, elem: etree._Element, lexicon: dict) -> None:
        eid = elem.get('id')
        lemma = elem.find('Lemma')
        raw_forms = entry_written_forms(elem)
        if lemma is None or not raw_forms:
            self.log['missing_lemmas']['count'] += 1
            self._changed('entries.no_lemma')
            return
        forms = []
        for form in raw_forms:
            norm = normalise_text(form)
            self._note_normalised(form, norm, 'forms')
            if norm and norm not in forms:
                forms.append(norm)
        for pron in elem.iter('Pronunciation'):
            text = pron.text or ''
            if text != text.strip():
                self.log['text_normalised']['pronunciations'] += 1
                self._changed('pronunciations.normalised')
        pos = lemma.get('partOfSpeech') or ''
        source_pos = pos
        if pos_label(pos) == 'UNK' and pos != 'u':
            self.log['invalid_pos_values'][pos] = self.log['invalid_pos_values'].get(pos, 0) + 1
            self._changed('pos.invalid')
            pos = 'u'
        key = (lexicon['id'], pos, frozenset(forms))
        survivor = self._entry_survivors.get(key)
        if survivor is None:
            self._entry_survivors[key] = eid
            survivor = eid
            self.log['statistics']['lexemes']['created'] += 1
        else:
            self.log['lexeme_merging']['total_merges'] += 1
            self._changed('entries.merged')
            self.absorbed_entries[survivor].append(eid)
            self._stash_forms(elem, survivor)
        entry = _Entry(eid, forms, pos, survivor, lexicon['id'], source_pos)
        self.entries[eid] = entry
        for sense in elem.iterchildren('Sense'):
            self._index_sense(sense, entry)

    def _stash_forms(self, elem: etree._Element, survivor: str) -> None:
        """Keep an absorbed entry's pronunciations, tags and scripts for the
        survivor's matching Lemma or Form."""
        for form in elem.iterchildren('Lemma', 'Form'):
            written = normalise_text(form.get('writtenForm'))
            for child in form:
                self.extra_form_children[(survivor, written)].append(copy.deepcopy(child))
            if form.get('script'):
                self.extra_scripts.setdefault((survivor, written), form.get('script'))

    def _index_sense(self, sense: etree._Element, entry: _Entry) -> None:
        sid = sense.get('id')
        synset = sense.get('synset') or ''
        info = _Sense(sid, entry.id, synset, None, self.lexicons[-1]['id'],
                      sense.get('lexicalized') != 'false')
        self.senses[sid] = info
        self._lost['senses'] += 1
        self._lost['examples'] += self._examples_in(sense)
        if below_confidence_threshold(sense):
            self.log['low_confidence_skipped']['senses'] += 1
            self._lost['low_confidence']['senses'] += 1
            self._changed('senses.low_confidence')
            return
        if not synset:
            self.log['sense_missing_synset']['count'] += 1
            self._changed('senses.no_synset')
            return
        for rel in sense.iterchildren('SenseRelation'):
            self.sense_rels[sid].append(self._relation(rel))
        n = 0
        for example in sense.iterchildren('Example'):
            text = example.text or ''
            norm = normalise_text(text)
            if not norm:
                self.log['blank_removed']['examples'] += 1
                self._changed('examples.blank')
                continue
            self._note_normalised(text, norm, 'examples')
            self.sense_examples.append((sid, n, norm))
            given = parse_note(example.get('note')).get('offsets')
            if given is not None:
                self.given_offsets[(sid, n)] = given
            n += 1
        # A sense of the same entry (or of an entry merged into it) for the
        # same synset already exists: collapse into it.
        survivor_entry = self.entries[entry.survivor]
        for other_id in survivor_entry.senses:
            if self.senses[other_id].synset == synset:
                info.survivor = other_id
                self.log['duplicate_senses']['count'] += 1
                self._changed('senses.duplicate')
                self.collapsed_senses[other_id].append(sid)
                self.extra_sense_children[other_id].extend(
                    (sid, copy.deepcopy(child)) for child in sense)
                return
        info.survivor = sid
        survivor_entry.senses.append(sid)
        if entry.survivor != entry.id:
            self.extra_senses[entry.survivor].append(copy.deepcopy(sense))

    # ------------------------------------------------------------ decisions

    def _decide_synsets(self) -> None:
        """Pass 4 for synsets: validate ILIs, fill a member's in, fix POS."""
        counts: dict[str, list[str]] = defaultdict(list)
        for info in self.synsets.values():
            if info.kept and info.ili not in ('', 'in'):
                counts[info.ili].append(info.id)
        repeated = {ili: ids for ili, ids in counts.items() if len(ids) > 1}
        if repeated and self.options.shared is None:
            self.log['repeated_ili'] = {'count': len(repeated), 'synsets': repeated}
            for ili, ids in repeated.items():
                logger.warning('  ILI %s shared by %s: cleared', ili, ', '.join(ids))
        shared = self.options.shared
        for info in self.synsets.values():
            if not info.kept:
                continue
            ili = info.ili
            if shared is not None and info.identifier:
                if info.identifier not in shared.concepts:
                    self.log['shared_concept_not_found']['count'] += 1
                elif shared.concepts[info.identifier] in self.cili:
                    ili = shared.concepts[info.identifier]
            if ili not in ('', 'in'):
                if shared is None and ili in repeated:
                    ili = ''
                    self._changed('synsets.ili_repeated')
                elif ili not in self.cili:
                    self.log['missing_cili_concepts']['count'] += 1
                    ili = ''
                    self._changed('synsets.ili_unknown')
            if ili and ili != info.ili:
                self._changed('synsets.ili_filled')
            info.ili = ili
            if pos_label(info.pos) == 'UNK' and info.pos != 'u':
                self.log['invalid_pos_values'][info.pos] = self.log['invalid_pos_values'].get(info.pos, 0) + 1
                self._changed('pos.invalid')
                info.pos = 'u'
            stats = self.log['statistics']['concepts']
            if ili and ili != 'in':
                stats['from_cili'] += 1
                cili_pos = self.cili.pos(ili) or ''
                if pos_label(info.pos) != cili_pos:
                    mm = self.log['synset_concept_pos_mismatches']
                    mm['total_count'] += 1
                    pair = f'synset_{pos_label(info.pos)}-cili_{cili_pos}'
                    mm['by_pos_pair'][pair] = mm['by_pos_pair'].get(pair, 0) + 1
            else:
                stats['newly_created'] += 1
            stats['total'] += 1
        # Senses: drop those whose synset is unknown or dropped; record the
        # survivors on their synsets (for example linking).
        for sense in self.senses.values():
            if sense.survivor is None:
                continue
            synset = self.synsets.get(sense.synset)
            if synset is None:
                self.log['synset_not_found']['count'] += 1
                self._changed('senses.unknown_synset')
                sense.survivor = None
            elif not synset.kept:
                self.log['synset_not_found']['count'] += 1
                self.left_out[sense.lexicon]['low_confidence']['senses_of_synsets'] += 1
                self._changed('senses.synset_dropped')
                sense.survivor = None
            elif sense.survivor == sense.id:
                synset.senses.append(sense.id)
                self.log['statistics']['senses']['created'] += 1
                entry = self.entries[sense.entry]
                if pos_label(entry.pos) != pos_label(synset.pos):
                    mm = self.log['lexeme_concept_pos_mismatches']
                    mm['total_count'] += 1
                    pair = f'lexeme_{pos_label(entry.pos)}-concept_{pos_label(synset.pos)}'
                    mm['by_pos_pair'][pair] = mm['by_pos_pair'].get(pair, 0) + 1
        for sense in self.senses.values():
            if sense.survivor is not None and sense.survivor != sense.id:
                # collapsed into a sense that may itself have been dropped
                target = self.senses[sense.survivor]
                if target.survivor is None:
                    sense.survivor = None
        self._prune_dropped_senses()

    def _prune_dropped_senses(self) -> None:
        """Take dropped senses off their entries' survivor lists, and drop a
        surviving entry left with no sense at all (wn's W201)."""
        for entry in self.entries.values():
            entry.senses = [s for s in entry.senses if self.senses[s].survivor == s]
        for entry in self.entries.values():
            if entry.survivor == entry.id and not entry.senses:
                entry.survivor = None
                self.log['entries_without_senses'] += 1
                self._changed('entries.no_senses')

    def _sense_target(self, sid: str) -> str | None:
        info = self.senses.get(sid)
        return info.survivor if info else None

    def _member_target(self, synset: str, member: str) -> str | None:
        """The id that stands for one id of a synset's ``members`` in the
        cleaned WN-LMF file, or None if the member is gone.

        WN-LMF lets ``members`` name senses or entries.  A sense is named by
        the sense it collapsed into; an entry by the entry it merged into,
        as long as that entry still has a sense of the synset.
        """
        sense = self._sense_target(member)
        if sense is not None:
            return sense if self._lmf_sense(sense) else None
        entry = self.entries.get(member)
        if entry is None or entry.survivor is None:
            return None
        survivor = self.entries[entry.survivor]
        if survivor.survivor != survivor.id:
            return None   # merged into an entry that was dropped afterwards
        if any(self.senses[s].synset == synset for s in survivor.senses):
            return survivor.id
        return None

    def _synset_target(self, sid: str) -> str | None:
        info = self.synsets.get(sid)
        return sid if info and info.kept else None

    def _decide_relations(self) -> None:
        """Pass 5: the relations each surviving synset and sense ends up with."""
        self.final_synset_rels = self._clean_relations(
            self.synset_rels, self._synset_target, CONCEPT_REVERSE_RELATIONS,
            CONCEPT_FORWARD_OF_INVERSE, 'concept_relations')
        self.final_sense_rels = self._clean_relations(
            self.sense_rels, self._sense_target, SENSE_REVERSE_RELATIONS,
            SENSE_FORWARD_OF_INVERSE, 'sense_relations')
        self.synset_rels.clear()
        self.sense_rels.clear()
        stats = self.log['statistics']['relations']
        stats['concept_relations_created'] = sum(len(r) for r in self.final_synset_rels.values())
        stats['sense_relations_created'] = sum(len(r) for r in self.final_sense_rels.values())
        if self.options.direction_swaps:
            self.log['statistics']['direction_swaps'] = {
                rel: self.options.swap_stats.get(rel)
                for rel in sorted(self.options.direction_swaps)}

    def _decide_lmf(self) -> None:
        """What the cleaned WN-LMF file takes from the .cyg file's decisions.

        * Each Lexicon's language is the canonical code, and its licence
          the clean URL (``license``) of cygnet_build.licences, with the
          licence's name in ``dc:rights`` where the URL replaces what the
          source wrote (unless the source has its own ``dc:rights``); a
          licence already clean, or one the table does not know, is
          written as given.
        * A synset with no partOfSpeech, ``u``, or a letter WN-LMF does not
          have gets one inferred from its class (_decide_classes(): CILI's,
          else its lemmas', else its hyponymy neighbours'), as a WN-LMF 1.4
          letter.  A synset that has a partOfSpeech keeps it, even where
          its class differs (``s`` stays ``s``).  A synset with no class is
          left out with its senses, as in the .cyg file (an entry left with
          no sense goes too).
        * An entry with no partOfSpeech (or ``u`` ...) gets one when its
          senses' synsets agree on a class: their letter if they share one,
          else the class's.  Entries are not split or regrouped.

        Fixes known only after the merge (hyponymy it removed) are left to
        Step 6 (cygnet_build.lmf_fix).
        """
        changes = self.log['metadata_changes']
        for lexicon in self.lexicons:
            attrs = dict(lexicon['attrs'])
            language = lmf_language(lexicon['language'])
            if language != attrs.get('language'):
                original = changes.get('language', {}).get('from', attrs.get('language'))
                changes['language'] = {'from': original, 'to': language}
                attrs['language'] = language
                self._changed('metadata.language')
            raw = attrs.get('license')
            try:
                name, url = normalise_licence(raw)
            except UnknownLicence:
                name = url = None
            if url and url != raw:
                changes.setdefault('license', {'from': raw, 'to': url})
                attrs['license'] = url
                self._changed('metadata.license')
                if name and not any(key.endswith('}rights') for key in attrs):
                    changes.setdefault('rights', {'from': None, 'to': name})
                    attrs[f'{{{self.dc_ns}}}rights'] = name
                    self._changed('metadata.rights')
            lexicon['lmf_attrs'] = attrs
        for sid, info in self.synsets.items():
            if not info.kept:
                continue
            cls = self.classes.get(sid)
            if cls is None:
                self._changed('synsets.no_class')
            elif info.pos == 'u':   # none, 'u', or a letter WN-LMF has not
                info.pos = lmf_pos(cls, info.source_pos)
                if info.pos != info.source_pos:
                    self._changed('synsets.pos_inferred')
        letters: dict[str, set[str]] = defaultdict(set)
        for sense in self.senses.values():
            if sense.survivor == sense.id and sense.synset in self.classes:
                entry = self._entry_of(sense)
                if entry.pos == 'u':
                    letters[entry.id].add(self.synsets[sense.synset].pos)
        for eid, found in letters.items():
            entry = self.entries[eid]
            classes = {CLASS_OF_POS.get(letter) for letter in found}
            if len(classes) != 1 or None in classes:
                continue
            cls = classes.pop()
            pos = lmf_pos(cls, entry.source_pos)
            if pos != entry.source_pos and len(found) == 1:
                pos = next(iter(found))
            entry.pos = pos
            if pos != entry.source_pos:
                self._changed('entries.pos_inferred')

    def _lmf_sense(self, sid: str) -> bool:
        """Whether a surviving sense is in the cleaned WN-LMF file: its
        synset has a class."""
        info = self.senses.get(sid)
        return info is not None and info.synset in self.classes

    def _clean_relations(self, collected, target_of, reverse, forward_of, key
                         ) -> dict[str, dict[tuple, tuple]]:
        rp = self.log['relation_processing']
        final: dict[str, dict[tuple, tuple]] = defaultdict(dict)
        for source_id, rels in collected.items():
            source = target_of(source_id)
            for rel in rels:
                if not rel.kept:
                    self.log['low_confidence_skipped']['relations'] += 1
                    self._changed('relations.low_confidence')
                    continue
                if source is None:
                    self._changed('relations.of_removed')
                    continue
                target = target_of(rel.target)
                if target is None:
                    rp['dangling_removed'][key]['count'] += 1
                    self._changed('relations.dangling')
                    continue
                resolved = rel.rel_type
                if resolved == 'other' and rel.dc_type:
                    resolved = shorten_uri(rel.dc_type)
                if resolved in self.options.drop_relations:
                    dropped = rp['dropped_by_config'][key]
                    dropped['count'] += 1
                    dropped['by_type'][resolved] = dropped['by_type'].get(resolved, 0) + 1
                    self._changed('relations.dropped')
                    continue
                if resolved not in reverse and resolved not in forward_of:
                    rp['unknown_relation_types'][key]['count'] += 1
                src, tgt = source, target
                attrs = rel.attrs
                rel_type = rel.rel_type
                if resolved in self.options.direction_swaps:
                    src, tgt = tgt, src
                    rp['direction_swapped'][key]['count'] += 1
                    self._changed('relations.swapped')
                if resolved in forward_of:
                    resolved = forward_of[resolved]
                    src, tgt = tgt, src
                    rel_type = resolved
                    if attrs:
                        attrs = {k: v for k, v in attrs.items()
                                 if not (k.endswith('}type') and v == rel.dc_type)} or None
                    rp['inverse_direction_turned'][key]['count'] += 1
                    self._changed('relations.inverse_turned')
                if src == tgt:
                    rp['self_loops_removed'][key]['count'] += 1
                    self._changed('relations.self_loop')
                    continue
                if not is_forward_relation(resolved, src, tgt, reverse):
                    # symmetric, declared from the higher id: keep it on the lower
                    src, tgt = tgt, src
                    self._changed('relations.symmetric_turned')
                if (resolved, tgt) in final[src]:
                    rp['duplicates_removed'][key]['count'] += 1
                    self._changed('relations.duplicate')
                    continue
                final[src][(resolved, tgt)] = (rel_type, attrs)
        return final

    # ------------------------------------------------------- example linking

    def _link_examples(self) -> None:
        """Pass 6: move synset-level examples under the sense whose word
        they contain, and locate each sense example's word."""
        stats = self.log['statistics']['examples']
        total = len(self.synset_examples) + len(self.sense_examples)
        stats['total_found'] = total
        if not total:
            return
        language = self.lexicons[0]['language']
        linker = ExampleLinker(language)
        linker.load()
        stats['model'] = linker.model
        forms_of_sense = self._forms_of_senses()
        jobs: list[tuple[str, int, str, list[tuple[str, str]], bool]] = []
        for sid, n, text in self.synset_examples:
            candidates = [(sense, form) for sense in self.synsets[sid].senses
                          for form in forms_of_sense.get(sense, ())]
            jobs.append((sid, n, text, candidates, True))
        for sense_id, n, text in self.sense_examples:
            sense = self._sense_target(sense_id)
            candidates = [(sense, form) for form in forms_of_sense.get(sense, ())] if sense else []
            jobs.append((sense_id, n, text, candidates, False))
        for start in range(0, len(jobs), EXAMPLE_BATCH_SIZE):
            batch = jobs[start:start + EXAMPLE_BATCH_SIZE]
            linker.prefetch_docs([(text, candidates) for _o, _n, text, candidates, _s in batch])
            for owner, n, text, candidates, is_synset in batch:
                located = linker.locate(text, candidates) if candidates else None
                if located is None:
                    if not is_synset and (owner, n) in self.given_offsets:
                        stats['processed'] += 1   # the source already located it
                        continue
                    stats['skipped'] += 1
                    if len(stats['failed_matches']) < 1000:
                        stats['failed_matches'].append(
                            {'text': text, 'candidate_wordforms': [f for _s, f in candidates]})
                    if is_synset:
                        stats['left_on_synset'] += 1
                        lexicon = self.synsets[owner].lexicon
                    else:
                        lexicon = self.senses[owner].lexicon
                    # discarded from the .cyg file: an example belongs to the
                    # senses whose words it contains
                    self.left_out[lexicon]['examples_without_sense'] += 1
                    continue
                sense, a, b = located
                stats['processed'] += 1
                if is_synset:
                    self.moved_examples[sense].append((text, a, b))
                    self.moved_from_synset.add((owner, n))
                    stats['moved_to_sense'] += 1
                    self._changed('examples.moved_to_sense')
                else:
                    given = self.given_offsets.get((owner, n))
                    if given is None:
                        self.sense_offsets[(owner, n)] = (a, b)
                        self._changed('examples.offsets_added')
                    elif given != f'{a},{b}':
                        stats['offsets_kept_from_source'] = stats.get('offsets_kept_from_source', 0) + 1
            if (start + EXAMPLE_BATCH_SIZE) % 10000 == 0:
                logger.info('    Linked %d/%d examples', start + EXAMPLE_BATCH_SIZE, total)
        linker.prefetched_docs = {}
        if total:
            stats['success_rate_pct'] = round(100 * stats['processed'] / total, 1)

    def _forms_of_senses(self) -> dict[str, list[str]]:
        """Surviving sense id -> written forms of its (merged) entry."""
        return {
            sense.id: self._entry_of(sense).forms
            for sense in self.senses.values() if sense.survivor == sense.id
        }

    def _entry_of(self, sense: _Sense) -> _Entry:
        """The entry a surviving sense is written under."""
        entry = self.entries[sense.entry]
        return self.entries[entry.survivor] if entry.survivor else entry

    # --------------------------------------------------------------- pass B

    def _write(self, output: Path, stem: str) -> None:
        """Pass B: re-stream the source, writing each element edited or not.

        Elements are re-indented by lxml as they are written, so the
        formatting of what the cleaner touched is uniform.
        """
        tmp = output.with_suffix('.xml.part')
        lexicon_index = -1
        requires_due = False
        with open(tmp, 'w', encoding='utf-8', newline='') as out:
            out.write(f'{XML_DECL}\n{DOCTYPE}\n<LexicalResource xmlns:dc="{DC_NS}">\n')
            for event, elem in iter_lmf(self.source, (*LEXICON_TAGS, 'Requires', 'LexicalEntry',
                                                      'Synset', 'SyntacticBehaviour')):
                if event == 'start':
                    if elem.tag in LEXICON_TAGS:
                        lexicon_index += 1
                        out.write(self._lexicon_start(self.lexicons[lexicon_index], stem))
                        requires_due = self.options.requires is not None
                    continue
                if elem.tag in LEXICON_TAGS:
                    out.write(f'  </{elem.tag}>\n')
                    continue
                if elem.getparent() is None or elem.getparent().tag not in LEXICON_TAGS:
                    continue
                if requires_due and (elem.tag != 'Requires' or _required(elem) == self.options.requires[0]):
                    # written at the version the cleaned concepts lexicon carries,
                    # in place of the source's own Requires for it if there is one
                    ref, version = self.options.requires
                    out.write(serialise(etree.Element('Requires', ref=ref, version=version)))
                    requires_due = False
                    if elem.tag == 'Requires':
                        continue
                piece = self._rewrite(elem)
                if piece is not None:
                    out.write(piece)
            out.write('</LexicalResource>\n')
        tmp.replace(output)

    def _lexicon_start(self, lexicon: dict, stem: str) -> str:
        attrs = dict(lexicon['lmf_attrs'])
        attrs['version'] = source_version(attrs.get('version')) + CHANGED_SUFFIX
        note = LEXICON_NOTE.format(stem=stem)
        existing = attrs.get('note')
        if existing and 'cleaned by Cygnet' not in existing:
            note = f'{existing}; {note}'
        attrs['note'] = note
        elem = etree.Element(lexicon['tag'], nsmap={'dc': self.dc_ns})
        for key, value in attrs.items():
            elem.set(key, value)
        return start_tag(elem)

    def _serialise(self, elem: etree._Element) -> str:
        etree.indent(elem, space='  ', level=2)
        return serialise(elem)

    def _rewrite(self, elem: etree._Element) -> str | None:
        """The text to write for one top-level child of a Lexicon, or None
        to drop it."""
        if elem.tag == 'LexicalEntry':
            return self._rewrite_entry(elem)
        if elem.tag == 'Synset':
            return self._rewrite_synset(elem)
        if elem.tag == 'SyntacticBehaviour' and elem.get('senses'):
            kept = dict.fromkeys(s for s in map(self._sense_target, elem.get('senses').split())
                                 if s and self._lmf_sense(s))
            elem.set('senses', ' '.join(kept))
        if elem.tag == 'Requires' and 'ref' not in elem.attrib and 'id' in elem.attrib:
            rest = dict(elem.attrib)
            elem.attrib.clear()
            elem.set('ref', rest.pop('id'))
            elem.attrib.update(rest)
        return self._serialise(elem)

    def _rewrite_entry(self, elem: etree._Element) -> str | None:
        eid = elem.get('id')
        entry = self.entries.get(eid)
        if entry is None or entry.survivor != eid:
            return None
        elem.find('Lemma').set('partOfSpeech', entry.pos)
        for form in elem.iterchildren('Lemma', 'Form'):
            written = normalise_text(form.get('writtenForm'))
            form.set('writtenForm', written)
            for pron in form.iterchildren('Pronunciation'):
                if pron.text:
                    pron.text = pron.text.strip()
            self._merge_form_extras(form, (eid, written))
        merged = self.absorbed_entries.get(eid)
        if merged:
            set_note_key(elem, 'merged', ' '.join(merged))
        for sense in list(elem.iterchildren('Sense')):
            if not self._rewrite_sense(sense):
                elem.remove(sense)
        for extra in self.extra_senses.get(eid, ()):
            if self._rewrite_sense(extra):
                self._insert_sense(elem, extra)
        if elem.find('Sense') is None:
            return None   # its senses' synsets have no class
        return self._serialise(elem)

    def _merge_form_extras(self, form: etree._Element, key: tuple[str, str]) -> None:
        """Add an absorbed entry's pronunciations and tags to a form."""
        extras = self.extra_form_children.get(key)
        if key in self.extra_scripts and not form.get('script'):
            form.set('script', self.extra_scripts[key])
        if not extras:
            return
        existing = {(c.tag, c.get('variety'), (c.text or '').strip()) for c in form}
        for child in extras:
            sig = (child.tag, child.get('variety'), (child.text or '').strip())
            if sig in existing:
                continue
            if child.tag == 'Pronunciation' and child.get('audio') and not (child.text or '').strip():
                without = [c for c in form.iterchildren('Pronunciation') if not c.get('audio')]
                if len(without) == 1:
                    without[0].set('audio', child.get('audio'))
                    continue
            existing.add(sig)
            tags = [c for c in form if c.tag == 'Tag']
            if child.tag == 'Pronunciation' and tags:
                tags[0].addprevious(child)      # DTD order: Pronunciation*, Tag*
            else:
                form.append(child)

    @staticmethod
    def _insert_sense(entry: etree._Element, sense: etree._Element) -> None:
        """Append a Sense before any SyntacticBehaviour (DTD order)."""
        frames = [c for c in entry if c.tag == 'SyntacticBehaviour']
        if frames:
            frames[0].addprevious(sense)
        else:
            entry.append(sense)

    def _rewrite_sense(self, sense: etree._Element) -> bool:
        """Edit a Sense in place; False if it is dropped.

        Relations are written from the cleaned set (pass 5), then the
        examples: the sense's own and those of senses collapsed into it,
        normalised and with offsets where the word was found, then the
        synset examples moved here (pass 6); Counts stay last, as the DTD
        wants.
        """
        sid = sense.get('id')
        info = self.senses.get(sid)
        if info is None or info.survivor != sid or not self._lmf_sense(sid):
            return False
        own_examples = [c for c in sense if c.tag == 'Example']
        for child in list(sense):
            if child.tag in ('SenseRelation', 'Example'):
                sense.remove(child)
        extras = self.extra_sense_children.get(sid, ())
        sense.extend(child for _dup, child in extras if child.tag not in ('SenseRelation', 'Example'))
        pieces = [relation_element('SenseRelation', rel_type, tgt, attrs=attrs)
                  for (_resolved, tgt), (rel_type, attrs)
                  in self.final_sense_rels.get(sid, {}).items() if self._lmf_sense(tgt)]
        pieces += self._sense_examples(sid, own_examples)
        for dup in self.collapsed_senses.get(sid, ()):
            pieces += self._sense_examples(
                dup, [child for d, child in extras if d == dup and child.tag == 'Example'])
        for text, a, b in self.moved_examples.get(sid, ()):
            example = etree.Element('Example')
            example.text = text
            set_note_key(example, 'offsets', format_offsets([(a, b)]))
            pieces.append(example)
        counts = [c for c in sense if c.tag == 'Count']
        for piece in pieces:
            if counts:
                counts[0].addprevious(piece)
            else:
                sense.append(piece)
        return True

    def _sense_examples(self, owner: str, examples: list[etree._Element]
                        ) -> list[etree._Element]:
        """A sense's own Example elements, normalised, blank ones gone, with
        offsets where pass 6 found the word (keyed as pass A numbered them)."""
        kept = [(ex, normalise_text(ex.text)) for ex in examples]
        kept = [(ex, text) for ex, text in kept if text]
        for n, (example, text) in enumerate(kept):
            example.text = text
            span = self.sense_offsets.get((owner, n))
            if span:
                set_note_key(example, 'offsets', format_offsets([span]))
        return [example for example, _text in kept]

    def _rewrite_synset(self, elem: etree._Element) -> str | None:
        sid = elem.get('id')
        info = self.synsets.get(sid)
        if info is None or not info.kept or sid not in self.classes:
            return None
        elem.set('ili', info.ili)
        elem.set('partOfSpeech', info.pos)
        for definition in list(elem.iterchildren('Definition')):
            text = normalise_text(definition.text)
            if below_confidence_threshold(definition) or not text:
                elem.remove(definition)
                continue
            definition.text = text
            definition.set('language', lmf_language(definition.get('language'))
                           or self._unlabelled_gloss_language(sid, None)
                           or lmf_language(info.language))
        for ili_def in list(elem.iterchildren('ILIDefinition')):
            # an ILIDefinition proposes a definition for a *new* ILI; one on a
            # synset that has an ILI is spurious (wn's W304)
            if info.ili not in ('', 'in'):
                elem.remove(ili_def)
            elif ili_def.text:
                ili_def.text = normalise_text(ili_def.text)
        if 'members' in elem.attrib:
            kept = dict.fromkeys(filter(None, (self._member_target(sid, m)
                                               for m in elem.get('members').split())))
            if kept:
                elem.set('members', ' '.join(kept))
            else:
                del elem.attrib['members']   # IDREFS: the DTD allows no empty value
        for rel in list(elem.iterchildren('SynsetRelation')):
            elem.remove(rel)
        n = 0   # counts the non-blank examples, as _index_synset() numbered them
        for example in list(elem.iterchildren('Example')):
            text = normalise_text(example.text)
            if not text:
                elem.remove(example)
                continue
            if (sid, n) in self.moved_from_synset:
                elem.remove(example)
            else:
                example.text = text
            n += 1
        remaining = [c for c in elem if c.tag == 'Example']
        for (_resolved, tgt), (rel_type, attrs) in self.final_synset_rels.get(sid, {}).items():
            if tgt not in self.classes:
                continue
            rel = relation_element('SynsetRelation', rel_type, tgt, attrs=attrs)
            if remaining:
                remaining[0].addprevious(rel)
            else:
                elem.append(rel)
        return self._serialise(elem)

    # --------------------------------------------------------------- pass C

    def _cyg_languages(self) -> None:
        """The canonical language code of each lexicon, for the .cyg file.

        Raises:
            ValueError: If a code cannot be made valid, naming the source.
        """
        self._cyg_lang: dict[str, str] = {}
        for lexicon in self.lexicons:
            try:
                self._cyg_lang[lexicon['id']] = normalise_language(lexicon['language'])
            except LanguageCodeError as exc:
                raise ValueError(f'{self.source.name}: lexicon {lexicon["id"]}: {exc}') from exc

    def _gloss_language(self, code: str | None, lexicon: str,
                        synset: str = '') -> tuple[str, str]:
        """A Definition's language for the .cyg file, and where it came from.

        Its own label, canonical (``'labelled'``); else, when it has none
        or one that cannot be made valid, the source's gloss_language
        (wordnets.toml; ``'gloss_language'``), or, for a wordnets.toml of
        the old format, its lexicon's (``'lexicon'``).

        Raises:
            ValueError: If the source's gloss_language is "labelled" and the
                Definition has no valid label.
        """
        if code:
            try:
                return normalise_language(fix_language(code)), 'labelled'
            except LanguageCodeError:
                self._cyg_log['invalid_gloss_languages'][code] = \
                    self._cyg_log['invalid_gloss_languages'].get(code, 0) + 1
        fallback = self._unlabelled_gloss_language(synset, code)
        if fallback:
            return fallback, 'gloss_language'
        return self._cyg_lang[lexicon], 'lexicon'

    def _unlabelled_gloss_language(self, synset: str, code: str | None) -> str | None:
        """The wordnets.toml gloss_language of a Definition with no valid
        label of its own (None in the old format).

        Raises:
            ValueError: If it is "labelled": the source was to label every
                Definition.
        """
        language = self.options.gloss_language
        if language == LABELLED:
            what = f'an invalid language label {code!r}' if code else 'no language label'
            raise ValueError(
                f'{self.source.name}: a Definition of synset {synset} has {what}, but '
                'wordnets.toml says the source labels every gloss (gloss_language = '
                f'"{LABELLED}"); give the language of its unlabelled glosses instead')
        return language

    def _concept_id(self, info: _Synset) -> str:
        """The id of the concept a synset is (as cygnet_build.merge names it):
        'cili.<ili>', the shared concept of a multi-lexicon release, or
        '<lexicon>.<synset id>'."""
        if info.ili and info.ili != 'in':
            return f'cili.{info.ili}'
        shared = self.options.shared
        if shared is not None and info.identifier:
            if shared.role == 'concepts' or not self.options.requires:
                owner = info.lexicon
            else:
                owner = self.options.requires[0]
            return f'{owner}.{encode_for_xml_id(info.identifier)}'
        return f'{info.lexicon}.{info.id}'

    def _decide_classes(self) -> dict[str, str]:
        """The class of each kept synset that can be given one.

        In order: CILI's for an ILI-linked concept, the synset's part of
        speech, the majority of its lemmas' (ties go to the class listed
        first in CLASSES), then its hyponymy neighbours in this file,
        repeated until nothing changes: its hypernyms' class if they agree,
        else its hyponyms'.

        Returns:
            synset id -> class, for the synsets that have one.
        """
        counts = self.class_from
        classes: dict[str, str] = {}
        undecided: list[str] = []
        for sid, info in self.synsets.items():
            if not info.kept:
                continue
            cls = None
            if info.ili and info.ili != 'in':
                cls = _CLASS_OF_CILI.get(self.cili.pos(info.ili) or '')
                if cls:
                    counts['cili'] += 1
            if cls is None:
                cls = CLASS_OF_POS.get(info.source_pos)
                if cls:
                    counts['synset'] += 1
            if cls is None:
                votes: dict[str, int] = defaultdict(int)
                for sense_id in info.senses:
                    lemma_cls = CLASS_OF_POS.get(self._entry_of(self.senses[sense_id]).source_pos)
                    if lemma_cls:
                        votes[lemma_cls] += 1
                if votes:
                    order = list(CLASS_OF_POS.values())
                    cls = max(votes, key=lambda c: (votes[c], -order.index(c)))
                    counts['lemmas'] += 1
            if cls is None:
                undecided.append(sid)
            else:
                classes[sid] = cls
        if undecided:
            hypernyms, hyponyms = self._hyponymy()
            changed = True
            while changed and undecided:
                changed = False
                for sid in list(undecided):
                    for neighbours in (hypernyms.get(sid, ()), hyponyms.get(sid, ())):
                        found = {classes[n] for n in neighbours if n in classes}
                        if len(found) == 1:
                            classes[sid] = found.pop()
                            counts['neighbours'] += 1
                            undecided.remove(sid)
                            changed = True
                            break
        return classes

    def _hyponymy(self) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
        """Synset id -> its hypernyms, and -> its hyponyms, from the cleaned
        relations of the hyponym_of family."""
        reg = registry()
        family = set(reg.subtree('concept', 'hyponym_of'))
        hypernyms: dict[str, set[str]] = defaultdict(set)
        hyponyms: dict[str, set[str]] = defaultdict(set)
        for src, rels in self.final_synset_rels.items():
            for resolved, tgt in rels:
                mapping = reg.map_lmf('concept', resolved)
                if mapping is None or mapping.name not in family:
                    continue
                low, high = (tgt, src) if mapping.flip else (src, tgt)
                hypernyms[low].add(high)
                hyponyms[high].add(low)
        return hypernyms, hyponyms

    def _cyg_header(self) -> Header:
        lexicon = self.lexicons[0]
        attrs = lexicon['attrs']
        licence = licence_url = None
        raw = attrs.get('license')
        if raw:
            try:
                licence, licence_url = normalise_licence(raw)
            except UnknownLicence:
                logger.warning('  %s: unknown licence %r, written as given', self.source.name, raw)
                licence = raw
                self._cyg_log['unknown_licence'] = raw
        return Header(id=lexicon['id'], label=attrs.get('label') or lexicon['id'],
                      version=source_version(lexicon['version']),
                      language=self._cyg_lang[lexicon['id']], licence=licence,
                      licence_url=licence_url, url=attrs.get('url') or None,
                      citation=attrs.get('citation') or None, email=attrs.get('email') or None,
                      built_by=self.options.built_by)

    def _write_cyg(self, path: Path) -> Path:
        """Pass C: write the cleaned source as a .cyg file.

        Concepts, lexemes, senses and glosses are written as the source is
        streamed once more (the glosses' text and the wordforms'
        pronunciations are not kept in memory); the examples and relations
        come from what passes A, 5 and 6 decided.

        Args:
            path: The .cyg file to write.

        Returns:
            *path*.
        """
        self._cyg_log = self.log['cyg'] = {
            'output': path.name,
            'languages': [],
            'class_from': self.class_from,
            'without_class': {'concepts': 0, 'senses': 0, 'lexemes': 0},
            'invalid_gloss_languages': {},
            # where each written gloss's language came from, by language:
            # the source's label, the wordnets.toml gloss_language, or (old
            # format) the lexicon's
            'gloss_language_from': {'labelled': {}, 'gloss_language': {}, 'lexicon': {}},
            'relations_dropped': {'concept': {}, 'sense': {}},
            # WN-LMF derivation links, by the subtype the cleaner gives them
            # (relations.derivation_subtype()), each pair once.
            'derivations': {'zero_derivation': 0, 'morphological_derivation': 0},
            'relations_of_left_out': {'concept': 0, 'sense': 0},
            'cross_class_hyponymy': 0,
            'gaps_and_placeholders': 0,
            'written': {},
        }
        classes = self.classes
        without = self._cyg_log['without_class']
        for sid, info in self.synsets.items():
            if info.kept and sid not in classes:
                without['concepts'] += 1
                without['senses'] += len(info.senses)
        if without['concepts']:
            logger.warning('  %s: %d concepts (%d senses) have no class and are left out',
                           self.source.name, without['concepts'], without['senses'])
        concept_of = {sid: self._concept_id(self.synsets[sid]) for sid in classes}
        class_of_concept: dict[str, str] = {}
        for sid, cid in concept_of.items():
            class_of_concept.setdefault(cid, classes[sid])
        # As the merge has it: a concepts lexicon ("mul") has concepts, not
        # lexemes (its entries are placeholders the DTD demands), and a
        # lexicalized="false" sense of a multi-lexicon release marks a gap.
        mul = {lx['id'] for lx in self.lexicons if lx['language'] == 'mul'}
        gaps = self.options.shared is not None
        senses = set()
        for sense in self.senses.values():
            if sense.survivor != sense.id or sense.synset not in concept_of:
                continue
            if sense.lexicon in mul or (gaps and not sense.lexicalised):
                self._cyg_log['gaps_and_placeholders'] += 1
                continue
            senses.add(sense.id)
        languages = set(self._cyg_lang.values())
        with CygWriter(path, self._cyg_header()) as out:
            written_concepts: set[str] = set()
            written_glosses: set[tuple[str, str, str]] = set()
            index = -1
            for event, elem in iter_lmf(self.source, (*LEXICON_TAGS, 'LexicalEntry', 'Synset')):
                if event == 'start':
                    if elem.tag in LEXICON_TAGS:
                        index += 1
                    continue
                if elem.tag in LEXICON_TAGS:
                    continue
                if elem.getparent() is None or elem.getparent().tag not in LEXICON_TAGS:
                    continue
                lexicon = self.lexicons[index]
                if elem.tag == 'LexicalEntry':
                    self._cyg_entry(out, elem, lexicon, senses, concept_of)
                else:
                    for code in self._cyg_synset(out, elem, lexicon, classes, concept_of,
                                                 written_concepts, written_glosses):
                        languages.add(code)
            self._cyg_examples(out, senses)
            self._cyg_relations(out, senses, concept_of, class_of_concept)
            self._cyg_log['written'] = {k: v for k, v in out.counts.items() if v}
        self._cyg_log['languages'] = sorted(languages)
        return path

    def _provenance(self, lexicon: str, original_id: str) -> Provenance:
        info = next((lx for lx in self.lexicons if lx['id'] == lexicon), self.lexicons[0])
        return Provenance(lexicon, source_version(info['version']), original_id)

    def _cyg_entry(self, out: CygWriter, elem: etree._Element, lexicon: dict,
                   senses: set[str], concept_of: dict[str, str]) -> None:
        """Write a surviving LexicalEntry as a Lexeme and its Senses."""
        eid = elem.get('id')
        entry = self.entries.get(eid)
        if entry is None or entry.survivor != eid:
            return
        kept = [sid for sid in entry.senses if sid in senses]
        if not kept:
            if any(self.senses[sid].synset not in concept_of for sid in entry.senses):
                self._cyg_log['without_class']['lexemes'] += 1
            return
        forms: dict[str, Wordform] = {form: Wordform(form) for form in entry.forms}
        for form in elem.iterchildren('Lemma', 'Form'):
            written = normalise_text(form.get('writtenForm'))
            wordform = forms.get(written)
            if wordform is None:
                continue
            wordform.script = wordform.script or form.get('script') or self.extra_scripts.get(
                (eid, written))
            seen = {(p.variety, p.text) for p in wordform.pronunciations}
            children = [*form.iterchildren('Pronunciation'),
                        *(c for c in self.extra_form_children.get((eid, written), ())
                          if c.tag == 'Pronunciation')]
            for pron in children:
                text = (pron.text or '').strip()
                key = (pron.get('variety'), text)
                if key in seen or not (text or pron.get('audio')):
                    continue
                seen.add(key)
                phonemic = pron.get('phonemic')
                wordform.pronunciations.append(Pronunciation(
                    text, pron.get('variety'), pron.get('notation'),
                    None if phonemic is None else phonemic in ('true', '1'), pron.get('audio')))
        provenance = [self._provenance(entry.lexicon, eid)]
        provenance += [self._provenance(entry.lexicon, other)
                       for other in self.absorbed_entries.get(eid, ())]
        out.write(Lexeme(eid, self._cyg_lang[lexicon['id']], list(forms.values()), provenance))
        for sid in kept:
            sense = self.senses[sid]
            prov = [self._provenance(sense.lexicon, sid)]
            prov += [self._provenance(sense.lexicon, dup)
                     for dup in self.collapsed_senses.get(sid, ())]
            out.write(Sense(sid, eid, concept_of[sense.synset], prov))

    def _cyg_synset(self, out: CygWriter, elem: etree._Element, lexicon: dict,
                    classes: dict[str, str], concept_of: dict[str, str],
                    written_concepts: set[str],
                    written_glosses: set[tuple[str, str, str]]) -> set[str]:
        """Write a kept Synset that has a class as a Concept and its Glosses.

        Returns:
            The language codes of the glosses written.
        """
        sid = elem.get('id')
        info = self.synsets.get(sid)
        if info is None or sid not in classes:
            return set()
        cid = concept_of[sid]
        if cid not in written_concepts:
            written_concepts.add(cid)
            ili = info.ili if info.ili and info.ili != 'in' else None
            out.write(Concept(cid, classes[sid], ili, info.identifier,
                              [self._provenance(info.lexicon, sid)]))
        languages = set()
        suffixes = self.options.truncated_suffixes
        for definition in elem.iterchildren('Definition'):
            text = normalise_text(definition.text)
            if below_confidence_threshold(definition) or not text:
                continue
            language, origin = self._gloss_language(definition.get('language'),
                                                    info.lexicon, sid)
            key = (cid, language, text)
            if key in written_glosses:
                continue
            written_glosses.add(key)
            languages.add(language)
            counts = self._cyg_log['gloss_language_from'][origin]
            counts[language] = counts.get(language, 0) + 1
            out.write(Gloss(cid, language, text,
                            truncated=bool(suffixes) and text.endswith(tuple(suffixes))))
        return languages

    def _cyg_examples(self, out: CygWriter, senses: set[str]) -> None:
        """Write the examples, as the Cygnet paper has them (§5.1, Appendix A).

        An example belongs to the senses whose words it contains, and to
        nothing else: each is a token of the sentence.  A sense's own example
        keeps the span pass 6 found for the sense's word (or the source's
        offsets); a synset's example goes to whichever of the synset's
        senses pass 6 found the word of.  An example whose word was not
        found, whose span does not fit its text, or whose sense is not
        written, is discarded and counted in the log (``cyg.examples``).  A
        sentence that several senses share is written once, with a token
        for each (see cyg.examples_of()).
        """
        log = self._cyg_log['examples'] = {
            'in_source': len(self.sense_examples) + len(self.synset_examples),
            'kept': 0,
            'discarded': 0,
            'discarded_by_reason': {'wordform_not_found': 0, 'bad_span': 0,
                                    'sense_left_out': 0},
            'bad_spans': [],
            'written': 0,
            'tokens': 0,
        }
        reasons = log['discarded_by_reason']
        tokens: dict[str, set[tuple[int, int, str]]] = {}   # text -> spans, first seen first

        def add(text: str, spans: list[tuple[int, int]], sense: str | None) -> None:
            if sense is None or sense not in senses:
                reasons['sense_left_out'] += 1
                return
            if not spans:
                reasons['wordform_not_found'] += 1
                return
            errors = [e for e in (span_error(text, a, b) for a, b in spans) if e]
            if errors:
                reasons['bad_span'] += 1
                self.left_out[self.senses[sense].lexicon]['examples_without_sense'] += 1
                logger.warning('  %s: example discarded, %s', self.source.name, errors[0])
                if len(log['bad_spans']) < 100:
                    log['bad_spans'].append({'sense': sense, 'text': text,
                                             'spans': [list(span) for span in spans]})
                return
            log['kept'] += 1
            tokens.setdefault(text, set()).update((a, b, sense) for a, b in spans)

        for owner, n, text in self.sense_examples:
            span = self.sense_offsets.get((owner, n))
            if span is not None:
                spans = [span]
            else:
                spans = note_offsets(f"offsets={self.given_offsets.get((owner, n), '')}", text)
            add(text, spans, self._sense_target(owner))
        for sense, moved in self.moved_examples.items():
            for text, a, b in moved:
                add(text, [(a, b)], sense)
        reasons['wordform_not_found'] += sum(
            1 for sid, n, _text in self.synset_examples if (sid, n) not in self.moved_from_synset)
        for text, spans in tokens.items():
            for example in examples_of(text, sorted(spans)):
                out.write(example)
                log['written'] += 1
                log['tokens'] += len(example.annotations)
        log['discarded'] = sum(reasons.values())
        if log['discarded']:
            logger.info('  %s: examples: %d kept, %d discarded (%s)', self.source.name,
                        log['kept'], log['discarded'],
                        ', '.join(f'{n} {reason}' for reason, n in reasons.items() if n))

    def _cyg_relations(self, out: CygWriter, senses: set[str], concept_of: dict[str, str],
                       class_of_concept: dict[str, str]) -> None:
        """Write the cleaned relations under their Table 5 names."""
        reg = registry()
        family = set(reg.subtree('concept', 'hyponym_of'))
        log = self._cyg_log
        for kind, final, ids in (('concept', self.final_synset_rels, concept_of),
                                 ('sense', self.final_sense_rels, {s: s for s in senses})):
            seen: set[tuple[str, str, str]] = set()
            dropped = log['relations_dropped'][kind]
            for src, rels in final.items():
                for (resolved, tgt), (rel_type, attrs) in rels.items():
                    mapping = reg.map_lmf(kind, resolved)
                    if mapping is None:
                        dropped[resolved] = dropped.get(resolved, 0) + 1
                        continue
                    a, b = ids.get(src), ids.get(tgt)
                    if a is None or b is None:
                        log['relations_of_left_out'][kind] += 1
                        continue
                    if mapping.flip:
                        a, b = b, a
                    relation = reg.get(kind, mapping.name)
                    if (relation.source_class and class_of_concept.get(a) == relation.target_class
                            and class_of_concept.get(b) == relation.source_class):
                        a, b = b, a
                    if a == b:
                        continue
                    if relation.symmetric and b < a:
                        a, b = b, a
                    name = mapping.name
                    if kind == 'sense' and name == 'derivation':
                        name = derivation_subtype(self._entry_of(self.senses[a]).forms[0],
                                                  self._entry_of(self.senses[b]).forms[0])
                    if (name, a, b) in seen:
                        continue
                    seen.add((name, a, b))
                    if name in log['derivations']:
                        log['derivations'][name] += 1
                    if (kind == 'concept' and mapping.name in family
                            and class_of_concept.get(a) != class_of_concept.get(b)):
                        log['cross_class_hyponymy'] += 1
                    subtype, label = _subtype(attrs, resolved, rel_type)
                    out.write(Relation(kind, name, a, b, subtype, label))
            log['relations_dropped'][kind] = dict(sorted(dropped.items()))


def _subtype(attrs: dict[str, str] | None, resolved: str, rel_type: str
             ) -> tuple[str | None, str | None]:
    """A relation's finer subtype code and label from its kept dc attributes
    (as cygnet_build.lmf.relation_subtype() reads them)."""
    if not attrs:
        return None, None
    dc = {key.rsplit('}', 1)[-1]: value for key, value in attrs.items()
          if key.startswith('{') and key[1:].split('}')[0] in DC_NAMESPACES}
    raw = dc.get('type')
    subtype = raw if raw and '://' not in raw and raw not in (resolved, rel_type) else None
    label = dc.get('description') or dc.get('relation')
    return subtype, label or None


@functools.cache
def _cili_index(cili_file: Path) -> CiliIndex:
    """The CILI index of a release file, read once per process."""
    return CiliIndex.from_tsv(cili_file)


def clean_source(source: Path, cili_file: Path, options: CleanOptions | None,
                 out_dir: Path, validate: bool = False, cyg_dir: Path | None = None,
                 write_lmf: bool = True) -> tuple[CleanResult, list[str], list[str]]:
    """Clean one source, as a task for a pool of worker processes.

    Everything it takes and returns can be pickled, and the CILI index is
    read from its file once in each worker.

    Args:
        source: The source WN-LMF file.
        cili_file: The CILI release file (cili.tsv).
        options: How the source is cleaned beyond the defaults.
        out_dir: Where the cleaned file and its log go.
        validate: Check the cleaned file with wn (validate_lmf()); only
            done when it is written.
        cyg_dir: Where the .cyg file goes; None writes none.
        write_lmf: Write the cleaned WN-LMF file (see LmfCleaner.clean()).

    Returns:
        (what was written, wn's errors, wn's warnings); the lists are
        empty unless *validate* is set.
    """
    cleaner = LmfCleaner(source, _cili_index(Path(cili_file)), options)
    result = cleaner.clean(out_dir, cyg_dir, write_lmf=write_lmf)
    errors, warnings = validate_lmf(result.output) if validate and write_lmf else ([], [])
    return result, errors, warnings


def validate_lmf(path: Path, fatal: str = 'E', ignore: tuple[str, ...] = ('W404',)
                 ) -> tuple[list[str], list[str]]:
    """Check a cleaned file with wn: it must load, and its E-code checks
    must pass; W-codes are reported.

    Args:
        path: The cleaned LMF file.
        fatal: Check categories that count as errors.
        ignore: Check codes to leave out (W404, a missing reverse relation,
            is by design: inverses are omitted).

    Returns:
        (errors, warnings), each a list of 'CODE: message (n items)'.
    """
    import wn
    import wn.lmf
    import wn.validate

    errors: list[str] = []
    warnings: list[str] = []
    try:
        resource = wn.lmf.load(str(path), progress_handler=None)
    except Exception as exc:
        return [f'load: {exc}'], []
    for lexicon in resource.get('lexicons', []):
        if lexicon.get('extends'):
            warnings.append('extension: wn cannot validate a LexiconExtension')
            continue
        report = wn.validate.validate(lexicon, progress_handler=None)
        for code, check in report.items():
            if code in ignore or not check['items']:
                continue
            line = f"{code}: {check['message']} ({len(check['items'])} items)"
            (errors if code.startswith(fatal) else warnings).append(line)
    return errors, warnings


def main() -> int:
    """Clean one file from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('source', type=Path)
    parser.add_argument('--cili', type=Path, default=Path('bin/cili.tsv'))
    parser.add_argument('--out-dir', type=Path, default=Path('bin/cygnets_presynth'))
    parser.add_argument('--cyg-dir', type=Path, default=None,
                        help='also write the .cyg file here')
    parser.add_argument('--language', help='language code to write instead of the source\'s')
    parser.add_argument('--gloss-language',
                        help='language of the Definitions that give none, or "labelled" if '
                             'every one must give its own (default: the lexicon\'s)')
    parser.add_argument('--validate', action='store_true', help='check the output with wn')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(message)s', stream=sys.stdout)
    cleaner = LmfCleaner(args.source, CiliIndex.from_tsv(args.cili),
                         CleanOptions(language=args.language,
                                      gloss_language=(
                                          args.gloss_language if args.gloss_language == LABELLED
                                          else normalise_language(args.gloss_language)
                                          if args.gloss_language else None)))
    result = cleaner.clean(args.out_dir, args.cyg_dir)
    print(f'{result.output} ({"changed" if result.changed else "unchanged"}), log {result.log}')
    for line in (result.dtd_errors or ())[:DTD_ERRORS_LOGGED]:
        print('  DTD', line)
    if result.dtd_errors:
        print(f'  not valid against the WN-LMF 1.4 DTD: {len(result.dtd_errors)} error(s)')
    if result.cyg:
        print(f'{result.cyg}')
    if args.validate:
        errors, warnings = validate_lmf(result.output)
        for line in warnings:
            print('  warning', line)
        for line in errors:
            print('  ERROR', line)
        return 1 if errors else 0
    return 0


if __name__ == '__main__':
    sys.exit(main())

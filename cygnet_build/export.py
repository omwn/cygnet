"""Export the merged database (Step 9, both exports off by default).

Two exports, each of the whole database:

``CygExporter`` writes it as one merged .cyg file (``cygnet.cyg``, see
docs/CYG_FORMAT.md), valid against docs/cygnet.xsd: every concept (id
``cili.<ili>``, or ``cygnet.<rowid>`` for a concept without an ILI),
lexeme (``cygnet.l<rowid>``), sense (``cygnet.s<rowid>``), gloss, example
and relation, each relation once in the registry's direction (a symmetric
one from the lower of its two ids, as in every .cyg file), with its
provenance from provenance.db.  The records are read in rowid order and
the provenance alongside, so memory stays bounded.

``LmfExporter`` writes it as WN-LMF 1.4: a multi-lexicon release of the
kind Cygnet itself merges.  A concepts lexicon ``cygnet`` (language
``mul``) holds every concept once, with its glosses in every language and
its relations, and one lexicon ``cygnet-<lang>`` per language holds that
language's lexemes (as LexicalEntry) and senses, with a Synset per concept
the language lexicalises.  The synsets of a concept share its ILI, and,
for a concept without one, the identifier ``cyg:<rowid>`` in
``dc:identifier``; each language lexicon ``Requires`` the concepts lexicon.
Each relation is written once, as stored, under its WN-LMF name from the
relation registry (relations.toml: the first of its ``lmf`` names); a
relation with none is written as ``relType="other"`` with its name in
``dc:type``.  An example sits under its Sense with the sense's word at
``note="offsets=start,end"``.  The provenance variant puts every
contributing source in ``dc:source`` as space-separated
``resource:version:original_id`` tokens.

The WN-LMF DTD wants at least one LexicalEntry in a Lexicon, so the
concepts lexicon carries one placeholder entry, as the OMW pronoun and
kinship releases do.

Both WN-LMF variants are written in one pass: each element is built once,
written with its ``dc:source`` attributes to the full file, then without
them to the small one.  The sources themselves are concatenated by SQLite
from the attached provenance database, so no Python copy of its millions
of rows is needed.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from lxml import etree

from cygnet_build.format import cyg
from cygnet_build.lmf import (
    DC,
    DC_NS,
    DOCTYPE,
    DTD_SENSE_RELATION_TYPES,
    DTD_SYNSET_RELATION_TYPES,
    XML_DECL,
    format_offsets,
    relation_element,
    set_note_key,
    start_tag,
)
from cygnet_build.relations import registry

DTD_PATH = Path(__file__).with_name('WN-LMF-1.4.dtd')
CONCEPTS_ID = 'cygnet'
EMAIL = 'bond@ieee.org'
LICENSE = 'https://creativecommons.org/licenses/by/4.0/'
LICENCE_NAME = 'CC BY 4.0'
URL = 'https://omwn.github.io/cygnet/'
CITATION = ('Rowan Hall Maudslay and Francis Bond (2026). Cygnet: Refactoring the '
            'Open Multilingual Wordnet. In Proceedings of LREC 2026.')
PLACEHOLDER_FORM = '(concepts)'
NSMAP = {'dc': DC_NS}
_SOURCE = f'{DC}source'
_XMLNS = f' xmlns:dc="{DC_NS}"'.encode()


# A class's WN-LMF 1.4 partOfSpeech (the DTD has no letter for most of
# the closed classes: they are 'x', other).
LMF_POS = {'noun': 'n', 'verb': 'v', 'adj': 'a', 'adv': 'r', 'adp': 'p', 'cconj': 'c',
           'sconj': 'c', 'phrase': 't'}


def lmf_pos(cls: str | None) -> str:
    """The WN-LMF 1.4 partOfSpeech of a class ('noun' -> 'n')."""
    if cls is None:
        return 'u'
    return LMF_POS.get(cls, 'x')


def lmf_rel_type(kind: str, name: str) -> str:
    """The WN-LMF relType a relation of the registry is written as: the
    first of its ``lmf`` names, else its own name (which relation_element()
    writes as relType="other" with the name in dc:type)."""
    entry = registry().get(kind, name)
    return entry.lmf[0] if entry is not None and entry.lmf else name


def concept_synset_id(rowid: int) -> str:
    """The id of a concept's Synset in the concepts lexicon."""
    return f'{CONCEPTS_ID}-{rowid}'


def language_synset_id(lang: str, rowid: int) -> str:
    """The id of a concept's Synset in a language lexicon."""
    return f'{CONCEPTS_ID}-{lang}-{rowid}'


def source_tokens(rows: Iterable[tuple[str, str | None, str | None]]) -> str:
    """The dc:source value for an item: 'resource:version:original_id'
    tokens, separated by spaces, parts left empty when unknown."""
    return ' '.join(':'.join(part or '' for part in row).rstrip(':') for row in rows)


def _grouped(rows: Iterable[tuple], key_index: int = 0) -> dict:
    """Rows grouped by one column into lists of the remaining columns."""
    out: dict = defaultdict(list)
    for row in rows:
        out[row[key_index]].append(row[:key_index] + row[key_index + 1:])
    return out


class LmfExporter:
    """Writes the database as WN-LMF; see the module docstring."""

    def __init__(self, conn: sqlite3.Connection, prov_db: Path | None = None) -> None:
        """Set up an exporter.

        Args:
            conn: The cygnet database.
            prov_db: The provenance database; its sources go into dc:source
                of the full variant.  None writes neither variant's sources.
        """
        self.conn = conn
        self.has_sources = prov_db is not None
        if prov_db is not None:
            self._prepare_sources(prov_db)
        self.version = self._version()
        self.languages: dict[int, tuple[str, str]] = {
            rowid: (code, name or code)
            for rowid, code, name in conn.execute('SELECT rowid, code, name FROM languages')}

    def _version(self) -> str:
        try:
            row = self.conn.execute('SELECT version FROM build_info').fetchone()
        except sqlite3.OperationalError:
            row = None
        return row[0] if row else '1.0'

    def _prepare_sources(self, prov_db: Path) -> None:
        """A temporary table (table name, item rowid) -> dc:source value,
        concatenated by SQLite from the attached provenance database."""
        self.conn.execute('ATTACH DATABASE ? AS prov', (str(prov_db),))
        self.conn.execute("""
            CREATE TEMP TABLE sources AS
            SELECT pt.name AS tbl, p.item_rowid AS rowid_,
                   GROUP_CONCAT(
                       RTRIM(pr.code || ':' || IFNULL(p.version, '') || ':' || IFNULL(p.original_id, ''), ':'),
                       ' ') AS source
            FROM prov.provenance p
            JOIN prov.prov_tables pt ON pt.rowid = p.table_rowid
            JOIN prov.prov_resources pr ON pr.rowid = p.resource_rowid
            GROUP BY pt.name, p.item_rowid
        """)
        self.conn.execute('CREATE INDEX temp.idx_sources ON sources(tbl, rowid_)')

    def _sources(self, table: str, rowids: Iterable[int] | None = None) -> dict[int, str]:
        """{rowid: dc:source} for a table (all its rows, or the given ones)."""
        if not self.has_sources:
            return {}
        if rowids is None:
            return dict(self.conn.execute('SELECT rowid_, source FROM sources WHERE tbl = ?', (table,)))
        rowids = list(rowids)
        if not rowids:
            return {}
        self.conn.execute('CREATE TEMP TABLE IF NOT EXISTS wanted (rowid_ INTEGER PRIMARY KEY)')
        self.conn.execute('DELETE FROM wanted')
        self.conn.executemany('INSERT OR IGNORE INTO wanted VALUES (?)', [(r,) for r in rowids])
        return dict(self.conn.execute(
            'SELECT s.rowid_, s.source FROM sources s JOIN wanted w ON w.rowid_ = s.rowid_ '
            'WHERE s.tbl = ?', (table,)))

    # ------------------------------------------------------------- helpers

    def _lexicon_start(self, lid: str, label: str, language: str,
                       requires: str | None = None) -> bytes:
        elem = etree.Element('Lexicon', nsmap=NSMAP)
        for key, value in (('id', lid), ('label', label), ('language', language),
                           ('email', EMAIL), ('license', LICENSE), ('version', self.version),
                           ('url', URL), ('citation', CITATION)):
            elem.set(key, value)
        text = start_tag(elem)
        if requires:
            text += f'    <Requires ref="{requires}" version="{self.version}"/>\n'
        return text.encode()

    @staticmethod
    def _write(out_full, out_small, elem: etree._Element) -> None:
        """Write an element to both variants: with its dc:source attributes,
        then with them removed."""
        etree.indent(elem, space='  ', level=2)
        out_full.write(b'    ' + etree.tostring(elem).replace(_XMLNS, b'', 1).strip() + b'\n')
        for node in elem.iter():
            node.attrib.pop(_SOURCE, None)
        out_small.write(b'    ' + etree.tostring(elem).replace(_XMLNS, b'', 1).strip() + b'\n')

    # -------------------------------------------------------------- export

    def write(self, full: Path, small: Path) -> dict[str, int]:
        """Write the whole database as two files.

        Args:
            full: The variant with dc:source on every item.
            small: The variant without.

        Returns:
            Counts of what was written.
        """
        counts = {'lexicons': 0, 'synsets': 0, 'entries': 0, 'senses': 0}
        header = f'{XML_DECL}\n{DOCTYPE}\n<LexicalResource xmlns:dc="{DC_NS}">\n'.encode()
        with open(full, 'wb') as out_full, open(small, 'wb') as out_small:
            outs = (out_full, out_small)
            for out in outs:
                out.write(header)
            counts['synsets'] += self._write_concepts(outs)
            counts['lexicons'] += 1
            for lang_rowid, (lang, _name) in sorted(self.languages.items(), key=lambda kv: kv[1][0]):
                n_entries, n_senses = self._write_language(outs, lang_rowid, lang)
                if n_entries:
                    counts['lexicons'] += 1
                    counts['entries'] += n_entries
                    counts['senses'] += n_senses
            for out in outs:
                out.write(b'</LexicalResource>\n')
        return counts

    def _write_concepts(self, outs) -> int:
        """The concepts lexicon: every concept with its definitions and relations."""
        for out in outs:
            out.write(self._lexicon_start(CONCEPTS_ID, 'Cygnet concepts', 'mul'))
        first = self.conn.execute('SELECT MIN(rowid) FROM concepts').fetchone()[0]
        placeholder = etree.Element('LexicalEntry', id=f'{CONCEPTS_ID}-placeholder', nsmap=NSMAP)
        etree.SubElement(placeholder, 'Lemma', writtenForm=PLACEHOLDER_FORM, partOfSpeech='n')
        if first is not None:
            etree.SubElement(placeholder, 'Sense', id=f'{CONCEPTS_ID}-placeholder-s',
                             synset=concept_synset_id(first), lexicalized='false')
        self._write(*outs, placeholder)

        definitions = _grouped(self.conn.execute("""
            SELECT d.concept_rowid, d.rowid, d.gloss, l.code, tf.code
            FROM glosses d
            JOIN languages l ON d.language_rowid = l.rowid
            LEFT JOIN languages tf ON d.translated_from_rowid = tf.rowid
            ORDER BY d.concept_rowid, l.code, d.rowid
        """))
        relations = _grouped(self.conn.execute("""
            SELECT r.source_rowid, r.rowid, r.target_rowid, rt.type, r.subtype, r.subtype_label
            FROM concept_relations r JOIN relation_types rt ON rt.rowid = r.type_rowid
            ORDER BY r.rowid"""))
        synset_sources = self._sources('concepts')
        definition_sources = self._sources('glosses')
        relation_sources = self._sources('concept_relations')

        n = 0
        for rowid, ili, cls in self.conn.execute('SELECT rowid, ili, class FROM concepts ORDER BY rowid'):
            synset = etree.Element('Synset', id=concept_synset_id(rowid), ili=ili or '',
                                   partOfSpeech=lmf_pos(cls), lexicalized='false', nsmap=NSMAP)
            synset.set(f'{DC}identifier', f'cyg:{rowid}')
            if rowid in synset_sources:
                synset.set(_SOURCE, synset_sources[rowid])
            for def_rowid, text, lang, source_lang in definitions.get(rowid, ()):
                definition = etree.SubElement(synset, 'Definition', language=lang)
                definition.text = text
                if source_lang:
                    set_note_key(definition, 'translated_from', source_lang)
                if def_rowid in definition_sources:
                    definition.set(_SOURCE, definition_sources[def_rowid])
            for rel_rowid, target, rel_type, subtype, label in relations.get(rowid, ()):
                rel = relation_element('SynsetRelation', lmf_rel_type('concept', rel_type),
                                       concept_synset_id(target), subtype, label,
                                       DTD_SYNSET_RELATION_TYPES)
                if rel_rowid in relation_sources:
                    rel.set(_SOURCE, relation_sources[rel_rowid])
                synset.append(rel)
            self._write(*outs, synset)
            n += 1
        for out in outs:
            out.write(b'  </Lexicon>\n')
        return n

    def _write_language(self, outs, lang_rowid: int, lang: str) -> tuple[int, int]:
        """One language's lexicon: entries, senses, and a Synset per concept
        the language lexicalises, with that language's definitions."""
        entries = self.conn.execute("""
            SELECT x.rowid, (SELECT c.class FROM senses s JOIN concepts c ON c.rowid = s.concept_rowid
                             WHERE s.lexeme_rowid = x.rowid LIMIT 1)
            FROM lexemes x WHERE x.language_rowid = ? ORDER BY x.rowid""", (lang_rowid,)).fetchall()
        if not entries:
            return 0, 0
        for out in outs:
            out.write(self._lexicon_start(f'{CONCEPTS_ID}-{lang}', f'Cygnet {self.languages[lang_rowid][1]}',
                                          lang, requires=CONCEPTS_ID))
        # Everything the language's lexemes need, grouped by lexeme or sense.
        forms = _grouped(self.conn.execute("""
            SELECT f.lexeme_rowid, f.rowid, f.form FROM wordforms f
            JOIN lexemes x ON x.rowid = f.lexeme_rowid
            WHERE x.language_rowid = ? ORDER BY f.lexeme_rowid, f.rank, f.rowid""", (lang_rowid,)))
        pronunciations = _grouped(self.conn.execute("""
            SELECT p.wordform_rowid, p.variety, p.pronunciation, p.audio FROM pronunciations p
            JOIN wordforms f ON f.rowid = p.wordform_rowid JOIN lexemes x ON x.rowid = f.lexeme_rowid
            WHERE x.language_rowid = ? ORDER BY p.rowid""", (lang_rowid,)))
        senses = _grouped(self.conn.execute("""
            SELECT s.lexeme_rowid, s.rowid, s.concept_rowid FROM senses s
            JOIN lexemes x ON x.rowid = s.lexeme_rowid
            WHERE x.language_rowid = ? ORDER BY s.rowid""", (lang_rowid,)))
        sense_ids = {rowid: f'{CONCEPTS_ID}-s{rowid}'
                     for rows in senses.values() for rowid, _concept in rows}
        # A relation into another language's sense cannot be written: each
        # lexicon is validated on its own (09_export.validate()).
        relations = _grouped(
            row for row in self.conn.execute("""
                SELECT r.source_rowid, r.rowid, r.target_rowid, rt.type, r.subtype, r.subtype_label
                FROM sense_relations r JOIN relation_types rt ON rt.rowid = r.type_rowid
                JOIN senses s ON s.rowid = r.source_rowid JOIN lexemes x ON x.rowid = s.lexeme_rowid
                WHERE x.language_rowid = ? ORDER BY r.rowid""", (lang_rowid,))
            if row[2] in sense_ids)
        examples = _grouped(self.conn.execute("""
            SELECT se.sense_rowid, ex.rowid, ex.example FROM sense_examples se
            JOIN examples ex ON ex.rowid = se.example_rowid
            JOIN senses s ON s.rowid = se.sense_rowid JOIN lexemes x ON x.rowid = s.lexeme_rowid
            WHERE x.language_rowid = ? ORDER BY ex.rowid""", (lang_rowid,)))
        spans = _grouped(self.conn.execute("""
            SELECT a.sense_rowid, a.example_rowid, a.start_offset, a.end_offset
            FROM example_annotations a
            JOIN senses s ON s.rowid = a.sense_rowid JOIN lexemes x ON x.rowid = s.lexeme_rowid
            WHERE x.language_rowid = ? ORDER BY a.start_offset""", (lang_rowid,)))
        entry_sources = self._sources('lexemes', (r for r, _p in entries))
        sense_sources = self._sources('senses', sense_ids)
        relation_sources = self._sources('sense_relations',
                                         (r for rows in relations.values() for r, *_ in rows))
        example_sources = self._sources('examples',
                                        (r for rows in examples.values() for r, _t in rows))

        n_senses = 0
        concepts_used: set[int] = set()
        for lexeme_rowid, cls in entries:
            entry_forms = forms.get(lexeme_rowid)
            if not entry_forms:
                continue
            entry = etree.Element('LexicalEntry', id=f'{CONCEPTS_ID}-{lang}-e{lexeme_rowid}', nsmap=NSMAP)
            if lexeme_rowid in entry_sources:
                entry.set(_SOURCE, entry_sources[lexeme_rowid])
            for i, (wordform_rowid, written) in enumerate(entry_forms):
                if i == 0:
                    form = etree.SubElement(entry, 'Lemma', writtenForm=written, partOfSpeech=lmf_pos(cls))
                else:
                    form = etree.SubElement(entry, 'Form', writtenForm=written)
                for variety, text, audio in pronunciations.get(wordform_rowid, ()):
                    pron = etree.SubElement(form, 'Pronunciation')
                    pron.text = text
                    if variety:
                        pron.set('variety', variety)
                    if audio:
                        pron.set('audio', audio)
            for sense_rowid, concept_rowid in senses.get(lexeme_rowid, ()):
                concepts_used.add(concept_rowid)
                sense = etree.SubElement(entry, 'Sense', id=sense_ids[sense_rowid],
                                         synset=language_synset_id(lang, concept_rowid))
                if sense_rowid in sense_sources:
                    sense.set(_SOURCE, sense_sources[sense_rowid])
                for rel_rowid, target, rel_type, subtype, label in relations.get(sense_rowid, ()):
                    rel = relation_element('SenseRelation', lmf_rel_type('sense', rel_type),
                                           sense_ids[target], subtype, label,
                                           DTD_SENSE_RELATION_TYPES)
                    if rel_rowid in relation_sources:
                        rel.set(_SOURCE, relation_sources[rel_rowid])
                    sense.append(rel)
                sense_spans = _grouped(spans.get(sense_rowid, ()))
                for ex_rowid, text in examples.get(sense_rowid, ()):
                    example = etree.SubElement(sense, 'Example')
                    example.text = text
                    if ex_rowid in sense_spans:
                        example.set('note', 'offsets=' + format_offsets(sense_spans[ex_rowid]))
                    if ex_rowid in example_sources:
                        example.set(_SOURCE, example_sources[ex_rowid])
                n_senses += 1
            self._write(*outs, entry)

        concept_info = dict((rowid, (ili, cls)) for rowid, ili, cls in self.conn.execute(
            'SELECT rowid, ili, class FROM concepts')) if concepts_used else {}
        own_definitions = _grouped(self.conn.execute("""
            SELECT d.concept_rowid, d.gloss FROM glosses d
            WHERE d.language_rowid = ? ORDER BY d.rowid""", (lang_rowid,)))
        for concept_rowid in sorted(concepts_used):
            ili, cls = concept_info[concept_rowid]
            synset = etree.Element('Synset', id=language_synset_id(lang, concept_rowid), ili=ili or '',
                                   partOfSpeech=lmf_pos(cls), nsmap=NSMAP)
            synset.set(f'{DC}identifier', f'cyg:{concept_rowid}')
            for text, in own_definitions.get(concept_rowid, ()):
                etree.SubElement(synset, 'Definition', language=lang).text = text
            self._write(*outs, synset)
        for out in outs:
            out.write(b'  </Lexicon>\n')
        return len(entries), n_senses


class _ProvenanceReader:
    """The provenance of one table's items, read in item order alongside
    the items themselves (a merge join, so memory stays bounded)."""

    def __init__(self, conn: sqlite3.Connection, table: str, has_prov: bool) -> None:
        self._rows = iter(conn.execute("""
            SELECT p.item_rowid, pr.code, p.version, p.original_id FROM prov.provenance p
            JOIN prov.prov_tables pt ON pt.rowid = p.table_rowid
            JOIN prov.prov_resources pr ON pr.rowid = p.resource_rowid
            WHERE pt.name = ? ORDER BY p.item_rowid, p.rowid""", (table,))) if has_prov else iter(())
        self._next = next(self._rows, None)

    def get(self, rowid: int) -> list[cyg.Provenance]:
        """The provenance of item *rowid*; items must be asked for in
        increasing rowid order."""
        out = []
        while self._next is not None and self._next[0] <= rowid:
            item, code, version, original = self._next
            if item == rowid:
                out.append(cyg.Provenance(code, version or None, original or None))
            self._next = next(self._rows, None)
        return out


def lexeme_cyg_id(rowid: int) -> str:
    """A lexeme's id in the merged .cyg file."""
    return f'{CONCEPTS_ID}.l{rowid}'


def sense_cyg_id(rowid: int) -> str:
    """A sense's id in the merged .cyg file."""
    return f'{CONCEPTS_ID}.s{rowid}'


class CygExporter:
    """Writes the database as one merged .cyg file; see the module docstring."""

    def __init__(self, conn: sqlite3.Connection, prov_db: Path | None = None) -> None:
        """Set up an exporter.

        Args:
            conn: The cygnet database.
            prov_db: The provenance database; None writes no provenance.
        """
        self.conn = conn
        self.has_prov = prov_db is not None
        if prov_db is not None:
            conn.execute('ATTACH DATABASE ? AS prov', (str(prov_db),))
        try:
            row = conn.execute('SELECT version FROM build_info').fetchone()
        except sqlite3.OperationalError:
            row = None
        self.version = row[0] if row else '1.0'
        self.languages = dict(conn.execute('SELECT rowid, code FROM languages'))
        self.concept_ids: dict[int, str] = {}

    def header(self) -> cyg.Header:
        return cyg.Header(CONCEPTS_ID, 'Cygnet', self.version, 'mul', licence=LICENCE_NAME,
                          licence_url=LICENSE, url=URL, citation=CITATION, email=EMAIL,
                          built_by='cygnet_build.export')

    def _prov(self, table: str) -> _ProvenanceReader:
        return _ProvenanceReader(self.conn, table, self.has_prov)

    def write(self, path: Path) -> dict[str, int]:
        """Write the whole database to *path*.

        Returns:
            The number of records written, by layer.
        """
        with cyg.CygWriter(path, self.header()) as out:
            for record in self.records():
                out.write(record)
        return dict(out.counts)

    def records(self):
        """Every record of the database, layer by layer."""
        conn = self.conn
        prov = self._prov('concepts')
        seen_ilis: set[str] = set()
        for rowid, ili, cls in conn.execute('SELECT rowid, ili, class FROM concepts ORDER BY rowid'):
            if ili and ili not in seen_ilis:
                seen_ilis.add(ili)
                cid = f'cili.{ili}'
            else:
                cid = f'{CONCEPTS_ID}.{rowid}'
            self.concept_ids[rowid] = cid
            yield cyg.Concept(cid, cls, ili or None, provenance=prov.get(rowid))

        prov = self._prov('lexemes')
        forms = conn.execute("""
            SELECT f.lexeme_rowid, f.rowid, f.form FROM wordforms f
            ORDER BY f.lexeme_rowid, f.rank, f.rowid""")
        pending = next(forms, None)
        for rowid, language in conn.execute('SELECT rowid, language_rowid FROM lexemes ORDER BY rowid'):
            wordforms = []
            while pending is not None and pending[0] <= rowid:
                if pending[0] == rowid:
                    wordforms.append((pending[1], pending[2]))
                pending = next(forms, None)
            provenance = prov.get(rowid)
            if not wordforms:
                continue
            yield cyg.Lexeme(lexeme_cyg_id(rowid), self.languages[language], [
                cyg.Wordform(form, pronunciations=self._pronunciations(wordform_rowid))
                for wordform_rowid, form in wordforms], provenance)

        prov = self._prov('senses')
        for rowid, lexeme, concept in conn.execute(
                'SELECT rowid, lexeme_rowid, concept_rowid FROM senses ORDER BY rowid'):
            yield cyg.Sense(sense_cyg_id(rowid), lexeme_cyg_id(lexeme), self.concept_ids[concept],
                            prov.get(rowid))

        prov = self._prov('glosses')
        for rowid, concept, language, text, source, truncated in conn.execute("""
                SELECT rowid, concept_rowid, language_rowid, gloss, translated_from_rowid, truncated
                FROM glosses ORDER BY rowid"""):
            spans = [(start, end, sense_cyg_id(sense)) for start, end, sense in conn.execute(
                'SELECT start_offset, end_offset, sense_rowid FROM gloss_annotations '
                'WHERE gloss_rowid = ? ORDER BY start_offset', (rowid,))]
            yield cyg.Gloss(self.concept_ids[concept], self.languages[language], text, spans,
                            self.languages.get(source), bool(truncated), prov.get(rowid))

        prov = self._prov('examples')
        links = conn.execute('SELECT example_rowid, sense_rowid FROM sense_examples '
                             'ORDER BY example_rowid, rowid')
        link = next(links, None)
        for rowid, text in conn.execute('SELECT rowid, example FROM examples ORDER BY rowid'):
            provenance = prov.get(rowid)
            senses = []
            while link is not None and link[0] <= rowid:
                if link[0] == rowid:
                    senses.append(link[1])
                link = next(links, None)
            spans = [(start, end, sense_cyg_id(sense)) for start, end, sense in conn.execute(
                'SELECT start_offset, end_offset, sense_rowid FROM example_annotations '
                'WHERE example_rowid = ? ORDER BY start_offset', (rowid,))]
            for sense in senses:
                yield cyg.Example(text, sense=sense_cyg_id(sense), annotations=spans,
                                  provenance=provenance)

        for kind, table, ids in (('sense', 'sense_relations', sense_cyg_id),
                                 ('concept', 'concept_relations', self.concept_ids.__getitem__)):
            prov = self._prov(table)
            for rowid, source, target, name, symmetric, subtype, label in conn.execute(f"""
                    SELECT r.rowid, r.source_rowid, r.target_rowid, rt.type, rt.symmetric,
                           r.subtype, r.subtype_label
                    FROM {table} r JOIN relation_types rt ON rt.rowid = r.type_rowid
                    ORDER BY r.rowid"""):
                a, b = ids(source), ids(target)
                # The database stores a symmetric relation from its lower
                # rowid; the .cyg format, from its lower id.
                if symmetric and b < a:
                    a, b = b, a
                yield cyg.Relation(kind, name, a, b, subtype, label, prov.get(rowid))

    def _pronunciations(self, wordform_rowid: int) -> list[cyg.Pronunciation]:
        return [cyg.Pronunciation(text, variety or None, audio=audio or None)
                for variety, text, audio in self.conn.execute(
                    'SELECT variety, pronunciation, audio FROM pronunciations '
                    'WHERE wordform_rowid = ? ORDER BY rowid', (wordform_rowid,))]


def validate_dtd(xml_path: Path, dtd_path: Path = DTD_PATH) -> list[str]:
    """Validate an exported file against the WN-LMF DTD with lxml.

    Args:
        xml_path: The file to check.
        dtd_path: The DTD (cygnet_build/WN-LMF-1.4.dtd).

    Returns:
        Error messages; empty when valid.
    """
    dtd = etree.DTD(str(dtd_path))
    doc = etree.parse(str(xml_path), etree.XMLParser(load_dtd=False, no_network=True,
                                                     resolve_entities=False, huge_tree=True))
    if dtd.validate(doc):
        return []
    return [f'line {e.line}: {e.message}' for e in dtd.error_log][:50]

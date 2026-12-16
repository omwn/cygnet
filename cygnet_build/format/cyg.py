"""Reading, writing and validating ``.cyg`` files (docs/cygnet.xsd,
docs/CYG_FORMAT.md).

A ``.cyg`` file is a ``CygnetResource`` with up to seven layers, in this
order: concepts, lexemes, senses, glosses, examples, sense relations,
concept relations.  Both directions stream:

* :class:`CygWriter` takes records in any order and writes each to a
  temporary file for its layer; :meth:`CygWriter.close` puts the layers
  together.  It holds one record at a time, whatever the file's size.
* :func:`iter_records` reads a file with ``iterparse``, clearing each
  element once it has made a record of it.

:func:`validate` checks a file against the schema, also streaming.
Annotated text (a gloss or an example) is a plain string plus (start, end,
sense) spans: code-point offsets, end exclusive.  A gloss may have no span;
an example has at least one, and its spans are the senses it illustrates
(the paper's model: an example belongs to senses only, through its
tokens).  :func:`examples_of` makes the Example records of one sentence.
"""

from __future__ import annotations

import functools
import gzip
import lzma
import shutil
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

SCHEMA_FILE = Path(__file__).resolve().parents[2] / 'docs' / 'cygnet.xsd'
SUFFIXES = ('.cyg', '.cyg.gz', '.cyg.xz')
_PARSER = {'load_dtd': False, 'no_network': True, 'resolve_entities': False,
           'huge_tree': True}

# The classes of concepts, in the order docs/cygnet.xsd gives them.
CLASSES = ('noun', 'verb', 'adj', 'adv', 'adp', 'cconj', 'sconj', 'nref', 'num', 'det',
           'propn', 'aux', 'pron', 'part', 'punct', 'sym', 'phrase')
# WN-LMF partOfSpeech letter -> class (WN-LMF 2026, Table 1).  'u' (unknown)
# and anything else map to nothing.
CLASS_OF_POS = {
    'n': 'noun', 'v': 'verb', 'a': 'adj', 's': 'adj', 'r': 'adv', 'p': 'adp',
    'c': 'cconj', 'x': 'nref', 'b': 'num', 'd': 'det', 'e': 'propn', 'h': 'aux',
    'i': 'pron', 'l': 'part', 'm': 'punct', 'o': 'sconj', 'y': 'sym', 'z': 'phrase',
    't': 'phrase',
}
# A class's WN-LMF 1.4 partOfSpeech: the DTD has no letter for most of the
# closed classes, so they are 'x' (other).
LMF_POS = {'noun': 'n', 'verb': 'v', 'adj': 'a', 'adv': 'r', 'adp': 'p', 'cconj': 'c',
           'sconj': 'c', 'phrase': 't'}
# The partOfSpeech letters the WN-LMF 1.4 DTD allows.
LMF_1_4_POS = frozenset('nvarstcpxu')


def lmf_pos(cls: str | None, source_pos: str | None = None) -> str:
    """The WN-LMF 1.4 partOfSpeech to write for a class.

    Args:
        cls: The class ('noun', ...); None for none.
        source_pos: The letter the source gave, kept when it names the
            same class and the DTD allows it (so 's', an adjective
            satellite, stays 's').

    Returns:
        The letter: LMF_POS, 'x' for a closed class without one, 'u' for
        no class.
    """
    if cls is None:
        return 'u'
    if source_pos in LMF_1_4_POS and CLASS_OF_POS.get(source_pos) == cls:
        return source_pos
    return LMF_POS.get(cls, 'x')


LAYERS = ('ConceptLayer', 'LexemeLayer', 'SenseLayer', 'GlossLayer', 'ExampleLayer',
          'SenseRelationLayer', 'ConceptRelationLayer')
_HEADER_ATTRS = ('id', 'label', 'version', 'language', 'licence', 'licence_url', 'url',
                 'citation', 'email', 'built_by')


def is_cyg(name: str | Path) -> bool:
    """Whether a file name or URL names a .cyg file (.cyg, .cyg.gz, .cyg.xz)."""
    text = str(name).split('?')[0]
    return text.endswith(SUFFIXES)


# ------------------------------------------------------------------ records

@dataclass(frozen=True)
class Provenance:
    """Where an element came from: a resource, its version and the
    element's id there."""

    resource: str
    version: str | None = None
    original_id: str | None = None


@dataclass
class Header:
    """The attributes of a CygnetResource."""

    id: str
    label: str
    version: str
    language: str
    licence: str | None = None
    licence_url: str | None = None
    url: str | None = None
    citation: str | None = None
    email: str | None = None
    built_by: str | None = None


@dataclass
class Concept:
    id: str
    cls: str
    ili: str | None = None
    identifier: str | None = None
    provenance: list[Provenance] = field(default_factory=list)


@dataclass
class Pronunciation:
    text: str
    variety: str | None = None
    notation: str | None = None
    phonemic: bool | None = None
    audio: str | None = None


@dataclass
class Wordform:
    form: str
    script: str | None = None
    pronunciations: list[Pronunciation] = field(default_factory=list)


@dataclass
class Lexeme:
    """A lexeme; its first wordform is the lemma."""

    id: str
    language: str
    wordforms: list[Wordform]
    provenance: list[Provenance] = field(default_factory=list)


@dataclass
class Sense:
    id: str
    signifier: str      # a lexeme id
    signified: str      # a concept id
    provenance: list[Provenance] = field(default_factory=list)


Span = tuple[int, int, str]   # (start, end, sense id)


@dataclass
class Gloss:
    definiendum: str    # a concept id
    language: str
    text: str
    annotations: list[Span] = field(default_factory=list)
    translated_from: str | None = None
    truncated: bool = False
    provenance: list[Provenance] = field(default_factory=list)
    source_text: str | None = None   # a translation: the text it translates


@dataclass
class Example:
    """A sentence illustrating one or more senses: each span (an
    AnnotatedToken) marks the words of a sense.  There is at least one."""

    text: str
    annotations: list[Span] = field(default_factory=list)
    provenance: list[Provenance] = field(default_factory=list)


@dataclass
class Relation:
    """A concept relation (kind 'concept') or a sense relation ('sense')."""

    kind: str
    relation_type: str
    source: str
    target: str
    subtype: str | None = None
    subtype_label: str | None = None
    provenance: list[Provenance] = field(default_factory=list)


Record = Concept | Lexeme | Sense | Gloss | Example | Relation


# ------------------------------------------------------------------ writing

def _set(elem: etree._Element, **attrs) -> etree._Element:
    for key, value in attrs.items():
        if value is not None:
            elem.set(key, value)
    return elem


def _add_provenance(elem: etree._Element, provenance: Sequence[Provenance]) -> None:
    for prov in provenance:
        _set(etree.SubElement(elem, 'Provenance'), resource=prov.resource,
             version=prov.version, original_id=prov.original_id)


def span_error(text: str, start: int, end: int) -> str | None:
    """What is wrong with a span of *text*, or None if it marks a part of it.

    A span is (start, end): code-point offsets into the text, end exclusive,
    not empty and within the text.
    """
    if not isinstance(start, int) or not isinstance(end, int):
        return f'span ({start!r}, {end!r}) is not a pair of offsets'
    if not 0 <= start < end <= len(text):
        return f'bad span ({start}, {end}) in {text!r} ({len(text)} code points)'
    return None


def examples_of(text: str, spans: Sequence[Span],
                provenance: Sequence[Provenance] = ()) -> list[Example]:
    """The Example records of one sentence and the spans of the senses it
    illustrates.

    The sentence is one Example with all its spans, sorted.  A repeated span
    is kept once, and a span that overlaps one of the same sense that starts
    earlier (or as early, and is longer) is left out: that sense's words are
    already marked.  Tokens cannot
    overlap in an AnnotatedSentence, so a span overlapping another sense's
    (one word that the source gives to two senses) goes into a further
    Example of the same text; the merge stores the sentence once.

    Args:
        text: The sentence.
        spans: (start, end, sense) spans; each must be valid (span_error()).
        provenance: The provenance of every Example made.

    Returns:
        The Examples, the first holding every span that fits; none if there
        is no span.

    Raises:
        ValueError: A span does not fit the text.
    """
    groups: list[list[Span]] = []
    for span in sorted(set(spans), key=lambda span: (span[0], -span[1], span[2])):
        start, end, sense = span
        error = span_error(text, start, end)
        if error:
            raise ValueError(error)
        if any(s == sense and a < end and start < b for group in groups for a, b, s in group):
            continue
        for group in groups:
            if all(end <= a or b <= start for a, b, _s in group):
                group.append(span)
                break
        else:
            groups.append([span])
    return [Example(text, sorted(group), list(provenance)) for group in groups]


def _annotated(parent: etree._Element, text: str, spans: Sequence[Span]) -> None:
    """Put *text* in *parent*: as its own text when there are no spans (a
    gloss with no tagged words), else as an AnnotatedSentence with a token
    per span."""
    if not spans:
        parent.text = text
        return
    sentence = etree.SubElement(parent, 'AnnotatedSentence')
    pos = 0
    last: etree._Element | None = None
    for start, end, sense in sorted(spans):
        error = span_error(text, start, end)
        if error or start < pos:
            raise ValueError(error or f'overlapping span ({start}, {end}) in {text!r}')
        if last is None:
            sentence.text = text[pos:start]
        else:
            last.tail = text[pos:start]
        last = etree.SubElement(sentence, 'AnnotatedToken', sense=sense)
        last.text = text[start:end]
        pos = end
    last.tail = text[pos:]


def element(record: Record) -> etree._Element:
    """The XML element of a record."""
    if isinstance(record, Concept):
        elem = _set(etree.Element('Concept'), id=record.id, **{'class': record.cls},
                    ili=record.ili, identifier=record.identifier)
    elif isinstance(record, Lexeme):
        elem = _set(etree.Element('Lexeme'), id=record.id, language=record.language)
        for wf in record.wordforms:
            form = _set(etree.SubElement(elem, 'Wordform'), form=wf.form, script=wf.script)
            for pron in wf.pronunciations:
                p = _set(etree.SubElement(form, 'Pronunciation'), variety=pron.variety,
                         notation=pron.notation, audio=pron.audio,
                         phonemic=None if pron.phonemic is None else str(pron.phonemic).lower())
                p.text = pron.text
    elif isinstance(record, Sense):
        elem = _set(etree.Element('Sense'), id=record.id, signifier=record.signifier,
                    signified=record.signified)
    elif isinstance(record, Gloss):
        elem = _set(etree.Element('Gloss'), definiendum=record.definiendum,
                    language=record.language, translated_from=record.translated_from,
                    source_text=record.source_text,
                    truncated='true' if record.truncated else None)
        _annotated(elem, record.text, record.annotations)
    elif isinstance(record, Example):
        if not record.annotations:
            raise ValueError(f'an example illustrates no sense: {record.text!r}')
        elem = etree.Element('Example')
        _annotated(elem, record.text, record.annotations)
    elif isinstance(record, Relation):
        tag = 'ConceptRelation' if record.kind == 'concept' else 'SenseRelation'
        elem = _set(etree.Element(tag), relation_type=record.relation_type,
                    source=record.source, target=record.target, subtype=record.subtype,
                    subtype_label=record.subtype_label)
    else:
        raise TypeError(f'not a .cyg record: {record!r}')
    _add_provenance(elem, record.provenance)
    return elem


def _layer_of(record: Record) -> str:
    if isinstance(record, Relation):
        return 'ConceptRelationLayer' if record.kind == 'concept' else 'SenseRelationLayer'
    return type(record).__name__ + 'Layer'


def _open_out(path: Path, name: str):
    """Open *path* for writing text, compressed as *name*'s suffix says."""
    if name.endswith('.gz'):
        return gzip.open(path, 'wt', encoding='utf-8', newline='')
    if name.endswith('.xz'):
        return lzma.open(path, 'wt', encoding='utf-8', newline='')
    return open(path, 'w', encoding='utf-8', newline='')


class CygWriter:
    """Writes one .cyg file a record at a time (see the module docstring).

    Use as a context manager, or call close() when done::

        with CygWriter(path, header) as out:
            out.write(Concept('cili.i1', 'noun'))
    """

    def __init__(self, path: Path | str, header: Header) -> None:
        self.path = Path(path)
        self.header = header
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp = Path(tempfile.mkdtemp(prefix=f'.{self.path.name}.', dir=self.path.parent))
        self._files: dict[str, object] = {}
        self.counts: dict[str, int] = {layer: 0 for layer in LAYERS}

    def write(self, record: Record) -> None:
        """Add a record to its layer."""
        layer = _layer_of(record)
        out = self._files.get(layer)
        if out is None:
            out = self._files[layer] = open(self._tmp / layer, 'w', encoding='utf-8', newline='')
        elem = element(record)
        if not isinstance(record, (Gloss, Example)):   # mixed content keeps its spacing
            etree.indent(elem, space='  ', level=2)
        out.write('    ' + etree.tostring(elem, encoding='unicode').strip() + '\n')
        self.counts[layer] += 1

    def close(self) -> Path:
        """Put the layers together into the file; returns its path."""
        for out in self._files.values():
            out.close()
        root = etree.Element('CygnetResource')
        for key in _HEADER_ATTRS:
            value = getattr(self.header, key)
            if value is not None:
                root.set(key, value)
        start = etree.tostring(root, encoding='unicode')[:-2] + '>'
        part = self.path.with_name(self.path.name + '.part')
        with _open_out(part, self.path.name) as f:
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
            f.write(start + '\n')
            for layer in LAYERS:
                if layer not in self._files:
                    continue
                f.write(f'  <{layer}>\n')
                with open(self._tmp / layer, encoding='utf-8', newline='') as src:
                    shutil.copyfileobj(src, f)
                f.write(f'  </{layer}>\n')
            f.write('</CygnetResource>\n')
        part.replace(self.path)
        shutil.rmtree(self._tmp, ignore_errors=True)
        self._files = {}
        return self.path

    def abort(self) -> None:
        """Throw away what was written."""
        for out in self._files.values():
            out.close()
        self._files = {}
        shutil.rmtree(self._tmp, ignore_errors=True)

    def __enter__(self) -> CygWriter:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
        else:
            self.abort()


def write_cyg(path: Path | str, header: Header, records: Sequence[Record]) -> Path:
    """Write a whole .cyg file from a list of records."""
    with CygWriter(path, header) as out:
        for record in records:
            out.write(record)
    return Path(path)


# ------------------------------------------------------------------ reading

def _open_in(path: Path | str):
    name = str(path)
    if name.endswith('.gz'):
        return gzip.open(path, 'rb')
    if name.endswith('.xz'):
        return lzma.open(path, 'rb')
    return open(path, 'rb')


def read_header(path: Path | str) -> Header:
    """The CygnetResource attributes of a file, read without the rest."""
    with _open_in(path) as f:
        for _event, elem in etree.iterparse(f, events=('start',), **_PARSER):
            if elem.tag != 'CygnetResource':
                raise ValueError(f'{path}: not a .cyg file (root {elem.tag})')
            return Header(**{k: elem.get(k) for k in _HEADER_ATTRS})
    raise ValueError(f'{path}: empty file')


def _provenance(elem: etree._Element) -> list[Provenance]:
    return [Provenance(p.get('resource'), p.get('version'), p.get('original_id'))
            for p in elem.iterchildren('Provenance')]


def _text(elem: etree._Element) -> tuple[str, list[Span]]:
    """The text and spans of a Gloss or Example (a gloss may be plain text)."""
    sentence = elem.find('AnnotatedSentence')
    if sentence is None:
        return elem.text or '', []
    text = sentence.text or ''
    spans: list[Span] = []
    for token in sentence.iterchildren('AnnotatedToken'):
        start = len(text)
        text += token.text or ''
        spans.append((start, len(text), token.get('sense')))
        text += token.tail or ''
    return text, spans


def record(elem: etree._Element) -> Record:
    """The record of one layer member."""
    tag = elem.tag
    if tag == 'Concept':
        return Concept(elem.get('id'), elem.get('class'), elem.get('ili'),
                       elem.get('identifier'), _provenance(elem))
    if tag == 'Lexeme':
        forms = []
        for wf in elem.iterchildren('Wordform'):
            prons = [Pronunciation(p.text or '', p.get('variety'), p.get('notation'),
                                   None if p.get('phonemic') is None
                                   else p.get('phonemic') in ('true', '1'),
                                   p.get('audio'))
                     for p in wf.iterchildren('Pronunciation')]
            forms.append(Wordform(wf.get('form'), wf.get('script'), prons))
        return Lexeme(elem.get('id'), elem.get('language'), forms, _provenance(elem))
    if tag == 'Sense':
        return Sense(elem.get('id'), elem.get('signifier'), elem.get('signified'),
                     _provenance(elem))
    if tag == 'Gloss':
        text, spans = _text(elem)
        return Gloss(elem.get('definiendum'), elem.get('language'), text, spans,
                     elem.get('translated_from'), elem.get('truncated') in ('true', '1'),
                     _provenance(elem), elem.get('source_text'))
    if tag == 'Example':
        text, spans = _text(elem)
        return Example(text, spans, _provenance(elem))
    if tag in ('ConceptRelation', 'SenseRelation'):
        return Relation('concept' if tag == 'ConceptRelation' else 'sense',
                        elem.get('relation_type'), elem.get('source'), elem.get('target'),
                        elem.get('subtype'), elem.get('subtype_label'), _provenance(elem))
    raise ValueError(f'unexpected element {tag}')


_RECORD_TAGS = ('Concept', 'Lexeme', 'Sense', 'Gloss', 'Example', 'ConceptRelation',
                'SenseRelation')


def iter_records(path: Path | str) -> Iterator[Record]:
    """Stream the records of a .cyg file, in file order.

    Each element is cleared once read, so a file of any size costs the
    memory of one record.
    """
    with _open_in(path) as f:
        for _event, elem in etree.iterparse(f, events=('end',), tag=_RECORD_TAGS, **_PARSER):
            parent = elem.getparent()
            if parent is None or parent.tag not in LAYERS:
                continue
            yield record(elem)
            elem.clear(keep_tail=True)
            while elem.getprevious() is not None:
                del parent[0]


def read_cyg(path: Path | str) -> tuple[Header, list[Record]]:
    """A whole .cyg file in memory (for tests and small files)."""
    return read_header(path), list(iter_records(path))


def languages(path: Path | str) -> set[str]:
    """Every language code a .cyg file carries (its own, its lexemes' and
    its glosses')."""
    codes = {read_header(path).language}
    for rec in iter_records(path):
        if isinstance(rec, Lexeme):
            codes.add(rec.language)
        elif isinstance(rec, Gloss):
            codes.add(rec.language)
            if rec.translated_from:
                codes.add(rec.translated_from)
        elif isinstance(rec, Example):
            break   # nothing after the glosses carries a language
    return codes


def count_examples(path: Path | str) -> int:
    """How many Example records a .cyg file has.  Only the records are
    read, so this is quicker than iter_records()."""
    n = 0
    with _open_in(path) as f:
        for _event, elem in etree.iterparse(f, events=('end',), tag=_RECORD_TAGS, **_PARSER):
            parent = elem.getparent()
            if parent is None or parent.tag not in LAYERS:
                continue
            n += elem.tag == 'Example'
            elem.clear(keep_tail=True)
            while elem.getprevious() is not None:
                del parent[0]
    return n


# --------------------------------------------------------------- validation

@functools.cache
def schema(path: Path = SCHEMA_FILE) -> etree.XMLSchema:
    """The .cyg schema (docs/cygnet.xsd), parsed once."""
    return etree.XMLSchema(etree.parse(str(path)))


def validate(path: Path | str, xsd: Path = SCHEMA_FILE) -> list[str]:
    """Check a .cyg file against the schema, streaming.

    Args:
        path: The file (.cyg, .cyg.gz or .cyg.xz).
        xsd: The schema (default docs/cygnet.xsd).

    Returns:
        The errors; empty if the file is valid.
    """
    try:
        with _open_in(path) as f:
            for _event, elem in etree.iterparse(f, events=('end',), schema=schema(Path(xsd)),
                                                **_PARSER):
                parent = elem.getparent()
                if parent is not None and parent.tag in LAYERS:
                    elem.clear(keep_tail=True)
    except etree.XMLSyntaxError as exc:
        errors = [str(e) for e in exc.error_log] if exc.error_log else []
        return errors or [str(exc)]
    except OSError as exc:
        return [str(exc)]
    return []

"""What every side of the pipeline knows about WN-LMF.

The header a file needs, how to stream one, the relation-type tables,
the confidence threshold, the relation-direction swap config and the
``note`` conventions are shared by the cleaner (``cygnet_build.clean``), the merge
(``cygnet_build.merge``), the exporter (``cygnet_build.export``) and the scripts; they live
here so that none of those imports another for them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from lxml import etree

from cygnet_build.multilex import DC_NAMESPACES, dc_attr, open_xml

# ----------------------------------------------------------------- files

XML_DECL = '<?xml version="1.0" encoding="UTF-8"?>'
DTD_URL = 'https://globalwordnet.github.io/schemas/WN-LMF-1.4.dtd'
DTD_PATH = Path(__file__).with_name('WN-LMF-1.4.dtd')   # the copy the build validates against
DOCTYPE = f'<!DOCTYPE LexicalResource SYSTEM "{DTD_URL}">'
DC_NS = DC_NAMESPACES[0]
DC = f'{{{DC_NS}}}'
LEXICON_TAGS = ('Lexicon', 'LexiconExtension')
# lxml options for reading a source we do not trust and must not fetch for.
PARSER_OPTIONS = {'load_dtd': False, 'no_network': True, 'resolve_entities': False}


def collapse_whitespace(text: str | None) -> str:
    """*text* with runs of whitespace collapsed to one space and the ends
    stripped ('' for None)."""
    return ' '.join((text or '').split())


def iter_lmf(path: Path | str, tags: tuple[str, ...], events: tuple[str, ...] = ('start', 'end')):
    """Stream the elements of a WN-LMF file with the memory of one at a time.

    Yields lxml's (event, element) pairs for *tags*.  After an 'end' event
    for a top-level child of a Lexicon (or the Lexicon itself), the element
    is cleared and its earlier siblings dropped, so a file of any size costs
    one element's worth of memory; nested matches (a SyntacticBehaviour
    inside a LexicalEntry, say) are left for their parent.

    Args:
        path: The file (.xml, .xml.gz or .xml.xz).
        tags: Element names to report.
        events: 'start', 'end' or both.

    Yields:
        (event, element).
    """
    for event, elem in etree.iterparse(open_xml(path), events=events, tag=tags, **PARSER_OPTIONS):
        yield event, elem
        if event != 'end':
            continue
        parent = elem.getparent()
        if parent is None or parent.tag in LEXICON_TAGS or parent.getparent() is None:
            elem.clear(keep_tail=True)
            while elem.getprevious() is not None:
                del parent[0]


class _LocalDtd(etree.Resolver):
    """Gives a parser this package's copy of the WN-LMF 1.4 DTD for the DTD
    a file names, and nothing for anything else the file refers to, so that
    validating reads no other file and fetches nothing."""

    def __init__(self, document: str) -> None:
        self.document = document

    def resolve(self, url: str | None, public_id: str | None, context: object) -> object:
        if url == self.document:
            return None   # the file being validated: read as usual
        if url and url.rsplit('/', 1)[-1] == DTD_PATH.name:
            return self.resolve_filename(str(DTD_PATH), context)
        # an empty text: resolve_empty() lets libxml2 go on to read the file
        return self.resolve_string('', context)


def dtd_errors(path: Path | str) -> list[str]:
    """What the WN-LMF 1.4 DTD has against a WN-LMF file that names it in
    its DOCTYPE: elements and attributes the DTD does not allow, a required
    attribute that is missing, an id that is not an XML name or is used
    twice, a reference to an id that is not there, a ``dc`` namespace that
    is not the DTD's.

    The file is validated as it is parsed, which takes seconds where
    validating a parsed tree (``etree.DTD.validate()``) takes minutes for a
    large file; the tree it builds needs about ten times the file's size in
    memory until the function returns.

    Args:
        path: The WN-LMF file (not compressed).

    Returns:
        One ``line N: message`` for each error, in the order found; empty
        when the file is valid.  libxml2 reports no more than about 100.
    """
    parser = etree.XMLParser(dtd_validation=True, no_network=True, resolve_entities=False,
                             huge_tree=True)
    parser.resolvers.add(_LocalDtd(str(path)))
    try:
        etree.parse(str(path), parser)
    except etree.XMLSyntaxError:
        pass   # the errors are in the parser's log
    return [f'line {error.line}: {error.message}' for error in parser.error_log]


_DC_DECLARATION = re.compile(' xmlns:dc="(?:%s)"' % '|'.join(map(re.escape, DC_NAMESPACES)))
_TAG = re.compile(r'<[^<>]+>')


def serialise(elem: etree._Element, indent: str = '    ') -> str:
    """One element as a line of a file whose root declares the dc
    namespace of WN-LMF 1.4 (DC_NS): no declaration of a dc namespace stays
    inside it, so its ``dc:`` attributes are in the root's namespace.

    That is the declaration lxml adds to a detached element, which is an
    older dc namespace when the source declares one (DC_NAMESPACES), and the
    one an element made here carries when it is put inside such an element.
    Only tags are searched: lxml escapes '<' and '>' in text and in
    attribute values, and '"' in attribute values.

    Args:
        elem: The element.
        indent: Put before the element.

    Returns:
        The XML text, ending in a newline.
    """
    text = etree.tostring(elem, encoding='unicode')
    if ' xmlns:dc="' in text:
        end = text.index('>') + 1   # of the element's own start tag
        head, rest = _DC_DECLARATION.sub('', text[:end]), text[end:]
        if ' xmlns:dc="' in rest:
            rest = _TAG.sub(lambda tag: _DC_DECLARATION.sub('', tag.group()), rest)
        text = head + rest
    return indent + text.strip() + '\n'


def start_tag(elem: etree._Element, indent: str = '  ') -> str:
    """The start tag of an element with no children, from its attributes.

    Args:
        elem: A childless element (a Lexicon header).
        indent: Put before the tag.

    Returns:
        '<Lexicon ...>' and a newline.
    """
    text = serialise(elem, indent).rstrip('\n')
    return text[:-2] + '>\n'


def relation_element(tag: str, rel_type: str, target: str, subtype: str | None = None,
                     label: str | None = None, allowed: frozenset[str] | None = None,
                     attrs: dict[str, str] | None = None) -> etree._Element:
    """A SynsetRelation or SenseRelation element.

    Args:
        tag: 'SynsetRelation' or 'SenseRelation'.
        rel_type: The relation type.
        target: The target id.
        subtype: A finer sub-relation code, written as dc:type.
        label: Its label, written as dc:description.
        allowed: The DTD's relType values; a type outside them is written
            as relType="other" with the type in dc:type.  None writes
            *rel_type* as given.
        attrs: Further attributes, as written.

    Returns:
        The element.
    """
    rel = etree.Element(tag, nsmap={'dc': DC_NS})
    if allowed is not None and rel_type not in allowed:
        rel.set('relType', 'other')
        rel.set(f'{DC}type', subtype or rel_type)
    else:
        rel.set('relType', rel_type)
        if subtype:
            rel.set(f'{DC}type', subtype)
    rel.set('target', target)
    if label:
        rel.set(f'{DC}description', label)
    for key, value in (attrs or {}).items():
        rel.set(key, value)
    return rel


# The relType values the WN-LMF 1.4 DTD allows; any other type is written
# as relType="other" with the type in dc:type (see relation_type()).
DTD_SYNSET_RELATION_TYPES = frozenset(["agent", "also", "attribute", "be_in_state", "causes", "classified_by", "classifies", "co_agent_instrument", "co_agent_patient", "co_agent_result", "co_instrument_agent", "co_instrument_patient", "co_instrument_result", "co_patient_agent", "co_patient_instrument", "co_result_agent", "co_result_instrument", "co_role", "direction", "domain_region", "domain_topic", "exemplifies", "entails", "eq_synonym", "has_domain_region", "has_domain_topic", "is_exemplified_by", "holo_location", "holo_member", "holo_part", "holo_portion", "holo_substance", "holonym", "hypernym", "hyponym", "in_manner", "instance_hypernym", "instance_hyponym", "instrument", "involved", "involved_agent", "involved_direction", "involved_instrument", "involved_location", "involved_patient", "involved_result", "involved_source_direction", "involved_target_direction", "is_caused_by", "is_entailed_by", "location", "manner_of", "mero_location", "mero_member", "mero_part", "mero_portion", "mero_substance", "meronym", "similar", "other", "patient", "restricted_by", "restricts", "result", "role", "source_direction", "state_of", "target_direction", "subevent", "is_subevent_of", "antonym", "feminine", "has_feminine", "masculine", "has_masculine", "young", "has_young", "diminutive", "has_diminutive", "augmentative", "has_augmentative", "anto_gradable", "anto_simple", "anto_converse", "ir_synonym"])
DTD_SENSE_RELATION_TYPES = frozenset(["antonym", "also", "participle", "pertainym", "derivation", "domain_topic", "has_domain_topic", "domain_region", "has_domain_region", "exemplifies", "is_exemplified_by", "similar", "other", "simple_aspect_ip", "secondary_aspect_ip", "simple_aspect_pi", "secondary_aspect_pi", "feminine", "has_feminine", "masculine", "has_masculine", "young", "has_young", "diminutive", "has_diminutive", "augmentative", "has_augmentative", "anto_gradable", "anto_simple", "anto_converse", "metaphor", "has_metaphor", "metonym", "has_metonym", "agent", "material", "event", "instrument", "location", "by_means_of", "undergoer", "property", "result", "state", "uses", "destination", "body_part", "vehicle"])

# WN-LMF partOfSpeech code -> the label the database stores.  's' (adjective
# satellite) is an adjective; anything else unknown is 'u'.
POS_LABELS = {
    'n': 'NOUN',
    'v': 'VERB',
    'a': 'ADJ',
    'r': 'ADV',
    's': 'ADJ',
    'c': 'CONJ',
    'p': 'ADP',
    'x': 'NREF',
    'u': 'UNK',
}


POS_CODES = {label: code for code, label in POS_LABELS.items() if code != 's'}


def pos_code(label: str | None) -> str:
    """The LMF partOfSpeech code for a database label ('NOUN' -> 'n').

    Args:
        label: The label as stored.

    Returns:
        The code; 'u' for an unknown label.
    """
    return POS_CODES.get(label or '', 'u')


def pos_label(pos: str | None) -> str:
    """The database's label for an LMF partOfSpeech code.

    Args:
        pos: The code as written in the file ('n', 's', '' ...).

    Returns:
        The label; 'UNK' for a missing or unknown code.
    """
    return POS_LABELS.get(pos or '', POS_LABELS['u'])


def entry_written_forms(entry: etree._Element) -> list[str]:
    """A LexicalEntry's distinct written forms, lemma first, the rest
    sorted, as they identify the entry.

    Args:
        entry: A LexicalEntry element (Lemma, Form and ExternalForm children).

    Returns:
        The forms; empty if the entry has no lemma with a written form.
    """
    lemma = entry.find('Lemma')
    lemma_form = lemma.get('writtenForm') if lemma is not None else None
    if not lemma_form:
        return []
    others = {
        form.get('writtenForm')
        for form in entry.iterchildren('Form', 'ExternalForm')
        if form.get('writtenForm')
    }
    others.discard(lemma_form)
    return [lemma_form, *sorted(others)]


def shorten_uri(value: str) -> str:
    """The local name of a URI-shaped value: its last path segment or
    fragment (e.g. 'https://w3id.org/own/schema/agent' -> 'agent').

    Args:
        value: A relation type as written by the source.

    Returns:
        The local name, or *value* unchanged if it isn't URI-shaped.
    """
    if '://' not in value:
        return value
    return re.split(r'[/#]', value.rstrip('/'))[-1]


def relation_type(rel: etree._Element) -> str:
    """A relation's type: its dc:type when relType is 'other' and one is given.

    LMF expresses relations outside its fixed list as relType="other" with
    dc:type naming the real relation (e.g. "possessive").  Keeping only
    'other' would merge distinct relations and make inverse pairs look like
    reversed duplicates.  A source that uses its own ontology's URI instead
    of a bare word (own-pt's "https://w3id.org/own/schema/agent") is
    shortened to its local name, so it still matches the catalogue.

    Args:
        rel: A SynsetRelation or SenseRelation element.

    Returns:
        The type name.
    """
    rel_type = rel.get('relType')
    if rel_type != 'other':
        return rel_type
    raw = dc_attr(rel, 'type')
    return shorten_uri(raw) if raw else rel_type


def relation_subtype(rel: etree._Element, resolved_type: str) -> tuple[str | None, str | None]:
    """A finer-grained sub-relation code and/or human-readable label the
    source gives beyond *resolved_type*, or (None, None) when there is none.

    Some sources attach a dc:type more specific than their relType
    (plWordnet's relType="diminutive" dc:type="plwn:56", a particular
    diminutive subtype), which relation_type() does not surface since it
    only substitutes dc:type for relType="other".  dc:description (or
    dc:relation, for the one case that names the general relation family
    instead of the specific sub-code -- plWordnet's "unresolved aspect
    orientation" export-compatibility relations) gives a label for it, in
    the source's own language.  A URI-shaped dc:type (own-pt's ontology) is
    another spelling of the type itself, not a finer subtype.

    Args:
        rel: A SynsetRelation or SenseRelation element.
        resolved_type: What relation_type() returned for it.

    Returns:
        (subtype, label), each None when absent.
    """
    raw = dc_attr(rel, 'type')
    subtype = raw if raw and '://' not in raw and raw != resolved_type else None
    label = dc_attr(rel, 'description') or dc_attr(rel, 'relation')
    return subtype, label


def parse_note(note: str | None) -> dict[str, str]:
    """The key=value pairs of a note attribute, split on ';'.

    Cygnet writes its own keys ('offsets', 'merged') after whatever the
    source had (TUFS uses "R=...;F=...", EstWN "@is_primary").  Parts
    without '=' are not keys and are ignored; a repeated key keeps its first
    value, the source's.

    Args:
        note: The note attribute, or None.

    Returns:
        {key: value}.
    """
    pairs: dict[str, str] = {}
    for part in (note or '').split(';'):
        key, sep, value = part.strip().partition('=')
        if sep and key and key not in pairs:
            pairs[key] = value.strip()
    return pairs


def set_note_key(elem: etree._Element, key: str, value: str) -> None:
    """Set key=value in an element's note, after the source's own notes and
    replacing an earlier value of the same key (see parse_note()).

    Args:
        elem: The element.
        key: The key ('offsets', 'merged', 'translated_from').
        value: Its value, without ';'.
    """
    parts = [p.strip() for p in (elem.get('note') or '').split(';')
             if p.strip() and not p.strip().startswith(f'{key}=')]
    parts.append(f'{key}={value}')
    elem.set('note', ';'.join(parts))


def format_offsets(spans) -> str:
    """The value of an 'offsets' note: 'start,end' pairs separated by spaces."""
    return ' '.join(f'{start},{end}' for start, end in spans)


def note_offsets(note: str | None, text: str) -> list[tuple[int, int]]:
    """The spans an Example's note marks as the annotated sense's word.

    'offsets' is a space-separated list of 'start,end' pairs: 0-based code
    point offsets into *text*, end exclusive.  A malformed or out-of-range
    span is dropped.

    Args:
        note: The Example's note attribute.
        text: The Example's text.

    Returns:
        The valid (start, end) spans, in the order written.
    """
    raw = parse_note(note).get('offsets')
    if not raw:
        return []
    spans = []
    for pair in raw.split():
        start, sep, end = pair.partition(',')
        if not sep or not start.isdigit() or not end.isdigit():
            continue
        start_i, end_i = int(start), int(end)
        if start_i < end_i <= len(text):
            spans.append((start_i, end_i))
    return spans

# Maps each forward relation type to its inverse (or itself if symmetric, None if no inverse).
# Used to deduplicate, add missing inverses, and identify canonical direction.
# Aligned with wn.constants.REVERSE_RELATIONS — see https://github.com/goodmami/wn

SENSE_REVERSE_RELATIONS: dict[str, str | None] = {
    # Symmetric
    'antonym':           'antonym',
    'also':              'also',
    'similar':           'similar',
    'derivation':        'derivation',
    'anto_gradable':     'anto_gradable',
    'anto_simple':       'anto_simple',
    'anto_converse':     'anto_converse',
    # Asymmetric
    'domain_topic':      'has_domain_topic',
    'domain_region':     'has_domain_region',
    'exemplifies':       'is_exemplified_by',
    'feminine':          'has_feminine',
    'masculine':         'has_masculine',
    'young':             'has_young',
    'diminutive':        'has_diminutive',
    'augmentative':      'has_augmentative',
    'simple_aspect_ip':  'simple_aspect_pi',
    'secondary_aspect_ip': 'secondary_aspect_pi',
    'metaphor':          'has_metaphor',
    'metonym':           'has_metonym',
    # No inverse
    'pertainym':         None,
    'participle':        None,
    'agent':             None,
    'body_part':         None,
    'by_means_of':       None,
    'destination':       None,
    'event':             None,
    'instrument':        None,
    'location':          None,
    'material':          None,
    'property':          None,
    'result':            None,
    'state':             None,
    'undergoer':         None,
    'uses':              None,
    'vehicle':           None,
    'other':             None,
}

CONCEPT_REVERSE_RELATIONS: dict[str, str | None] = {
    # Taxonomic
    'hypernym':          'hyponym',
    'instance_hypernym': 'instance_hyponym',
    # Meronymy
    'meronym':           'holonym',
    'mero_member':       'holo_member',
    'mero_part':         'holo_part',
    'mero_substance':    'holo_substance',
    'mero_location':     'holo_location',
    'mero_portion':      'holo_portion',
    # Causality / entailment
    'causes':            'is_caused_by',
    'entails':           'is_entailed_by',
    'subevent':          'is_subevent_of',
    # State / manner
    'state_of':          'be_in_state',
    'manner_of':         'in_manner',
    # Domain
    'domain_topic':      'has_domain_topic',
    'domain_region':     'has_domain_region',
    'domain':            'has_domain',
    'exemplifies':       'is_exemplified_by',
    # Classification
    'classifies':        'classified_by',
    'restricts':         'restricted_by',
    # Roles
    'role':              'involved',
    'agent':             'involved_agent',
    'patient':           'involved_patient',
    'result':            'involved_result',
    'instrument':        'involved_instrument',
    'location':          'involved_location',
    'direction':         'involved_direction',
    'target_direction':  'involved_target_direction',
    'source_direction':  'involved_source_direction',
    # Co-roles
    'co_agent_patient':      'co_patient_agent',
    'co_agent_instrument':   'co_instrument_agent',
    'co_agent_result':       'co_result_agent',
    'co_patient_instrument': 'co_instrument_patient',
    'co_result_instrument':  'co_instrument_result',
    # Morphological / gender
    'feminine':          'has_feminine',
    'masculine':         'has_masculine',
    'young':             'has_young',
    'diminutive':        'has_diminutive',
    'augmentative':      'has_augmentative',
    # Aspect (Slavic wordnets)
    'simple_aspect_ip':    'simple_aspect_pi',
    'secondary_aspect_ip': 'secondary_aspect_pi',
    # Figurative
    'metaphor':          'has_metaphor',
    'metonym':           'has_metonym',
    # Pronoun possession (omw-pronoun: relType="other" with dc:type)
    'possessive':        'possessor',
    # Symmetric
    'antonym':           'antonym',
    'similar':           'similar',
    'attribute':         'attribute',
    'eq_synonym':        'eq_synonym',
    'ir_synonym':        'ir_synonym',
    'co_role':           'co_role',
    'also':              'also',
    'anto_gradable':     'anto_gradable',
    'anto_simple':       'anto_simple',
    'anto_converse':     'anto_converse',
    'derivation':        'derivation',
    # No inverse
    'pertainym':         None,
    'participle':        None,
    'constitutive':      None,
    'other':             None,
}

# Forward type -> inverse type, for the types that have one.
INVERSE_SENSE_RELATIONS: dict[str, str] = {
    rel: inv for rel, inv in SENSE_REVERSE_RELATIONS.items() if inv is not None
}
INVERSE_CONCEPT_RELATIONS: dict[str, str] = {
    rel: inv for rel, inv in CONCEPT_REVERSE_RELATIONS.items() if inv is not None
}


def inverse_only_types(reverse: dict[str, str | None]) -> frozenset[str]:
    """The relation types that exist only as the inverse of a forward type.

    'hyponym', 'holo_part' or 'has_feminine' are values of *reverse* but not
    keys: a file that stores relations in the forward direction only never
    writes them, and a reader that implies inverses can regenerate them.

    Args:
        reverse: SENSE_REVERSE_RELATIONS or CONCEPT_REVERSE_RELATIONS.

    Returns:
        The inverse-only type names.
    """
    return frozenset(
        inv for fwd, inv in reverse.items()
        if inv is not None and inv != fwd and inv not in reverse
    )


def symmetric_types(reverse: dict[str, str | None]) -> frozenset[str]:
    """The relation types that are their own inverse ('antonym', 'similar').

    Args:
        reverse: SENSE_REVERSE_RELATIONS or CONCEPT_REVERSE_RELATIONS.

    Returns:
        The symmetric type names.
    """
    return frozenset(fwd for fwd, inv in reverse.items() if inv == fwd)


SENSE_INVERSE_ONLY_TYPES = inverse_only_types(SENSE_REVERSE_RELATIONS)
CONCEPT_INVERSE_ONLY_TYPES = inverse_only_types(CONCEPT_REVERSE_RELATIONS)
SENSE_SYMMETRIC_TYPES = symmetric_types(SENSE_REVERSE_RELATIONS)
CONCEPT_SYMMETRIC_TYPES = symmetric_types(CONCEPT_REVERSE_RELATIONS)
_INVERSE_ONLY = {id(SENSE_REVERSE_RELATIONS): SENSE_INVERSE_ONLY_TYPES,
                 id(CONCEPT_REVERSE_RELATIONS): CONCEPT_INVERSE_ONLY_TYPES}


def forward_of_inverse(reverse: dict[str, str | None]) -> dict[str, str]:
    """Inverse-only type -> its forward type ('hyponym' -> 'hypernym').

    Args:
        reverse: SENSE_REVERSE_RELATIONS or CONCEPT_REVERSE_RELATIONS.

    Returns:
        The mapping, for the inverse-only types (see inverse_only_types()).
    """
    only = inverse_only_types(reverse)
    return {inv: fwd for fwd, inv in reverse.items() if inv in only}


SENSE_FORWARD_OF_INVERSE = forward_of_inverse(SENSE_REVERSE_RELATIONS)
CONCEPT_FORWARD_OF_INVERSE = forward_of_inverse(CONCEPT_REVERSE_RELATIONS)


def canonical_relation(
    rel_type: str, source, target, forward_of: dict[str, str],
) -> tuple[str, object, object]:
    """A relation in the forward direction: an inverse-only type is turned
    round ('A hyponym B' becomes 'B hypernym A'), anything else is kept.

    Args:
        rel_type: The relation type as written.
        source: The source id.
        target: The target id.
        forward_of: SENSE_FORWARD_OF_INVERSE or CONCEPT_FORWARD_OF_INVERSE.

    Returns:
        (type, source, target).
    """
    forward = forward_of.get(rel_type)
    if forward is None:
        return rel_type, source, target
    return forward, target, source
def is_forward_relation(
    rel_type: str, source, target, reverse: dict[str, str | None],
) -> bool:
    """Whether a stored relation is the one copy to write when inverses
    are implied by the reader.

    The database holds both directions of every reversible relation.  A
    file that stores one direction only writes a relation unless its type
    is inverse-only (the other direction carries it), and writes a
    symmetric relation once, from the lower id.  A type the tables do not
    know (a source-specific code such as ``plwn:19``) has no inverse to
    rely on and is written.

    Args:
        rel_type: The relation type as stored.
        source: The source's id, comparable with *target* (rowids, say).
        target: The target's id.
        reverse: SENSE_REVERSE_RELATIONS or CONCEPT_REVERSE_RELATIONS.

    Returns:
        True if this copy should be written.
    """
    inv = reverse.get(rel_type)
    if inv is None:
        only = _INVERSE_ONLY.get(id(reverse))
        return rel_type not in (only if only is not None else inverse_only_types(reverse))
    if inv == rel_type:
        return source < target
    return True


# Default name of the direction-swap config written by
# cygnet_build/steps/00_check_relation_directions.py --write-swap-config, read by the
# cleaner from beside the CILI file.
DIRECTION_SWAP_CONFIG_FILENAME = 'relation_direction_swaps.json'


def load_direction_swap_config(
    path: Path,
) -> tuple[dict[str, frozenset[str]], dict[str, dict[str, dict]]]:
    """Load a direction-swap config written by
    cygnet_build/steps/00_check_relation_directions.py --write-swap-config.

    Several resources' exports have a relation type (sometimes several)
    with source and target systematically swapped relative to every other
    wordnet in Cygnet -- e.g. plWordnet's mero_part/mero_member (925/935
    and 398/398 comparable pairs reversed vs OEWN) or own-pt's hypernym
    (30,496/30,498 reversed). cygnet_build/steps/00_check_relation_directions.py
    finds these automatically by comparing each candidate wordnet's
    relations against OEWN on shared ILI concepts, and writes the
    resources/relation-types that cleared its reversal threshold here
    (including each flagged type's GWA inverse, e.g. mero_part's
    holo_part, which must be swapped alongside it or per-file
    inverse-generation regenerates the original bugged direction from the
    untouched side -- see build_swap_config() in that script).

    Args:
        path: Path to the swap config JSON. Missing is not an error (e.g.
            running the cleaner standalone, without the pre-check step)
            -- it just means nothing gets swapped.

    Returns:
        (swap_sets, stats): swap_sets maps a lexicon id to the relation
        types to swap source/target for; stats maps a lexicon id to
        {relation_type: {reversed, comparable, reversed_share}} for the
        types that were directly measured (not the paired inverse added
        only because its forward type was flagged), for logging.
    """
    if not path.exists():
        return {}, {}
    data = json.loads(path.read_text(encoding='utf-8'))
    swap_sets = {
        lexicon_id: frozenset(
            rel_type for rel_type, info in relations.items() if info.get('swapped')
        )
        for lexicon_id, relations in data.items()
    }
    stats = {
        lexicon_id: {
            rel_type: {k: v for k, v in info.items() if k != 'swapped'}
            for rel_type, info in relations.items()
            if info.get('comparable') is not None
        }
        for lexicon_id, relations in data.items()
    }
    return swap_sets, stats


# A source's own confidenceScore on a Synset, Sense, Definition or relation
# (0-1, 1.0 when unset -- most sources never set it) below this is dropped
# by the cleaner.  A plain cutoff: Estonian puts it on nearly every synset
# with real variance (0.5 vs 1.0), most others only ever report 1.0.
CONFIDENCE_THRESHOLD = 0.6


def below_confidence_threshold(elem: etree.Element) -> bool:
    """True if *elem*'s own confidenceScore (or dc:confidence) is set and
    below CONFIDENCE_THRESHOLD. Unset or unparsable defaults to 1.0 (never
    below threshold) -- most sources never set it at all.
    """
    raw = elem.get('confidenceScore') or dc_attr(elem, 'confidence')
    if not raw:
        return False
    try:
        return float(raw) < CONFIDENCE_THRESHOLD
    except ValueError:
        return False

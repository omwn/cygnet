"""Support for multi-lexicon releases linked by a shared 'mul' concept lexicon.

Some releases (e.g. omw-pronoun, kindiv) bundle one concepts lexicon with
language="mul" — unlexicalized synsets carrying the definitions and the
hierarchy — and one lexicon per language.  Each synset's dc:identifier links
it to its concept, since most concepts have no ILI yet.  They are listed in
wordnets.toml under the key 'mul'.

A wordnet outside such a release can name the same concepts: a synset of
any other wordnet in the build whose dc:identifier is that of a concept
joins it when the wordnets are merged (cygnet_build.merge.shared_concept_ids()).
So a release may hold the concepts alone (e.g. omw-ntumc), with the words
in each language's own wordnet.

This module also holds the language-code fix-ups shared by all sources.
"""
import gzip
import lzma
import re
from dataclasses import dataclass
from pathlib import Path

import langcodes
from lxml import etree

# What an ILI looks like.  WN-LMF's ili="in" ("propose a new ILI") and ""
# mean the synset has none, as does anything else that is not an ILI.
ILI_RE = re.compile(r'i[0-9]+')


def ili_or_none(value: str | None) -> str | None:
    """*value* if it is an ILI (``i`` and digits, nothing around them),
    else None: '', 'in', whitespace or any other junk means no ILI."""
    return value if value and ILI_RE.fullmatch(value) else None


def is_junk_ili(value: str | None) -> bool:
    """True for an ili attribute that is neither an ILI nor one of WN-LMF's
    two ways of saying there is none ('' and 'in')."""
    return value not in (None, '', 'in') and ili_or_none(value) is None


DC_NAMESPACES = (
    "https://globalwordnet.github.io/schemas/dc/",
    "http://globalwordnet.github.io/schemas/dc/",
    "http://purl.org/dc/elements/1.1/",
)

# Codes that sources use but that are wrong; corrected when a file is read.
# Remove an entry once the source is fixed upstream.
LANGUAGE_FIXES: dict[str, str] = {
    "ua": "uk",  # Ukrajinet: 'ua' is the country code, Ukrainian is 'uk'
}

# Codes that name the same language as a different code, beyond what
# langcodes' macrolanguage normalisation already catches (arb~ar, cmn~zh,
# zsm~ms, tsn~tn, tl~fil, ...).
LANGUAGE_ALIASES: dict[str, str] = {
    "no": "nb",  # Norwegian macrolanguage; Cygnet's Norwegian wordnet is Bokmål
}


@dataclass(frozen=True)
class SharedConcepts:
    """Concept identity shared across the lexicons of one release.

    Attributes:
        concepts: dc:identifier -> ILI, or None when the concept has none
        role: 'concepts' for the mul lexicon, 'member' for a language lexicon
    """

    concepts: dict[str, str | None]
    role: str


@dataclass(frozen=True)
class LexiconHeader:
    """Identifying attributes of a file's first Lexicon."""

    id: str | None
    version: str | None
    language: str | None


def fix_language(code: str | None) -> str | None:
    """Correct a known-bad language code.

    Args:
        code: Language code as given by the source

    Returns:
        The corrected code (unchanged if it is not a known error)
    """
    return LANGUAGE_FIXES.get(code, code)


def language_problem(code: str | None) -> str | None:
    """Say why a language code cannot be used, or None if it can.

    'mul' (the concepts lexicon of a multi-lexicon release) is accepted.

    Args:
        code: Language code, after fix_language

    Returns:
        'missing', 'invalid' or 'private use', or None for a usable code
    """
    if not code:
        return "missing"
    if code == "mul":
        return None
    if not langcodes.tag_is_valid(code):
        return "invalid"
    primary = code.split("-")[0].lower()
    if primary == "x" or "qaa" <= primary <= "qtz":
        return "private use"
    return None


def _language_key(code: str) -> tuple[str, str | None]:
    """Reduce a code to (macrolanguage-normalised language, script)."""
    code = LANGUAGE_ALIASES.get(code, code)
    tag = langcodes.Language.get(langcodes.standardize_tag(code, macro=True))
    return tag.language, tag.script


def base_language(code: str) -> str:
    """The base language of a language tag, as the build, the NLP models and
    the maps all name it.

    Models are named by a bare two-letter code where there is one, and by
    the macrolanguage: 'arb' -> 'ar', 'cmn-Hans' -> 'zh', 'zsm' -> 'ms';
    and 'no' is Bokmal, 'nb' (LANGUAGE_ALIASES).

    Args:
        code: A BCP 47 language tag, as on a Lexicon.

    Returns:
        The language subtag; *code* itself if it is not a valid tag.
    """
    try:
        return _language_key(code)[0] or code
    except (ValueError, AttributeError):
        return code


def match_language(code: str, known: set[str]) -> str | None:
    """Find the code under which a language is already known.

    A match needs the same language after macrolanguage normalisation and,
    when both codes give a script, the same script (so cmn-Hant does not
    match cmn-Hans).  Varieties stay distinct (apc does not match arb).

    Args:
        code: Language code to look up
        known: Codes already present in the build

    Returns:
        The matching known code (an exact match first, otherwise the
        shortest candidate), or None if the language is not known
    """
    if code in known:
        return code
    lang, script = _language_key(code)
    candidates = []
    for k in known:
        k_lang, k_script = _language_key(k)
        same_script = script is None or k_script is None or script == k_script
        if k_lang == lang and same_script:
            candidates.append(k)
    return min(candidates, key=lambda k: (len(k), k)) if candidates else None


def url_stem(url: str) -> str:
    """The file-name prefix of the wordnet a download URL provides.

    Args:
        url: A source URL from wordnets.toml.

    Returns:
        The archive or file name without extension or version, e.g.
        ``omw-kin`` for ``.../omw-kin-0.1.tar.xz``.
    """
    name = url.split("?")[0].rstrip("/").split("/")[-1]
    for ext in (".tar.xz", ".tar.gz", ".tar.bz2", ".zip", ".xz", ".gz"):
        if name.endswith(ext):
            name = name[: -len(ext)]
            break
    name = name.removesuffix(".xml").removesuffix(".cyg")
    return re.sub(r"[-_]\d[\d.]*$", "", name)


def open_xml(path: Path | str):
    """Open a possibly compressed (.gz or .xz) XML file for binary reading.

    Args:
        path: The file to open.

    Returns:
        A binary file object.
    """
    name = str(path)
    if name.endswith(".gz"):
        return gzip.open(path, "rb")
    if name.endswith(".xz"):
        return lzma.open(path, "rb")
    return open(path, "rb")


def read_lexicon_header(path: Path) -> LexiconHeader:
    """Read the first Lexicon's id, version and language without a full parse.

    Args:
        path: LMF XML file (.xml, .xml.gz or .xml.xz)

    Returns:
        The header; fields are None if no Lexicon is found
    """
    with open_xml(path) as f:
        for _event, elem in etree.iterparse(f, events=("start",), load_dtd=False,
                                            no_network=True, resolve_entities=False):
            if etree.QName(elem).localname == "Lexicon":
                return LexiconHeader(elem.get("id"), elem.get("version"),
                                     elem.get("language"))
    return LexiconHeader(None, None, None)


def dc_attr(elem: etree._Element, name: str) -> str | None:
    """Return an element's dc:<name> attribute, whatever the dc namespace.

    Args:
        elem: An LMF element
        name: Dublin Core term, e.g. 'identifier' or 'type'

    Returns:
        The attribute value, or None if absent or empty
    """
    for ns in DC_NAMESPACES:
        value = elem.get(f"{{{ns}}}{name}")
        if value:
            return value
    return None


def dc_identifier(elem: etree._Element) -> str | None:
    """Return an element's dc:identifier attribute, whatever the dc namespace."""
    return dc_attr(elem, "identifier")


def encode_for_xml_id(text: str) -> str:
    """Encode a string as an XML-ID-safe key, one-to-one.

    ASCII letters and digits pass through; every other character becomes
    xHHHH (its 4-digit uppercase hex code point).

    Args:
        text: Any Unicode string

    Returns:
        The encoded string
    """
    if text.isascii() and text.isalnum():
        return text
    return "".join(
        c if c.isascii() and c.isalnum() else f"x{ord(c):04X}" for c in text
    )


def build_concept_map(path: Path) -> dict[str, str | None]:
    """Map each concept's dc:identifier to its ILI.

    Args:
        path: The concepts (language="mul") lexicon file

    Returns:
        dc:identifier -> ILI, or None for '', 'in' or any other value that
        is not an ILI (ili_or_none())
    """
    with open_xml(path) as f:
        root = etree.parse(f).getroot()
    lexicon = next(e for e in root.iter() if etree.QName(e).localname == "Lexicon")
    concepts: dict[str, str | None] = {}
    for synset in lexicon.iter("Synset"):
        ident = dc_identifier(synset)
        if ident is not None:
            concepts[ident] = ili_or_none(synset.get("ili"))
    return concepts

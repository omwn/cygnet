"""Reading ``wordnets.toml``, the list of wordnets a build takes.

The file is a flat list of ``[[wordnet]]`` tables::

    [[wordnet]]
    url = "https://en-word.net/static/english-wordnet-2025-plus.xml.gz"
    gloss_language = "en"

    [[wordnet]]
    url = "https://example.org/somewn-1.0.xml.gz"
    gloss_language = "fi"
    truncated_suffixes = ["...", "…"]

Keys of a table:

``url``
    Where the wordnet is downloaded from: a WN-LMF file (``.xml``,
    ``.xml.gz``, ``.xml.xz``), an archive holding one or more, a ``.cyg``
    file (``.cyg``, ``.cyg.gz``, ``.cyg.xz``), or a ``file://`` path to any
    of them.  Required.
``gloss_language``
    Where the language of the source's glosses (WN-LMF ``Definition``)
    comes from.  Required, and set by hand.  Either:

    * ``"labelled"``: the source labels every ``Definition`` itself
      (a valid ``language`` attribute on each), and the labels are used.
      A ``Definition`` without one, or with one that cannot be made valid,
      is an error: cleaning the source fails, naming it.
    * a language code: the language of the Definitions the source
      leaves unlabelled (and of those whose label cannot be made valid).
      A valid label the source gives always wins.  Many wordnets give
      English glosses (copied from PWN, or written in English) without
      saying so, and the lexicon's language would be wrong for them.  The
      code is made canonical (cygnet_build.languages); ``mul`` is refused.

    The cleaning log counts, per language, the glosses whose language came
    from the source's label and those that came from ``gloss_language``.
    A ``.cyg`` source's glosses already carry their language, so there it
    is checked but not used.
``language``
    A language code to use instead of the one the source gives, for a
    source whose code is wrong.  Optional.
``truncated_suffixes``
    Endings that mark a gloss the source cut short; such glosses are
    written with ``truncated="true"``.  Optional.
``drop_relations``
    Relation types to leave out of the source, as it writes them (the
    WN-LMF ``relType``, or the ``dc:type`` of an ``other``): for a source
    that uses a relation for something else than its name means
    (plWordNet's ``attribute`` joins nouns to adjectives that describe
    them, not adjectives to the property they are a value of).  The
    cleaning log counts what was left out.  Optional.
``publications``
    The keys (in ``publications.bib``) of what to cite for the source, the
    main one first.  Optional.  Step 1 records them with the lexicons it
    finds in the source (``sources.json``), and Step 5 gives them to those
    resources in the site's data; the databases do not have them.

A ``[[resource]]`` table gives the ``publications`` of a resource that is not
downloaded from here (CILI, GlossTag), by its
``code``, the id the site lists it under.

Languages are read from the files themselves, and a multi-lexicon release
(one concepts lexicon with language ``mul`` and one lexicon per language)
is recognised from its contents.

The older format, one key per language with a list of URLs
(``en = ["https://..."]``, with ``mul`` for the multi-lexicon releases),
is still read, with a deprecation warning, so that downstream sites whose
copies use it keep building.  It cannot give ``gloss_language``: its
glosses without a language of their own take their lexicon's, as before.
"""

from __future__ import annotations

import sys
import tomllib
import warnings
from dataclasses import dataclass
from pathlib import Path

from cygnet_build.languages import LanguageCodeError, normalise_language

# The key of the older format's multi-lexicon releases.
OLD_MUL_KEY = 'mul'
# gloss_language for a source that labels the language of every gloss itself.
LABELLED = 'labelled'
_KEYS = {'url', 'gloss_language', 'language', 'truncated_suffixes', 'drop_relations',
         'publications'}
_RESOURCE_KEYS = {'code', 'publications'}


@dataclass(frozen=True)
class WordnetSource:
    """One entry of wordnets.toml.

    Attributes:
        url: The download URL or file:// path.
        gloss_language: LABELLED (the source labels every gloss), or the
            canonical language code of the source's glosses that give
            none; None only in the old format, where they take their
            lexicon's.
        language: A language code overriding the source's, or None.
        truncated_suffixes: Endings of glosses the source cut short.
        drop_relations: Relation types of the source to leave out.
        old_key: The language key an entry of the older format is listed
            under ('mul' for a multi-lexicon release); None in the new one.
        publications: Keys of publications.bib to cite for it.
    """

    url: str
    gloss_language: str | None = None
    language: str | None = None
    truncated_suffixes: tuple[str, ...] = ()
    drop_relations: frozenset[str] = frozenset()
    old_key: str | None = None
    publications: tuple[str, ...] = ()


def parse_wordnets(text: str, name: str = 'wordnets.toml') -> list[WordnetSource]:
    """The entries of a wordnets.toml text, in file order.

    Args:
        text: The TOML text.
        name: The file name, for messages.

    Returns:
        One WordnetSource per URL.

    Raises:
        ValueError: For an entry without a URL or with an unknown key, or
            without a valid gloss_language.
    """
    data = tomllib.loads(text)
    if 'wordnet' in data and isinstance(data['wordnet'], list):
        sources = []
        for i, entry in enumerate(data['wordnet'], 1):
            unknown = set(entry) - _KEYS
            if unknown:
                raise ValueError(f'{name}: wordnet {i} has unknown keys {sorted(unknown)}')
            url = entry.get('url')
            if not isinstance(url, str) or not url:
                raise ValueError(f'{name}: wordnet {i} has no url')
            gloss_language = _gloss_language(entry.get('gloss_language'),
                                             f'{name}: wordnet {i} ({url})')
            suffixes = entry.get('truncated_suffixes', [])
            if isinstance(suffixes, str) or not all(isinstance(s, str) and s for s in suffixes):
                raise ValueError(f'{name}: wordnet {i}: truncated_suffixes must be a list of strings')
            dropped = entry.get('drop_relations', [])
            if isinstance(dropped, str) or not all(isinstance(r, str) and r for r in dropped):
                raise ValueError(f'{name}: wordnet {i}: drop_relations must be a list of strings')
            sources.append(WordnetSource(url, gloss_language, entry.get('language'),
                                         tuple(suffixes), frozenset(dropped),
                                         publications=_publications(
                                             entry, f'{name}: wordnet {i} ({url})')))
        others = set(data) - {'wordnet', 'resource'}
        if others:
            raise ValueError(f'{name}: unexpected keys beside [[wordnet]]: {sorted(others)}')
        return sources
    if not data:
        return []
    message = (f'{name} uses the old by-language format (en = [...]); '
               'convert it to a list of [[wordnet]] tables (see cygnet_build/wordnets.py)')
    warnings.warn(message, DeprecationWarning, stacklevel=2)
    print(f'  Warning: {message}', file=sys.stderr)
    sources = []
    for key, urls in data.items():
        if isinstance(urls, str):
            urls = [urls]
        for url in urls:
            sources.append(WordnetSource(url, old_key=key))
    return sources


def _publications(entry: dict, where: str) -> tuple[str, ...]:
    """The publications of a [[wordnet]] or [[resource]] table.

    Raises:
        ValueError: If they are not a list of keys.
    """
    keys = entry.get('publications', [])
    if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
        raise ValueError(f'{where}: publications must be a list of keys of publications.bib')
    return tuple(keys)


def resource_publications(text: str, name: str = 'wordnets.toml') -> dict[str, tuple[str, ...]]:
    """The publications of the [[resource]] tables of a wordnets.toml text,
    by code.

    Raises:
        ValueError: For a table with an unknown key or no code, or a code
            given twice.
    """
    found: dict[str, tuple[str, ...]] = {}
    for i, entry in enumerate(tomllib.loads(text).get('resource', []), 1):
        where = f'{name}: resource {i}'
        unknown = set(entry) - _RESOURCE_KEYS
        if unknown:
            raise ValueError(f'{where} has unknown keys {sorted(unknown)}')
        code = entry.get('code')
        if not isinstance(code, str) or not code:
            raise ValueError(f'{where} has no code')
        if code in found:
            raise ValueError(f'{name}: resource {code!r} is given twice')
        found[code] = _publications(entry, where)
    return found


def _gloss_language(code: object, where: str) -> str:
    """The canonical form of a wordnet's gloss_language: LABELLED, or a
    canonical language code.

    Raises:
        ValueError: If it is missing, not "labelled" or a valid language
            code, or 'mul'.
    """
    if code is None:
        raise ValueError(f'{where} has no gloss_language (the language of its glosses '
                         'that give none, e.g. gloss_language = "en", or "labelled" '
                         'if the source labels every gloss)')
    if not isinstance(code, str):
        raise ValueError(f'{where}: gloss_language must be a language code or '
                         f'"{LABELLED}", not {code!r}')
    if code == LABELLED:
        return LABELLED
    try:
        canonical = normalise_language(code)
    except LanguageCodeError as exc:
        raise ValueError(f'{where}: gloss_language: {exc}') from exc
    if canonical == 'mul':
        raise ValueError(f'{where}: gloss_language cannot be "mul": give the glosses\' language')
    return canonical


def load_wordnets(path: Path | str) -> list[WordnetSource]:
    """The entries of a wordnets.toml file (see parse_wordnets())."""
    path = Path(path)
    return parse_wordnets(path.read_text(encoding='utf-8'), path.name)


def wordnet_urls(path: Path | str) -> list[str]:
    """Every URL of a wordnets.toml file, sorted, each once."""
    return sorted({source.url for source in load_wordnets(path)})

"""Reading ``wordnets.toml``, the list of wordnets a build takes.

The file is a flat list of ``[[wordnet]]`` tables::

    [[wordnet]]
    url = "https://en-word.net/static/english-wordnet-2025-plus.xml.gz"

    [[wordnet]]
    url = "https://example.org/somewn-1.0.xml.gz"
    truncated_suffixes = ["...", "…"]

Keys of a table:

``url``
    Where the wordnet is downloaded from: a WN-LMF file (``.xml``,
    ``.xml.gz``, ``.xml.xz``), an archive holding one or more, a ``.cyg``
    file (``.cyg``, ``.cyg.gz``, ``.cyg.xz``), or a ``file://`` path to any
    of them.  Required.
``language``
    A language code to use instead of the one the source gives, for a
    source whose code is wrong.  Optional.
``truncated_suffixes``
    Endings that mark a gloss the source cut short; such glosses are
    written with ``truncated="true"``.  Optional.

Languages are read from the files themselves, and a multi-lexicon release
(one concepts lexicon with language ``mul`` and one lexicon per language)
is recognised from its contents.

The older format, one key per language with a list of URLs
(``en = ["https://..."]``, with ``mul`` for the multi-lexicon releases),
is still read, with a deprecation warning, so that downstream sites whose
copies use it keep building.
"""

from __future__ import annotations

import sys
import tomllib
import warnings
from dataclasses import dataclass
from pathlib import Path

# The key of the older format's multi-lexicon releases.
OLD_MUL_KEY = 'mul'
_KEYS = {'url', 'language', 'truncated_suffixes'}


@dataclass(frozen=True)
class WordnetSource:
    """One entry of wordnets.toml.

    Attributes:
        url: The download URL or file:// path.
        language: A language code overriding the source's, or None.
        truncated_suffixes: Endings of glosses the source cut short.
        old_key: The language key an entry of the older format is listed
            under ('mul' for a multi-lexicon release); None in the new one.
    """

    url: str
    language: str | None = None
    truncated_suffixes: tuple[str, ...] = ()
    old_key: str | None = None


def parse_wordnets(text: str, name: str = 'wordnets.toml') -> list[WordnetSource]:
    """The entries of a wordnets.toml text, in file order.

    Args:
        text: The TOML text.
        name: The file name, for messages.

    Returns:
        One WordnetSource per URL.

    Raises:
        ValueError: For an entry without a URL or with an unknown key.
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
            suffixes = entry.get('truncated_suffixes', [])
            if isinstance(suffixes, str) or not all(isinstance(s, str) and s for s in suffixes):
                raise ValueError(f'{name}: wordnet {i}: truncated_suffixes must be a list of strings')
            sources.append(WordnetSource(url, entry.get('language'), tuple(suffixes)))
        others = set(data) - {'wordnet'}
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


def load_wordnets(path: Path | str) -> list[WordnetSource]:
    """The entries of a wordnets.toml file (see parse_wordnets())."""
    path = Path(path)
    return parse_wordnets(path.read_text(encoding='utf-8'), path.name)


def wordnet_urls(path: Path | str) -> list[str]:
    """Every URL of a wordnets.toml file, sorted, each once."""
    return sorted({source.url for source in load_wordnets(path)})

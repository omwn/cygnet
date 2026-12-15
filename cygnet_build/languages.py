"""Canonical language codes for the ``.cyg`` files.

One rule, applied to every code a ``.cyg`` file carries (the resource's,
each lexeme's and each gloss's):

1. the known fixes of :data:`cygnet_build.multilex.LANGUAGE_FIXES` and
   :data:`cygnet_build.multilex.LANGUAGE_ALIASES` (``ua`` -> ``uk``,
   ``no`` -> ``nb``);
2. the BCP 47 canonical form as ``langcodes`` gives it with macrolanguage
   folding (``langcodes.standardize_tag(code, macro=True)``): an individual
   language is written as its macrolanguage where CLDR says that is the
   usual name (``arb`` -> ``ar``, ``cmn`` -> ``zh``, ``zsm`` -> ``ms``,
   ``tsn`` -> ``tn``, ``khk`` -> ``mn``, ``kmr`` -> ``ku``), deprecated
   codes are replaced (``tl`` -> ``fil``), and an individual language that
   is its own usual name keeps its code (``yue``, ``apc``, ``ckb``);
3. a script subtag that is the language's likely script (CLDR likely
   subtags) is dropped: ``cmn-Hans`` -> ``zh``, ``yue-Hant`` -> ``yue``,
   ``ja-Jpan`` -> ``ja``, while ``zh-Hant`` and ``sr-Latn`` keep theirs.
   Region subtags are kept (``pt-BR``, ``fa-AF``).

``mul`` (the concepts lexicon of a multi-lexicon release) is kept as is.

So a bare code always means the language in its usual script, and a
subtag is written only when it says something the bare code does not:
``zh`` beside ``zh-Hant`` is two varieties, not two levels.

:func:`check_language_levels` checks a whole build's codes: every code in
the canonical form above (never ``cmn`` or ``zh-Hans``, which a source
``.cyg`` file could carry, since those are not cleaned), and no individual
language beside the macrolanguage it folds into (never ``cmn`` and ``zh``
together).
"""

from __future__ import annotations

from collections.abc import Iterable

import langcodes
from langcodes.data_dicts import NORMALIZED_MACROLANGUAGES

from cygnet_build.multilex import LANGUAGE_ALIASES, LANGUAGE_FIXES, language_problem


class LanguageCodeError(ValueError):
    """A language code that cannot be made a valid BCP 47 tag."""


class LanguageLevelError(ValueError):
    """The language codes of a build are not all at the same level."""


def _likely_script(language: str) -> str | None:
    """The script CLDR's likely subtags give a bare language subtag."""
    return langcodes.Language.get(language).maximize().script


def normalise_language(code: str | None) -> str:
    """The canonical form of a language code (see the module docstring).

    Args:
        code: The code as a source gives it.

    Returns:
        The canonical code.

    Raises:
        LanguageCodeError: If the code is missing, invalid or private-use.
    """
    if code is not None:
        code = code.strip()
    code = LANGUAGE_FIXES.get(code, code)
    code = LANGUAGE_ALIASES.get(code, code)
    problem = language_problem(code)
    if problem:
        raise LanguageCodeError(f'{problem} language code {code!r}')
    if code == 'mul':
        return code
    tag = langcodes.Language.get(langcodes.standardize_tag(code, macro=True))
    if tag.script and tag.language and _likely_script(tag.language) == tag.script:
        tag = tag.update_dict({'script': None})
    result = tag.to_tag()
    if not langcodes.tag_is_valid(result):
        raise LanguageCodeError(f'invalid language code {code!r}')
    return result


def check_language_levels(codes: Iterable[str]) -> list[str]:
    """What is wrong with the language codes of a build, if anything.

    Args:
        codes: Every language code the build's ``.cyg`` files carry.

    Returns:
        One message per problem; empty if the codes are consistent:
        * an individual language beside its macrolanguage (``cmn`` and
          ``zh``), or one not written as its macrolanguage at all;
        * a code not in canonical form (``zh-Hans``, whose script is the
          one a bare ``zh`` implies; ``tl`` for ``fil``).
    """
    problems: list[str] = []
    codes = sorted(set(codes) - {'mul'})
    for code in codes:
        try:
            tag = langcodes.Language.get(code)
        except (ValueError, LookupError):
            problems.append(f'{code!r} is not a valid language tag')
            continue
        language = tag.language or code
        macro = NORMALIZED_MACROLANGUAGES.get(language)
        if macro is not None:
            beside = [c for c in codes if c.split('-')[0] == macro]
            if beside:
                problems.append(f'{code!r} is an individual language of {macro!r}, '
                                f'which the build also has ({", ".join(beside)})')
            else:
                problems.append(f'{code!r} should be written as its macrolanguage {macro!r}')
            continue
        try:
            canonical = normalise_language(code)
        except LanguageCodeError as exc:
            problems.append(str(exc))
            continue
        if canonical != code:
            problems.append(f'{code!r} is not in canonical form ({canonical!r})')
    return problems


def assert_language_levels(codes: Iterable[str]) -> None:
    """Stop if the build's language codes are not all at the same level.

    Args:
        codes: Every language code the build's ``.cyg`` files carry.

    Raises:
        LanguageLevelError: Naming every problem check_language_levels()
            finds.
    """
    problems = check_language_levels(codes)
    if problems:
        raise LanguageLevelError('language codes are not at one level: ' + '; '.join(problems))

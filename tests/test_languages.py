"""Tests for cygnet_build/languages.py: canonical language codes for .cyg files."""

import pytest

from cygnet_build.languages import (
    LanguageCodeError,
    LanguageLevelError,
    assert_language_levels,
    check_language_levels,
    normalise_language,
)


@pytest.mark.parametrize('code, expected', [
    # individual languages written as their macrolanguage
    ('arb', 'ar'), ('cmn', 'zh'), ('zsm', 'ms'), ('tsn', 'tn'), ('kmr', 'ku'),
    # the likely script is dropped, any other kept
    ('cmn-Hans', 'zh'), ('cmn-Hant', 'zh-Hant'), ('yue-Hant', 'yue'), ('ja-Jpan', 'ja'),
    ('en-Latn', 'en'), ('sr-Latn', 'sr-Latn'),
    # deprecated codes and the known fixes
    ('tl', 'fil'), ('fil', 'fil'), ('no', 'nb'), ('ua', 'uk'), ('sh', 'sr-Latn'),
    # individual languages that are their own usual name, and regions
    ('yue', 'yue'), ('apc', 'apc'), ('ckb', 'ckb'), ('pt-BR', 'pt-BR'), ('fa-AF', 'fa-AF'),
    ('en', 'en'), (' en ', 'en'), ('mul', 'mul'),
])
def test_normalise(code, expected):
    assert normalise_language(code) == expected


@pytest.mark.parametrize('code', ['arb', 'cmn-Hant', 'tl', 'sh', 'pt-BR', 'fa-AF', 'zh'])
def test_normal_form_is_stable(code):
    once = normalise_language(code)
    assert normalise_language(once) == once


@pytest.mark.parametrize('code', [None, '', 'xx', 'qgu', 'qaa', 'x-foo', 'English', 'obj'])
def test_invalid_codes_are_refused(code):
    with pytest.raises(LanguageCodeError):
        normalise_language(code)


@pytest.mark.parametrize('codes', [
    ['en', 'ar', 'zh', 'zh-Hant', 'fa', 'fa-AF', 'mul', 'yue', 'fil'],
    [],
])
def test_consistent_codes_pass(codes):
    assert check_language_levels(codes) == []
    assert_language_levels(codes)


@pytest.mark.parametrize('codes, culprit', [
    (['zh', 'cmn'], "'cmn'"),             # individual language beside its macrolanguage
    (['arb'], "'arb'"),                   # not written as its macrolanguage
    (['zh-Hans', 'zh-Hant'], "'zh-Hans'"),  # likely script spelled out
    (['tl'], "'tl'"),                     # deprecated
])
def test_off_level_codes_are_reported(codes, culprit):
    problems = check_language_levels(codes)
    assert problems and any(culprit in p for p in problems)
    with pytest.raises(LanguageLevelError, match=culprit):
        assert_language_levels(codes)

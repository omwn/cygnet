"""Tests for cygnet_build/wordnets.py: reading wordnets.toml."""

from pathlib import Path

import pytest

from cygnet_build.wordnets import (LABELLED, WordnetSource, load_wordnets, parse_wordnets,
                                   resource_publications, wordnet_urls)

_REPO_TOML = Path(__file__).parent.parent / 'wordnets.toml'


def test_new_format():
    text = '''
[[wordnet]]
url = "https://example.org/a-1.0.xml.gz"
gloss_language = "en"

[[wordnet]]
url = "https://example.org/b.tar.xz"
gloss_language = "apc"
language = "apc"
truncated_suffixes = ["...", "…"]

[[wordnet]]
url = "file:///data/c.cyg.xz"
gloss_language = "cmn-Hans"
'''
    assert parse_wordnets(text) == [
        WordnetSource('https://example.org/a-1.0.xml.gz', 'en'),
        WordnetSource('https://example.org/b.tar.xz', 'apc', 'apc', ('...', '…')),
        WordnetSource('file:///data/c.cyg.xz', 'zh'),      # made canonical
    ]


def test_drop_relations():
    text = '[[wordnet]]\nurl = "u"\ngloss_language = "pl"\ndrop_relations = ["attribute"]\n'
    (source,) = parse_wordnets(text)
    assert source.drop_relations == frozenset({'attribute'})


def test_the_repos_plwordnet_drops_its_attribute_links():
    plwn = [s for s in load_wordnets(_REPO_TOML) if 'plwordnet' in s.url]
    assert [s.drop_relations for s in plwn] == [frozenset({'attribute'})]


def test_old_format_is_read_with_a_warning(capsys):
    text = 'en = ["https://example.org/a.xml"]\nmul = ["https://example.org/kin.tar.xz"]\n'
    with pytest.warns(DeprecationWarning, match='old by-language format'):
        sources = parse_wordnets(text)
    assert sources == [WordnetSource('https://example.org/a.xml', old_key='en'),
                       WordnetSource('https://example.org/kin.tar.xz', old_key='mul')]
    assert 'Warning' in capsys.readouterr().err


@pytest.mark.parametrize('text, message', [
    ('[[wordnet]]\nlanguage = "en"\n', 'no url'),
    ('[[wordnet]]\nurl = "u"\nlang = "en"\n', 'unknown keys'),
    ('[[wordnet]]\nurl = "u"\ngloss_language = "en"\ntruncated_suffixes = "..."\n',
     'list of strings'),
    ('x = 1\n[[wordnet]]\nurl = "u"\ngloss_language = "en"\n', 'unexpected keys'),
    ('[[wordnet]]\nurl = "u"\ngloss_language = "en"\ndrop_relations = "attribute"\n',
     'drop_relations must be a list of strings'),
])
def test_bad_entries_are_refused(text, message):
    with pytest.raises(ValueError, match=message):
        parse_wordnets(text)


@pytest.mark.parametrize('entry, message', [
    ('', 'has no gloss_language'),
    ('gloss_language = "xx-not-a-code!"\n', 'gloss_language: invalid language code'),
    ('gloss_language = "qaa"\n', 'gloss_language: private use'),
    ('gloss_language = "mul"\n', 'cannot be "mul"'),
    ('gloss_language = 1\n', 'must be a language code'),
])
def test_gloss_language_is_required_and_valid(entry, message):
    """Every [[wordnet]] must say what language its unmarked glosses are
    in; the error names the wordnet."""
    text = ('[[wordnet]]\nurl = "https://example.org/a.xml"\ngloss_language = "en"\n\n'
            '[[wordnet]]\nurl = "https://example.org/finn.xml"\n' + entry)
    with pytest.raises(ValueError, match=message) as info:
        parse_wordnets(text)
    assert 'wordnet 2 (https://example.org/finn.xml)' in str(info.value)


def test_gloss_language_labelled():
    """gloss_language = "labelled": the source labels every gloss itself."""
    [source] = parse_wordnets('[[wordnet]]\nurl = "https://example.org/a.xml"\n'
                              'gloss_language = "labelled"\n')
    assert source.gloss_language == LABELLED == 'labelled'


def test_old_format_has_no_gloss_language():
    """The old format cannot say: its glosses take their lexicon's language."""
    with pytest.warns(DeprecationWarning):
        sources = parse_wordnets('fi = ["https://example.org/finn.xml"]\n')
    assert sources[0].gloss_language is None


def test_empty_file():
    assert parse_wordnets('# nothing yet\n') == []


def test_repository_file_is_in_the_new_format(recwarn):
    sources = load_wordnets(_REPO_TOML)
    assert not [w for w in recwarn if w.category is DeprecationWarning]
    assert len(sources) > 50
    assert all(s.old_key is None for s in sources)
    assert len(wordnet_urls(_REPO_TOML)) == len(sources)    # no URL twice
    # DanNet's own WN-LMF release replaces OMW Danish, its "…" glosses truncated
    dannet = [s for s in sources if 'dannet-wn-lmf' in s.url]
    assert len(dannet) == 1 and set(dannet[0].truncated_suffixes) == {'...', '…'}
    assert not any('omw-da-' in s.url for s in sources)
    # Every entry says what its unmarked glosses are in; the wordnets whose
    # glosses are English (from a language-ID survey) say "en"
    assert all(s.gloss_language for s in sources)
    gloss = {s.url.split('/')[-1]: s.gloss_language for s in sources}
    for name in ('english-wordnet-2025-plus.xml.gz', 'FinnishWordNet.xml.xz', 'odwn_cili.xml',
                 'LatinWordNet.xml.xz', 'LatinWordNet_revised.xml.xz',
                 'AncientGreekWordNet.xml.xz', 'sga-wordnet-0.1.xml.gz'):
        assert gloss[name] == 'en', name
    assert all(lang == 'en' for name, lang in gloss.items() if name.startswith('tufs-'))
    assert gloss['wnja-2.1.tar.xz'] == 'ja'
    assert gloss['dannet-wn-lmf.xml.gz'] == 'da'

    # Sources that label every Definition themselves (a survey of the
    # downloaded files, December 2026) say "labelled"; partly labelled ones
    # give the language of the rest
    for name in ('estwn-et-2.7.0.xml?inline=false', 'hmnont.xml.gz',
                 'open_slovene_wordnet_1.0.zip', 'omw-kin-0.2.tar.xz',
                 'omw-pronoun-0.2.1.tar.xz'):
        assert gloss[name] == LABELLED, name
    for name, lang in (('cow-1.1.tar.xz', 'zh'), ('wnb-id-1.5.tar.xz', 'id'),
                       ('wnb-zsm-1.5.tar.xz', 'ms')):
        assert gloss[name] == lang, name


def test_publications():
    text = ('[[wordnet]]\nurl = "https://example.org/a.xml"\ngloss_language = "en"\n'
            'publications = ["bond2013linking", "bond2012survey"]\n'
            '[[resource]]\ncode = "cili"\npublications = ["bond2016cili"]\n')
    [source] = parse_wordnets(text)
    assert source.publications == ('bond2013linking', 'bond2012survey')
    assert resource_publications(text) == {'cili': ('bond2016cili',)}


def test_publications_must_be_a_list():
    with pytest.raises(ValueError, match='list of keys'):
        parse_wordnets('[[wordnet]]\nurl = "u"\ngloss_language = "en"\n'
                       'publications = "bond2013linking"\n')


@pytest.mark.parametrize('text, problem', [
    ('[[resource]]\npublications = ["bond2016cili"]\n', 'no code'),
    ('[[resource]]\ncode = "cili"\nurl = "u"\n', 'unknown keys'),
    ('[[resource]]\ncode = "cili"\n[[resource]]\ncode = "cili"\n', 'twice'),
])
def test_bad_resources(text, problem):
    with pytest.raises(ValueError, match=problem):
        resource_publications(text)


def test_only_known_wordnets_have_no_publication():
    """These have none that could be found; any other new entry needs one."""
    without = {s.url.split('/')[-1] for s in load_wordnets(_REPO_TOML) if not s.publications}
    assert without == {'OAfrikaansNet.xml', 'wnmow-0.1.3.tar.xz', 'WelshWordNet.xml.xz',
                       'sga-wordnet-0.1.xml.gz'}

"""Tests for cygnet_build/wordnets.py: reading wordnets.toml."""

from pathlib import Path

import pytest

from cygnet_build.wordnets import WordnetSource, load_wordnets, parse_wordnets, wordnet_urls

_REPO_TOML = Path(__file__).parent.parent / 'wordnets.toml'


def test_new_format():
    text = '''
[[wordnet]]
url = "https://example.org/a-1.0.xml.gz"

[[wordnet]]
url = "https://example.org/b.tar.xz"
language = "apc"
truncated_suffixes = ["...", "…"]

[[wordnet]]
url = "file:///data/c.cyg.xz"
'''
    assert parse_wordnets(text) == [
        WordnetSource('https://example.org/a-1.0.xml.gz'),
        WordnetSource('https://example.org/b.tar.xz', 'apc', ('...', '…')),
        WordnetSource('file:///data/c.cyg.xz'),
    ]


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
    ('[[wordnet]]\nurl = "u"\ntruncated_suffixes = "..."\n', 'list of strings'),
    ('x = 1\n[[wordnet]]\nurl = "u"\n', 'unexpected keys'),
])
def test_bad_entries_are_refused(text, message):
    with pytest.raises(ValueError, match=message):
        parse_wordnets(text)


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

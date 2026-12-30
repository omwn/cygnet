"""Tests for cygnet_build/publications.py: publications.bib and what the site shows of it."""

import json

import pytest

from cygnet_build import publications
from cygnet_build.publications import KEY, build, parse_bibtex, to_text

BIB = """% a comment
@inproceedings{bond2013linking,
    title = "Linking and Extending an Open Multilingual {W}ordnet",
    author = "Bond, Francis  and
      Foster, Ryan",
    booktitle = {Proceedings of a {T}est},
    year = 2013,
    pages = "1352--1362",
    url = "https://aclanthology.org/P13-1133/"
}

@book{fellbaum1998wordnet,
    title = {WordNet: An Electronic Lexical Database},
    editor = {Fellbaum, Christiane},
    year = {1998},
    publisher = {MIT Press}
}
"""
TOML = """[[wordnet]]
url = "https://example.org/a.xml"
gloss_language = "en"
publications = ["bond2013linking"]
[[resource]]
code = "cili"
publications = ["fellbaum1998wordnet"]
"""


def test_parse():
    first, second = parse_bibtex(BIB)
    assert (first.key, second.key) == ('bond2013linking', 'fellbaum1998wordnet')
    assert first.fields['year'] == '2013' and second.fields['year'] == '1998'
    assert first.source.startswith('@inproceedings{bond2013linking,') and first.source.endswith('}')


@pytest.mark.parametrize('latex, text', [
    (r"N{\'u}ria", 'Núria'), (r'Linden, Krister', 'Linden, Krister'), (r'M{\"u}ller', 'Müller'),
    ('{W}ord{N}et', 'WordNet'), ('1352--1362', '1352–1362'), (r'Piasecki \& Broda', 'Piasecki & Broda'),
])
def test_latex_to_text(latex, text):
    assert to_text(latex) == text


def test_build():
    data = build(BIB, TOML)
    entry = data['publications']['bond2013linking']
    assert '(2013)' in entry['html'] and 'Francis Bond' in entry['html']
    assert "https://aclanthology.org/P13-1133/" in entry['html']
    assert entry['bibtex'] == parse_bibtex(BIB)[0].source + '\n'
    # A wordnet's keys come with the build's data, not from here
    assert data['resources'] == {'cili': ['fellbaum1998wordnet']}


@pytest.mark.parametrize('old, new, problem', [
    ('{bond2013linking', '{bond-2013', 'not of the form'),
    ('{bond2013linking', '{bond2013other', 'bond2013linking: not in publications.bib'),
    ('{bond2013linking', '{bond2013other', 'bond2013other: not used'),
    ('year = 2013', 'year = 2014', 'its year is 2014'),
    ('editor = {Fellbaum, Christiane},', '', 'no author or editor'),
])
def test_problems(old, new, problem):
    assert old in BIB
    with pytest.raises(ValueError, match=problem):
        build(BIB.replace(old, new), TOML)


def test_the_sites_file_is_up_to_date():
    """web/publications.json is what publications.bib, wordnets.toml and
    web/local.json give; every key is well formed, known and used."""
    assert publications.main(['--check']) == 0


def test_the_repositorys_entries():
    text = (publications.ROOT / 'publications.bib').read_text(encoding='utf-8')
    keys = [e.key for e in parse_bibtex(text)]
    assert keys == sorted(set(keys)) and all(KEY.fullmatch(k) for k in keys)
    shown = json.loads((publications.ROOT / 'web' / 'publications.json').read_text(encoding='utf-8'))
    # No LaTeX is left in what the page shows
    assert not [k for k, p in shown['publications'].items() if '{' in p['html'] or '\\' in p['html']]


def test_check_reports_an_old_file(tmp_path):
    for name, text in (('p.bib', BIB), ('w.toml', TOML), ('out.json', '{}')):
        (tmp_path / name).write_text(text)
    args = ['--bib', str(tmp_path / 'p.bib'), '--wordnets-toml', str(tmp_path / 'w.toml'),
            '--local', str(tmp_path / 'none.json'), '--output', str(tmp_path / 'out.json')]
    assert publications.main([*args, '--check']) == 1
    assert publications.main(args) == 0
    assert publications.main([*args, '--check']) == 0


def test_the_workflow_runs_on_every_input():
    """publications.yml regenerates web/publications.json on a push that
    changes any file main() reads by default, and Tests generates it first
    on a push to main (so an edit made on GitHub does not fail there)."""
    import re
    workflows = publications.ROOT / '.github' / 'workflows'
    text = (workflows / 'publications.yml').read_text(encoding='utf-8')
    block = re.search(r"^    paths:\n((?:      - .*\n)+)", text, re.M)
    paths = {line.split('- ', 1)[1].strip().strip("'\"")
             for line in block.group(1).splitlines()}
    inputs = {'publications.bib', 'wordnets.toml', 'web/local.json',
              'cygnet_build/publications.py'}
    assert paths == inputs
    source = (publications.ROOT / 'cygnet_build' / 'publications.py').read_text(encoding='utf-8')
    for name in ('publications.bib', 'wordnets.toml', "'local.json'"):
        assert name in source
    assert 'python -m cygnet_build.publications' in (
        workflows / 'tests.yml').read_text(encoding='utf-8')

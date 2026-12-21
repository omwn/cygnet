"""What to cite for each resource, for the site: ``web/publications.json``.

``publications.bib`` holds every publication, under a key of the form
surnameYEARkeyword; ``wordnets.toml`` gives each wordnet's keys
(``publications``), and ``web/local.json`` the site's own (``citations`` and
``publications``).  This writes what the page shows of them, with the keys of
the ``[[resource]]`` tables::

    {"publications": {"<key>": {"label": "Bond & Foster (2013)",
                                "html": "Francis Bond & ... <a ...>Title</a>. ...",
                                "bibtex": "@inproceedings{..."}},
     "resources": {"cili": ["<key>", ...], ...}}

Which wordnet has which keys is not here: the build puts them in the site's
data (``data/manifest.json`` and ``summaries/``), as only it knows which
lexicons each source holds.

Usage:
    uv run python -m cygnet_build.publications [--check]

``--check`` writes nothing, and fails if the file is out of date.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from cygnet_build.wordnets import parse_wordnets, resource_publications

ROOT = Path(__file__).resolve().parent.parent
KEY = re.compile(r'[a-z]+(?:19|20)\d\d[a-z0-9]+')
# More authors than this are cut to the first three and "et al.".
MAX_AUTHORS = 8

_ACCENTS = {'"': '\u0308', "'": '\u0301', '`': '\u0300', '^': '\u0302', '~': '\u0303',
            '.': '\u0307', '=': '\u0304', 'v': '\u030c', 'u': '\u0306', 'c': '\u0327',
            'H': '\u030b', 'k': '\u0328', 'r': '\u030a', 'd': '\u0323', 'b': '\u0331'}
_LETTERS = {'i': 'ı', 'j': 'ȷ', 'l': 'ł', 'L': 'Ł', 'o': 'ø', 'O': 'Ø', 'aa': 'å', 'AA': 'Å',
            'ae': 'æ', 'AE': 'Æ', 'oe': 'œ', 'OE': 'Œ', 'ss': 'ß', 'dh': 'ð', 'DH': 'Ð',
            'th': 'þ', 'TH': 'Þ', 'dj': 'đ', 'DJ': 'Đ'}


@dataclass(frozen=True)
class Entry:
    """One entry of a BibTeX file.

    Attributes:
        type: Its type, in lower case ('inproceedings').
        key: Its key.
        fields: Its fields, names in lower case, values as written.
        source: Its text, exactly as in the file.
    """

    type: str
    key: str
    fields: dict[str, str]
    source: str


def parse_bibtex(text: str) -> list[Entry]:
    """The entries of a BibTeX file, in file order.  Values may be braced,
    quoted or bare (a number, or a month such as ``jan``); ``@string`` and
    ``#`` are not supported.

    Raises:
        ValueError: For an entry that cannot be read, or a key or a field
            given twice.
    """
    entries = []
    for start in re.finditer(r'^@(\w+)\{([^,\s]+),', text, re.MULTILINE):
        key, at, fields = start[2], start.end(), {}
        while not (end := re.compile(r'\s*\}').match(text, at)):
            field = re.compile(r'\s*(\w+)\s*=\s*').match(text, at)
            if not field:
                raise ValueError(f'{key}: cannot read {text[at:at + 40]!r}')
            name = field[1].lower()
            if name in fields:
                raise ValueError(f'{key}: {name} is given twice')
            fields[name], at = _value(text, field.end(), key)
            comma = re.compile(r'\s*,').match(text, at)
            if comma:
                at = comma.end()
            elif not re.compile(r'\s*\}').match(text, at):
                raise ValueError(f'{key}: no comma after {name}')
        entries.append(Entry(start[1].lower(), key, fields, text[start.start():end.end()]))
    keys = [e.key for e in entries]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise ValueError(f'keys given twice: {twice}')
    if len(entries) != len(re.findall(r'^\s*@', text, re.MULTILINE)):
        raise ValueError('an entry does not begin with "@type{key," at the start of a line')
    return entries


def _value(text: str, at: int, key: str) -> tuple[str, int]:
    """The value of a field that starts at *at*, and where it ends."""
    if text[at] not in '{"':
        bare = re.compile(r'\w+').match(text, at)
        if not bare:
            raise ValueError(f'{key}: cannot read {text[at:at + 40]!r}')
        return bare[0], bare.end()
    quoted, depth = text[at] == '"', 0
    for i in range(at + 1, len(text)):
        if text[i] == '"' and quoted and depth == 0:
            return text[at + 1:i], i + 1
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            if depth == 0 and not quoted:
                return text[at + 1:i], i + 1
            depth -= 1
    raise ValueError(f'{key}: a value is not closed')


def to_text(latex: str) -> str:
    """A BibTeX value as plain text: accents and dashes made Unicode, braces
    dropped and white space joined.

    Raises:
        ValueError: For a LaTeX command it does not know.
    """
    def letter(m: re.Match) -> str:
        if m[1] not in _LETTERS:
            raise ValueError(f'unknown LaTeX command \\{m[1]} in {latex!r}')
        return _LETTERS[m[1]]

    def accent(m: re.Match) -> str:
        base = {'\\i': 'i', '\\j': 'j'}.get(m[2], m[2])
        return unicodedata.normalize('NFC', base + _ACCENTS[m[1]])

    base = r'(\\[ij](?![A-Za-z])|[A-Za-z])'
    s = re.sub(r"\{('|--+)\}", r'\1', latex)
    s = re.sub(r'\\(["\'`^~.=])\s*\{?' + base + r'\}?', accent, s)
    s = re.sub(r'\\([vucHkrdb])(?:\s+|\s*\{)' + base + r'\}?', accent, s)
    s = re.sub(r'\\([&%$#_])', r'\1', s)
    s = re.sub(r'\\([A-Za-z]+)(?:\{\}|\s+|(?![A-Za-z]))', letter, s)
    s = s.replace('---', '—').replace('--', '–').replace('``', '“').replace("''", '”')
    s = re.sub(r'\s+', ' ', re.sub(r'[{}]', '', s).replace('~', ' ')).strip()
    if '\\' in s:
        raise ValueError(f'cannot read the LaTeX of {latex!r}')
    return unicodedata.normalize('NFC', s)


def _names(value: str) -> list[tuple[str, str]]:
    """(given names, surname) of each author; 'others' as ('', 'et al.')."""
    names = []
    for name in re.split(r'\s+and\s+', value.strip()):
        name = to_text(name)
        if name == 'others':
            names.append(('', 'et al.'))
        elif ',' in name:
            surname, given = name.split(',', 1)
            names.append((given.strip(), surname.strip()))
        else:
            given, _, surname = name.rpartition(' ')
            names.append((given, surname))
    return names


def _join(names: list[str]) -> str:
    """'A', 'A & B', 'A, B & C' or, with a last 'et al.', 'A, B et al.'."""
    if len(names) < 2:
        return ''.join(names)
    if names[-1] == 'et al.':
        return ', '.join(names[:-1]) + ' et al.'
    return ', '.join(names[:-1]) + ' & ' + names[-1]


def label(entry: Entry) -> str:
    """'Bond (2013)', 'Bond & Foster (2013)', 'McCrae et al. (2019)'."""
    surnames = [s for _, s in _names(entry.fields.get('author') or entry.fields['editor'])]
    if len(surnames) > 2 or surnames[-1] == 'et al.':
        surnames = [surnames[0], 'et al.']
    return f"{_join(surnames)} ({entry.fields['year']})"


def link(entry: Entry) -> str | None:
    """Where the publication is: its url, or its DOI."""
    fields = entry.fields
    if 'url' in fields:
        return fields['url']
    return f"https://doi.org/{fields['doi']}" if 'doi' in fields else None


def reference(entry: Entry) -> str:
    """The publication as the site shows it, in HTML."""
    def field(name: str) -> str | None:
        value = entry.fields.get(name)
        return html.escape(to_text(value), quote=False) if value else None

    names = [f'{given} {surname}'.strip()
             for given, surname in _names(entry.fields.get('author') or entry.fields['editor'])]
    if len(names) > MAX_AUTHORS:
        names = [*names[:3], 'et al.']
    people = html.escape(_join(names), quote=False)
    if 'author' not in entry.fields:
        people += ' (ed.)' if len(names) == 1 else ' (eds.)'
    title, url = field('title'), link(entry)
    if entry.type in ('book', 'phdthesis'):
        title = f'<em>{title}</em>'
    if url:
        title = f'<a href="{html.escape(url)}">{title}</a>'
    parts = [f"{people} ({entry.fields['year']})", title]
    pages = field('pages')
    if entry.type == 'article':
        where = f"<em>{field('journal')}</em>"
        if field('volume'):
            where += f" {field('volume')}" + (f"({field('number')})" if field('number') else '')
        parts.append(where + (f': {pages}' if pages else ''))
    else:
        if field('booktitle'):
            parts.append(f"In <em>{field('booktitle')}</em>")
        elif entry.type == 'phdthesis':
            parts.append(f"PhD thesis, {field('school')}")
        elif entry.type == 'techreport':
            parts.append(f"Technical report, {field('institution')}")
        elif field('publisher'):
            parts.append(field('publisher'))
        if entry.type == 'misc' and field('note'):
            parts.append(field('note'))
        if field('address'):
            parts.append(field('address'))
        if pages:
            parts.append(('pp. ' if re.search(r'[–,]', pages) else 'p. ') + pages)
    return ' '.join(part if part.endswith('.') else part + '.' for part in parts)


def build(bib: str, toml: str, local: dict | None = None) -> dict:
    """The contents of publications.json.

    Args:
        bib: The text of publications.bib.
        toml: The text of wordnets.toml.
        local: The site's local.json, whose citations and publications may
            be keys.

    Raises:
        ValueError: For a key that is malformed, unknown or not used, or
            an entry without a title, a year or anyone's name.
    """
    entries = {e.key: e for e in parse_bibtex(bib)}
    resources = resource_publications(toml)
    used = {key for keys in resources.values() for key in keys}
    used |= {key for source in parse_wordnets(toml) for key in source.publications}
    local = local or {}
    used |= {c for name in ('citations', 'publications') for c in local.get(name) or []
             if isinstance(c, str) and KEY.fullmatch(c)}
    problems = [f'{k}: not of the form surnameYEARkeyword' for k in entries if not KEY.fullmatch(k)]
    problems += [f'{k}: not in publications.bib' for k in sorted(used - set(entries))]
    problems += [f'{k}: not used in wordnets.toml or local.json' for k in sorted(set(entries) - used)]
    for key, e in entries.items():
        problems += [f'{key}: no {f}' for f in ('title', 'year') if not e.fields.get(f)]
        if not (e.fields.get('author') or e.fields.get('editor')):
            problems.append(f'{key}: no author or editor')
        year = e.fields.get('year')
        if year and KEY.fullmatch(key) and year not in key:
            problems.append(f'{key}: its year is {year}')
    if problems:
        raise ValueError('publications.bib: ' + '; '.join(problems))
    return {
        'publications': {k: {'label': label(e), 'html': reference(e), 'bibtex': e.source + '\n'}
                         for k, e in sorted(entries.items())},
        'resources': {code: list(keys) for code, keys in resources.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--bib', type=Path, default=ROOT / 'publications.bib')
    parser.add_argument('--wordnets-toml', type=Path, default=ROOT / 'wordnets.toml')
    parser.add_argument('--local', type=Path, default=ROOT / 'web' / 'local.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'web' / 'publications.json')
    parser.add_argument('--check', action='store_true',
                        help='write nothing; fail if the output is out of date')
    args = parser.parse_args(argv)
    local = json.loads(args.local.read_text(encoding='utf-8')) if args.local.exists() else {}
    try:
        data = build(args.bib.read_text(encoding='utf-8'),
                     args.wordnets_toml.read_text(encoding='utf-8'), local)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    text = json.dumps(data, ensure_ascii=False, indent=1) + '\n'
    if args.check:
        if args.output.exists() and args.output.read_text(encoding='utf-8') == text:
            return 0
        print(f'{args.output} is out of date: run python -m cygnet_build.publications',
              file=sys.stderr)
        return 1
    args.output.write_text(text, encoding='utf-8')
    print(f"{args.output}: {len(data['publications'])} publications, "
          f"{len(data['resources'])} resources")
    return 0


if __name__ == '__main__':
    sys.exit(main())

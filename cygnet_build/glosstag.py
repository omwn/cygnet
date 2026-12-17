"""The sense-tagged glosses of the Princeton WordNet Gloss Corpus
(GlossTag), as continued by the own-pt project (GlossTag 2022), for the
CILI glosses (Steps 2 and 3).

**Source.**  https://github.com/own-pt/glosstag, at commit
:data:`GLOSSTAG_COMMIT`: ``data/ann/annotation-??.jl``, 118 JSON-lines
files, one line per PWN 3.0 synset (117,659).  :func:`fetch` downloads
them to ``bin/glosstag/`` and checks each against the SHA-256 in
``cygnet_build/data/glosstag-ann.sha256``.  A line is::

    {"ofs": "01001689", "type": "a", "text": "capable of reproducing",
     "keys": ["fertile%3:00:00::"], "tokens": [
        {"kind": ["def"], "action": "open"},
        {"kind": ["wf"], "form": "capable", "tag": "man",
         "senses": ["capable%3:00:00::"]}, ...,
        {"kind": ["def"], "action": "close"}, ...]}

``keys`` are the sense keys of the synset's members.  A token is a word
form (``wf``), a word of a multi-word expression (``cf``, its ``kind``
naming the expressions it belongs to: ``["cf", "a"]``) or the expression
itself (``["glob", "a"]``, before its words, with no form).  ``tag`` is
``man`` (tagged by hand), ``auto`` (tagged automatically), ``un`` (not
tagged) or ``ignore`` (a stop word); a tagged token has ``senses``, PWN 3.0
sense keys.  ``sep`` is what follows the form (a space when absent).
``action`` tokens open and close the parts of the gloss: ``def``,
``classif`` (a domain, "(physics)"), ``aux`` and ``ex`` (an example).

**Step 2** (:func:`extract`) makes, per synset, its gloss -- the forms
of every token but the examples' -- and the spans of its tagged words,
each with a PWN 3.0 sense key; offsets are into that text.

**Step 3** (:func:`write_glosstag_cyg`) writes the glosses as the
GlossTag layer, ``bin/cyg/glosstag.cyg`` (resource ``glosstag``, not a
wordnet, like CILI and the machine-translated glosses): one English
``Gloss`` per CILI concept (``cili.<ili>``, the ILI of the PWN synset by
``bin/cili.tsv``), an ``AnnotatedSentence`` whose tokens name OEWN senses.
Each sense key is resolved to an OEWN sense id (:class:`OewnSenses`): the
id OEWN makes from the key; else, where OEWN changed the key, the sense of
the key's lemma in the OEWN concept of the key's ILI; else the one OEWN
sense of the lemma in the key's lexicographer file.  An unresolved key is
left out.  The merge resolves the ids to its senses once OEWN is in
(``MergeBuilder.resolve_pending_annotations()``), and keeps GlossTag's
gloss before CILI's and OEWN's (``merge.ENGLISH_GLOSS_PRIORITY``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

GLOSSTAG_REPO = 'https://github.com/own-pt/glosstag'
GLOSSTAG_COMMIT = '1a900ac82f73b9f92cabbd20b781dc8942b0a582'   # master, 2023-02-10
GLOSSTAG_RAW = f'https://raw.githubusercontent.com/own-pt/glosstag/{GLOSSTAG_COMMIT}/data/ann/'
MANIFEST = Path(__file__).parent / 'data' / 'glosstag-ann.sha256'
GLOSSTAG_DIR = Path('bin/glosstag')
GLOSSTAG_CYG_NAME = 'glosstag.cyg'

# The GlossTag layer as a resource.  Its glosses are English.
GLOSSTAG_ID = 'glosstag'
GLOSSTAG_VERSION = '2023-02-10'      # the date of GLOSSTAG_COMMIT
GLOSSTAG_CITATION = (
    'Alexandre Rademaker, Bruno Cuconato, Alessandra Cid, Alexandre Tessarollo, and '
    'Henrique Andrade. 2019. Completing the Princeton Annotated Gloss Corpus Project. '
    'In *Proceedings of the 10th Global Wordnet Conference*, pages 378\u2013386, Wroclaw, '
    'Poland. Global Wordnet Association. DOI: 10.18653/v1/2019.gwc-1.48. '
    'Alexandre Rademaker, Abhishek Basu, and Rajkiran Veluri. 2023. Semantic Parsing and '
    'Sense Tagging the Princeton WordNet Gloss Corpus. In *Proceedings of the 12th Global '
    'Wordnet Conference*, pages 243\u2013253, Donostia - San Sebastian. Global Wordnet '
    'Association. DOI: 10.18653/v1/2023.gwc-1.30'
)

TAGGED = ('man', 'auto')
IGNORED_KEY = 'purposefully_ignored%'


# ------------------------------------------------------------------ download

def manifest(path: Path = MANIFEST) -> dict[str, str]:
    """{file name: SHA-256} of the pinned GlossTag files."""
    out = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.strip():
            digest, name = line.split()
            out[name] = digest
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def fetch(dest: Path = GLOSSTAG_DIR, base_url: str = GLOSSTAG_RAW,
          manifest_path: Path = MANIFEST) -> int:
    """Download the pinned GlossTag files (those *manifest_path* lists)
    from *base_url* into *dest*, skipping those already there with the
    right checksum.

    Returns:
        The number of files downloaded.

    Raises:
        ValueError: If a downloaded file's checksum is wrong.
    """
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for name, digest in manifest(manifest_path).items():
        path = dest / name
        if path.exists() and _sha256(path) == digest:
            continue
        tmp = path.with_suffix('.part')
        urllib.request.urlretrieve(base_url + name, tmp)
        if _sha256(tmp) != digest:
            tmp.unlink()
            raise ValueError(f'{name}: checksum mismatch (expected {digest})')
        tmp.replace(path)
        n += 1
    return n


# ------------------------------------------------------------------ Step 2

# The one malformed line of the pinned files: '...],tag":"man"...'.
_BROKEN_TAG = re.compile(r'(?<=[\]"]),tag":')


def parse_line(line: str) -> dict:
    """A GlossTag JSON line, the known slip of a missing quote repaired."""
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        return json.loads(_BROKEN_TAG.sub(',"tag":', line))


def pwn_id(record: dict) -> str:
    """The PWN 3.0 synset id ('01001689-a') of a GlossTag line.  A
    satellite is 's', as in CILI."""
    return f"{int(record['ofs']):08d}-{record['type']}"


_TRAILING = ' ;:,'


def extract(record: dict) -> dict:
    """The gloss of one synset, examples left out, and its tagged words.

    The text is the forms of the gloss's tokens, each followed by its
    ``sep`` (a space when it has none), without the separator before the
    examples ('; ').  A tagged item is a word, or the words of an
    expression; its words make one span where nothing but a space or a
    hyphen comes between them, else one span each.  An item with several
    senses takes the first.  Of items whose spans overlap (expressions
    sharing words), the one tagged by hand wins, then the longer, then
    the earlier; the other is left out.

    Args:
        record: A GlossTag line.

    Returns:
        {'text': the gloss, 'spans': [[start, end, sense key], ...] in
        order, 'counts': {'tagged', 'by hand', 'several senses',
        'overlapping'}}.
    """
    parts: list[str] = []
    offsets: list[tuple[int, int]] = []
    tags: list[tuple[list[int], str, str]] = []
    globs: dict[str, tuple[str, str]] = {}      # letter -> (sense key, tag)
    words: dict[str, list[int]] = {}             # letter -> token indices
    length = 0
    depth_ex = 0
    counts = Counter()
    for tok in record['tokens']:
        kind = tok.get('kind', [''])
        if 'action' in tok:
            if kind[0] == 'ex':
                depth_ex += 1 if tok['action'] == 'open' else -1
            continue
        if depth_ex:
            continue
        # 'purposefully_ignored%0:00:00::' marks a word deliberately left untagged.
        senses = [k for k in tok.get('senses') or [] if not k.startswith(IGNORED_KEY)]
        tagged = tok.get('tag') in TAGGED and senses
        if tagged and len(senses) > 1:
            counts['several senses'] += 1
        if kind[0] == 'glob':
            if tagged:
                for letter in kind[1:]:
                    globs[letter] = (senses[0], tok['tag'])
            continue
        form = tok.get('form')
        if not form:
            continue
        index = len(offsets)
        offsets.append((length, length + len(form)))
        sep = tok.get('sep', ' ')
        parts += [form, sep]
        length += len(form) + len(sep)
        if kind[0] == 'cf':
            for letter in kind[1:]:
                words.setdefault(letter, []).append(index)
        if tagged:
            tags.append(([index], senses[0], tok['tag']))
    for letter, (key, tag) in globs.items():
        if words.get(letter):
            tags.append((words[letter], key, tag))
    text = ''.join(parts).rstrip(_TRAILING)
    candidates = []
    for indices, key, tag in tags:
        spans: list[tuple[int, int]] = []
        for i in indices:
            start, end = offsets[i]
            if spans and text[spans[-1][1]:start] in ('', ' ', '-'):
                spans[-1] = (spans[-1][0], end)
            else:
                spans.append((start, end))
        if spans[-1][1] > len(text):
            continue                    # trailing punctuation
        size = sum(e - s for s, e in spans)
        candidates.append((tag != 'man', -size, spans[0][0], spans, key))
    taken: list[tuple[int, int]] = []
    out = []
    for not_man, _size, _start, spans, key in sorted(candidates):
        if any(s < e2 and s2 < e for s, e in spans for s2, e2 in taken):
            counts['overlapping'] += 1
            continue
        taken.extend(spans)
        out.extend([s, e, key] for s, e in spans)
        counts['tagged'] += 1
        counts['by hand'] += not not_man
    return {'text': text, 'spans': sorted(out), 'counts': counts}


def read_corpus(files: Iterable[Path]) -> Iterator[dict]:
    """The lines of the GlossTag files."""
    for path in files:
        with open(path, encoding='utf-8') as f:
            for line in f:
                if line.strip():
                    yield parse_line(line)


def extract_corpus(files: Iterable[Path]) -> tuple[dict, dict, Counter]:
    """Step 2 over the corpus.

    Returns:
        ({PWN id: {'text', 'spans'}} (extract()), {sense key: PWN id} for
        every member of every synset, counts).
    """
    glosses: dict[str, dict] = {}
    key_synset: dict[str, str] = {}
    counts: Counter = Counter()
    for record in read_corpus(files):
        sid = pwn_id(record)
        for key in record.get('keys', []):
            key_synset[key] = sid
        item = extract(record)
        counts['synsets'] += 1
        counts.update(item.pop('counts'))
        if not item['text']:
            counts['no gloss'] += 1
            continue
        if item['spans']:
            counts['glosses with a tagged word'] += 1
        glosses[sid] = item
    return glosses, key_synset, counts


# ------------------------------------------------------------------ Step 3

# OEWN 2025's sense ids: 'oewn-' + lemma + '__' + the rest of the key,
# ':' as '.'; in the lemma '-' is '--' and some characters are named.
_OEWN_NAMED = {"'": 'apos', '/': 'sol', ' ': 'sp', '+': 'plus', '!': 'excl', ',': 'comma',
               ':': 'colon', '(': 'lpar', ')': 'rpar', '&': 'amp', '*': 'ast', '#': 'num',
               '$': 'dollar', '%': 'percnt', '=': 'equals', '?': 'quest', '@': 'commat',
               '[': 'lsqb', ']': 'rsqb'}


def _oewn_escape(s: str) -> str:
    return ''.join('--' if c == '-' else f'-{_OEWN_NAMED[c]}-' if c in _OEWN_NAMED else c
                   for c in s)


def sense_key_to_oewn_id(sense_key: str) -> str:
    """OEWN's sense id for a PWN sense key: 'necessary%3:00:00::' ->
    'oewn-necessary__3.00.00..'; "earth's_surface%1:17:00::" ->
    'oewn-earth-apos-s_surface__1.17.00..'.  A satellite's head word
    ('...:00:00:unaccustomed_to:00') has its '_' as '-sp-'.
    """
    lemma, _sep, rest = sense_key.lower().partition('%')
    fields = rest.split(':')
    if len(fields) > 3 and fields[3]:
        fields[3] = _oewn_escape(fields[3].replace('_', ' '))
    return f"oewn-{_oewn_escape(lemma)}__{'.'.join(fields)}"


def lemma_of_key(sense_key: str) -> str:
    """The lemma of a sense key, folded: lower case, '_' as space."""
    return sense_key.partition('%')[0].replace('_', ' ').lower()


@dataclass
class Resolution:
    sense: str | None
    how: str          # 'sense key', 'ILI and lemma', or why it failed


class OewnSenses:
    """OEWN's senses (from its .cyg file), to resolve sense keys.

    A key is resolved by the OEWN sense id made from it
    (:func:`sense_key_to_oewn_id`) when OEWN has that sense; else, when
    OEWN changed the key, by its synset: the key's PWN 3.0 synset
    (*key_synset*, from GlossTag's member keys), its ILI (*ili_of*, from
    CILI), OEWN's concept of that ILI, and the one sense there whose
    lemma is the key's; else, when OEWN merged or split the synset, by the
    one OEWN sense of the key's lemma in its part of speech and
    lexicographer file (:meth:`resolve_by_lexfile`).
    """

    def __init__(self, ids: set[str], by_concept: dict[str, dict[str, list[str]]]) -> None:
        self.ids = ids
        self.by_concept = by_concept
        self.by_lexfile: dict[tuple[str, str], list[str]] = {}
        for sid in sorted(ids):
            group = _lexfile_group(sid)
            if group:
                self.by_lexfile.setdefault(group, []).append(sid)

    @classmethod
    def from_cyg(cls, path: Path) -> OewnSenses:
        """Read OEWN's .cyg file (Step 1's bin/cyg/oewn-*.cyg)."""
        from cygnet_build.format import cyg
        lemmas: dict[str, str] = {}
        ids: set[str] = set()
        by_concept: dict[str, dict[str, list[str]]] = {}
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Lexeme):
                lemmas[rec.id] = rec.wordforms[0].form.lower()
            elif isinstance(rec, cyg.Sense):
                ids.add(rec.id)
                ids.update(p.original_id for p in rec.provenance if p.original_id)
                lemma = lemmas.get(rec.signifier)
                if lemma is not None:
                    by_concept.setdefault(rec.signified, {}).setdefault(lemma, []).append(rec.id)
        return cls(ids, by_concept)

    def resolve(self, key: str, key_synset: dict[str, str],
                ili_of: dict[str, str]) -> Resolution:
        """The OEWN sense id for a PWN 3.0 sense key, and how it was found."""
        sid = sense_key_to_oewn_id(key)
        if sid in self.ids:
            return Resolution(sid, 'sense key')
        res = self._resolve_by_ili(key, key_synset, ili_of)
        if res.sense is None:
            other = self.resolve_by_lexfile(key)
            if other is not None:
                return Resolution(other, f'lemma and lexicographer file ({res.how})')
        return res

    def _resolve_by_ili(self, key: str, key_synset: dict[str, str],
                        ili_of: dict[str, str]) -> Resolution:
        synset = key_synset.get(key)
        if synset is None:
            return Resolution(None, 'not a PWN 3.0 sense key')
        ili = ili_of.get(synset)
        if ili is None:
            return Resolution(None, 'synset has no ILI')
        senses = self.by_concept.get(f'cili.{ili}')
        if not senses:
            return Resolution(None, 'ILI not in OEWN')
        lemma = lemma_of_key(key)
        found = senses.get(lemma)
        if not found:
            # OEWN may spell the lemma with a hyphen or space where PWN did not.
            loose = re.sub(r'[- ]', '', lemma)
            found = [s for lm, ss in senses.items() if re.sub(r'[- ]', '', lm) == loose for s in ss]
        if len(found) == 1:
            return Resolution(found[0], 'ILI and lemma')
        if found:
            return Resolution(None, 'ILI and lemma: several senses')
        return Resolution(None, 'lemma not in the OEWN concept')

    def resolve_by_lexfile(self, key: str) -> str | None:
        """The one OEWN sense of the key's lemma, part of speech and
        lexicographer file, if there is exactly one: OEWN renumbered or
        merged the sense ('statesman%1:18:00::' -> 'oewn-statesman__1.18.01..')."""
        found = self.by_lexfile.get(_lexfile_group(sense_key_to_oewn_id(key)) or ('', ''), [])
        return found[0] if len(found) == 1 else None


def _lexfile_group(sense_id: str) -> tuple[str, str] | None:
    """(escaped lemma, 'POS.lexfile') of an OEWN sense id, adjectives and
    satellites together: 'oewn-spicy__5.00.01.tasty.00' -> ('spicy', 'a.00')."""
    lemma, sep, rest = sense_id.removeprefix('oewn-').partition('__')
    fields = rest.split('.')
    if not sep or len(fields) < 2:
        return None
    pos = 'a' if fields[0] in ('3', '5') else fields[0]
    return lemma, f'{pos}.{fields[1]}'


def glosstag_header():
    """The GlossTag layer's .cyg header."""
    from cygnet_build.format import cyg
    from cygnet_build.licences import WORDNET
    return cyg.Header(
        id=GLOSSTAG_ID, label='GlossTag: the sense-tagged glosses of WordNet 3.0',
        version=GLOSSTAG_VERSION, language='en', licence=WORDNET[0], licence_url=WORDNET[1],
        url=f'{GLOSSTAG_REPO}/tree/{GLOSSTAG_COMMIT}', citation=GLOSSTAG_CITATION)


def write_glosstag_cyg(
    glosses: dict[str, dict], key_synset: dict[str, str], ili_of: dict[str, str],
    oewn: OewnSenses, out: Path,
) -> tuple[Counter, Counter]:
    """Step 3: write the GlossTag layer.

    Args:
        glosses: {PWN id: {'text', 'spans'}} (Step 2).
        key_synset: {sense key: PWN id} (Step 2).
        ili_of: {PWN id: ILI} (bin/cili.tsv).
        oewn: OEWN's senses.
        out: bin/cyg/glosstag.cyg.

    Returns:
        (counts, unresolved keys with why, as 'key\\treason').
    """
    from cygnet_build.format import cyg
    stats: Counter = Counter()
    unresolved: Counter = Counter()
    with cyg.CygWriter(out, glosstag_header()) as writer:
        for pwn, item in sorted(glosses.items(), key=lambda kv: (ili_of.get(kv[0]) or '', kv[0])):
            ili = ili_of.get(pwn)
            if ili is None:
                stats['glosses of a synset without an ILI'] += 1
                continue
            spans = []
            for start, end, key in item['spans']:
                res = oewn.resolve(key, key_synset, ili_of)
                stats[f'tokens: {res.how}'] += 1
                if res.sense is None:
                    unresolved[f'{key}\t{res.how}'] += 1
                else:
                    spans.append((start, end, res.sense))
            writer.write(cyg.Gloss(f'cili.{ili}', 'en', item['text'], spans,
                                   provenance=[cyg.Provenance(GLOSSTAG_ID, GLOSSTAG_VERSION, pwn)]))
            stats['glosses'] += 1
            stats['glosses with a tagged word'] += bool(spans)
            stats['tokens'] += len(spans)
    return stats, unresolved


def main() -> None:
    parser = argparse.ArgumentParser(description='The GlossTag corpus.')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('fetch', help='download the pinned GlossTag files')
    p.add_argument('dest', type=Path, nargs='?', default=GLOSSTAG_DIR)
    args = parser.parse_args()
    if args.command == 'fetch':
        n = fetch(args.dest)
        print(f'  GlossTag ({GLOSSTAG_COMMIT[:7]}): {n} file(s) downloaded, '
              f'{len(manifest()) - n} already present')


if __name__ == '__main__':
    sys.exit(main())

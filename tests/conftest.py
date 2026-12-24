"""Shared pytest fixtures and test-data helpers for the Cygnet test suite."""

import functools
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from cygnet_fixtures import cygnet_to_cyg, lmf_to_cyg

from cygnet_build.merge import MergeBuilder, root_tag
from cygnet_build.multilex import read_lexicon_header
from cygnet_build.pack import PackLayout


def _load_script(name: str):
    """Import scripts/<name>.py, which is not a package."""
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).parent.parent / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compile_page = _load_script('compile_page')
serve = _load_script('serve')

_WORDNETS_DIR = Path(__file__).parent / 'wordnets'

_DEFAULT_DATABASES = {
    'main':       {'filename': 'cygnet.db.gz'},
    'provenance': {'filename': 'provenance.db.gz'},
}


# ---------------------------------------------------------------------------
# Shared XML helpers
# ---------------------------------------------------------------------------

def wn_xml(wn_id: str, body: str, language: str = 'en', version: str = '1.0') -> str:
    """A .cyg document for a fixture written in the old Cygnet XML vocabulary
    (see cygnet_fixtures.cygnet_to_cyg): *body* is wrapped in a
    CygnetResource root, converted to WN-LMF and cleaned as Step 1 does."""
    inner = textwrap.indent(textwrap.dedent(body).strip(), '  ')
    return cygnet_to_cyg(
        f"<?xml version='1.0' encoding='UTF-8'?>\n"
        f'<CygnetResource id="{wn_id}" label="Test {wn_id}"'
        f' language="{language}" version="{version}">\n'
        f'{inner}\n'
        f'</CygnetResource>\n'
    )


# ---------------------------------------------------------------------------
# XML snippets shared by conflict-detection tests
# ---------------------------------------------------------------------------

BASE_CONCEPTS = """\
<Concept id="cili.i1" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0" original_id="t-1"/>
</Concept>
<Concept id="cili.i2" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0" original_id="t-2"/>
</Concept>
<Gloss definiendum="cili.i1" language="en">
  <AnnotatedSentence>dog</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.i2" language="en">
  <AnnotatedSentence>animal</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
"""

BASE_LEXEMES_AND_SENSES = """\
<Lexeme id="en.NOUN.dog" language="en" grammatical_category="NOUN">
  <Wordform form="dog"/>
  <Provenance resource="wn-a" version="1.0" original_id="dog-n"/>
</Lexeme>
<Lexeme id="en.NOUN.animal" language="en" grammatical_category="NOUN">
  <Wordform form="animal"/>
  <Provenance resource="wn-a" version="1.0" original_id="animal-n"/>
</Lexeme>
<Sense id="sense.dog" signifier="en.NOUN.dog" signified="cili.i1">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.animal" signifier="en.NOUN.animal" signified="cili.i2">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
"""

BASE_CONCEPTS_SENSE_REL = """\
<Concept id="cili.i3" ontological_category="VERB" status="1">
  <Provenance resource="wn-a" version="1.0" original_id="t-3"/>
</Concept>
<Concept id="cili.i4" ontological_category="NOUN" status="1">
  <Provenance resource="wn-a" version="1.0" original_id="t-4"/>
</Concept>
<Gloss definiendum="cili.i3" language="en">
  <AnnotatedSentence>run</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Gloss definiendum="cili.i4" language="en">
  <AnnotatedSentence>running</AnnotatedSentence>
  <Provenance resource="wn-a" version="1.0"/>
</Gloss>
<Lexeme id="en.VERB.run" language="en" grammatical_category="VERB">
  <Wordform form="run"/>
  <Provenance resource="wn-a" version="1.0" original_id="run-v"/>
</Lexeme>
<Lexeme id="en.NOUN.running" language="en" grammatical_category="NOUN">
  <Wordform form="running"/>
  <Provenance resource="wn-a" version="1.0" original_id="running-n"/>
</Lexeme>
<Sense id="sense.run" signifier="en.VERB.run" signified="cili.i3">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
<Sense id="sense.running" signifier="en.NOUN.running" signified="cili.i4">
  <Provenance resource="wn-a" version="1.0"/>
</Sense>
"""


# ---------------------------------------------------------------------------
# Per-test MergeBuilder (used by conflict-detection tests)
# ---------------------------------------------------------------------------

@pytest.fixture()
def builder(tmp_path):
    """MergeBuilder backed by temporary SQLite files."""
    return MergeBuilder(tmp_path / 'cygnet.db', tmp_path / 'provenance.db')


# ---------------------------------------------------------------------------
# Test corpus helpers
# ---------------------------------------------------------------------------
# Test wordnets live in tests/wordnets/ as WN-LMF files and as the .cyg
# files Step 1 makes of them (cygnet_fixtures.lmf_to_cyg, then edited by
# hand where a comment says so):
#   wn-en  — English wordnet: all concepts, English senses, relations
#   wn-fr  — French wordnet:  adds French senses for ILIs in wn-en
#   wn-bad — Erroneous wordnet: reversed hypernym for conflict tests
#
# Expected search results after merging wn-en + wn-fr:
#   "dog"        exact  → 1 result  (en:dog)                       1 language
#   "dog*"       glob   → 2 results (en:dog, en:dogfish)            1 language
#   "*ness"      glob   → 1 result  (en:brightness)                 1 language
#   "i3"         ILI    → 2 results (en:dog, fr:chien)              2 languages
#   "def:animal" def    → 3 results (en:animal, en:dog, fr:chien)   2 languages
#   "def:animal" + English filter → 2 results                       1 language


# The language test WN-LMF files use, which a .cyg file cannot carry, and
# the one it is written as (their words are loosely Finnish).
TEST_LANGUAGE = ('xx', 'fi')


def as_cyg(path: Path, out_dir: Path) -> Path:
    """A .cyg file as it is, or a WN-LMF file cleaned into one in *out_dir*
    (its language written as TEST_LANGUAGE says, if it is 'xx')."""
    if root_tag(path) == 'CygnetResource':
        return path
    language = TEST_LANGUAGE[1] if read_lexicon_header(path).language == TEST_LANGUAGE[0] else None
    return lmf_to_cyg(path, out_dir / f'{path.stem}.cyg', language)


def build_test_db(db_path: Path, prov_path: Path,
                  xml_files: list[Path], core_ilis: list[str] | None = None) -> None:
    """Run MergeBuilder on *xml_files* in order and write gzipped DBs.  A
    WN-LMF file among them is first cleaned into .cyg (as_cyg()).  The core
    concepts are those of *core_ilis* if given (the real list has none of
    the test ILIs)."""
    files = [as_cyg(Path(f), db_path.parent / 'cyg') for f in xml_files]
    b = MergeBuilder(db_path, prov_path)
    b.share_concepts(files)
    for f in files:
        b.process_file(f)
    b.resolve_pending_annotations()

    b.cur.execute("UPDATE languages SET name = 'English' WHERE code = 'en'")
    b.cur.execute("UPDATE languages SET name = 'French' WHERE code = 'fr'")

    b.create_indexes()
    b.remove_cross_class_hyponymy()
    b.merge_case_variants()
    b.cascade_delete()
    b.remove_transitive_hyponymy()
    b.remove_subsumed_relations()
    b.remove_orphans()
    b.finish_lexemes()
    b.compute_sense_numbers()
    b.insert_resources()
    if core_ilis:
        core_tab = db_path.parent / 'core-ili.tab'
        core_tab.write_text(''.join(f'{ili}\n' for ili in core_ilis))
        b.load_core_concepts(core_tab)
    else:
        b.load_core_concepts()

    # Insert known ARASAAC pictogram IDs for UI tests:
    #   dog (i3)    → id 2253  (direct image test)
    #   entity (i1) → id 2254  (hypernym-fallback test: animal has entity as hypernym)
    #   bright (i6) → id 2255  (eq_synonym-fallback test: gleaming; similar-fallback: glowing)
    # They go in as in the build: from the mapping file, before the concept
    # files are written below.
    mapping = db_path.parent / 'araasac-ili.json'
    mapping.write_text(json.dumps({'i3': {'dog': [2253]}, 'i1': {'entity': [2254]},
                                   'i6': {'bright': [2255]}}))
    b.load_arasaac(mapping)
    b.conn.commit()

    # Where wn-en "came from", so the UI's download links can be tested; as
    # in a build.sh --with-lmf build, its summary names its cleaned archive.
    sources = db_path.parent / 'sources.json'
    sources.write_text(json.dumps({'wn-en': {
        'file': 'wn-en-1.0.xml', 'url': 'https://example.org/releases/wn-en-1.0.tar.xz',
        'extras': 'wn-en', 'requires': None,
        # What to cite for it; shown only by a site with publications.json.
        'publications': ['mccrae2019english', 'fellbaum1998wordnet']}}))
    b.write_resource_summaries(db_path.parent / 'summaries', sources_path=sources,
                              with_lmf=True)

    build_version = '20260101000000'
    data_dir = db_path.parent / 'data'
    # A few records to a group, so the page's tests cross group boundaries.
    small = PackLayout(max_records=2)
    packs = {
        'search': b.write_search_index(data_dir, build_version, small),
        'concepts': b.write_concept_details(data_dir, build_version, small),
        'senses': b.write_sense_index(data_dir, build_version, small),
        'sources': b.write_sources(data_dir, build_version, small),
        'ids': b.write_original_ids(data_dir, build_version, small),
    }
    files = {
        'labels': b.write_labels_index(data_dir / 'labels'),
        'graph': b.write_relation_graph(data_dir, build_version),
        'forms': b.write_forms_list(data_dir, build_version),
        'glosses': b.write_glosses(data_dir / 'glosses'),
    }
    b.write_ili_index(data_dir)
    b.write_manifest(data_dir, build_version, packs, files, sources)

    b.finalise(db_path, prov_path, build_version)
    for path in (db_path, prov_path):
        subprocess.run(['gzip', '-k', '-9', '-f', str(path)], check=True)


def _published_page(path: Path) -> str:
    """The page as the site publishes it: its JSX compiled (scripts/compile_page.py).

    Without Node.js the tests get the page as it is, and Babel compiles it
    in the browser on every page load, which is several times slower.
    """
    html = path.read_text(encoding='utf-8')
    try:
        return compile_page.compile_page(html)
    except (OSError, subprocess.CalledProcessError) as e:
        warnings.warn(f'UI tests use the uncompiled page ({e}); install Node.js', stacklevel=1)
        return html


def _serve_dir_of(tmp_path_factory, name: str, wordnets: list[Path],
                  core_ilis: list[str] | None = None) -> Path:
    """Merge *wordnets* into a test DB and assemble a directory to serve:
    the page, relations.json, the compressed databases, the summaries, the
    static data and local.json."""
    build_dir = tmp_path_factory.mktemp(f'{name}_build')
    db_path = build_dir / 'cygnet.db'
    prov_path = build_dir / 'provenance.db'
    build_test_db(db_path, prov_path, wordnets, core_ilis)

    # Assemble the server root: index.html + compressed DBs
    serve_dir = tmp_path_factory.mktemp(name)
    web_dir = Path(__file__).parent.parent / 'web'
    (serve_dir / 'index.html').write_text(_published_page(web_dir / 'index.html'),
                                          encoding='utf-8')
    shutil.copy(web_dir / 'relations.json', serve_dir / 'relations.json')
    shutil.copy(db_path.with_suffix('.db.gz'), serve_dir / 'cygnet.db.gz')
    shutil.copy(prov_path.with_suffix('.db.gz'), serve_dir / 'provenance.db.gz')
    shutil.copytree(db_path.parent / 'summaries', serve_dir / 'summaries')
    shutil.copytree(db_path.parent / 'data', serve_dir / 'data')
    (serve_dir / 'local.json').write_text(json.dumps({
        'title': 'Cygnet',
        'icon': '🦢',
        'databases': _DEFAULT_DATABASES,
        # Read even these small packs by Range request, as large ones are.
        'data': {'wholeFileMax': 0},
        'repository': 'https://github.com/example/test-wordnet/',
        'about': {
            'citation': 'Please cite <a href="#">Test Author (2025)</a> when using this resource.',
        },
        'publications': [
            'Test Author (2025). A test paper. In <em>Test Proceedings</em>.',
        ],
        'python': {'package': 'cyg'},
    }))
    return serve_dir


@pytest.fixture(scope='session')
def test_db_dir(tmp_path_factory):
    """Merge wn-en + wn-fr, and a GlossTag layer (glosstag.cyg: gleaming's
    gloss sense-tagged), into a test DB; return a directory for HTTP
    serving."""
    return _serve_dir_of(tmp_path_factory, 'serve', [
        _WORDNETS_DIR / 'wn-en.cyg',
        _WORDNETS_DIR / 'wn-fr.cyg',
        _WORDNETS_DIR / 'glosstag.cyg',
    ])


@pytest.fixture(scope='session')
def parts_db_dir(tmp_path_factory):
    """wn-en + wn-fr + wn-parts (a part and an untyped meronym of the same
    concept, a truncated gloss and its translation, a numeral, a
    pronunciation), with mouse (i9) a core concept."""
    return _serve_dir_of(tmp_path_factory, 'serve_parts', [
        _WORDNETS_DIR / 'wn-en.cyg',
        _WORDNETS_DIR / 'wn-fr.cyg',
        _WORDNETS_DIR / 'wn-parts.cyg',
    ], core_ilis=['i9'])


HUB_HYPONYMS, HUB_SIMILAR, HUB_PARTS = 560, 30, 20


def write_hub_cyg(path: Path) -> Path:
    """A synthetic wordnet with one concept of many neighbours: "hub" is a
    class hyponym of animal (i2) and has HUB_HYPONYMS hyponyms ("breed
    NNN"), HUB_SIMILAR similar concepts and HUB_PARTS parts, all with a
    lemma and a gloss.  For the relation graph's performance test."""
    concepts, lexemes, senses, glosses, relations = [], [], [], [], []

    def concept(cid: str, form: str, gloss: str) -> None:
        concepts.append(f'<Concept id="wn-hub.{cid}" class="noun"/>')
        lexemes.append(f'<Lexeme id="wn-hub-{cid}-n" language="en"><Wordform form="{form}"/></Lexeme>')
        senses.append(f'<Sense id="wn-hub-{cid}-s" signifier="wn-hub-{cid}-n" signified="wn-hub.{cid}"/>')
        glosses.append(f'<Gloss definiendum="wn-hub.{cid}" language="en">{gloss}</Gloss>')

    def relation(kind: str, source: str, target: str) -> None:
        relations.append(f'<ConceptRelation relation_type="{kind}" source="{source}" target="{target}"/>')

    concept('hub', 'hub', 'a concept with very many neighbours')
    relation('class_hyponym_of', 'wn-hub.hub', 'cili.i2')
    for i in range(HUB_HYPONYMS):
        concept(f'breed{i}', f'breed {i:03d}', f'kind number {i} of hub')
        relation('class_hyponym_of', f'wn-hub.breed{i}', 'wn-hub.hub')
    for i in range(HUB_SIMILAR):
        concept(f'alike{i}', f'alike {i:02d}', f'something like a hub, number {i}')
        relation('similar', 'wn-hub.hub', f'wn-hub.alike{i}')
    for i in range(HUB_PARTS):
        concept(f'part{i}', f'hub part {i:02d}', f'part number {i} of a hub')
        relation('part_meronym_of', f'wn-hub.part{i}', 'wn-hub.hub')
    path.write_text(textwrap.dedent('''\
        <?xml version="1.0" encoding="UTF-8"?>
        <CygnetResource id="wn-hub" label="Test Hub WordNet" version="1.0" language="en" licence="CC BY 4.0" licence_url="https://creativecommons.org/licenses/by/4.0/" url="https://example.org/" citation="A synthetic test wordnet." email="test@example.org">
        ''') + '<ConceptLayer><Concept id="cili.i2" class="noun" ili="i2"/>\n' + '\n'.join(concepts)
        + '</ConceptLayer>\n<LexemeLayer>\n' + '\n'.join(lexemes)
        + '</LexemeLayer>\n<SenseLayer>\n' + '\n'.join(senses)
        + '</SenseLayer>\n<GlossLayer>\n' + '\n'.join(glosses)
        + '</GlossLayer>\n<ConceptRelationLayer>\n' + '\n'.join(relations)
        + '</ConceptRelationLayer>\n</CygnetResource>\n', encoding='utf-8')
    return path


@pytest.fixture(scope='session')
def hub_db_dir(tmp_path_factory):
    """wn-en + the synthetic wn-hub (write_hub_cyg())."""
    hub = write_hub_cyg(tmp_path_factory.mktemp('hub_cyg') / 'wn-hub.cyg')
    return _serve_dir_of(tmp_path_factory, 'serve_hub', [_WORDNETS_DIR / 'wn-en.cyg', hub])


@pytest.fixture(scope='session')
def http_server_with_hub(hub_db_dir):
    """The wn-hub build, from its static data."""
    server, url = _start_server(str(hub_db_dir))
    yield url
    server.shutdown()


def write_parallel_cyg(path: Path) -> Path:
    """A small synthetic wordnet with several relations between one pair
    of concepts: fire causes smoke, smoke entails fire (the other way)
    and fire see_also smoke (symmetric); fire also causes ash (one
    relation alone).  For the relation graph's parallel edges.  Its
    senses have the morphological relations: smoke (n) and smoke (v) are
    a zero derivation, smoke (v) and smoker a morphological one, and
    smoky is a pertainym of smoke (n)."""
    # (id, lemma, class, gloss)
    items = [('fire', 'fire', 'noun', 'the process of combustion'),
             ('smoke', 'smoke', 'noun', 'a cloud of fine particles given off by burning'),
             ('ash', 'ash', 'noun', 'the residue that remains when something is burned'),
             ('smoke_v', 'smoke', 'verb', 'to give off smoke'),
             ('smoker', 'smoker', 'noun', 'a person who smokes tobacco'),
             ('smoky', 'smoky', 'adj', 'full of or giving off smoke')]
    rels = [('causes', 'fire', 'smoke'), ('entails', 'smoke', 'fire'),
            ('see_also', 'fire', 'smoke'), ('causes', 'fire', 'ash')]
    sense_rels = [('zero_derivation', 'smoke', 'smoke_v'),
                  ('morphological_derivation', 'smoke_v', 'smoker'),
                  ('pertainym_of', 'smoky', 'smoke')]
    sense = lambda cid: f'wn-par-{cid}-s'
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<CygnetResource id="wn-par" label="Test Parallel WordNet" version="1.0" language="en" licence="CC BY 4.0" licence_url="https://creativecommons.org/licenses/by/4.0/" url="https://example.org/" citation="A synthetic test wordnet." email="test@example.org">\n'
        '<ConceptLayer>\n' + '\n'.join(f'<Concept id="wn-par.{c}" class="{k}"/>' for c, _, k, _ in items)
        + '</ConceptLayer>\n<LexemeLayer>\n'
        + '\n'.join(f'<Lexeme id="wn-par-{c}-l" language="en"><Wordform form="{w}"/></Lexeme>' for c, w, _, _ in items)
        + '</LexemeLayer>\n<SenseLayer>\n'
        + '\n'.join(f'<Sense id="{sense(c)}" signifier="wn-par-{c}-l" signified="wn-par.{c}"/>' for c, _, _, _ in items)
        + '</SenseLayer>\n<GlossLayer>\n'
        + '\n'.join(f'<Gloss definiendum="wn-par.{c}" language="en">{g}</Gloss>' for c, _, _, g in items)
        + '</GlossLayer>\n<SenseRelationLayer>\n'
        + '\n'.join(f'<SenseRelation relation_type="{r}" source="{sense(a)}" target="{sense(b)}"/>' for r, a, b in sense_rels)
        + '</SenseRelationLayer>\n<ConceptRelationLayer>\n'
        + '\n'.join(f'<ConceptRelation relation_type="{r}" source="wn-par.{a}" target="wn-par.{b}"/>' for r, a, b in rels)
        + '</ConceptRelationLayer>\n</CygnetResource>\n', encoding='utf-8')
    return path


@pytest.fixture(scope='session')
def http_server_with_parallel(tmp_path_factory):
    """wn-en + the synthetic wn-par (write_parallel_cyg()), from its static data."""
    par = write_parallel_cyg(tmp_path_factory.mktemp('par_cyg') / 'wn-par.cyg')
    serve_dir = _serve_dir_of(tmp_path_factory, 'serve_parallel', [_WORDNETS_DIR / 'wn-en.cyg', par])
    server, url = _start_server(str(serve_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_parts(parts_db_dir):
    """The wn-parts build, from its static data."""
    server, url = _start_server(str(parts_db_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_site_config(parts_db_dir, tmp_path_factory):
    """The wn-parts build served with Cygnet's own local.json (web/local.json:
    its logo, footer, about texts), publications.json, python-docs.json,
    its icons (scripts/make_icons.py) and web/img, as the site has them."""
    own_dir = tmp_path_factory.mktemp('serve_site_config')
    _copy_serve_dir(parts_db_dir, own_dir, skip={'local.json'})
    web_dir = Path(__file__).parent.parent / 'web'
    for name in ('local.json', 'publications.json', 'python-docs.json',
                 'favicon.ico', 'icon-192.png', 'apple-touch-icon.png'):
        shutil.copy(web_dir / name, own_dir / name)
    shutil.copytree(web_dir / 'img', own_dir / 'img')
    server, url = _start_server(str(own_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_parts_database(parts_db_dir, tmp_path_factory):
    """The wn-parts build with no static data: the page reads the database."""
    own_dir = tmp_path_factory.mktemp('serve_parts_database')
    _copy_serve_dir(parts_db_dir, own_dir, skip={'data'})
    server, url = _start_server(str(own_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def valid_ili() -> str:
    """ILI of the dog synset in the test DB."""
    return 'i3'


# ---------------------------------------------------------------------------
# HTTP server fixture (used by UI tests)
# ---------------------------------------------------------------------------

def _make_handler(directory: str, ranges: bool = True, cors: bool = False):
    """A quiet handler for ``directory``.  ``ranges=False`` makes it ignore
    Range headers, as a host without range support does; ``cors=True`` lets
    pages from other origins read the files."""
    handler = type('Handler', (serve.RangeRequestHandler,),
                   {'ranges': ranges, 'cors': cors, 'quiet': True})
    return functools.partial(handler, directory=directory)


def _start_server(directory: str, ranges: bool = True, cors: bool = False) -> tuple[ThreadingHTTPServer, str]:
    """Bind an HTTP server to an ephemeral port; return (server, base_url).

    The server answers each request in its own thread: the page fetches many
    files at once, and a single-threaded server queued them (with a backlog
    of 5) until the browser's retries made the UI tests time out on a
    loaded machine.
    """
    server = ThreadingHTTPServer(('localhost', 0), _make_handler(directory, ranges, cors))
    server.daemon_threads = True
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://localhost:{port}'


# The libraries web/index.html loads from CDNs (React, d3, Babel, Tailwind,
# sql.js and its wasm).  Each test opens a fresh browser context, so without
# this every page load fetched them all again over the network.
_CDN_URLS = re.compile(
    r'^https://(unpkg\.com|d3js\.org|cdn\.tailwindcss\.com|cdnjs\.cloudflare\.com)/'
)


def _atomic_write(path: Path, data: bytes) -> None:
    """Write a file whole: parallel test workers never read half of it."""
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_bytes(data)
    os.replace(tmp, path)


# URL -> (body, content type), read from the disk cache once per worker
_CDN_FILES: dict[str, tuple[bytes, str]] = {}


def _serve_from_cdn_cache(cache: Path, route) -> None:
    """Answer a CDN request from *cache*, fetching it once if missing.

    Args:
        cache: Directory holding one body and one content-type file per URL.
        route: The Playwright route for the request.
    """
    url = route.request.url
    if url not in _CDN_FILES:
        key = hashlib.sha256(url.encode()).hexdigest()[:24]
        body_path, type_path = cache / f'{key}.body', cache / f'{key}.type'
        if not (body_path.exists() and type_path.exists()):
            response = route.fetch()
            if not response.ok:
                route.fulfill(response=response)
                return
            _atomic_write(body_path, response.body())
            _atomic_write(type_path, response.headers.get('content-type', '').encode())
        _CDN_FILES[url] = (body_path.read_bytes(), type_path.read_text())
    body, content_type = _CDN_FILES[url]
    route.fulfill(
        status=200,
        body=body,
        content_type=content_type or None,
        headers={'access-control-allow-origin': '*'},
    )


def _cache_dir(request, tmp_path_factory, name: str) -> Path:
    """Return a directory in pytest's cache, or a temporary one without it."""
    if request.config.cache:
        return request.config.cache.mkdir(name)
    return tmp_path_factory.mktemp(name)


@pytest.fixture
def context(context, request, tmp_path_factory):
    """pytest-playwright's browser context, with CDN files served from disk.

    The files are kept in pytest's cache directory (.pytest_cache/d/cdn), so
    they are downloaded once, not once per test.
    """
    cdn = _cache_dir(request, tmp_path_factory, 'cdn')
    context.route(_CDN_URLS, lambda route: _serve_from_cdn_cache(cdn, route))
    return context


# A phone: 375 x 812 CSS pixels, a touch screen and no hover (iPhone-sized).
PHONE = {
    'viewport': {'width': 375, 'height': 812},
    'device_scale_factor': 2,
    'has_touch': True,
    'is_mobile': True,
}


@pytest.fixture
def phone_page(browser, request, tmp_path_factory):
    """A page in a browser context the size of a phone, with touch, and
    the CDN files served from disk as for ``context``."""
    phone = browser.new_context(**PHONE)
    cdn = _cache_dir(request, tmp_path_factory, 'cdn')
    phone.route(_CDN_URLS, lambda route: _serve_from_cdn_cache(cdn, route))
    page = phone.new_page()
    yield page
    phone.close()


def _copy_serve_dir(src: Path, dst: Path, skip: set[str] = frozenset()) -> None:
    """Copy a test-server directory's entries into *dst*, skipping *skip*.

    test_db_dir contains a 'summaries/' subdirectory alongside plain files,
    so this handles both rather than repeating the dir/file branch in every
    fixture that clones it to swap out one file.
    """
    for f in src.iterdir():
        if f.name in skip:
            continue
        if f.is_dir():
            shutil.copytree(f, dst / f.name)
        else:
            shutil.copy(f, dst / f.name)


@pytest.fixture(scope='session')
def http_server(test_db_dir):
    """Session-scoped HTTP server serving the test DB directory."""
    server, url = _start_server(str(test_db_dir))
    yield url
    server.shutdown()


@pytest.fixture
def http_server_mutable(test_db_dir, tmp_path_factory):
    """A per-test HTTP server on its own copy of the test DB directory, so a
    test can change a served file (as a redeploy does) and reload.

    Yields (url, directory).
    """
    own_dir = tmp_path_factory.mktemp('serve_mutable')
    _copy_serve_dir(test_db_dir, own_dir)
    server, url = _start_server(str(own_dir))
    yield url, own_dir
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_databases_elsewhere(test_db_dir, tmp_path_factory):
    """The complete static data, with local.json naming the databases but
    neither of them served beside the page: a site that keeps them as
    release downloads and has not given their ``url``."""
    packed_dir = tmp_path_factory.mktemp('serve_databases_elsewhere')
    _copy_serve_dir(test_db_dir, packed_dir, skip={'cygnet.db.gz', 'provenance.db.gz'})
    server, url = _start_server(str(packed_dir))
    yield url
    server.shutdown()


def _local_json(directory: Path, **changes) -> None:
    """Rewrite a served directory's local.json with some keys changed."""
    path = directory / 'local.json'
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


@pytest.fixture(scope='session')
def http_server_without_ranges(test_db_dir, tmp_path_factory):
    """HTTP server that ignores Range headers, as some static hosts do,
    serving a site that would read its packs by range."""
    own_dir = tmp_path_factory.mktemp('serve_no_range')
    _copy_serve_dir(test_db_dir, own_dir)
    server, url = _start_server(str(own_dir), ranges=False)
    yield url
    server.shutdown()


def run_serve_script(directory: Path, *flags: str):
    """Start scripts/serve.py on *directory* as ``run.sh`` does, with
    *flags*; return (process, base URL) once it answers."""
    with socket.socket() as probe:          # a port the system has just handed out
        probe.bind(('localhost', 0))
        port = probe.getsockname()[1]
    script = Path(__file__).parent.parent / 'scripts' / 'serve.py'
    process = subprocess.Popen(
        [sys.executable, str(script), str(directory), '--port', str(port), '--no-browser', *flags],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f'http://localhost:{port}'
    for _ in range(100):
        if process.poll() is not None:
            break
        try:
            urllib.request.urlopen(url + '/', timeout=1).close()
            return process, url
        except OSError:
            time.sleep(0.1)
    process.kill()
    raise RuntimeError('scripts/serve.py did not start')


@pytest.fixture(scope='session')
def http_server_no_range_script(test_db_dir, tmp_path_factory):
    """``scripts/serve.py --no-range``: a host that answers every Range
    request with the whole file, serving a site that reads its packs by range."""
    own_dir = tmp_path_factory.mktemp('serve_no_range_script')
    _copy_serve_dir(test_db_dir, own_dir)
    process, url = run_serve_script(own_dir, '--no-range')
    yield url
    process.terminate()
    process.wait(timeout=10)


@pytest.fixture(scope='session')
def http_server_whole_packs(test_db_dir, tmp_path_factory):
    """The same host without ranges, serving a site whose packs are small
    enough to fetch whole (the page's default for packs under 1 MB)."""
    own_dir = tmp_path_factory.mktemp('serve_whole_packs')
    _copy_serve_dir(test_db_dir, own_dir)
    _local_json(own_dir, data={})
    server, url = _start_server(str(own_dir), ranges=False)
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_unpacked_manifest(test_db_dir, tmp_path_factory):
    """HTTP server whose data/manifest.json lists no packs, as one written
    by a build from before the packs does."""
    own_dir = tmp_path_factory.mktemp('serve_unpacked')
    _copy_serve_dir(test_db_dir, own_dir)
    manifest_path = own_dir / 'data' / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    del manifest['packs']
    manifest_path.write_text(json.dumps(manifest))
    server, url = _start_server(str(own_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_data_elsewhere(test_db_dir, tmp_path_factory):
    """The page on one server and its data/ on another, which allows
    cross-origin reads; local.json's data.url points from one to the other.

    Yields (page url, data url).
    """
    page_dir = tmp_path_factory.mktemp('serve_page_only')
    data_dir = tmp_path_factory.mktemp('serve_data_only')
    _copy_serve_dir(test_db_dir, page_dir, skip={'data'})
    shutil.copytree(test_db_dir / 'data', data_dir / 'data')
    data_server, data_url = _start_server(str(data_dir), cors=True)
    _local_json(page_dir, data={'url': f'{data_url}/data', 'wholeFileMax': 0})
    page_server, page_url = _start_server(str(page_dir))
    yield page_url, data_url
    page_server.shutdown()
    data_server.shutdown()


def _without_source_packs(directory: Path) -> None:
    """Take the sources and ids packs out of a served directory, as data
    written by a build from before them: sources and id links then come
    from the provenance databases."""
    manifest_path = directory / 'data' / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    for name in ('sources', 'ids'):
        entry = manifest['packs'].pop(name)
        for file in (entry['index'], *entry['files']):
            (directory / 'data' / file).unlink()
    manifest_path.write_text(json.dumps(manifest))


@pytest.fixture(scope='session')
def http_server_database_provenance(test_db_dir, tmp_path_factory):
    """HTTP server whose static data has no sources or ids pack."""
    own_dir = tmp_path_factory.mktemp('serve_database_provenance')
    _copy_serve_dir(test_db_dir, own_dir)
    _without_source_packs(own_dir)
    server, url = _start_server(str(own_dir))
    yield url
    server.shutdown()


@pytest.fixture()
def http_server_mutable_database_provenance(test_db_dir, tmp_path_factory):
    """As http_server_mutable, with no sources or ids pack.

    Yields (url, directory).
    """
    own_dir = tmp_path_factory.mktemp('serve_mutable_database_provenance')
    _copy_serve_dir(test_db_dir, own_dir)
    _without_source_packs(own_dir)
    server, url = _start_server(str(own_dir))
    yield url, own_dir
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_without_db(test_db_dir, tmp_path_factory):
    """HTTP server serving only the static data (web/data/), no DB config
    at all -- proves the dominant search-and-browse path works with `_db`
    never becoming non-null, since dbReady fires immediately (no
    databases.main.filename to wait on) while indexReady gates the actual
    search/concept UI.
    """
    no_db_dir = tmp_path_factory.mktemp('serve_no_db')
    _copy_serve_dir(test_db_dir, no_db_dir, skip={'local.json', 'cygnet.db.gz', 'provenance.db.gz'})
    (no_db_dir / 'local.json').write_text(json.dumps({'title': 'Cygnet'}))
    server, url = _start_server(str(no_db_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_config(test_db_dir, tmp_path_factory):
    """HTTP server like http_server but also serves a local.json config file.

    The config sets searchLanguage='fr' and displayLanguage='fr' so tests
    can verify that local.json seeds the correct UI defaults on page load.
    """
    config_dir = tmp_path_factory.mktemp('serve_config')
    _copy_serve_dir(test_db_dir, config_dir, skip={'local.json'})
    (config_dir / 'local.json').write_text(json.dumps({
        'searchLanguage': 'fr',
        'displayLanguage': 'fr',
        'databases': _DEFAULT_DATABASES,
    }))
    server, url = _start_server(str(config_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_direction_swaps(test_db_dir, tmp_path_factory):
    """HTTP server like http_server but wn-en's precomputed summary also
    has a directionSwaps entry, as if the pre-merge check
    (cygnet_build/steps/00_check_relation_directions.py) had found and corrected a
    reversed relation type for it -- lets UI tests verify the "Direction
    corrections" card without needing a resource that's actually
    reversed in the tiny test corpus.
    """
    swaps_dir = tmp_path_factory.mktemp('serve_direction_swaps')
    _copy_serve_dir(test_db_dir, swaps_dir, skip={'summaries'})
    shutil.copytree(test_db_dir / 'summaries', swaps_dir / 'summaries')
    summary_path = swaps_dir / 'summaries' / 'wn-en.json'
    summary = json.loads(summary_path.read_text())
    summary['directionSwaps'] = [
        {'relationType': 'hypernym', 'reversed': 71, 'comparable': 77, 'reversedShare': 0.922},
    ]
    summary_path.write_text(json.dumps(summary))
    server, url = _start_server(str(swaps_dir))
    yield url
    server.shutdown()


def _serve_broken_db(test_db_dir: Path, broken_dir: Path, skip: set[str] = frozenset()):
    """Start a server on a copy of the test site whose cygnet.db.gz is a
    valid SQLite file missing the core tables (synsets, senses, etc.)."""
    _copy_serve_dir(test_db_dir, broken_dir, skip=skip)
    raw_path = broken_dir / 'cygnet_broken.db'
    conn = sqlite3.connect(raw_path)
    conn.execute('CREATE TABLE unrelated_table (x INTEGER)')
    conn.commit()
    conn.close()
    with open(raw_path, 'rb') as fh, gzip.open(broken_dir / 'cygnet.db.gz', 'wb') as gz:
        gz.write(fh.read())
    raw_path.unlink()
    return _start_server(str(broken_dir))


@pytest.fixture(scope='session')
def http_server_with_broken_db(test_db_dir, tmp_path_factory):
    """HTTP server whose cygnet.db.gz has none of the core tables, beside
    static data that is whole: the page never needs the database, so it
    must work."""
    server, url = _serve_broken_db(test_db_dir, tmp_path_factory.mktemp('serve_broken_db'))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_only_a_broken_db(test_db_dir, tmp_path_factory):
    """The same broken database with no static data, so the page loads it
    — simulates a schema mismatch, so tests can confirm the UI surfaces an
    error rather than silently reaching the ready state (cachedExec()
    swallows query errors).
    """
    server, url = _serve_broken_db(
        test_db_dir, tmp_path_factory.mktemp('serve_only_broken_db'), skip={'data'})
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_database_before_subtypes(test_db_dir, tmp_path_factory):
    """A site as built before relation subtypes were stored: a database
    whose relation tables have no subtype columns, and no static data, so
    the page reads everything from that database."""
    old_dir = tmp_path_factory.mktemp('serve_before_subtypes')
    _copy_serve_dir(test_db_dir, old_dir, skip={'data'})
    raw_path = old_dir / 'cygnet.db'
    raw_path.write_bytes(gzip.decompress((old_dir / 'cygnet.db.gz').read_bytes()))
    conn = sqlite3.connect(raw_path)
    for table in ('concept_relations', 'sense_relations'):
        conn.executescript(f'''
            CREATE TABLE before_subtypes AS
                SELECT rowid AS rowid, source_rowid, target_rowid, type_rowid FROM {table};
            DROP TABLE {table};
            ALTER TABLE before_subtypes RENAME TO {table};
        ''')
    conn.commit()
    conn.close()
    (old_dir / 'cygnet.db.gz').write_bytes(gzip.compress(raw_path.read_bytes()))
    raw_path.unlink()
    server, url = _start_server(str(old_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_broken_relations_json(test_db_dir, tmp_path_factory):
    """HTTP server whose relations.json is a 404 — confirms the app falls
    back to raw relation names instead of crashing or silently absorbing
    an unexpected response shape.
    """
    broken_dir = tmp_path_factory.mktemp('serve_broken_relations')
    _copy_serve_dir(test_db_dir, broken_dir, skip={'relations.json'})
    server, url = _start_server(str(broken_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_branding(test_db_dir, tmp_path_factory):
    """HTTP server serving a local.json with full header branding.

    Sets title='TestWN', icon='🧪', name='TWN', and a custom logo with
    name='TWN' so tests can verify both header sides are customisable.
    """
    branding_dir = tmp_path_factory.mktemp('serve_branding')
    _copy_serve_dir(test_db_dir, branding_dir, skip={'local.json'})
    (branding_dir / 'local.json').write_text(json.dumps({
        'title': 'TestWN',
        'icon': '🧪',
        'name': 'TWN',
        'url': 'https://example.org/testwn',
        'logo': {
            'src': 'omw-logo.svg',
            'url': 'https://omwn.org',
            'alt': 'Test Wordnet',
            'name': 'TWN',
        },
        'databases': _DEFAULT_DATABASES,
    }))
    server, url = _start_server(str(branding_dir))
    yield url
    server.shutdown()


@pytest.fixture(scope='session')
def http_server_with_malicious_config(test_db_dir, tmp_path_factory):
    """HTTP server with a local.json whose HTML-valued fields mix a legitimate
    tag with an XSS payload, so tests can confirm sanitiseHtml() strips the
    payload but keeps rendering the legitimate markup.
    """
    payload = '<script>window.__config_xss_fired=true;</script><img src=x onerror="window.__config_xss_fired=true;"><em>legit</em>'
    config_dir = tmp_path_factory.mktemp('serve_malicious_config')
    _copy_serve_dir(test_db_dir, config_dir, skip={'local.json'})
    (config_dir / 'local.json').write_text(json.dumps({
        'header': payload,
        'footer': payload,
        'about': {'intro': payload, 'languageData': payload},
        'publications': [payload],
        'databases': _DEFAULT_DATABASES,
    }))
    server, url = _start_server(str(config_dir))
    yield url
    server.shutdown()

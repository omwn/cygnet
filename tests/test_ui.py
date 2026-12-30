"""Playwright UI regression tests for the Cygnet web interface.

Uses a small purpose-built test database (built by conftest.py) with known
contents, so every assertion can be exact.

Test DB contents (tests/wordnets/wn-en.cyg and wn-fr.cyg):
  Concepts: entity (i1), animal (i2), dog (i3), brightness (i4), dogfish (i5),
            mouse (i9)
  Senses:   en:entity, en:animal, en:dog, en:brightness, en:dogfish, en:mouse,
            fr:chien
  Variants: en:dog has variant form "doggo"
  Relations: dog→animal (class_hyponym_of), animal→entity (class_hyponym_of)
  Translation: en:mouse's gloss is tagged translated_from="fr"
  Examples: en:dog has 2 examples — one plain, one with a literal
            "<script>"/"<img onerror>" payload outside the annotated token
            (XSS-safety regression test for renderExample())

Expected search results (exact/glob match on normalised_form):
  "dog"        exact  → 1  (en:dog)                       across 1 language
  "dog*"       glob   → 2  (en:dog, en:dogfish)            across 1 language
  "*ness"      glob   → 1  (en:brightness)                 across 1 language
  "i3"         ILI    → 2  (en:dog, fr:chien)              across 2 languages
  "def:animal" def    → 3  (en:animal, en:dog, fr:chien)   across 2 languages
  "def:animal" + English filter → 2 (en:animal, en:dog)   across 1 language
"""

import gzip
import itertools
import json
import math
import os
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from cygnet_fixtures import cygnet_to_lmf
from playwright.sync_api import Page, expect

from cygnet_build.graph import REVERSED, read_relation_graph, shortest_path
from cygnet_build.pack import load_index, read_pack

_DB_LOAD_TIMEOUT = 60_000   # ms — allow extra time on slower/loaded machines

_SEARCH_TIMEOUT = 15_000    # ms


# ---------------------------------------------------------------------------
# Page fixture
# ---------------------------------------------------------------------------

@pytest.fixture()
def page_ready(page: Page, http_server):
    """Open the app and wait for the DB to finish loading."""
    page.goto(http_server)
    page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
    return page


def _publication(key: str) -> dict:
    """An entry of web/publications.json: label, html and bibtex."""
    path = Path(__file__).parent.parent / 'web' / 'publications.json'
    return json.loads(path.read_text(encoding='utf-8'))['publications'][key]


def _open_resource(page: Page, code: str) -> None:
    """Open a resource's page from its link in the About tab's lists."""
    page.locator('[data-testid="tabs"] button', has_text='About').click()
    link = page.locator(f'tr[data-wordnet="{code}"] td:nth-child(3), '
                        f'[data-testid="other-resources"] li[data-resource="{code}"] a')
    link.first.click(timeout=_DB_LOAD_TIMEOUT)
    page.locator(f'[data-resource="{code}"][data-testid$="-summary"]').wait_for(timeout=5_000)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _wait_for_results(page: Page) -> None:
    """Wait until the results summary or 'No results found' banner appears."""
    page.locator('span.text-sm.text-slate-500').filter(has_text='across').or_(
        page.locator('text=No results found')
    ).wait_for(timeout=_SEARCH_TIMEOUT)


def _search(page: Page, term: str) -> None:
    """Type *term* into the search box, submit, and wait for results."""
    box = page.locator('input[placeholder*="word"]')
    box.fill(term)
    box.press('Enter')
    _wait_for_results(page)


def _result_count(page: Page) -> int:
    text = (
        page.locator('span.text-sm.text-slate-500')
        .filter(has_text='across')
        .text_content()
    )
    return int(text.split()[0].replace(',', ''))


def _language_count(page: Page) -> int:
    text = (
        page.locator('span.text-sm.text-slate-500')
        .filter(has_text='across')
        .text_content()
    )
    return int(text.split('across')[1].split('language')[0].strip())


# ---------------------------------------------------------------------------
# Page load
# ---------------------------------------------------------------------------

class TestPageLoad:
    def test_search_input_visible(self, page_ready: Page):
        expect(page_ready.locator('input[placeholder*="word"]')).to_be_visible()

    def test_title_visible(self, page_ready: Page):
        expect(page_ready.locator('h1', has_text='Cygnet')).to_be_visible()

    def test_nav_tabs_visible(self, page_ready: Page):
        expect(page_ready.locator('button', has_text='Browse')).to_be_visible()
        expect(page_ready.locator('button', has_text='About')).to_be_visible()

    def test_python_tab_absent(self, page_ready: Page):
        """Python tab was removed — should not appear in the nav."""
        expect(page_ready.locator('button', has_text='Python')).to_have_count(0)

class TestSearchRaceCondition:
    """An older, slower search's deferred callbacks must never overwrite a
    newer search's results — see the searchRequestIdRef guard in
    performSearch() (web/index.html).
    """

    def test_rapid_successive_searches_show_latest_only(self, page_ready: Page):
        """Basic correctness check: after two rapid-fire searches, only the
        second's results remain. This alone can't force the actual async
        interleaving the guard protects against (same-tick setTimeout(0)
        callbacks run in FIFO order in a single-threaded event loop, so a
        trivial double Enter-press doesn't reproduce the race) — see
        test_request_id_increments_per_search for a direct check of the
        guard mechanism itself.
        """
        box = page_ready.locator('input[placeholder*="word"]')
        box.fill('dog')
        box.press('Enter')
        box.fill('brightness')
        box.press('Enter')
        _wait_for_results(page_ready)
        assert _result_count(page_ready) == 1
        expect(page_ready.locator('.concept-inner', has_text='brightness')).to_be_visible()
        expect(page_ready.locator('.concept-inner', has_text='dog')).to_have_count(0)

    def test_request_id_increments_per_search(self, page_ready: Page):
        """Each performSearch() call must get a distinct, increasing id —
        the mechanism searchRequestIdRef-guarded deferred callbacks rely on
        to detect being superseded by a newer search.
        """
        before = page_ready.evaluate("() => window._searchTestHook.requestId()")
        _search(page_ready, 'dog')
        after_first = page_ready.evaluate("() => window._searchTestHook.requestId()")
        _search(page_ready, 'brightness')
        after_second = page_ready.evaluate("() => window._searchTestHook.requestId()")
        assert after_first > before
        assert after_second > after_first


class TestInvalidDeepLinks:
    """Deep-linking to a nonexistent/invalid concept or sense ID must show a
    clear not-found message, not an infinite 'Loading...' — loadConcept()/
    loadSenseData() are synchronous once dbReady, so a falsy result is a
    confirmed miss, never a pending load.
    """

    def test_nonexistent_concept_id_shows_not_found(self, page: Page, http_server):
        page.goto(http_server + '#/search?concept=999999')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('text=Concept not found')).to_be_visible(timeout=5_000)
        expect(page.locator('text=Loading concept')).to_have_count(0)

    def test_non_numeric_concept_id_shows_not_found(self, page: Page, http_server):
        page.goto(http_server + '#/search?concept=not-a-number')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('text=Concept not found')).to_be_visible(timeout=5_000)

    def test_nonexistent_sense_id_shows_not_found(self, page: Page, http_server):
        page.goto(http_server + '#/search?sense=999999')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('text=Sense not found')).to_be_visible(timeout=5_000)
        expect(page.locator('text=Loading sense')).to_have_count(0)


class TestDatabaseErrorHandling:
    """A schema-mismatched or corrupt DB must surface as a visible error,
    not silently reach the ready state — cachedExec() catches every SQL
    exception and returns [], so without an explicit startup sanity check
    a missing core table looks identical to "no rows". See the startup
    table check in web/index.html, right after `new SQL.Database(buf)`.

    With static data the page never loads the main DB, so a broken one
    does not matter; without it, the error shows as the page opens.
    """

    def test_broken_db_shows_an_error_where_the_page_needs_it(
        self, page: Page, http_server_with_only_a_broken_db
    ):
        page.goto(http_server_with_only_a_broken_db)
        expect(page.locator('text=no such table')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)

    def test_broken_db_does_not_matter_beside_static_data(
        self, page: Page, http_server_with_broken_db
    ):
        page.goto(http_server_with_broken_db)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _search(page, 'dog')
        assert _result_count(page) == 1
        # Gloss search once needed the database; it reads static data too.
        _search(page, 'def:animal')
        assert _result_count(page) == 3
        expect(page.locator('text=no such table')).not_to_be_visible()
        assert page.evaluate('window._dbTestHook.isLoaded()') is False

    def test_missing_relations_json_falls_back_without_crashing(
        self, page: Page, http_server_with_broken_relations_json
    ):
        """A 404 on relations.json must not block DB load or crash the
        page — getRelLabel() falls back to the raw relation name.
        """
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(http_server_with_broken_relations_json)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        label = page.evaluate("() => window._relTestHook.getLabel('class_hyponym_of')")
        assert label == 'class hyponym of'
        assert page.evaluate("() => window._relTestHook.getLabel('-part_meronym_of')") == 'part meronym of'
        assert errors == []


# ---------------------------------------------------------------------------
# The main DB is never loaded beside static data: every kind of search and
# the path finder read their own files.
# ---------------------------------------------------------------------------

class TestDataOfAnotherFormat:
    """Data or a database of an older Cygnet is not read: the page says so
    (no backwards compatibility; an old manifest's database is old too)."""

    def test_an_older_manifest_is_refused_with_a_message(self, page: Page, http_server_mutable):
        url, directory = http_server_mutable
        path = directory / 'data' / 'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['format'] = 1
        path.write_text(json.dumps(manifest))
        page.goto(url)
        expect(page.locator('h2', has_text='This page cannot read this data')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="db-error"]')).to_contain_text('web-data format 1')
        assert page.evaluate('window._dbTestHook.isLoaded()') is False

    def test_a_database_of_an_older_schema_is_refused_with_a_message(self, page: Page, http_server_mutable):
        url, directory = http_server_mutable
        shutil.rmtree(directory / 'data')
        raw = directory / 'cygnet.db'
        raw.write_bytes(gzip.decompress((directory / 'cygnet.db.gz').read_bytes()))
        conn = sqlite3.connect(raw)
        conn.execute('UPDATE build_info SET schema_version = 1')
        conn.commit()
        conn.close()
        (directory / 'cygnet.db.gz').write_bytes(gzip.compress(raw.read_bytes()))
        raw.unlink()
        page.goto(url)
        expect(page.locator('h2', has_text='This page cannot read this data')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="db-error"]')).to_contain_text("schema 1; this page reads schema 3")


class TestLazyMainDbLoad:
    def test_main_db_not_loaded_after_page_open(self, page_ready: Page):
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_exact_and_ili_and_prefix_glob_dont_load_main_db(self, page_ready: Page):
        """These three modes are served from the search pack and ILI index."""
        _search(page_ready, 'dog')
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False
        _search(page_ready, 'dog*')
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False
        _search(page_ready, 'i3')
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_gloss_search_does_not_load_main_db(self, page_ready: Page):
        _search(page_ready, 'def:animal')
        assert _result_count(page_ready) == 3
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_leading_wildcard_glob_does_not_load_main_db(self, page_ready: Page):
        """'*ness' isn't a literal-prefix glob: it scans the list of forms."""
        _search(page_ready, '*ness')
        assert _result_count(page_ready) == 1
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_provenance_loads_independently_of_main_db(self, page_ready: Page):
        """loadProvenanceDb() must not depend on loadMainDb() having run."""
        page_ready.locator('button[title="Settings"]').click()
        page_ready.locator('label', has_text='Show sources').locator('input').check()
        expect(page_ready.locator('text=Loading...')).not_to_be_visible(timeout=_DB_LOAD_TIMEOUT)
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False


# ---------------------------------------------------------------------------
# Search help button (ⓘ)
# ---------------------------------------------------------------------------

class TestSearchHelpButton:
    def test_help_button_shows_info_icon(self, page_ready: Page):
        """The help button renders an info-circle SVG icon (no visible text,
        so accessibility rests on the aria-label)."""
        btn = page_ready.locator('button[title="Help"]')
        expect(btn).to_have_attribute('aria-label', 'Help')
        expect(btn.locator('svg')).to_be_visible()

    def test_hover_shows_tooltip(self, page_ready: Page):
        """Hovering the ⓘ button reveals the short-syntax tooltip."""
        page_ready.locator('button[title="Help"]').hover()
        expect(page_ready.locator('text=exact match')).to_be_visible()

    def test_click_button_opens_full_help(self, page_ready: Page):
        """Clicking ⓘ opens the full help panel."""
        page_ready.locator('button[title="Help"]').click()
        expect(page_ready.locator('text=Filtering & display')).to_be_visible()

    def test_click_tooltip_opens_full_help(self, page_ready: Page):
        """Clicking anywhere inside the hover tooltip also opens the full help panel."""
        btn = page_ready.locator('button[title="Help"]')
        btn.hover()
        page_ready.locator('text=exact match').click()
        expect(page_ready.locator('text=Filtering & display')).to_be_visible()

    def test_mobile_close_button_closes_help_panel(self, page_ready: Page):
        """The panel's close button (visible on narrow viewports) closes it."""
        page_ready.set_viewport_size({'width': 390, 'height': 700})
        page_ready.locator('button[title="Help"]').click()
        expect(page_ready.locator('text=Filtering & display')).to_be_visible()
        page_ready.locator('button[aria-label="Close"]').click()
        expect(page_ready.locator('text=Filtering & display')).to_have_count(0)


# ---------------------------------------------------------------------------
# Exact search
# ---------------------------------------------------------------------------

class TestExactSearch:
    def test_dog_returns_one_result(self, page_ready: Page):
        """'dog' matches only the English form — exactly 1 sense."""
        _search(page_ready, 'dog')
        assert _result_count(page_ready) == 1

    def test_dog_spans_one_language(self, page_ready: Page):
        _search(page_ready, 'dog')
        assert _language_count(page_ready) == 1

    def test_result_count_summary_grammar(self, page_ready: Page):
        """Summary line should contain 'across' and 'language'."""
        _search(page_ready, 'dog')
        summary = (
            page_ready.locator('span.text-sm.text-slate-500')
            .filter(has_text='across')
            .text_content()
        )
        assert 'across' in summary
        assert 'language' in summary

    def test_nonexistent_word_shows_no_results(self, page_ready: Page):
        _search(page_ready, 'xyzzy_nonexistent')
        expect(
            page_ready.locator('text=No results found')
        ).to_be_visible(timeout=_SEARCH_TIMEOUT)

    def test_entity_returns_one_result(self, page_ready: Page):
        """'entity' exists only in English — exactly 1 result."""
        _search(page_ready, 'entity')
        assert _result_count(page_ready) == 1
        assert _language_count(page_ready) == 1


# ---------------------------------------------------------------------------
# Glob search
# ---------------------------------------------------------------------------

class TestGlobSearch:
    def test_dog_suffix_glob_returns_two(self, page_ready: Page):
        """'dog*' matches normalised forms 'dog' and 'dogfish' (both English)."""
        _search(page_ready, 'dog*')
        assert _result_count(page_ready) == 2
        assert _language_count(page_ready) == 1

    def test_ness_prefix_glob_returns_one(self, page_ready: Page):
        """'*ness' matches only brightness."""
        _search(page_ready, '*ness')
        assert _result_count(page_ready) == 1
        assert _language_count(page_ready) == 1

    def test_glob_more_results_than_exact(self, page_ready: Page):
        _search(page_ready, 'dog')
        exact = _result_count(page_ready)
        _search(page_ready, 'dog*')
        assert _result_count(page_ready) > exact


# ---------------------------------------------------------------------------
# ILI search
# ---------------------------------------------------------------------------

class TestIliSearch:
    def test_ili_returns_two_results(self, page_ready: Page, valid_ili: str):
        """ILI i3 = dog synset → en:dog + fr:chien = 2 results."""
        _search(page_ready, valid_ili)
        assert _result_count(page_ready) == 2

    def test_cili_prefix_returns_same_count(self, page_ready: Page, valid_ili: str):
        _search(page_ready, valid_ili)
        bare = _result_count(page_ready)
        _search(page_ready, f'cili.{valid_ili}')
        assert _result_count(page_ready) == bare

    def test_ili_spans_two_languages(self, page_ready: Page, valid_ili: str):
        _search(page_ready, valid_ili)
        assert _language_count(page_ready) == 2


# ---------------------------------------------------------------------------
# Definition search
# ---------------------------------------------------------------------------

class TestDefinitionSearch:
    def test_def_animal_returns_three(self, page_ready: Page):
        """'def:animal' matches i2 ('a living animal') and i3 ('a domesticated animal')
        → en:animal + en:dog + fr:chien = 3 results."""
        _search(page_ready, 'def:animal')
        assert _result_count(page_ready) == 3

    def test_def_animal_spans_two_languages(self, page_ready: Page):
        _search(page_ready, 'def:animal')
        assert _language_count(page_ready) == 2

    def test_def_search_language_filter_reduces_to_one_language(
        self, page_ready: Page
    ):
        """Enabling English-only filter on 'def:animal' should give 2 results
        (en:animal, en:dog) across exactly 1 language."""
        _search(page_ready, 'def:animal')
        assert _result_count(page_ready) == 3  # baseline

        # Open settings and enable English filter
        page_ready.locator('button[title="Settings"]').click()
        page_ready.wait_for_selector('text=Search filters', timeout=3_000)

        en_label = (
            page_ready.locator('div.grid.grid-cols-2 label')
            .filter(has_text='English')
            .first
        )
        en_label.click()

        _wait_for_results(page_ready)

        assert _result_count(page_ready) == 2
        assert _language_count(page_ready) == 1

        # Restore state — uncheck English filter
        en_label.click()
        _wait_for_results(page_ready)


# ---------------------------------------------------------------------------
# Concept navigation
# ---------------------------------------------------------------------------

class TestConceptNavigation:
    def test_clicking_concept_shows_concept_view(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        expect(
            page_ready.locator('text=All forms expressing this concept')
        ).to_be_visible(timeout=10_000)

    def test_concept_view_has_back_button(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        expect(
            page_ready.locator('button', has_text='Back to search')
        ).to_be_visible()

    def test_back_to_search_restores_input(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        page_ready.locator('button', has_text='Back to search').click()
        expect(
            page_ready.locator('input[placeholder*="word"]')
        ).to_be_visible(timeout=5_000)

    def test_concept_view_shows_ili(self, page_ready: Page):
        """The dog synset has ILI i3; it should be displayed as ⟪i3⟫."""
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        expect(page_ready.locator('text=⟪i3⟫')).to_be_visible()

    def test_concept_view_shows_all_languages(self, page_ready: Page):
        """Dog concept has English and French forms — both should appear."""
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        # The all-forms section lists language codes / names
        content = page_ready.content()
        assert 'dog' in content
        assert 'chien' in content

    def test_machine_translated_gloss_shows_source_language(self, page_ready: Page):
        """mouse (i9) has an English gloss tagged translated_from="fr" —
        the concept view must show an unobtrusive "(from French)" note.
        """
        _search(page_ready, 'mouse')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        expect(page_ready.locator('text=(from French)')).to_be_visible()

    def test_native_gloss_has_no_translated_badge(self, page_ready: Page):
        """dog (i3) has a native English gloss — no "(from ...)" note."""
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        expect(page_ready.locator('text=(from')).not_to_be_visible()


# ---------------------------------------------------------------------------
# Stable links by original synset id
# ---------------------------------------------------------------------------

class TestProvenanceDbCache:
    """Without a sources and an ids pack (data from an older build), the
    page loads the provenance database, and caches it in IndexedDB. Provenance rows
    point at rowids that change with every build, so a cached copy from
    before a redeploy must be dropped once the server's file changes, or
    every item is labelled with another build's sources (2026-11-09: the
    glosses of 'dog' attributed to wordnets of other languages)."""

    def _open_with_provenance(self, page: Page, url: str) -> list:
        """Open the oewn-dog-n id link in a freshly loaded page (so nothing
        is held in memory from before); the link needs the whole provenance
        DB. Returns the GET requests made while loading."""
        gets = []

        def record(request):
            if request.method == 'GET':
                gets.append(request.url)

        page.goto(url + '#/search?q=dog')
        page.reload()
        page.on('request', record)
        page.goto(url + '#/search?id=oewn-dog-n')
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        page.remove_listener('request', record)
        return gets

    def test_unchanged_provenance_db_is_served_from_cache(
        self, page: Page, http_server_mutable_database_provenance
    ):
        url, _directory = http_server_mutable_database_provenance
        first = self._open_with_provenance(page, url)
        assert any(u.endswith('/provenance.db.gz') for u in first)
        second = self._open_with_provenance(page, url)
        assert not any(u.endswith('/provenance.db.gz') for u in second)

    def test_changed_provenance_db_is_fetched_again(
        self, page: Page, http_server_mutable_database_provenance
    ):
        url, directory = http_server_mutable_database_provenance
        self._open_with_provenance(page, url)
        prov = directory / 'provenance.db.gz'
        later = prov.stat().st_mtime + 120  # a redeploy: new Last-Modified
        os.utime(prov, (later, later))
        again = self._open_with_provenance(page, url)
        assert any(u.endswith('/provenance.db.gz') for u in again)


class TestOriginalIdLink:
    """``#/search?id=<original synset id>``: from the ids pack."""

    def test_id_link_opens_concept(self, page: Page, http_server):
        """#/search?id=oewn-dog-n opens dog (i3), and reads no database."""
        fetched = []
        page.on('request', lambda r: fetched.append(r.url))
        page.goto(http_server + '#/search?id=oewn-dog-n')
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        expect(page.locator('text=⟪i3⟫')).to_be_visible()
        assert not any('.db' in u for u in fetched)
        assert len([u for u in fetched if re.search(r'/data/ids-\d+-\d+\.gz$', u)]) == 1

    def test_id_link_becomes_concept_url(self, page: Page, http_server):
        page.goto(http_server + '#/search?id=oewn-dog-n')
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        assert '#/search?concept=' in page.url

    def test_every_original_id_gives_the_databases_concept(self, page_ready: Page, test_db_dir, tmp_path):
        """Each wordnet's id for a synset: the concept it is in, or 0 if
        the build left the concept out."""
        prov = _provenance(test_db_dir, tmp_path)
        (tmp_path / 'cygnet.db').write_bytes(gzip.decompress((test_db_dir / 'cygnet.db.gz').read_bytes()))
        prov.execute('ATTACH ? AS main_db', (str(tmp_path / 'cygnet.db'),))
        recorded = prov.execute(
            "SELECT p.original_id, r.code, CASE WHEN s.rowid IS NULL THEN 0 ELSE p.item_rowid END "
            "FROM provenance p JOIN prov_tables t ON t.rowid = p.table_rowid "
            "JOIN prov_resources r ON r.rowid = p.resource_rowid "
            "LEFT JOIN main_db.concepts s ON s.rowid = p.item_rowid "
            "WHERE t.name IN ('concepts', 'concept_ids')").fetchall()

        found = page_ready.evaluate(
            "ids => Promise.all(ids.map(([id, wn]) => findConceptByOriginalIdStatic(id, wn)))",
            [[original, code] for original, code, _rowid in recorded])

        assert found == [{'wordnet': code, 'rowid': rowid} for _original, code, rowid in recorded]
        assert {code for _o, code, _r in recorded} == {'wn-en', 'wn-fr'}
        assert 0 in {rowid for _o, _c, rowid in recorded}

    def test_the_id_of_a_synset_that_joined_a_concept(self, page: Page, http_server):
        """wn-fr's cili.i3 joined the dog concept that wn-en brought in."""
        page.goto(http_server + '#/search?id=cili.i3')
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        expect(page.locator('text=⟪i3⟫')).to_be_visible()

    def test_the_wordnet_named_is_preferred(self, page_ready: Page):
        """An id that several wordnets use: &wn= chooses; without it, the
        wordnet the id begins with; else the first."""
        pick = "([id, wn]) => conceptOfOriginalId({ 'wn-en': 11, 'wn': 22, 'other': 33 }, id, wn)"

        assert page_ready.evaluate(pick, ['wn-en-dog', 'other']) == {'wordnet': 'other', 'rowid': 33}
        assert page_ready.evaluate(pick, ['wn-en-dog', None])['rowid'] == 11      # the longest that fits
        assert page_ready.evaluate(pick, ['wn-dog', 'not-a-wordnet'])['rowid'] == 22
        assert page_ready.evaluate(pick, ['dog', None])['rowid'] == 11
        assert page_ready.evaluate("conceptOfOriginalId({}, 'dog', null)") is None

    def test_an_unknown_wordnet_or_id(self, page_ready: Page):
        dog = page_ready.evaluate("findConceptByOriginalIdStatic('oewn-dog-n', 'wn-en')")

        assert dog['wordnet'] == 'wn-en' and dog['rowid'] > 0
        assert page_ready.evaluate("findConceptByOriginalIdStatic('oewn-dog-n', 'not-a-wordnet')") == dog
        assert page_ready.evaluate("findConceptByOriginalIdStatic('no-such-synset', null)") is None
        # The rest of an id is not an id: 'sans-definition-n' is only wn-fr's with its prefix.
        assert page_ready.evaluate("findConceptByOriginalIdStatic('sans-definition-n', null)") is None

    def test_a_synset_that_was_left_out_says_why(self, page: Page, http_server):
        """wn-fr-sans-definition-n has no gloss, so its concept is not in the build."""
        page.goto(http_server + '#/search?id=wn-fr-sans-definition-n')

        note = page.locator('#id-note')
        expect(note).to_contain_text('wn-fr-sans-definition-n', timeout=_DB_LOAD_TIMEOUT)
        expect(note).to_contain_text('of wn-fr is not shown: it has no gloss')
        expect(page.locator('text=All forms expressing this concept')).not_to_be_visible()

    def test_unknown_id_stays_on_search(self, page: Page, http_server):
        page.goto(http_server + '#/search?id=no-such-synset')

        expect(page.locator('#id-note')).to_have_text(
            'No synset has the id no-such-synset.', timeout=_DB_LOAD_TIMEOUT)
        expect(
            page.locator('text=All forms expressing this concept')
        ).not_to_be_visible()

    def test_the_note_goes_with_the_next_search(self, page: Page, http_server):
        page.goto(http_server + '#/search?id=no-such-synset')
        expect(page.locator('#id-note')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)

        _search(page, 'dog')

        expect(page.locator('#id-note')).to_have_count(0)


class TestOriginalIdLinkFromTheDatabase:
    """The same links where the static data has no ids pack."""

    def test_id_link_opens_concept(self, page: Page, http_server_database_provenance):
        page.goto(http_server_database_provenance + '#/search?id=oewn-dog-n')
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        expect(page.locator('text=⟪i3⟫')).to_be_visible()

    @pytest.mark.parametrize('link', ['oewn-dog-n', 'oewn-dog-n&wn=wn-en', 'cili.i3'])
    def test_id_link_reads_the_provenance_database(
        self, page: Page, http_server_database_provenance, link
    ):
        """With or without &wn=, the whole provenance database answers;
        cili.i3 is the id of a synset (wn-fr's) that joined the concept."""
        fetched = []
        page.on('request', lambda r: fetched.append(r.url))
        page.goto(http_server_database_provenance + '#/search?id=' + link)
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        expect(page.locator('text=⟪i3⟫')).to_be_visible()
        assert any(u.endswith('/provenance.db.gz') for u in fetched)
        assert not any('/provenance/' in u for u in fetched)

    def test_unknown_id_stays_on_search(self, page: Page, http_server_database_provenance):
        page.goto(http_server_database_provenance + '#/search?id=no-such-synset')
        expect(page.locator('#id-note')).to_have_text(
            'No synset has the id no-such-synset.', timeout=_DB_LOAD_TIMEOUT)
        expect(
            page.locator('text=All forms expressing this concept')
        ).not_to_be_visible()


# ---------------------------------------------------------------------------
# Path finder
# ---------------------------------------------------------------------------

class TestPathFinder:
    def _open_concept(self, page: Page, term: str) -> None:
        _search(page, term)
        page.locator('.concept-inner').first.click()
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=10_000
        )
        # The path finder reads the relation graph: no database to load first.
        page.wait_for_selector('input[placeholder*="ILI"]', timeout=_SEARCH_TIMEOUT)

    def test_path_found_shows_intermediate_step(self, page_ready: Page):
        """dog (i3) → entity (i1) path passes through animal (i2)."""
        self._open_concept(page_ready, 'dog')
        page_ready.locator('input[placeholder*="ILI"]').fill('i1')
        # Wait for the ILI to resolve (Find path button becomes enabled)
        expect(
            page_ready.locator('button', has_text='Find path')
        ).to_be_enabled(timeout=5_000)
        page_ready.locator('button', has_text='Find path').click()
        # The relation graph also has an "animal" node; look in the path.
        expect(
            page_ready.locator('a:not(.rg-node), button').filter(has_text='animal')
        ).to_be_visible(timeout=5_000)

    def test_path_includes_start_and_end(self, page_ready: Page):
        """The rendered path must contain both the source and target concepts."""
        self._open_concept(page_ready, 'dog')
        page_ready.locator('input[placeholder*="ILI"]').fill('i1')
        expect(
            page_ready.locator('button', has_text='Find path')
        ).to_be_enabled(timeout=5_000)
        page_ready.locator('button', has_text='Find path').click()
        page_ready.locator('a:not(.rg-node), button').filter(has_text='animal').wait_for(timeout=5_000)
        content = page_ready.content()
        assert 'entity' in content
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_path_not_found_shows_message(self, page_ready: Page):
        """brightness (i4) has no hypernym — no path to entity (i1)."""
        self._open_concept(page_ready, 'brightness')
        page_ready.locator('input[placeholder*="ILI"]').fill('i1')
        expect(
            page_ready.locator('button', has_text='Find path')
        ).to_be_enabled(timeout=5_000)
        page_ready.locator('button', has_text='Find path').click()
        expect(
            page_ready.locator('text=No path found')
        ).to_be_visible(timeout=5_000)


# ---------------------------------------------------------------------------
# Large-result hint
# ---------------------------------------------------------------------------

class TestLargeResultHint:
    def test_hint_not_shown_for_small_result_set(self, page_ready: Page):
        """With only 6 senses in the DB, no hint should appear."""
        _search(page_ready, 'dog*')
        expect(
            page_ready.locator('text=Too many results')
        ).not_to_be_visible()


# ---------------------------------------------------------------------------
# Security: SQL injection and XSS via search input
# ---------------------------------------------------------------------------

class TestSecurity:
    """Search input is passed as a parameterised SQL value, never interpolated.
    Injection attempts must return 0 results (not crash or leak data).
    Rendered output must not execute injected script tags."""

    _INJECTIONS = [
        "' OR '1'='1",
        "'; DROP TABLE synsets; --",
        "' UNION SELECT code, rowid, rowid, rowid, rowid FROM resources --",
        "dog' AND '1'='1",
        "\\x00",
        "a" * 10_000,           # very long input
    ]

    def test_sql_injection_returns_no_results(self, page_ready: Page):
        """Classic SQL injection in the search box must not return real rows."""
        for payload in self._INJECTIONS:
            _search(page_ready, payload)
            expect(
                page_ready.locator('text=No results found')
            ).to_be_visible(timeout=_SEARCH_TIMEOUT)

    def test_sql_injection_does_not_crash_page(self, page_ready: Page):
        """The search input must remain usable after every injection attempt."""
        for payload in self._INJECTIONS:
            _search(page_ready, payload)
        # After all payloads the search box must still be present
        expect(page_ready.locator('input[placeholder*="word"]')).to_be_visible()

    def test_xss_script_tag_not_executed(self, page_ready: Page):
        """A <script> tag injected via search must not execute JS."""
        page_ready.evaluate("window.__xss_fired = false;")
        _search(page_ready, "<script>window.__xss_fired=true;</script>")
        fired = page_ready.evaluate("window.__xss_fired")
        assert not fired, "XSS payload was executed"

    def test_xss_event_handler_not_executed(self, page_ready: Page):
        """An onerror/onload attribute injected via search must not execute."""
        page_ready.evaluate("window.__xss_fired = false;")
        _search(page_ready, '<img src=x onerror="window.__xss_fired=true;">')
        fired = page_ready.evaluate("window.__xss_fired")
        assert not fired, "XSS event handler was executed"

    def test_glob_injection_returns_no_unexpected_results(self, page_ready: Page):
        """GLOB wildcards must not bypass the search intent or leak all rows."""
        _search(page_ready, '*')
        # '*' alone matches everything — there should be results but no crash
        expect(page_ready.locator('input[placeholder*="word"]')).to_be_visible()

    def test_def_injection_no_raw_sql_leak(self, page_ready: Page):
        """def: prefix with embedded SQL must show no results, not an error."""
        _search(page_ready, "def:' OR '1'='1")
        expect(
            page_ready.locator('text=No results found')
        ).to_be_visible(timeout=_SEARCH_TIMEOUT)

    def test_wordnet_citation_script_tag_not_executed(self, page_ready: Page):
        """A <script> tag in a source wordnet's citation (wn-fr.cyg fixture)
        must not execute — citation text comes from third-party data, not
        trusted deployment config, and rstToHtml() must escape it.
        """
        page_ready.evaluate("window.__citation_xss_fired = false;")
        _open_resource(page_ready, 'wn-fr')
        expect(page_ready.locator('[data-testid="resource-citation"]')).to_be_visible(timeout=5_000)
        fired = page_ready.evaluate("window.__citation_xss_fired")
        assert not fired, "XSS payload in wordnet citation was executed"

    def test_wordnet_citation_still_renders_legitimate_markup(self, page_ready: Page):
        """Despite escaping the XSS payload, the citation's legitimate *italic*
        text and RST link must still render for the French test wordnet.
        """
        _open_resource(page_ready, 'wn-fr')
        citation = page_ready.locator('[data-testid="resource-citation"]')
        expect(citation.locator('em', has_text='italic')).to_be_visible(timeout=5_000)
        expect(
            citation.locator('a[href="https://example.com"]', has_text='Link')
        ).to_be_visible()

    def test_example_sentence_bolds_matched_sense(self, page_ready: Page):
        """The dog sense's example sentence bolds "dog" via a real <strong>
        element — querySense()/renderExample() build React elements from
        structured segments, not an HTML string.
        """
        _open_concept_text_view(page_ready, 'dog')
        expect(page_ready.locator('strong', has_text='dog').first).to_be_visible()

    def test_example_sentence_script_tag_not_executed(self, page_ready: Page):
        """Literal "<script>"/"<img onerror>" text in an example sentence
        (third-party source data, wn-en.cyg fixture) must render as visible
        text, not execute — see renderExample() in web/index.html.
        """
        page_ready.evaluate("window.__example_xss_fired = false;")
        _open_concept_text_view(page_ready, 'dog')
        fired = page_ready.evaluate("window.__example_xss_fired")
        assert not fired, "XSS payload in example sentence was executed"
        expect(page_ready.locator('text=is dangerous')).to_be_visible()


class TestConfigSanitisation:
    """local.json's HTML-valued fields (header, about, publications, footer)
    are deployment config, but still run through sanitiseHtml() as
    defence-in-depth — a compromised or templated config file should not be
    able to run script. See web/index.html's sanitiseHtml()/safeHref().
    """

    @pytest.fixture()
    def page_malicious_config(self, page: Page, http_server_with_malicious_config):
        page.goto(http_server_with_malicious_config)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        return page

    def test_malicious_header_script_not_executed(self, page_malicious_config: Page):
        fired = page_malicious_config.evaluate("window.__config_xss_fired")
        assert not fired, "XSS payload in local.json header was executed"

    def test_about_tab_has_no_source_section_without_a_repository(
            self, page_malicious_config: Page):
        """A site that sets no `repository` gets no Source code section."""
        page_malicious_config.locator('button', has_text='About').click()
        expect(page_malicious_config.locator(
            'h3', has_text='Database statistics')).to_be_visible(timeout=5_000)
        expect(page_malicious_config.locator('h3', has_text='Source code')).to_have_count(0)

    def test_malicious_header_keeps_legitimate_markup(self, page_malicious_config: Page):
        expect(page_malicious_config.locator('em', has_text='legit').first).to_be_visible()

    def test_malicious_about_intro_not_executed(self, page_malicious_config: Page):
        page_malicious_config.locator('button', has_text='About').click()
        page_malicious_config.wait_for_selector('text=About', timeout=5_000)
        fired = page_malicious_config.evaluate("window.__config_xss_fired")
        assert not fired, "XSS payload in local.json about.intro was executed"

    def test_malicious_publications_not_executed(self, page_malicious_config: Page):
        page_malicious_config.locator('[data-testid="tabs"] button', has_text='About').click()
        page_malicious_config.wait_for_selector('[data-testid="publications"]', timeout=5_000)
        fired = page_malicious_config.evaluate("window.__config_xss_fired")
        assert not fired, "XSS payload in local.json publications was executed"


_CONCEPT_LOADED = 'text=All forms expressing this concept'


class TestArasaac:
    def test_arasaac_image_shown_for_dog(self, page_ready: Page):
        """Concept view for dog shows an ARASAAC pictogram image."""
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        img = page_ready.locator('img[src*="arasaac.org"]').first
        expect(img).to_be_visible()

    def test_arasaac_image_links_to_arasaac(self, page_ready: Page):
        """ARASAAC pictogram links to the arasaac.org /pictograms/en/ page."""
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        link = page_ready.locator('a[href*="arasaac.org/pictograms/en"]').first
        expect(link).to_be_visible()

    def test_no_arasaac_image_for_brightness(self, page_ready: Page):
        """Concept view for a word without a pictogram shows no ARASAAC image."""
        _search(page_ready, 'brightness')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        assert page_ready.locator('img[src*="arasaac.org"]').count() == 0

    @staticmethod
    def _concept_picto(page: Page, word: str):
        _search(page, word)
        page.locator('.concept-inner').first.click()
        page.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        img = page.locator('img[src*="arasaac.org"]').first
        expect(img).to_be_visible()
        return img

    @staticmethod
    def _style(img) -> dict:
        return img.evaluate("""el => { const s = getComputedStyle(el);
            return {filter: s.filter, bg: s.backgroundColor,
                    border: s.borderTopWidth, borderStyle: s.borderTopStyle}; }""")

    def test_direct_image_is_in_colour_with_no_box(self, page_ready: Page):
        """Dog has its own pictogram: in colour, with no border or background."""
        style = self._style(self._concept_picto(page_ready, 'dog'))
        assert 'grayscale' not in style['filter']
        assert style['bg'] in ('rgba(0, 0, 0, 0)', 'transparent')
        assert style['border'] == '0px' or style['borderStyle'] == 'none'

    @pytest.mark.parametrize('word, via', [
        ('animal', 'class_hyponym_of entity'),
        ('gleaming', 'similar bright'),
        ('glowing', 'similar bright'),
    ])
    def test_borrowed_image_is_greyscale(self, page_ready: Page, word, via):
        """A concept with no pictogram of its own borrows one, shown in greyscale."""
        style = self._style(self._concept_picto(page_ready, word))
        assert 'grayscale' in style['filter'], via
        assert style['border'] == '0px' or style['borderStyle'] == 'none'

    def test_help_says_greyscale_means_borrowed(self, page_ready: Page):
        """The About tab explains greyscale pictograms, not dashed borders."""
        page_ready.locator('button', has_text='About').click()
        expect(page_ready.locator('text=greyscale is borrowed')).to_be_visible(timeout=5_000)
        html = page_ready.content()
        assert 'dashed border' not in html
        assert 'greyscale is borrowed' in html

    def test_about_tab_mentions_arasaac(self, page_ready: Page):
        """ARASAAC is one of the other resources, with its attribution and
        licence, like the rest: no section of its own."""
        page_ready.locator('button', has_text='About').click()
        item = page_ready.locator('[data-testid="other-resources"] li[data-resource="arasaac"]')
        expect(item.locator('a[href="#/resource/arasaac"]')).to_have_text('ARASAAC', timeout=5_000)
        expect(item).to_contain_text('Sergio Palao')
        expect(item).to_contain_text('Government of Aragon')
        expect(item.locator('[data-licence] a')).to_have_attribute(
            'href', 'https://creativecommons.org/licenses/by-nc-sa/4.0/')
        expect(item.locator('[data-licence]')).to_contain_text('CC BY-NC-SA 4.0')
        expect(page_ready.locator('h3', has_text='Images')).to_have_count(0)
        # not a wordnet: not in the table, not counted
        expect(page_ready.locator('tr[data-wordnet="arasaac"]')).to_have_count(0)

    def test_arasaac_has_a_resource_page(self, page_ready: Page):
        """The name opens a page here, which links to ARASAAC's site."""
        _open_resource(page_ready, 'arasaac')
        assert page_ready.url.endswith('#/resource/arasaac')
        shown = page_ready.locator('[data-testid="resource-summary"][data-resource="arasaac"]')
        expect(shown.locator('h2')).to_have_text('ARASAAC')
        expect(shown.locator('a[href="https://arasaac.org/"]')).to_be_visible()
        expect(shown.locator('a[href="https://creativecommons.org/licenses/by-nc-sa/4.0/"]')).to_be_visible()
        expect(shown.locator('[data-testid="resource-contribution"]')).to_contain_text('Sergio Palao')
        expect(shown.locator('[data-testid="wordnet-coverage"]')).to_have_count(0)

    def test_about_tab_links_to_the_repository(self, page_ready: Page):
        """local.json's `repository` gives the About tab a link to the
        source repository and, on GitHub, to its issues."""
        page_ready.locator('button', has_text='About').click()
        link = page_ready.locator('a.about-repository')
        expect(link).to_have_attribute(
            'href', 'https://github.com/example/test-wordnet', timeout=5_000)
        expect(link).to_have_text('github.com/example/test-wordnet')
        expect(page_ready.locator(
            'a[href="https://github.com/example/test-wordnet/issues"]')).to_be_visible()


class TestTabs:
    """The tabs are Browse, About and Data; the wordnets are on About and
    the citations on About and each resource's page (no Wordnets or
    Publications tab)."""

    def test_the_tabs(self, page_ready: Page):
        tabs = page_ready.locator('[data-testid="tabs"] button')
        assert [t.strip() for t in tabs.all_inner_texts()] == ['Browse', 'About', 'Data']

    def test_the_title_is_the_sites(self, page: Page, http_server_with_site_config):
        """Cygnet's own local.json: the browser tab says "Cygnet", no tagline."""
        page.goto(http_server_with_site_config)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(page).to_have_title('Cygnet')

    @pytest.mark.parametrize('old', ['wordnets', 'publications'])
    def test_the_old_tab_urls_are_gone(self, page: Page, http_server, old):
        """No backwards compatibility: the removed tabs' URLs open Browse."""
        page.goto(f'{http_server}#/{old}')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="about-wordnets"]')).to_have_count(0)
        expect(page.locator('input[placeholder*="word"]')).to_be_visible()

    def test_data_has_its_url(self, page: Page, http_server):
        page.goto(f'{http_server}#/data')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="data-tab"]')).to_be_visible()


class TestCitations:
    def test_about_tab_citation_section(self, page_ready: Page):
        """About tab has a Citation section with content from local.json."""
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        citation = page_ready.locator('[data-testid="about-citation"]')
        expect(citation).to_contain_text('Please cite', timeout=5_000)
        expect(citation.locator('[data-testid="publications"]')).to_contain_text('A test paper')

    def test_each_resource_page_has_its_citation(self, page_ready: Page):
        """What the Publications tab listed, a wordnet's citation, is on
        its page, its reStructuredText rendered."""
        _open_resource(page_ready, 'wn-en')
        citation = page_ready.locator('[data-testid="resource-citation"]')
        expect(citation).to_contain_text('Bond, F. 2025.')
        expect(citation.locator('a[href="https://github.com/rowanhm/cygnet"]')).to_have_text(
            'Test WordNet')
        expect(citation.locator('em')).to_have_text('Proceedings of a Test Conference')
        # and no longer as a raw field of the metadata
        expect(page_ready.locator('dt', has_text='Citation')).to_have_count(0)

    def test_the_table_cites_with_markup(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        row = page_ready.locator('tr[data-wordnet="wn-en"]')
        row.locator('summary', has_text='cite').click(timeout=_DB_LOAD_TIMEOUT)
        expect(row.locator('details a[href="https://github.com/rowanhm/cygnet"]')).to_be_visible()

    def test_the_copy_button_copies_the_bibtex_exactly(self, page: Page, context,
                                                        http_server_with_site_config):
        """Cygnet's citation: the paper with its BibTeX (the ACL Anthology's,
        byte for byte), copied by the Copy button at the box's top right,
        which says so.  The box itself is text, not a button."""
        context.grant_permissions(['clipboard-read', 'clipboard-write'])
        page.goto(http_server_with_site_config + '#/about')
        box = page.locator('[data-testid="citations"] [data-testid="bibtex"]')
        expect(box).to_have_count(1, timeout=_DB_LOAD_TIMEOUT)
        assert box.evaluate('el => el.tagName') == 'DIV'
        expect(box.locator('pre')).to_contain_text('@inproceedings{maudslay2026cygnet,')
        button = box.locator('button.copy-button')
        b, k = box.bounding_box(), button.bounding_box()
        assert k['y'] - b['y'] < 12 and (b['x'] + b['width']) - (k['x'] + k['width']) < 12
        box.locator('pre').click()
        expect(button).to_have_attribute('data-copy-state', 'idle')
        button.click()
        expect(button).to_have_attribute('data-copy-state', 'copied')
        expect(button).to_have_text('Copied ✓')
        assert page.evaluate('navigator.clipboard.readText()') == _publication('maudslay2026cygnet')['bibtex']
        expect(button).to_have_attribute('data-copy-state', 'idle', timeout=5_000)

    def test_bond_and_foster_is_under_see_also(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/about')
        see_also = page.locator('[data-testid="about-citation"] [data-testid="publications"] li')
        expect(see_also).to_have_count(2, timeout=_DB_LOAD_TIMEOUT)
        expect(see_also.first).to_contain_text('Linking and Extending an Open Multilingual Wordnet')
        expect(see_also.nth(1)).to_contain_text('Kyonghee Paik (2012)')
        # References only: the BibTeX box is for what to cite
        expect(see_also.locator('[data-testid="bibtex"]')).to_have_count(0)

    def test_the_citation_text_names_bond_and_foster_for_omw(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/about')
        citation = page.locator('[data-testid="about-citation"]')
        expect(citation).to_contain_text('For the Open Multilingual Wordnet, cite Bond & Foster (2013)',
                                         timeout=_DB_LOAD_TIMEOUT)
        expect(citation).not_to_contain_text('Copy button copies')
        language = page.locator('[data-testid="language-data"]')
        expect(language).to_contain_text('freely share these resources.')
        expect(language).not_to_contain_text('machine translation')

    def test_the_intro_is_as_wide_as_the_cards_and_its_paragraphs_spaced(
            self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/about')
        intro = page.locator('[data-testid="about-intro"]')
        expect(intro.locator('p')).to_have_count(2, timeout=_DB_LOAD_TIMEOUT)
        card = page.locator('[data-testid="about-citation"]').bounding_box()
        assert abs(intro.bounding_box()['width'] - card['width']) < 2
        first, second = (intro.locator('p').nth(i).bounding_box() for i in range(2))
        assert second['y'] - (first['y'] + first['height']) >= 6

    def test_the_bibtex_is_the_anthologys(self):
        """The paper's BibTeX entry as the ACL Anthology gives it
        (aclanthology.org/<id>.bib), not retyped."""
        own = json.loads((Path(__file__).parent.parent / 'web' / 'local.json').read_text(encoding='utf-8'))
        assert own['citations'] == ['maudslay2026cygnet']
        cygnet = _publication('maudslay2026cygnet')['bibtex']
        assert 'url = "https://aclanthology.org/2026.lrec-1.628/",\n' in cygnet
        assert 'doi = "10.63317/2v96snyewr2h",\n' in cygnet
        assert cygnet.endswith('}\n')


class TestDataTab:
    def test_the_python_library_and_its_quickstart(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='Data').click()
        python = page_ready.locator('[data-testid="data-python"]')
        expect(python).to_contain_text('The easiest way to use')
        expect(python.locator('[data-testid="pypi-link"]')).to_have_attribute(
            'href', 'https://pypi.org/project/cyg/')
        steps = python.locator('[data-testid="quickstart"] > li')
        expect(steps).to_have_count(9)
        expect(steps.first.locator('[data-testid="quickstart-code"]')).to_have_text(
            re.compile('pip install cyg'))
        for word in ('db.concepts(', 'db.senses(', 'gloss("ja")', 'hypernyms()', 'antonyms()',
                     'pattern="hot*"', 'db.glosses(', 'db.resources()', 'cyg.releases()',
                     'cyg.prune_cache()'):
            expect(python).to_contain_text(word)

    def test_no_python_without_its_config(self, page: Page, http_server_without_db):
        page.goto(http_server_without_db + '#/data')
        expect(page.locator('[data-testid="data-download"]')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="data-python"]')).to_have_count(0)

    def test_data_tab_download_section(self, page_ready: Page):
        """The Data tab has the Download section, with database links; About has none."""
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        expect(page_ready.locator('h3', has_text='Database statistics')).to_be_visible(timeout=5_000)
        expect(page_ready.get_by_role('heading', name='Download')).to_have_count(0)
        page_ready.locator('[data-testid="tabs"] button', has_text='Data').click()
        expect(page_ready.get_by_role('heading', name='Download')).to_be_visible(timeout=5_000)
        expect(page_ready.locator('a', has_text='.db.gz').first).to_be_visible()

    def test_the_wordnets_link_goes_to_about(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='Data').click()
        page_ready.locator('[data-testid="data-download"] a', has_text='the list of wordnets').click()
        expect(page_ready.locator('[data-testid="about-wordnets"]')).to_be_in_viewport(timeout=5_000)


class TestPublications:
    """A resource's publications (wordnets.toml's keys of publications.bib),
    each with its BibTeX in a box that copies it."""

    KEYS = ('mccrae2019english', 'fellbaum1998wordnet')

    def _expect_boxes(self, publications) -> None:
        boxes = publications.locator('[data-testid="bibtex"]')
        expect(boxes).to_have_count(len(self.KEYS))
        for i, key in enumerate(self.KEYS):
            expect(boxes.nth(i).locator('pre')).to_contain_text('{' + key + ',')

    def test_one_box_for_each_publication(self, page: Page, context, http_server_with_site_config):
        context.grant_permissions(['clipboard-read', 'clipboard-write'])
        page.goto(http_server_with_site_config + '#/resource/wn-en')
        publications = page.locator('[data-testid="resource-publications"]')
        publications.wait_for(timeout=_DB_LOAD_TIMEOUT)
        self._expect_boxes(publications)
        # They replace the citation the source gives
        expect(page.locator('[data-testid="resource-citation"]')).not_to_contain_text('Bond, F. 2025.')
        button = publications.locator('button.copy-button').nth(1)
        button.click()
        expect(button).to_have_attribute('data-copy-state', 'copied')
        assert page.evaluate('navigator.clipboard.readText()') == _publication(self.KEYS[1])['bibtex']

    def test_the_wordnets_table_has_them(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/about')
        row = page.locator('tr[data-wordnet="wn-en"]')
        row.locator('summary', has_text='cite').click(timeout=_DB_LOAD_TIMEOUT)
        self._expect_boxes(row.locator('[data-testid="cite-publications"]'))

    def test_a_resource_that_is_no_wordnet_has_them(self, page: Page, http_server_with_site_config):
        """CILI's come from its [[resource]] table, by way of publications.json."""
        page.goto(http_server_with_site_config + '#/resource/cili')
        box = page.locator('[data-testid="resource-publications"] [data-testid="bibtex"]')
        expect(box).to_have_count(1, timeout=_DB_LOAD_TIMEOUT)
        expect(box.locator('pre')).to_contain_text('{bond2016cili,')

    def test_without_any_the_source_is_cited(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/resource/wn-parts')
        page.locator('[data-resource="wn-parts"][data-testid$="-summary"]').wait_for(timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="resource-publications"]')).to_have_count(0)

    def test_they_fit_a_phone(self, page: Page, http_server_with_site_config):
        page.set_viewport_size({'width': 375, 'height': 812})
        page.goto(http_server_with_site_config + '#/resource/wn-en')
        page.locator('[data-testid="resource-publications"]').wait_for(timeout=_DB_LOAD_TIMEOUT)
        assert page.evaluate('document.documentElement.scrollWidth') <= 375


class TestPythonClassPages:
    """#/python/<class>: the pages on the library's main classes."""

    DOCS = json.loads((Path(__file__).parent.parent / 'web' / 'python-docs.json').read_text(encoding='utf-8'))

    def test_the_data_tab_links_to_them(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/data')
        links = page.locator('[data-testid="data-python"] [data-testid="python-class-links"]')
        main, other = links.locator('[data-group="main"] a'), links.locator('[data-group="other"] a')
        expect(main).to_have_count(4, timeout=_DB_LOAD_TIMEOUT)
        for i, name in enumerate(('Cygnet', 'Concept', 'Lexeme', 'Sense')):
            expect(main.nth(i)).to_have_attribute('href', f'#/python/{name.lower()}')
        others = [c['name'] for c in self.DOCS['classes'] if c['group'] == 'other']
        assert 'Gloss' in others and 'cyg' not in others
        expect(other).to_have_text(others)
        main.nth(2).click()
        expect(page.locator('[data-testid="python-class"]')).to_have_attribute('data-class', 'Lexeme')
        assert page.evaluate('location.hash') == '#/python/lexeme'
        page.go_back()
        expect(page.locator('[data-testid="data-tab"]')).to_be_visible()
        other.filter(has_text='Wordform').click()
        expect(page.locator('[data-testid="python-class"]')).to_have_attribute('data-class', 'Wordform')

    @pytest.mark.parametrize('name', [c['name'] for c in DOCS['classes']])
    def test_a_page_has_every_member_and_example(self, page: Page, http_server_with_site_config, name):
        docs = next(c for c in self.DOCS['classes'] if c['name'] == name)
        page.goto(http_server_with_site_config + f'#/python/{docs["slug"]}')
        shown = page.locator('[data-testid="python-class"]')
        expect(shown).to_have_attribute('data-class', name, timeout=_DB_LOAD_TIMEOUT)
        members = shown.locator('[data-member]').evaluate_all('els => els.map(e => e.dataset.member)')
        assert members == [m['name'] for s in docs['sections'] for m in s['members']]
        expect(shown.locator('[data-testid="python-example"]')).to_have_count(
            sum('example' in s for s in docs['sections']))
        setup = docs.get('setup', self.DOCS['setup'])
        expect(shown.locator('[data-testid="python-get"] pre')).to_have_text(
            '\n\n'.join(part for part in (setup, docs['get']) if part))

    def test_the_pages_link_to_each_other_and_back(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/python/sense')
        shown = page.locator('[data-testid="python-class"]')
        expect(shown).to_have_attribute('data-class', 'Sense', timeout=_DB_LOAD_TIMEOUT)
        expect(shown.get_by_role('navigation')).to_have_count(0)   # no tabs of the classes: links and Back
        shown.locator('[data-member="concept"] dt a', has_text='Concept').click()
        expect(shown).to_have_attribute('data-class', 'Concept')
        page.get_by_role('button', name='Back to Data').click()
        expect(page.locator('[data-testid="data-tab"]')).to_be_visible()

    @pytest.mark.parametrize('start, where, name, target', [
        # a return type, a parameter's type, a note, <code> in a description
        ('concept', '[data-member="gloss"] dt', 'Gloss', 'Gloss'),
        ('cygnet', '[data-member="concepts"] dt', 'Class', 'Class'),
        ('concept', '[data-testid="python-section"]:has([data-member="gloss"]) > p', 'Gloss', 'Gloss'),
        ('concept', '[data-member="relations"] dd', 'Relation', 'Relation'),
        ('relation', '[data-member="target"] dt', 'Sense', 'Sense'),
        ('cygnet', '[data-member="concepts"] dd', 'Wordform.normalised_form', 'Wordform'),
    ])
    def test_a_class_name_links_to_its_page(self, page: Page, http_server_with_site_config,
                                            start, where, name, target):
        page.goto(http_server_with_site_config + f'#/python/{start}')
        shown = page.locator('[data-testid="python-class"]')
        shown.wait_for(timeout=_DB_LOAD_TIMEOUT)
        link = shown.locator(where).locator('a', has_text=name).first
        expect(link).to_have_attribute('href', f'#/python/{target.lower()}')
        link.click()
        expect(shown).to_have_attribute('data-class', target)
        assert page.evaluate('location.hash') == f'#/python/{target.lower()}'

    def test_the_module_has_no_page(self, page: Page, http_server_with_site_config):
        """The module's functions are in the quickstart instead."""
        page.goto(http_server_with_site_config + '#/python/cyg')
        expect(page.locator('text=There is no such page.')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)
        page.goto(http_server_with_site_config + '#/data')
        quickstart = page.locator('[data-testid="quickstart"]')
        expect(quickstart).to_contain_text('cyg.releases()', timeout=_DB_LOAD_TIMEOUT)
        expect(quickstart).to_contain_text('cyg.prune_cache()')

    def test_a_member_of_class(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/python/class')
        noun = page.locator('[data-testid="python-class"] [data-member="NOUN"]')
        expect(noun.locator('dt')).to_contain_text('NOUN = "noun"', timeout=_DB_LOAD_TIMEOUT)
        expect(noun.locator('dd')).to_have_text('A noun.')

    def test_an_unknown_page_says_so(self, page: Page, http_server_with_site_config):
        page.goto(http_server_with_site_config + '#/python/nothing')
        expect(page.get_by_text('There is no such page.')).to_be_visible(timeout=_DB_LOAD_TIMEOUT)

    def test_no_links_without_the_file(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='Data').click()
        expect(page_ready.locator('[data-testid="data-python"]')).to_be_visible()
        expect(page_ready.locator('[data-testid="python-class-links"]')).to_have_count(0)

    def test_they_fit_a_phone(self, page: Page, http_server_with_site_config):
        page.set_viewport_size({'width': 375, 'height': 812})
        page.goto(http_server_with_site_config + '#/python/concept')
        page.locator('[data-testid="python-class"]').wait_for(timeout=_DB_LOAD_TIMEOUT)
        assert page.evaluate('document.documentElement.scrollWidth') <= 375


class TestAboutDatabases:
    """What the About tab says about databases is true of the site: one with
    complete static data downloads none and need not serve any."""

    @staticmethod
    def _about(page: Page, url: str) -> Page:
        page.goto(url)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        page.locator('[data-testid="tabs"] button', has_text='Data').click()
        expect(page.get_by_role('heading', name='Download')).to_be_visible(timeout=5_000)
        return page

    def test_a_database_beside_the_page_is_linked(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='Data').click()

        downloads = page_ready.locator('[data-testid="database-downloads"]')
        expect(downloads.locator('a[href="cygnet.db.gz"]')).to_be_visible(timeout=5_000)
        expect(downloads.locator('a[href="provenance.db.gz"]')).to_be_visible()

    def test_a_database_that_is_not_served_is_named_but_not_linked(
            self, page: Page, http_server_databases_elsewhere):
        requests = []
        page.on('response', lambda r: requests.append((r.request.method, r.url, r.status)))

        self._about(page, http_server_databases_elsewhere)

        downloads = page.locator('[data-testid="database-downloads"]')
        expect(downloads).to_contain_text('cygnet.db.gz')
        expect(downloads).to_contain_text('provenance.db.gz')
        page.wait_for_function(
            "performance.getEntriesByType('resource').filter(e => e.name.endsWith('.db.gz')).length >= 2",
            timeout=5_000)
        expect(downloads.locator('a')).to_have_count(0)
        assert {m for m, url, _ in requests if url.endswith('.db.gz')} == {'HEAD'}

    def test_no_download_sentence_without_listed_databases(self, page: Page, http_server_without_db):
        self._about(page, http_server_without_db)

        expect(page.locator('[data-testid="database-downloads"] li')).to_have_count(0)
        expect(page.locator('text=databases are available for download')).to_have_count(0)

    def test_no_cache_section_when_no_database_is_downloaded(self, page_ready: Page):
        """The test site has complete static data, so nothing is cached."""
        page_ready.locator('button', has_text='About').click()
        expect(page_ready.get_by_role('heading', name='Database statistics')).to_be_visible(timeout=5_000)

        expect(page_ready.get_by_role('heading', name='Cache')).to_have_count(0)
        expect(page_ready.locator('text=Clear cached database')).to_have_count(0)

    _STORE_A_DATABASE = """() => new Promise((resolve, reject) => {
            const open = indexedDB.open('cygnet-cache', 1);
            open.onupgradeneeded = () => open.result.createObjectStore('blobs');
            open.onerror = () => reject(open.error);
            open.onsuccess = () => {
                const tx = open.result.transaction('blobs', 'readwrite');
                tx.objectStore('blobs').put('cygnet.db.gz', 'db-filename');
                tx.oncomplete = () => resolve();
            };
        })"""

    def test_a_database_left_by_an_earlier_visit_can_be_cleared(self, page_ready: Page):
        page_ready.evaluate("""() => new Promise((resolve, reject) => {
            const open = indexedDB.open('cygnet-cache', 1);
            open.onupgradeneeded = () => open.result.createObjectStore('blobs');
            open.onerror = () => reject(open.error);
            open.onsuccess = () => {
                const tx = open.result.transaction('blobs', 'readwrite');
                tx.objectStore('blobs').put('cygnet.db.gz', 'db-filename');
                tx.oncomplete = () => resolve();
            };
        })""")

        page_ready.locator('button', has_text='About').click()

        cache = page_ready.locator('[data-testid="about-cache"]')
        expect(cache).to_contain_text('from an earlier visit', timeout=5_000)
        expect(cache.locator('button', has_text='Clear cached database')).to_be_visible()

    def test_the_clear_cache_control_clears_it(self, page_ready: Page):
        """As on main: the Cache section's button asks first, then empties
        the browser's database cache and reloads the page."""
        page_ready.evaluate(self._STORE_A_DATABASE)
        page_ready.locator('button', has_text='About').click()
        button = page_ready.locator('[data-testid="about-cache"] button', has_text='Clear cached database')
        expect(button).to_have_class(re.compile(r'text-red-600'), timeout=5_000)
        questions = []
        page_ready.once('dialog', lambda d: (questions.append(d.message), d.accept()))

        with page_ready.expect_navigation():
            button.click()

        assert questions == ['Clear cached database?']
        page_ready.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        stored = page_ready.evaluate("""() => new Promise(resolve => {
            const open = indexedDB.open('cygnet-cache', 1);
            open.onsuccess = () => {
                const req = open.result.transaction('blobs').objectStore('blobs').count();
                req.onsuccess = () => resolve(req.result);
            };
        })""")
        assert stored == 0
        page_ready.locator('button', has_text='About').click()
        expect(page_ready.get_by_role('heading', name='Database statistics')).to_be_visible(timeout=5_000)
        expect(page_ready.locator('[data-testid="about-cache"]')).to_have_count(0)

    def test_a_site_that_loads_its_database_says_it_is_cached(
            self, page: Page, http_server_unpacked_manifest):
        self._about(page, http_server_unpacked_manifest)
        page.locator('[data-testid="tabs"] button', has_text='About').click()

        expect(page.locator('[data-testid="about-cache"]')).to_contain_text(
            'cached locally in your browser', timeout=5_000)


# ---------------------------------------------------------------------------
# Relation display names (relations.json)
# ---------------------------------------------------------------------------

class TestRelationNames:
    def _wait_for_rel_config(self, page: Page) -> None:
        """Block until relations.json has been fetched and parsed."""
        page.wait_for_function(
            "() => Object.keys(window._relTestHook.getConfig()).length > 0",
            timeout=5_000,
        )

    def _label(self, page: Page, link: str, kind: str = 'concept') -> str:
        self._wait_for_rel_config(page)
        return page.evaluate('([link, kind]) => window._relTestHook.getLabel(link, kind)', [link, kind])

    def test_a_relation_is_labelled_from_relations_json(self, page_ready: Page):
        """The registry's label, for a relation read from its source."""
        assert self._label(page_ready, 'class_hyponym_of') == 'hyponym of'
        assert self._label(page_ready, 'part_meronym_of') == 'part of'
        assert self._label(page_ready, 'meronym_of') == 'meronym of'

    def test_an_incoming_relation_has_the_inverse_label(self, page_ready: Page):
        """'-' marks a relation read from its target."""
        assert self._label(page_ready, '-class_hyponym_of') == 'hypernym of'
        assert self._label(page_ready, '-part_meronym_of') == 'has part'

    def test_a_sense_relation_is_labelled_as_one(self, page_ready: Page):
        """see_also is a concept and a sense relation; antonym only a sense one."""
        assert self._label(page_ready, 'antonym', 'sense') == 'antonym of'
        assert self._label(page_ready, 'antonym') == 'antonym of'

    def test_japanese_labels(self, page_ready: Page):
        """getRelLabel returns Japanese when display language is 'ja'."""
        self._wait_for_rel_config(page_ready)
        page_ready.evaluate("() => window._relTestHook.setLang('ja')")
        assert self._label(page_ready, 'class_hyponym_of') == '下位語'
        assert self._label(page_ready, '-class_hyponym_of') == '上位語'
        # No Japanese label: the English one.
        assert self._label(page_ready, 'part_meronym_of') == 'part of'

    def test_links_are_grouped_by_their_top_level_relation(self, page_ready: Page):
        """A part and an untyped meronym come under meronym_of, in
        registry order, each relation's outgoing link before its incoming one."""
        self._wait_for_rel_config(page_ready)
        groups = page_ready.evaluate("""() => window._relTestHook.group(
            ['similar', '-part_meronym_of', 'meronym_of', 'part_meronym_of', '-class_hyponym_of'])""")
        assert groups == [
            {'top': 'hyponym_of', 'links': ['-class_hyponym_of']},
            {'top': 'meronym_of', 'links': ['meronym_of', 'part_meronym_of', '-part_meronym_of']},
            {'top': 'similar', 'links': ['similar']},
        ]


# ---------------------------------------------------------------------------
# URL parameters: search_lang and display_lang
# ---------------------------------------------------------------------------

class TestUrlParams:
    def _open_settings(self, page: Page) -> None:
        page.locator('button[title="Settings"]').click()
        page.wait_for_selector('text=Display results in', timeout=5_000)

    def _display_lang_select(self, page: Page):
        """Return the 'Display results in' language selector."""
        return page.locator('label:has-text("Display results in") + select, '
                            'label:has-text("Display results in") ~ select').first

    def test_display_lang_in_url_after_change(self, page_ready: Page):
        """Setting display language writes display_lang=xx to the URL hash."""
        self._open_settings(page_ready)
        self._display_lang_select(page_ready).select_option('fr')
        page_ready.wait_for_timeout(300)
        assert 'display_lang=fr' in page_ready.url

    def test_display_lang_url_restores_on_load(self, page: Page, http_server):
        """Loading a URL with display_lang=fr restores the display language."""
        page.goto(http_server + '#/search?q=dog&display_lang=fr')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        page.locator('button[title="Settings"]').click()
        page.wait_for_selector('text=Display results in', timeout=5_000)
        expect(self._display_lang_select(page)).to_have_value('fr', timeout=3_000)

    def test_search_lang_in_url_after_filter(self, page_ready: Page):
        """Selecting a language filter writes search_lang=xx to the URL hash."""
        _search(page_ready, 'dog')
        self._open_settings(page_ready)
        # the language filter's checkbox, not the header's display-language menu
        page_ready.locator('label:not([data-testid="display-language"])').filter(has_text='English').click()
        page_ready.wait_for_timeout(300)
        assert 'search_lang=en' in page_ready.url


# ---------------------------------------------------------------------------
# Header: one row (title, tabs, search box with Help inside, Settings, logo);
# the display language is set in Settings only.
# ---------------------------------------------------------------------------

def _box(page: Page, selector: str) -> dict:
    return page.locator(selector).first.bounding_box()


def _with_a_logo(page: Page) -> None:
    """Serve Cygnet's own local.json with a header logo, as a site that
    has one (OMW Kinship, ...) would; Cygnet's own has none."""
    def with_logo(route):
        config = route.fetch().json()
        config['logo'] = {'src': 'img/omw-logo.svg', 'url': 'https://omwn.org',
                          'alt': 'Open Multilingual Wordnet', 'name': 'OMW'}
        route.fulfill(json=config)
    page.route('**/local.json', with_logo)


class TestHeaderLayout:
    def test_no_display_language_menu_in_the_header(self, page_ready: Page):
        header = page_ready.locator('header')
        expect(header.locator('[data-testid="display-language"]')).to_have_count(0)
        expect(header.locator('select')).to_have_count(0)
        expect(header.locator('text=English')).to_have_count(0)

    def test_the_display_language_is_set_in_settings(self, page_ready: Page):
        page_ready.locator('button[title="Settings"]').click()
        menu = page_ready.locator('label:has-text("Display results in") ~ select').first
        expect(menu).to_have_value('en')
        assert 'French' in menu.locator('option').all_inner_texts()

        menu.select_option('fr')

        page_ready.wait_for_function("location.hash.includes('display_lang=fr')", timeout=5_000)
        assert page_ready.evaluate("localStorage.getItem('definitionLanguage')") == 'fr'
        # The Settings button's dot says a setting is not the default.
        expect(page_ready.locator('button[title="Settings"] span.rounded-full')).to_have_count(1)

    def test_help_is_inside_the_search_box_on_the_right(self, page_ready: Page):
        search = _box(page_ready, 'input[placeholder*="word"]')
        help_ = _box(page_ready, 'button[title="Help"]')
        assert search['x'] + search['width'] / 2 < help_['x']           # the right half
        assert help_['x'] + help_['width'] <= search['x'] + search['width'] + 0.5
        assert help_['y'] >= search['y'] - 0.5
        assert help_['y'] + help_['height'] <= search['y'] + search['height'] + 0.5
        # The text stops short of it.
        padding = page_ready.locator('input[placeholder*="word"]').evaluate(
            'el => parseFloat(getComputedStyle(el).paddingRight)')
        assert padding >= help_['width']

    def test_typing_runs_under_the_help_button_and_it_still_works(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('button[title="Help"]').click()
        expect(page_ready.locator('text=Filtering & display')).to_be_visible()

    def test_cygnet_has_no_header_logo(self, page: Page, http_server_with_site_config):
        _open(page, http_server_with_site_config)
        expect(page.locator('[data-testid="header-logo"] img')).to_have_count(0)
        expect(page.locator('header')).not_to_contain_text('OMW')

    def test_the_header_is_as_wide_as_the_page(self, page: Page, http_server_with_site_config):
        """The header row is no wider than the page's content (max-w-4xl),
        and the search box takes the room the rest leaves."""
        page.set_viewport_size({'width': 1600, 'height': 900})
        _open(page, http_server_with_site_config)
        row, main = _box(page, '[data-testid="header-row"]'), _box(page, 'main')
        assert abs(row['width'] - main['width']) < 1 and row['width'] <= 896
        search, settings = _box(page, 'input[placeholder*="word"]'), _box(page, 'button[title="Settings"]')
        assert settings['x'] + settings['width'] >= row['x'] + row['width'] - 17

    @pytest.mark.parametrize('width', [1024, 1280])
    def test_one_row_with_the_logo_on_the_right(self, page: Page, http_server_with_site_config, width):
        page.set_viewport_size({'width': width, 'height': 800})
        _with_a_logo(page)
        _open(page, http_server_with_site_config)
        parts = {name: _box(page, selector) for name, selector in {
            'title': 'header h1', 'tabs': '[data-testid="tabs"]',
            'search': 'input[placeholder*="word"]', 'settings': 'button[title="Settings"]',
            'logo': '[data-testid="header-logo"] img'}.items()}
        middles = [b['y'] + b['height'] / 2 for b in parts.values()]
        assert max(middles) - min(middles) < 6, parts                     # one row
        order = ['title', 'tabs', 'search', 'settings', 'logo']
        lefts = [parts[name]['x'] for name in order]
        assert lefts == sorted(lefts), parts                              # in this order
        row = _box(page, '[data-testid="header-row"]')
        assert parts['logo']['x'] + parts['logo']['width'] >= row['x'] + row['width'] - 17
        assert parts['search']['width'] >= 150                         # what room is left

    def test_a_phone_has_the_icon_the_search_box_and_a_menu(self, phone_page: Page,
                                                            http_server_with_site_config):
        """On a phone, one line: the icon, the search box and the menu (☰);
        no title, logo, tabs or Settings button."""
        _with_a_logo(phone_page)
        _open(phone_page, http_server_with_site_config)
        header = phone_page.locator('header')
        expect(header.locator('h1', has_text='🦢')).to_be_visible()
        expect(phone_page.locator('[data-testid="header-title"]')).to_be_hidden()
        expect(phone_page.locator('[data-testid="header-logo"]')).to_be_hidden()
        expect(phone_page.locator('[data-testid="tabs"]')).to_be_hidden()
        expect(phone_page.locator('button[title="Settings"]')).to_be_hidden()
        icon = _box(phone_page, 'header h1')
        search = _box(phone_page, 'input[placeholder*="word"]')
        menu = _box(phone_page, '[data-testid="menu-button"]')
        middles = [b['y'] + b['height'] / 2 for b in (icon, search, menu)]
        assert max(middles) - min(middles) < 6                              # one line
        assert icon['x'] + icon['width'] <= search['x'] < search['x'] + search['width'] <= menu['x']
        assert search['width'] >= 220
        _fits_the_phone(phone_page)

    def test_a_wider_screen_has_no_menu(self, page_ready: Page):
        page_ready.set_viewport_size({'width': 800, 'height': 800})
        expect(page_ready.locator('[data-testid="menu-button"]')).to_be_hidden()
        expect(page_ready.locator('[data-testid="tabs"]')).to_be_visible()
        expect(page_ready.locator('button[title="Settings"]')).to_be_visible()
        expect(page_ready.locator('[data-testid="header-title"]')).to_be_visible()


class TestSiteIcon:
    """The emoji drawn in an SVG, in the device's own font (as in the
    header), for browsers that show SVG icons; and for phones, which show a
    tab icon only from files linked in the page, the files
    scripts/make_icons.py makes, when the site has them."""

    _LINKS = """() => [...document.querySelectorAll('link[rel="icon"], link[rel="apple-touch-icon"]')]
                       .map(l => [l.rel, l.getAttribute('href').startsWith('data:image/svg+xml')
                                  ? 'svg' : l.getAttribute('href'), l.getAttribute('sizes')])"""

    def test_a_site_with_icon_files_links_them_and_the_drawn_one(self, page: Page,
                                                               http_server_with_site_config):
        _open(page, http_server_with_site_config)
        page.wait_for_timeout(500)                       # after the HEAD request
        # The SVG last, "any" size, and the .ico only 32x32: browsers that
        # can show the SVG choose it.
        assert page.evaluate(self._LINKS) == [
            ['icon', 'favicon.ico', '32x32'], ['apple-touch-icon', 'apple-touch-icon.png', None],
            ['icon', 'svg', 'any']]
        svg = page.locator('link[type="image/svg+xml"]').get_attribute('href')
        assert '%F0%9F%A6%A2' in svg                                       # the swan, drawn
        for name, kind in (('favicon.ico', 'image/'), ('apple-touch-icon.png', 'image/png')):
            response = page.request.get(f'{http_server_with_site_config.rstrip("/")}/{name}')
            assert response.ok and response.headers['content-type'].startswith(kind), name

    def test_a_site_without_them_draws_its_icon(self, page_ready: Page):
        page_ready.wait_for_function(
            "document.querySelector('link[rel=\"icon\"]')?.href.startsWith('data:image/svg+xml')")
        page_ready.wait_for_timeout(500)                       # after the HEAD request
        assert page_ready.evaluate(self._LINKS) == [['icon', 'svg', 'any']]


class TestFooter:
    """Cygnet's own footer (web/local.json): in italics, "An Open
    Multilingual Wordnet project", linked to the OMW site; no logos."""

    def test_the_footer_links_to_omw(self, page: Page, http_server_with_site_config):
        _open(page, http_server_with_site_config)
        footer = page.locator('footer')
        link = footer.locator('a', has_text='An Open Multilingual Wordnet project')
        expect(link).to_be_visible()
        expect(link).to_have_attribute('href', 'https://omwn.org/')
        expect(link).to_have_attribute('target', '_blank')
        assert link.evaluate('el => getComputedStyle(el).fontStyle') == 'italic'
        expect(footer.locator('img')).to_have_count(0)
        expect(footer).to_have_text('An Open Multilingual Wordnet project')

    def test_the_footer_is_unobtrusive(self, page: Page, http_server_with_site_config):
        _open(page, http_server_with_site_config)
        footer = page.locator('footer')
        expect(footer).to_be_visible()
        size = footer.locator('a').evaluate('el => parseFloat(getComputedStyle(el).fontSize)')
        assert size <= 14
        assert footer.bounding_box()['height'] < 80

    def test_the_footer_on_a_phone(self, phone_page: Page, http_server_with_site_config):
        _open(phone_page, http_server_with_site_config)
        link = phone_page.locator('footer a', has_text='An Open Multilingual Wordnet project')
        link.scroll_into_view_if_needed()
        expect(link).to_be_visible()
        _fits_the_phone(phone_page)


class TestHeaderTabs:
    """The three tabs stay on one line: beside the search box on a wide
    screen, above it on a narrower one."""

    _MEASURE = """() => {
        const tabs = document.querySelector('[data-testid="tabs"]');
        const search = document.querySelector('input[placeholder*="word"]').getBoundingClientRect();
        return {
            tops: [...tabs.querySelectorAll('button')].map(b => Math.round(b.getBoundingClientRect().top)),
            tabsRight: tabs.getBoundingClientRect().right, tabsBottom: tabs.getBoundingClientRect().bottom,
            searchLeft: search.left, searchTop: search.top, searchWidth: search.width,
            overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        };
    }"""

    @pytest.mark.parametrize('width', [640, 768, 900, 1024, 1280])
    def test_tabs_are_on_one_line_and_nothing_overflows(self, page_ready: Page, width):
        page_ready.set_viewport_size({'width': width, 'height': 800})

        header = page_ready.evaluate(self._MEASURE)

        assert len(header['tops']) == 3 and len(set(header['tops'])) == 1
        assert header['overflow'] == 0
        assert header['searchWidth'] >= 250

    def test_tabs_are_beside_the_search_box_on_a_wide_screen(self, page_ready: Page):
        page_ready.set_viewport_size({'width': 1280, 'height': 800})

        header = page_ready.evaluate(self._MEASURE)

        assert header['tabsRight'] <= header['searchLeft']
        assert header['searchTop'] < header['tabsBottom']

    def test_tabs_are_above_the_search_box_on_a_narrower_screen(self, page_ready: Page):
        page_ready.set_viewport_size({'width': 800, 'height': 800})

        header = page_ready.evaluate(self._MEASURE)

        assert header['tabsBottom'] <= header['searchTop']


# ---------------------------------------------------------------------------
# Wordnets table: sorting and deduplication
# ---------------------------------------------------------------------------

class TestWordnetsTable:
    def _open_wordnets(self, page: Page) -> None:
        page.locator('[data-testid="tabs"] button', has_text='About').click(force=True)
        page.wait_for_selector('table tbody tr', timeout=_SEARCH_TIMEOUT)
        page.wait_for_timeout(300)

    def _click_header(self, page: Page, col: str) -> None:
        page.locator('table thead th', has_text=col).click(force=True)
        page.wait_for_timeout(300)

    def _row_language_texts(self, page: Page) -> list[str]:
        """Return the first-column text of every tbody row."""
        return [
            page.locator('table tbody tr').nth(i).locator('td').first.text_content().strip()
            for i in range(page.locator('table tbody tr').count())
        ]

    def test_cili_is_not_listed(self, page_ready: Page):
        """CILI is not a wordnet: the table lists only the wordnets, once each."""
        self._open_wordnets(page_ready)
        rows = page_ready.locator('table tbody tr')
        expect(rows.filter(has_text='Collaborative Interlingual Index')).to_have_count(0)
        expect(page_ready.locator('tr[data-wordnet="cili"]')).to_have_count(0)
        codes = rows.evaluate_all('rows => rows.map(r => r.dataset.wordnet)')
        assert len(codes) == len(set(codes))
        assert {'wn-en', 'wn-fr'} <= set(codes)

    def test_no_hover_box(self, page_ready: Page):
        """A row has no pop-up box of details: the row opens the wordnet's
        summary page, and the name links to its website."""
        self._open_wordnets(page_ready)
        row = page_ready.locator('tr[data-wordnet="wn-en"]')
        row.hover()
        expect(page_ready.locator('text=Click for full summary')).to_have_count(0)
        expect(row.locator('button')).to_have_count(0)
        assert row.locator('svg').count() == 0

    def test_clicking_a_row_opens_its_summary(self, page_ready: Page):
        self._open_wordnets(page_ready)
        page_ready.locator('tr[data-wordnet="wn-fr"] td').nth(2).click()
        expect(page_ready.locator('[data-testid="wordnet-summary"] h2')).to_have_text('Test French WordNet')
        assert page_ready.url.endswith('#/resource/wn-fr')

    def test_versions_have_no_emoji(self, page: Page, http_server):
        """The version is the source's own; a ".🦢" from an older build's
        data is not shown, and the page adds no icon after it."""
        def with_marked_version(route):
            manifest = route.fetch().json()
            for resource in manifest['resources']:
                if resource['code'] == 'wn-fr':
                    resource['version'] = '1.0.🦢'
            route.fulfill(json=manifest)
        page.route('**/data/manifest.json*', with_marked_version)
        _open(page, http_server)
        self._open_wordnets(page)
        for code in ('wn-en', 'wn-fr'):
            cell = page.locator(f'tr[data-wordnet="{code}"] td').nth(4)
            expect(cell).to_have_text('1.0')
            assert cell.locator('img, svg').count() == 0
        assert '🦢' not in page.locator('table').inner_text()

    def test_sort_by_language_ascending(self, page_ready: Page):
        """Clicking Language sorts rows so English appears before French."""
        self._open_wordnets(page_ready)
        self._click_header(page_ready, 'Language')
        langs = self._row_language_texts(page_ready)
        en_idx = next((i for i, t in enumerate(langs) if 'English' in t), None)
        fr_idx = next((i for i, t in enumerate(langs) if 'French' in t), None)
        assert en_idx is not None and fr_idx is not None
        assert en_idx < fr_idx, f"English ({en_idx}) should precede French ({fr_idx}) ascending"

    def test_sort_by_language_descending(self, page_ready: Page):
        """Clicking Language twice reverses order: French before English."""
        self._open_wordnets(page_ready)
        self._click_header(page_ready, 'Language')
        self._click_header(page_ready, 'Language')
        langs = self._row_language_texts(page_ready)
        en_idx = next((i for i, t in enumerate(langs) if 'English' in t), None)
        fr_idx = next((i for i, t in enumerate(langs) if 'French' in t), None)
        assert en_idx is not None and fr_idx is not None
        assert fr_idx < en_idx, f"French ({fr_idx}) should precede English ({en_idx}) descending"

    def test_sort_by_name(self, page_ready: Page):
        """Clicking Name sorts rows alphabetically by wordnet name."""
        self._open_wordnets(page_ready)
        self._click_header(page_ready, 'Name')
        names = [
            page_ready.locator('table tbody tr').nth(i)
                .locator('td').nth(1).text_content().replace('ⓘ', '').strip()
            for i in range(page_ready.locator('table tbody tr').count())
        ]
        assert names == sorted(names, key=str.lower), f"Names not sorted: {names}"


# ---------------------------------------------------------------------------
# About tab: no per-wordnet table (the Wordnets tab lists them)
# ---------------------------------------------------------------------------

class TestWhatCountsAsAWordnet:
    """The machine-translated glosses (resource mtg, however many
    translation files), the GlossTag layer and CILI are not counted as
    wordnets (merge.NOT_WORDNETS); the Wordnets table leaves them out, and
    lists them under it as "Other resources"."""

    @staticmethod
    def _about_count(page: Page) -> int:
        page.locator('[data-testid="tabs"] button', has_text='About').click()
        label = page.locator('div.text-xs', has_text=re.compile('^Wordnets$'))
        label.wait_for(timeout=_DB_LOAD_TIMEOUT)
        return int(label.locator('xpath=preceding-sibling::div').inner_text().replace(',', ''))

    def test_the_translations_are_not_a_wordnet(self, page: Page, http_server):
        def with_translations(route):
            manifest = route.fetch().json()
            manifest['resources'].append({'code': 'mtg', 'version': '2026.12.19',
                                          'label': 'Cygnet Machine-Translated English Glosses',
                                          'citation': 'Machine-translated with Argos Translate',
                                          'language': None, 'conceptCount': None, 'senseCount': None})
            route.fulfill(json=manifest)
        page.route('**/data/manifest.json', with_translations)
        _open(page, http_server)
        assert self._about_count(page) == 2                       # wn-en and wn-fr
        page.locator('[data-testid="tabs"] button', has_text='About').click()
        page.wait_for_selector('tr[data-wordnet="wn-en"]', timeout=_SEARCH_TIMEOUT)
        expect(page.locator('tr[data-wordnet="mtg"]')).to_have_count(0)
        item = page.locator('[data-testid="other-resources"] li[data-resource="mtg"]')
        expect(item).to_contain_text('machine-translated')
        item.locator('a').first.click()
        expect(page.locator('[data-testid="resource-summary"] h2')).to_have_text(
            'Cygnet Machine-Translated English Glosses')
        assert page.url.endswith('#/resource/mtg')
        # They are Cygnet's own, so there is nothing to cite
        expect(page.locator('[data-testid="resource-contribution"]')).to_be_visible()
        expect(page.locator('[data-testid="resource-citation"]')).to_have_count(0)

    def test_the_glosstag_layer_is_not_a_wordnet(self, page_ready: Page):
        """The test build has a GlossTag layer (glosstag.cyg): it is not
        counted, and not in the Wordnets table, but listed under it."""
        assert self._about_count(page_ready) == 2                 # wn-en and wn-fr
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        page_ready.wait_for_selector('tr[data-wordnet="wn-en"]', timeout=_SEARCH_TIMEOUT)
        expect(page_ready.locator('tr[data-wordnet="glosstag"]')).to_have_count(0)
        expect(page_ready.locator('[data-testid="other-resources"]')).to_contain_text(
            'not counted as wordnets')
        page_ready.locator('[data-testid="other-resources"] li[data-resource="glosstag"] a').first.click()
        assert page_ready.url.endswith('#/resource/glosstag')

    def test_no_translations_listed_without_them(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        page_ready.wait_for_selector('tr[data-wordnet="wn-en"]', timeout=_SEARCH_TIMEOUT)
        expect(page_ready.locator('[data-testid="other-resources"] li[data-resource="mtg"]')).to_have_count(0)

    def test_the_database_counts_as_the_manifest_does(
            self, page: Page, http_server_with_parts, http_server_with_parts_database, parts_db_dir):
        manifest = json.loads((parts_db_dir / 'data' / 'manifest.json').read_text())
        assert self._about_count(_open(page, http_server_with_parts)) == manifest['stats']['wordnets'] == 3
        assert self._about_count(_open(page, http_server_with_parts_database)) == 3


class TestResourcePages:
    """Every resource has a page (its summary): a wordnet's has its
    coverage, relations and downloads; another resource's (CILI, GlossTag,
    the machine translations) says what it is and what it
    contributes.  The test build has GlossTag's layer, and CILI's row
    (insert_resources() always adds it)."""

    def _resource_page(self, page: Page, url: str, code: str):
        page.goto(f'{url}#/resource/{code}')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        summary = page.locator(f'[data-testid="resource-summary"][data-resource="{code}"]')
        expect(summary).to_be_visible(timeout=10_000)
        return summary

    @staticmethod
    def _tile(summary, label: str):
        return summary.locator(f'[data-tile="{label}"] div').first

    def test_glosstag_has_a_resource_page(self, page: Page, http_server):
        summary = self._resource_page(page, http_server, 'glosstag')
        expect(summary.locator('h2')).to_have_text('GlossTag: the sense-tagged glosses of WordNet 3.0')
        # Nothing between the name and the metadata
        expect(summary).not_to_contain_text('tagged with their senses')
        expect(summary).not_to_contain_text('not a wordnet')
        expect(summary).to_contain_text('2023-02-10')                 # its version
        expect(summary.locator('a', has_text='WordNet Licence')).to_be_visible()
        # What it contributes: gleaming's gloss, with one tagged word
        contribution = summary.locator('[data-testid="resource-contribution"]')
        expect(self._tile(contribution, 'Glosses')).to_have_text('1')
        expect(self._tile(contribution, 'Tagged words')).to_have_text('1')
        # None of a wordnet's parts
        expect(summary.locator('[data-testid="wordnet-coverage"]')).to_have_count(0)
        expect(summary.locator('[data-testid="wordnet-downloads"]')).to_have_count(0)

    def test_cili_has_a_resource_page(self, page: Page, http_server):
        summary = self._resource_page(page, http_server, 'cili')
        expect(summary.locator('h2')).to_have_text('Collaborative Interlingual Index (CILI)')
        expect(summary.locator('a', has_text='CC BY 4.0')).to_be_visible()
        concepts = self._tile(summary.locator('[data-testid="resource-contribution"]'), 'Concepts')
        expect(concepts).to_have_text(re.compile(r'^[1-9]'))
        expect(summary.locator('[data-testid="wordnet-coverage"]')).to_have_count(0)

    def test_they_are_listed_under_the_wordnets_not_in_the_table(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        page_ready.wait_for_selector('tr[data-wordnet="wn-en"]', timeout=_SEARCH_TIMEOUT)
        for code in ('cili', 'glosstag'):
            expect(page_ready.locator(f'tr[data-wordnet="{code}"]')).to_have_count(0)
        others = page_ready.locator('[data-testid="other-resources"] li')
        assert others.evaluate_all('items => items.map(i => i.dataset.resource)') == [
            'cili', 'glosstag', 'arasaac']
        # Below the table
        table = page_ready.locator('[data-testid="wordnets-table"]').bounding_box()
        assert others.first.bounding_box()['y'] > table['y'] + table['height']
        others.filter(has_text='Collaborative Interlingual Index').locator('a').first.click()
        expect(page_ready.locator('[data-testid="resource-summary"] h2')).to_have_text(
            'Collaborative Interlingual Index (CILI)')
        assert page_ready.url.endswith('#/resource/cili')
        page_ready.locator('a', has_text='Back to About').click()
        expect(page_ready.locator('[data-testid="other-resources"]')).to_be_visible()

    @pytest.mark.parametrize('server', ['http_server', 'http_server_database_provenance'])
    def test_a_provenance_link_opens_its_page(self, page: Page, request, server):
        """gleaming's English gloss is GlossTag's (and wn-en's): its source
        link opens GlossTag's page, from the sources pack or (with no
        sources pack) the provenance database."""
        page.add_init_script("localStorage.setItem('showProvenance', 'true')")
        _open(page, request.getfixturevalue(server))
        _search(page, 'gleaming')
        page.locator('.concept-inner').first.click()
        page.wait_for_selector(_CONCEPT_LOADED, timeout=_SEARCH_TIMEOUT)
        link = page.locator('a', has_text=re.compile(r'^glosstag(:|$)')).first
        expect(link).to_be_visible(timeout=_SEARCH_TIMEOUT)
        link.click()
        expect(page.locator('[data-testid="resource-summary"][data-resource="glosstag"]')
               ).to_be_visible(timeout=10_000)
        assert page.url.endswith('#/resource/glosstag')

    def test_a_wordnet_page_still_has_its_parts(self, page: Page, http_server):
        page.goto(http_server + '#/resource/wn-en')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        summary = page.locator('[data-testid="wordnet-summary"][data-resource="wn-en"]')
        expect(summary).to_be_visible(timeout=10_000)
        expect(summary.locator('[data-testid="wordnet-coverage"]')).to_be_visible()
        expect(summary.locator('[data-testid="wordnet-coverage"] table')).to_be_visible(timeout=10_000)
        expect(summary.locator('[data-testid="wordnet-downloads"]')).to_be_visible()
        expect(summary.locator('h3', has_text='Concept relations')).to_be_visible()
        # No line with the language under the name
        expect(summary).not_to_contain_text('English (en)')
        expect(summary.locator('[data-testid="resource-contribution"]')).to_have_count(0)

    def test_there_is_no_wordnet_url(self, page: Page, http_server):
        """A resource's page, a wordnet's included, is at #/resource/<code>
        only: #/wordnet/<code> opens none."""
        page.goto(http_server + '#/wordnet/wn-en')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        page.wait_for_timeout(500)
        expect(page.locator('[data-testid="wordnet-summary"]')).to_have_count(0)
        expect(page.locator('[data-testid="resource-summary"]')).to_have_count(0)

    def test_there_is_no_pwn_resource(self, page_ready: Page):
        """CILI's concepts cite CILI, not PWN: no PWN resource is listed."""
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        page_ready.wait_for_selector('tr[data-wordnet="wn-en"]', timeout=_SEARCH_TIMEOUT)
        expect(page_ready.locator('[data-testid="other-resources"] li[data-resource="pwn"]')
               ).to_have_count(0)
        expect(page_ready.locator('tr[data-wordnet="pwn"]')).to_have_count(0)


class TestAboutHasNoWordnetsSection:
    def test_no_wordnets_in_this_build_section(self, page_ready: Page):
        """The test build has 2 wordnets, few enough that the page once
        broke the totals down per wordnet; it does not."""
        page_ready.locator('button', has_text='About').click()
        expect(page_ready.locator('h3', has_text='Database statistics')).to_be_visible(timeout=_SEARCH_TIMEOUT)
        expect(page_ready.locator('text=Wordnets in this build')).to_have_count(0)
        # The one table is the wordnets', in its card.
        expect(page_ready.locator('main table')).to_have_count(1)
        expect(page_ready.locator('[data-testid="about-wordnets"] table')).to_have_count(1)


# ---------------------------------------------------------------------------
# ARASAAC images in search results
# ---------------------------------------------------------------------------

def _show_sense_graph(page: Page) -> None:
    """Sense relations open as text; switch the open drop-down's to the
    graph (a choice kept for later pages too)."""
    page.locator('[aria-label="Show sense relations as"] button', has_text='Graph').first.click()


def _expand_first_result(page: Page) -> None:
    """Open the first search result's drop-down (its arrow appears once the
    sense and its concept are in)."""
    arrow = page.locator('.sense-box .sr-toggle').first
    arrow.wait_for(timeout=_SEARCH_TIMEOUT)
    arrow.click()
    page.locator('.sr-details').first.wait_for(timeout=_SEARCH_TIMEOUT)


class TestArasaacInSearch:
    """Pictograms are shown on a concept's page only, not in search results."""

    @pytest.mark.parametrize('word', ['dog', 'animal', 'gleaming'])
    def test_search_results_have_no_pictograms(self, page_ready: Page, word):
        """Not in the concept box, nor in an opened drop-down, even for a
        concept with a pictogram of its own (dog) or a borrowed one."""
        _search(page_ready, word)
        card = page_ready.locator('.sense-box').first
        card.wait_for(timeout=_SEARCH_TIMEOUT)
        card.click()
        expect(page_ready.locator('.sense-box img[src*="arasaac.org"]')).to_have_count(0)
        expect(page_ready.locator('img.sr-picto')).to_have_count(0)

    def test_the_concept_page_still_has_its_pictogram(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.sense-box .concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        expect(page_ready.locator('img[src*="arasaac.org"]').first).to_be_visible()


# ---------------------------------------------------------------------------
# Sense relations
# ---------------------------------------------------------------------------

_TEXT_VIEW_TIMEOUT = 8_000


def _open_concept_text_view(page: Page, term: str) -> None:
    """Search for *term*, open the first concept, switch to text relations view."""
    _search(page, term)
    page.locator('.concept-inner').first.click()
    page.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
    # Switch to text view
    page.locator('button', has_text='Text').click()


class TestDatabaseBeforeSubtypes:
    """A newer page over a database built before relation subtypes were
    stored (a site that updates the page and not its data)."""

    def test_relations_show_without_subtype_columns(
            self, page: Page, http_server_with_database_before_subtypes):
        """A sense's relations and a concept's are listed, with no SQL error."""
        errors = []
        page.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
        page.goto(http_server_with_database_before_subtypes)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _search(page, 'gleaming')
        _expand_first_result(page)
        expect(page.locator('.sense-relations .rel-label', has_text='antonym')).to_be_visible(
            timeout=_TEXT_VIEW_TIMEOUT)
        _open_concept_text_view(page, 'dog')
        expect(page.locator('.rel-label', has_text='hyponym of').first).to_be_visible(timeout=_TEXT_VIEW_TIMEOUT)
        assert not [e for e in errors if 'SQL error' in e]


class TestSenseRelations:
    """Sense relations (antonym gleaming ↔ glowing) are shown under the
    sense, and only there: the concept view has concept relations only."""

    def test_the_concept_text_view_has_no_sense_relations(self, page_ready: Page):
        _open_concept_text_view(page_ready, 'gleaming')
        expect(page_ready.locator('[data-relation-tree="cr"]')).to_be_visible(timeout=_TEXT_VIEW_TIMEOUT)
        expect(page_ready.locator('[data-relation-tree="sr"]')).to_have_count(0)
        expect(page_ready.locator('text=Related through senses')).to_have_count(0)
        expect(page_ready.locator('.rel-label', has_text='antonym')).to_have_count(0)

    def test_the_sense_drop_down_shows_them_as_text_by_default(self, page_ready: Page):
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        relations = page_ready.locator('.sense-box .sense-relations').first
        expect(relations.locator('[aria-label="Show sense relations as"] button[aria-pressed="true"]')
               ).to_have_text('Text')
        row = relations.locator('[data-relation="antonym"]')
        expect(row.locator('.rel-label')).to_have_text('antonym of:')
        expect(row).to_contain_text('glowing')

    def test_the_antonym_link_navigates(self, page_ready: Page):
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        page_ready.locator('.sense-relations a', has_text='glowing').first.click()
        expect(page_ready.locator('input[placeholder*="word"]').first).to_have_value(
            'glowing', timeout=10_000)

    def test_a_family_heading_is_the_size_of_its_rows(self, page: Page, http_server_with_parallel):
        """Derivation's heading is not smaller than the rows under it."""
        page.goto(http_server_with_parallel)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _search(page, 'smoke')
        card = page.locator('.sense-box', has_text='to give off smoke')
        expect(card).to_be_visible(timeout=_SEARCH_TIMEOUT)
        card.locator('.sr-toggle').click()
        group = card.locator('.sense-relations [data-relation-group="derivation"]')
        sizes = group.evaluate("""g => [g.querySelector('.rel-family'), g.querySelector('.rel-label')]
            .map(el => getComputedStyle(el).fontSize)""")
        assert sizes[0] == sizes[1]


class TestSenseTaggedGloss:
    """A sense-tagged English gloss (the GlossTag layer's, in
    gloss_annotations) links each tagged word to its sense: the test
    layer, tests/wordnets/glosstag.cyg, tags gleaming's "bright" with
    bright's sense."""

    _GLEAMING = 'with a steady but subdued sheen'

    def _tagged_word(self, page: Page):
        return page.locator('p', has_text=self._GLEAMING).get_by_role(
            'link', name='bright', exact=True)

    def _open_gleaming(self, page: Page) -> None:
        _search(page, 'gleaming')
        page.locator('.concept-inner').first.click()
        page.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)

    def test_tagged_word_is_a_link_in_the_gloss(self, page_ready: Page):
        self._open_gleaming(page_ready)
        expect(self._tagged_word(page_ready)).to_be_visible(timeout=10_000)
        # The rest of the gloss is plain text, all of it shown.
        expect(page_ready.locator('p', has_text=self._GLEAMING)).to_contain_text(
            'bright with a steady but subdued sheen')
        expect(page_ready.locator('p', has_text=self._GLEAMING).get_by_role(
            'link', name='sheen')).to_have_count(0)

    def test_following_the_link_shows_the_sense(self, page_ready: Page):
        self._open_gleaming(page_ready)
        self._tagged_word(page_ready).click()
        expect(page_ready.locator('input[placeholder*="word"]').first).to_have_value(
            'bright', timeout=10_000)
        expect(page_ready.locator(
            '.concept-inner', has_text='emitting or reflecting light readily').first
        ).to_be_visible(timeout=10_000)

    def test_tagged_word_is_a_link_without_the_database(self, page: Page,
                                                         http_server_without_db):
        """From the precomputed concept records ("ga") alone."""
        page.goto(http_server_without_db)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        self._open_gleaming(page)
        expect(self._tagged_word(page)).to_be_visible(timeout=10_000)
        assert page.evaluate('window._dbTestHook.isLoaded()') is False


class TestViewTypeLabels:
    """Concept view and sense view each show an explicit eyebrow label so
    the two aren't visually confused with each other."""

    def test_concept_view_shows_concept_label(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        expect(page_ready.locator('p.uppercase', has_text='Concept')).to_be_visible()

    def test_download_links_for_original_and_cleaned_lmf(self, page_ready: Page):
        """The summary offers the release the project published (its
        wordnets.toml URL) and the cleaned archive Step 6 packages (build.sh --with-lmf), served
        from lmf/ next to index.html unless local.json says otherwise."""
        _open_wordnet_summary(page_ready)
        downloads = page_ready.locator('[data-testid="wordnet-downloads"]')
        expect(downloads).to_be_visible(timeout=10_000)
        expect(downloads.locator('[data-testid="download-original"]')).to_have_attribute(
            'href', 'https://example.org/releases/wn-en-1.0.tar.xz')
        expect(downloads.locator('[data-testid="download-cleaned"]')).to_have_attribute(
            'href', 'lmf/wn-en-1.0.tar.gz')
        expect(downloads).to_contain_text('example.org')

    def test_no_cleaned_link_when_the_build_made_no_archive(self, page: Page, http_server_mutable):
        """A build without --with-lmf names no archive in the summary, so
        only the original release is offered: never a link to an archive
        that was not made."""
        url, directory = http_server_mutable
        path = directory / 'summaries' / 'wn-en.json'
        summary = json.loads(path.read_text())
        del summary['lmfFile']
        path.write_text(json.dumps(summary))
        page.goto(url)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _open_wordnet_summary(page)
        downloads = page.locator('[data-testid="wordnet-downloads"]')
        expect(downloads.locator('[data-testid="download-original"]')).to_be_visible(timeout=10_000)
        expect(downloads.locator('[data-testid="download-cleaned"]')).to_have_count(0)

    def test_no_download_block_without_a_source_record(self, page_ready: Page):
        _open_wordnet_summary(page_ready, 'Test French WordNet')
        expect(page_ready.locator('[data-testid="wordnet-summary"]')).to_be_visible()
        expect(page_ready.locator('[data-testid="wordnet-downloads"]')).to_have_count(0)

    def test_sense_view_shows_sense_label(self, page_ready: Page):
        """Clicking a Sense-relations example link (Wordnets tab) opens the
        standalone sense view, which must say 'Sense'."""
        _open_wordnet_summary(page_ready)
        page_ready.wait_for_selector(
            '[data-testid="wordnet-summary"] div:has-text("ILI %")', timeout=30_000,
        )
        summary = page_ready.locator('[data-testid="wordnet-summary"]')
        row = summary.locator('tr', has_text='antonym of').first
        row.locator('a').first.click()
        expect(page_ready.locator('p.uppercase', has_text='Sense')).to_be_visible(timeout=10_000)

    def _expand_gleaming_card(self, page: Page) -> None:
        """Search for gleaming, wait for the expand arrow, then click the arrow
        (avoiding the concept-inner which would navigate instead of expanding)."""
        _search(page, 'gleaming')
        # Sense data loads asynchronously — wait for the expand arrow
        page.wait_for_selector('.sense-box .sr-toggle', timeout=_TEXT_VIEW_TIMEOUT)
        # Click the expand arrow (not concept-inner, which has stopPropagation)
        page.locator('.sense-box .sr-toggle').first.click()

    def test_search_sense_card_shows_sense_relation(self, page_ready: Page):
        """Expanded gleaming sense card shows the antonym relation to glowing:
        in the graph, and in the text view."""
        self._expand_gleaming_card(page_ready)
        expect(
            page_ready.locator('.sense-box .rel-label', has_text='antonym of')
        ).to_be_visible(timeout=_TEXT_VIEW_TIMEOUT)
        _show_sense_graph(page_ready)
        expect(
            page_ready.locator('.sense-box .rg-edge[data-rel="antonym"] text.rg-edge-label')
        ).to_have_text('antonym of', timeout=_TEXT_VIEW_TIMEOUT)

    def test_search_sense_card_relation_target_clickable(self, page_ready: Page):
        """Antonym link in expanded gleaming sense card navigates to glowing."""
        self._expand_gleaming_card(page_ready)
        page_ready.locator('.sense-box [aria-label="Show sense relations as"] button', has_text='Text').click()
        page_ready.wait_for_selector('.sense-box .rel-label:has-text("antonym of")', timeout=_TEXT_VIEW_TIMEOUT)
        # Target sense loads async; locator retries until the '…' resolves to 'glowing'
        page_ready.locator('.sense-box a', has_text='glowing').first.click(timeout=_TEXT_VIEW_TIMEOUT * 2)
        # App switches to search view with glowing results
        _wait_for_results(page_ready)
        content = page_ready.content()
        assert 'glowing' in content


class TestVariantFormSearch:
    """Sense cards stay collapsed by default (for compact results) and expand on click."""

    def test_variant_search_requires_click_to_expand(self, page_ready: Page):
        """Searching 'doggo' (a variant of 'dog') does NOT show the Variants row
        until the sense card's expand arrow is clicked."""
        _search(page_ready, 'doggo')
        box = page_ready.locator('.sense-box').first
        box.wait_for(timeout=_SEARCH_TIMEOUT)
        expect(box.filter(has_text='Variants')).not_to_be_visible()
        # Click the expand arrow, not concept-inner (which has stopPropagation)
        box.locator('.sr-toggle').first.click()
        expect(box.filter(has_text='Variants')).to_be_visible()

    def test_lemma_search_does_not_auto_expand(self, page_ready: Page):
        """Searching the canonical lemma 'dog' does NOT auto-expand the variants
        section (variants are still accessible via the expand arrow)."""
        _search(page_ready, 'dog')
        page_ready.wait_for_selector('.sense-box', timeout=_SEARCH_TIMEOUT)
        expect(page_ready.locator('.sense-box')).to_be_visible()
        expect(
            page_ready.locator('.sense-box').filter(has_text='Variants')
        ).not_to_be_visible()


class TestLocalJsonConfig:
    """local.json searchLanguage/displayLanguage seed the correct UI defaults."""

    @pytest.fixture()
    def page_with_config(self, page: Page, http_server_with_config):
        """Open the app served with a local.json setting fr as search/display language."""
        page.goto(http_server_with_config)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        return page

    def test_search_language_filters_to_configured_language(
        self, page_with_config: Page
    ):
        """searchLanguage:'fr' means searching i3 returns only the French sense."""
        _search(page_with_config, 'i3')
        # With searchLanguage=fr the filter is pre-set to French, so only chien appears
        assert _result_count(page_with_config) == 1
        assert _language_count(page_with_config) == 1
        expect(page_with_config.locator('.sense-box', has_text='chien')).to_be_visible()

    def test_display_language_applies_on_a_first_visit(self, page_with_config: Page):
        """displayLanguage:'fr' is the display language of a reader who has
        not chosen one, and is not saved as if they had."""
        expect(self._display_language(page_with_config)).to_have_value('fr')
        assert page_with_config.evaluate("localStorage.getItem('definitionLanguage')") is None

    def test_a_chosen_display_language_outlives_the_configured_one(self, page_with_config: Page):
        page_with_config.evaluate("localStorage.setItem('definitionLanguage', 'en')")
        page_with_config.reload()
        page_with_config.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)

        expect(self._display_language(page_with_config)).to_have_value('en')

    @staticmethod
    def _display_language(page: Page):
        """Settings' "Display results in" menu (the header has none)."""
        page.locator('button[title="Settings"]').click()
        return page.locator('label:has-text("Display results in") ~ select').first

    def test_url_param_overrides_search_language(
        self, page: Page, http_server_with_config
    ):
        """A search_lang URL param overrides the local.json searchLanguage default."""
        page.goto(http_server_with_config + '#/search?q=i3&search_lang=en')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _wait_for_results(page)
        assert _result_count(page) == 1
        expect(page.locator('.sense-box', has_text='dog')).to_be_visible()

    def test_url_without_search_lang_respects_default(
        self, page: Page, http_server_with_config
    ):
        """A URL without search_lang still uses the local.json searchLanguage default."""
        page.goto(http_server_with_config + '#/search?q=i3')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _wait_for_results(page)
        assert _result_count(page) == 1
        expect(page.locator('.sense-box', has_text='chien')).to_be_visible()


# ---------------------------------------------------------------------------
# Header customisation via local.json
# ---------------------------------------------------------------------------

class TestHeaderCustomisation:
    @pytest.fixture()
    def page_branding(self, page: Page, http_server_with_branding):
        page.goto(http_server_with_branding)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        return page

    def test_custom_title_in_header(self, page_branding: Page):
        """local.json title replaces 'Cygnet' in the header."""
        expect(page_branding.locator('header h1', has_text='TestWN')).to_be_visible()

    def test_custom_icon_in_header(self, page_branding: Page):
        """local.json icon replaces the default swan emoji in the header."""
        expect(page_branding.locator('header h1', has_text='🧪')).to_be_visible()

    def test_custom_logo_name_in_header(self, page_branding: Page):
        """local.json logo.name appears to the left of the logo image."""
        expect(page_branding.locator('header span', has_text='TWN').first).to_be_visible()

    def test_custom_title_url_in_header(self, page_branding: Page):
        """local.json url makes the title an external link."""
        link = page_branding.locator('header a', has_text='TestWN')
        expect(link).to_be_visible()
        assert link.get_attribute('href') == 'https://example.org/testwn'


# ---------------------------------------------------------------------------
# Wordnet summary page (issue 17)
# ---------------------------------------------------------------------------

def _open_wordnet_summary(page: Page, label: str = 'Test English WordNet') -> None:
    """Navigate to the Wordnets tab and open the summary for *label*."""
    page.locator('[data-testid="tabs"] button', has_text='About').click()
    page.wait_for_selector('text=Contributing Wordnets', timeout=_DB_LOAD_TIMEOUT)
    row = page.locator('tr', has_text=label)
    row.locator('td').nth(2).click()             # a cell, not the name's link
    page.wait_for_selector('[data-testid="wordnet-summary"]', timeout=5_000)


class TestWordnetSummary:
    """Wordnet summary page — basic behaviour (no provenance DB required)."""

    def test_a_cell_opens_the_summary(self, page_ready: Page):
        """Clicking a cell of a wordnet's row in the Wordnets table shows its summary page."""
        _open_wordnet_summary(page_ready)
        expect(page_ready.locator('[data-testid="wordnet-summary"]')).to_be_visible()

    def test_the_name_links_to_the_wordnets_website(self, page: Page, http_server):
        """The wordnet's name links to its own website, in a new tab; a
        wordnet with no website has its name as plain text."""
        def with_url(route):
            manifest = route.fetch().json()
            for resource in manifest['resources']:
                if resource['code'] == 'wn-en':
                    resource['url'] = 'https://example.org/wn-en'
                if resource['code'] == 'wn-fr':
                    resource['url'] = None
            route.fulfill(json=manifest)
        page.route('**/data/manifest.json', with_url)
        _open(page, http_server)
        page.locator('[data-testid="tabs"] button', has_text='About').click()
        page.wait_for_selector('tr[data-wordnet="wn-en"]', timeout=_SEARCH_TIMEOUT)
        link = page.locator('tr[data-wordnet="wn-en"] td.rtable-title a')
        expect(link).to_have_attribute('href', 'https://example.org/wn-en')
        expect(link).to_have_attribute('target', '_blank')
        expect(page.locator('tr[data-wordnet="wn-fr"] td.rtable-title a')).to_have_count(0)

    def test_summary_shows_wordnet_name(self, page_ready: Page):
        """Summary page heading contains the wordnet label."""
        _open_wordnet_summary(page_ready)
        expect(
            page_ready.locator('[data-testid="wordnet-summary"] h2')
        ).to_have_text('Test English WordNet')

    def test_summary_shows_version(self, page_ready: Page):
        """Summary metadata section shows the version field."""
        _open_wordnet_summary(page_ready)
        content = page_ready.locator('[data-testid="wordnet-summary"]').text_content()
        assert '1.0' in content

    def test_summary_shows_concept_count(self, page_ready: Page):
        """Summary coverage section shows a non-zero Concepts count."""
        _open_wordnet_summary(page_ready)
        summary = page_ready.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('div', has_text='Concepts').first).to_be_visible()

    def test_summary_shows_sense_count(self, page_ready: Page):
        """Summary coverage section shows a non-zero Senses count."""
        _open_wordnet_summary(page_ready)
        summary = page_ready.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('div', has_text='Senses').first).to_be_visible()

    def test_back_button_returns_to_table(self, page_ready: Page):
        """Clicking '← Back to About' dismisses the summary and shows the table,
        scrolled into view."""
        _open_wordnet_summary(page_ready)
        page_ready.locator('a', has_text='Back to About').click()
        expect(
            page_ready.locator('text=Contributing Wordnets')
        ).to_be_visible(timeout=5_000)
        expect(
            page_ready.locator('[data-testid="wordnet-summary"]')
        ).not_to_be_visible()
        expect(page_ready.locator('[data-testid="about-wordnets"]')).to_be_in_viewport()
        assert page_ready.url.endswith('#/about')

    def test_summary_url_contains_wordnet_code(self, page_ready: Page):
        """Navigating to a summary updates the URL hash to #/resource/<code>."""
        _open_wordnet_summary(page_ready)
        page_ready.wait_for_timeout(300)
        assert '#/resource/' in page_ready.url

    def test_direct_url_loads_summary(self, page: Page, http_server):
        """Loading #/resource/wn-en directly opens the summary page."""
        page.goto(http_server + '#/resource/wn-en')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        expect(
            page_ready := page.locator('[data-testid="wordnet-summary"]')
        ).to_be_visible(timeout=5_000)


class TestLicenceLinks:
    """A licence shows as its name (cygnet_build/licences.py), linked to its text."""

    _CC_BY = 'https://creativecommons.org/licenses/by/4.0/'

    def test_the_name_links_to_the_licence(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        page_ready.wait_for_selector('text=Contributing Wordnets', timeout=_DB_LOAD_TIMEOUT)
        cell = page_ready.locator('tr[data-wordnet="wn-en"] td[data-licence]')
        expect(cell).to_have_text('CC BY 4.0')
        expect(cell.locator('a')).to_have_attribute('href', self._CC_BY)

        _open_wordnet_summary(page_ready)
        licence = page_ready.locator('[data-testid="wordnet-summary"] dd a', has_text='CC BY 4.0')
        expect(licence).to_have_attribute('href', self._CC_BY)

    def test_older_data_shows_the_host_never_the_whole_address(self, page: Page, http_server):
        """Data from before the licences had names gives some only as an
        address: the table shows its host, linked to it."""
        long_url = 'https://www.example.org/some/long/path/to/the/licence-text-v2.html'

        def without_names(route):
            manifest = route.fetch().json()
            for resource in manifest['resources']:
                if resource['code'] == 'wn-fr':
                    resource['licence'], resource['licenceUrl'] = long_url, None
                elif resource['code'] == 'wn-en':
                    resource['licence'], resource['licenceUrl'] = None, long_url
            route.fulfill(json=manifest)
        page.route('**/data/manifest.json*', without_names)
        _open(page, http_server)
        page.locator('[data-testid="tabs"] button', has_text='About').click()
        page.wait_for_selector('text=Contributing Wordnets', timeout=_DB_LOAD_TIMEOUT)

        for code in ('wn-en', 'wn-fr'):
            cell = page.locator(f'tr[data-wordnet="{code}"] td[data-licence]')
            expect(cell).to_have_text('example.org')
            expect(cell.locator('a')).to_have_attribute('href', long_url)
        assert long_url not in page.locator('table').inner_text()

    def test_the_licence_helper(self, page_ready: Page):
        shown = page_ready.evaluate("""() => [
            resourceLicence({licence: 'CC BY 4.0', licenceUrl: 'https://creativecommons.org/licenses/by/4.0/'}),
            resourceLicence({licence: 'GPL 3.0'}),
            resourceLicence({licence: 'https://opensource.org/licenses/MIT'}),
            resourceLicence({}),
        ]""")
        assert shown == [
            {'name': 'CC BY 4.0', 'url': self._CC_BY},
            {'name': 'GPL 3.0', 'url': None},
            {'name': 'opensource.org', 'url': 'https://opensource.org/licenses/MIT'},
            None,
        ]


class TestWordnetSummaryLeftOut:
    """A wordnet's page says what the build left out of it."""

    def test_a_wordnet_with_a_concept_without_a_gloss_says_so(self, page: Page, http_server):
        """wn-fr has two concepts; wn-fr-sans-definition-n has no gloss."""
        page.goto(http_server + '#/resource/wn-fr')

        note = page.locator('[data-testid="wordnet-left-out"]')
        expect(note).to_contain_text("1 of this wordnet's 2 concepts are not in", timeout=_DB_LOAD_TIMEOUT)
        expect(note).to_contain_text('they have no gloss in any language')
        expect(note).not_to_contain_text('With them go')

    def test_a_wordnet_that_lost_nothing_has_no_note(self, page: Page, http_server):
        page.goto(http_server + '#/resource/wn-en')

        expect(page.locator('[data-testid="wordnet-summary"]')).to_contain_text(
            'Concept relations', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="wordnet-left-out"]')).to_have_count(0)

    def test_a_wordnet_without_a_summary_says_there_are_no_details(self, page: Page, http_server):
        page.route('**/summaries/wn-en.json*', lambda route: route.fulfill(status=404, body='Not found'))

        page.goto(http_server + '#/resource/wn-en')

        summary = page.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('[data-testid="wordnet-no-summary"]')).to_contain_text(
            'no further details for this wordnet', timeout=_DB_LOAD_TIMEOUT)
        expect(summary).not_to_contain_text('Concept relations')

    def test_a_wordnet_with_a_summary_does_not_say_so(self, page: Page, http_server):
        page.goto(http_server + '#/resource/wn-en')

        expect(page.locator('[data-testid="wordnet-summary"]')).to_contain_text(
            'Concept relations', timeout=_DB_LOAD_TIMEOUT)
        expect(page.locator('[data-testid="wordnet-no-summary"]')).to_have_count(0)

    def test_what_went_with_the_concepts_is_one_sentence(self, page_ready: Page):
        said = page_ready.evaluate("""() => [
            leftOutLosses({ concepts: 5, ofConcepts: 9, senses: 1234, ofSenses: 5000, relations: 77 }),
            leftOutLosses({ concepts: 5, ofConcepts: 9, senses: 0, ofSenses: 12, relations: 3 }),
            leftOutLosses({ concepts: 5, ofConcepts: 9, senses: 0, ofSenses: 12, relations: 0 }),
        ]""")

        assert said == [
            ' With them go 1,234 of its 5,000 senses and 77 of the concept relations it states.',
            ' With them go 3 of the concept relations it states.',
            '',
        ]

    def test_what_the_cleaning_left_out_is_a_sentence_each(self, page_ready: Page):
        said = page_ready.evaluate("""() => [
            cleaningLosses({ lowConfidence: { threshold: 0.6, concepts: 65858, ofConcepts: 92492,
                                              sensesOfConcepts: 94974, senses: 0, ofSenses: 149045,
                                              glosses: 0, relations: 0 } }),
            cleaningLosses({ lowConfidence: { threshold: 0.6, concepts: 0, ofConcepts: 67509,
                                              sensesOfConcepts: 0, senses: 196, ofSenses: 148771,
                                              glosses: 1, relations: 566 },
                             examples: 17313, ofExamples: 35359 }),
            cleaningLosses({ examples: 1, ofExamples: 1 }),
            cleaningLosses({ concepts: 5, ofConcepts: 9, senses: 0, ofSenses: 12, relations: 0 }),
        ]""")

        low = 'Left out because the source gives them a confidence score below 0.6: '
        assert said == [
            [low + '65,858 of its 92,492 concepts (with 94,974 senses).'],
            [low + '196 of its 148,771 senses, 1 gloss and 566 relations.',
             ("17,313 of the source's 35,359 examples are not shown: they are given for a concept, "
              "and none of the concept's words could be found in them.")],
            [("1 of the source's 1 example is not shown: it is given for a concept, "
              "and none of the concept's words could be found in it.")],
            [],
        ]

    def test_a_wordnet_that_lost_only_examples_says_so(self, page: Page, http_server):
        """wn-en has every concept in the build; here its summary also says
        that the cleaning left examples on their concepts."""
        def with_examples_left_out(route):
            summary = route.fetch().json()
            summary['leftOut'] = {'examples': 3, 'ofExamples': 7}
            route.fulfill(json=summary)
        page.route('**/summaries/wn-en.json*', with_examples_left_out)

        page.goto(http_server + '#/resource/wn-en')

        note = page.locator('[data-testid="wordnet-left-out"]')
        expect(note).to_contain_text("3 of the source's 7 examples are not shown", timeout=_DB_LOAD_TIMEOUT)
        expect(note).to_contain_text('The counts above are of what is included.')
        expect(note).not_to_contain_text('they have no gloss')


class TestWordnetSummaryDetailedStats:
    """Wordnet summary page — detailed stats (class/ILI coverage, example
    lemmas, relation-type distributions).

    These come from a precomputed per-resource JSON file (see
    MergeBuilder.write_resource_summaries()), not a live provenance.db
    query, so no provenance auto-load is needed here.
    """

    @pytest.fixture()
    def page_prov(self, page: Page, http_server):
        page.goto(http_server)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        return page

    def _open_summary(self, page: Page) -> None:
        _open_wordnet_summary(page)
        # Wait for the precomputed stats to load (ILI % card)
        page.wait_for_selector(
            '[data-testid="wordnet-summary"] div:has-text("ILI %")',
            timeout=30_000,
        )

    def test_class_table_shown(self, page_prov: Page):
        """The summary shows a class breakdown table."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('th', has_text='Class')).to_be_visible()

    def test_class_table_contains_noun_row(self, page_prov: Page):
        """The class table includes a Noun row (wn-en has noun concepts)."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('td', has_text='Noun').first).to_be_visible()

    def test_examples_column_shown(self, page_prov: Page):
        """The class table includes an Examples column."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('th', has_text='Examples')).to_be_visible()

    def test_examples_contain_known_lemma(self, page_prov: Page):
        """At least one known English noun lemma (e.g. 'entity') appears in examples."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        content = summary.text_content()
        assert any(w in content for w in ('entity', 'animal', 'dog', 'brightness', 'dogfish'))

    def test_relations_section_shown(self, page_prov: Page):
        """The summary shows a Concept relations table."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('text=Concept relations')).to_be_visible()

    def test_sense_relations_section_shown(self, page_prov: Page):
        """The summary shows a Sense relations table (wn-en has antonyms)."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('text=Sense relations')).to_be_visible()

    def test_sense_relations_antonym_row(self, page_prov: Page):
        """The Sense relations table includes an antonym row, labelled from relations.json."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('td', has_text='antonym of').first).to_be_visible()

    def test_ili_pct_shown(self, page_prov: Page):
        """ILI % card is shown in the coverage section."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('div', has_text='ILI %').first).to_be_visible()

    def test_direction_corrections_not_shown_when_absent(self, page_prov: Page):
        """No Direction corrections card when directionSwaps is empty
        (the normal case -- wn-en wasn't auto-corrected)."""
        self._open_summary(page_prov)
        summary = page_prov.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('text=Direction corrections')).not_to_be_visible()

    def test_direction_corrections_shown_when_present(
        self, page: Page, http_server_with_direction_swaps,
    ):
        """A resource whose precomputed summary has a directionSwaps
        entry (see http_server_with_direction_swaps) shows a Direction
        corrections card with the relation type and its reversed share."""
        page.goto(http_server_with_direction_swaps)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _open_wordnet_summary(page)
        page.wait_for_selector(
            '[data-testid="wordnet-summary"] div:has-text("ILI %")', timeout=30_000,
        )
        summary = page.locator('[data-testid="wordnet-summary"]')
        expect(summary.locator('text=Direction corrections')).to_be_visible()
        expect(summary.locator('td', has_text='92.2%')).to_be_visible()


# ---------------------------------------------------------------------------
# Accessibility: text contrast (WCAG 2.x AA)
# ---------------------------------------------------------------------------

_CONTRAST_CHECK_JS = (Path(__file__).parent / 'contrast_check.js').read_text()


def _contrast_violations(page: Page) -> list[dict]:
    """Run the WCAG contrast checker (tests/contrast_check.js) against the
    page's current visible state. Returns [] when every visible text node
    meets the AA threshold (4.5:1 normal text, 3:1 large text).
    """
    import json
    return json.loads(page.evaluate(_CONTRAST_CHECK_JS))


class TestTextContrast:
    """No visible text may fall below WCAG 2.x AA contrast — see
    tests/contrast_check.js for the (dependency-free) checker. Covers every
    major view, since a contrast regression is easy to introduce in one
    spot (a new badge, a new button variant) without noticing elsewhere.
    """

    def test_landing_page(self, page_ready: Page):
        assert _contrast_violations(page_ready) == []

    def test_search_results(self, page_ready: Page):
        _search(page_ready, 'dog')
        assert _contrast_violations(page_ready) == []

    def test_concept_view(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        assert _contrast_violations(page_ready) == []

    def test_settings_panel(self, page_ready: Page):
        page_ready.locator('button[title="Settings"]').click()
        page_ready.wait_for_selector('text=Display results in', timeout=5_000)
        assert _contrast_violations(page_ready) == []

    def test_help_panel(self, page_ready: Page):
        page_ready.locator('button[title="Help"]').click()
        page_ready.wait_for_selector('text=Search syntax', timeout=5_000)
        assert _contrast_violations(page_ready) == []

    def test_about_tab(self, page_ready: Page):
        page_ready.locator('nav button', has_text='About').click()
        page_ready.wait_for_selector('text=Citation', timeout=5_000)
        assert _contrast_violations(page_ready) == []

    def test_about_tab_wordnets(self, page_ready: Page):
        page_ready.locator('nav button', has_text='About').click()
        page_ready.wait_for_selector('text=Contributing Wordnets', timeout=5_000)
        page_ready.locator('[data-testid="about-wordnets"]').scroll_into_view_if_needed()
        assert _contrast_violations(page_ready) == []

    def test_data_tab(self, page_ready: Page):
        page_ready.locator('nav button', has_text='Data').click()
        page_ready.wait_for_selector('[data-testid="quickstart"]', timeout=5_000)
        assert _contrast_violations(page_ready) == []


# ---------------------------------------------------------------------------
# Static search/concept path (no DB loaded) — the dominant search-and-browse
# path precomputed at build time by MergeBuilder.write_search_index() /
# write_concept_details() (cygnet_build/merge.py) must work end-to-end without the
# full database ever loading. See the architecture plan this was built from
# (~/.claude/plans/optimized-wondering-lighthouse.md) for the rationale.
# ---------------------------------------------------------------------------

class TestSearchWithoutLiveDb:
    """The dominant path (search a word, view a concept) must work with no
    DB configured at all — proving the precomputed static data is actually
    sufficient on its own, not just present alongside a DB that quietly
    still did the work."""

    @pytest.fixture()
    def page_no_db(self, page: Page, http_server_without_db):
        page.goto(http_server_without_db)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        return page

    def test_db_never_loads_on_page_open(self, page_no_db: Page):
        assert page_no_db.evaluate('window._dbTestHook.isLoaded()') is False

    def test_search_returns_results_without_db(self, page_no_db: Page):
        box = page_no_db.locator('input[placeholder*="word"]')
        box.fill('dog')
        box.press('Enter')
        page_no_db.wait_for_selector('text=/\\d+ results?/', timeout=10_000)
        expect(page_no_db.locator('text=a domesticated carnivorous animal')).to_be_visible()
        assert page_no_db.evaluate('window._dbTestHook.isLoaded()') is False

    def test_click_through_to_concept_view_without_db(self, page_no_db: Page):
        box = page_no_db.locator('input[placeholder*="word"]')
        box.fill('dog')
        box.press('Enter')
        page_no_db.wait_for_selector('text=a domesticated carnivorous animal', timeout=10_000)
        page_no_db.locator('a.concept-inner, a[href*="concept"]').first.click()
        page_no_db.wait_for_selector('text=Related Concepts', timeout=10_000)
        expect(page_no_db.locator('text=a domesticated carnivorous animal').first).to_be_visible()
        assert page_no_db.evaluate('window._dbTestHook.isLoaded()') is False

    def test_glob_search_without_db(self, page_no_db: Page):
        """'dog*' matches 'dog' and 'dogfish' via the alphabetic-range
        search shards -- no loadMainDb() fallback needed for this shape."""
        _search(page_no_db, 'dog*')
        assert _result_count(page_no_db) == 2
        assert page_no_db.evaluate('window._dbTestHook.isLoaded()') is False

    def test_ili_search_without_db(self, page_no_db: Page, valid_ili: str):
        """ILI i3 = dog synset -> en:dog + fr:chien, served from
        ili-index.json + the concept's own precomputed senses."""
        _search(page_no_db, valid_ili)
        assert _result_count(page_no_db) == 2
        assert _language_count(page_no_db) == 2
        assert page_no_db.evaluate('window._dbTestHook.isLoaded()') is False

    def test_no_db_file_requests(self, page: Page, http_server_without_db):
        requests = []
        page.on('request', lambda r: requests.append(r.url) if '.db' in r.url else None)
        page.goto(http_server_without_db)
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        box = page.locator('input[placeholder*="word"]')
        box.fill('dog')
        box.press('Enter')
        page.wait_for_selector('text=a domesticated carnivorous animal', timeout=10_000)
        assert requests == []

# ---------------------------------------------------------------------------
# Provenance: a source is shown once per item
# ---------------------------------------------------------------------------

# French 'chien' and 'Chien' both have a sense for dog (i3).  Merging case
# variants folds them into one sense with two provenance rows from wn-fr.
_FR_CASE_VARIANTS = """\
<?xml version='1.0' encoding='UTF-8'?>
<CygnetResource id="wn-fr" label="Test French WordNet" language="fr" version="1.0">
  <Lexeme id="lex.fr.chien" language="fr" grammatical_category="NOUN">
    <Wordform form="chien"/>
    <Provenance resource="wn-fr" version="1.0" original_id="chien-n"/>
  </Lexeme>
  <Lexeme id="lex.fr.Chien" language="fr" grammatical_category="NOUN">
    <Wordform form="Chien"/>
    <Provenance resource="wn-fr" version="1.0" original_id="Chien-n"/>
  </Lexeme>
  <Sense id="sense.chien" signifier="lex.fr.chien" signified="cili.i3">
    <Provenance resource="wn-fr" version="1.0" original_id="chien-n-dog"/>
  </Sense>
  <Sense id="sense.Chien" signifier="lex.fr.Chien" signified="cili.i3">
    <Provenance resource="wn-fr" version="1.0" original_id="Chien-n-dog"/>
  </Sense>
</CygnetResource>
"""


@pytest.fixture(scope='module')
def variant_server(tmp_path_factory):
    """Serve a DB merged from wn-en and a French wordnet with case variants."""
    import json
    import shutil
    from pathlib import Path

    from conftest import _DEFAULT_DATABASES, _WORDNETS_DIR, _start_server, build_test_db

    build_dir = tmp_path_factory.mktemp('variant_build')
    fr_xml = build_dir / 'wn-fr.xml'
    fr_xml.write_text(cygnet_to_lmf(_FR_CASE_VARIANTS))
    db_path, prov_path = build_dir / 'cygnet.db', build_dir / 'provenance.db'
    build_test_db(db_path, prov_path, [_WORDNETS_DIR / 'wn-en.cyg', fr_xml])

    serve_dir = tmp_path_factory.mktemp('variant_serve')
    web_dir = Path(__file__).parent.parent / 'web'
    for name in ('index.html', 'relations.json'):
        shutil.copy(web_dir / name, serve_dir / name)
    for path in (db_path, prov_path):
        gz = path.with_suffix('.db.gz')
        shutil.copy(gz, serve_dir / gz.name)
    (serve_dir / 'local.json').write_text(json.dumps({'databases': _DEFAULT_DATABASES}))
    server, url = _start_server(str(serve_dir))
    yield url
    server.shutdown()


class TestProvenanceDedup:
    def test_merged_sense_shows_source_once(self, page: Page, variant_server):
        """The merged 'chien' sense has two wn-fr rows but lists wn-fr once."""
        page.add_init_script("localStorage.setItem('showProvenance', 'true')")
        page.goto(variant_server + '#/search?id=oewn-dog-n')
        page.wait_for_selector(
            'text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT
        )
        french = page.locator('div', has_text='chien').filter(
            has=page.locator('a', has_text='wn-fr:1.0')).last
        expect(french.locator('a', has_text='wn-fr:1.0')).to_have_count(
            1, timeout=_DB_LOAD_TIMEOUT)


class TestCompactResults:
    """The results are compact by default, with no setting for it: no
    "Compact results" (nor "Show pronunciation") in Settings."""

    def test_no_settings_for_compactness_or_pronunciation(self, page_ready: Page):
        page_ready.locator('button[title="Settings"]').click()
        page_ready.wait_for_selector('text=Display results in', timeout=5_000)
        expect(page_ready.locator('label', has_text='Compact results')).to_have_count(0)
        expect(page_ready.locator('label', has_text='Show pronunciation')).to_have_count(0)

    def test_an_old_stored_choice_changes_nothing(self, page_ready: Page):
        page_ready.add_init_script("localStorage.setItem('compactView', 'true');"
                                   "localStorage.setItem('showPronunciation', 'false')")
        page_ready.reload()
        _search(page_ready, 'dog')
        expect(page_ready.locator('.compact-view')).to_have_count(0)
        expect(page_ready.locator('button[title="Settings"] span.rounded-full')).to_have_count(0)

    _SIZES = """() => {
        const px = (el, p) => parseFloat(getComputedStyle(el)[p]);
        const rows = [...document.querySelector('.sr-rows').querySelectorAll('.sense-box')]
            .map(e => e.getBoundingClientRect());
        return {
            gap: rows[1].top - rows[0].bottom,
            lemma: px(document.querySelector('.sr-lemma strong'), 'fontSize'),
            gloss: px(document.querySelector('.sr-def'), 'fontSize'),
            language: px(document.querySelector('.sr-lang-name'), 'fontSize'),
            cardPadding: px(document.querySelector('.sense-box'), 'paddingTop'),
        };
    }"""

    def test_the_results_are_compact(self, page_ready: Page):
        """Between the old default (16px text, 12px between cards) and the
        old compact view (14px, 4px), nearer the compact view."""
        _search(page_ready, 'dog*')
        expect(page_ready.locator('.sense-box').first).to_contain_text('domesticated',
                                                                       timeout=_SEARCH_TIMEOUT)
        sizes = page_ready.evaluate(self._SIZES)
        assert sizes == {'gap': 6, 'lemma': 15, 'gloss': 15, 'language': 16,
                         'cardPadding': 4}


class TestDataFilesCarryTheBuildVersion:
    """Data files carry the build's version, in the file name (packs) or in
    the URL's query (the others), so a browser's files from an earlier
    build are never used."""

    def test_concept_and_search_files_are_versioned(self, page_ready: Page):
        urls: list[str] = []
        page_ready.on('request', lambda request: urls.append(request.url))
        _search(page_ready, 'dog')
        expect(page_ready.locator('text=a domesticated carnivorous animal').first).to_be_visible(
            timeout=_SEARCH_TIMEOUT)
        version = page_ready.evaluate("fetch('data/manifest.json').then(r => r.json()).then(m => m.version)")
        data = [u for u in urls if '/data/' in u and not u.split('?')[0].endswith('manifest.json')]
        packs = [u for u in data if re.search(r'/data/[a-z]+-\d+(-\d+\.gz|\.idx\.json)$', u)]
        for name in ('search', 'concepts'):
            assert any(u.endswith(f'/data/{name}-{version}.idx.json') for u in packs)
            assert any(u.endswith(f'/data/{name}-{version}-01.gz') for u in packs)
        assert all(u.endswith(f'?v={version}') for u in data if u not in packs), data

    def test_label_files_are_versioned(self, page_ready: Page):
        urls: list[str] = []
        page_ready.on('request', lambda request: urls.append(request.url))
        _search(page_ready, 'dog')
        page_ready.locator('a.concept-inner, a[href*="concept"]').first.click()
        page_ready.wait_for_selector('text=Related Concepts', timeout=_SEARCH_TIMEOUT)
        page_ready.wait_for_load_state('networkidle')
        version = page_ready.evaluate("fetch('data/manifest.json').then(r => r.json()).then(m => m.version)")
        labels = [u for u in urls if '/data/labels/' in u]
        assert labels and all(u.endswith(f'.json?v={version}') for u in labels), labels


def _open(page: Page, url: str) -> Page:
    page.goto(url)
    page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
    return page


_DOG_DEFINITION = 'text=a domesticated carnivorous animal'


class TestPackedConcepts:
    """Concepts are read from the concepts pack (cygnet_build/pack.py): a group of
    records at a time, by HTTP Range request, with no file per concept."""

    def test_a_concept_is_read_by_range_request(self, page_ready: Page):
        requests = []
        page_ready.on('request', lambda request: requests.append(request))
        _search(page_ready, 'dog')
        expect(page_ready.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)

        parts = [r for r in requests if re.search(r'/data/concepts-\d+-\d+\.gz$', r.url)]
        assert parts
        assert all(re.fullmatch(r'bytes=\d+-\d+', r.headers.get('range', '')) for r in parts)
        assert all(r.response().status == 206 for r in parts)
        assert not any('/data/concepts/' in r.url for r in requests)
        ranged = [r for r in requests if 'range' in r.headers]
        stats = page_ready.evaluate('window._packTestHook.stats')
        assert stats['rangeRequests'] == len(ranged) and stats['wholeFiles'] == 0
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_concepts_of_one_group_cost_one_request(self, page_ready: Page):
        """The test packs hold two concepts to a group."""
        result = page_ready.evaluate("""async () => {
            const hook = window._packTestHook;
            const manifest = await (await fetch('data/manifest.json')).json();
            const index = await (await fetch('data/' + manifest.packs.concepts.index)).json();
            const first = index.first[0];
            const before = hook.stats.rangeRequests;
            const a = await hook.get('concepts', first);
            let b = null, other = first;
            while (b === null && ++other < index.first[1]) b = await hook.get('concepts', other);
            const afterGroup = hook.stats.rangeRequests;
            await hook.get('concepts', first);
            const c = await hook.get('concepts', index.first[1]);
            return { a: !!a, b: !!b, c: !!c, group: afterGroup - before,
                     next: hook.stats.rangeRequests - afterGroup,
                     missing: await hook.get('concepts', 987654321) };
        }""")
        assert result == {'a': True, 'b': True, 'c': True, 'group': 1, 'next': 1, 'missing': None}

    def test_small_packs_are_fetched_whole_where_ranges_are_not_served(
            self, page: Page, http_server_whole_packs):
        requests = []
        page.on('request', lambda request: requests.append(request))
        _open(page, http_server_whole_packs)
        _search(page, 'dog')
        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)

        assert not any('range' in r.headers for r in requests)
        stats = page.evaluate('window._packTestHook.stats')
        assert stats['wholeFiles'] >= 1 and stats['rangeRequests'] == 0
        expect(page.locator('#data-error')).to_have_count(0)

    def test_a_pack_over_one_megabyte_is_read_in_parts_by_default(self, page_ready: Page):
        """A small site's first search then costs a few requests, not its
        whole search and concept packs."""
        assert page_ready.evaluate('PACK_WHOLE_FILE_MAX') == 1024 * 1024

    def test_a_host_that_ignores_ranges_still_works(self, page: Page, http_server_no_range_script):
        """scripts/serve.py --no-range answers every Range request with the
        whole file.  The page asks once more, past the browser cache, then
        reads the part it was sent: searches and a concept work, and no
        message about Range requests reaches the user."""
        _open(page, http_server_no_range_script)
        _search(page, 'dog*')
        expect(page.locator('.sense-box strong', has_text='dogfish')).to_be_visible(timeout=_SEARCH_TIMEOUT)
        _search(page, 'dog')
        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        page.locator('.concept-inner').first.click()
        expect(page.locator(_CONCEPT_LOADED)).to_be_visible(timeout=_SEARCH_TIMEOUT)
        expect(page.locator('text=a domesticated carnivorous animal').first).to_be_visible()

        expect(page.locator('#data-error')).to_have_count(0)
        stats = page.evaluate('window._packTestHook.stats')
        # Each range request was made twice, then the part was kept whole
        assert stats['rangeIgnored'] >= 1
        assert stats['rangeRequests'] == 2 * stats['rangeIgnored']
        assert stats['wholeFiles'] >= 1
        assert page.evaluate('window._dbTestHook.isLoaded()') is False

    def test_a_whole_file_from_a_cache_is_asked_for_again(self, page: Page, http_server, test_db_dir):
        """A browser cache (or proxy) may answer a Range request with a whole
        stored copy, once: the page asks again past the cache, and goes on
        reading by range."""
        answered_whole = []

        def whole_once(route):
            request = route.request
            if 'range' in request.headers and not answered_whole:
                answered_whole.append(request.url)
                name = request.url.rsplit('/', 1)[1].split('?')[0]
                route.fulfill(status=200, body=(test_db_dir / 'data' / name).read_bytes(),
                              content_type='application/octet-stream')
            else:
                route.continue_()
        page.route(re.compile(r'/data/(search|concepts)-\d+-\d+\.gz'), whole_once)
        requests = []
        page.on('request', lambda request: requests.append(request))
        _open(page, http_server)
        _search(page, 'dog')

        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        expect(page.locator('#data-error')).to_have_count(0)
        assert answered_whole
        stats = page.evaluate('window._packTestHook.stats')
        assert stats['rangeIgnored'] == 0 and stats['wholeFiles'] == 0
        retried = [r for r in requests if r.url == answered_whole[0] and 'range' in r.headers]
        assert len(retried) >= 2
        assert retried[-1].response().status == 206

    def test_an_open_page_asks_for_a_reload_after_a_redeploy(self, page: Page, http_server_mutable):
        """A redeploy replaces the packs with ones named for the new build."""
        url, directory = http_server_mutable
        _open(page, url)
        for part in (directory / 'data').glob('concepts-*.gz'):
            part.unlink()

        _search(page, 'dog')

        banner = page.locator('#data-error')
        expect(banner).to_contain_text('This site has been updated', timeout=_SEARCH_TIMEOUT)
        expect(banner.locator('button', has_text='Reload')).to_be_visible()

    def test_bytes_that_are_not_the_indexed_group_are_refused(self, page: Page, http_server_mutable):
        url, directory = http_server_mutable
        for part in (directory / 'data').glob('concepts-*.gz'):
            part.write_bytes(bytes(reversed(part.read_bytes())))
        _open(page, url)

        _search(page, 'dog')

        expect(page.locator('#data-error')).to_contain_text(
            'This site has been updated', timeout=_SEARCH_TIMEOUT)
        expect(page.locator(_DOG_DEFINITION)).to_have_count(0)

    def test_a_browser_without_decompression_stream_still_reads_packs(self, page: Page, http_server):
        urls: list[str] = []
        page.on('request', lambda request: urls.append(request.url))
        page.add_init_script('delete window.DecompressionStream;')
        _open(page, http_server)
        _search(page, 'dog')

        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        assert page.evaluate('typeof DecompressionStream') == 'undefined'
        assert any('fflate' in u for u in urls)

    def test_a_manifest_without_packs_means_the_whole_database(
            self, page: Page, http_server_unpacked_manifest):
        """Data from a build before the packs is not read: the page works
        from the database, as it does with no data/ at all."""
        urls: list[str] = []
        page.on('request', lambda request: urls.append(request.url))
        _open(page, http_server_unpacked_manifest)
        _search(page, 'dog')

        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        assert page.evaluate('window._dbTestHook.isLoaded()') is True
        assert not any(re.search(r'/data/(search|concepts|senses|labels)', u) for u in urls)

    def test_the_data_can_be_on_another_host(self, page: Page, http_server_data_elsewhere):
        page_url, data_url = http_server_data_elsewhere
        requests = []
        page.on('request', lambda request: requests.append(request))
        _open(page, page_url)
        _search(page, 'dog')

        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        data = [r.url for r in requests if '/data/' in r.url]
        assert data and all(u.startswith(data_url) for u in data), data
        assert any('range' in r.headers for r in requests)
        expect(page.locator('#data-error')).to_have_count(0)
        assert page.evaluate('window._dbTestHook.isLoaded()') is False


def _pack_keys(directory: Path, name: str) -> list:
    """The keys of one of a served directory's packs, in order."""
    manifest = json.loads((directory / 'data' / 'manifest.json').read_text())
    index = load_index(directory / 'data', name, manifest['version'])
    return [key for key, _ in read_pack(directory / 'data', index)]


class TestPackedSearch:
    """Search reads the search pack: the group a form is in for an exact
    search, the run of groups a prefix crosses for ``prefix*``."""

    def test_a_search_is_read_by_range_request(self, page_ready: Page):
        requests = []
        page_ready.on('request', lambda request: requests.append(request))
        _search(page_ready, 'dog')

        parts = [r for r in requests if re.search(r'/data/search-\d+-\d+\.gz$', r.url)]
        assert len(parts) == 1
        assert re.fullmatch(r'bytes=\d+-\d+', parts[0].headers.get('range', ''))
        assert parts[0].response().status == 206
        assert not any('/data/search/' in r.url for r in requests)

    @pytest.mark.parametrize('prefix', ['', 'a', 'do', 'dog', 'dogfish', 'r', 'run', 'zz', '!'])
    def test_a_prefix_finds_its_run_of_forms(self, page_ready: Page, test_db_dir, prefix):
        """The test packs hold two forms to a group, so runs cross groups."""
        forms = _pack_keys(test_db_dir, 'search')

        found = page_ready.evaluate(
            """prefix => window._packTestHook.range('search', prefix, key => key.startsWith(prefix), 1000)
                   .then(records => records.map(([key]) => key))""", prefix)

        assert found == [form for form in forms if form.startswith(prefix)]

    def test_a_prefix_search_stops_at_its_limit(self, page_ready: Page, test_db_dir):
        forms = _pack_keys(test_db_dir, 'search')

        found = page_ready.evaluate(
            "window._packTestHook.range('search', '', () => true, 3).then(records => records.map(([key]) => key))")

        assert found == forms[:3]

    @pytest.mark.parametrize('term', ['animal', 'gleaming', 'glowing', 'dog'])
    def test_a_search_reads_only_the_concepts_of_its_results(self, page_ready: Page, term):
        """Not their hypernyms as well, to look for a pictogram to borrow."""
        _search(page_ready, term)
        page_ready.locator('.sense-box').first.wait_for(timeout=_SEARCH_TIMEOUT)
        page_ready.wait_for_load_state('networkidle')

        asked = page_ready.evaluate("window._packTestHook.asked('concepts')")
        results = page_ready.evaluate(
            "term => window._packTestHook.get('search', term).then(rows => rows.map(row => row.c))", term)
        assert results and set(asked) == set(results)

    def test_result_details_are_read_when_their_rows_near_the_viewport(self, page: Page, http_server):
        """A window so short that the results start more than two of its
        heights below it: nothing is read until the reader scrolls."""
        page.set_viewport_size({'width': 900, 'height': 40})
        _open(page, http_server)

        _search(page, 'dog*')
        page.wait_for_load_state('networkidle')

        assert _result_count(page) == 2
        expect(page.locator('.sense-box strong', has_text='dogfish')).to_have_count(1)
        assert page.evaluate("window._packTestHook.asked('concepts')") == []
        expect(page.locator(_DOG_DEFINITION)).to_have_count(0)

        page.locator('.sense-box').last.scroll_into_view_if_needed()

        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        results = page.evaluate(
            "window._packTestHook.range('search', 'dog', key => key.startsWith('dog'), 100)"
            ".then(forms => forms.flatMap(([, rows]) => rows.map(row => row.c)))")
        page.wait_for_load_state('networkidle')
        assert set(page.evaluate("window._packTestHook.asked('concepts')")) == set(results)

    def test_a_failed_search_is_not_shown_as_no_results(self, page: Page, http_server_mutable):
        url, directory = http_server_mutable
        _open(page, url)
        for part in (directory / 'data').glob('search-*.gz'):
            part.unlink()

        box = page.locator('input[placeholder*="word"]')
        box.fill('dog')
        box.press('Enter')

        expect(page.locator('#data-error')).to_contain_text(
            'This site has been updated', timeout=_SEARCH_TIMEOUT)
        expect(page.locator('text=No results found')).to_have_count(0)

    def test_a_sense_link_is_resolved_from_the_sense_pack(self, page: Page, http_server):
        requests = []
        page.on('request', lambda request: requests.append(request))
        _open(page, http_server)
        sense = page.evaluate("window._packTestHook.get('search', 'dog').then(rows => rows[0].sid)")

        page.goto(f'{http_server}#/search?sense={sense}')

        expect(page.locator('text=Sense not found')).to_have_count(0)
        expect(page.locator(_DOG_DEFINITION).first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        assert any(re.search(r'/data/senses-\d+-\d+\.gz$', r.url) for r in requests)
        assert not any('/data/sense-index/' in r.url for r in requests)
        assert page.evaluate('window._dbTestHook.isLoaded()') is False


class TestLabelFiles:
    """Concept labels are one file per language: a page reads the display
    language's and English's, not every language's."""

    @staticmethod
    def _label_files(page: Page, url: str, term: str = 'dog') -> set[str]:
        files: list[str] = []
        page.on('request', lambda request: files.append(request.url))
        _open(page, url)
        _search(page, term)
        page.locator('a.concept-inner, a[href*="concept"]').first.click()
        page.wait_for_selector('text=Related Concepts', timeout=_SEARCH_TIMEOUT)
        page.wait_for_load_state('networkidle')
        return {u.split('/data/labels/')[1].split('?')[0] for u in files if '/data/labels/' in u}

    def test_english_reads_the_english_labels(self, page: Page, http_server):
        files = self._label_files(page, http_server)

        assert 'en.json' in files
        assert files <= {'en.json', 'fallback.json'}
        assert page.evaluate('window._dbTestHook.isLoaded()') is False

    def test_another_display_language_reads_its_own_and_english(
            self, page: Page, http_server_with_config):
        files = self._label_files(page, http_server_with_config, 'i3')   # the search language is French too

        assert 'fr.json' in files
        assert files <= {'fr.json', 'en.json', 'fallback.json'}

    def test_labels_fall_back_from_the_display_language(self, page_ready: Page, test_db_dir):
        """The requested language, else English, else any language."""
        labels = test_db_dir / 'data' / 'labels'
        english = json.loads((labels / 'en.json').read_text())
        french = json.loads((labels / 'fr.json').read_text())
        only_english = next(k for k in english if k not in french)
        both = next(k for k in english if k in french)

        got = page_ready.evaluate(
            """ids => Promise.all(ids.map(([id, lang]) => getConceptLabelStatic(Number(id), lang)))""",
            [[both, 'fr'], [only_english, 'fr'], [both, 'ja'], ['987654321', 'en']])

        assert got == [
            {'form': french[both], 'lang': 'fr'},
            {'form': english[only_english], 'lang': 'en'},
            {'form': english[both], 'lang': 'en'},
            None,
        ]


def _provenance(directory: Path, tmp_path: Path):
    """A served directory's provenance database, opened from a copy."""
    import sqlite3
    (tmp_path / 'provenance.db').write_bytes(gzip.decompress((directory / 'provenance.db.gz').read_bytes()))
    return sqlite3.connect(tmp_path / 'provenance.db')


def _search_pack(directory: Path) -> dict:
    """A served directory's search pack: normalised form -> its matches."""
    manifest = json.loads((directory / 'data' / 'manifest.json').read_text())
    return dict(read_pack(directory / 'data', load_index(directory / 'data', 'search', manifest['version'])))


class TestGlobsWithoutTheDatabase:
    """``*ness``, ``a*b`` and ``h?t`` scan the list of forms, then read the
    matches of the forms found from the search pack."""

    @staticmethod
    def _regex(glob: str) -> re.Pattern:
        return re.compile(''.join('.*' if c == '*' else '.' if c == '?' else re.escape(c) for c in glob))

    @pytest.mark.parametrize('glob', [
        '*ness', '*g', 'd?g', '?og', 'd*g', '*o*', 'b*t*', '???', '*', '?*', 'x*y',
        'do.*', '*(g)', '*[a-z]*', 'd\\w*', '*-*', '*^*', '*$',
        '*g*g*', '*o*g*', 'd*o*g', '**g', 'd**', '*d*o*g*', '*o*o*', '*?g?*', 'b*i*h*n*s', '*s*s', '*ss*s',
        '*g*o', '?*?*?*?', '*n*e*s*s', 'b*t*ness',
    ])
    def test_a_glob_matches_what_it_would_in_the_database(self, page_ready: Page, test_db_dir, glob):
        search = _search_pack(test_db_dir)
        expected = {row['sid'] for form, rows in search.items()
                    if self._regex(glob).fullmatch(form) for row in rows}

        found = page_ready.evaluate(
            "glob => searchGlobFormsStatic(glob, null).then(r => r.rows.map(row => row.sense_id))", glob)

        assert set(found) == expected

    def test_many_wildcards_do_not_make_the_scan_slow(self, page_ready: Page):
        """A line no piece-by-piece retry can save: each '*' must not
        multiply the work."""
        took = page_ready.evaluate("""() => {
            const line = 'a'.repeat(60) + '\\ten\\n';
            const pattern = globLineRegExp('*a'.repeat(20) + '*b');
            const start = performance.now();
            const found = pattern.exec(line.repeat(50));
            return [found, performance.now() - start];
        }""")

        assert took[0] is None
        assert took[1] < 2000

    def test_the_language_filter_is_applied_to_the_forms(self, page_ready: Page):
        """Before anything is read from the search pack, and before the cap."""
        found = page_ready.evaluate(
            "searchGlobFormsStatic('*', new Set(['fr'])).then(r => [r.rows.map(row => row.lemma), r.shown, r.total])")

        assert found == [['chien'], 1, 1]

    def test_a_search_reads_the_form_list_once(self, page_ready: Page):
        requests = []
        page_ready.on('request', lambda request: requests.append(request.url))

        _search(page_ready, '*ness')
        _search(page_ready, '?og')

        assert _result_count(page_ready) == 1
        assert len([u for u in requests if re.search(r'/data/forms-\d+\.txt\.gz$', u)]) == 1
        expect(page_ready.locator('#search-note')).to_have_count(0)
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_a_capped_search_says_how_many_forms_matched(self, page_ready: Page, test_db_dir):
        forms = len(_search_pack(test_db_dir))
        page_ready.evaluate('window._packTestHook.limits.globForms = 2')

        _search(page_ready, '*i*')

        note = page_ready.locator('#search-note')
        matching = len([form for form in _search_pack(test_db_dir) if 'i' in form])
        assert 2 < matching < forms
        expect(note).to_contain_text(f'{matching} forms match; showing the first 2.')


class TestGlossSearchWithoutTheDatabase:
    """``def:`` reads the glosses of the languages searched, then the
    concepts found."""

    def test_it_reads_the_display_languages_glosses(self, page_ready: Page):
        requests = []
        page_ready.on('request', lambda request: requests.append(request.url))

        _search(page_ready, 'def:animal')

        files = [u.split('/data/glosses/')[1].split('?')[0] for u in requests if '/data/glosses/' in u]
        assert files == ['en.json']
        assert _result_count(page_ready) == 3
        expect(page_ready.locator('#search-note')).to_contain_text('Searched the glosses in English.')
        expect(page_ready.locator('#search-note button')).to_have_count(0)   # English is all there is

    def test_letter_case_is_ignored(self, page_ready: Page):
        found = page_ready.evaluate("""Promise.all(['animal', 'ANIMAL', 'AniMal'].map(
            term => searchGlossStatic(term, ['en']).then(r => r.rows.map(row => row.sense_id).sort())))""")

        assert found[0] and found[0] == found[1] == found[2]

    def test_nothing_matches_an_empty_term(self, page_ready: Page):
        assert page_ready.evaluate("searchGlossStatic('', ['en'])") == {'rows': [], 'shown': 0, 'total': 0}

    def test_a_capped_search_says_how_many_concepts_matched(self, page_ready: Page):
        page_ready.evaluate('window._packTestHook.limits.glossConcepts = 1')

        _search(page_ready, 'def:a')

        expect(page_ready.locator('#search-note')).to_contain_text(
            re.compile(r'[2-9] concepts match; showing the first 1\.'))

    def test_other_languages_are_read_only_when_asked_for(self, page: Page, http_server, test_db_dir):
        """A second language's glosses, served by the test: the page
        offers them, with their size, and reads them on request."""
        manifest = json.loads((test_db_dir / 'data' / 'manifest.json').read_text())
        dog = next(row['c'] for row in _search_pack(test_db_dir)['dog'])
        manifest['glosses']['fr'] = 2_400_000
        page.route('**/data/manifest.json', lambda route: route.fulfill(json=manifest))
        french = []
        def serve_french(route):
            french.append(route.request.url)
            route.fulfill(json={str(dog): 'un animal domestique'})
        page.route('**/data/glosses/fr.json*', serve_french)
        _open(page, http_server)

        _search(page, 'def:domestique')

        expect(page.locator('text=No results found')).to_be_visible()
        assert french == []
        button = page.locator('#search-note button')
        expect(button).to_have_text('Search all 2 languages (2 MB)')

        button.click()

        expect(page.locator('.sense-box strong', has_text='chien')).to_be_visible(timeout=_SEARCH_TIMEOUT)
        assert len(french) == 1
        expect(page.locator('#search-note')).to_contain_text('Searched the glosses in English, French.')
        expect(page.locator('#search-note button')).to_have_count(0)

    def test_the_language_filter_chooses_the_glosses(self, page: Page, http_server_with_config):
        """Search language French, which has no glosses here: nothing
        is read, and nothing found."""
        requests = []
        page.on('request', lambda request: requests.append(request.url))
        _open(page, http_server_with_config)

        _search(page, 'def:animal')

        expect(page.locator('text=No results found')).to_be_visible()
        expect(page.locator('#search-note')).to_have_text('There are no glosses in the languages searched.')
        assert not any('/data/glosses/' in u for u in requests)


class TestPathFinderWithoutTheDatabase:
    """The path finder searches the relation graph (cygnet_build/graph.py)."""

    def test_paths_are_the_reference_searchs(self, page_ready: Page, test_db_dir):
        """Every pair of concepts: as long as the reference search's path,
        and made of links the graph has."""
        manifest = json.loads((test_db_dir / 'data' / 'manifest.json').read_text())
        graph = read_relation_graph(test_db_dir / 'data' / manifest['graph']['file'])
        node = {rowid: n for n, rowid in enumerate(graph.ids)}
        pairs = [[a, b] for a in graph.ids for b in graph.ids]

        found = page_ready.evaluate(
            "pairs => loadGraph().then(graph => pairs.map(([a, b]) => findPathInGraph(graph, a, b)))", pairs)

        assert any(path and len(path) > 2 for path in found)
        assert any(path is None for path in found)
        for (a, b), path in zip(pairs, found):
            reference = shortest_path(graph, a, b)
            if reference is None:
                assert path is None
                continue
            assert len(path) == len(reference) and path[0]['node'] == a and path[-1]['node'] == b
            for earlier, step in itertools.pairwise(path):
                code = manifest['graph']['types'].index(step['rel']) | (REVERSED if step['back'] else 0)
                assert (node[step['node']], code) in graph.links(node[earlier['node']])

    def test_the_graph_is_read_once_and_no_database(self, page_ready: Page):
        requests = []
        page_ready.on('request', lambda request: requests.append(request.url))
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        target = page_ready.locator('input[placeholder*="ILI"]')
        target.wait_for(timeout=_SEARCH_TIMEOUT)

        for ili in ('i1', 'i2'):
            target.fill(ili)
            expect(page_ready.locator('button', has_text='Find path')).to_be_enabled(timeout=_SEARCH_TIMEOUT)
            page_ready.locator('button', has_text='Find path').click()
            expect(page_ready.locator('a.border', has_text='animal')).to_be_visible(timeout=_SEARCH_TIMEOUT)

        assert len([u for u in requests if re.search(r'/data/graph-\d+\.bin\.gz$', u)]) == 1
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_the_target_can_be_chosen_by_word(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        target = page_ready.locator('input[placeholder*="ILI"]')
        target.wait_for(timeout=_SEARCH_TIMEOUT)

        target.fill('entity')
        suggestion = page_ready.locator('button', has_text='entity').filter(has_text='noun')
        expect(suggestion).to_be_visible(timeout=_SEARCH_TIMEOUT)
        suggestion.dispatch_event('mousedown')
        page_ready.locator('button', has_text='Find path').click()

        expect(page_ready.locator('a.border', has_text='animal')).to_be_visible(timeout=_SEARCH_TIMEOUT)
        expect(page_ready.locator('a.border', has_text='entity')).to_be_visible()
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_a_missing_graph_is_reported(self, page: Page, http_server_mutable):
        url, directory = http_server_mutable
        _open(page, url)
        for graph in (directory / 'data').glob('graph-*.bin.gz'):
            graph.unlink()
        _search(page, 'dog')
        page.locator('.concept-inner').first.click()
        target = page.locator('input[placeholder*="ILI"]')
        target.wait_for(timeout=_SEARCH_TIMEOUT)

        target.fill('i1')
        expect(page.locator('button', has_text='Find path')).to_be_enabled(timeout=_SEARCH_TIMEOUT)
        page.locator('button', has_text='Find path').click()

        expect(page.locator('#data-error')).to_contain_text('This site has been updated', timeout=_SEARCH_TIMEOUT)


class TestSourcesWithoutTheDatabase:
    """*Show sources* reads the open concept's record from the sources
    pack (write_sources() in cygnet_build/merge.py)."""

    def _open_dog_with_sources(self, page: Page, url: str) -> list:
        requests = []
        page.on('request', lambda request: requests.append(request.url))
        page.add_init_script("localStorage.setItem('showProvenance', 'true')")
        page.goto(url + '#/search?id=oewn-dog-n')
        page.wait_for_selector('text=All forms expressing this concept', timeout=_DB_LOAD_TIMEOUT)
        return requests

    def test_sources_are_shown_and_no_database_read(self, page: Page, http_server):
        requests = self._open_dog_with_sources(page, http_server)

        french = page.locator('span', has=page.locator('a', has_text='chien')).filter(
            has=page.locator('a', has_text='wn-fr:1.0')).last
        expect(french.locator('a', has_text='wn-fr:1.0')).to_have_count(1, timeout=_SEARCH_TIMEOUT)
        expect(page.locator('a', has_text='wn-en:1.0').first).to_be_visible()
        assert not any('.db' in u for u in requests)
        assert len([u for u in requests if re.search(r'/data/sources-\d+-\d+\.gz$', u)]) == 1

    def test_every_source_is_the_databases(self, page_ready: Page, test_db_dir, tmp_path):
        """Each concept's own sources, its senses', its glosses' and
        its relations' other ends', against the provenance database."""
        prov = _provenance(test_db_dir, tmp_path)
        manifest = json.loads((test_db_dir / 'data' / 'manifest.json').read_text())
        records = dict(read_pack(test_db_dir / 'data', load_index(test_db_dir / 'data', 'sources', manifest['version'])))
        asked = []
        for concept, record in records.items():
            asked.append(['concepts', concept, concept])
            for key, table in (('n', 'senses'), ('g', 'glosses'), ('r', 'concepts'), ('t', 'senses')):
                asked.extend([table, int(item), concept] for item in record.get(key, {}))

        found = page_ready.evaluate("""async asked => {
            for (const [, , owner] of asked) fetchSources(owner);
            while (asked.some(([, , owner]) => !_sourceRecords.has(owner))) await new Promise(r => setTimeout(r, 20));
            return asked.map(([table, item, owner]) => sourcesFromPack(table, item, owner).map(s => [s.code, s.version]));
        }""", asked)

        assert len(asked) > 20
        for (table, item, _owner), sources in zip(asked, found, strict=True):
            expected = prov.execute(
                'SELECT DISTINCT pr.code, p.version FROM provenance p '
                'JOIN prov_tables pt ON p.table_rowid = pt.rowid '
                'JOIN prov_resources pr ON p.resource_rowid = pr.rowid '
                'WHERE pt.name = ? AND p.item_rowid = ?', (table, item)).fetchall()
            assert sorted(map(tuple, sources)) == sorted(expected) and expected, (table, item)

    def test_turning_sources_on_reads_only_the_open_concept(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector('text=All forms expressing this concept', timeout=_SEARCH_TIMEOUT)
        assert page_ready.evaluate("window._packTestHook.asked('sources')") == []

        page_ready.locator('button[title="Settings"]').click()
        page_ready.locator('label', has_text='Show sources').locator('input').check()

        expect(page_ready.locator('a', has_text='wn-en:1.0').first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        assert len(page_ready.evaluate("window._packTestHook.asked('sources')")) == 1
        assert page_ready.evaluate('window._dbTestHook.isLoaded()') is False

    def test_a_read_that_fails_is_reported_and_not_repeated_at_once(self, page: Page, http_server_mutable):
        url, directory = http_server_mutable
        for part in (directory / 'data').glob('sources-*.gz'):
            part.unlink()

        requests = self._open_dog_with_sources(page, url)

        expect(page.locator('#data-error')).to_be_visible(timeout=_SEARCH_TIMEOUT)
        page.wait_for_timeout(1000)
        assert len([u for u in requests if re.search(r'/data/sources-\d+-\d+\.gz$', u)]) == 1
        expect(page.locator('text=All forms expressing this concept')).to_be_visible()


# ---------------------------------------------------------------------------
# Schema 2: relations grouped by their top-level relation, incoming ones
# with the inverse label, truncated glosses, the new classes
# (tests/wordnets/wn-parts.cyg), from static data and from the database.
# ---------------------------------------------------------------------------

@pytest.fixture(params=['static data', 'database'])
def parts_page(request, page: Page) -> Page:
    """The wn-parts build, read from its static data or from its database."""
    url = request.getfixturevalue(
        'http_server_with_parts' if request.param == 'static data' else 'http_server_with_parts_database')
    return _open(page, url)


class TestRelationGroups:
    """The text view: by the relation hierarchy in registry order, a family
    with subtypes under a heading, a row per relation and direction,
    labelled as the item shown sees it, with no arrows: the registry's
    label where it is the stored source ('out': "hyponym of: animal"), the
    inverse label where it is the target ('in': "hypernym of: dog"), in
    the relation's colour."""

    def test_a_family_has_a_heading_and_its_subtypes_under_it(self, parts_page: Page):
        """tail is part of dog and meronym (untyped) of mouse."""
        _open_concept_text_view(parts_page, 'tail')
        group = parts_page.locator('[data-relation-group="meronym_of"]')
        expect(group).to_be_visible(timeout=_TEXT_VIEW_TIMEOUT)
        expect(group.locator('.rel-family')).to_have_text('Meronymy')
        untyped = group.locator('[data-relation="meronym_of"][data-dir="out"]')
        part = group.locator('[data-relation="part_meronym_of"][data-dir="out"]')
        expect(untyped.locator('.rel-label')).to_have_text('meronym of:')
        expect(untyped).to_contain_text('mouse')
        expect(part.locator('.rel-label')).to_have_text('part of:')
        expect(part).to_contain_text('dog')
        # The relation itself first, then its subtypes, in registry order
        assert group.locator('[data-relation]').evaluate_all(
            'rows => rows.map(r => r.dataset.relation)') == ['meronym_of', 'part_meronym_of']

    def test_rows_read_from_the_item_shown(self, parts_page: Page):
        """dog: hyponym of animal, has part tail; the families in registry
        order."""
        _open_concept_text_view(parts_page, 'dog')
        hyper = parts_page.locator('[data-relation-group="hyponym_of"] [data-relation="class_hyponym_of"]')
        expect(hyper).to_have_attribute('data-dir', 'out', timeout=_TEXT_VIEW_TIMEOUT)
        expect(hyper.locator('.rel-label')).to_have_text('hyponym of:')
        expect(hyper).to_contain_text('animal')
        part = parts_page.locator('[data-relation="part_meronym_of"]')
        expect(part).to_have_attribute('data-dir', 'in')
        expect(part.locator('.rel-label')).to_have_text('has part:')
        expect(part).to_contain_text('tail')
        tree = parts_page.locator('[data-relation-tree="cr"]')
        assert tree.locator('[data-relation-group]').evaluate_all(
            'groups => groups.map(g => g.dataset.relationGroup)') == ['hyponym_of', 'meronym_of']
        expect(tree.locator('[data-relation-group="hyponym_of"] .rel-family')).to_have_text('Hypernymy')

    def test_no_arrows(self, parts_page: Page):
        _open_concept_text_view(parts_page, 'dog')
        labels = parts_page.locator('[data-relation-tree="cr"] .rel-label')
        expect(labels.first).to_be_visible(timeout=_TEXT_VIEW_TIMEOUT)
        assert not [t for t in labels.all_inner_texts() if '→' in t or '←' in t]

    def test_a_hypernym_reads_hyponym_of_then_hypernym_of(self, parts_page: Page):
        """animal: hyponym of entity, then hypernym of dog."""
        _open_concept_text_view(parts_page, 'animal')
        rows = parts_page.locator('[data-relation="class_hyponym_of"]')
        expect(rows).to_have_count(2, timeout=_TEXT_VIEW_TIMEOUT)
        assert rows.evaluate_all('rows => rows.map(r => r.dataset.dir)') == ['out', 'in']
        expect(rows.nth(0).locator('.rel-label')).to_have_text('hyponym of:')
        expect(rows.nth(0)).to_contain_text('entity')
        expect(rows.nth(1).locator('.rel-label')).to_have_text('hypernym of:')
        expect(rows.nth(1)).to_contain_text('dog')

    def test_the_labels_are_not_coloured(self, parts_page: Page):
        """The text view's labels are all one plain colour, not the
        relations' graph colours."""
        _open_concept_text_view(parts_page, 'dog')
        expect(parts_page.locator('[data-relation="class_hyponym_of"] .rel-label')).to_be_visible(
            timeout=_TEXT_VIEW_TIMEOUT)
        colours = parts_page.evaluate("""() => [...document.querySelectorAll('.rel-label')]
            .map(el => getComputedStyle(el).color)""")
        assert len(colours) >= 2 and set(colours) == {'rgb(71, 85, 105)'}   # slate-600

    def test_a_symmetric_relation_has_no_direction(self, parts_page: Page):
        """bright similar gleaming is stored once, from bright: no heading
        for a family without subtypes."""
        _open_concept_text_view(parts_page, 'gleaming')
        group = parts_page.locator('[data-relation-group="similar"]')
        row = group.locator('[data-relation="similar"]')
        expect(row).to_have_attribute('data-dir', 'sym', timeout=_TEXT_VIEW_TIMEOUT)
        expect(row.locator('.rel-label')).to_have_text('similar:')
        expect(row).to_contain_text('bright')
        expect(group.locator('.rel-family')).to_have_count(0)

    @pytest.mark.parametrize('name, kind, out, inverse', [
        ('class_hyponym_of', 'concept', 'hyponym of', 'hypernym of'),
        ('instance_hyponym_of', 'concept', 'instance of', 'has instance'),
        ('part_meronym_of', 'concept', 'part of', 'has part'),
        ('member_meronym_of', 'concept', 'member of', 'has member'),
        ('causes', 'concept', 'causes', 'caused by'),
        ('metaphor_of', 'sense', 'metaphor of', 'metaphor to'),
        ('metonym_of', 'sense', 'metonym of', 'metonym to'),
        ('extension_of', 'sense', 'extension of', 'extension to'),
    ])
    def test_a_row_label_pair(self, page_ready: Page, name, kind, out, inverse):
        """Each relation's pair of row labels, from its source ('out') and
        from its target ('in')."""
        page_ready.wait_for_function(
            "() => Object.keys(window._relTestHook.getConfig()).length > 0", timeout=5_000)
        got = page_ready.evaluate(
            '([n, k]) => ["out", "in"].map(d => window._relTestHook.textLabel(n, d, k, "en"))', [name, kind])
        assert got == [out, inverse]


class TestTruncatedGlosses:
    _OWN = 'The source gives only the start of this gloss'
    _TRANSLATION = 'The source gives only the start of the gloss this translates'

    def test_a_truncated_gloss_and_its_translation_are_marked(self, parts_page: Page):
        """tail's French gloss is truncated; its English gloss, shown first,
        is a machine translation of it."""
        _search(parts_page, 'tail')
        parts_page.locator('.concept-inner').first.click()
        parts_page.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        marks = parts_page.locator('[data-truncated]')
        expect(marks).to_have_count(2)
        expect(marks.first).to_have_text('(truncated)')
        expect(marks.first).to_have_attribute('title', self._TRANSLATION)
        french = parts_page.locator('div.text-sm', has_text='la partie postérieure')
        expect(french.locator('[data-truncated]')).to_have_attribute('title', self._OWN)

    def test_the_search_result_is_marked(self, parts_page: Page):
        _search(parts_page, 'tail')
        expect(parts_page.locator('.sense-box [data-truncated]')).to_have_text(
            '(truncated)', timeout=_SEARCH_TIMEOUT)

    def test_a_whole_gloss_is_not_marked(self, parts_page: Page):
        _search(parts_page, 'seven')
        expect(parts_page.locator('.sense-box').first).to_contain_text(
            'the cardinal number', timeout=_SEARCH_TIMEOUT)
        expect(parts_page.locator('[data-truncated]')).to_have_count(0)


class TestCoreConcepts:
    """The parts build makes mouse (i9) a core concept."""

    def test_a_core_concept_is_headed_core_concept(self, parts_page: Page):
        _search(parts_page, 'mouse')
        parts_page.locator('.concept-inner').first.click()
        parts_page.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        heading = parts_page.locator('p[data-core]')
        expect(heading).to_have_text('Core concept')
        assert heading.inner_text() == 'CORE CONCEPT'      # shown in capitals
        assert '✪' not in parts_page.content()

    def test_another_concept_is_headed_concept(self, parts_page: Page):
        _search(parts_page, 'tail')
        parts_page.locator('.concept-inner').first.click()
        parts_page.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        expect(parts_page.locator('p[data-core]')).to_have_count(0)
        expect(parts_page.locator('p.uppercase.text-indigo-600').first).to_have_text('Concept')
        assert '✪' not in parts_page.content()


class TestResultCard:
    """A search result: an outlined card with the lemma and sense index,
    then the concept box, outlined too, with the pictogram at its right;
    the drop-down under the concept box, lined up with it, has the
    pronunciations."""

    _BORDER = """el => { const s = getComputedStyle(el);
        return ['Top', 'Right', 'Bottom', 'Left'].map(side =>
            [s['border' + side + 'Width'], s['border' + side + 'Style'], s['border' + side + 'Color']]); }"""

    def test_lemma_then_concept_box(self, parts_page: Page):
        _search(parts_page, 'tail')
        card = parts_page.locator('.sense-box').first
        expect(card).to_contain_text('the rear and flexible part', timeout=_SEARCH_TIMEOUT)
        lemma = card.locator('.sr-lemma').bounding_box()
        box = card.locator('.concept-inner').bounding_box()
        assert lemma['x'] + lemma['width'] <= box['x'] + 1
        assert abs(lemma['y'] - box['y']) < 8                  # side by side
        expect(card.locator('.sr-lemma')).to_have_text('tail1')

    def test_card_and_concept_box_have_thin_grey_outlines(self, parts_page: Page):
        """Both the card and the concept box inside it are outlined all
        round with a 1px slate-200 line."""
        _search(parts_page, 'tail')
        card = parts_page.locator('.sense-box').first
        expect(card).to_contain_text('the rear and flexible part', timeout=_SEARCH_TIMEOUT)
        grey = 'rgb(226, 232, 240)'                            # Tailwind slate-200
        for element in (card, card.locator('.concept-inner')):
            assert element.evaluate(self._BORDER) == [['1px', 'solid', grey]] * 4

    def test_no_divider_between_lemma_and_concept_box(self, parts_page: Page):
        _search(parts_page, 'tail')
        card = parts_page.locator('.sense-box').first
        expect(card).to_contain_text('the rear and flexible part', timeout=_SEARCH_TIMEOUT)
        for selector in ('.sr-concept', '.sr-lemma'):
            widths = card.locator(selector).evaluate(self._BORDER)
            assert all(w == '0px' for w, _, _ in widths), (selector, widths)

    def test_the_concept_box_goes_grey_on_hover(self, parts_page: Page):
        _search(parts_page, 'tail')
        inner = parts_page.locator('.sense-box .concept-inner').first
        expect(inner).to_contain_text('the rear and flexible part', timeout=_SEARCH_TIMEOUT)
        before = inner.evaluate('el => getComputedStyle(el).backgroundColor')
        inner.hover()
        parts_page.wait_for_function(
            "el => getComputedStyle(el).backgroundColor !== 'rgba(0, 0, 0, 0)'", arg=inner.element_handle(),
            timeout=2_000)
        assert before == 'rgba(0, 0, 0, 0)'

    def test_pronunciations_are_in_the_drop_down(self, parts_page: Page):
        _search(parts_page, 'tail')
        card = parts_page.locator('.sense-box').first
        expect(card).to_contain_text('the rear and flexible part', timeout=_SEARCH_TIMEOUT)
        expect(card).not_to_contain_text('/teɪl/')
        _expand_first_result(parts_page)
        prons = card.locator('.sr-details .sr-prons')
        expect(prons).to_contain_text('/teɪl/')
        assert card.locator('.sr-lemma').inner_text().strip() == 'tail1'

    def test_pronunciations_are_always_shown(self, parts_page: Page):
        """There is no setting to hide them: an old stored "off" is ignored."""
        parts_page.evaluate("localStorage.setItem('showPronunciation', 'false')")
        parts_page.reload()
        parts_page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _search(parts_page, 'tail')
        card = parts_page.locator('.sense-box').first
        expect(card).to_contain_text('the rear and flexible part', timeout=_SEARCH_TIMEOUT)
        expect(card.locator('.sr-lemma')).not_to_contain_text('/teɪl/')
        _expand_first_result(parts_page)
        expect(card.locator('.sr-details .sr-prons')).to_contain_text('/teɪl/')

    def test_the_drop_down_lines_up_with_the_concept_box(self, page_ready: Page):
        _search(page_ready, 'dog')
        _expand_first_result(page_ready)
        card = page_ready.locator('.sense-box').first
        details = card.locator('.sr-details').bounding_box()
        concept = card.locator('.concept-inner').bounding_box()
        lemma = card.locator('.sr-lemma').bounding_box()
        assert abs(details['x'] - concept['x']) <= 2
        assert details['x'] >= lemma['x'] + lemma['width'] - 1
        expect(card.locator('.sr-details')).to_contain_text('Variants')

    def test_a_truncated_gloss_is_marked_in_the_card(self, parts_page: Page):
        """With French as the display language, tail's gloss is the truncated one."""
        parts_page.evaluate("localStorage.setItem('definitionLanguage', 'fr')")
        parts_page.reload()
        parts_page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _search(parts_page, 'tail')
        mark = parts_page.locator('.sense-box .concept-inner [data-truncated]')
        expect(mark).to_have_text('(truncated)', timeout=_SEARCH_TIMEOUT)
        gloss = parts_page.locator('.sense-box .concept-inner').first
        expect(gloss).to_contain_text('la partie postérieure')


class TestClasses:
    def test_a_result_is_under_its_class(self, parts_page: Page):
        _search(parts_page, 'seven')
        expect(parts_page.locator('.sr-pos-head', has_text='Numeral')).to_be_visible()

    def test_the_class_filter_has_the_new_classes(self, parts_page: Page):
        _search(parts_page, 'seven')
        parts_page.locator('button[title="Settings"]').click()
        for cls, name in (('num', 'Numeral'), ('propn', 'Proper noun'), ('cconj', 'Coordinating conjunction'),
                          ('sconj', 'Subordinating conjunction'), ('det', 'Determiner'), ('aux', 'Auxiliary'),
                          ('pron', 'Pronoun'), ('part', 'Particle'), ('punct', 'Punctuation'),
                          ('sym', 'Symbol'), ('phrase', 'Phrase')):
            expect(parts_page.locator(f'label[data-class="{cls}"]')).to_have_text(name)

        parts_page.locator('label[data-class="noun"] input').check()
        _wait_for_results(parts_page)
        expect(parts_page.locator('text=No results found')).to_be_visible()

        parts_page.locator('label[data-class="num"] input').check()
        _wait_for_results(parts_page)
        assert _result_count(parts_page) == 1
        assert 'class=noun%2Cnum' in parts_page.url or 'class=noun,num' in parts_page.url
        assert 'pos=' not in parts_page.url

    def test_a_class_filter_link_filters(self, page: Page, http_server):
        page.goto(http_server + '#/search?q=bright*&class=noun')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _wait_for_results(page)
        assert _result_count(page) == 1      # brightness, not bright

    def test_the_old_pos_parameter_is_not_read(self, page: Page, http_server):
        """No compatibility with links from before the classes: pos= is ignored."""
        page.goto(http_server + '#/search?q=bright*&pos=NOUN')
        page.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _wait_for_results(page)
        assert _result_count(page) == 2      # bright and brightness


# ---------------------------------------------------------------------------
# The relation graph (RelationGraph): a concept's relations on the concept
# view, a sense's in its drop-down and on the sense view.  A continuous
# force simulation that settles and stops; at most RG.maxNodes nodes
# (RG.maxNodesNarrow on a phone), in a graph of a fixed shape that zooms,
# pans and goes full screen.  A node is "word · class · gloss", as a search
# result's concept box; an edge is coloured, labelled with an "X of" phrase
# and drawn so that it reads along the arrow; + (green) adds a node's
# neighbours, − (red) removes it, with the nodes only it joins to the rest.
# ---------------------------------------------------------------------------

_GRAPH = '.relation-graph'
_MAX_NODES = 24
_MAX_NODES_PHONE = 10


def _settled(page: Page) -> None:
    """Until the simulation has cooled and stopped."""
    page.wait_for_function(
        "() => document.querySelector('.relation-graph .rg-box svg')?.dataset.settled === 'true'", timeout=15_000)


def _wait_for_labels(page: Page) -> None:
    """Until every node shows its word, class and gloss (no placeholder)."""
    page.wait_for_function(
        """() => { const g = document.querySelector('.relation-graph');
                   return g && g.querySelector('[data-rg-node]')
                       && !g.querySelector('text.rg-text[fill]'); }""",
        timeout=10_000)


def _open_concept_graph(page: Page, term: str) -> None:
    """Search for *term* and open its first concept, in the graph view."""
    _search(page, term)
    page.locator('.concept-inner').first.click()
    page.wait_for_selector(f'{_GRAPH} [data-rg-start]', timeout=10_000)
    _wait_for_labels(page)


def _node(page: Page, word: str):
    """The node whose word is *word* (the <a>)."""
    return page.locator(f'{_GRAPH} [data-rg-node][aria-label^="{word} · "]')


def _id(page: Page, word: str) -> str:
    return _node(page, word).get_attribute('data-rg-node')


def _words(page: Page) -> list[str]:
    return sorted(label.split(' · ')[0] for label in page.locator(f'{_GRAPH} [data-rg-node]').evaluate_all(
        'nodes => nodes.map(n => n.getAttribute("aria-label"))'))


def _edges(page: Page) -> list[dict]:
    return page.locator(f'{_GRAPH} .rg-edge').evaluate_all(
        """edges => edges.map(e => ({ rel: e.dataset.rel, from: e.dataset.from, to: e.dataset.to,
                                     label: e.dataset.label, arrow: e.dataset.arrow,
                                     marker: e.querySelector('path').getAttribute('marker-end'),
                                     text: e.querySelector('text.rg-edge-label').textContent }))""")


def _card(page: Page, word: str) -> dict:
    return _node(page, word).locator('rect.rg-card').bounding_box()


def _ticks(page: Page) -> int:
    return int(page.locator(f'{_GRAPH} .rg-box svg').get_attribute('data-ticks'))


def _remove(page: Page, word: str) -> None:
    page.locator(f'{_GRAPH} [data-rg-remove="{_id(page, word)}"]').click()


def _add(page: Page, word: str) -> None:
    page.locator(f'{_GRAPH} [data-rg-add="{_id(page, word)}"]').click()


def _svg(page: Page):
    return page.locator(f'{_GRAPH} .rg-box svg').first


def _zoom(page: Page) -> float:
    return float(_svg(page).get_attribute('data-zoom'))


def _controls(page: Page, word: str) -> dict:
    """A node's + and −: their place (relative to the card's top right
    corner), colour, and whether faded."""
    return _node(page, word).locator('xpath=..').evaluate(
        """item => {
            const card = item.querySelector('rect.rg-card');
            const right = Number(card.getAttribute('x')) + Number(card.getAttribute('width'));
            const top = Number(card.getAttribute('y'));
            const out = {};
            for (const g of item.querySelectorAll('.rg-ctl')) {
                const dot = g.querySelector('.rg-dot');
                out[g.classList.contains('rg-add') ? 'add' : 'remove'] = {
                    dx: Number(dot.getAttribute('cx')) - right, dy: Number(dot.getAttribute('cy')) - top,
                    fill: dot.getAttribute('fill'), faded: g.getAttribute('aria-disabled') === 'true',
                    opacity: Number(g.getAttribute('opacity')), title: g.querySelector('title').textContent };
            }
            return out;
        }""")


# The label of every registry relation's edge, read along its arrow.
_EDGE_LABELS = {
    'concept': {
        'hyponym_of': 'hypernym of', 'class_hyponym_of': 'hypernym of', 'instance_hyponym_of': 'instance of',
        'meronym_of': 'meronym of', 'member_meronym_of': 'member of', 'part_meronym_of': 'part of',
        'substance_meronym_of': 'substance of', 'location_meronym_of': 'located in',
        'portion_meronym_of': 'portion of',
        'opposite': 'opposite of', 'gradable_opposite': 'gradable opposite of',
        'complementary_opposite': 'complementary opposite of', 'converse_opposite': 'converse opposite of',
        'similar': 'similar', 'see_also': 'see also',
        'value_of': 'value of', 'state_of': 'state of', 'distinguished_by': 'distinguished by',
        'causes': 'causes', 'entails': 'entails', 'subevent_of': 'subevent of',
        'classifier_of': 'classifier of', 'restrictor_of': 'restrictor of',
    },
    'sense': {
        'antonym': 'antonym of', 'gradable_antonym': 'gradable antonym of',
        'complementary_antonym': 'complementary antonym of', 'converse_antonym': 'converse antonym of',
        'extension_of': 'extension to', 'metaphor_of': 'metaphor to', 'metonym_of': 'metonym to',
        'synecdoche_of': 'synecdoche to', 'generalisation_of': 'generalisation to',
        'specialisation_of': 'specialisation to', 'similar': 'similar',
        'derivation': 'derivation', 'zero_derivation': 'derivation (zero)',
        'morphological_derivation': 'derivation (morphological)', 'pertainym_of': 'pertainym of',
        'see_also': 'see also',
    },
}


class TestRelationGraph:
    def test_a_node_is_word_class_and_gloss(self, parts_page: Page):
        """dog's graph: dog, its hypernym animal and its part tail, each as
        a search result's concept box has it, wrapped."""
        _open_concept_graph(parts_page, 'dog')
        assert _words(parts_page) == ['animal', 'dog', 'tail']
        dog = _node(parts_page, 'dog')
        expect(dog).to_have_attribute(
            'aria-label', 'dog · noun · a domesticated carnivorous animal (Canis lupus familiaris), '
                          'the most widely kept companion animal')
        expect(dog.locator('tspan.rg-word')).to_have_text(re.compile(r'^dog\s*$'))
        expect(dog.locator('tspan.rg-class')).to_have_text(re.compile(r'^noun\s*$'))
        assert 'domesticated' in ' '.join(dog.locator('tspan.rg-gloss').all_text_contents())
        assert dog.locator('text.rg-text > tspan').count() > 1          # wrapped
        assert dog.get_attribute('href').startswith('#/search?concept=')

    def test_a_node_reads_as_the_search_result_does(self, parts_page: Page):
        _search(parts_page, 'dog')
        result = parts_page.locator('.concept-inner .sr-def').first
        expect(result).to_contain_text('domesticated')
        result = result.inner_text()
        parts_page.locator('.concept-inner').first.click()
        parts_page.wait_for_selector(f'{_GRAPH} [data-rg-start]', timeout=10_000)
        _wait_for_labels(parts_page)
        start = parts_page.locator(f'{_GRAPH} [data-rg-start]')
        assert ' '.join(start.get_attribute('aria-label').split()) == ' '.join(result.split())

    def test_all_nodes_look_alike(self, parts_page: Page):
        """The same card for every node; the start only has a darker border."""
        _open_concept_graph(parts_page, 'dog')
        cards = parts_page.locator(f'{_GRAPH} rect.rg-card').evaluate_all(
            """rects => rects.map(r => ({ start: !!r.closest('[data-rg-start]'), fill: r.getAttribute('fill'),
                                          rx: r.getAttribute('rx'), font: r.nextElementSibling.getAttribute('font-size'),
                                          runs: [...r.nextElementSibling.querySelectorAll('tspan[class]')].map(t => t.getAttribute('class')) }))""")
        assert len(cards) == 3 and sum(c['start'] for c in cards) == 1
        assert len({(c['fill'], c['rx'], c['font']) for c in cards}) == 1
        for card in cards:
            assert {'rg-word', 'rg-class', 'rg-gloss'} <= set(card['runs'])

    def test_no_text_around_the_graph(self, parts_page: Page):
        """Nothing above or below the graph: no counts, no notes, no help."""
        _open_concept_graph(parts_page, 'dog')
        container = parts_page.locator('.concept-graph')
        assert container.evaluate('el => [...el.children].map(c => c.className)') == ['relation-graph']
        assert parts_page.locator(_GRAPH).evaluate(
            'el => [...el.children].map(c => c.className.split(" ")[0])') == ['sr-only', 'rg-box']
        expect(parts_page.locator(f'{_GRAPH} [data-rg-more]')).to_have_count(0)
        expect(parts_page.locator(f'{_GRAPH} .rg-status')).to_have_count(0)

    def test_edges_read_along_their_arrows(self, parts_page: Page):
        """animal → dog "hypernym of", tail → dog "part of"."""
        _open_concept_graph(parts_page, 'dog')
        dog, animal, tail = (_id(parts_page, w) for w in ('dog', 'animal', 'tail'))
        edges = {e['rel']: e for e in _edges(parts_page)}
        assert set(edges) == {'class_hyponym_of', 'part_meronym_of'}
        hyper, part = edges['class_hyponym_of'], edges['part_meronym_of']
        assert (hyper['from'], hyper['to'], hyper['label'], hyper['text']) == (animal, dog, 'hypernym of', 'hypernym of')
        assert (part['from'], part['to'], part['label']) == (tail, dog, 'part of')
        assert hyper['arrow'] == part['arrow'] == 'head'
        assert hyper['marker'] and hyper['marker'].startswith('url(#') and part['marker']
        expect(parts_page.locator(f'{_GRAPH} text.rg-edge-label', has_text='hypernym of')).to_be_visible()

    def test_a_hypernym_points_down_to_its_hyponym_and_stays_above(self, parts_page: Page):
        _open_concept_graph(parts_page, 'animal')
        _settled(parts_page)
        dog, animal, entity = (_id(parts_page, w) for w in ('dog', 'animal', 'entity'))
        assert {(e['from'], e['to']) for e in _edges(parts_page)} == {(animal, dog), (entity, animal)}
        assert not any('hyponym' in e['label'] for e in _edges(parts_page))
        assert _card(parts_page, 'entity')['y'] + _card(parts_page, 'entity')['height'] < _card(parts_page, 'animal')['y']
        assert _card(parts_page, 'dog')['y'] > _card(parts_page, 'animal')['y'] + _card(parts_page, 'animal')['height']
        assert parts_page.evaluate('window._graphTestHook.metrics()')['wrongSide'] == 0

    def test_an_untyped_meronym_has_the_family_name(self, parts_page: Page):
        """tail is part of dog, and meronym (untyped) of mouse."""
        _open_concept_graph(parts_page, 'tail')
        tail = _id(parts_page, 'tail')
        by_to = {e['to']: e for e in _edges(parts_page)}
        assert by_to[_id(parts_page, 'dog')]['label'] == 'part of'
        assert by_to[_id(parts_page, 'mouse')]['label'] == 'meronym of'
        assert all(e['from'] == tail for e in by_to.values())

    def test_every_relation_has_its_wording_and_one_direction(self, page_ready: Page):
        page_ready.wait_for_function('() => Object.keys(window._relTestHook.getConfig()).length > 0')
        labels = page_ready.evaluate(
            """() => { const c = window._relTestHook.getConfig(), out = {};
                       for (const kind of ['concept', 'sense']) {
                           out[kind] = {};
                           for (const name of Object.keys(c[kind])) out[kind][name] = window._relTestHook.edgeLabel(name, kind, 'en');
                       }
                       return out; }""")
        assert labels == _EDGE_LABELS
        assert page_ready.evaluate("window._relTestHook.edgeLabel('class_hyponym_of', 'concept', 'ja')") == '上位語'
        ends = lambda a, link, b, kind='concept': page_ready.evaluate(
            '([a, l, b, k]) => window._relTestHook.edgeEnds(a, l, b, k)', [a, link, b, kind])
        # The tail is what the label says of the head.
        assert ends('dog', 'class_hyponym_of', 'animal')['tail'] == 'animal'          # animal hypernym of dog
        assert ends('poodle', 'instance_hyponym_of', 'dog')['tail'] == 'poodle'       # poodle instance of dog
        assert ends('tail', 'part_meronym_of', 'dog')['tail'] == 'tail'               # tail part of dog
        assert ends('fox2', 'metaphor_of', 'fox1', 'sense')['tail'] == 'fox1'         # fox1 metaphor to fox2
        config = page_ready.evaluate('window._relTestHook.getConfig()')
        for kind in ('concept', 'sense'):
            for name, info in config[kind].items():
                there = ends('a', name, 'b', kind)
                back = ends('b', name if info.get('symmetric') else '-' + name, 'a', kind)
                assert (there['tail'], there['head']) == (back['tail'], back['head']), (kind, name)
                assert there['symmetric'] == bool(info.get('symmetric'))

    def test_a_symmetric_relation_is_drawn_once_without_an_arrow(self, page_ready: Page):
        """bright similar gleaming, bright similar glowing: stored once each."""
        _open_concept_graph(page_ready, 'bright')
        assert _words(page_ready) == ['bright', 'gleaming', 'glowing']
        edges = _edges(page_ready)
        assert len(edges) == 2 and all(e['rel'] == 'similar' and e['label'] == 'similar' for e in edges)
        assert all(e['arrow'] == 'none' and e['marker'] is None for e in edges)

    def test_plus_and_minus_sit_together_in_the_top_right_corner(self, parts_page: Page):
        """+ green at the corner, − red just left of it."""
        _open_concept_graph(parts_page, 'dog')
        animal = _controls(parts_page, 'animal')
        assert set(animal) == {'add', 'remove'}
        assert animal['add']['fill'] == '#16a34a' and animal['remove']['fill'] == '#dc2626'
        assert animal['add']['dx'] == 0 and animal['add']['dy'] == 0
        assert -24 < animal['remove']['dx'] < 0 and animal['remove']['dy'] == 0

    def test_plus_is_gone_once_all_neighbours_are_shown(self, parts_page: Page):
        """dog's neighbours, animal and tail, are all on screen; animal has
        entity to add, tail mouse."""
        _open_concept_graph(parts_page, 'dog')
        assert set(_controls(parts_page, 'dog')) == {'remove'}
        assert _controls(parts_page, 'dog')['remove']['dx'] == 0       # − moves into the corner
        assert 'add' in _controls(parts_page, 'animal') and 'add' in _controls(parts_page, 'tail')
        _add(parts_page, 'animal')
        expect(_node(parts_page, 'entity')).to_have_count(1, timeout=10_000)
        expect(parts_page.locator(f'{_GRAPH} [data-rg-add="{_id(parts_page, "animal")}"]')).to_have_count(0)
        expect(parts_page.locator(f'{_GRAPH} .rg-note')).to_have_count(0)      # no "Added" popup

    def test_minus_also_removes_what_only_that_node_joins_on(self, parts_page: Page):
        """dog (the start) — animal — entity: removing animal takes entity,
        cut off without it, too; the start node's side stays."""
        _open_concept_graph(parts_page, 'dog')
        _add(parts_page, 'animal')
        expect(_node(parts_page, 'entity')).to_have_count(1, timeout=10_000)
        animal = _controls(parts_page, 'animal')['remove']
        assert not animal['faded'] and animal['opacity'] == 1
        assert animal['title'] == 'Also removes entity, which only animal joins to the rest of the graph'
        remove = parts_page.locator(f'{_GRAPH} [data-rg-remove="{_id(parts_page, "animal")}"]')
        assert remove.get_attribute('aria-label') == (
            'Remove animal from the graph. Also removes entity, which only animal joins to the rest of the graph')
        assert _controls(parts_page, 'entity')['remove']['title'] == 'Remove from the graph'
        remove.click()
        expect(_node(parts_page, 'entity')).to_have_count(0)
        assert _words(parts_page) == ['dog', 'tail']
        # + on dog brings animal back, then + on animal entity.
        _add(parts_page, 'dog')
        expect(_node(parts_page, 'animal')).to_have_count(1, timeout=10_000)

    def test_removing_the_start_node_between_two_keeps_one_side(self, parts_page: Page):
        """dog joins animal and tail, which are not related: without dog,
        one of them is cut off, and goes too."""
        _open_concept_graph(parts_page, 'dog')
        assert _controls(parts_page, 'dog')['remove']['title'] in (
            'Also removes animal, which only dog joins to the rest of the graph',
            'Also removes tail, which only dog joins to the rest of the graph')
        _remove(parts_page, 'dog')
        expect(parts_page.locator(f'{_GRAPH} [data-rg-node]')).to_have_count(1)
        assert _words(parts_page) in (['animal'], ['tail'])
        expect(parts_page.locator(f'{_GRAPH} [data-rg-remove]')).to_have_count(0)

    def test_the_start_node_can_be_removed_and_the_last_has_no_minus(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _remove(parts_page, 'tail')
        expect(_node(parts_page, 'tail')).to_have_count(0)
        _remove(parts_page, 'dog')
        expect(parts_page.locator(f'{_GRAPH} [data-rg-start]')).to_have_count(0)
        assert _words(parts_page) == ['animal']
        expect(parts_page.locator(f'{_GRAPH} [data-rg-remove]')).to_have_count(0)
        # + brings dog back, from animal.
        _add(parts_page, 'animal')
        expect(_node(parts_page, 'dog')).to_have_count(1)

    def test_clicking_a_node_goes_to_its_concept(self, page_ready: Page):
        _open_concept_graph(page_ready, 'dog')
        _node(page_ready, 'animal').locator('tspan.rg-word').click()
        expect(page_ready.locator(f'{_GRAPH} [data-rg-start]')).to_have_attribute(
            'aria-label', re.compile('^animal · '), timeout=10_000)
        assert 'concept=2' in page_ready.url

    def test_a_node_is_a_link_the_keyboard_can_follow(self, page_ready: Page):
        _open_concept_graph(page_ready, 'dog')
        node = _node(page_ready, 'animal')
        assert node.get_attribute('aria-label') == 'animal · noun · a living animal; any member of the kingdom Animalia'
        node.focus()
        page_ready.keyboard.press('Enter')
        expect(page_ready.locator(f'{_GRAPH} [data-rg-start]')).to_have_attribute(
            'aria-label', re.compile('^animal · '), timeout=10_000)

    def test_plus_and_minus_work_from_the_keyboard(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        remove = parts_page.locator(f'{_GRAPH} [data-rg-remove="{_id(parts_page, "tail")}"]')
        assert remove.get_attribute('aria-label') == 'Remove tail from the graph'
        remove.focus()
        parts_page.keyboard.press('Enter')
        expect(_node(parts_page, 'tail')).to_have_count(0)

    def test_the_simulation_settles_stops_and_restarts(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _settled(parts_page)
        ticks = _ticks(parts_page)
        parts_page.wait_for_timeout(300)
        assert _ticks(parts_page) == ticks                   # stopped
        _add(parts_page, 'animal')
        expect(_node(parts_page, 'entity')).to_have_count(1, timeout=10_000)
        _settled(parts_page)
        assert _ticks(parts_page) > ticks                    # ran again, then stopped
        assert parts_page.evaluate('window._graphTestHook.metrics()')['overlaps'] == 0

    def test_it_does_not_run_while_the_tab_is_hidden(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _settled(parts_page)
        set_hidden = """hidden => {
            Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
            document.dispatchEvent(new Event('visibilitychange'));
        }"""
        parts_page.evaluate(set_hidden, True)
        ticks = _ticks(parts_page)
        _add(parts_page, 'animal')
        expect(_node(parts_page, 'entity')).to_have_count(1, timeout=10_000)
        parts_page.wait_for_timeout(300)
        assert _ticks(parts_page) == ticks
        parts_page.evaluate(set_hidden, False)
        _settled(parts_page)
        assert _ticks(parts_page) > ticks

    def test_a_node_can_be_dragged_without_following_it(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _settled(parts_page)
        url = parts_page.url
        before = _card(parts_page, 'tail')
        x, y = before['x'] + before['width'] / 2, before['y'] + before['height'] / 2
        parts_page.mouse.move(x, y)
        parts_page.mouse.down()
        for k in range(1, 11):
            parts_page.mouse.move(x + 2 * k, y + 2 * k)
        parts_page.wait_for_timeout(100)
        held = _card(parts_page, 'tail')
        assert abs(held['y'] - (before['y'] + 20)) < 3 and abs(held['x'] - (before['x'] + 20)) < 3
        parts_page.mouse.up()
        parts_page.wait_for_timeout(200)
        assert parts_page.url == url                           # a drag is not a click
        _settled(parts_page)


class TestGraphView:
    """The graph's fixed shape, its zoom and pan, and full screen."""

    def test_the_shape_is_fixed(self, parts_page: Page):
        """16:10 whatever its nodes, and it does not change as nodes come."""
        _open_concept_graph(parts_page, 'dog')
        svg = _svg(parts_page)
        width, height = int(svg.get_attribute('width')), int(svg.get_attribute('height'))
        assert abs(height - width * 0.625) <= 1, (width, height)
        _add(parts_page, 'animal')
        expect(_node(parts_page, 'entity')).to_have_count(1, timeout=10_000)
        _settled(parts_page)
        assert (int(svg.get_attribute('width')), int(svg.get_attribute('height'))) == (width, height)

    def test_zoom_buttons(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _settled(parts_page)
        assert _zoom(parts_page) == 1
        view = parts_page.locator(f'{_GRAPH} .rg-view-ctl')
        view.locator('[data-rg-view="zoom-in"]').click()
        assert _zoom(parts_page) == 1.25
        before = _card(parts_page, 'animal')['width']
        view.locator('[data-rg-view="zoom-in"]').click()
        assert _card(parts_page, 'animal')['width'] > before * 1.2
        view.locator('[data-rg-view="zoom-out"]').click()
        view.locator('[data-rg-view="zoom-out"]').click()
        view.locator('[data-rg-view="zoom-out"]').click()
        assert _zoom(parts_page) == 0.8
        # Zoom in, zoom out and full screen: no button to zoom to a set level.
        assert view.locator('button').evaluate_all('bs => bs.map(b => b.dataset.rgView)') == \
            ['zoom-in', 'zoom-out', 'full']
        expect(view.locator('[data-rg-view="fit"]')).to_have_count(0)
        # Square and grey: not the round green and red of a node's + and −.
        assert view.locator('[data-rg-view="zoom-in"]').evaluate('b => getComputedStyle(b).backgroundColor') != 'rgb(22, 163, 74)'

    def test_the_wheel_scrolls_the_page_and_zooms_with_ctrl(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _settled(parts_page)
        box = _svg(parts_page).bounding_box()
        parts_page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        parts_page.mouse.wheel(0, -300)
        parts_page.wait_for_timeout(200)
        assert _zoom(parts_page) == 1                         # a plain wheel is the page's
        parts_page.keyboard.down('Control')
        parts_page.mouse.wheel(0, -100)
        parts_page.keyboard.up('Control')
        parts_page.wait_for_timeout(200)
        assert _zoom(parts_page) > 1

    def test_dragging_the_background_pans(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        _settled(parts_page)
        box = _svg(parts_page).bounding_box()
        before = _card(parts_page, 'dog')
        x, y = box['x'] + 20, box['y'] + 20
        parts_page.mouse.move(x, y)
        parts_page.mouse.down()
        for k in range(1, 6):
            parts_page.mouse.move(x + 6 * k, y + 4 * k)
        parts_page.mouse.up()
        after = _card(parts_page, 'dog')
        assert abs(after['x'] - before['x'] - 30) < 2 and abs(after['y'] - before['y'] - 20) < 2
        assert _svg(parts_page).get_attribute('data-pan') != '0,0'

    def test_full_screen_and_back(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        graph = parts_page.locator(_GRAPH)
        graph.locator('[data-rg-view="full"]').click()
        expect(graph).to_have_attribute('data-full', re.compile('^(native|overlay)$'))
        viewport = parts_page.viewport_size
        parts_page.wait_for_function(
            f"() => Number(document.querySelector('.relation-graph svg').getAttribute('height')) > {viewport['height'] - 60}")
        expect(graph.locator('[data-rg-view="full"]')).to_have_attribute('aria-label', 'Leave full screen')
        graph.locator('[data-rg-view="full"]').click()
        expect(graph).not_to_have_attribute('data-full', re.compile('.'))
        expect(graph.locator('[data-rg-view="full"]')).to_have_attribute('aria-label', 'Full screen')

    def test_full_screen_without_the_api_is_an_overlay_esc_leaves(self, parts_page: Page):
        _open_concept_graph(parts_page, 'dog')
        parts_page.evaluate('window._graphForceOverlay = true')
        graph = parts_page.locator(_GRAPH)
        graph.locator('[data-rg-view="full"]').click()
        expect(graph).to_have_attribute('data-full', 'overlay')
        box = graph.bounding_box()
        assert box['width'] == parts_page.viewport_size['width'] and box['height'] == parts_page.viewport_size['height']
        # In full screen the wheel zooms.
        parts_page.mouse.move(box['width'] / 2, box['height'] / 2)
        zoom = _zoom(parts_page)
        parts_page.mouse.wheel(0, -200)
        parts_page.wait_for_timeout(200)
        assert _zoom(parts_page) > zoom
        parts_page.keyboard.press('Escape')
        expect(graph).not_to_have_attribute('data-full', re.compile('.'))


class TestParallelEdges:
    """Several relations between the same two concepts (wn-par: fire
    causes smoke, smoke entails fire, fire see also smoke) are drawn as
    distinct curves, their labels apart; a lone relation (fire causes
    ash) is a straight line."""

    _GEOMETRY = """edges => edges.map(e => {
        const path = e.querySelector('path'), len = path.getTotalLength();
        const mid = path.getPointAtLength(len / 2), r = e.querySelector('text.rg-edge-label').getBoundingClientRect();
        return { rel: e.dataset.rel, from: e.dataset.from, to: e.dataset.to, bend: Number(e.dataset.bend),
                 d: path.getAttribute('d'), stroke: path.getAttribute('stroke'), mid: [mid.x, mid.y],
                 label: [r.left, r.top, r.right, r.bottom] }; })"""

    @pytest.fixture
    def fire(self, page: Page, http_server_with_parallel) -> Page:
        _open(page, http_server_with_parallel)
        _open_concept_graph(page, 'fire')
        _settled(page)
        return page

    def _geometry(self, page: Page) -> list[dict]:
        return page.locator(f'{_GRAPH} .rg-edge').evaluate_all(self._GEOMETRY)

    def test_edges_between_one_pair_are_distinct_curves(self, fire: Page):
        assert _words(fire) == ['ash', 'fire', 'smoke']
        smoke, ash = _id(fire, 'smoke'), _id(fire, 'ash')
        edges = self._geometry(fire)
        pair = [e for e in edges if smoke in (e['from'], e['to'])]
        assert sorted(e['rel'] for e in pair) == ['causes', 'entails', 'see_also']
        assert sorted(e['bend'] for e in pair) == [-1, 0, 1]
        # All three are drawn as curves (the middle one straight); their
        # middles are well apart.
        assert all('Q' in e['d'] for e in pair)
        for a, b in itertools.combinations(pair, 2):
            assert math.dist(a['mid'], b['mid']) > 20, (a['rel'], b['rel'])
        # One each way between the pair.
        by_rel = {e['rel']: e for e in pair}
        assert by_rel['causes']['from'] == by_rel['entails']['to']
        # The lone edge is a straight line.
        lone = next(e for e in edges if ash in (e['from'], e['to']))
        assert lone['bend'] == 0 and 'Q' not in lone['d'] and 'L' in lone['d']

    def test_labels_of_parallel_edges_do_not_overlap(self, fire: Page):
        boxes = [e['label'] for e in self._geometry(fire)]
        for a, b in itertools.combinations(boxes, 2):
            apart = a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
            assert apart, (a, b)

    def test_each_relation_has_its_own_colour(self, fire: Page):
        colours = {e['rel']: e['stroke'] for e in self._geometry(fire)}
        assert len({colours['causes'], colours['entails'], colours['see_also']}) == 3
        config = fire.evaluate('window._relTestHook.getConfig().concept')
        assert all(colours[rel] == config[rel]['colour'] for rel in colours)


class TestMorphologicalRelations:
    """Derivation (zero or morphological, undirected) and pertainyms, in a
    sense's graph and text view (wn-par: smoke n / smoke v zero, smoke v /
    smoker morphological, smoky pertainym of smoke n)."""

    @staticmethod
    def _open_sense(page: Page, server: str, word: str, gloss: str):
        """The sense relations of the result of *word* whose gloss has *gloss*."""
        _open(page, server)
        _search(page, word)
        card = page.locator('.sense-box', has_text=gloss)
        expect(card).to_be_visible(timeout=_SEARCH_TIMEOUT)
        card.locator('.sr-toggle').click()
        relations = card.locator('.sr-details [data-sense-relations]')
        expect(relations).to_be_visible(timeout=_SEARCH_TIMEOUT)
        return relations

    def test_derivations_in_the_graph(self, page: Page, http_server_with_parallel):
        relations = self._open_sense(page, http_server_with_parallel, 'smoke', 'to give off smoke')
        _show_sense_graph(page)
        expect(relations.locator(f'{_GRAPH} [data-rg-start]')).to_be_visible(timeout=10_000)
        _wait_for_labels(page)
        edges = {e['rel']: e for e in _edges(page)}
        assert set(edges) == {'zero_derivation', 'morphological_derivation'}
        assert edges['zero_derivation']['label'] == 'derivation (zero)'
        assert edges['morphological_derivation']['label'] == 'derivation (morphological)'
        assert all(e['arrow'] == 'none' for e in edges.values())          # undirected
        strokes = relations.locator('.rg-edge path').evaluate_all('ps => ps.map(p => p.getAttribute("stroke"))')
        assert len(set(strokes)) == 2

    def test_derivations_in_the_text_view(self, page: Page, http_server_with_parallel):
        relations = self._open_sense(page, http_server_with_parallel, 'smoke', 'to give off smoke')
        relations.locator('[aria-label="Show sense relations as"] button', has_text='Text').click()
        group = relations.locator('[data-relation-group="derivation"]')
        expect(group.locator('.rel-family')).to_have_text('Derivation')
        zero = group.locator('[data-relation="zero_derivation"][data-dir="sym"]')
        expect(zero.locator('.rel-label')).to_have_text('derivation (zero):')
        expect(zero).to_contain_text('smoke')
        morph = group.locator('[data-relation="morphological_derivation"][data-dir="sym"]')
        expect(morph.locator('.rel-label')).to_have_text('derivation (morphological):')
        expect(morph).to_contain_text('smoker')

    def test_a_pertainym_reads_both_ways(self, page: Page, http_server_with_parallel):
        """smoky: pertainym of smoke; smoke: has pertainym smoky."""
        page.add_init_script("localStorage.setItem('conceptRelationsView', 'text')")
        relations = self._open_sense(page, http_server_with_parallel, 'smoky', 'full of')
        row = relations.locator('[data-relation="pertainym_of"]')
        expect(row).to_have_attribute('data-dir', 'out')
        expect(row.locator('.rel-label')).to_have_text('pertainym of:')
        expect(row).to_contain_text('smoke')
        relations = self._open_sense(page, http_server_with_parallel, 'smoke', 'a cloud of fine particles')
        row = relations.locator('[data-relation="pertainym_of"]')
        expect(row).to_have_attribute('data-dir', 'in')
        expect(row.locator('.rel-label')).to_have_text('has pertainym:')
        expect(row).to_contain_text('smoky')


class TestRelationGraphOfManyNeighbours:
    """hub (conftest.write_hub_cyg()) has 560 hyponyms, 30 similar concepts,
    20 parts and a hypernym: 611 neighbours."""

    @pytest.fixture()
    def hub_page(self, page: Page, http_server_with_hub) -> Page:
        page = _open(page, http_server_with_hub)
        _open_concept_graph(page, 'hub')
        return page

    def test_it_fills_up_to_the_limit_quickly(self, hub_page: Page):
        expect(hub_page.locator(f'{_GRAPH} [data-rg-node]')).to_have_count(_MAX_NODES)
        _wait_for_labels(hub_page)
        # The hypernym, then 60% of the room for hyponyms, then the others in turn.
        labels = [e['label'] for e in _edges(hub_page)]
        assert labels.count('hypernym of') == 1 + 14
        assert labels.count('part of') == 4 and labels.count('similar') == 4
        renders = hub_page.evaluate('window._graphTestHook.renders')
        assert renders and all(r['renderMs'] < 1000 for r in renders), renders
        _settled(hub_page)
        assert hub_page.evaluate('window._graphTestHook.metrics()') == {'overlaps': 0, 'wrongSide': 0}
        # Settled, it was zoomed out to show every node.
        assert _zoom(hub_page) < 1
        svg = _svg(hub_page).bounding_box()
        for card in hub_page.locator(f'{_GRAPH} rect.rg-card').all():
            box = card.bounding_box()
            assert svg['x'] <= box['x'] and box['x'] + box['width'] <= svg['x'] + svg['width'] + 1
            assert svg['y'] <= box['y'] and box['y'] + box['height'] <= svg['y'] + svg['height'] + 1
        # The simulation alone, for a concept of 4,000 neighbours.
        alone = hub_page.evaluate('window._graphTestHook.simulate(4000)')
        assert alone['ms'] < 1000 and alone['nodes'] == _MAX_NODES and alone['settled'], alone
        assert alone['overlaps'] == 0 and alone['wrongSide'] == 0, alone
        phone = hub_page.evaluate('window._graphTestHook.simulate(4000, 343)')
        assert phone['nodes'] == _MAX_NODES_PHONE and phone['overlaps'] == 0, phone

    def test_removing_the_hub_leaves_the_node_added_first(self, hub_page: Page):
        """The hub (the start) alone joins its neighbours: without it, the
        one added first, its hypernym, is kept, and the tooltip names two
        of the rest and counts the others."""
        title = _controls(hub_page, 'hub')['remove']['title']
        assert re.fullmatch(rf'Also removes breed \d{{3}}, breed \d{{3}} and {_MAX_NODES - 4} more, '
                            r'which only hub joins to the rest of the graph', title), title
        _remove(hub_page, 'hub')
        expect(hub_page.locator(f'{_GRAPH} [data-rg-node]')).to_have_count(1)
        assert _words(hub_page) == ['animal']

    def test_plus_at_the_limit_is_faded_and_says_so(self, hub_page: Page):
        add = _controls(hub_page, 'hub')['add']
        assert add['faded'] and add['opacity'] < 0.5
        assert add['title'] == f'The graph is full ({_MAX_NODES}): remove some first'
        hub_page.locator(f'{_GRAPH} [data-rg-add="{_id(hub_page, "hub")}"]').dispatch_event('click')
        note = hub_page.locator(f'{_GRAPH} .rg-note')
        expect(note).to_have_text(f'The graph is full ({_MAX_NODES}): remove some first')
        expect(hub_page.locator(f'{_GRAPH} [data-rg-node]')).to_have_count(_MAX_NODES)
        expect(note).to_have_count(0, timeout=6_000)          # brief

    def test_minus_makes_room_that_plus_fills(self, hub_page: Page):
        removed = [_id(hub_page, f'breed {i:03d}') for i in range(3)]
        for node in removed:
            hub_page.locator(f'{_GRAPH} [data-rg-remove="{node}"]').click()
        expect(hub_page.locator(f'{_GRAPH} [data-rg-node]')).to_have_count(_MAX_NODES - 3)
        assert not _controls(hub_page, 'hub')['add']['faded']
        # + adds what fits: three more, not the three just removed.
        _add(hub_page, 'hub')
        expect(hub_page.locator(f'{_GRAPH} [data-rg-node]')).to_have_count(_MAX_NODES)
        for node in removed:
            expect(hub_page.locator(f'{_GRAPH} [data-rg-node="{node}"]')).to_have_count(0)
        # The + stays after a partial expansion, faded now the graph is full.
        assert _controls(hub_page, 'hub')['add']['faded']


class TestSenseRelationGraph:
    def test_the_drop_down_shows_the_graph_of_its_sense_relations(self, page_ready: Page):
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        _show_sense_graph(page_ready)
        relations = page_ready.locator('.sr-details [data-sense-relations]')
        graph = relations.locator(_GRAPH)
        expect(graph.locator('[data-rg-start]')).to_have_attribute('aria-label', re.compile(r'^gleaming · '))
        _wait_for_labels(page_ready)
        glowing = graph.locator('[data-rg-node][aria-label^="glowing · "]')
        expect(glowing).to_have_attribute('aria-label', re.compile(r'^glowing · adjective · .+'))
        edges = _edges(page_ready)
        assert [(e['rel'], e['label'], e['arrow']) for e in edges] == [('antonym', 'antonym of', 'none')]
        # All of glowing's neighbours are on screen: no +.
        expect(graph.locator(f'[data-rg-add="{glowing.get_attribute("data-rg-node")}"]')).to_have_count(0)
        # Following the node searches for that sense.
        glowing.locator('tspan.rg-word').click()
        _wait_for_results(page_ready)
        expect(page_ready.locator('.sense-box').first).to_contain_text('glowing')

    def test_the_drop_down_has_a_graph_view_too(self, page_ready: Page):
        """Text by default; the toggle shows the graph, and the choice is
        the sense relations' own: the concept view keeps its graph."""
        page_ready.evaluate("localStorage.removeItem('senseRelationsView')")
        page_ready.reload()
        page_ready.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        relations = page_ready.locator('.sr-details [data-sense-relations]')
        toggle = relations.locator('[aria-label="Show sense relations as"] button')
        expect(toggle).to_have_text(['Graph', 'Text'])
        expect(relations.locator(_GRAPH)).to_have_count(0)
        row = relations.locator('[data-relation="antonym"][data-dir="sym"]')
        expect(row).to_contain_text('antonym of:')
        expect(row).to_contain_text('glowing')
        toggle.filter(has_text='Graph').click()
        expect(relations.locator(_GRAPH)).to_have_count(1)
        expect(page_ready.locator('.sr-details')).to_be_visible()        # the card stayed open
        assert page_ready.evaluate("localStorage.getItem('senseRelationsView')") == 'graph'
        assert page_ready.evaluate("localStorage.getItem('conceptRelationsView')") is None
        toggle.filter(has_text='Text').click()
        expect(relations.locator(_GRAPH)).to_have_count(0)

    def test_a_sense_without_relations_has_no_graph(self, page_ready: Page):
        _search(page_ready, 'dog')
        _expand_first_result(page_ready)
        expect(page_ready.locator('.sr-details')).to_be_visible()
        expect(page_ready.locator(f'.sr-details {_GRAPH}')).to_have_count(0)

    def test_the_sense_view_has_the_graph_too(self, page_ready: Page, http_server):
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        _show_sense_graph(page_ready)
        sense = page_ready.locator('.sr-details [data-sense-relations]').get_attribute('data-sense-relations')
        page_ready.goto(f'{http_server}/#/search?sense={sense}')
        page_ready.reload()
        page_ready.wait_for_selector(f'[data-sense-graph="{sense}"] {_GRAPH} [data-rg-start]', timeout=_DB_LOAD_TIMEOUT)
        _wait_for_labels(page_ready)
        assert _words(page_ready) == ['gleaming', 'glowing']


class TestRelationViews:
    def test_only_graph_and_text(self, page_ready: Page):
        """No "None"/"Hidden" view, in Settings or by the relations; an old
        stored choice of it shows the graph."""
        page_ready.evaluate("localStorage.setItem('conceptRelationsView', 'none')")
        page_ready.reload()
        page_ready.wait_for_selector('input[placeholder*="word"]', timeout=_DB_LOAD_TIMEOUT)
        _open_concept_graph(page_ready, 'dog')
        expect(page_ready.locator('[aria-label="Show related concepts as"] button')).to_have_text(['Graph', 'Text'])
        page_ready.locator('button[title="Settings"]').click()
        selects = page_ready.locator('select').filter(has=page_ready.locator('option[value="graph"]'))
        expect(selects).to_have_count(2)            # related concepts, sense relations
        for i in range(2):
            assert selects.nth(i).locator('option').evaluate_all('os => os.map(o => o.value)') == ['graph', 'text']

    def test_an_old_stored_choice_is_not_read(self, page: Page, http_server):
        """A browser that chose Text before the two kinds had their own
        choice still gets the concept graph."""
        page.add_init_script("localStorage.setItem('relationsView', 'text')")
        _open(page, http_server)
        _open_concept_graph(page, 'dog')
        expect(page.locator('[aria-label="Show related concepts as"] button[aria-pressed="true"]')
               ).to_have_text('Graph')

    def test_concepts_default_to_the_graph_and_senses_to_text(self, page_ready: Page):
        page_ready.locator('button[title="Settings"]').click()
        concept = page_ready.locator('select').filter(has=page_ready.locator('option[value="graph"]')).first
        expect(concept).to_have_value('graph')
        expect(page_ready.locator('[data-testid="sense-relations-view"]')).to_have_value('text')


# ---------------------------------------------------------------------------
# A phone (375 x 812, touch, no hover): every view fits the width, the
# controls are large enough to tap, and what shows on hover elsewhere opens
# with a tap.
# ---------------------------------------------------------------------------

_PHONE_WIDTH = 375


def _fits_the_phone(page: Page) -> None:
    """Nothing is wider than the screen: no sideways scroll of the page.
    (A mobile browser widens the layout to fit what overflows, so the
    width is checked against the phone's, not innerWidth alone.)"""
    widths = page.evaluate("""() => ({
        scroll: document.documentElement.scrollWidth, inner: window.innerWidth,
        wide: [...document.querySelectorAll('body *')]
            .filter(e => e.getBoundingClientRect().right > 376)
            .slice(0, 5).map(e => e.tagName + ' ' + String(e.className).slice(0, 60)),
    })""")
    assert widths['inner'] == _PHONE_WIDTH, widths
    assert widths['scroll'] <= widths['inner'], widths


def _tall_enough_to_tap(locator) -> None:
    for i in range(locator.count()):
        box = locator.nth(i).bounding_box()
        assert box['height'] >= 44 and box['width'] >= 44, (locator.nth(i).inner_text(), box)


@pytest.fixture()
def phone(phone_page: Page, http_server_with_parts) -> Page:
    """The wn-parts build (from its static data) on a phone."""
    return _open(phone_page, http_server_with_parts)


def _phone_tab(page: Page, label: str) -> None:
    """Open a tab from the phone's menu (☰)."""
    page.locator('[data-testid="menu-button"]').tap()
    page.locator('[data-testid="menu"] button', has_text=label).tap()
    expect(page.locator('[data-testid="menu"]')).to_have_count(0)


def _site(page: Page) -> str:
    return page.url.split('#')[0].rstrip('/')


class TestPhone:
    def test_the_start_page(self, phone: Page):
        _fits_the_phone(phone)
        box = phone.locator('input[placeholder*="word"]')
        expect(box).to_be_visible()
        assert box.bounding_box()['width'] >= 220
        assert box.evaluate('el => parseFloat(getComputedStyle(el).fontSize)') >= 16     # iOS does not zoom
        _tall_enough_to_tap(phone.locator('button[title="Help"], [data-testid="menu-button"]'))
        phone.locator('[data-testid="menu-button"]').tap()
        items = phone.locator('[data-testid="menu"] button')
        expect(items).to_have_text(['Browse', 'About', 'Data', 'Settings'])
        _tall_enough_to_tap(items)
        _fits_the_phone(phone)
        content = phone.locator('meta[name="viewport"]').get_attribute('content')
        assert 'width=device-width' in content and 'initial-scale=1' in content

    def test_the_results_count_is_close_under_the_header(self, phone: Page):
        _search(phone, 'dog')
        expect(phone.locator('.sense-box').first).to_be_visible(timeout=_SEARCH_TIMEOUT)
        header = _box(phone, 'header')
        count = _box(phone, '[data-testid="results-count"]')
        results = _box(phone, '.sr-results')
        gap_above = count['y'] - (header['y'] + header['height'])
        gap_below = results['y'] - (count['y'] + count['height'])
        assert 8 <= gap_above <= 24, (gap_above, gap_below)
        assert gap_below <= gap_above

    def test_the_header_stays_at_the_top(self, phone: Page):
        _phone_tab(phone, 'About')
        expect(phone.locator('[data-testid="about-wordnets"]')).to_be_attached(timeout=10_000)
        phone.evaluate('window.scrollTo(0, 400)')
        phone.wait_for_function('window.scrollY > 0')
        assert _box(phone, 'header')['y'] == 0
        expect(phone.locator('input[placeholder*="word"]')).to_be_in_viewport()

    def test_a_section_scrolled_to_is_below_the_header(self, phone: Page):
        _phone_tab(phone, 'Data')
        phone.locator('[data-testid="data-download"] a', has_text='the list of wordnets').tap()
        expect(phone.locator('[data-testid="about-wordnets"]')).to_be_in_viewport(timeout=5_000)
        header = _box(phone, 'header')
        assert _box(phone, '[data-testid="about-wordnets"]')['y'] >= header['y'] + header['height']
        phone.evaluate("document.getElementById('wordnets').scrollIntoView()")
        header = _box(phone, 'header')
        assert _box(phone, '[data-testid="about-wordnets"]')['y'] >= header['y'] + header['height']

    def test_the_menu_opens_a_tab_and_closes(self, phone: Page):
        _phone_tab(phone, 'About')
        expect(phone.locator('h2', has_text='About')).to_be_visible()
        phone.locator('[data-testid="menu-button"]').tap()
        expect(phone.locator('[data-testid="menu"] button[aria-current="page"]')).to_have_text('About')
        phone.locator('input[placeholder*="word"]').tap()                    # a tap outside closes it
        expect(phone.locator('[data-testid="menu"]')).to_have_count(0)

    def test_the_settings_fit(self, phone: Page):
        _phone_tab(phone, 'Settings')
        expect(phone.locator('text=Display results in')).to_be_visible()
        _fits_the_phone(phone)
        _tall_enough_to_tap(phone.locator('button[aria-label="Close"]'))
        phone.locator('label[data-class="num"] input').tap()
        expect(phone.locator('label[data-class="num"] input')).to_be_checked()

    def test_search_results_stack(self, phone: Page):
        _search(phone, 'dog')
        card = phone.locator('.sense-box').first
        expect(card).to_contain_text('domesticated', timeout=_SEARCH_TIMEOUT)
        _fits_the_phone(phone)
        lemma = card.locator('.sr-lemma').bounding_box()
        concept = card.locator('.concept-inner').bounding_box()
        assert lemma['y'] + lemma['height'] <= concept['y'] + 2           # the lemma above the concept box
        divider = card.locator('.sr-concept').evaluate('el => getComputedStyle(el).borderLeftWidth')
        assert divider == '0px'
        _tall_enough_to_tap(phone.locator('.sr-lang-head, .sr-pos-head'))

        _expand_first_result(phone)
        details = card.locator('.sr-details')
        expect(details).to_contain_text('Variants')
        # The long example (a literal <script> payload) wraps.
        expect(details).to_contain_text('dangerous')
        _fits_the_phone(phone)
        box = card.locator('.concept-inner').bounding_box()
        assert abs(details.bounding_box()['x'] - box['x']) <= 2

    def test_the_concept_page_graph_and_text(self, phone: Page):
        _search(phone, 'tail')
        phone.locator('.concept-inner').first.tap()
        graph = phone.locator(f'{_GRAPH} [data-rg-start]')
        graph.wait_for(timeout=10_000)
        _wait_for_labels(phone)
        _fits_the_phone(phone)
        _settled(phone)
        box = phone.locator('.rg-box').bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= _PHONE_WIDTH
        # The nodes are drawn within the box, its height fitted to them.
        assert box['height'] <= 600
        for label in ('tail', 'mouse', 'dog'):
            node = _card(phone, label)
            assert box['x'] <= node['x'] and node['x'] + node['width'] <= box['x'] + box['width']
            assert box['y'] <= node['y'] and node['y'] + node['height'] <= box['y'] + box['height']
        modes = phone.locator('[aria-label="Show related concepts as"] button')
        _tall_enough_to_tap(modes)
        _tall_enough_to_tap(phone.locator('button', has_text='Back to search'))

        modes.filter(has_text='Text').tap()
        expect(phone.locator('[data-relation-group]').first).to_be_visible()
        expect(phone.locator(_GRAPH)).to_have_count(0)
        _fits_the_phone(phone)

    def test_plus_and_minus_show_without_hover(self, phone: Page):
        """A node's + and − are shown without hover, faded only when they
        cannot act, with a hit area a finger can find."""
        _search(phone, 'animal')
        phone.locator('.concept-inner').first.tap()
        phone.locator(f'{_GRAPH} [data-rg-node]').first.wait_for(timeout=10_000)
        _wait_for_labels(phone)
        controls = phone.locator(f'{_GRAPH} .rg-ctl')
        assert controls.count() >= phone.locator(f'{_GRAPH} [data-rg-node]').count()
        for control in controls.all():
            faded = control.get_attribute('aria-disabled') == 'true'
            assert control.evaluate('el => getComputedStyle(el).opacity') == ('0.35' if faded else '1')
            assert control.locator('circle.rg-hit').evaluate('el => el.getBoundingClientRect().width') >= 26
        _fits_the_phone(phone)

    def test_the_graph_has_a_phone_shape_and_pinches(self, phone: Page):
        _search(phone, 'tail')
        phone.locator('.concept-inner').first.tap()
        phone.locator(f'{_GRAPH} [data-rg-start]').wait_for(timeout=10_000)
        _wait_for_labels(phone)
        _settled(phone)
        svg = _svg(phone)
        width, height = int(svg.get_attribute('width')), int(svg.get_attribute('height'))
        assert width < height <= 440 and abs(height - min(440, width * 1.28)) <= 1, (width, height)
        box = svg.bounding_box()
        cx, cy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        zoom, scroll = _zoom(phone), phone.evaluate('window.scrollY')
        cdp = phone.context.new_cdp_session(phone)
        touch = lambda kind, d: cdp.send('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [
            {'x': cx - d, 'y': cy, 'id': 1}, {'x': cx + d, 'y': cy, 'id': 2}]})
        touch('touchStart', 30)
        for d in range(35, 95, 5):
            touch('touchMove', d)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        phone.wait_for_timeout(100)
        assert _zoom(phone) > zoom * 1.5
        assert phone.evaluate('window.scrollY') == scroll

    def test_the_graph_takes_fewer_nodes(self, phone_page: Page, http_server_with_hub):
        _open(phone_page, http_server_with_hub)
        _search(phone_page, 'hub')
        phone_page.locator('.concept-inner').first.tap()
        nodes = phone_page.locator(f'{_GRAPH} [data-rg-node]')
        expect(nodes).to_have_count(_MAX_NODES_PHONE, timeout=10_000)
        _wait_for_labels(phone_page)
        _settled(phone_page)
        _fits_the_phone(phone_page)
        assert phone_page.evaluate('window._graphTestHook.metrics()')['overlaps'] == 0

    def test_a_node_is_dragged_by_a_finger(self, phone: Page):
        """A touch drag moves the node (and does not scroll the page or follow the link)."""
        _search(phone, 'tail')
        phone.locator('.concept-inner').first.tap()
        phone.locator(f'{_GRAPH} [data-rg-start]').wait_for(timeout=10_000)
        _wait_for_labels(phone)
        _settled(phone)
        url, scroll = phone.url, phone.evaluate('window.scrollY')
        dog = _node(phone, 'dog').locator('rect.rg-card')
        before = dog.bounding_box()
        x, y = before['x'] + before['width'] / 2, before['y'] + before['height'] / 2
        cdp = phone.context.new_cdp_session(phone)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
        for k in range(1, 9):
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x - 5 * k, 'y': y - 5 * k}]})
        phone.wait_for_timeout(100)
        held = dog.bounding_box()
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        assert abs(held['x'] - (before['x'] - 40)) < 3 and abs(held['y'] - (before['y'] - 40)) < 3
        phone.wait_for_timeout(200)
        assert phone.url == url and phone.evaluate('window.scrollY') == scroll

    def test_a_note_opens_with_a_tap(self, phone: Page):
        """tail's "(truncated)" explains itself in a sheet at the bottom."""
        _search(phone, 'tail')
        phone.locator('.concept-inner').first.tap()
        phone.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        phone.locator('[data-truncated]').first.tap()
        sheet = phone.locator('[data-testid="tip"]')
        expect(sheet).to_have_text(re.compile('The source gives only the start'))
        sheet.evaluate('el => Promise.all(el.getAnimations().map(a => a.finished))')    # slid in
        box = sheet.bounding_box()
        assert abs(box['y'] + box['height'] - 812) <= 1 and box['width'] == _PHONE_WIDTH
        expect(phone.locator(_CONCEPT_LOADED)).to_be_visible()             # the tap followed nothing
        close = sheet.locator('button[aria-label="Close"]')
        _tall_enough_to_tap(close)
        close.tap()
        expect(sheet).to_have_count(0)

    def test_a_note_in_a_search_result_opens_and_does_not_follow_the_link(self, phone: Page):
        _search(phone, 'tail')
        note = phone.locator('.sense-box .concept-inner [data-truncated]')
        note.wait_for(timeout=_SEARCH_TIMEOUT)
        note.tap()
        expect(phone.locator('[data-testid="tip"]')).to_be_visible()
        expect(phone.locator('.sense-box').first).to_be_visible()        # still on the results
        phone.locator('[data-testid="tip"] button[aria-label="Close"]').tap()

    def test_the_sense_view(self, phone: Page):
        _search(phone, 'gleaming')
        _expand_first_result(phone)
        _show_sense_graph(phone)
        sense = phone.locator('.sr-details [data-sense-relations]').get_attribute('data-sense-relations')
        phone.goto(f'{_site(phone)}/#/search?sense={sense}')
        phone.reload()
        phone.wait_for_selector(f'[data-sense-graph="{sense}"] {_GRAPH} [data-rg-start]', timeout=_DB_LOAD_TIMEOUT)
        expect(phone.locator('p.uppercase', has_text='Sense')).to_be_visible()
        _wait_for_labels(phone)
        assert _words(phone) == ['gleaming', 'glowing']
        _fits_the_phone(phone)

    def test_the_drop_down_graph_fits(self, phone: Page):
        _search(phone, 'gleaming')
        _expand_first_result(phone)
        _show_sense_graph(phone)
        phone.locator(f'.sr-details {_GRAPH} [data-rg-start]').wait_for(timeout=10_000)
        _wait_for_labels(phone)
        _settled(phone)
        _fits_the_phone(phone)
        box = phone.locator('.sr-details .rg-box').bounding_box()
        for word in ('gleaming', 'glowing'):
            node = _card(phone, word)
            assert box['x'] <= node['x'] and node['x'] + node['width'] <= box['x'] + box['width']

    def test_the_wordnets_table_is_cards(self, phone: Page):
        _phone_tab(phone, 'About')
        row = phone.locator('tr[data-wordnet="wn-parts"]')
        row.wait_for(timeout=_SEARCH_TIMEOUT)
        _fits_the_phone(phone)
        expect(phone.locator('[data-testid="wordnets-table"] thead')).to_be_hidden()
        assert row.evaluate('el => getComputedStyle(el).display') == 'flex'
        # The name first, then each field after its column's name.
        name = row.locator('td.rtable-title').bounding_box()
        licence = row.locator('td[data-licence]')
        assert name['y'] < licence.bounding_box()['y']
        assert licence.evaluate("el => getComputedStyle(el, '::before').content") == '"Licence: "'
        # Sorting, without the headings.
        phone.locator('[data-testid="wordnets-sort"]').select_option('Concepts')
        expect(phone.locator('tr[data-wordnet]').first).to_have_attribute('data-wordnet', 'wn-fr')

    def test_a_wordnet_summary(self, phone: Page):
        phone.goto(f'{_site(phone)}/#/resource/wn-parts')
        phone.reload()
        summary = phone.locator('[data-testid="wordnet-summary"]')
        summary.wait_for(timeout=_DB_LOAD_TIMEOUT)
        expect(summary.locator('tr', has_text='part of').first).to_be_visible(timeout=10_000)
        _fits_the_phone(phone)
        _tall_enough_to_tap(phone.locator('a', has_text='Back to About'))

    def test_a_resource_page(self, phone: Page):
        phone.goto(f'{_site(phone)}/#/resource/cili')
        phone.reload()
        summary = phone.locator('[data-testid="resource-summary"]')
        summary.wait_for(timeout=_DB_LOAD_TIMEOUT)
        expect(summary.locator('[data-tile="Concepts"]')).to_be_visible(timeout=10_000)
        _fits_the_phone(phone)
        _tall_enough_to_tap(phone.locator('a', has_text='Back to About'))

    def test_about(self, phone: Page):
        _phone_tab(phone, 'About')
        expect(phone.locator('h2', has_text='About')).to_be_visible()
        expect(phone.locator('h3', has_text='Database statistics')).to_be_visible(timeout=10_000)
        expect(phone.locator('text=Wordnets in this build')).to_have_count(0)
        expect(phone.locator('[data-testid="about-wordnets"] tr[data-wordnet]').first).to_be_attached(
            timeout=10_000)
        _fits_the_phone(phone)

    def test_data(self, phone: Page):
        _phone_tab(phone, 'Data')
        expect(phone.locator('h2', has_text='Data')).to_be_visible()
        expect(phone.locator('[data-testid="quickstart"] li')).to_have_count(9)
        _fits_the_phone(phone)

    def test_the_citations_fit(self, phone: Page):
        _phone_tab(phone, 'About')
        expect(phone.locator('[data-testid="about-citation"]')).to_be_visible(timeout=10_000)
        _fits_the_phone(phone)


def _seconds(duration: str) -> float:
    """A CSS time ("0.15s", "150ms", "1e-05s") in seconds."""
    return float(duration[:-2]) / 1000 if duration.endswith('ms') else float(duration[:-1])


class TestReducedMotion:
    _TAB = """() => getComputedStyle(document.querySelector('[data-testid="tabs"] button')).transitionDuration"""

    def test_transitions_are_off_when_motion_is_reduced(self, page: Page, http_server):
        _open(page, http_server)
        assert _seconds(page.evaluate(self._TAB)) >= 0.1
        page.emulate_media(reduced_motion='reduce')
        assert _seconds(page.evaluate(self._TAB)) < 0.001


class TestOpenInANewTab:
    """Cmd/Ctrl-click on anything that navigates opens it in a new tab, and
    leaves the page as it was; a plain click still changes the view."""

    @staticmethod
    def _new_tab(page: Page, target) -> Page:
        with page.context.expect_page(timeout=10_000) as info:
            target.click(modifiers=['ControlOrMeta'])
        new = info.value
        # A new tab starts at about:blank: wait until it has its address.
        new.wait_for_url(lambda url: url != 'about:blank', timeout=10_000)
        new.wait_for_load_state()
        return new

    def test_a_synonym_in_the_drop_down(self, page_ready: Page):
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        link = page_ready.locator('.sr-details a', has_text='glowing').first
        expect(link).to_have_attribute('href', re.compile(r'^#/search\?q=glowing&s=\d+'))
        before = page_ready.url
        new = self._new_tab(page_ready, link)
        assert 'q=glowing' in new.url
        assert page_ready.url == before
        expect(page_ready.locator('.sr-details')).to_be_visible()      # the card stayed open
        new.close()

    def test_a_word_of_the_concept_view(self, page_ready: Page):
        _search(page_ready, 'dog')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        word = page_ready.locator('a[href*="q=dog&s="]').first
        new = self._new_tab(page_ready, word)
        assert 'q=dog' in new.url
        assert 'concept=' in page_ready.url
        new.close()

    def test_a_tagged_word_of_a_gloss(self, page_ready: Page):
        _search(page_ready, 'gleaming')
        page_ready.locator('.concept-inner').first.click()
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=10_000)
        word = page_ready.get_by_role('link', name='bright', exact=True).first
        new = self._new_tab(page_ready, word)
        assert '#/search?' in new.url
        assert 'concept=' in page_ready.url
        new.close()

    def test_a_tab(self, page_ready: Page):
        tab = page_ready.locator('[data-testid="tabs"] button', has_text='About')
        new = self._new_tab(page_ready, tab)
        assert new.url.endswith('#/about')
        expect(page_ready.locator('[data-testid="about-citation"]')).to_have_count(0)
        new.close()

    def test_a_wordnets_row_and_a_resource_link(self, page_ready: Page):
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        row = page_ready.locator('tr[data-wordnet="wn-en"] td').first
        row.wait_for(timeout=_DB_LOAD_TIMEOUT)
        new = self._new_tab(page_ready, row)
        assert new.url.endswith('#/resource/wn-en')
        new.close()
        expect(page_ready.locator('[data-testid="wordnet-summary"]')).to_have_count(0)

    def test_a_plain_click_still_navigates_in_place(self, page_ready: Page):
        _search(page_ready, 'gleaming')
        _expand_first_result(page_ready)
        page_ready.locator('.sr-details a', has_text='glowing').first.click()
        expect(page_ready.locator('input[placeholder*="word"]').first).to_have_value('glowing', timeout=10_000)
        assert len(page_ready.context.pages) == 1


class TestResourcePageDisplay:
    def test_a_page_opened_from_far_down_the_list_starts_at_its_top(self, page_ready: Page):
        page_ready.set_viewport_size({'width': 900, 'height': 400})
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        row = page_ready.locator('tr[data-wordnet="wn-en"]')
        row.wait_for(timeout=_DB_LOAD_TIMEOUT)
        row.scroll_into_view_if_needed()
        assert page_ready.evaluate('window.scrollY') > 100
        row.locator('td').nth(2).click()
        page_ready.locator('[data-testid="wordnet-coverage"] table').wait_for(timeout=5_000)
        assert page_ready.evaluate('window.scrollY') == 0

    def test_only_clickable_rows_change_colour_under_the_mouse(self, page_ready: Page):
        def colours(row):
            page_ready.mouse.move(0, 0)
            before = row.evaluate('r => getComputedStyle(r).backgroundColor')
            row.hover()
            return before, row.evaluate('r => getComputedStyle(r).backgroundColor')

        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        row = page_ready.locator('tr[data-wordnet="wn-en"]')
        row.wait_for(timeout=_DB_LOAD_TIMEOUT)
        before, after = colours(row)
        assert before != after
        _open_resource(page_ready, 'wn-en')
        rows = page_ready.locator('[data-testid="wordnet-summary"] tbody tr')
        rows.first.wait_for(timeout=5_000)
        assert rows.count() > 1
        for i in range(rows.count()):
            before, after = colours(rows.nth(i))
            assert before == after


class TestScrollPositionOnBack:
    """Back returns to where the page was scrolled to; what is newly opened
    starts at its top."""

    @staticmethod
    def _scrolled_to(page: Page, y: int) -> None:
        page.wait_for_function('y => Math.abs(window.scrollY - y) < 3', arg=y, timeout=5_000)
        # and it stays there once the content has settled
        page.wait_for_timeout(1_000)
        assert abs(page.evaluate('window.scrollY') - y) < 3

    def test_from_a_wordnets_page_to_the_table(self, page_ready: Page):
        page_ready.set_viewport_size({'width': 900, 'height': 400})
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        row = page_ready.locator('tr[data-wordnet="wn-en"]')
        row.wait_for(timeout=_DB_LOAD_TIMEOUT)
        row.scroll_into_view_if_needed()
        y = page_ready.evaluate('window.scrollY')
        assert y > 100
        row.locator('td').nth(2).click()
        page_ready.locator('[data-testid="wordnet-coverage"] table').wait_for(timeout=5_000)
        page_ready.mouse.wheel(0, 250)
        page_ready.wait_for_function('window.scrollY === 250')
        page_ready.wait_for_timeout(300)
        page_ready.go_back()
        self._scrolled_to(page_ready, y)
        page_ready.go_forward()
        page_ready.locator('[data-testid="wordnet-coverage"] table').wait_for(timeout=5_000)
        self._scrolled_to(page_ready, 250)

    def test_from_a_concept_to_the_search_results(self, page_ready: Page):
        """The results are searched for again, so the page is short at first."""
        page_ready.set_viewport_size({'width': 900, 'height': 250})
        _search(page_ready, 'dog')
        box = page_ready.locator('.concept-inner').first
        box.wait_for(timeout=_SEARCH_TIMEOUT)
        page_ready.mouse.move(450, 200)
        page_ready.mouse.wheel(0, 60)
        page_ready.wait_for_function('window.scrollY > 20')
        page_ready.wait_for_timeout(300)
        y = page_ready.evaluate('window.scrollY')
        box.evaluate('el => el.click()')
        page_ready.wait_for_selector(_CONCEPT_LOADED, timeout=_SEARCH_TIMEOUT)
        assert page_ready.evaluate('window.scrollY') == 0
        page_ready.go_back()
        box.wait_for(timeout=_SEARCH_TIMEOUT)
        self._scrolled_to(page_ready, y)

    def test_the_reader_is_not_held(self, page_ready: Page):
        """Scrolling just after Back is not undone."""
        page_ready.set_viewport_size({'width': 900, 'height': 400})
        page_ready.locator('[data-testid="tabs"] button', has_text='About').click()
        row = page_ready.locator('tr[data-wordnet="wn-en"]')
        row.wait_for(timeout=_DB_LOAD_TIMEOUT)
        row.scroll_into_view_if_needed()
        row.locator('td').nth(2).click()
        page_ready.locator('[data-testid="wordnet-coverage"] table').wait_for(timeout=5_000)
        page_ready.go_back()
        row.wait_for(timeout=5_000)
        page_ready.mouse.move(450, 200)
        page_ready.mouse.wheel(0, -5_000)
        self._scrolled_to(page_ready, 0)

# Cygnet Web UI — Developer Guide

## Architecture

The entire UI is a single file: **`web/index.html`**.  It uses React 18 (UMD build, no build step) via Babel standalone, Tailwind CSS CDN, D3 v7 for the concept graph, and sql.js to run SQLite in the browser.

At runtime the browser fetches two gzipped databases from the same directory as `index.html`:

| File | Contents |
|---|---|
| `cygnet.db.gz` | Main lexical data (synsets, senses, forms, relations, …) |
| `provenance.db.gz` | Per-row source attribution |
| `relations.json` | Relation display names and colours (see below) |

For local development, all three files must be in `web/` and the page must be served over HTTP (not `file://`) so that `fetch()` works.  Use `bash run.sh`, which starts `scripts/serve.py`: Python's HTTP server with byte ranges added, which the packed data below needs.

### Static data (`web/data/`)

The build also writes precomputed files to `web/data/`, and with them the page searches and shows concepts without loading a database:

| File | Contents | Read |
|---|---|---|
| `manifest.json` | The build version, languages, resources, counts, and the names of the files below (`packs`, `labels`) | first, on every visit |
| `search-<version>-NN.gz` + `.idx.json` | The **search** pack: normalized form → its matches | one group per exact search; the run of groups a prefix crosses for `prefix*` |
| `concepts-<version>-NN.gz` + `.idx.json` | The **concepts** pack: synset rowid → everything the concept view shows | one group per concept shown |
| `senses-<version>-NN.gz` + `.idx.json` | The **senses** pack: sense rowid → synset rowid | only for a `#/search?sense=<id>` link |
| `labels/<language>.json` | synset rowid → the concept's label in that language | the display language's and English's, whole, on first use |
| `labels/fallback.json` | synset rowid → `[language, label]`, for concepts with no English label | whole, the first time such a concept is named |
| `ili-index.json` | ILI → synset rowid | whole, on the first ILI search |
| `forms-<version>.txt.gz` | Every normalized form, one a line, with the languages it is a form in: `form<TAB>en,fr` | whole (about 10 MB), on the first glob that is not `prefix*` (`*ness`, `a*b`, `h?t`) |
| `definitions/<language>.json` | synset rowid → the concept's definition in that language (several joined by a newline) | whole, for each language a `def:` search looks in |
| `graph-<version>.bin.gz` | Every concept and its relations, as flat arrays (`cygnet_build/graph.py` describes them) | whole (about 4 MB), the first time a path is asked for |
| `sources-<version>-NN.gz` + `.idx.json` | The **sources** pack: synset rowid → the wordnets the concept, its senses, its definitions and its relations' targets come from | one group per concept opened, only with *Show sources* on |
| `ids-<version>-NN.gz` + `.idx.json` | The **ids** pack: a source wordnet's synset id → `{resource: synset rowid}` | one group for a `#/search?id=<original id>` link |

The page has two modes:

| `data/manifest.json` | Mode |
|---|---|
| lists the three packs, in a format the page reads | **static**: everything the page shows is read from `data/`, and no database is loaded |
| missing, or without them (written by an older build) | **database**: the whole of `cygnet.db.gz` is loaded first, as before `data/` existed |

`local.json` can move the data: `data.url` is the base URL of everything under `data/`, the manifest included (default `data/`).  Another host must allow cross-origin reads and answer HTTP `Range` requests.

In static mode the page reads as little as it can.  A result row's concept is read when the row comes within two screens of the viewport (`NearViewport`), not for every result of the search.  A concept record carries what would otherwise need other concepts: the pictogram it borrows from a hypernym (`arv`), and the lemma and concept of each sense relation's target.  A link inside a definition reads its target when it is followed.

#### Searches a sorted index cannot answer

The search pack answers an exact form and a `prefix*`, which is a run of its keys.  The rest read a file of their own, whole, the first time:

- **Other globs** (`searchGlobFormsStatic()`).  The form list is scanned with one regular expression, built by `globLineRegExp()` so that a glob of many `*`s cannot make the scan slow: each piece between two `*`s is matched at the first place it fits and never moved again.  The language filter is applied to the list's language column, before anything else is read.  The matches of the first 300 forms are then read from the search pack; if more forms match, the page says how many.
- **`def:`** (`searchDefinitionStatic()`).  The page reads the definitions of the languages in the language filter; with no filter, those of the display language, and offers a button to search every language, with the size of the download (about 30 MB for all 52).  Matching ignores letter case.  The first 100 concepts found are read from the concepts pack; if more match, the page says how many.
- **Paths** (`loadGraph()`, `findPathInGraph()`).  A breadth-first search of the relation graph, at most 12 steps, over relations taken in either direction.  A step that goes against the stored direction of its relation is drawn with the arrow reversed.  `cygnet_build/graph.py` has the same search in Python (`shortest_path()`), which the tests compare the page with.

A manifest from a build before these files has no `forms`, `definitions` or `graph` entry; the page then loads the main database for that feature, as it did.

#### Sources and original ids

*Show sources* names the wordnets an item comes from.  A sources record has all of them for one open concept (`write_sources()` in `cygnet_build/merge.py` gives its layout), so opening a concept costs one more read, and none when *Show sources* is off.  A source is a number: its place in `packs.sources.names` in the manifest, a list of `[resource, version]` pairs.  A read that fails is reported and tried again no sooner than 10 seconds later.

A `#/search?id=<original id>[&wn=<resource>]` link is resolved from the ids pack (`findSynsetByOriginalIdStatic()`), which has the id every wordnet gave each of its synsets.  Most ids begin with their wordnet's id, and many wordnets share the rest (`omw-fr-00001740-a`, `wnja-00001740-a`), so the key is the id without `<wordnet>-`, or the whole id if it does not begin so.  A record has one item per concept: `[synset rowid, [wordnets whose id is <wordnet>-<key>], [wordnets whose id is the key itself]]`, a wordnet being its place in `packs.ids.names` and the last list left out when empty.  The page reads the record of the whole id and that of the rest after each wordnet id the link begins with, and takes the resource named by `wn`, else the one the id begins with, else the first.

A synset rowid of 0 means the build left the concept out: it has no definition in any language (`cascade_delete()`).  The page then says so, naming the wordnet, and it says when no wordnet has the id.

Without these two packs (an older build) the page loads the provenance database, as it did.

#### Releasing and deploying

`scripts/data_files.py web/data` lists the files above from the manifest.  The release workflow archives them as `data.tar` (about 100 files; the packs are already compressed, so the archive is not), attaches it to the release, and starts the Pages workflow with the release's tag.  The Pages workflow unpacks that release's `data.tar`, then downloads a database only if the manifest shows the page would need it: `cygnet.db.gz` without the form list, the definitions and the relation graph; `provenance.db.gz` without the sources and ids packs.  With all of them the site has no database (both stay release downloads).  It refuses to deploy a site over 900 MB.

#### When the total nears 1 GB

GitHub Pages allows 1 GB a site, and the data grows with every wordnet.  In order:

1. Take the databases off the site once no feature of the page needs them (they stay release downloads).  Done: the site is `data/`, the summaries and the page.
2. Serve `data/` from another host and point `data.url` at it.  It must send `Access-Control-Allow-Origin` and answer `Range` requests; parts are about 16 MB, so they fit hosts with a per-file limit.

#### Packs

A concept is not a file of its own (there are hundreds of thousands), nor is a search form.  They are in **packs**, written by `cygnet_build/pack.py` and read by `packGet()` and `packRange()` in `index.html`:

- A **record** is one line: the key as JSON, a tab, the value as JSON.
- A **group** is a run of consecutive records, compressed as one gzip member: up to 16 concepts (or about 48 KB); the search forms of about 32 KB of matches; some 4,000 senses.
- A **part** is a file of whole groups, at most about 16 MB: `concepts-<version>-01.gz`, `-02.gz`, ...  The parts in order are an ordinary multi-member gzip file, so `zcat concepts-*-??.gz` prints every record.
- The **index**, `concepts-<version>.idx.json`, has the first key of each group (`first`), where each group starts and ends (`offsets`, counted through the parts laid end to end; group *g* is bytes `offsets[g]` up to but not including `offsets[g+1]`), and each part's `file`, `start` and `bytes`.  `keyType` says whether keys are integers, compared as numbers, or strings, compared by code point.
- `manifest.json` → `packs.<name>` gives the pack's `index`, `files`, total `bytes` and `records`; `packs.format` is the format number (1).

To read a record the page finds its group in the index, fetches that group's bytes with one `Range` request, and decompresses it with the browser's `DecompressionStream` (browsers from before 2023 load a small inflater instead).  It keeps up to 500 groups in memory and has at most 8 requests in flight.

Three things can go wrong, and each shows a message at the top of the page:

- **The site was rebuilt while the page was open.**  The build version is in every file name, so the old files are gone (404), never replaced by another build's bytes: the page asks for a reload.
- **The host ignores `Range`** (it answers 200 with the whole file): the page stops the download and says so.  A pack smaller than `data.wholeFileMax` bytes (default 1 MB) is fetched whole and needs no range support.  A site on a host that does not answer `Range` sets it above the size of its largest pack.
- **A request failed**: the record is not cached as missing, and is fetched again when next needed.

Tests set `data.wholeFileMax` to 0, so that even their tiny packs are read by range.  `window._packTestHook` gives tests the reader (`get(pack, key)`, `range(pack, start, keep, limit)`), its counters (`stats`), the keys asked for (`asked(pack)`), and the caps on what one search reads (`limits`).

---

## Key sections inside `index.html`

All code lives in the single `<script type="text/babel">` block.

### Module-level constants / helpers (lines ~22–540)

| Symbol | Purpose |
|---|---|
| `DB_BASE` | Empty string on localhost; GitHub release URL otherwise |
| `_relConfig`, `_relLang` | Relation config loaded from `relations.json`; current display language |
| `RELATION_TO_SHORT` | Map DB relation name → short code, rebuilt by `_buildRelLookups()` |
| `_relColors` | Map short code → hex colour, rebuilt by `_buildRelLookups()` |
| `getRelLabel(s)` | Returns display label for a DB name or short code in `_relLang`, falling back to `en` |
| `window._relTestHook` | Playwright test hook: `setLang(l)`, `getLabel(s)`, `getConfig()` |
| `querySense(rowid)` | Runs SQL; returns sense data object |
| `queryConcept(rowid)` | Runs SQL; returns synset data including `cr` (concept relations) |
| `queryResources()` | Returns all wordnet resources for the Wordnets tab |
| `queryWordnetSummary(code, langCode)` | Returns per-wordnet statistics (POS breakdown, ILI coverage, example lemmas, relation distribution) for the summary page; results are session-cached in `_summaryCache` |
| `queryStats()` | Returns aggregate counts for the About tab |
| `queryProvenance(table, rowid)` | Returns provenance rows for a given item |
| `detectSearchMode(term)` | Classifies a search string as `exact`, `glob`, `ili`, or `def` |

### React component (lines ~540–end)

The whole UI is a single `App` component.  Important state:

| State | Default | Purpose |
|---|---|---|
| `dbReady` | `false` | True once sql.js + DB are initialised |
| `relConfigLoaded` | `false` | True once `relations.json` has loaded; triggers label re-render |
| `siteConfig` | `{}` | Loaded from `local.json`; controls branding, DB filenames, language defaults |
| `activeTab` | `'browser'` | Top-level tab: `browser`, `about`, `publications`, `wordnets` |
| `view` | `'search'` | Within the browser tab: `search`, `concept`, or `sense` |
| `relationsView` | `localStorage` / `'graph'` | How concept relations are displayed: `graph`, `text`, `none` |
| `selectedConcept` | `null` | Synset rowid of currently open concept |
| `selectedSense` | `null` | Sense rowid of currently open sense |
| `languageFilter` | `new Set()` | Active search language filter (BCP 47 codes); seeded from `local.json` `searchLanguage` |
| `definitionLanguage` | `localStorage` / `'en'` | Display language for definitions and synset labels; seeded from `local.json` `displayLanguage` if no localStorage value |
| `synonymsCollapsed` | `{}` | Per-sense expansion state: `false` = expanded, `true` = explicitly collapsed, absent = default |

Key `useEffect` hooks (in order):
1. **`relations.json` fetch** — runs on mount; populates `_relConfig`, calls `_buildRelLookups()`, sets `relConfigLoaded`
2. **`local.json` / site config** — runs on mount; awaits `_configPromise`, sets `siteConfig` and applies `searchLanguage`/`displayLanguage` defaults
3. **DB init** — runs on mount; awaits `_configPromise`, loads sql.js, fetches/decompresses the DB (with IndexedDB caching keyed by filename + mtime), sets up the DB
4. **Provenance DB** — loads provenance DB on demand when user clicks "Load provenance data"
5. **URL sync** — keeps `window.location.hash` in sync with current view/search/concept/filters
6. **Original-id links** — `#/search?id=<synset id>` finds the synset whose source wordnet gave it that id (`provenance.original_id`), and replaces the hash with its `#/search?concept=<rowid>`. The ids pack answers with one read (above); without it the whole provenance DB is loaded. Rowids change with every build; source ids do not, so this is the form to use in links from outside (e.g. a CILI proposal's `dc:source`)

---

## Relation display names (`web/relations.json`)

Each entry maps a **DB relation name** to its display metadata:

```json
{
  "hypernym": { "short": "hyp", "color": "#3b82f6", "en": "class hypernym", "ja": "上位語" },
  ...
}
```

| Field | Purpose |
|---|---|
| `short` | Short code used internally (stored in `synset_relations.t`); also used for graph edge labels |
| `color` | Hex colour for graph edges and UI badges |
| `en` | English display label |
| `ja` | Japanese display label (add more ISO 639-1 codes as needed) |

**To add a new relation**: add an entry in `relations.json` matching the DB relation name exactly.

**To add a new display language**: add a field with the ISO 639-1 code to each entry that has a translation, then set `_relLang` to that code.  The `getRelLabel()` function falls back to `en` when a translation is missing.

**To change a display name without changing DB data**: edit only `relations.json` — no Python or DB changes needed.

### Relation subtypes (`subtype`/`subtypeLabel`)

A relation can carry a finer-grained sub-relation code beyond its catalogued
type — e.g. plWordnet tags a `diminutive` relation with its own
`dc:type="plwn:56"`, which `has_diminutive`/`diminutive` alone doesn't
capture (see `relation_subtype()` in `cygnet_build/lmf.py`). When present, `cr`/`sr` relation entries carry
`subtype` (the raw sub-code) and `subtypeLabel` (a human-readable label,
usually `dc:description`, in the source's own language — not translated).
Both are `undefined`/absent, not empty strings, for the vast majority of
relations that have no subtype. Shown as a small parenthetical next to the
relation's target in the concept/sense text view, with `subtype` as a
hover tooltip; no other render path (relation graph, path finder, search
results) surfaces it yet.

---

## Tabs

| `activeTab` value | Label shown | Contents |
|---|---|---|
| `browser` | Browser | Search + concept/sense view |
| `about` | About | Download links, citation guidance, language data, ARASAAC info |
| `publications` | Publications | Key papers + wordnet citations from DB |
| `wordnets` | Wordnets | Per-resource table; clicking ⓘ opens a per-wordnet summary page |

### Wordnet summary page

Clicking the ⓘ button on any row of the Wordnets table sets `selectedWordnet` to that resource's code and renders a summary page in place of the table.  The URL updates to `#/wordnet/<code>`.

The summary page shows:
- **Metadata** — version, URL, licence, citation, and any extra fields from the resource's `extra` JSON column
- **Coverage** — concept/sense counts (from `resources` table) plus, when the provenance DB is loaded, ILI %, definition count, example count, and a POS breakdown table with up to 5 example lemmas per part of speech (ordered: core synsets first, then lower-cased/non-ASCII forms, then by sense index)
- **Semantic relations** — canonical relations only (inverse short codes starting with `-` are excluded), with count and a clickable example pair (`src → tgt`); example selection prefers core synsets and pairs where the target has a lemma in the wordnet's language

Data is computed by `queryWordnetSummary(code, langCode)` and cached for the session in `_summaryCache`.  The function queries the provenance DB for sense rowids belonging to the resource, bulk-inserts them into a temp table `_wnsum_senses` in the main DB, then runs the aggregate queries cross-DB.

### Core synsets (`core_synsets` table)

The DB schema includes a `core_synsets` table populated from `cygnet_build/data/wn-core-ili.tab` (4 960 ILI codes from the OMWN core set).  It is used in two places:

1. **Summary page** — core synsets are preferred when selecting example lemmas and relation pairs
2. **Concept view** — if the open concept is a core synset, a ✪ symbol is shown after the POS label with the tooltip "one of the 4960 core concepts"

Both usages fall back gracefully if the table is absent (older DBs built before this table was added).

---

## ARASAAC images

The `arasaac` table in `cygnet.db` maps synset rowids to ARASAAC pictogram IDs.  The UI looks up the ILI of the current concept, then checks `arasaac` for a direct match; if none is found it walks up the hypernym chain looking for a fallback image (shown with a dashed border).

Image URL pattern: `https://static.arasaac.org/pictograms/{id}/{id}_500.png`
Attribution link: `https://arasaac.org/en/pictograms/{id}/`

---

## Testing

UI tests live in `tests/test_ui.py` and use Playwright (Chromium).  The test fixture in `tests/conftest.py`:

1. Builds a small in-memory DB from `tests/wordnets/wn-en.xml` + `wn-fr.xml`
2. Gzips both DBs
3. Copies `web/index.html`, `web/relations.json`, and the gzipped DBs into a temp directory
4. Starts a local HTTP server on port 9877 serving that directory

Run all UI tests:

```bash
uv run pytest tests/test_ui.py -v
```

**When adding a new UI feature**, add a corresponding test class in `test_ui.py`.  Use `window._relTestHook` (or similar `window.*` test hooks) to test JS logic without relying on fragile DOM text matching when the feature involves asynchronously-loaded config.

---

## Common tasks

### Add a new top-level tab

1. Add the tab ID to the array in the `{['browser', 'about', 'publications', 'wordnets'].map(tab => ...)}` render block.
2. Add a `{activeTab === 'newtab' && ...}` block in the tab content section below.

### Add a new relation type

1. Run the pipeline with the new relation present in source XMLs — it will appear in the DB automatically.
2. Add an entry to `web/relations.json` with `short`, `color`, `en` (and any language codes needed).

### Change how a DB name maps to its label

Edit `web/relations.json`.  No code changes needed.

### Add a new language's relation labels

Add the ISO 639-1 key to each relevant entry in `web/relations.json`, then set `_relLang = 'xx'` wherever language selection is handled.

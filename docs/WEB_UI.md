# Cygnet Web UI — Developer Guide

## Architecture

The entire UI is a single file: **`web/index.html`**.  It uses React 18 (UMD build, no build step) via Babel standalone, Tailwind CSS CDN, and sql.js to run SQLite in the browser.  The relation graph is SVG drawn by React and laid out by a small hand-written force simulation (no D3).

At runtime the browser fetches two gzipped databases from the same directory as `index.html`:

| File | Contents |
|---|---|
| `cygnet.db.gz` | Main lexical data, schema 2 (`docs/SCHEMA.md`: concepts, lexemes, wordforms, senses, glosses, relations, …) |
| `provenance.db.gz` | Per-row source attribution |
| `relations.json` | The relation registry as the page reads it: names, hierarchy, labels, colours (see below) |
| `publications.json` | The publications to cite, with their BibTeX, from `publications.bib` (*Publications*, below); optional |
| `python-docs.json` | The pages on the `cyg` library's main classes (*Python class pages*, below); optional |

For local development, all three files must be in `web/` and the page must be served over HTTP (not `file://`) so that `fetch()` works.  Use `bash run.sh`, which starts `scripts/serve.py`: Python's HTTP server with byte ranges added, which the packed data below is read with (`--no-range` turns them off, to try the page on a host without them).

### Static data (`web/data/`)

The build also writes precomputed files to `web/data/`, and with them the page searches and shows concepts without loading a database:

| File | Contents | Read |
|---|---|---|
| `manifest.json` | The web-data `format` (2), the build version, languages, resources, counts, and the names of the files below (`packs`, `labels`, `graph`, `forms`, `glosses`) | first, on every visit |
| `search-<version>-NN.gz` + `.idx.json` | The **search** pack: normalised form → its matches | one group per exact search; the run of groups a prefix crosses for `prefix*` |
| `concepts-<version>-NN.gz` + `.idx.json` | The **concepts** pack: concept rowid → everything the concept view shows | one group per concept shown |
| `senses-<version>-NN.gz` + `.idx.json` | The **senses** pack: sense rowid → concept rowid | only for a `#/search?sense=<id>` link |
| `labels/<language>.json` | concept rowid → the concept's label in that language | the display language's and English's, whole, on first use (also by the relation graph, for its nodes) |
| `labels/fallback.json` | concept rowid → `[language, label]`, for concepts with no English label | whole, the first time such a concept is named |
| `ili-index.json` | ILI → concept rowid | whole, on the first ILI search |
| `forms-<version>.txt.gz` | Every normalised form, one a line, with the languages it is a form in: `form<TAB>en,fr` | whole (about 10 MB), on the first glob that is not `prefix*` (`*ness`, `a*b`, `h?t`) |
| `glosses/<language>.json` | concept rowid → the concept's gloss in that language (several joined by a newline) | whole, for each language a `def:` search looks in |
| `graph-<version>.bin.gz` | Every concept and its relations, as flat arrays (`cygnet_build/graph.py` describes them) | whole (about 4 MB), the first time a path is asked for |
| `sources-<version>-NN.gz` + `.idx.json` | The **sources** pack: concept rowid → the wordnets the concept, its senses, its glosses and the other ends of its relations come from | one group per concept opened, only with *Show sources* on |
| `ids-<version>-NN.gz` + `.idx.json` | The **ids** pack: a source wordnet's synset id → `{resource: concept rowid}` | one group for a `#/search?id=<original id>` link |
| `../summaries/<resource>.json` | One resource's summary (below) | when its page is opened |

The page has two modes:

| `data/manifest.json` | Mode |
|---|---|
| has `format` 2 and lists the three packs | **static**: everything the page shows is read from `data/`, and no database is loaded |
| missing, or of format 2 without the packs | **database**: the whole of `cygnet.db.gz` is loaded first |
| of an older format (an older Cygnet made it) | nothing is read: the page says it cannot read this data ("This page cannot read this data"); there is no backwards compatibility, and the database beside such data is as old |
| of a later format than the page's | the page asks for a reload (it is out of date) and reads the database meanwhile |

In database mode a database whose `build_info.schema_version` is not 2 (or that has no `schema_version`, as schema 1 had not) is refused the same way, with a message naming its schema.

`local.json` can move the data: `data.url` is the base URL of everything under `data/`, the manifest included (default `data/`).  Another host must allow cross-origin reads and answer HTTP `Range` requests.

In static mode the page reads as little as it can.  A result row's concept is read when the row comes within two screens of the viewport (`NearViewport`), not for every result of the search.  A concept record carries what would otherwise need other concepts: the pictogram it borrows from a hypernym (`arv`), and the lemma and concept of the sense at the other end of each sense relation.  A link inside a gloss reads its target when it is followed.

#### Records (web-data format 2)

The writers are in `cygnet_build/merge.py` (`write_*`); their docstrings give every field.

- **Search row**: `{sid, c, lg, cl, ind, l, rk}`: sense, concept, language, the concept's class, sense index, lemma, rank of the matched form.
- **Concept**: `{class, ili, g, gr, gtf, ga, truncated, s, senses, cr, ci, ara, arv, core}`.  `g` is the gloss by language, `gr` its rowid (for *Show sources*), `gtf` the language a machine-translated gloss was translated from, `ga` the annotations of the English gloss, `truncated` (only when there is one) the languages whose gloss the source cut short.  `s` lists the senses by language and `senses` has them: `{id, l, v, p, lg, c, ind, ex, sr, si, class}`.
- **Relations** are stored once (docs/SCHEMA.md).  A record lists those its concept or sense is the source of as **outgoing** (`cr`, `sr`) and those it is the target of as **incoming** (`ci`, `si`), each `{type, to}`: `type` is the registry name (`class_hyponym_of`, `part_meronym_of`, …), `to` the item at the other end (plus `subtype`/`subtypeLabel`; a sense relation also `toForm` and `toConcept`).  A symmetric relation (`similar`, `antonym`, …) is outgoing at both ends.
- **Sources**: `{s, n, g, r, t}`: the concept's own sources, its senses', its glosses', the concepts at the other end of its relations, and the senses at the other end of its senses' relations.
- **Manifest**: `stats` has `concepts`, `lexemes`, `senses`, `glosses`, `languages`, `wordnets` (which leaves out `merge.NOT_WORDNETS`: `cili`, `glosstag` and `mtg`, the machine-translated glosses, one resource however many translation files there are; the page's `NOT_WORDNETS` is the same list, for database mode); a resource is `{code, version, label, language, url, citation, licence, licenceUrl, email, conceptCount, senseCount}`, and `publications` (keys of `publications.json`) where `wordnets.toml` gives any.  `version` is the source's own; `licence` is the licence's clean name ("CC BY 4.0", "WordNet Licence") and `licenceUrl` the address of its text, both from `cygnet_build/licences.py`.
- **Summary** (`summaries/<resource>.json`, one per row of `resources`): what the resource contributes, `glossCount` (the glosses its provenance is on), `provenance` (its provenance rows by table: `concepts`, `concept_ids`, `senses`, `glosses`, `examples`, `concept_relations`, `sense_relations`) and, where there are any, `glossesShown` (the glosses whose text is its own), `glossAnnotations` (their tagged words) and `translations` (those that are machine translations, by the language translated from); a wordnet's also has `classStats` (`class`, `count`, `iliCount`), `iliPct`, `glossCount`, `exampleCount`, `examples` (`class`, `form`, `concept`), `conceptRelations` and `senseRelations` (`type`, `count`, an example `source` and `target`, for senses `sourceForm` and `targetForm`; each relation counted once, in its stored direction), `directionSwaps`, `leftOut` (`concepts` of `ofConcepts`, `senses` of `ofSenses`, `relations`; `lowConfidence`; `examples` of `ofExamples`), `sourceUrl`, `publications` (as the manifest's), `lmfFile`.

Inside the page a relation is a **link** `{t, to, …}`: `t` is the registry name for an outgoing or symmetric relation and `-` + the name for an incoming one, so `-part_meronym_of` reads "has part".  The database mode builds the same links from `source_rowid`/`target_rowid` (`queryRelations()`).

#### Searches a sorted index cannot answer

The search pack answers an exact form and a `prefix*`, which is a run of its keys.  The rest read a file of their own, whole, the first time:

- **Other globs** (`searchGlobFormsStatic()`).  The form list is scanned with one regular expression, built by `globLineRegExp()` so that a glob of many `*`s cannot make the scan slow: each piece between two `*`s is matched at the first place it fits and never moved again.  The language filter is applied to the list's language column, before anything else is read.  The matches of the first 300 forms are then read from the search pack; if more forms match, the page says how many.
- **`def:`** (`searchGlossStatic()`).  The page reads the glosses of the languages in the language filter; with no filter, those of the display language, and offers a button to search every language, with the size of the download (about 30 MB for all 52).  Matching ignores letter case.  The first 100 concepts found are read from the concepts pack; if more match, the page says how many.
- **Paths** (`loadGraph()`, `findPathInGraph()`).  A breadth-first search of the relation graph, at most 12 steps, over relations taken in either direction.  A step that goes against the stored direction of its relation (marked `REVERSED` in the graph) is labelled with the relation's inverse label.  `cygnet_build/graph.py` has the same search in Python (`shortest_path()`), which the tests compare the page with.

A manifest without a `forms`, `glosses` or `graph` entry makes the page load the main database for that feature.

#### Sources and original ids

*Show sources* names the wordnets an item comes from.  A sources record has all of them for one open concept (`write_sources()` in `cygnet_build/merge.py` gives its layout), so opening a concept costs one more read, and none when *Show sources* is off.  A source is a number: its place in `packs.sources.names` in the manifest, a list of `[resource, version]` pairs.  A read that fails is reported and tried again no sooner than 10 seconds later.

A `#/search?id=<original id>[&wn=<resource>]` link is resolved from the ids pack (`findConceptByOriginalIdStatic()`), which has the id every wordnet gave each of its synsets.  Most ids begin with their wordnet's id, and many wordnets share the rest (`omw-fr-00001740-a`, `wnja-00001740-a`), so the key is the id without `<wordnet>-`, or the whole id if it does not begin so.  A record has one item per concept: `[concept rowid, [wordnets whose id is <wordnet>-<key>], [wordnets whose id is the key itself]]`, a wordnet being its place in `packs.ids.names` and the last list left out when empty.  The page reads the record of the whole id and that of the rest after each wordnet id the link begins with, and takes the resource named by `wn`, else the one the id begins with, else the first.

A concept rowid of 0 means the build left the concept out: it has no gloss in any language (`cascade_delete()`).  The page then says so, naming the wordnet, and it says when no wordnet has the id.

Without these two packs (an older build) the page loads the provenance database, as it did.

#### Releasing and deploying

`scripts/data_files.py web/data` lists the files above from the manifest.  The release workflow archives them as `data.tar` (about 100 files; the packs are already compressed, so the archive is not), attaches it to the release, and starts the Pages workflow with the release's tag.  The Pages workflow unpacks that release's `data.tar`, then downloads a database only if the manifest shows the page would need it: `cygnet.db.gz` without the form list, the glosses and the relation graph; `provenance.db.gz` without the sources and ids packs.  With all of them the site has no database (both stay release downloads).  It refuses to deploy a site over 900 MB.

#### When the total nears 1 GB

GitHub Pages allows 1 GB a site, and the data grows with every wordnet.  In order:

1. Take the databases off the site once no feature of the page needs them (they stay release downloads).  Done: the site is `data/`, the summaries and the page.
2. Serve `data/` from another host and point `data.url` at it.  It must send `Access-Control-Allow-Origin` and should answer `Range` requests; parts are at most about 4 MB, so they fit hosts with a per-file limit.

#### Packs

A concept is not a file of its own (there are hundreds of thousands), nor is a search form.  They are in **packs**, written by `cygnet_build/pack.py` and read by `packGet()` and `packRange()` in `index.html`:

- A **record** is one line: the key as JSON, a tab, the value as JSON.
- A **group** is a run of consecutive records, compressed as one gzip member: up to 16 concepts (or about 48 KB); the search forms of about 32 KB of matches; some 4,000 senses.
- A **part** is a file of whole groups, at most about 4 MB (`PackLayout.part_bytes`): `concepts-<version>-01.gz`, `-02.gz`, ...  The parts in order are an ordinary multi-member gzip file, so `zcat concepts-*-??.gz` prints every record.
- The **index**, `concepts-<version>.idx.json`, has the first key of each group (`first`), where each group starts and ends (`offsets`, counted through the parts laid end to end; group *g* is bytes `offsets[g]` up to but not including `offsets[g+1]`), and each part's `file`, `start` and `bytes`.  `keyType` says whether keys are integers, compared as numbers, or strings, compared by code point.
- `manifest.json` → `packs.<name>` gives the pack's `index`, `files`, total `bytes` and `records`; `packs.format` is the format number (1).

To read a record the page finds its group in the index, fetches that group's bytes with one `Range` request (`packSlice()`), and decompresses it with the browser's `DecompressionStream` (browsers from before 2023 load a small inflater instead).  It keeps up to 500 groups in memory and has at most 8 requests in flight.  A pack smaller than `data.wholeFileMax` bytes (default 1 MB) is fetched whole instead.

**A `200` to a `Range` request** (the whole file) is never shown to the user.  The host itself may answer ranges, while a browser cache hands back a whole stored copy, or a proxy on the visitor's network drops the header.  The page asks once more with `cache: 'no-store'`; if that is also a `200`, it keeps the part it was sent and takes the group from it, and from then on fetches parts whole (`wholePart()`; up to 16 kept, most recently used).  Parts are about 4 MB, so this costs little.  `scripts/serve.py --no-range` is such a host, and a UI test reads a site from it.

Two things can go wrong, and each shows a message at the top of the page:

- **The site was rebuilt while the page was open.**  The build version is in every file name, so the old files are gone (404), never replaced by another build's bytes: the page asks for a reload.
- **A request failed**: the record is not cached as missing, and is fetched again when next needed.

Tests set `data.wholeFileMax` to 0, so that even their tiny packs are read by range.  `window._packTestHook` gives tests the reader (`get(pack, key)`, `range(pack, start, keep, limit)`), its counters (`stats`: `rangeRequests`, `wholeFiles`, `groups`, and `rangeIgnored`, the range requests answered whole twice), the keys asked for (`asked(pack)`), and the caps on what one search reads (`limits`).

---

## Key sections inside `index.html`

All code lives in the single `<script type="text/babel">` block.

### Module-level constants / helpers (lines ~22–540)

| Symbol | Purpose |
|---|---|
| `DB_BASE` | Empty string on localhost; GitHub release URL otherwise |
| `_relConfig`, `_relLang` | `relations.json`; current display language |
| `getRelLabel(link, kind)` | A link's label: the relation's label, or its inverse label for `-name`, in `_relLang` where the registry has one |
| `relTop`, `relColour`, `relOrder` | A link's top-level relation, colour, and place in registry order |
| `groupRelations(links, kind)` | Links grouped for display: by top-level relation, then by link, in registry order |
| `window._relTestHook` | Playwright test hook: `setLang(l)`, `getLabel(link, kind)`, `getConfig()`, `group(links, kind)` |
| `CLASS_NAMES`, `className(cls)` | The classes, in the order the page lists them, and their names ("noun", "numeral", …) |
| `glossTruncation(concept, lang)` | The note for a truncated gloss, or a machine translation of one |
| `querySense(rowid)` | Runs SQL; returns sense data object |
| `queryConcept(rowid)` | Runs SQL; returns the concept record, with `cr` its relations as links (`queryRelations()`) |
| `queryResources()` | Returns every resource (wordnets and the others) for the About tab's wordnets and the resource pages, with the manifest's keys |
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
| `activeTab` | `'browser'` | Top-level tab: `browser`, `about`, `data`; a resource's page is the About tab with `selectedWordnet` set |
| `view` | `'search'` | Within the browser tab: `search`, `concept`, or `sense` |
| `relationsView` | `localStorage` / `'graph'` | How concept and sense relations are displayed: `graph` or `text` (an old stored `none` reads as `graph`) |
| `selectedConcept` | `null` | Concept rowid of currently open concept |
| `selectedSense` | `null` | Sense rowid of currently open sense |
| `languageFilter` | `new Set()` | Active search language filter (BCP 47 codes); seeded from `local.json` `searchLanguage` |
| `classFilter` | `new Set()` | Active class filter (`noun`, `verb`, …; the URL's `class=`) |
| `glossLanguage` | `localStorage` (`definitionLanguage`) / `'en'` | Display language for glosses, concept labels and relation labels; seeded from `local.json` `displayLanguage` if no localStorage value |
| `synonymsCollapsed` | `{}` | Per-sense expansion state: `false` = expanded, `true` = explicitly collapsed, absent = default |

Key `useEffect` hooks (in order):
1. **`relations.json` fetch** — runs on mount; populates `_relConfig` (a file of another format is ignored, and names are shown as they are), sets `relConfigLoaded`
2. **`local.json` / site config** — runs on mount; awaits `_configPromise`, sets `siteConfig` and applies `searchLanguage`/`displayLanguage` defaults
3. **DB init** — runs on mount; awaits `_configPromise`, loads sql.js, fetches/decompresses the DB (with IndexedDB caching keyed by filename + mtime), sets up the DB
4. **Provenance DB** — loads provenance DB on demand when user clicks "Load provenance data"
5. **URL sync** — keeps `window.location.hash` in sync with current view/search/concept/filters: `#/search?q=<term>` with `search_lang=<codes>`, `class=<classes>` (e.g. `class=noun,verb`: the class filter), `display_lang=<code>` and `s=<sense>`; `#/search?concept=<rowid>`, `#/search?sense=<rowid>`, `#/resource/<code>` (any resource's page, a wordnet's included), `#/about`, `#/data`, `#/python/<class>` (`concept`, `lexeme`, `sense`); the old `#/wordnets` and `#/publications` open About, scrolled to its wordnets or its citation
   A new page opens at its top; Back, Forward and a reload return to where the page was scrolled to (`scrollMemory`: each history entry keeps its position in `history.state.y`, and the page is held there while its content arrives, until the reader does something)
6. **Original-id links** — `#/search?id=<synset id>` finds the concept whose source wordnet gave its synset that id (`provenance.original_id`), and replaces the hash with its `#/search?concept=<rowid>`. The ids pack answers with one read (above); without it the whole provenance DB is loaded. Rowids change with every build; source ids do not, so this is the form to use in links from outside (e.g. a CILI proposal's `dc:source`)

---

## Relations (`web/relations.json`)

The relation registry, `cygnet_build/relations.toml`, is the one source of relation names, hierarchy, labels and colours.  The build writes it for the page (`write_web_relations()` in `cygnet_build/relations.py`, Step 5); the copy in `web/` is checked in, and a test keeps it equal to the registry.

```json
{
 "format": 1,
 "concept": {
  "meronym_of": {"parent": null, "top": "meronym_of", "symmetric": false,
                 "label": "meronym of", "inverse_label": "holonym of",
                 "category": "parts", "colour": "#69004b"},
  "part_meronym_of": {"parent": "meronym_of", "top": "meronym_of", ...,
                      "label": "part of", "inverse_label": "has part", ...},
  ...
 },
 "sense": {...}
}
```

| Field | Purpose |
|---|---|
| `parent` | The relation this one is a subtype of (`relation_types.parent_rowid`) |
| `top` | The relation without a parent it comes under: the page groups by it |
| `symmetric` | Stored once and read the same from both ends |
| `label`, `inverse_label` | How the relation reads from its source, and from its target: a pair that reads naturally from either end ("hyponym of" / "hypernym of", "part of" / "has part", "metaphor of" / "metaphor to"); one label both ways for a symmetric relation |
| `labels`, `inverse_labels` | The same in other languages, by code (`{"ja": "下位語"}`), where the registry has them |
| `category` | The group heading (the top-level relation's) |
| `colour` | Graph edges and the text view's labels.  Every relation has its own, clearly different from the others of its kind (the registry's comment says how far; `tests/test_relations_registry.py` checks it); a relation without one would take its nearest ancestor's |

Relations are shown as a graph or as text, one choice (`relationsView`, Settings, and a Graph/Text toggle by every list of relations: the concept view's, a sense's in its drop-down and on the sense view).  There is no "hidden" choice.

**Text** (`renderRelationTree()`) follows the relation hierarchy in registry order (`relations.toml`, the paper's relation table): a family (`top`) with subtypes has a heading (Hypernymy, Meronymy, Opposites, Antonyms, Extensions, Derivation) with its relations nested under it, the relation itself first and subtypes indented by depth; a family without subtypes is a row on its own.  A row is one relation read one way from the item shown (`data-relation`, `data-dir`), with no arrows, labelled (`textRelLabel()`) with the registry's `label` where the item is the stored source (`data-dir="out"`: "hyponym of: animal", "part of: dog", "metaphor of: …", "pertainym of: atom"), its `inverse_label` where it is the target (`in`: "hypernym of: dog", "has part: tail", "metaphor to: …", "has pertainym: atomic"), and the one label of a symmetric relation (`sym`: "similar: bright", "derivation (zero): fish").  Rows that read from the source come first.  The label is in the relation's colour, as its graph edges are; the tooltip spells it out ("this has part each of these").  A row shows 10 items, then "…N more".  The graph (below) orders a concept's neighbours by the same top-level relations and directions.

### The relation graph (`RelationGraph`)

One React component, defined outside `App`, draws a concept's relations (the concept view) and a sense's (in a search result's drop-down, and on the sense view: whenever the sense has sense relations).  It is mounted only when shown, keyed by the item it starts from, and memoised: an `App` render that does not change its start, links, language or `relations.json` does not touch it.  With *Text* chosen it is not mounted at all.  Nothing is written above or below it: no counts, no notes, no help.

- **Nodes** look like a search result's concept box: the word (a concept's label, a sense's lemma), a language badge when it is not in the display language, the class and the gloss, as "**dog** · *noun* · a domesticated …", wrapped (`wrapRuns()`) at 172 px (140 on a phone; narrower in a narrow box) to at most 4 lines (3 on a phone), the last cut with an ellipsis; the whole text is the node's `aria-label` and tooltip.  Every node is drawn the same way; the one the graph started from (`data-rg-start`) only has a darker border.  Each node's record is read once it is on screen (`loadConceptItem()`, `loadSenseItem()`: the class, the glosses and its links); until then it shows what it has, greyed.
- **Edges**: one for each relation between two nodes on screen, coloured by the relation (`colour`), and drawn one way only (`edgeEnds()`), so that its label reads along the arrow, "tail *label* head", whichever end it is seen from.  The label is the registry's: `label` where the edge is drawn as stored, `inverse_label` where it is drawn against it, so it is the label the text view gives the tail's row:

  | Relation | Label | Arrow |
  |---|---|---|
  | `hyponym_of`, `class_hyponym_of` | hypernym of | hypernym → hyponym (against the stored direction) |
  | `instance_hyponym_of` | instance of | instance → class (as stored) |
  | `meronym_of`, `part_`/`member_`/`substance_`/`location_`/`portion_meronym_of` | meronym of, part of, member of, substance of, located in, portion of | part → whole (as stored) |
  | `opposite`, `gradable_`/`complementary_`/`converse_opposite` | opposite of, gradable opposite of … | none (symmetric) |
  | `antonym`, `gradable_`/`complementary_`/`converse_antonym` (sense) | antonym of, gradable antonym of … | none (symmetric) |
  | `similar` (concept and sense), `see_also` | similar, see also | none (symmetric) |
  | `derivation`, `zero_derivation`, `morphological_derivation` (sense) | derivation, derivation (zero), derivation (morphological) | none (symmetric) |
  | `pertainym_of` (sense) | pertainym of | adjective or adverb → the word it pertains to (as stored) |
  | `value_of`, `state_of`, `distinguished_by`, `causes`, `entails`, `subevent_of`, `classifier_of`, `restrictor_of` | the registry's label | source → target (as stored) |
  | `extension_of`, `metaphor_of`, `metonym_of`, `synecdoche_of`, `generalisation_of`, `specialisation_of` (sense) | extension to, metaphor to, metonym to, synecdoche to, generalisation to, specialisation to | the extended sense's source → the extension (against the stored direction) |

  The sense extensions read the other way from the rest ("metaphor to", the inverse label), so they are drawn from the stored target to the stored source.  Instance hyponymy keeps its stored direction ("poodle instance of dog"), so its arrow points up while a class hypernym's points down.  A display language with registry labels takes its own: the `inverse_labels` where the edge is drawn against the stored direction (上位語), else `labels`.  `edgeLabel()` makes the labels and `isReversedRel()` says which relations are drawn reversed; `window._relTestHook` has both (and `textLabel()`, the text view's).  A label sits a third of the way along its edge from the end with fewer edges, or in the middle of a short edge.
- **Parallel edges**: several edges between the same two nodes (two relations, or one each way) are quadratic curves bowed apart (`edgeGeometry()`): `rebuild()` gives each of a pair's edges a `bend` from −(n−1)/2 to (n−1)/2 in registry order (`data-bend`), which bows it `bend` × `RG.bendGap` (30 px apart at the middle) to one side of the straight line, the sides taken from the pair in id order so that edges drawn either way part; its label moves along it by `bend` × 2 × `RG.labelStep` of its length, so labels are apart on a vertical edge as well as a level one.  A lone edge is a straight line.
- **Shape**: fixed, not fitted to the nodes: 16:10 (`RG.aspect`), 300 to 620 px high; on a phone (narrower than 600 px) taller than wide, width × 1.28 up to 440 px.  Nodes may lie outside it; when the simulation first settles, and when the graph's shape changes (full screen, a new width), the view zooms out to show them all (`fit()`, never past 100%), unless it was zoomed by hand.
- **Zoom and pan**: buttons in the bottom right corner (`.rg-view-ctl`, square and grey, unlike the round coloured + and −): zoom in, zoom out (×1.25, from 25% to 300%) and full screen.  There is no button to zoom to a set level; the view fits itself to the nodes as below.  The view is a transform on `g.rg-view`; the `<svg>` carries `data-zoom` and `data-pan`.  So that the page still scrolls past the graph: the wheel zooms only with Ctrl or ⌘ held (as a trackpad pinch sends it) or in full screen, else it scrolls the page; dragging the background with a mouse pans; a finger on the background scrolls the page, except in full screen, where it pans; two fingers anywhere on the graph pinch to zoom.
- **Full screen**: the Fullscreen API on the graph's box; where there is none (iOS Safari), a fixed overlay over the page (`.rg-overlay`; `window._graphForceOverlay` forces it for tests).  The graph fills the screen (`data-full` is `native` or `overlay`); Esc or the button leaves.  Following a node leaves full screen first.
- **Limit**: at most `RG.maxNodes` (24) nodes, `RG.maxNodesNarrow` (10) below 600 px: about as many as a reader can follow with their labels.  Cost is not the reason: simulating 24 nodes to rest takes about 20 ms.
- **Filling** (`neighbourOrder()`): the first view fills up to the limit with the start's neighbours: its hypernyms, then its hyponyms up to 60% of the room, then the other relations in turn (one of each, round and round), then the rest of the hyponyms.
- **+ and −**: together over each node's top right corner, + green (`#16a34a`) at the corner and − red (`#dc2626`) to its left (`.rg-ctl.rg-add`, `.rg-remove`; hit circle `.rg-hit` 26 px across under `(pointer: coarse)`).
  - + adds as many of the node's neighbours as fit, in the same order (once its record is read).  It is not drawn once all the node's neighbours are on screen.  When the graph is full it stays, faded (`.rg-faded`, `aria-disabled`), and pressing it says "The graph is full (24): remove some first".  A removed item is added again by a later + only after the others.
  - − removes the node, the start included.  It is not drawn on the last node.  It also removes the nodes that only it joins to the rest of the graph (`GraphSim.cutOff()`): the part with the start node stays (without the start node, the largest part).  Its tooltip names them: "Also removes entity, which only animal joins to the rest of the graph".
  - The messages show briefly in the graph's top left corner (`g.rg-note`) and go to a polite live region.  Nothing is said when + or − works.
- **Simulation** (`GraphSim.tick()`, after d3-force): links pull towards a length that grows with the cards (strength `RG.linkStrength` / √ of the busier end's degree), every pair repels (`RG.charge`, within `RG.chargeRange`), a hypernym is pushed at least `RG.levelGap` above its hyponym (as a force, and partly as a move; a node's pushes shared among its hyponyms) and a whole to the right of its part, with a pull to the middle; then overlapping cards are moved apart.  Nothing keeps nodes inside the graph.  No node is pinned.  Alpha decays from 1 to `RG.alphaMin` in about 200 ticks; the first 60 run before the first paint, the rest one a frame, and when it settles the loop stops.  +, −, a card's size changing and dragging restart it gently.  It does not run while the graph is out of view (`IntersectionObserver`) or the browser tab is hidden (`visibilitychange`).  Initial positions are fixed (hypernyms above, hyponyms below, wholes right, parts left, other relations on the diagonals), so a graph opens the same way every time.  Under `prefers-reduced-motion` it is run to the end at once.
- **Drawing**: React renders the nodes and edges when they come or go, or their text changes; while the simulation runs, positions go straight to the DOM once a frame.  The `<svg>` carries `data-settled` and `data-ticks`; an edge (`g.rg-edge`) carries `data-rel` (the stored name), `data-from` (tail), `data-to` (head), `data-label` and `data-arrow` (`head` or `none`).
- **Dragging** a node: with a mouse or a finger (pointer events).  A node follows the pointer once it has moved 4 px (less is a click), pinned while held and let go after; a drag never follows the node's link.  Because `touch-action` is not honoured on SVG elements, a non-passive `touchmove` listener stops the page from panning while a node is held.  A second finger lets the node go and pinches.
- **Navigation**: a node is an SVG `<a>` (focusable) that goes to its concept or sense; + and − are buttons that Enter and Space press.
- **Test hook**: `window._graphTestHook.renders` (each render's `renderMs`, `nodes`, `edges`), `current` (the latest graph's `GraphSim`), `metrics()` (its overlapping cards and hypernyms not above their hyponyms) and `simulate(n, width)` (the simulation alone, for n synthetic neighbours, to the end).

**To add a relation or change a label**: edit `cygnet_build/relations.toml` and regenerate `web/relations.json` (`uv run python -c "from cygnet_build.relations import write_web_relations; write_web_relations('web/relations.json')"`).

**To add a display language**: add `labels`/`inverse_labels` with its code to the registry entries that have a translation.  `getRelLabel()` falls back to the English label.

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
| `browser` | Browse | Search + concept/sense view |
| `about` | About | The intro, database statistics, **Citation** (`#citation`), **Contributing wordnets** (`#wordnets`: the table and the other resources), Source code, Cache; and the resource pages |
| `data` | Data | **Python** (the `cyg` library: a link to PyPI and a quickstart) and **Download** (the databases) |

There is no Wordnets or Publications tab: the wordnets are a card of About, and each resource's citation is on its page.

### Citation (About)

`local.json`'s `about.citation` (HTML), then each of `citations`, and `publications` as "See also".  An item of either is a key of `publications.json`; a citation may also be `{key, text, bibtex}` (`text` is HTML) and a publication an HTML string.  Each is its reference and, below a citation (not under "See also"), its BibTeX in a box (`CopyBox`, `[data-testid="bibtex"]`), whose Copy button copies it exactly, with `navigator.clipboard` (a text area and `execCommand('copy')` where there is no secure context).  The button says "Copied ✓" for two seconds (`data-copy-state`: `idle`, `copied`, `failed`) and tells a screen reader.  Cygnet's are Maudslay & Bond (2026), and Bond & Foster (2013) and Bond & Paik (2012) under "See also".

### Publications

`publications.bib` has every publication the site cites, under keys of the form `surnameYEARkeyword`.  `wordnets.toml` gives each source its keys (`publications`), and each resource that is not downloaded (CILI, GlossTag) its own in a `[[resource]]` table.  They reach the page in two ways:

- `web/publications.json`, written by `uv run python -m cygnet_build.publications` and committed: `publications` (`{key: {label, html, bibtex}}`) and `resources` (`{code: [keys]}`, those of the `[[resource]]` tables).  Run it after a change to `publications.bib`, `wordnets.toml` or `local.json`; it stops at a key that is malformed, unknown or not used, and `tests/test_publications.py` fails if the file is out of date.
- a wordnet's keys come from the build, which alone knows the lexicons each source holds: Step 1 puts them in `sources.json`, and Step 5 in the resource's record of the manifest and in its summary (`publications`).  So a change to a wordnet's keys shows after the next build.  The databases do not have them.

The machine-translated glosses (`mtg`) are Cygnet's own, so their page has no Citation.  `publicationsOf()` joins the two.  A resource with none, or a site without `publications.json`, shows the citation the source gives (reStructuredText, `rstToHtml()`).

### Data

With `local.json`'s `python` (`{package, url, docs}`), the **Python** card says the library is the easiest way to the data, links to PyPI (`url`, default `https://pypi.org/project/<package>/`) and gives the quickstart, `QUICKSTART` in `index.html`: install, open the database, look up a word, senses, glosses and words in other languages, relations, search, where the data comes from, releases (and the cache); each step's code in a `CopyBox`.  `tests/test_quickstart.py` runs every snippet, in order, against the `cyg` library's fixture database (with what would use the network or the user's cache stubbed out), so a change to the library's API that breaks one fails there; it also checks that the quickstart names everything the module exports besides its classes and errors (its functions and `SCHEMA_VERSION`), which has no page of its own.  It links to the *Python class pages* when there is a `python-docs.json`.  The **Download** card lists `databases` (below) and points to the About tab's wordnets for the original releases.

### Python class pages

`#/python/<class>` (`PythonClassPage`), one for each class `cyg` exports (`#/python/cygnet`, `#/python/concept`, …), in the Data tab: what the class is, how to get one, and every public property and method, in sections, with its signature, description and examples.  They are read from `python-docs.json`, which `uv run python -m cygnet_build.library_docs` writes from the docstrings of `lib/src/cyg/core.py`, with the sections, introductions and examples in `cygnet_build/library_docs.py`.  Run it after a change to those classes: a member no section names is an error, and `tests/test_library_docs.py` fails if the file is out of date, and runs the examples.  `--record <cygnet.db>` runs them on a database and keeps what they print, shown as comments.

### Wordnets table (About)

One row per wordnet (on a phone, one card: see *Phones and touch screens*) in `resources` (the manifest's, or the database's), in the About tab's **Contributing wordnets** card, after `about.languageData`.  The resources that are not wordnets (`NOT_WORDNETS`, as `merge.NOT_WORDNETS`: CILI, GlossTag, the machine-translated glosses `mtg`) are left out, and not counted as wordnets anywhere; they are listed under the table as **Other resources** (`[data-testid="other-resources"]`), each by name, linked to its page, with a line saying what it is (`RESOURCE_ROLES`) and its licence.  ARASAAC, whose pictograms the concepts show, is listed there too (`EXTERNAL_RESOURCES`), the same way; it is not in the build, so its page is made from what the page itself says of it.  A resource the build keeps nothing of is not in `resources` (`MergeBuilder.remove_empty_resources()`), so it is not listed.  Columns: language, name, concepts, senses, version (the source's own, as the `.cyg` file gives it; a `.🦢` from an older build's data is not shown), citation (*cite* opens it: what the resource page has, `CiteCell`), licence.  The licence is its name linked to its text (`resourceLicence()`); data from a build before the names gives some licences only as an address, and then the address's host is shown, never the whole address.  There is no pop-up: the row opens the summary page, and the wordnet's name links to its own website (in a new tab), or is plain text when it has none.

### Resource pages

Every resource in `resources` has a page: a row of the wordnets table, an item of Other resources, or a source link (*Show sources*: the `code:version` after a concept, sense or gloss) sets `selectedWordnet` to the resource's code and renders its page in the About tab, in place of its cards.  The URL updates to `#/resource/<code>` for every resource, wordnets included (`resourceHash()`); there is no other form.  "← Back to About" returns to the About tab, scrolled to the wordnets card (`scrollTarget`).

A **resource page** (`[data-testid="resource-summary"]`, for the resources that are not wordnets) shows:
- the name
- **Metadata** — ID, version, URL, licence (its name, linked to `licenceUrl`), email
- **Citation** (`[data-testid="resource-citation"]`) — its publications, each with its BibTeX in a box (*Publications*, above); without any, the citation the source gives, its reStructuredText (`` `title <url>`_ `` links, `*italic*`) rendered by `rstToHtml()`, which escapes the text
- **Contribution** — tiles for what it gives, those that are not zero: concepts (the resources row's, else its provenance's), senses, glosses (those its provenance is on), glosses shown (whose text is its own, when that is another number), tagged words, translated glosses (and the languages they are translated from), examples, relations, provenance records

A **wordnet page** (`[data-testid="wordnet-summary"]`) is a resource page with the wordnet's own parts instead of the Contribution card:
- **Downloads** — the original release, and the cleaned WN-LMF archive of a `--with-lmf` build
- **Coverage** — concept/sense counts (from the manifest's resources), ILI %, gloss count, example count (and tagged words or translated glosses if it has any), and a class table with up to 5 example lemmas per class (ordered: core concepts first, then lower-cased/non-ASCII forms, then by sense number)
- **Concept relations** and **Sense relations** — each relation type once, in its stored direction, labelled from `relations.json`, with count and a clickable example pair (`source → target`); example selection prefers core concepts and pairs where the target has a lemma in the wordnet's language
- **Not included** and **Direction corrections**, when there are any

The data is the resource's summary file (`summaries/<code>.json`, written by `write_resource_summaries()`), fetched when the page is opened and cached for the session in `_summaryCache`.

### Core concepts (`concepts.core`)

The `core` column of `concepts` is 1 for the concepts in `cygnet_build/data/wn-core-ili.tab` (4 960 ILI codes from the OMWN core set).  It is used in two places:

1. **Summary page** — core concepts are preferred when selecting example lemmas and relation pairs
2. **Concept view** — the heading above the gloss says "Core concept" (shown in capitals, CORE CONCEPT) instead of "Concept", with the tooltip "A widely-known concept: one of the 4,960 OMWN core concepts".  No symbol marks a core concept anywhere else

### Truncated glosses

A gloss the source gives only the start of (`glosses.truncated`) is followed by "(truncated)", with the tooltip "The source gives only the start of this gloss", on the concept view and in a search result's concept box.  A machine translation of such a gloss is marked too ("… the start of the gloss this translates").

### Header and footer

On a wide screen (Tailwind's `lg`, 1024 px, and up) the header is one row: the site's icon and title, the tabs, the search box with the Help button (ⓘ: a summary of the search syntax on hover, the full help on a click) inside it on the right, Settings, and the logo on the right.  Narrower, it wraps: the title and the logo, then the tabs, then the search box and Settings.  The display language is chosen in Settings ("Display results in"); the Settings button's dot shows that it, or another setting, is not the default.

The footer is `local.json`'s `footer`.  Cygnet's own is "An Open Multilingual Wordnet project", in italics, linked to the OMW site.

### Search results

Results are grouped by language, then by class.  A result card (`.sense-box`, outlined with a thin grey line) has two parts: the lemma with its sense index, then the concept box (`.concept-inner`: label, class, gloss, and the pictogram at its right, 32 px), outlined too, which is its own link to the concept view and goes grey on hover.  The pictogram (`img.sr-picto`, no background) is part of the concept box's link: clicking it opens the concept, as clicking the box does (it does not link to ARASAAC there; the concept view's does).  Clicking elsewhere on the card opens its drop-down (`.sr-details`), which sits under the concept box, lined up with it, and holds the pronunciations (always: there is no setting), variants, synonyms, examples and sense relations; pronunciations are never on the result line itself.  On a narrow screen the lemma is above the concept box.  The results are compact, with no setting for it: lemma and gloss in 15 px text on 22 px lines, the language heading 16 px, the class heading 14 px, 6 px between cards, cards and concept boxes with 4 px of padding above and below, and the pictogram 32 px, centred, reaching into the box's padding so that it does not make a one-line row taller.  An old stored `compactView` or `showPronunciation` is ignored.

### Phones and touch screens

Below Tailwind's `sm` breakpoint (640 px) the page is laid out for a phone; the rules are in the `<style>` block at the top of `index.html`.

- **Header**: not sticky; it wraps (below): the title and the logo, then the tabs on one line (scrolled sideways if they do not fit), then the search box, nearly the full width, beside Settings.
- **Sizes**: fields have 16 px text (iOS zooms into anything smaller).  Primary controls carry the class `tap`, which makes them at least 44 × 44 px on a phone (tabs, Help, Settings, the panels' Close, Back, the class headings of the results, Graph/Text, Find path); filter checkboxes get taller rows.
- **Long text**: `wrap-anywhere` (`overflow-wrap: anywhere`) on glosses, lemmas, examples, metadata and citations, so a long word breaks rather than widening the page.  Pictograms are smaller on the concept view (64 px); a result's are 32 px, as on a desktop.
- **Tables**: a table with class `rtable` becomes a list of cards: its head is hidden, the cell of class `rtable-title` comes first, and every other cell shows its `data-label` before its value.  The wordnets table and a wordnet page's tables do this; the wordnets table has a "Sort by" menu in place of its headings.
- **No hover** (`@media (hover: none)`): the relation graph's + and − look the same as with a mouse (they never wait for hover), and their invisible hit circle (`.rg-hit`) is 26 px across under `(pointer: coarse)`; the hover previews (Help's, the sources' list) are hidden, and concept links do not open the hover preview of a concept (a tap follows the link).
- **Notes** (`Tip`): "(truncated)", "(from …)", "Core concept", a relation's subtype and the "+N" of the sources explain themselves on hover (`title`) and with a click, a tap or Enter, which opens the explanation: a popover beside the note on a desktop, a sheet at the bottom of the screen on a phone or touch screen (`[data-testid="tip"]`).  Escape, a tap outside, scrolling or Close shuts it.  A note inside a link does not follow the link.
- **Motion**: under `prefers-reduced-motion: reduce` animations and transitions are cut to nothing.

---

## ARASAAC images

The `arasaac_id` column of `concepts` in `cygnet.db` gives a concept its ARASAAC pictogram ID.  A concept with none borrows the pictogram of a hypernym (a `hyponym_of` relation or one under it), else of a `similar` concept (`PICTOGRAM_VIA` in `cygnet_build/merge.py`; `arv` in the static data), shown in greyscale.  Pictograms have no box or background.  The concept view shows them beside the gloss, linked to ARASAAC; a search result at the right of its concept box, part of the box's link.  ARASAAC is credited, with its licence (CC BY-NC-SA 4.0), among the About tab's other resources (`EXTERNAL_RESOURCES`), not in a section of its own.

Image URL pattern: `https://static.arasaac.org/pictograms/{id}/{id}_500.png`
Attribution link: `https://arasaac.org/en/pictograms/{id}/`

---

## Testing

UI tests live in `tests/test_ui.py` and use Playwright (Chromium).  The test fixture in `tests/conftest.py`:

1. Builds a small DB from `tests/wordnets/wn-en.cyg` + `wn-fr.cyg` (and, for the schema-2 display tests, `wn-parts.cyg`: a part and an untyped meronym, a truncated gloss, a numeral, a pronunciation; that build makes mouse, i9, a core concept; and, for the relation graph's performance test, a synthetic `wn-hub.cyg` written by `write_hub_cyg()`: "hub" with 560 hyponyms, 30 similar concepts and 20 parts; and, for parallel edges and the morphological sense relations, `wn-par.cyg` written by `write_parallel_cyg()`: fire causes smoke, smoke entails fire, fire see also smoke, fire causes ash; smoke n / smoke v a zero derivation, smoke v / smoker a morphological one, smoky a pertainym of smoke)
2. Gzips both DBs
3. Copies `web/index.html`, `web/relations.json`, and the gzipped DBs into a temp directory
4. Starts a local HTTP server on port 9877 serving that directory

Run all UI tests:

```bash
uv run pytest tests/test_ui.py -v
```

`TestPhone` opens each main view in the `phone_page` fixture (`tests/conftest.py`: 375 × 812, `has_touch`, `is_mobile`) and checks that nothing is wider than the screen (a mobile browser widens its layout to fit, so `window.innerWidth` must still be 375 and `scrollWidth` no more), that primary controls are 44 px, and that notes open with a tap.

**When adding a new UI feature**, add a corresponding test class in `test_ui.py`, and check it at 375 px.  Use `window._relTestHook` (or similar `window.*` test hooks) to test JS logic without relying on fragile DOM text matching when the feature involves asynchronously-loaded config.

---

## Common tasks

### Add a new top-level tab

1. Add the tab ID and label to the array in the `{[['browser','Browse'],['about','About'],['data','Data']].map(...)}` render block, and to the hash routing (`#/<tab>`).
2. Add a `{activeTab === 'newtab' && ...}` block in the tab content section below.

### Add a new relation type

1. Add it to `cygnet_build/relations.toml` (name, parent, labels, colour, and the WN-LMF names that map to it).
2. Regenerate `web/relations.json` (above).

### Change a relation's label

Edit `cygnet_build/relations.toml` and regenerate `web/relations.json`.

### Add a new language's relation labels

Add `labels = { xx = "…" }` and `inverse_labels = { xx = "…" }` to the registry entries, and regenerate `web/relations.json`.  The display language picks them.

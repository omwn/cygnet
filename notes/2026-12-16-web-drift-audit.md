# Web drift audit: `main..cygnet-v2` (2026-12-16)

Every user-visible change between `main` (d2138075) and `cygnet-v2`
(d6566c97) in `web/index.html`, `web/relations.json`, `docs/WEB_UI.md`
(`WEB_UI.md` on main) and `docs/CUSTOMIZE.md` (`CUSTOMIZE.md` on main), plus
`web/local.json`, which the page reads.  Each is put in one of three groups:

1. **Requested**: in the plan (`notes/2026-12-15-review-and-plan.md`,
   §3, §4 Phase 5, §5) or in Rowan's requests of 16 Dec.
2. **Forced by v2**: needed by the schema-2 data and vocabulary (concept,
   lexeme, wordform, sense, gloss, class), the relation registry, or the
   phone support of Phase 5c.
3. **Reverted or flagged**: traces to neither.  Reverted to `main` unless
   that would break the v2 data; otherwise kept and flagged.

Changes in the relation graph worker's area (RelationGraph and its helpers,
the graph tests, `?pos=` → `?class=`, the wordnet count, `pages.yml`) are
listed in group 4, not changed here.

## 1. Requested

| Change | Source |
|---|---|
| Concept view headed "Core concept" (CORE CONCEPT) with a note "A widely-known concept: one of the 4,960 OMWN core concepts"; ✪ gone | §3 ✪, Phase 5a |
| Versions shown as the source's own; a stale `.🦢` stripped (`shownVersion()`) | §3 `.🦢`, Phase 5a |
| Licences shown by clean name ("CC BY 4.0", "WordNet Licence", …) linked to `licenceUrl`; an address-only licence from old data shows its host (`resourceLicence()`) | §3 Licences, Phase 5a |
| Wordnets table: no CILI row, no hover pop-up, no ⓘ button; the row opens the summary page | Phase 5a |
| Borrowed pictograms in greyscale (`.picto-borrowed`), no box or background, on results and the concept view; About's Images text says greyscale = borrowed and where pictograms show | Phase 5a (and commit 38792043) |
| Search card: lemma + sense index, then the concept box; drop-down under the concept box, lined up with it, holding the pronunciations (with a "Pronunciation:" label), the pictogram (only when open), variants, synonyms, examples, sense relations; a card with only a pronunciation or pictogram is now expandable; the compact view keeps the layout (pictogram 3 rem, pronunciation rule under the lemma gone) | Phase 5a |
| Search card: thin grey outline on the card and on the concept box; the divider removed (it was the plan's reading of the request) | Rowan, 16 Dec (this change) |
| No "does not answer HTTP Range requests" message; a `200` to a Range request is retried with `cache: 'no-store'`, then the whole part is kept | Phase 5a |
| "(truncated)" note on a truncated gloss, with "The source gives only the start of this gloss" (or "… of the gloss this translates") | Phase 3 |
| Relations grouped by top-level relation in registry order, each row labelled by its own relation ("part of", "has part", "part or member of"); a group of several rows has its category as a heading | §3 Relations, Phase 2 |
| "Show as a graph" for a sense's relations (search drop-down, sense view) | Phase 5b (graph worker's area) |
| Header in one row (title, tabs, search box, Settings, logo on the right), wrapping on narrow screens; Help (ⓘ) inside the search box on the right; no display-language menu in the header (Settings has it) | Rowan, 16 Dec (this change) |
| Front page: no small gap under the search box at the end of the header (padding now even); intro starts 24–40 px under the header instead of 64–88 px | Rowan, 16 Dec (this change) |
| Footer: "An Open Multilingual Wordnet project", italic, linked to https://omwn.org/, in place of "Produced with the support of" + the Culture Lab and Palacký logos (`web/local.json`) | Rowan, 16 Dec (this change) |
| About: "Wordnets in this build" section removed | Rowan, 16 Dec (this change; see note A) |
| CUSTOMIZE: `[[wordnet]]` list format with `language` and `truncated_suffixes`; the old format read with a warning; `.cyg` sources | §5.5, Phase 3 |
| CUSTOMIZE: canonical language codes (`arb`→`ar`, `cmn-Hans`→`zh`, …), the "codes not at one level" troubleshooting row; `displayLanguage`/`searchLanguage` use the stored canonical code (`"zh"` for COW) | §5.6 |
| CUSTOMIZE: machine-translated glosses per wordnet (`translations/<id>.cyg.gz`, `--with-translate`) | Phase 4 |
| CUSTOMIZE / About / summary: cleaned WN-LMF archives only with `build.sh --with-clmf`; About's Download says the summary page "links to its original release" (no longer "and the cleaned WN-LMF file"); the summary links a cleaned file only when `lmfFile` is set; `web/local.json` drops its `lmf` key | §5.4 |
| CUSTOMIZE / WEB_UI: paths after the restructure (`cygnet_build/`, `docs/`, `scripts/`) | Phase 0 |

## 2. Forced by v2

| Change | Why |
|---|---|
| Text: "definition(s)" → "gloss(es)" everywhere (search syntax and help, front page, Settings' fallback note, "Other glosses:", "(No gloss available)", id note "it has no gloss", gloss search notes, "Machine-translated gloss" note, summary "Glosses" tile, left-out text, About's Language Data in `local.json`) | §3 Vocabulary |
| Text: "synset(s)" → "concept(s)" where it meant the merged concept ("concept labels" in the help, summary's left-out "N of this wordnet's M concepts", "concept relations it states"); "synset" kept where it is a source's id ("The synset X of Y is not shown", "No synset has the id") | §3 Vocabulary |
| Text: "Part of speech"/"POS" → "Class" (Settings filter, help, large-result hint, summary table heading, "its classes, relations and example words") | §3 Classes |
| Class names: 17 classes (noun, verb, adjective, adverb, proper noun, pronoun, numeral, determiner, adposition, coordinating conjunction, subordinating conjunction, auxiliary, particle, non-referential, phrase, punctuation, symbol) in the filter, headings and labels; "Conjunction" is now "Coordinating conjunction"; no "Unknown" | §3 Classes, §5.2 (no `unk`) |
| About statistics: "Entries" → "Lexemes" | §3 Vocabulary |
| Summary: "Semantic relations" → "Concept relations"; "Definitions" → "Glosses"; class table from `classStats` | §3 Vocabulary, web-data format 2 |
| Summary metadata: no Status, Confidence or `extra` rows | schema 2 drops `resources.status`, `confidence_score`, `extra` (Phase 2a) |
| Relation labels from the registry (`relations.json` format 1: `concept`/`sense` entries with `label`, `inverse_label`, `parent`, `top`, `category`, `colour`): e.g. "class hyponym of"/"class hypernym of", "part of"/"has part", "antonym of"; relations outside Table 5 (derivation, pertainym, domains, roles, eq_synonym, …) gone, with their Japanese labels; the Japanese labels kept where the registry has them | Phase 2 registry, decision A |
| A relation is stored once: incoming links show the inverse label; a path step against the stored direction is "—inverse label→" instead of "←label—" | Phase 2 (one direction everywhere) |
| Borrowed pictogram chain: hypernyms, then `similar` (no `eq_synonym`) | decision A |
| Sense relations (search drop-down and sense view) in registry order | Phase 2 registry |
| Path-finder suggestions sorted by class order | §3 Classes |
| A manifest of a later format makes the page ask for a reload; `relations.json` of another format is ignored (names shown as they are) | web-data format 2 |
| WEB_UI: architecture (no D3), records of format 2, the registry, the graph, truncated glosses, core concepts, Wordnets table, phones section, tests | follows the code |
| CUSTOMIZE: page, data and databases must come from the same Cygnet (schema 2 / format 2); `local.json` description texts in the new vocabulary; "linked to English through the concepts of the Collaborative Interlingual Index" in the example | schema 2 |
| `web/local.json`: main database description "concepts, lexemes, senses, glosses, examples, and pronunciations" | vocabulary (see group 3: an extra "wordforms … relations" reverted) |
| Phone support: header not sticky below 640 px, smaller logo, tabs filling one scrollable line, 16 px fields, 44 px tap targets (`tap`), taller filter rows, cards for tables (`rtable`) with the Wordnets "Sort by" menu, `wrap-anywhere` on long text, smaller pictograms, notes as `Tip`s (popover / bottom sheet: "(truncated)", "(from …)", "Core concept", subtype labels, the sources' "+N"), no hover previews on touch, reduced motion | Phase 5c |

## 3. Reverted or flagged

Reverted to `main`:

| Change on cygnet-v2 | Now |
|---|---|
| Front page intro rewritten ("Each result shows the word and its sense index, then its concept… click elsewhere on the result to open its details: …") plus a new paragraph on core concepts and "(truncated)" | `main`'s text, with only the vocabulary changes ("word, gloss, or concept ILI"; "class"; "glosses and concept labels") |
| Wordnets tab: a new paragraph under the heading ("Click a wordnet for its summary: … each licence links to its text.") | Removed, as on `main`.  Nothing now says the rows open the summary (the ⓘ that did is gone by the plan): worth a decision |
| Sense view heading "Sense relations:" | "Sense Relations:", as on `main` |
| `web/local.json`: main database description listed "wordforms" and "relations", which `main` did not | `main`'s list in the new vocabulary |

Kept and flagged:

| Change | Why kept |
|---|---|
| Wordnets table: a wordnet's **name** now opens its summary page; on `main` it linked to the wordnet's own site (`url`), which is now reachable only from the summary's Metadata | The plan says the row opens the summary, and the name is part of the row; restoring the outside link inside a clickable row is a design choice for Rowan |
| Concept view: the sense links inside a gloss (GlossTag annotations) are drawn only when the English gloss is shown; `main` applied them to any language's gloss | The annotations' offsets are into the English text: on another language's gloss they cut it at wrong places.  A bug fix, not a design change |
| Wordnets table: the language cell lost `cursor-help` | The row is now clickable (cursor-pointer); the code is still in the tooltip |

**Note A: two of the 16 Dec About requests rest on something that is not a
v2 change.**  Both "Wordnets in this build" and the conditional Cache
section are on `main`, unchanged:
* "Wordnets in this build" (Francis, 3daafdf2, 27 Oct) shows only in a
  build of fewer than six wordnets, such as a test build, so the live site
  never showed it.  It is now removed as asked.
* The Cache section with "Clear cached database" (5bc1ff19, 10 Dec, PR #44)
  shows only where a database is or will be cached: on a site that still
  loads one, or in a browser that holds one from an earlier visit.  A site
  with complete static data, opened in a fresh browser, has nothing cached
  and shows none.  The control is exactly as on `main`, and a new test
  checks it clears the cache; showing it always would undo 5bc1ff19.

## 4. In the relation graph worker's area (listed, not changed)

* The D3 force graph and its hover menu ("Hover a node to expand its
  relations", the category check boxes, the legend under it) replaced by
  `RelationGraph`: deterministic layout, "+N more", `+`/`−` handles, the
  note "Select a concept to go to it; + and − show and hide its own
  hypernyms or hyponyms." and "No concept relations; the relations through
  senses are in the Text view." (Phase 5b).
* "Show as a graph" / "Hide graph" under a sense's relations (Phase 5b).
* `?pos=NOUN` links read as classes (`classFromUrl()`), and the class filter
  still written as `?pos=` (the other worker moves it to `?class=`).
* The wordnet count (`stats.wordnets`, `queryStats()`), unchanged here.
* `web/relations.json`'s colours, which the graph draws with.

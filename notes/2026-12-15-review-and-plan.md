# Cygnet: codebase review and implementation plan (2026-12-15)

Nothing here has been changed yet.  Part 1 is the review, part 2 the database as it is now, part 3 the decisions taken on 15 Dec, part 4 the plan.

---

## 1. Review

### 1.1 What the repository is today

One build pipeline, one static web page and a lot of build-up.

| Path | What it is | State |
|---|---|---|
| `build.sh` (580 lines of Bash, with inline Python) | Downloads `wordnets.toml`, runs the steps | Works.  Steps run as 1, 1.5, 2–6, 8, 9, 11, **7**, 12; there is no 1 or 10 any more |
| `conversion_scripts/` | Numbered step scripts plus `SCHEMA.md`, `SCHEMA.html`, `schema.mmd/.svg` | `SCHEMA.html` and the ER diagram are stale copies; `check_tags.py` is untracked junk |
| `cyg/` | **The build library** (cleaner, merge, export, packs, linker…) | Has the same name as the PyPI library `cyg`, which is the main obstacle to integrating that library.  `interface.py` (the library's ABC draft) and `relations.xml` (old relation names) are unused |
| `cyg/merge.py` | 3,663 lines: merge, post-processing, summaries, the static data packs, the manifest | Does at least four jobs |
| `scripts/` | 20 files of mixed kinds: build-critical (`check_all_relation_directions.py`), release (`data_files.py`, `compile_page.py`, `zenodo_upload.py`), dev server, reports, paper tooling (`paper_facts.py`, `latex_utils.py`, `make_table_*`, `wnmap.py`) | `compare.py`, `latex_utils.py` and `make_table_wordnets.py` are referenced by nothing |
| `web/index.html` | 5,132-line single-file React app; Babel compiles the JSX in the browser in dev and `compile_page.py` compiles it for the site | Works, but too large to change safely.  Mobile support, the graph rewrite and the relation work all touch it |
| `web/relations.json` | Relation labels, colours and short codes | Contains legacy names (`derivation_of`, `pertainym_of`, `participle_of`, `domain_member_topic`, `opposite`); labels `hypernym` as "class hypernym" |
| `tests/` | 40 files, ~615 tests | Good coverage.  The fixtures use a "compact Cygnet vocabulary" that `cygnet_fixtures.py` translates to LMF, which is a leftover of the format switch |
| Docs | `README`, `CONTRIBUTING`, `CUSTOMIZE` (600 lines), `REPORT`, `SITES`, `WEB_UI`, `TODO` (448 lines), `CLAUDE.md` | `TODO.md` is almost entirely the completed WN-LMF migration plan.  `SCHEMA.md` is out of date (see §2) |

**Untracked in the working tree, legacy of the old library draft or old builds**
(none of it is in git):
`cyg/{concept,cygnet,example,sense,wordform}.py` (they import a `converters`
module that no longer exists), `example_usage.py`, `setup.sh` (it actually
contains a `setup.py`), `requirements.txt`, `PUBLISHING.md`, `stub/`,
`pos_conflicts.json`, `test.xml` (131 MB, old Cygnet XML of OEWN 2024),
`cygnet.xml` (994 MB, an old Cygnet XML export), `cygnet_log.json`,
`conversion_scripts/check_tags.py`, `.idea/`, a second virtualenv `venv/`
beside `.venv/`, `reports/`, `.DS_Store` files, and stale `bin/` content
(`stale_raw_wns/`, `concepts_to_definitions.json`, `extra_glosses.json`).
The local `web/cygnet.db` dates from 25 Oct and predates the LMF switch.

### 1.2 The history that explains the mess

* The repo started as a draft Python library (`cyg`) together with a
  converter from WN-LMF to a bespoke layered **Cygnet XML**
  (`CygnetResource` → `ConceptLayer`, `LexemeLayer`, `SenseLayer`,
  `GlossLayer`, `ExampleLayer`, `SenseRelationLayer`,
  `ConceptRelationLayer`, `ResourcesLayer`; `cyg/cygnet.xsd`).
* The library moved to `omwn/cyg` (smpouli, Sep–Nov 2026).  It now queries
  the released SQLite DB (`cyg.core` / `cyg.storage`, no dependencies, 100%
  coverage gate).  The draft files were left behind, untracked.
* On 9–10 Nov 2026 (commits `21c69a85`…`11d6e0b5`, see TODO.md) the Cygnet
  XML intermediate was replaced by "cleaned WN-LMF 1.4 per source".
  `cyg/converters.py` (1,597 lines) and `cygnet.xsd` were deleted.  What
  the switch lost, or now encodes awkwardly:
  * **sense-tagged definitions**: LMF has no annotated-token markup.
    GlossTag annotations now live in a JSON sidecar and are resolved
    against OEWN after the merge;
  * **example annotations** are pushed into a free-text
    `note="offsets=…"` key, which shares space with the sources' own notes
    (TUFS `R=…;F=…`);
  * **machine-translated glosses, CILI and GlossTag** cannot be LMF (a
    Lexicon needs entries), so they became three different sidecar
    formats (`cili.tsv`, `mtg.tsv`, `cili_glosstag.json`);
  * **provenance** is implicit (element ids plus `note="merged=…"`) instead
    of explicit `<Provenance>` elements;
  * **relation subtypes** are carried in `dc:type`/`dc:description`;
  * the cleaned files append **`.🦢` to every changed lexicon's version**.
    That is the swan you see after the version numbers in the Wordnets
    table;
  * POS is limited to the 1.4 DTD's letters.

### 1.3 Relation naming: the legacy you remembered

There are **five** independent copies of relation knowledge, and they
disagree:

1. `cyg/lmf.py`: `SENSE_REVERSE_RELATIONS`/`CONCEPT_REVERSE_RELATIONS`
   (current LMF names; the forward direction is `hypernym`, `mero_*`,
   `causes`, `subevent` …);
2. `cyg/relations.xml`: unused, old names (`class_hypernym`,
   `member_meronym`, `caused_by`, `agent_of_action`…);
3. `web/relations.json`: LMF names plus legacy entries;
4. `scripts/report.py`: its own lists;
5. `web/index.html` `categorizeRelations()`: hard-coded **short codes**.
   `'opp'` is used for opposites, but `antonym` is `ant`, so antonyms fall
   into "other".  The role codes `'aga','paa','rea','iag','iac','rag',
   'pag','ipa','ire','pre'` come from the old `agent_of_action` naming and
   match **nothing** in `relations.json` (`agt`, `pat`, `res`, `ins`…), so
   all role relations are filed as "other".  This is the exclusion bug.

The earlier bug the TODO records was that the export filter listed
`class_hypernym`, `member_meronym` … and so "dropped nearly everything".
That one is fixed.

The DB still holds names that sources write through `relType="other"` +
`dc:type` and that nothing normalises.  In the last build I could inspect,
OdeNet contributed `class_hypernym` (6,644), `part_meronym` (416),
`opposite` (378) and `member_meronym` (80), and EstWN contributed
`xpos_near_antonym`.  These get **no inverse**, are not treated as
hypernymy by cycle detection, path search or pictogram inheritance, and
show under their raw names.  Phase 2 adds an alias table so they map onto
the canonical types.

### 1.4 Machine translation (MT)

It does **not** run in CI.  `release.yml` downloads `mtg.tsv` from the
rolling `translated-glosses` release, and `check-wordnets.yml` opens an
issue when a `wordnets.toml` URL is new.  The real costs are these:

* a rerun regenerates **everything** locally (hours) with
  `scripts/upload_translations.sh`;
* the per-gloss cache (`bin/translated_glosses.jsonl`) stays on the
  machine that made it and is never published, so a fresh machine
  retranslates everything;
* `mtg.tsv` is keyed by the merge's concept ids.  Local-concept ids
  changed with the LMF switch, which already invalidated those
  translations once (TODO.md says so).

Adding the DanNet LMF makes this much bigger.  Only 6,461 of its 70,445
synsets carry an ILI, so about 64k Danish-only definitions would need
translating, and 62% of all DanNet definitions are truncated (§3, Phase 3).

### 1.5 Web UI findings relevant to your list

* **✪** after the POS on the concept page marks an **OMWN core concept**
  (one of the 4,960 ILIs in `cyg/data/wn-core-ili.tab`, table
  `core_synsets`).  It explains itself only in a hover `title`, which a
  phone cannot show.
* **Dashed pictogram border** = the image is borrowed from a hypernym
  (`arv`, `getArasaacFallback`).  It is styled in two places (search
  results and the concept page) and explained once in Help.
* **Licences**: `shortLicence()` misses `creativecommons.org/licenses/by/`
  without a version, the COW LICENSE URL, the `opensource.org` MIT/BSD URLs
  and `MIT/` with a trailing slash.  The underlying problem is that the
  sources give licences as anything from a free-text name to a URL.
* **Wordnet count**: the manifest's `stats.wordnets` (201) already
  excludes `cili` and `pwn`.  The Wordnets table, however, lists all 203
  rows, including "Collaborative Interlingual Index (CILI)" and "Princeton
  WordNet".  Also, 201 counts every OMW-kinship and OMW-pronoun member
  lexicon as its own wordnet (roughly 115 of the 201).
* **Concept graph**: broken on the live site (static mode).  I checked
  `dog` (`#/search?concept=46360`): the neighbours draw as **empty
  boxes**.  Causes:
  1. each node's label is written once, when the node is created, before
     its concept has loaded asynchronously, and is never updated;
  2. expanding a category calls `loadConceptRelations()` on concepts that
     are not loaded yet.  It returns `{}`, that empty result is cached as
     the node's relations, and so expansions never grow;
  3. `categorizeRelations()` uses the stale short codes described in §1.3;
  4. the tick handler re-joins every selection, queues a
     `requestAnimationFrame` per tick, and calls `simulation.nodes()` and
     `.links()` *inside* the tick, which re-initialises every force each
     tick;
  5. the effect depends on `loadedConcepts`, so every concept load tears
     the graph down and rebuilds it;
  6. there is no cap on neighbours: a concept with hundreds of hyponyms
     draws hundreds of 80-px collision circles;
  7. the link key ignores the relation type, so two relations between the
     same pair collapse into one;
  8. text widths assume 7 px per character, which is wrong for CJK and
     other scripts.
* **Search result card**: pronunciations render under the lemma and
  sense index (`renderPronunciations` in `.sr-lemma`), the pictogram is
  always visible, and the expanded panel starts at the card's left edge
  instead of aligned with the concept box.

### 1.6 Simplification recommendations

1. **Delete the untracked legacy files** listed in §1.1, and from git the
   dead `cyg/interface.py`, `cyg/relations.xml`,
   `conversion_scripts/SCHEMA.html`, `scripts/compare.py`, and the
   duplicate `venv/`.
2. **Rename the build package** `cyg/` → `cygnet_build/`.  This is
   required before the PyPI `cyg` library can live in the repo.
3. **New layout:**
   ```
   build.sh  run.sh  wordnets.toml  sites.toml  pyproject.toml   # the build (uv project)
   cygnet_build/          # was cyg/: format/ (cyg + lmf io), clean, merge, postprocess, publish (packs, manifest), export
   cygnet_build/steps/    # was conversion_scripts/, renumbered in run order (or one CLI: python -m cygnet_build <step>)
   lib/                   # the PyPI package "cyg": pyproject.toml, src/cyg, tests (imported from omwn/cyg with history)
   web/                   # index.html (+ graph and mobile code split into modules), relations.json, img
   tools/                 # serve, compile_page, data_files, zenodo_upload, sites, report, log_summary, relation-direction checks
   paper/                 # paper_facts, latex_utils, make_table_*, wnmap, db_statistics, trust_report
   docs/                  # SCHEMA (rewritten), CYGNET_XML spec, CUSTOMIZE, CONTRIBUTING, REPORT, SITES, WEB_UI
   tests/                 # pipeline tests; tests/ui for Playwright
   ```
4. **One relation registry** (`cygnet_build/relations.toml`) holding the
   name, inverse name, symmetric flag, POS constraints, LMF 1.4
   equivalents, legacy aliases, label, colour and category.  The build
   writes `web/relations.json` from it, and the page derives its
   categories from it, not from hard-coded codes.
5. **Split `merge.py`** into merge / post-process / publish (packs, labels,
   sources, ids, manifest) / summaries.
6. Replace `TODO.md` with a short live list; move the finished migration
   plan to `docs/history/`.
7. Make the test fixtures plain `.cyg`/LMF and drop the translation layer
   in `cygnet_fixtures.py` once the `.cyg` format is back.

---

## 2. The SQL databases

The site no longer loads them: it reads static packs from `web/data/` (see
`WEB_UI.md`).  The databases are release downloads, the input to the `cyg`
library, and a fallback for old manifests.  Live build `20261210101141`:
353,462 synsets, 2,349,483 entries, 3,702,334 senses, 65 languages.

### `cygnet.db` (as actually created in `merge.py`; `SCHEMA.md` is out of date)

```
languages        (rowid, code UNIQUE, name)
synsets          (rowid, ili, pos)                         -- a "concept"; pos ∈ NOUN VERB ADJ ADV CONJ ADP NREF UNK
entries          (rowid, language_rowid→languages, pos)    -- a "lexeme"
forms            (rowid, entry_rowid→entries, form, normalized_form, rank)   -- rank 0 = lemma
pronunciations   (rowid, form_rowid→forms, variety, pronunciation, audio)
senses           (rowid, entry_rowid→entries, synset_rowid→synsets, sense_index)
definitions      (rowid, synset_rowid→synsets, definition, language_rowid→languages,
                  translated_from_rowid→languages)          -- non-NULL = machine translation
examples         (rowid, example)
sense_examples   (rowid, sense_rowid→senses, example_rowid→examples)
example_annotations    (rowid, example_rowid, start_offset, end_offset, sense_rowid)
definition_annotations (rowid, definition_rowid, start_offset, end_offset, sense_rowid)  -- GlossTag
relation_types   (rowid, type UNIQUE)
synset_relations (rowid, source_rowid→synsets, target_rowid→synsets, type_rowid, subtype, subtype_label)
sense_relations  (rowid, source_rowid→senses,  target_rowid→senses,  type_rowid, subtype, subtype_label)
resources        (rowid, code, version, label, language_rowid, url, citation, licence, email,
                  status, confidence_score, extra JSON, …)  -- one row per source lexicon, plus cili and pwn
arasaac          (synset_rowid, arasaac_id)
core_synsets     (synset_rowid)                             -- the ✪ set
build_info       (version)
```

The chain is `languages ← entries ← forms ← pronunciations`;
`entries ← senses → synsets`; `synsets ← definitions`;
`senses ← sense_examples → examples ← example_annotations`.  Relations
join synsets to synsets or senses to senses through `relation_types`.
There are no text ids at all: everything is integer rowids, and the
original ids live only in the provenance DB.

**Both directions of every reversible relation are stored**: 382,763
`hypernym` plus 382,763 `hyponym` rows, and so on.

Indexes: `forms(normalized_form)`, `forms(LOWER(form), rank,
entry_rowid)`, `senses(entry_rowid)`, `senses(synset_rowid)`,
`definitions(synset_rowid)`, `synset_relations(source_rowid)`,
`sense_relations(source_rowid)`, `sense_relations(target_rowid)`,
`sense_examples(sense_rowid)`, both annotation tables, `arasaac`,
`core_synsets`.

### `provenance.db`

```
prov_resources (rowid, code UNIQUE)
prov_tables    (rowid, name UNIQUE)   -- 'synsets','entries','senses','definitions','examples',
                                      --  'sense_relations','synset_relations','synset_ids'
provenance     (rowid, table_rowid, item_rowid, resource_rowid, version, original_id)
               INDEX (table_rowid, item_rowid)
build_info     (version)
```

`item_rowid` is the rowid in `cygnet.db` of the table `table_rowid` names.
Inverse relations made by the merge have no provenance.

`SCHEMA.md` omits `pronunciations`, `arasaac`, `build_info`,
`languages.name` and `definitions.translated_from_rowid`; it lists 22
legacy relation names (`class_hypernym`…), and it says the definition
annotations are empty, which is no longer true.

---

## 3. Decisions (Rowan, 2026-12-15)

| | Decision |
|---|---|
| Vocabulary | Always the Cygnet paper's terms (Maudslay & Bond, LREC 2026): **concept**, **lexeme**, **wordform**, **sense**, **gloss**, **example**, **concept relation**, **sense relation**, **ontological category** (on a concept), **grammatical category** (on a lexeme).  This applies to the `.cyg` files, the SQL schema, the web data, the page's text and the `cyg` library.  "Synset" appears only when referring to an element of a source LMF file (a source wordnet's synset id, for example) |
| ✪ | Removed.  The heading above the gloss says **CORE CONCEPT** instead of **CONCEPT** for the 4,960 core concepts |
| `.🦢` | Removed.  The website takes versions from the `.cyg` files, and a `.cyg` file's version is the source wordnet's own version |
| Licences | Normalised by the cleaner and stored clean in the `.cyg` files (a licence name and a URL), and from there in the SQL and on the site |
| Clean LMF files | Not the source of truth.  They stay as they are now (same content and form, minus the emoji), but are an incidental output, off the critical path: the `.cyg` files never depend on them, and a failure writing them never stops a build or a release |
| Relation hierarchy | Underspecified types are allowed: Table 5's parents (`hyponym_of`, `meronym_of`, `extension_of`, `opposite`, `antonym`) are real types.  Querying a parent returns it and all its subtypes; querying a subtype returns only that subtype.  The same holds in the `cyg` library and on the site |
| POS relabelling | The Cygnet paper's relabelling of mislabelled concepts comes back |
| `cconj` | Coordinating conjunctions are `cconj` |
| Wordnet count | As is (201: leaves out CILI and PWN; each kinship or pronoun member lexicon counts).  The CILI row leaves the Wordnets table |
| A | Relations not in Table 5 are **removed** from the `.cyg` files and the SQL.  There is no `other` |
| B | **No cross-category hyponymy.**  A `class_hyponym_of`/`instance_hyponym_of` edge must join two concepts of the same ontological category |
| C | No single letters.  Readable names in the `.cyg` files, as in the Cygnet paper's Table 3, plus the new categories of Table 1 of the WN-LMF 2026 paper |
| D | DanNet replaces `omw-da-2.0` |
| E | Counts as they are |
| G | One translation `.cyg` per wordnet that has glosses needing translation, released and merged like any other `.cyg` |
| H | The PyPI project `cyg` is owned by msuzanne |

### The build, end to end

```
source LMF (wordnets.toml) ──clean──▶ one .cyg per source lexicon ─┐
source .cyg (wordnets.toml) ──validate───────────────────────────▶ ├─ merge ─▶ cygnet.db + provenance.db ─┬─▶ the cyg library (downloads cygnet.db from the release)
cili.cyg (from the CILI release) ─────────────────────────────────▶ │                                       ├─▶ the web data (packs, labels, manifest), written from cygnet.db
translations/<wordnet>.cyg (MT release) ──────────────────────────▶ ┘

incidental, off the critical path:
source LMF ──clean (same passes, LMF writer)──▶ cleaned WN-LMF per source (web/lmf/, release downloads)
```

The cleaner reads a source once and has two writers: the `.cyg` writer,
which the build needs, and the LMF writer, which produces today's cleaned
files.  The LMF step runs separately (`build.sh --with-lmf`; a
`continue-on-error` step in the release), so it can fail or be skipped
without touching the database.

There is no merged export.  The merged LMF (`cygnet.xml`, about 680 MB)
has never been released: it is only built with `--with-xml`.  The old
merged Cygnet XML was 994 MB, or 97 MB gzipped.  The database is the
merged product.

So, yes: the build writes `.cyg` files, the merge combines them into the SQL
database, and the `cyg` library reads that database.  The website reads
data files written *from* that same database, so the database is the one
source for both.

### Terminology map

| Cygnet paper | `.cyg` (as in the old XSD) | SQL now → new | Web data |
|---|---|---|---|
| Concept (index, class) | `Concept@id`, `@class` | `synsets(ili, pos)` → `concepts(ili, class)` | manifest `stats.synsets` → `concepts` |
| Lexeme (language) | `Lexeme@language` | `entries(language_rowid, pos)` → `lexemes(language_rowid)` (class through its senses) | `entries` → `lexemes` |
| Wordform (lemma, variants; tags such as pronunciation) | `Wordform@form` + `Pronunciation` tag | `forms` → `wordforms`; `pronunciations.form_rowid` → `wordform_rowid` | |
| Sense (signifier, signified) | `Sense@signifier`, `@signified` | `senses(entry_rowid, synset_rowid)` → `senses(lexeme_rowid, concept_rowid)` | |
| Gloss (definiendum, language) | `Gloss@definiendum`, `@language`, `AnnotatedSentence` | `definitions` → `glosses(concept_rowid, language_rowid, definition, translated_from_rowid, truncated)`; `definition_annotations` → `gloss_annotations` | `definitions/<lang>.json` → `glosses/<lang>.json` |
| Example | `Example` + `AnnotatedSentence` | `examples`, `sense_examples`, `example_annotations` (unchanged) | |
| ConceptRelation | `ConceptRelation` | `synset_relations` → `concept_relations` | |
| SenseRelation | `SenseRelation` | `sense_relations` (unchanged) | |
| core concept | | `core_synsets` → `core_concepts`; `arasaac.synset_rowid` → `concept_rowid` | |
| Provenance | `Provenance` | `prov_tables` names follow the table renames; `synset_ids` → `concept_ids` | |

Python and JavaScript identifiers follow the same terms
(`synset_rowid` → `concept_rowid`, `queryConcept`, …), as do the help texts,
`local.json` descriptions and the docs.  `build_info` gains
`schema_version = 2`, so the `cyg` library can refuse a database it does
not understand.

### Classes (formerly ontological and grammatical categories)

These are lowercase names, written the same way in `.cyg`, the SQL, the
web data and the library.  The first eight are the Cygnet paper's
Table 3; the rest are new in the WN-LMF 2026 paper's Table 1.

| Name | From WN-LMF | Name | From WN-LMF |
|---|---|---|---|
| `noun` | n | `num` | b |
| `verb` | v | `det` | d |
| `adj` | a, s | `propn` | e |
| `adv` | r | `aux` | h |
| `adp` | p | `pron` | i |
| `cconj` | c | `part` | l |
| `nref` | x | `punct` | m |
| `unk` | u | `sconj` | o |
| | | `sym` | y |
| | | `phrase` | z, t |

The incidental LMF files keep the source's letters, as now.

**How often a lexeme's category differs from its concept's.**  I
measured this on the last full build I have locally (Oct 2026, 3,674,121
senses).
* Where both categories are known, they differ for about **3,500 senses
  (0.1%)**.  Nearly all come from five wordnets: the Uzbek wordnet
  (2,049), OdeNet (971), Latvian (212), the Ukrainian wordnet (131) and
  KeNet (74).  The rest are in single digits per wordnet.
* A further 95,000 are not real disagreements.  The concept's category
  is missing (EstWN 84,369, Latvian 10,789: their synsets give no usable
  POS) while the lemmas give one.
* The disagreements are nearly all noise, so I recommend dropping the
  grammatical category and keeping one **class** on the concept.  Two
  conditions:
  1. **Concepts without a POS take their class from their lemmas** (the
     majority), or EstWN's and Latvian's 95k senses become `unk`.
  2. **Lexemes stay split by class.**  "run" (noun) and "run" (verb)
     stay two lexemes, because their variants differ (runs vs ran, runs)
     and so do their sense numbers (run₁… per class, as now).  A lexeme
     has no class column of its own.  All the senses of a lexeme point to
     concepts of one class, and that is its class.  A sense whose concept
     disagrees joins the lexeme of the concept's class.

### Relations (Table 5, in lowercase)

These relations are stored once, in the direction the name reads ("X
class_hyponym_of Y").  The registry says which are symmetric (↔); the
page and the library supply the inverse labels.

* Concept relations:
  * `class_hyponym_of`, `instance_hyponym_of`;
  * `member_meronym_of`, `part_meronym_of`, `substance_meronym_of`,
    `location_meronym_of`, `portion_meronym_of`;
  * `opposite`↔, `gradable_opposite`↔, `complementary_opposite`↔,
    `converse_opposite`↔;
  * `similar`↔, `see_also`↔;
  * `value_of`, `state_of`, `distinguished_by`;
  * `causes`, `entails`, `subevent_of`;
  * `classifier_of`, `restrictor_of`.
* Sense relations:
  * `antonym`↔, `gradable_antonym`↔, `complementary_antonym`↔,
    `converse_antonym`↔;
  * `metaphor_of`, `metonym_of`, `synecdoche_of`, `generalization_of`,
    `specialization_of`;
  * `see_also`↔.

The parents are types in their own right, and the hierarchy is Table 5's
indentation:
* `hyponym_of` ⊃ `class_hyponym_of`, `instance_hyponym_of`;
* `meronym_of` ⊃ the five `*_meronym_of`;
* `opposite` ⊃ the three `*_opposite`;
* `antonym` ⊃ the three `*_antonym`;
* `extension_of` ⊃ `metaphor_of`, `metonym_of` (⊃ `synecdoche_of`),
  `generalization_of`, `specialization_of`.

Each relation is stored with the most specific type the source gives.
LMF `hypernym` is `class_hyponym_of` (Table 5).  LMF `meronym`/`holonym`
is `meronym_of`.  A sense `antonym` stays `antonym`, and a synset
`antonym` is `opposite`.

* **SQL**: `relation_types` gains `parent_rowid`.  A query for a type
  takes its subtree: `holonyms` covers every `*_meronym_of` plus
  untyped `meronym_of`, while `part_holonyms` covers `part_meronym_of`
  only.
* **`cyg` library**: `hypernyms()`, `hyponyms()`, `meronyms()` and
  `holonyms()` return the whole subtree; `class_hypernyms()`,
  `part_holonyms()`, … return one subtype; and
  `related(type, inverse=False)` takes any name.
* **Site**: relations are grouped by parent, with each link labelled by
  its own type ("part of", or plain "part or member of" when untyped).

**Dropped under decision A** (rough counts from the last build I could
inspect):
* concept relations: `domain_topic` (70k), `eq_synonym` (56k),
  `exemplifies`, the roles (`agent`, `patient`, `instrument`,
  `involved_*`…), gender/size, `be_in_state`'s pair partners, and the
  plWordNet codes;
* sense relations: `derivation` (212k), `pertainym` (15k),
  `participle`, the aspect pairs, the morphosemantic relations.

The untyped `meronym`/`holonym` relations (28k, mainly from the Ukrainian
wordnet) are **kept**, as `meronym_of`.

Every dropped relation is counted per source and type in the cleaning
log and in `report.py`, so the loss is visible and reversible later.

---

## 4. Implementation plan

Phase 2 changes the SQL schema, the web data, the page and the `cyg`
library **together**, in one release, so nothing reads a schema it does
not know.  Phase 5a is independent and can go first.

### Phase 0: clean up and restructure (no behaviour change)

1. Delete the untracked legacy files and the dead tracked files (§1.6.1).
2. Rename `cyg/` → `cygnet_build/`; move the files as in §1.6.3; update
   imports, `build.sh`, the workflows, the pre-push hook and the docs.
3. Import `omwn/cyg` into `lib/` with its history.
4. Test suite green; a rebuild gives the same DB.

### Phase 1: `.cyg` as the internal format

1. **Spec** `docs/cygnet.xsd`, based on the old XSD (`7d975de6^`):
   * the vocabulary, categories and relation names above (enumerated, so
     the XSD rejects anything else);
   * `Gloss` with `AnnotatedSentence`/`AnnotatedToken` (sense-tagged
     glosses), `@translated_from` and `@truncated`;
   * `Example` with `AnnotatedToken`;
   * explicit `Provenance` (resource, version, original_id), allowed
     several times;
   * root attributes: id, label, version = **the source's own version**,
     plus the Cygnet build that wrote it.  No `.🦢`;
   * the resource's licence as two clean attributes, `licence` (a name:
     "CC BY 4.0") and `licence_url`.  The cleaner normalises it from a
     table (§Phase 5a), and an unknown licence fails a test;
   * one `class` per concept; no category on lexemes (pending your
     confirmation, §3).
2. **IO** (`cygnet_build/format/cyg.py`): a streaming writer (one temporary
   file per layer, concatenated at the end) and a streaming reader, with
   XSD validation.  Round-trip tests.
3. **The cleaner writes `.cyg`.**  Its passes stay, and it gets two
   writers: the `.cyg` writer (critical) and today's LMF writer
   (incidental, `--with-lmf`, output unchanged apart from the emoji).  The
   `.cyg` writer maps from LMF:
   * the categories and the relation names, to the most specific Table 5
     type (incl. the legacy aliases `class_hypernym`, `part_meronym`,
     `opposite`, …; untyped `meronym` → `meronym_of`);
   * inverse-only types turned round, symmetric ones written once;
   * relations outside Table 5 dropped and logged;
   * a concept's class from its synset POS, or from the majority of its
     lemmas when the synset gives none.
4. **CILI, GlossTag and the MT glosses become `.cyg` files.**  The three
   sidecar readers go.
5. **Merge reads `.cyg` only** (adapting the old Cygnet handlers from
   `7d975de6^:cyg/merge.py`).
6. **Cleaned LMF downloads**: as now, from the cleaner's LMF writer.  In
   the release they run as a separate `continue-on-error` step after the
   database is built.  The merged export (`cyg/export.py`, step 7,
   `--with-xml`) is never released and would need rewriting for schema v2,
   so it is removed (pending your confirmation).
7. **`.cyg` as input**: a `.cyg`, `.cyg.gz` or `.cyg.xz` URL or `file://`
   path in `wordnets.toml` is validated and goes straight to the merge.
   Fixture and test.
8. Test fixtures become plain `.cyg`; `cygnet_fixtures.py` goes.

### Phase 2: schema v2, relations, categories (one release)

1. **Relation registry** `cygnet_build/relations.toml`:
   * name, symmetric flag, inverse label, LMF equivalents and aliases,
     labels per language, colour, category (taxonomy, parts, opposites,
     events…);
   * the build writes `web/relations.json` from it;
   * the page's categories come from it (this fixes `opp`/`aga`).
2. **One direction everywhere.**
   * The merge no longer generates inverses.  It adds an index on
     `concept_relations(target_rowid)`.
   * A concept record in the web data lists its incoming edges
     separately, computed when the file is written; the page labels them
     with the inverse label ("hypernym of", "has part").
   * The library answers `hyponyms()` and `holonyms()` from
     `target_rowid`.
3. **No cross-class hyponymy** (B), restoring the Cygnet paper's
   relabelling (§5.1, "Merging Ontologies"), whose code was lost in the
   LMF switch.  After concepts are unified and cycles removed:
   1. A CILI concept's class is fixed: CILI is the reference.
   2. Walk each class's hierarchy down from its roots, following
      `hyponym_of` and its subtypes.  A local (non-CILI) concept whose
      hypernyms all have one class, other than its own, is relabelled to
      that class.  Walking top-down lets a chain of mislabelled concepts
      be fixed in one pass, and each relabelling is logged with its source.
   3. Any `hyponym_of` edge that still joins two classes is removed and
      logged per source.  This covers an edge between two CILI concepts, a
      local concept whose hypernyms disagree, and so on.
   4. A relabelled concept's senses move to the lexeme of the new class.
   The cleaner also logs such edges within each source, so the cleaning
   log shows them to the wordnet's maintainers.
4. **Class**: one `class` on concepts, with the names above.  Lexemes have
   none (§3).
5. **Schema v2**: the terminology renames, `glosses.truncated`, and
   `build_info.schema_version`.
6. **Web data and page** follow the schema: the manifest keys, the POS
   filter and names, the relation display, all text.
7. **`cyg` library**: the new tables and columns; the categories; the
   relation names, with `hypernyms()`, `hyponyms()`, `meronyms()` and
   `holonyms()` mapped onto `class_`/`instance_hyponym_of` and
   `*_meronym_of` in the right direction; `Gloss.truncated`; the
   schema-version check.  Its 100% coverage gate stays.  A test runs it
   against the test DB the pipeline builds.
8. Tests:
   * the registry is consistent;
   * every LMF mapping, including the flips (`mero_part` → turned round
     to `part_meronym_of`; `subevent` → `subevent_of` turned round);
   * dropped relations are logged;
   * cross-category edges are relabelled or removed;
   * the UI shows an incoming edge with its inverse label;
   * the library works against the test DB.

### Phase 3: DanNet and truncated glosses

1. `da = ["https://github.com/kuhumcst/DanNet/releases/download/v2026-10-02/dannet-wn-lmf.xml.gz"]`,
   replacing `omw-da-2.0`.
2. `wordnets.toml` option `truncated_suffixes = ["...", "…"]` on DanNet.
   37,324 of its 60,645 glosses end in `…` (U+2026).  The text keeps its
   ellipsis.
3. Carry the flag through: `Gloss@truncated` → `glosses.truncated` → the
   web data → the page shows "truncated".  A machine translation of a
   truncated gloss is marked truncated too.
4. Only 6,461 of DanNet's 70,445 synsets have an ILI.  The other ~64k
   become concepts with Danish glosses only, which is the main load on
   Phase 4.

### Phase 4: translations, one `.cyg` per wordnet

1. Step 5 writes `translations/<lexicon id>.cyg` for each wordnet with
   glosses that need translating: a GlossLayer of English glosses with
   `translated_from`, `truncated`, and a Provenance naming the source
   gloss.  Concepts are keyed by the **source's ids** (the ILI, or the
   source synset id), not by merge numbering, so a rebuild never
   invalidates them.
2. The file's root records an **inventory hash**: a hash of the sorted
   (source id, language, text) of the glosses that need translating.  A
   build compares it with the wordnet's current inventory:
   * same → use the file as is;
   * different → translate only the new or changed glosses, reusing the
     old file's translations, and write a new file.
3. These files are assets of the rolling `translated-glosses` release.
   `release.yml` downloads them; the merge treats them like any other
   `.cyg`.  `check-wordnets.yml` compares hashes, not URLs, and opens the
   issue naming the stale wordnets.  `scripts/translate.py --lexicon dn` /
   `--stale` does the local run and uploads.
4. Tests (with a stub translator): the hash is stable; an unchanged
   wordnet is skipped; only changed glosses are retranslated; the merge
   reads the files.

### Phase 5: website

**5a: fixes, independent of the rest**

* **CORE CONCEPT**: the concept page's heading says "Core concept" for a
  core concept; ✪ is gone everywhere.
* **Versions**: the `.cyg` file's version, which is the source's own
  version.  The cleaner's `CHANGED_SUFFIX` (`.🦢`) goes from the
  incidental LMF files too.
* **Licences**: shown from the clean `licence`/`licence_url` the `.cyg`
  files carry (Phase 1), a name linking to the URL.  If this lands before
  Phase 1, the same table is applied in the merge for now.  Current values
  and the names they get:

  | Value | Shown as |
  |---|---|
  | `…/licenses/by/` | CC BY |
  | `…/by/3.0/`, `…/by/4.0[/]` | CC BY 3.0, CC BY 4.0 |
  | `…/by-sa/3.0/`, `…/by-sa/4.0/` | CC BY-SA 3.0, CC BY-SA 4.0 |
  | `…/by-nc-sa/4.0/` | CC BY-NC-SA 4.0 |
  | `CC BY-SA` | CC BY-SA |
  | `opensource.org/licenses/MIT[/]` | MIT |
  | `…/BSD-2-Clause` | BSD 2-Clause |
  | `GPL-3`, `GPL-3.0` | GPL 3.0 |
  | `opendefinition.org/…/odc-by/` | ODC-By |
  | CeCILL URL | CeCILL-C |
  | `wordnet` | WordNet Licence |
  | `bond-lab.github.io/cow/LICENSE` | named from the licence text |

* **Wordnets table**: no hover popup; no CILI row.  The summary page is
  reached by clicking the row.
* **Borrowed pictograms** are greyscale, not dashed, in results and on the
  concept page; the Help text says so.
* **Search card**:
  * two columns: the lemma and sense index, then the concept box, with a
    thin grey divider between them;
  * the drop-down sits under the concept box and holds the
    pronunciations, the pictogram (shown only when open), variants,
    synonyms, examples, and sense relations with the new sense-relation
    view.
* **"Does not answer HTTP Range requests"**: this must never reach a
  user.  The host itself does answer Range requests: I checked a concept
  file on the live site twice with `curl`, and got `206` both on a CDN
  miss and on a hit.  So the `200` comes from something between the page
  and GitHub.  The likely candidates are a browser cache that hands back
  a whole stored copy (a known behaviour of some browsers), or a proxy on
  the visitor's network.  Fix:
  1. on a `200`, retry once with `cache: 'no-store'`;
  2. if that is also a `200`, keep the whole file it sent (parts are at
     most 16 MB; make them smaller, about 4 MB, so this costs little) and
     answer from it;
  3. the error message goes, and `serve.py` gets a no-Range mode so a
     test proves the page still works.

**5b: the concept graph, rewritten**: as in the first plan.  Labels come
from the labels data, so no box is ever empty.  The layout is
deterministic, with the hypernyms (`class_hyponym_of` targets) above, the
hyponyms below and the parts to the sides, and about 12 nodes per
category plus "+N more".  There is one render per change.  Expanding a
node never caches an empty list.  The same component draws the
sense-relation view in the sense drop-down.  A performance test covers a
concept with more than 500 neighbours.

**5c: phone friendly**: as in the first plan (collapsing header, bottom
sheets instead of hover, cards instead of tables, 44-px tap targets,
Playwright at 375 px with an overflow check).

### Phase 6: publishing the `cyg` library from this repository

* `lib-tests.yml` runs on changes to `lib/**`, on Python 3.9–3.13.
* `lib-release.yml` runs on tags `cyg-v*`: build, then publish to PyPI
  through **Trusted Publishing** from a protected `pypi` environment, then
  a GitHub release.
* **msuzanne** has to add the publisher once on PyPI (project `cyg` →
  Publishing → GitHub: repository `omwn/cygnet`, workflow
  `lib-release.yml`, environment `pypi`), or make someone else a
  maintainer.
* `omwn/cyg` is archived with a pointer here.

### Phase 7: docs and the full rebuild

Rewrite `SCHEMA.md` and the diagram in the paper's vocabulary.  Update
README, CUSTOMIZE, CONTRIBUTING, WEB_UI and `local.json`.  Do a full
rebuild with a before/after comparison per table, per resource and per
relation type, then a release.

---

## 5. Final decisions (15 Dec, round 3)

These override anything above that says otherwise.

1. **One class, on concepts only.**  Lexemes have none; a lexeme's class
   is read through its senses, which all point to concepts of one class.
   Lexemes stay split by class ("run" noun and "run" verb are two
   lexemes).
2. **No unknowns anywhere in Cygnet.**  There is no `unk` class.  A
   concept's class comes from, in order:
   1. CILI (for an ILI-linked concept);
   2. the source synset's POS;
   3. the majority of its lemmas' POS;
   4. its hyponymy neighbours (its hypernyms' class if they agree, else
      its hyponyms').
   A concept with no class after that is left out, with its senses, and
   logged per source.  In the October build, 66,225 concepts were `UNK`;
   1,859 of them have no lemma with a class either, so step 4 decides
   those, and whatever is left is dropped.
3. **Merged outputs are two separate options, both off by default**:
   * `--with-cyg-xml` writes the merged `cygnet.cyg` from the database;
   * `--with-lmf-xml` writes the merged WN-LMF.
   The exporter is kept and updated for schema v2.
4. **Per-source cleaned LMF files** (the collaborator's downloads) are
   **not** part of the main pipeline or the Cygnet release.  They are an
   optional export, `build.sh --with-clmf`, made only when asked for, and
   never attached to a release by the release workflow.  Their version
   gets a `.clmf` suffix (OEWN `2025+` → `2025+.clmf`) in place of the
   emoji, so they are never confused with the `.cyg` file, whose version
   is the source's own.
5. **`wordnets.toml` becomes a flat list.**  Languages are read from the
   files.  Format:
   ```toml
   [[wordnet]]
   url = "https://en-word.net/static/english-wordnet-2025-plus.xml.gz"

   [[wordnet]]
   url = "https://github.com/kuhumcst/DanNet/releases/download/v2026-10-02/dannet-wn-lmf.xml.gz"
   truncated_suffixes = ["...", "…"]
   ```
   * Optional per-entry keys: `language` (to correct a source's wrong
     code) and `truncated_suffixes`.
   * Multi-lexicon (`mul`) releases are recognised from their contents,
     so no `mul` key is needed.  `--all-languages` keeps working: it
     compares each member's language with the languages of the other
     files.
   * The old by-language format is still read, with a warning, so the
     downstream sites' copies (`sites.toml`, e.g. the Old Javanese
     Wordnet) keep building.
6. **Valid, canonical language codes in every `.cyg`.**  The cleaner
   normalises each code with one rule: BCP 47, with individual languages
   folded into their macrolanguage where that is the usual name.  Today
   the build has `arb`, `cmn-Hans`, `zsm`, `tsn` and `fil` beside the
   `ar`, `zh`, `ms`, `tn` and `tl` used elsewhere.  `ua` → `uk` and `no` →
   `nb` stay as known fixes.  A file whose language cannot be made valid
   fails its cleaning, with a message naming the file.  When the `.cyg`
   files are built, an assertion checks that every language code is at
   the same level of the hierarchy (macrolanguage-normalised base code,
   no individual language beside its macrolanguage, e.g. never `cmn` and
   `zh` together), and the build stops if not.

Settled earlier on 15 Dec: `cconj`; the relation hierarchy with
underspecified types; the relabelling; licences clean in the `.cyg`
files; no emoji.

---

## Phase 0 done (15 Dec)

Items 1, 2 and 4 of Phase 0 are done (the `lib/` import, item 3, is not;
a full rebuild has not been run).  The layout is now:

```
build.sh  run.sh  wordnets.toml  sites.toml  pyproject.toml
README.md  CONTRIBUTING.md  CLAUDE.md  LICENSE  TODO.md (points here)
cygnet_build/          # was cyg/; directions.py was scripts/check_relation_directions.py
cygnet_build/steps/    # 00_check_relation_directions, 01_clean, 02_extract_glosstag,
                       # 03_glosstag_cili, 04_translate, 05_merge, 06_package_lmf (--with-clmf),
                       # 07_lang_codes, 08_arasaac, 09_export (--with-xml)
tools/                 # serve, compile_page, data_files, zenodo_upload, sites, report,
                       # log_summary, wordnet_urls, upload_translations.sh, hooks/
paper/                 # paper_facts, latex_utils, make_table_*, wnmap, db_statistics, trust_report
docs/                  # SCHEMA (+ schema.mmd/.svg), CUSTOMIZE, REPORT, SITES, WEB_UI
docs/history/          # 2026-11-lmf-migration.md (the old TODO.md)
web/  tests/  notes/  data/
```

The per-source cleaned-LMF archives (§5 item 4) are now made only by
`build.sh --with-clmf`, are no longer attached to releases, and a summary
names its archive (`lmfFile`) only in such a build.

---

## Phase 1 done (15 Dec)

Step 1 now writes `bin/cyg/<id>-<version>.cyg` beside each cleaned WN-LMF
file (pass C of `cygnet_build/clean.py`); the merge still reads the LMF.
New: `cygnet_build/relations.toml` + `relations.py`, `docs/cygnet.xsd` +
`docs/CYG_FORMAT.md`, `cygnet_build/format/cyg.py`, `languages.py`,
`licences.py`, `wordnets.py` (the `[[wordnet]]` list; the old format is
read with a warning).  `CHANGED_SUFFIX` is `.clmf`.  Decisions:

- **Class order**: CILI's class, then the synset's POS, then the lemmas'
  majority, then hyponymy neighbours in the file (to a fixed point).  A
  concept without a class is dropped with its senses and counted.
- **Language rule**: known fixes, then `langcodes.standardize_tag(macro=True)`,
  then drop a script equal to the likely script.  So `arb`->`ar`,
  `cmn(-Hans)`->`zh`, `cmn-Hant`->`zh-Hant`, `zsm`->`ms`, `tsn`->`tn`,
  `tl`->`fil`, `kmr`->`ku`, `sh`->`sr-Latn`, `yue-Hant`->`yue`;
  `yue`, `apc`, `ckb`, `pt-BR`, `fa-AF` unchanged.  The build-wide check
  refuses non-canonical codes and an individual language beside its
  macrolanguage (`cmn` + `zh`), but allows varieties beside a bare code
  (`zh` + `zh-Hant`, `fa` + `fa-AF`), as the kinship release needs them.
  A multi-lexicon member with an unusable code (`qgu`, `obj`) is skipped
  as before; any other source with one is an error.  Only the `.cyg`
  files are normalised; the cleaned LMF keeps the source codes.
- **Licences**: the COW licence is named "COW Licence" (permissive,
  WordNet-style).  An unknown value fails `tests/test_licences.py`; at run
  time it is written as given, with a warning and `cyg.unknown_licence`
  in the log.
- **Schema**: Gloss@definiendum and AnnotatedToken@sense have no keyrefs,
  so a gloss-only resource can name another file's concepts.  An
  unlinked synset example is written with `concept=`.  Concept@identifier
  carries a release's `dc:identifier` for cross-release linking (Phase 2).
- **Relations**: cross-class hyponymy is only counted (`cyg.cross_class_hyponymy`),
  not dropped.  Sense-level `similar` is dropped (not in Table 5).
- **Multi-lexicon releases**: recognised from a `language="mul"` lexicon
  among a URL's files (or the old `mul` key).  The concepts lexicon's
  placeholder entries and members' `lexicalized="false"` senses are left
  out of the `.cyg`, as the merge leaves them out.
- **`.cyg` inputs** are validated and copied to `bin/cyg` but not merged
  yet (Phase 2).

## Phase 2a done (2026-12-15)

Decisions made in Phase 2a (merge reads `.cyg`, schema v2):

- **Inputs**: the merge reads `.cyg` files only (`bin/cyg/`); a WN-LMF
  file is refused.  CILI is `bin/cyg/cili.cyg` (Step 1 writes it; Step 3
  rewrites it with the GlossTag annotations; concepts and glosses carry
  `pwn 3.0 <offset>` provenance); the MT glosses are `bin/cyg/mtg.cyg`
  (`release.yml` fetches it, or converts an old `mtg.tsv` with
  `python -m cygnet_build.mtg`).  Merge order: cili, oewn*, mul, others,
  low trust, mtg.  The `cili` and `mtg` resources have no language.
- **Cleaned LMF** is written only with `--with-clmf`; without it Step 1
  removes a stale one.  `scripts/report.py` reads `.cyg` (logs from
  `bin/cygnets_presynth/`).
- **Schema v2** as planned; `relation_types` is filled from the registry
  (rowids in registry order, parents first).  Lexemes are keyed by
  (language, class, forms), so a source entry with senses of two classes
  becomes two lexemes.  `resources.licence` is the short name,
  `licence_url` the URL; `status`, `confidence_score` and `extra` are
  gone.  Provenance tables are named as the DB tables, plus `concept_ids`.
- **Directions**: each relation once, in the registry's direction; a
  symmetric one with `source_rowid < target_rowid`.  A later file's
  reversed duplicate is a conflict (skipped, logged); relation types
  outside the registry are skipped.
- **Cross-class hyponymy** (Phase 1c of Step 5, after the cycle check):
  ILI concepts fixed; Kahn walk from the roots relabels a non-ILI concept
  whose hypernyms all share one other class; remaining cross-class
  `hyponym_of`-family edges removed; senses move to the lexeme of the new
  class; report in `bin/cygnets_presynth/cross_class_hyponymy.json`.  A
  smoke merge of inaf + welsh-cy relabelled nothing (both CILI-based).
- **Web data** unchanged in shape: temporary views `_web_concept_relations`
  / `_web_sense_relations` give both directions under the WN-LMF names
  (`hyponym_of` family as hypernym/hyponym); the inverse of a symmetric
  relation keeps its subtype.  The page's database mode (no static data)
  cannot read v2: those UI tests are skipped until Phase 2b.
- **Exports**: `--with-cyg-xml` (merged `cygnet.cyg`, concept ids
  `cili.<ili>` or `cygnet.<rowid>`) and `--with-lmf-xml` (relType = the
  registry's first `lmf` name, else `other` + `dc:type`; class to the
  WN-LMF 1.4 POS, closed classes as `x`) replace `--with-xml`.
  Cross-language sense relations are not written to the LMF export.
- **Paper facts** renamed `cygnet.synsets/entries/definitions` to
  `cygnet.concepts/lexemes/glosses`.

## Phase 2b-lib done (2026-12-16)

`lib/` (cyg 0.1.0) reads schema 2 only (checks `build_info.schema_version`): `Class` enum and `concept.class_`; relations stored once, with inverses/symmetric read by the library and type subtrees by recursive CTE (`related(type, inverse)`, `relations()`, `hypernyms()`, `meronyms()`, ...); `Gloss.truncated`/`translated_from`; urllib only; tests on a fixture DB whose DDL and relation types are checked against `merge.py`/`relations.toml` (`lib/tests/test_fixture.py`).

## Phase 2b-web done (2026-12-16)

Web data format 2 (`merge.WEB_DATA_FORMAT`, the manifest's `format`) in the
schema 2 vocabulary; the temporary views and `web_pos`/`web_relation_names`
are gone.  Concept and sense records list outgoing (`cr`, `sr`) and incoming
(`ci`, `si`) relations under registry names, a symmetric one outgoing at both
ends; `truncated` marks cut-short glosses; `definitions/` is `glosses/`;
manifest and summary keys renamed (`conceptCount`, `classStats`,
`conceptRelations`, ...).  `web/relations.json` is written from
`relations.toml` by Step 5 (`relations.write_web_relations()`).  The page
reads format 2 and schema 2 SQL (database mode and provenance again tested),
groups relations by top-level relation with each row labelled by its own
relation ("part of", "part or member of", "has part"), lists the UD-style
classes, and marks truncated glosses.  Test wordnet `tests/wordnets/wn-parts.cyg`.

## Phase 5a done (2026-12-16)

Concept view: a core concept is headed "Core concept" (CORE CONCEPT on
screen); no ✪ anywhere.  Search card: lemma and sense index, a thin grey
divider, the concept box; the drop-down sits under the concept box (lined up
with it) and holds pronunciations, the pictogram (only when open), variants,
synonyms, examples, sense relations.  Wordnets table: no CILI row, no hover
box (the name and the row open the summary), licences as their clean names
linked to `licenceUrl` (older data: the address's host), versions as given
(a stale `.🦢` stripped).  Pack reader: a 200 to a Range request is retried
with `cache: 'no-store'`, then the whole part is kept and read from; the
"does not answer HTTP Range requests" message is gone.  Pack parts are at
most 4 MB (`PackLayout.part_bytes`); a UI test reads a site from
`scripts/serve.py --no-range`.  The wn-parts test build has a pronunciation
and a core concept (mouse).

## Phases 3–4 done (2026-12-16)

- **DanNet**: `wordnets.toml` has DanNet v2026-10-02 (`dannet-wn-lmf.xml.gz`,
  lexicon `dn`, the newest release by the GitHub API) with
  `truncated_suffixes = ["...", "…"]`, in place of `omw-da-2.0`.  Cleaned
  alone: 70,445 concepts (6,166 with an ILI), 60,361 lexemes, 77,220 senses,
  60,658 glosses (37,327 truncated, all "…"), 132,800 concept relations;
  dropped `domain_topic` 41,140, `agent` 34,159, `result` 11,735,
  `co_agent_instrument` 11,325, `patient` 829.  Merged with CILI: 218
  concepts relabelled, 40 cross-class edges removed.  54,679 glosses need
  translating.  `paper_facts.NEVER_RELEASED` still leaves `dn` out (the
  paper's build had none).
- **Truncated translations**: a translation of a truncated gloss has
  `truncated="true"` in its `.cyg` and `glosses.truncated = 1`.  The page's
  `glossTruncation()` checks the gloss's own flag first, so such a
  translation shows the "this gloss" note, not the "gloss this translates"
  one, until that function checks `gtf` first.
- **Translations** (`cygnet_build/mtg.py`, Step 4 in every build):
  `bin/cyg/translations/<wordnet id>.cyg.gz`, resource `mtg`, root
  `translates`, `inventory` (16 hex digits of the SHA-256 of the sorted
  distinct `language TAB concept TAB text TAB truncated` lines of the
  source glosses covered, incl. those the model has no translation for) and
  `version` = `MT_MODEL` (`argos-1`); `Gloss@source_text` gives the text
  translated, so a rebuild reuses unchanged ones from the old file (and
  `bin/translated_glosses.jsonl`).  Inventory: non-English, untranslated
  glosses of non-CILI concepts that no source glosses in English (across
  all files).  Without a translator a stale file is pruned and reported;
  `--require-current` makes it fatal.  The release fetches with
  `python -m cygnet_build.mtg fetch`; `scripts/upload_translations.sh`
  uploads the changed files and deletes those of wordnets with nothing to
  translate.  `mtg.cyg`/`mtg.tsv` are gone: the next release has no MT
  glosses until `upload_translations.sh` is run once.  `check-wordnets.yml`
  still compares URLs.

## Phases 6–7 done (2026-12-16)

- **cyg library**: `.github/workflows/lib-tests.yml` (on `lib/**`,
  `cygnet_build/merge.py`, `relations.toml`; Python 3.9–3.14 with the 100%
  coverage gate; ruff check/format and mypy) and `lib-release.yml` (tag
  `cyg-vX.Y.Z`: tests, tag = `__version__` and a dated CHANGELOG heading,
  sdist + wheel, PyPI by Trusted Publishing from the `pypi` environment, a
  GitHub release never marked latest).  `pages.yml` skips `cyg-v` tags;
  the main `pytest` has `testpaths = ["tests"]`; the pre-push hook runs the
  library's tests when `lib/` changes.  `docs/PUBLISHING_CYG.md` has the
  release steps, msuzanne's publisher setup, the `pypi` environment and the
  pointer README for archiving `omwn/cyg`.  `tests/test_lib_publishing.py`
  keeps the pieces in step.
- **Docs**: README (flags, outputs, release workflow, translations, the cyg
  library), CONTRIBUTING (`.cyg` sources, language normalisation,
  relations kept), CUSTOMIZE (schema 2 / format 2 needs a rebuild,
  canonical language codes, `.cyg` as the first product), REPORT, SCHEMA
  (indexes, codes), `schema.mmd` (`translated_from_rowid`), `schema.svg`
  redrawn for schema 2 by a stand-in script (no Node.js here), sites.toml
  policy on schema changes.  `scripts/report.py` reports "Relations Cygnet
  does not keep" and "Concepts with no class" from the cleaning log.
- The full rebuild, the release, the PyPI setup and the downstream work
  are listed in `TODO.md`.

## Phase 5b done (2026-12-16)

The D3 force graph is gone (and the d3 script with it).  `RelationGraph`
in `web/index.html`, a memoised component outside `App`, draws a concept's
relations on the concept view and a sense's under its relations ("Show as
a graph": search-card drop-down and sense view; mounted only when opened).
Groups are the top-level relations and directions of `relations.json`, as
in the text view.  The layout is deterministic and worked out in one
`useMemo` (`relationGraphLayout()`): hypernyms above, hyponyms below in
wrapped rows, wholes right, parts left, other groups in the shorter side
column; edges along trunks and buses, coloured and captioned from the
registry, a symmetric relation drawn once.  12 items a group, then "+N
more" (36 more a click).  Node labels come from the label files read whole
(`conceptLabelNow()`/`ensureConceptLabels()`) or the database; "…" until
then; widths by canvas `measureText`, cached.  Nodes are SVG links with
aria-labels; `+`/`−` adds an item's own hypernyms (hyponyms), reading its
record first and keeping nothing when the read fails.  Tests:
`TestRelationGraph`, `TestRelationGraphOfManyNeighbours` (synthetic
`wn-hub`, 611 neighbours: ~10 ms a render), `TestSenseRelationGraph`.
The concept page has no per-sense drop-down; its sense relations stay in
the text view.

## Phase 5c done (2026-12-16)

Phone layout below 640 px (rules in `web/index.html`'s `<style>`;
`docs/WEB_UI.md`, "Phones and touch screens"): the header is not sticky, the
tabs fill one line (scrolling sideways if they must), the search box sits
beside Help and Settings (the display-language badge is hidden; Settings has
the menu).  Fields are 16 px; primary controls have the class `tap`
(44 × 44 px).  Result cards stack (lemma above the concept box, no divider),
long words wrap (`wrap-anywhere`), pictograms are smaller.  Tables with the
class `rtable` (Wordnets, About's small build, the summary's) become cards,
the Wordnets table with a "Sort by" menu.  The relation graph's box is only
as wide as what is drawn when narrow, and recentres until the reader scrolls
it; hyponym expand handles always show under `(hover: none)`, with a larger
hit circle under `(pointer: coarse)`.  Notes ("(truncated)", "(from …)",
"Core concept", subtypes, the sources' "+N") are `Tip`s: a click or tap opens
a popover, or a bottom sheet on a phone or touch screen; hover previews are
off on touch.  `prefers-reduced-motion` cuts animations and transitions.
Tests: `TestPhone` (fixture `phone_page`, 375 × 812, touch, mobile; every
main view checked for overflow against 375 px, tap sizes, a note opened by a
tap) and `TestReducedMotion`.

## Phase 5d: the graph simulated again; class links; counts (2026-12-16)

The concept and sense graphs (`RelationGraph`) are a continuous force
simulation again, hand-written (`GraphSim`, no D3): every relation type is
drawn, each node labelled with its role ("Hypernym (class)", "Holonym
(part)", "Meronym" for an untyped one; `relRole()`), at most 36 nodes (16 on
a phone), + adds what fits and − removes a node, the simulation cools and
stops and does not run out of view; drag with mouse or finger.  The layout
of Phase 5b (`relationGraphLayout()`) is gone; `docs/WEB_UI.md` describes the
new one.  The class filter's URL parameter is `class=` (no `pos=`, no old
class names).  `merge.NOT_WORDNETS` (CILI, PWN, the translations' `mtg`)
is the one list of resources not counted as wordnets; the Wordnets table
leaves out `mtg`.  Data of an older web-data format and a database of
another schema are refused with a message.  `pages.yml` no longer checks the
manifest's format.  Screenshots: `notes/screenshots/`.

## One translation file, translated in the release (2026-12-16)

Replaces the per-wordnet translation files of "Phases 3–4 done" (Rowan's
design).

- **One file**, `bin/cyg/translations.cyg.gz` (resource `mtg`), the single
  asset of the rolling `translated-glosses` release.  Root: `id="mtg"`,
  `label`, `version` = the model of the run that last wrote it
  (`MT_MODEL`, `argos-1`), `language="en"`, `built_by`.  `translates` and
  `inventory` are gone from the XSD and `cyg.Header`.  Each `Gloss` keeps
  `definiendum`, `translated_from`, `source_text`, `truncated`, and a
  `Provenance resource="mtg" version="<model>"`: the model is per gloss,
  so after a model change a gloss not yet retranslated keeps its old
  translation.
- **Per-gloss tracking**: a translation is reused when (language,
  concept, exact source text) is still a source gloss and its model is
  current; anything else is translated; translations of glosses that have
  gone are dropped.  Without a translator Step 4 writes nothing and only
  reports; the merge's `select_translations()` writes the translations of
  the build's current glosses to
  `bin/cygnets_presynth/translations-selected.cyg.gz`, so a limited build
  merges only its own.
- **Journal** `bin/translated_glosses.jsonl` (append-only, flushed per
  gloss, wins over the file; records without `source_text` are skipped):
  an interrupted run resumes.
- **Options**: `build.sh --retranslate-all` / `04_translate.py
  --retranslate-all` (the file and journal are set aside as `*.bak`; an
  interrupted run resumes without the option), `build.sh
  --translate-budget MINUTES` / `--time-budget MINUTES`.
  `upload_translations.sh [--retranslate-all] [--resume]`.
- **Release**: `release.yml` caches the Argos models, fetches the file,
  runs `build.sh --build-only --translate-only --translate-budget N`
  (inputs `translate_budget`, default 240, and `retranslate_all`),
  uploads the file if its checksum changed (with
  `translations-status.json`, and the URL baseline once complete), then
  builds as before.  `check-wordnets.yml` also reports the last run's
  `pending` count.

### Phase 5d, second round (2026-12-16)

The graph's nodes are now cards like a search result's concept box (word ·
class · gloss, wrapped), all alike; edges carry the relation (coloured,
labelled, arrowed), each relation drawn one way (hyponym → hypernym, whole →
part, else source → target; symmetric without an arrow).  The start node is
removable; − is refused (greyed, explained) when it would cut a node off.
Limits 24 / 10 for the larger nodes.  The sense graph is shown in a sense's
drop-down (and on the sense view) whenever it has sense relations.

### Phase 5d, third round (2026-12-17)

Edges are labelled "X of" and drawn so the label reads along the arrow:
hypernym → hyponym "hypernym of (class)", instance → class "instance of",
part → whole "meronym of (part)", and the sense extensions the other way
("metaphor to"); the list is in `docs/WEB_UI.md`.  + (green) and − (red)
sit together over a node's top right corner: + goes once all neighbours are
shown, − on the last node; a full graph fades +, a node holding another fades
−, and pressing either says why.  No text around the graph, no "Added"
note, no "None" view.  The graph has a fixed shape (16:10, taller than wide
on a phone), zooms (buttons, Ctrl/⌘ + wheel or trackpad pinch, two-finger
pinch, the plain wheel in full screen), pans by dragging the background, and
goes full screen (Fullscreen API, else an overlay).  The text view follows
the relation hierarchy with the same labels, and senses have the Graph/Text
toggle too.  The paper's text has no relation table, so `relations.toml`
(which is stated to be its Table 5) gave the order and hierarchy.

## Glosses, GlossTag keys, resource pages done (2026-12-17)

- **Losing English glosses are provenance.**  An English gloss that loses
  to a better one (`ENGLISH_GLOSS_PRIORITY`) is the kept gloss's
  provenance whatever its text (before, ~1,300 CILI and ~3,100 OEWN
  glosses of another text were dropped), as in other languages; a machine
  translation of another text is still dropped.  The source links show
  them (sources pack and provenance.db).
- **GlossTag keys.**  No guess by lemma and lexicographer file any more
  (927 tokens, many wrong): a key not found by OEWN's id nor by ILI and
  lemma is left out (449,622 of 451,282 tagged words resolve, 99.6%).
  CILI's `superseded_by` would have been the principled route for the
  1,048 "ILI not in OEWN" tokens, but `bin/cili.tsv` supersedes no ILI.
- **Resource pages.**  `write_resource_summaries()` writes a summary for
  every resource; every resource has a page (`#/resource/<code>`, a
  wordnet's `#/wordnet/<code>`): metadata and what it contributes, a
  wordnet's with its coverage, relations and downloads.  CILI, GlossTag,
  `mtg` and PWN are not in the Wordnets table but under it as "Other
  resources".  Screenshots: `notes/screenshots/resource-glosstag-*.png`,
  `wordnets-*.png`.

## gloss_language "labelled"; OPUS-MT for English glosses everywhere (2026-12-17)

- **`gloss_language`** is either `"labelled"` (the source gives every
  Definition a valid `language`; one without, or with an invalid code, is
  an error and the source fails to clean, naming the synset) or a code (the
  language of the Definitions the source leaves unlabelled; a valid label
  always wins).  Step 1 prints per source and language how many glosses
  took their language from the label and how many from `gloss_language`
  (`cyg.gloss_language_from` in the cleaning log).  A survey of
  `bin/raw_wns`: Estonian WordNet, the Hmong Ontology, Open Slovene
  WordNet, OMW Kinship and OMW Pronouns label every Definition and are now
  `"labelled"`; COW (1,324 en / 6,534 unlabelled), Wordnet Bahasa id (272 /
  12,340) and zsm (130 / 1) and wnja (445 / 67,064) keep their code, with
  the counts in a comment.  (The stale `ckbwn.xml` in raw_wns is labelled;
  the KurdNet file the build uses is not.)
- **OPUS-MT** (`cygnet_build/mt_engines.py`,
  `cygnet_build/data/mt_models.toml`): the languages Argos has no model
  for (af, gd, nso, tn, ve, xh, zu) are translated by Helsinki-NLP Marian
  models through transformers on the CPU, each pinned to a commit, all
  Apache-2.0.  A listed language never goes to Argos.  Each translation's
  model is `argos-1` or e.g. `opus-mt-af-en@53646a6a13` (journal `model`,
  Provenance `version`); reuse compares with the language's own model.
  The `mtg` header now has a `url` and a `citation` crediting Argos and
  OPUS-MT (README "Sources and acknowledgements" too).  `translate` extra:
  + transformers, sentencepiece; `release.yml` caches `~/.cache/huggingface`.
- **Argos sentence splitting**: where its stanza splitter cannot load (ms),
  it is replaced by a punctuation splitter instead of the language failing.
- Step 4 ends with "Concepts without an English gloss: N of M" by reason
  (no gloss, no model, CILI, not translated), also in
  `translations-status.json`; `paper_facts.py` has `english_glosses.*`.
- Run on real glosses (CPU, M-series Mac, models cached after the first
  download): 0.4–1.0 s a gloss, ~2 s to load a model; all ~2,860 glosses
  of the seven languages take well under an hour.  Quality is uneven:
  Afrikaans is good; the Bantu models and the Celtic one for Gaelic
  sometimes hallucinate on short glosses (a gd gloss came out as EU
  legislative boilerplate).  Malay now translates with Argos.
- **No PWN resource** (done 2026-12-18): CILI's concepts and glosses are
  attributed to `cili` (version 1.0) with the PWN 3.0 synset id CILI gives
  as their origin (`00001740-a`) as the original id, so `#/search?id=`
  links by that id still work.  `IMPLICIT_RESOURCES` is gone; a resource
  named only in provenance would get a bare row.  `NOT_WORDNETS` is
  `cili`, `glosstag`, `mtg` (merge.py and web/index.html).  The paper
  tooling still leaves out a `pwn` row, which earlier releases' databases
  (the paper's) have.
- **Resource pages at `#/resource/<code>` only** (done 2026-12-18): every
  resource, wordnets included; `#/wordnet/<code>` no longer opens anything.
- **English-gap report counts only concepts the merge keeps** (done
  2026-12-18): Step 4's "Concepts without an English gloss" counted the
  461,792 non-CILI concepts with no gloss at all, which `cascade_delete()`
  leaves out of the DB; it now counts the concepts with a gloss
  (`merge.kept_concepts()`, the cascade's rule): 2 of 407,731 on the real
  build, as in cygnet.db.  The left-out ones are a separate line ("Concepts
  the merge leaves out (no gloss in any language; not English gaps)", by
  wordnet: norwegian-nb 301,768, plwn 67,335, ...), `left_out` in
  `translations-status.json`, `english_glosses.left_out_no_gloss` in the
  paper facts; the `no_gloss` reason is gone.
- **Empty translations fall back to OPUS-MT** (done 2026-12-18): an entry of
  `mt_models.toml` with `fallback = true` (ja: `Helsinki-NLP/opus-mt-ja-en`
  @0770961a39, Apache-2.0) is tried only for a gloss Argos translates as
  nothing, and the gloss records that model (journal, Provenance).  A
  translation with empty text is never reused (old empty journal records
  are retried); a gloss no engine translates counts as failed.  The two
  wnja glosses: 極限に至る -> "To the limit.", 無理矢理起こす -> "I'll force
  you to do it." (the second is wrong: "wake forcibly").
- **Search pictogram, graph and text view, relation labels and colours**
  (done 2026-12-18): a search result's pictogram is back at the right of
  its concept box (no background), part of the box's link, not a link to
  ARASAAC.  The relation graph has no fit button; edges between the same
  two nodes are curves bowed apart, labels apart.  Every relation has its
  own, clearly different colour (relations.toml; the text view's labels
  too), and label/inverse_label pairs that read from either end
  ("hyponym of"/"hypernym of", "part of"/"has part", "metaphor
  of"/"metaphor to"); the text view has no arrows.  The paper tooling no
  longer leaves out a `pwn` row.  Screenshots:
  `notes/screenshots/search-picto-*.png`, `graph-parallel-*.png`,
  `relations-text-labels-*.png`, `relations-text-hypernyms-*.png`.
- **Derivation, pertainyms and sense `similar` kept** (done 2026-12-18):
  WN-LMF `derivation` is a symmetric sense relation `derivation`
  (category morphology) that the cleaner writes as `zero_derivation` (the
  same lemma, ignoring case) or `morphological_derivation`; `pertainym`
  is `pertainym_of` (atomic pertainym_of atom); sense `similar` is kept.
  `similar` reads "similar".  On OEWN 2025+: 37,303 derivation pairs
  (74,606 links, both ways), 9,738 zero, 27,565 morphological; 8,067
  pertainyms.  Concept-level derivation and pertainym stay dropped.
- **Tabs, citations, Data tab, compact results** (done 2026-12-18): the
  browser tab says "Cygnet" (no tagline in web/local.json).  The tabs are
  Browse, About and Data.  The wordnets table and the other resources are a
  card of About (#/wordnets opens it); ARASAAC is one of the other
  resources, with its attribution and licence, not a section.  The
  Publications tab is gone: each resource's page has its citation (its
  reStructuredText rendered), and About's Citation has Maudslay & Bond
  (2026) and Bond & Foster (2013), each with the ACL Anthology's BibTeX
  (2026.lrec-1.628.bib, P13-1133.bib, byte for byte) in a box a click
  copies; Bond & Paik (2012), not in the Anthology, is under "See also".
  Data has the download and the cyg library (PyPI link, an 8-step
  quickstart, tests/test_quickstart.py runs it).  No "Compact results" or
  "Show pronunciation" setting: the results are compact by default (15 px
  text, 6 px between cards, 32 px pictograms), pronunciations always in
  the drop-down.  The merge removes a resource that contributes nothing
  (remove_empty_resources(): cantown-en; on the current data pwn too),
  and paper_facts.py no longer leaves out DanNet.  Screenshots:
  `notes/screenshots/{about,data,resource-omw-fr,search-bank,search-dog-open}-{desktop,phone}.png`.

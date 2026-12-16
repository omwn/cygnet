# Spec divergences: the .cyg format and the database against the paper

2026-12-16.  An audit of the current `.cyg` specification
(`docs/cygnet.xsd`, `docs/CYG_FORMAT.md`) and SQL schema
(`cygnet_build/merge.py`: `SCHEMA`, `PROV_SCHEMA`, `INDEXES`) against the
LREC 2026 paper (Maudslay and Bond) and the schema of its time
(`git show 0b41b9a9:cygnet.xsd`, November 2025; the paper-era database is
documented at `git show 43a50822:conversion_scripts/schema.mmd`).  It
reflects the branch after the changes of the same day: examples belong
to senses only, `concepts.id`, `lexemes.id`, `concepts.core`,
`concepts.arasaac_id`, `senses.sense_number`, no `sense_examples`.

The short version for readers of the format is in `docs/CYG_FORMAT.md`,
"Changes since the LREC 2026 paper".

## 1. The .cyg format against the paper's schema

| Item | Paper (Nov. 2025 XSD, paper §4) | Now | Assessment |
|---|---|---|---|
| Root | `id` (xs:ID), `label`, `version` | adds `language` (required), `licence`, `licence_url`, `url`, `citation`, `email`, `built_by`; `translates`, `inventory` on translation files; `id` NonEmpty | Needed for licensing and the merge; keep. |
| Layer attributes | `requires_concept_layer`, `requires_lexeme_layer`, `requires_sense_layer` (free strings) | gone | Never filled or checked; Table 1's dependencies are implicit in the keyrefs.  Fine. |
| Concept | `id`, `ontological_category` (NOUN, VERB, ADJ, ADV, CONJ, ADP, NREF, UNK), `status`, `superseded_by` | `id`, `class` (17 classes: noun ... phrase, no UNK), `ili`, `identifier` | The paper's "index" is the `id` (now also `concepts.id`).  CILI's `status`/`superseded_by` are not kept anywhere: a superseded ILI is not marked. |
| Lexeme | `id`, `language`, `grammatical_category` (required) | `id`, `language`; no category at all | **The biggest divergence**: the paper's proposal splits POS into a grammatical category on lexemes and an ontological one on concepts.  Only the second survives (as `class`).  A lexeme's category could be restored as an optional attribute from the source's `partOfSpeech`, but then it would be part of a lexeme's identity (see §3). |
| Wordform | `form`; `Script` and `Pronunciation@variety` as members of a `Tag` substitution group | `form`, `@script`; `Pronunciation` with `variety`, `notation`, `phonemic`, `audio` | Flatter and closer to WN-LMF; fine. |
| Sense | `id`, `signifier`, `signified` | same | Same. |
| Gloss | `definiendum` (keyref), `language`, `AnnotatedSentence` required, tokens keyref'd | plain text or `AnnotatedSentence`; `translated_from`, `source_text`, `truncated`; `definiendum` and tokens not keyrefs; language code checked | Cross-file glosses (CILI, translations) need the looser refs; keep. |
| Example | `AnnotatedSentence` (tokens optional) + `Provenance*`; tokens keyref'd | the same, with at least one token (`ExampleSentence`) | Now as the paper describes (class 6: "illustrates one or more senses"). No need for an example `@language` was found: an example's language is its senses' lexemes'. |
| Relation types | sense: `antonym`, `derivation`, `pertainym`, `participle`; concept: `class_hypernym`, `instance_hypernym`, `member/part/substance_meronym`, `opposite`, `causes`, `entails`, `agent_of_action`, ... (22) | the registry (`relations.toml`): `class_hyponym_of`, `part_meronym_of`, ..., a hierarchy of types with parents and `symmetric`, plus `subtype`/`subtype_label` attributes | The names now read in the stored direction (hyponym *of*), which the paper's `class_hypernym` did not say.  The paper's Table 5 hierarchy is in `relation_types.parent_rowid`. |
| Provenance | `resource`, `original_id`, `version`; may nest `Provenance` | empty element, same attributes | Nesting was never used. |
| Ids | `xs:ID` (NCName) | NonEmpty strings | Allows `en:dog`-style lexeme indexes in the export. |
| Keyrefs | `GlossDefiniendumRef`, `GlossAnnotatedTokenSenseRef`, `ExampleAnnotatedTokenSenseRef`, sense and relation refs | `ExampleTokenSenseRef`, sense and relation refs | See Gloss. |

## 2. The database against the paper and the paper-era schema

| Paper era (43a50822) | Now | Note |
|---|---|---|
| `synsets(rowid, ili, pos)` | `concepts(rowid, id, ili, class, core, arasaac_id)` | `id` is the paper's concept index; `core`, `arasaac_id` replace two side tables. |
| `entries(rowid, language_rowid, pos)` | `lexemes(rowid, id, language_rowid)` | No category (see §1); `id` new. |
| `forms(entry_rowid, form, normalized_form, rank)` | `wordforms` (same columns) | |
| — | `pronunciations` | |
| `senses(entry, synset, sense_index)` | `senses(lexeme, concept, sense_number)` + UNIQUE (lexeme, concept) | The paper's "a Sense is a tuple of one lexeme and one concept" is now enforced. |
| `definitions`, `definition_annotations` | `glosses` (+ `translated_from_rowid`, `truncated`), `gloss_annotations` | |
| `examples`, `sense_examples`, `example_annotations` | `examples`, `example_annotations` | `sense_examples` was redundant with the annotations (and allowed examples of no sense). |
| `synset_relations`, `sense_relations`, `relation_types(type)` | `concept_relations`, `sense_relations` (+ `subtype`, `subtype_label`), `relation_types(type, parent_rowid, symmetric)` | |
| — | `resources`, `build_info`, `provenance.db` | The paper counts provenance in its size comparison (Table 5: 38% without it), so the separate database matches the paper's split. |

Paper claims that the build no longer does, or does differently:

* **Transitive relations.**  §5.1 says the merge removes a relation A→C
  when A→B→C exists.  Nothing in `cygnet_build` does this now (no code
  mentions it).  Either restore it (for hyponymy only) or change the
  paper's description in the next version.
* **Missing inverses** are "recovered" in the paper; now a relation is
  stored once in the registry's direction, and an inverse-named one is
  turned round.  Equivalent in effect.
* **Lexeme categories**: see §1.

## 3. Items that are badly designed or redundant

One line each, with a recommendation.

| Item | Problem | Recommendation |
|---|---|---|
| `resources.concept_count`, `sense_count` | Derived from provenance at build time; can drift from the tables and duplicate the wordnet summaries | Drop them; compute from provenance (or keep only in `web/data` summaries). |
| `concept_relations.subtype`, `subtype_label` (and on `sense_relations`) | Free text, mostly NULL, the label in one source language, repeated on every row | Move to a `relation_subtypes(rowid, resource, code, label, language)` lookup referenced by rowid, or to provenance. |
| `senses.sense_number` | Derived (rank by rowid within language, lemma, class), so it changes between builds and is not an identifier | Keep as a display cache, documented as unstable; never use it in links. |
| `wordforms.rank` | `DEFAULT 1` though 0 is the lemma; no uniqueness | `rank INTEGER NOT NULL`, UNIQUE (lexeme_rowid, rank) and (lexeme_rowid, form). |
| `wordforms.normalized_form` | Derived (accent-stripped lowercase), nullable, only a search key | Keep as the search key but NOT NULL; say so in the schema comment. |
| `build_info` | No key, so nothing stops two rows | `CHECK` a single row (e.g. `id INTEGER PRIMARY KEY CHECK (id = 1)`) or make it key/value. |
| `languages.name` | Filled by a later step, English only, nullable | Derive from the code in the page (Intl.DisplayNames / langcodes), or fill at merge time NOT NULL. |
| `glosses.translated_from_rowid` | Named like a row of `glosses` but names a language; the source gloss itself is not linked (`source_text` is not stored) | Rename `translated_from_language_rowid`; optionally store the source gloss rowid. |
| One gloss per (concept, language), one example per text | Merge rules, not constraints | UNIQUE (concept_rowid, language_rowid) on glosses; UNIQUE (example) on examples; UNIQUE (example_rowid, start_offset, end_offset, sense_rowid) on annotations. |
| `concept_relations`, `sense_relations` | No uniqueness on (source, target, type) | UNIQUE index; the merge already dedupes. |
| `concepts.class` | TEXT with no check | `CHECK (class IN (...))` or a `classes` lookup. |
| `pronunciations.pronunciation NOT NULL` | An audio-only pronunciation is stored as `''` | Make it nullable, with `CHECK (pronunciation IS NOT NULL OR audio IS NOT NULL)`. |
| Provenance in a separate database | `item_rowid` is polymorphic (table by name) and names rowids that change between builds; no foreign keys possible | Keep it separate (download size), but key concepts and lexemes by their stable `id` there too, so provenance survives a rebuild. |
| `resources.code` | Not UNIQUE | UNIQUE. |
| `Concept@identifier` | Not kept in the database (only used to join) | Keep it in provenance or a column if the page should show a release's shared key. |
| ARASAAC | The mapping (`data/araasac-ili.json`) gives 18,999 ILI–pictogram pairs for 8,402 ILIs; 3,675 ILIs have more than one (up to 121).  The build always kept the first only, so `concepts.arasaac_id` loses nothing today | If several pictograms are wanted, restore a `pictograms(concept_rowid, arasaac_id, rank)` table. |
| `cyg` library `Lexeme.class_` | A lexeme now has the classes of all its senses | Replace by `classes()` (the next library worker). |

## 4. Stable indexes

* **Concepts**: `concepts.id` (stable: the id the merge joins by).
* **Lexemes**: `lexemes.id`, `<language>:<lemma>`, with `~<hash of
  variants>` when lexemes of the language share the lemma.  It is a
  function of the data, but of *all* the data: when a new wordnet adds a
  lexeme with the same lemma and other variants, a lexeme that had the
  plain index and has variants takes a suffix.  The alternative that never
  changes is to suffix every lexeme that has variants.
* **Senses**: (`lexemes.id`, `concepts.id`) is unique (UNIQUE index on
  the rowid pair), so `<lexeme id>|<concept id>` (e.g.
  `en:dog|cili.i46360`) is a stable sense index, as stable as the lexeme's.
  Not stored; a column would be cheap to add in `finish_lexemes()`.
* **Web links**: the page links concepts as `#/search?concept=<rowid>`.
  Switching to `concepts.id` needs an id → rowid lookup in the static data
  (`ili-index.json` covers `cili.*`; the rest need a new pack or the
  concept packs keyed by id), `encodeURIComponent` on the id, and the old
  numeric form kept as a fallback (an id always contains a `.`, a rowid
  never does).  The page already resolves `#/search?id=<synset id>&wn=`
  through the `ids` pack, which is most of the machinery.

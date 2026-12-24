# Cygnet SQLite Schema (version 3)

The build writes two SQLite databases:

- **`cygnet.db`**: the merged wordnet (served as `cygnet.db.gz`);
- **`provenance.db`**: where each item came from (served as
  `provenance.db.gz`).

Both have a `build_info` table whose `schema_version` is **3**; a reader
(the `cyg` library) checks it first.  The page itself does not read the
databases on the dictionary path: Step 5 also writes the static web data
(`web/data/`: packs, labels, glosses, the relation graph, the summaries),
in the vocabulary of schema 2; see "The static web data" below.

The schema follows the vocabulary of the Cygnet paper and of the `.cyg`
format (`docs/CYG_FORMAT.md`): **concept**, **lexeme**, **wordform**,
**sense**, **gloss**, **example**, **concept relation**, **sense
relation**, **class**.  "Synset" names only a WN-LMF element of a source
file.

The schema is kept small: language codes in a lookup table, and only the
indexes the build and the page need.  Rows join by integer rowids, which
change from build to build; concepts, lexemes and senses also have a
stable text index (`concepts.id`, `lexemes.id`, `senses.id`), and
provenance.db keeps the source ids.

![ER diagram](schema.svg)

The diagram source is in [`schema.mmd`](schema.mmd) (Mermaid format).
To regenerate the SVG after editing:

```sh
npx @mermaid-js/mermaid-cli -i docs/schema.mmd -o docs/schema.svg -b white
```

(The current `schema.svg`, for schema 2, was drawn from `schema.mmd` by a
small stand-in script, as Node.js was not at hand; the command above
replaces it with Mermaid's own layout.)

## Tables

### languages

Lookup table for language codes, referenced by lexemes, glosses and
resources.  `name` is filled in by Step 7.

```sql
CREATE TABLE languages (
    rowid INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE,   -- BCP 47, normalised by the cleaner: "en", "zh", "zh-Hant"
    name  TEXT
);
```

### concepts

A concept is a meaning, shared across languages.  `class` is one of the
classes of `docs/cygnet.xsd` (`noun`, `verb`, `adj`, `adv`, `adp`,
`cconj`, `sconj`, `nref`, `num`, `det`, `propn`, `aux`, `pron`, `part`,
`punct`, `sym`, `phrase`); the class of a concept is the class of the
first file that brings it in (CILI's first), except as "No cross-class
hyponymy" below changes it.

```sql
CREATE TABLE concepts (
    rowid      INTEGER PRIMARY KEY,
    id         TEXT NOT NULL UNIQUE,  -- the Cygnet index: "cili.i85041", "omw-kin.KINx003Abrother"
    ili        TEXT,                  -- bare ILI identifier: "i85041"; NULL for a local concept
    class      TEXT NOT NULL,         -- noun, verb, adj, adv, ...
    core       INTEGER NOT NULL DEFAULT 0,  -- 1 for the OMW core set
    arasaac_id INTEGER                -- its ARASAAC pictogram, if it has one
);
```

`id` is the concept's **Cygnet index** (the paper's "index" of a
concept): its id in the `.cyg` files, by which the merge joins concepts
across files.  It is `cili.<ili>` for a CILI concept, the id of the
shared concept of a multi-lexicon release, or `<resource>.<source synset
id>` for any other (`docs/CYG_FORMAT.md`, "Id formats and scope").  It
depends on the data only, so it is the same in every build.  `ili` is
NULL for a concept with no ILI; a source's `ili=""`, `ili="in"` (a
proposed new ILI) or any value that is not `i` and digits means none (the
cleaner drops and logs it).

`core` is 1 for the 4,960 concepts of the OMW core set (the ILIs in
`cygnet_build/data/wn-core-ili.tab`).  `arasaac_id` is a pictogram of
[ARASAAC](https://arasaac.org) (CC BY-NC-SA 4.0), from
`data/araasac-ili.json` (Step 8, or the merge when the file is there).
The mapping gives several pictograms to many concepts (of 8,402 ILIs,
3,675 have more than one, up to 121); the build keeps the first, as it
always has, so one column is enough.

### lexemes

A lexeme is a word of one language: its language and its wordforms (the
lemma, then the variants in rank order).  **No two lexemes hold the same
data**: the merge unifies lexemes across sources by (language, wordforms),
and after the steps that change wordforms it merges any lexemes that have
become identical (`finish_lexemes()`), with their senses, pronunciations
and provenance.  A lexeme has no class: its senses may have concepts of
several classes (*run* the noun and the verb is one lexeme).

```sql
CREATE TABLE lexemes (
    rowid          INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,  -- the Cygnet index: "en:dog", "en:colour~1a2b3c4d"
    language_rowid INTEGER NOT NULL REFERENCES languages(rowid)
);
```

`id` is the lexeme's **Cygnet index**, made from its data alone:
`<language>:<lemma>` for a lexeme with no variants; for one with
variants, `~` and the first 8 hex digits of the SHA-256 of its variants
(joined by U+001F) follow.  It depends on the lexeme's own data only, so
it is the same in every build, and no other lexeme's arrival changes it:
`en:dog` always means *dog* with no variants.  The build asserts that no
two lexemes have the same index or the same language and wordforms.

### wordforms

The written forms of a lexeme.  Rank 0 is the lemma (citation form);
higher ranks are inflected or variant forms.

```sql
CREATE TABLE wordforms (
    rowid           INTEGER PRIMARY KEY,
    lexeme_rowid    INTEGER NOT NULL REFERENCES lexemes(rowid),
    form            TEXT NOT NULL,     -- "banks"
    normalised_form TEXT,              -- accent-stripped lowercase: "banks"
    rank            INTEGER DEFAULT 1  -- 0 = lemma
);
```

### pronunciations

```sql
CREATE TABLE pronunciations (
    rowid          INTEGER PRIMARY KEY,
    wordform_rowid INTEGER NOT NULL REFERENCES wordforms(rowid),
    variety        TEXT,
    pronunciation  TEXT NOT NULL,
    audio          TEXT
);
```

### senses

A sense pairs a lexeme with a concept: one meaning of a word.  There is
at most one sense per (lexeme, concept), and a unique index enforces it.

```sql
CREATE TABLE senses (
    rowid         INTEGER PRIMARY KEY,
    id            TEXT NOT NULL UNIQUE,  -- en:dog::cili.i46360
    lexeme_rowid  INTEGER NOT NULL REFERENCES lexemes(rowid),
    concept_rowid INTEGER NOT NULL REFERENCES concepts(rowid),
    sense_number  INTEGER DEFAULT 1   -- bank_1 vs bank_2
);
```

`sense_number` is computed per (language, lemma, class) group, so English
"bank" as a noun has numbers 1 to 18 while German "Bank" has 1 to 3.  A
sense's index, `senses.id`, is its lexeme's index and its concept's,
joined by `::`: `en:dog::cili.i46360`, `en:walk~1a2b3c4d::omw-ja.123-n`.
A sense is one lexeme with one concept, so the index is unique, and it is
as stable across builds as the lexeme's.  A concept id never contains
`::`, so split it at the last `::` (a lemma may contain one).  The merge
sets it in `finish_lexemes()`, once no lexeme changes any more.

### glosses

The glosses of a concept, at most one per language.  In English the
kept gloss is GlossTag's, then CILI's, then OEWN's, then any other's
(`merge.ENGLISH_GLOSS_PRIORITY`; of two of the same rank the first merged
wins), whatever the order the files are merged in.  An English gloss that
loses becomes the kept gloss's provenance, whatever its text: a concept
never has two English glosses, and a gloss's provenance names every
source that glosses the concept in English, not only those that give its
text (case and spacing aside, `fold_gloss()`).  The one exception is a
machine translation (`translated_from`) of another text, which is
dropped, as no source's own gloss.  The merge log counts them, per
resource (Step 5), by whether the text was the same.  In another language the
first file to give one wins, and a later gloss only adds its
provenance.

```sql
CREATE TABLE glosses (
    rowid                 INTEGER PRIMARY KEY,
    concept_rowid         INTEGER NOT NULL REFERENCES concepts(rowid),
    language_rowid        INTEGER NOT NULL REFERENCES languages(rowid),
    gloss                 TEXT NOT NULL,
    translated_from_rowid INTEGER REFERENCES languages(rowid),  -- a machine translation, from
    truncated             INTEGER NOT NULL DEFAULT 0            -- 1 if the source cut it short
);
CREATE TABLE gloss_annotations (
    rowid        INTEGER PRIMARY KEY,
    gloss_rowid  INTEGER NOT NULL REFERENCES glosses(rowid),
    start_offset INTEGER NOT NULL,
    end_offset   INTEGER NOT NULL,
    sense_rowid  INTEGER NOT NULL REFERENCES senses(rowid)
);
```

`gloss_annotations` holds the sense annotations of the GlossTag layer's
English glosses (Steps 2–3, `cygnet_build/glosstag.py`,
`bin/cyg/glosstag.cyg`; left out with `--without-glosstag`): a span of
the stored gloss text (`start_offset` and `end_offset` count code
points, the end exclusive) and the OEWN sense its words are tagged with.
A GlossTag gloss is its concept's one English gloss (above).  GlossTag
tags with PWN 3.0 sense keys; Step 3 resolves each to an OEWN sense id
(99.6% of the tagged words; the rest are left out), and the merge resolves the ids to senses once OEWN is
merged (`resolve_pending_annotations()`); an annotation whose sense no
merged file has is dropped.

### examples

Example sentences, each stored once, whatever files and senses bring it.
An example belongs to the senses its annotations name, and to nothing
else: every example has at least one annotation, and there are no
examples of a concept (the cleaner discards a source's example in which
no sense's word is found; `docs/CYG_FORMAT.md`, "Example").

```sql
CREATE TABLE examples (
    rowid   INTEGER PRIMARY KEY,
    example TEXT NOT NULL
);
CREATE TABLE example_annotations (
    rowid         INTEGER PRIMARY KEY,
    example_rowid INTEGER NOT NULL REFERENCES examples(rowid),
    start_offset  INTEGER NOT NULL,
    end_offset    INTEGER NOT NULL,
    sense_rowid   INTEGER NOT NULL REFERENCES senses(rowid)
);
```

An annotation (start, end, sense) marks characters `start` to `end` of
the example as a use of the sense (code points, end exclusive).  The
examples of a sense are those with an annotation of it:

```sql
SELECT DISTINCT e.rowid, e.example FROM examples e
JOIN example_annotations a ON a.example_rowid = e.rowid
WHERE a.sense_rowid = ?;
```

### concept_relations and sense_relations

```sql
CREATE TABLE concept_relations (
    rowid         INTEGER PRIMARY KEY,
    source_rowid  INTEGER NOT NULL REFERENCES concepts(rowid),
    target_rowid  INTEGER NOT NULL REFERENCES concepts(rowid),
    type_rowid    INTEGER NOT NULL REFERENCES relation_types(rowid),
    subtype       TEXT,
    subtype_label TEXT
);
CREATE TABLE sense_relations (
    rowid         INTEGER PRIMARY KEY,
    source_rowid  INTEGER NOT NULL REFERENCES senses(rowid),
    target_rowid  INTEGER NOT NULL REFERENCES senses(rowid),
    type_rowid    INTEGER NOT NULL REFERENCES relation_types(rowid),
    subtype       TEXT,
    subtype_label TEXT
);
```

**Each relation is stored once**, in the direction the relation registry
(`relations.toml`, `cygnet_build/relations.py`) gives it: `dog
class_hyponym_of animal`, never also `animal hypernym dog`.  No inverse
is generated; a query for the other direction reads `target_rowid` (both
columns are indexed).  A relation that a later file gives the other way
round for the same pair is a conflict: it is skipped and recorded in
`relation_conflicts.json`.

**A symmetric relation** (`relation_types.symmetric = 1`: concept
`opposite` and its subtypes, `similar`, `see_also`; sense `antonym`,
`derivation` and their subtypes, `similar`, `see_also`) is stored once, **with the lower rowid as its
source** (`source_rowid < target_rowid`), whichever way the source file
gave it; a query for the relations of X reads both columns.

Only the types of the registry are merged; a source relation outside it
(`other`, `participle`, `domain_*`, ...) is dropped by the cleaner.  A
WN-LMF `derivation` is stored as `zero_derivation` (the two senses'
lexemes have the same lemma, ignoring case) or `morphological_derivation`
(otherwise), the subtypes of `derivation`; `pertainym` as `pertainym_of`
(*atomic* pertainym_of *atom*).  `subtype` / `subtype_label` hold a finer sub-relation the
source gives beyond the type (plWordnet's `dc:type="plwn:56"` and its
`dc:description`); NULL for most relations.

### relation_types

The relation registry, one row per type, parents first.

```sql
CREATE TABLE relation_types (
    rowid        INTEGER PRIMARY KEY,
    type         TEXT NOT NULL UNIQUE,    -- "class_hyponym_of", "antonym"
    parent_rowid INTEGER REFERENCES relation_types(rowid),
    symmetric    INTEGER NOT NULL DEFAULT 0
);
```

`parent_rowid` is the relation a type is a subtype of (`class_hyponym_of`
and `instance_hyponym_of` under `hyponym_of`; `part_meronym_of` under
`meronym_of`): a query for a type covers the types below it.

### resources

One row per contributing resource, from its `.cyg` header: the wordnets,
CILI (`cili`) and the machine-translated glosses (`mtg`).  CILI and `mtg`
are the build's own bookkeeping and have no language.  A resource named
in provenance that no header describes gets a bare row of its own (there
is none in a normal build).

```sql
CREATE TABLE resources (
    rowid          INTEGER PRIMARY KEY,
    code           TEXT NOT NULL,     -- "oewn", "omw-arb"
    version        TEXT,              -- the .cyg header's version: "2025", "2.0"
    label          TEXT,              -- "Open English Wordnet"
    language_rowid INTEGER REFERENCES languages(rowid),
    url            TEXT,
    citation       TEXT,
    licence        TEXT,              -- a short name: "CC BY 4.0"
    licence_url    TEXT,              -- "https://creativecommons.org/licenses/by/4.0/"
    email          TEXT,
    concept_count  INTEGER,
    sense_count    INTEGER
);
```

### build_info

```sql
CREATE TABLE build_info (
    version        TEXT NOT NULL,      -- the build: "20261215093000"
    schema_version INTEGER NOT NULL    -- 3
);
```

Schema 3 differs from schema 2 only in spelling, which is now British:
the column `wordforms.normalized_form` is `normalised_form` (its index
`idx_wordforms_normalised`), and the relation types `generalization_of` and
`specialization_of` are `generalisation_of` and `specialisation_of`.

## No cross-class hyponymy

A hyponymy relation (`hyponym_of` and its subtypes) joins two concepts of
one class.  After the cycles are broken, the merge
(`MergeBuilder.remove_cross_class_hyponymy()`, the Cygnet paper's
section 5.1):

1. keeps the class of every concept with an ILI: CILI is the reference;
2. walks the hierarchy from its roots down, and gives a concept without an
   ILI whose hypernyms all have one class, other than its own, that class
   (a chain of such concepts is relabelled in one pass);
3. removes every hyponymy relation that still joins two classes.

A lexeme has no class, so a relabelled concept's senses stay with their
lexemes.

Every relabelling and removal is logged, and written by resource to
`bin/cygnets_presynth/cross_class_hyponymy.json`:
`{resource: {"relabelled": [{"concept", "from", "to"}], "removed":
[{"source", "type", "target", "classes", "ids"}]}}`.  A removed relation's
`ids` are `{resource: {"source": [ids], "target": [ids]}}`: for every
resource that has both its concepts, the ids they have there (its source's
synset ids), so that Step 6 can remove each source's copy of the relation
from its cleaned WN-LMF file.


## No transitive hyponymy

The hierarchy is then reduced, as the Cygnet paper says (section 4): "if
concept A is connected to B, and B is connected to C, then if an edge
exists directly from A to C we remove it"
(`MergeBuilder.remove_transitive_hyponymy()`).  It runs after the cycles
are broken, the cross-class relations removed and the concepts without a
gloss left out, so that no path through something removed later justifies
removing a direct relation.

The hyponymy family (`hyponym_of`, `class_hyponym_of`,
`instance_hyponym_of`) is reduced as one graph: a relation of any of the
three types goes when a longer path of relations of any of the three types
joins its two concepts (A `instance_hyponym_of` B, B `class_hyponym_of` C
makes a direct A–C relation of either type redundant), and every row
joining the pair goes.  In a DAG the transitive reduction is unique and
keeps every concept's ancestors.  The search starts only from concepts
with two or more hypernyms, walking up from them, and goes no higher than
the depth (longest path from a root) of their shallowest hypernym.

Each removal is logged and recorded in `bin/relation_conflicts.json`
under `transitive`: `{"resource_id", "src", "rel", "tgt", "chain",
"within_resource", "src_ids", "tgt_ids"}`, where `chain` is the longer
path, and `within_resource` says whether the stating wordnet's own
hyponymy relations give a longer path (otherwise the relation is
redundant only with another wordnet's).  The merge keeps the provenance
of a relation stated by several wordnets only for the first, so this is a
lower bound.

## Indexes

| Index | Column(s) | Purpose |
|---|---|---|
| `idx_wordforms_normalised` | `wordforms.normalised_form` | Word search |
| `idx_wordforms_lexeme` | `wordforms.lexeme_rowid` | Wordforms of a lexeme |
| `idx_wordforms_lower` | `LOWER(form), rank, lexeme_rowid` | Build only (case variants, sense numbers): dropped before the database is written |
| (automatic) | `concepts.id`, `lexemes.id`, `senses.id` | The UNIQUE indexes: a concept, lexeme or sense by its Cygnet index |
| `idx_senses_lexeme_concept` | `senses.lexeme_rowid, concept_rowid` | UNIQUE: one sense per lexeme and concept; senses of a lexeme |
| `idx_senses_concept` | `senses.concept_rowid` | Senses of a concept |
| `idx_glosses_concept` | `glosses.concept_rowid` | Glosses of a concept |
| `idx_concept_relations_source`, `_target` | `concept_relations.source_rowid`, `target_rowid` | Relations from and to a concept |
| `idx_sense_relations_source`, `_target` | `sense_relations.source_rowid`, `target_rowid` | Relations from and to a sense |
| `idx_example_annotations_example`, `_sense` | `example_annotations` | Annotations of an example, uses of a sense |
| `idx_gloss_annotations_gloss`, `_sense` | `gloss_annotations` | The same for glosses |
| `idx_pronunciations_wordform` | `pronunciations.wordform_rowid` | Pronunciations of a wordform |

## Example queries

```sql
-- The English senses of "bank"
SELECT s.rowid, f.form, c.class, s.sense_number
FROM wordforms f
JOIN lexemes x ON x.rowid = f.lexeme_rowid
JOIN languages l ON l.rowid = x.language_rowid
JOIN senses s ON s.lexeme_rowid = x.rowid
JOIN concepts c ON c.rowid = s.concept_rowid
WHERE f.normalised_form = 'bank' AND l.code = 'en';

-- A concept by its index, which is the same in every build
SELECT rowid, ili, class FROM concepts WHERE id = 'cili.i35545';

-- The glosses of a concept
SELECT l.code, g.gloss
FROM glosses g JOIN languages l ON l.rowid = g.language_rowid
WHERE g.concept_rowid = 35549 ORDER BY l.code;

-- Every hypernym of a concept: its hyponym_of relations, subtypes included
SELECT r.target_rowid, t.type
FROM concept_relations r JOIN relation_types t ON t.rowid = r.type_rowid
WHERE r.source_rowid = 35549
  AND (t.type = 'hyponym_of' OR t.parent_rowid =
       (SELECT rowid FROM relation_types WHERE type = 'hyponym_of'));

-- The hyponyms of the same concept: the same relations, read the other way
SELECT r.source_rowid FROM concept_relations r
JOIN relation_types t ON t.rowid = r.type_rowid
WHERE r.target_rowid = 35549 AND t.type LIKE '%hyponym_of';

-- The antonyms of a sense (symmetric: stored once, either column)
SELECT CASE WHEN r.source_rowid = 127932 THEN r.target_rowid ELSE r.source_rowid END
FROM sense_relations r JOIN relation_types t ON t.rowid = r.type_rowid
WHERE t.type = 'antonym' AND 127932 IN (r.source_rowid, r.target_rowid);
```

---

## Provenance database (`provenance.db`)

Which resource each merged item came from.  It has no foreign keys into
`cygnet.db`: `item_rowid` is the rowid of the item in the table
`prov_tables` names.

```sql
CREATE TABLE prov_resources (
    rowid INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE    -- resources.code: "oewn", "cili", ...
);
CREATE TABLE prov_tables (
    rowid INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE    -- "concepts", "lexemes", "senses", "glosses",
                                  -- "examples", "concept_relations",
                                  -- "sense_relations", "concept_ids"
);
CREATE TABLE provenance (
    rowid          INTEGER PRIMARY KEY,
    table_rowid    INTEGER NOT NULL REFERENCES prov_tables(rowid),
    item_rowid     INTEGER NOT NULL,
    resource_rowid INTEGER NOT NULL REFERENCES prov_resources(rowid),
    version        TEXT,          -- the resource's version: "2025", "3.0"
    original_id    TEXT           -- the item's id there: "oewn-00001234-n"
);
CREATE INDEX idx_provenance_lookup ON provenance(table_rowid, item_rowid);
CREATE TABLE build_info (version TEXT NOT NULL, schema_version INTEGER NOT NULL);
```

An item merged from several resources has one row per resource.  The
names are the `cygnet.db` tables, and `concept_ids`: a concept's
`concepts` rows name the resource that brought it in, with its own id for
it; each other resource with the same concept (the same ILI, say) has a
`concept_ids` row with its id.  The two together give every source id of
a concept.  CILI's concepts and glosses are attributed to `cili`, with
the PWN 3.0 synset id the CILI release gives as their origin
(`00001740-a`) as the original id.

```sql
-- Which resources have the concept with rowid 35549?
SELECT pr.code, p.version, p.original_id
FROM provenance p
JOIN prov_tables pt ON pt.rowid = p.table_rowid
JOIN prov_resources pr ON pr.rowid = p.resource_rowid
WHERE pt.name IN ('concepts', 'concept_ids') AND p.item_rowid = 35549;
```

---

## The static web data

The page reads precomputed files, not the databases (`web/data/`, written
by Step 5: the concept, search, sense-index, source and id packs, the
labels and glosses by language, the relation graph, the manifest, and
`web/summaries/`), and `web/relations.json`, the relation registry as the
page reads it (`relations.write_web_relations()`).  The manifest's
`format` is the web-data format, **2** (`merge.WEB_DATA_FORMAT`); a page
that reads another format loads the database instead.  The records use
the names of this schema:

- a class is the class name (`noun`, `num`, `propn`, ...);
- a relation has its registry name (`class_hyponym_of`,
  `part_meronym_of`, ...) and is stored once, as in the tables: a concept
  or sense record lists the relations it is the source of (`cr`, `sr`)
  and those it is the target of (`ci`, `si`), and a symmetric relation is
  listed as outgoing at both ends; the page reads an incoming relation
  with its inverse label;
- a gloss the source cut short is listed in the concept record's
  `truncated`;
- the manifest's resources and counts, and the summaries, use `concept`,
  `sense`, `gloss` and `class` in their keys (`conceptCount`,
  `classStats`, `glossCount`, `conceptRelations`, ...).

`docs/WEB_UI.md` lists every record's fields.

---

## The intermediate files

### `bin/cyg/`: what the merge reads

The merge (Step 5, `05_merge.py`, `cygnet_build/merge.py`) reads `.cyg`
files only (`docs/CYG_FORMAT.md`), all from `bin/cyg/`:

| File | Written by | Content |
|---|---|---|
| `<lexicon id>-<version>.cyg` | Step 1 | One source lexicon, cleaned (`cygnet_build/clean.py`); a source given as `.cyg` is validated and copied as it is |
| `manifest.txt` | Step 1 | The files this build planned, after a line naming the cleaner version; Step 5 ignores any other `.cyg` file there |
| `cili.cyg` | Step 1 | The CILI release (`bin/cili.tsv`): a concept and an English gloss per ILI, attributed to CILI with its PWN 3.0 origin as the original id |
| `glosstag.cyg` | Step 3 (unless `--without-glosstag`) | The GlossTag layer (resource `glosstag`, not a wordnet): the sense-tagged English gloss of each PWN 3.0 concept, its tagged words naming OEWN senses (`cygnet_build/glosstag.py`) |
| `translations.cyg.gz` | Fetched from the `translated-glosses` release; Step 4 compares it with the glosses, and brings it up to date with `--with-translate` | The machine-translated glosses of every wordnet (resource `mtg`): English translations of the glosses of concepts without an English gloss, each with `translated_from`, `source_text` and `truncated`, and the MT model in its `Provenance` (`cygnet_build/mtg.py`).  The merge reads only the translations whose source gloss (concept, language, text) is in this build, which Step 5 writes to `bin/cygnets_presynth/translations-selected.cyg.gz` |
| `translations-status.json` | Step 4 | How many glosses have a translation, were translated or reused, are left for a later run (`pending`), or are in a language the model cannot translate, in all and per wordnet |

The merge order: `cili.cyg`, `glosstag.cyg`, OEWN, the `mul` concepts files, the other
wordnets, the low-trust ones, then the translations.

A machine translation of a truncated gloss is itself marked truncated
(`glosses.truncated = 1`), and its `translated_from_rowid` names the
language of the gloss it translates.

### `bin/cygnets_presynth/`: logs and configuration

| File | Written by | Content |
|---|---|---|
| `<stem>_log.json` | Step 1 | What the cleaner changed or dropped, and why; read by `scripts/report.py` and `scripts/log_summary.py`. With `--with-lmf`, also whether the cleaned WN-LMF file is valid against the WN-LMF 1.4 DTD: `dtd` has `valid`, the number of `errors` (libxml2 reports no more than about 100) and the `first` ten messages |
| `<lexicon id>-<version>.xml` | Step 1, only with `--with-lmf` | The cleaned WN-LMF file (below) |
| `manifest.txt` | Step 1 | As in `bin/cyg/`, for the cleaned WN-LMF files |
| `sources.json` | Step 1 | Where each cleaned file came from, by lexicon id: the wordnets.toml URL, the stem of its supporting files in `bin/raw_wns/extras/`, the concepts lexicon a release member Requires, and the `publications` wordnets.toml gives; Step 6 packages from it, and Step 5 puts the URL and the publications in the summaries and the manifest (not in the databases) |
| `relation_direction_swaps.json` | Step 0 | Relation types whose direction a source has systematically reversed, by lexicon id; the cleaner swaps them |
| `cross_class_hyponymy.json` | Step 5 | The relabellings and removals of "No cross-class hyponymy", by resource; Step 6 reads the removals |

`bin/relation_conflicts.json` (Step 5) lists the relations skipped as
reversed duplicates, the edges removed to break cycles, and those removed
as transitive (`transitive`, see "No transitive hyponymy").  A removed
cycle-closing or transitive relation, and a skipped reversed hyponymy relation, carry
`src_ids` and `tgt_ids`: the synset ids its concepts have in the source
that stated it, for Step 6.

### Concepts across files

A concept with an ILI is unified across files by it (`cili.<ili>`).  One
without becomes a local concept keyed `<lexicon id>.<synset id>`.  A
multi-lexicon release (a concepts file, `language="mul"`, whose concepts
carry the glosses and ILIs, and member files whose concepts carry the
same `identifier`) shares a concept per identifier: the members' concepts
join the concepts file's.  A wordnet outside the release that names the
same identifiers joins them too.

The merge then does only the cross-wordnet work: lexemes are unified by
(language, class, wordforms) and case variants merged; one gloss per
(concept, language) is kept (in English GlossTag's, then CILI's, then
OEWN's); cross-file duplicates are dropped, a relation
that contradicts one already merged is recorded in
`relation_conflicts.json` and skipped, an edge that would close a
hyponymy cycle is removed, cross-class hyponymy is removed as above, and
then transitive hyponymy.
Provenance takes the resource and version from the `.cyg` header and the
original id from each record's `Provenance`.

### The cleaned WN-LMF files (`--with-lmf`)

Only with `build.sh --with-lmf`, Step 1 also writes each source as the
best WN-LMF 1.4 file it can make of it, `<lexicon id>-<version>.xml`,
which loads in the `wn` library, validates against the DTD, and can be
sent upstream as the wordnet with the fixes applied.  The merge does not
read it; Step 6 finishes it into `bin/lmf/` (below).  A cleaned file is the source edited, not rebuilt: anything the cleaner has
no opinion on passes through (`status`, `confidenceScore`, `dc:*`, `Tag`,
`Count`, `SyntacticBehaviour`, existing notes).  A file the cleaner changed
gets `.cyg-lmf` appended to `Lexicon@version` and a `note` on the Lexicon naming
its log; a file it did not change is copied byte for byte under the
upstream version.  The passes, in order:

1. **metadata** — the language code fixed or overridden from
   `wordnets.toml` and made canonical, as in the `.cyg` file
   (`cmn-Hans` → `zh`); the licence written as its clean URL, with its
   name in `dc:rights` where the URL replaces what the source wrote
   (`CC BY 4.0` → `https://creativecommons.org/licenses/by/4.0/`), known
   licence errors corrected; the header attributes `wn` requires present;
2. **text** — NFC, whitespace collapsed, double-encoded HTML entities
   decoded, blank Definitions and Examples removed; every Definition
   carries `language` (an English definition in a non-English wordnet is
   marked `language="en"`, and the merge drops it in favour of CILI's);
3. **structure** — a synset with no part of speech, `u`, or a code
   WN-LMF does not have gets one inferred from its concept's class,
   decided as for the `.cyg` file (CILI's, else its lemmas', else its
   hyponymy neighbours'); an entry with none gets its synsets' when they
   agree on a class.  A part of speech the source gives is kept, `s`
   included, even where the concept's class differs: the class names of
   the `.cyg` file and the merge's relabellings are not carried into the
   WN-LMF file.  A synset with no class is left out with its senses, as
   in the `.cyg` file; entries without a lemma (or left with no sense)
   and senses whose synset is missing are dropped;
4. **dedup and trimming** — entries with the same written forms are merged
   (the dropped ids listed in `note="merged=id …"`), duplicate senses
   collapsed, low-confidence elements dropped, repeated or unknown ILIs
   cleared, a `mul` member's ILIs filled in from its concepts lexicon;
5. **relations** — stored in the forward direction only (`hypernym`,
   `mero_*`, `causes`, `entails`, …), symmetric relations once; duplicates,
   self-loops and dangling targets removed; directions swapped where
   Step 0 found them reversed.  The source's relation types are kept:
   none is renamed or dropped;
6. **examples** — a synset-level `Example` moves under the `Sense` whose
   word it contains, the word's span in `note="offsets=start,end"`; one
   whose sense could not be located stays under the Synset.

The `note` attribute carries machine-readable keys as `key=value` pairs
separated by spaces: `offsets=start,end[;start,end…]` on an Example,
`merged=id …` on an entry that absorbed others, and `translated_from=xx` on
a Definition that is a machine translation.  A relation type outside the
DTD's enumeration is written as `relType="other"` with the type in
`dc:type`; a finer sub-type keeps `dc:type` and its label in
`dc:description`, which the DB stores as `subtype` / `subtype_label`.

### The finished WN-LMF files (`bin/lmf/`)

Some fixes are known only after the merge.  Only with `build.sh
--with-lmf`, Step 6 (`06_package_lmf.py`, `cygnet_build/lmf_fix.py`)
removes from each cleaned file the hyponymy relations (any `SynsetRelation`
whose type the relation registry maps into `hyponym_of`: `hypernym`,
`hyponym`, `instance_hypernym`, …) that the merge removed:

- those joining concepts of two classes (`removed[].ids` in
  `cross_class_hyponymy.json`, so every source that states the relation
  loses its copy);
- those closing a cycle, and those skipped as the reverse of an earlier
  wordnet's (`src_ids`/`tgt_ids` in `bin/relation_conflicts.json`, from the
  source that stated them);
- then the file's own transitive ones: a hyponymy relation whose two
  synsets a longer hyponymy path of the file itself also joins, once the
  relations above are out.  The merge reduces the combined graph of every
  wordnet, but a file loses only what is redundant within it: a relation
  redundant only through another wordnet's relations stays in the file.

Nothing else changes: no relation type is renamed or dropped, and synsets
and entries keep their part of speech.  A file this changes gets the
`.cyg-lmf` version suffix if it has none, and a member's `Requires` follows
its concepts lexicon's version.  The finished files go to
`bin/lmf/<lexicon id>-<version>.xml`, each with its log (the cleaning log
plus `merge_fixes`, what Step 6 removed); a file whose finished form is
unchanged keeps its time, and files of wordnets no longer built are removed.
`scripts/build_lmf.sh` builds them, with the merged `cygnet.xml`, in one
command.

### The download archives (`web/lmf/`)

Then Step 6 (`cygnet_build/package.py`) packages each finished file
as `<id>-<version>.tar.gz`: the file, its `_log.json`, and the
`citation.bib`, `README` and `LICENSE` its source archive came with (kept
by the download step in `bin/raw_wns/extras/<url stem>/`); a release
without a `citation.bib` gets one made from the Lexicon header, and a
member of a multi-lexicon release also carries the concepts lexicon it
Requires.  An archive whose wordnet is no longer in `sources.json` (dropped
from the configuration, or re-versioned) is removed, so the directory
holds only this build's archives.  The archives are not attached to a
Cygnet release.  A wordnet's summary page links to the original release,
and to its archive only when the summary names one (`lmfFile`, written by
Step 5 only with `--with-lmf`).

### The exports (`--with-cyg-xml`, `--with-lmf-xml`)

Both off by default, Step 9 (`09_export.py`, `cygnet_build/export.py`)
writes the merged database back out:

- `--with-cyg-xml`: `cygnet.cyg`, the whole database as one `.cyg` file,
  validated against `docs/cygnet.xsd`.  Concepts and lexemes are written
  under their Cygnet index (`concepts.id`, `lexemes.id`, `senses.id`);
  each relation is written once,
  as stored, and every record carries its provenance.
- `--with-lmf-xml`: WN-LMF 1.4, `cygnet.xml` with every contributing
  source in `dc:source` as space-separated `resource:version:original_id`
  tokens, and `cygnet_small.xml` without them.  The file is a
  multi-lexicon release of the kind the pipeline merges: a concepts
  lexicon `cygnet` (language `mul`) holds every concept once, with its
  glosses in every language and its relations, and one lexicon
  `cygnet-<lang>` per language, which `Requires` it, holds that language's
  lexemes and senses.  Every concept's synsets carry its Cygnet index
  (`concepts.id`) in `dc:identifier`, and every entry and sense its
  own (`lexemes.id`, `senses.id`); their WN-LMF ids, which must be XML
  names, are made from rowids.  Each relation is written once, as
  stored, under the first of its registry `lmf` names (`class_hyponym_of`
  as `hypernym`, `part_meronym_of` as `holo_part`); one with none
  (`hyponym_of`, `specialisation_of`, ...) as `relType="other"` with its
  name in `dc:type`.  A class becomes the WN-LMF 1.4 part of speech (a
  closed class without a letter of its own is `x`).  Each Lexicon is
  validated against the DTD as a document of its own, because libxml2
  reports spurious duplicate IDs past about a million of them.

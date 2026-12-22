# Changelog

cyg is a beta: its API may change between minor versions, without a
deprecation period.  Every breaking change is listed here.

## 0.1.1 (2026-12-22)

Reads Cygnet databases of **schema version 3** only (release
2026.12.22 and later); for schema 2, use cyg 0.1.0.  Breaking changes, without
aliases:

- **No rowids.**  The `id` property of `Concept`, `Lexeme`, `Sense` and
  `Wordform` is gone: it was the database rowid, which differs between
  builds.  An item's identifier is its `index` (`db.concept(index)`,
  `db.lexeme(index)`, `db.sense(index)`).  `repr()` shows the index:
  `Concept('cili.i46360', pos='noun')`, `Lexeme('en:dog')`,
  `Sense('en:dog::cili.i46360')`.
- **British spelling** throughout:
  - the `normalized=` argument of `concepts()`, `senses()` and
    `lexemes()` → `normalised=`;
  - `Wordform.normalized_form` → `Wordform.normalised_form`;
  - `Sense.generalization_of()`, `generalizations()`,
    `specialization_of()`, `specializations()` →
    `generalisation_of()`, `generalisations()`, `specialisation_of()`,
    `specialisations()`, and the relation types they read are
    `generalisation_of` and `specialisation_of` (schema 3's names).

## 0.1.0 (2026-12-19)

The first release since the 0.0.1 betas, and the first that reads
Cygnet databases of **schema version 2**.  It breaks code written for
0.0.1b1.  The changes were made in two rounds, both listed here: the
second comes first, and changes some of what the first introduced (it
makes several of the first round's methods properties, and renames
`class_` back to `pos`).  Coming from 0.0.1b1, read both.

### Second round: properties and methods, lookups and searches

One rule now decides whether a member is a property or a
method (README, "API conventions").  **Properties** are single values
about the item that take no arguments; **methods** return other items or
collections, or take arguments.  There are no compatibility aliases.

- These methods are now properties (drop the parentheses):
  - `Concept.index()`, `Concept.is_core()` → `concept.index`, `concept.is_core`
  - `Sense.index()`, `Sense.lang()`, `Sense.lemma()` → `sense.index`,
    `sense.lang`, `sense.lemma`
  - `Lexeme.index()`, `Lexeme.lang()`, `Lexeme.lemma()` → `lexeme.index`,
    `lexeme.lang`, `lexeme.lemma`
  - `AnnotatedString.text()`, `AnnotatedString.lang()` (so also on `Gloss`
    and examples) → `.text`, `.lang`
  - `Cygnet.release()` → `db.release`
  - `Storage.current_release()` → `Storage.release`
- Unchanged: the members that were properties already (`id`, `ili`,
  `truncated`, `translated_from`, `form`, `normalized_form`, `rank`,
  `is_lemma`, `db_path`, `build_version`, `schema_version`) and every
  method that returns items or collections or takes arguments.
- **Renamed** (breaking):
  - `class_` → `pos` on `Concept` and `Sense`; the `class_=` argument of
    `concepts()`, `senses()` and `lexemes()` → `pos=`.  The enum keeps its
    name, `Class`.  An invalid value says `Invalid pos ...`.  `repr()` of a
    concept shows `pos=`.
  - `Sense.sense_index` → `Sense.sense_number` (the column's name).
  - `Lexeme.class_` (the class of its first sense) is removed:
    `Lexeme.poses()` gives the classes of all its senses, each once, in
    sense order.
- **`Sense.index`** is now `"<lexeme index>::<concept index>"`
  (`"en:dog::cili.i46360"`), the same in every build: `senses.id` where the
  database stores it, else made from the two.  It was the rowid as a string.
- **`Cygnet.concept(index)`** takes a concept's index (`"cili.i46360"`,
  `"<wordnet>.<id>"`) as well as an ILI (`"i46360"`).
- New lookups: `Cygnet.lexeme(index)` and `Cygnet.sense(index)` (split at
  the last `::`).
- New search arguments of `concepts()`, `senses()` and `lexemes()`,
  keyword-only: `pattern=` (wildcards `*` and `?`, as the site),
  `normalized=True` (ignore case and accents, through `normalized_form`, as
  the site); and `core=` on `concepts()` (`core=True`: the core concepts).
- New searches: `Cygnet.glosses(contains, langs=None)` (the site's `def:`)
  and `Cygnet.examples(contains, langs=None)`, both ignoring ASCII case;
  `Gloss.concept()`.
- New relation shortcuts, so that every registry type has one, and every
  asymmetric type one each way: `gradable_opposites()`,
  `complementary_opposites()`, `converse_opposites()`, `value_of()`,
  `values()`, `state_of()`, `states()`, `distinguished_by()`,
  `distinguishes()`, `subevent_of()`, `subevents()`, `classifier_of()`,
  `classified_by()`, `restrictor_of()`, `restricted_by()` on concepts;
  `gradable_antonyms()`, `complementary_antonyms()`, `converse_antonyms()`,
  `extension_of()`, `extensions()`, `metaphor_of()`, `metaphors()`,
  `metonym_of()`, `metonyms()`, `synecdoche_of()`, `synecdoches()`,
  `generalization_of()`, `generalizations()`, `specialization_of()`,
  `specializations()` on senses.  Their docstrings name their type.
- New sense relation types from the build, with their shortcuts:
  `similar` (`Sense.similar()`), `derivation` with its subtypes
  `zero_derivation` (the same lemma, ignoring case) and
  `morphological_derivation` (`derivations()`, `zero_derivations()`,
  `morphological_derivations()`; all symmetric), and `pertainym_of`
  (`pertainym_of()`, `pertainyms()`).
- **Faster searches**: exact, prefix and wildcard searches on forms read the
  index on `wordforms.normalized_form` (they scanned every wordform).
- **Fewer queries**: `relations()`, `related()` and the shortcuts read their
  targets in one query; `Lexeme.concepts()`, `Gloss.sense_offsets()` and
  `Sense.examples()` in one; `Sense.lemma`, `Sense.pos`, `Sense.index`,
  `Concept.is_core` and `Concept.pictograms()` run none.  Results are the
  same, except that a relation to a missing item is skipped (it raised
  `LookupError`).
- **The release check** (`Cygnet()` with the cache directory) runs at most
  once a day (the time is kept in `<cache>/cyg/last-update-check`), with a
  5-second timeout, and not at all with `CYG_NO_UPDATE_CHECK=1`.  Offline,
  or on a failure, the cached release is used.
- New: `cyg.prune_cache(keep=1)` removes old releases from the cache
  directory, never the one `Cygnet()` opens.
- A download is checked against the SHA-256 digest GitHub gives for the
  release asset, when it gives one, before it replaces anything.
- The README and the changelog say that cyg is a beta.
- Schema 2 as finally released: an example belongs to the senses its
  annotations name (no `sense_examples` table), so every example has at
  least one annotation, and `Sense.examples()` gives the examples with an
  annotation of the sense, each with all its annotations (an example
  shared by several senses has the tokens of each).  `is_core` and
  `pictograms()` read the `concepts` table's `core` and `arasaac_id`
  columns; a concept has at most one pictogram.
- `Concept.index` is the concept's Cygnet index, stable across builds
  (`concepts.id`: `"cili.i46360"`, or for a concept without an ILI its
  wordnet's id), never `None`; it was the ILI.  `Lexeme.index` is the
  lexeme's index (`lexemes.id`: `"en:cat"`, with `~` and a hash of the
  variants if it has any); it was the
  rowid.  A lexeme is no longer split by class: its senses may have
  concepts of several classes (see `Lexeme.poses()` above).  The senses'
  number is read from `senses.sense_number`.
- The package ships a `py.typed` marker, so type checkers use its annotations.

### First round: schema 2 and the Cygnet paper's vocabulary

cyg now reads Cygnet databases of **schema version 2**
only (releases from December 2026 on), and uses the Cygnet paper's
vocabulary throughout.

- **Schema 2.**  Opening a database checks `build_info.schema_version` and
  raises `DatabaseError` for any other version.  Tables: `concepts`,
  `lexemes`, `wordforms`, `senses`, `glosses`, `concept_relations`, ...
- **Classes.**  `POS` is replaced by the `Class` enum (str-valued: `noun`,
  `verb`, `adj`, `adv`, `adp`, `cconj`, `sconj`, `nref`, `num`, `det`,
  `propn`, `aux`, `pron`, `part`, `punct`, `sym`, `phrase`); `unk` and
  `conj` are gone.  `Concept.pos()` is now the `concept.class_` attribute,
  the `pos=` filter is `class_=`, and lexemes and senses have `class_` too
  and can be filtered by it.
- **Relations** are stored once, in the direction of the relation
  registry's names (`class_hyponym_of`, `part_meronym_of`, ...); cyg reads
  inverses and both ends of symmetric relations.  New:
  `related(type, inverse=False)` and `relations(type=None)` on concepts
  and senses, and `Cygnet.relation_types()`.  A query for a type covers
  its subtypes (`meronyms()` includes every `*_meronym_of` and untyped
  `meronym_of`; `part_meronyms()` only `part_meronym_of`).  New
  convenience methods: `class_`/`instance_` hypernyms and hyponyms,
  `part_`/`member_`/`substance_`/`location_`/`portion_` meronyms and
  holonyms, `opposites()`, `similar()`, `see_also()`, `causes()`,
  `caused_by()`, `entails()`, `entailed_by()`, and `Sense.antonyms()`.
  `get_related()` is removed.
- **Glosses.**  `Concept.definition()` is now `gloss(lang)` (returns
  `None` when there is none) and `glosses()`; a `Gloss` has `truncated`
  and `translated_from`, and `sense_offsets()` gives its sense-tagged
  words.
- **Examples** come with all of an example's annotations; a sense without
  examples gives `[]`.
- New: `Wordform` (`Lexeme.wordforms()`, with pronunciations),
  `Concept.ili`, `id`, `is_core()`, `pictograms()`, `Sense.sense_index`,
  `Sense.lemma()`, `Cygnet.resources()`, `build_version`, `release()`,
  `upgrade()`.
- **Downloads** use `urllib` only (the undeclared `requests` import is
  gone).  `releases()` lists only releases that carry `cygnet.db.gz`.
  A database given by path is no longer replaced on opening; in the cache
  directory a newer release is installed beside the old one, and a failed
  or unreadable upgrade leaves the old one in use.  A download is checked
  before it replaces anything.
- The library now lives in the Cygnet repository (`lib/`).

## 0.0.1b1

First beta, for the schema-1 databases.

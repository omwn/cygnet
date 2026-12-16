# Changelog

cyg is a beta: its API may change between minor versions, without a
deprecation period.  Every breaking change is listed here.

## 0.2.0 (unreleased)

A breaking release: one rule now decides whether a member is a property
or a method (README, "API conventions").  **Properties** are single values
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
  `class_`, `sense_index`, `truncated`, `translated_from`, `form`,
  `normalized_form`, `rank`, `is_lemma`, `db_path`, `build_version`,
  `schema_version`) and every method that returns items or collections or
  takes arguments.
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
  lexeme's index (`lexemes.id`: `"en:dog"`, with `~` and a hash of the
  variants when lexemes of one language share a lemma); it was the
  rowid.  A lexeme is no longer split by class: its senses may have
  concepts of several classes, and `Lexeme.class_` gives that of its first
  sense.  The senses' number is read from `senses.sense_number`
  (`Sense.sense_index` keeps its name).
- The package ships a `py.typed` marker, so type checkers use its annotations.

0.1.0 was never published to PyPI, so 0.2.0 is the first release on PyPI
that reads schema-2 databases: coming from 0.0.1b1, see also the changes
of 0.1.0 below.

## 0.1.0 (not released)

A breaking release: cyg now reads Cygnet databases of **schema version 2**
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

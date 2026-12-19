# cyg

[![PyPI](https://img.shields.io/pypi/v/cyg)](https://pypi.org/project/cyg/)
[![Python versions](https://img.shields.io/pypi/pyversions/cyg)](https://pypi.org/project/cyg/)
[![Tests](https://github.com/omwn/cygnet/actions/workflows/lib-tests.yml/badge.svg?branch=main)](https://github.com/omwn/cygnet/actions/workflows/lib-tests.yml)
[![Licence: MIT](https://img.shields.io/pypi/l/cyg)](https://github.com/omwn/cygnet/blob/main/lib/LICENSE)

A small, dependency-free Python library to query the [Cygnet](https://github.com/omwn/cygnet) multilingual wordnet database.

Cygnet merges Open English WordNet, the Open Multilingual Wordnet, DanNet, OdeNet and some 200 other wordnets into one SQLite database, linked through the Collaborative Interlingual Index (CILI).

The library uses the vocabulary of the Cygnet paper (Maudslay & Bond, LREC 2026):

| Term | Meaning |
|---|---|
| **concept** | a meaning, shared across languages, with one class, its **pos** (`noun`, `verb`, `adj`, ...), and usually an ILI |
| **lexeme** | a word of one language: one set of wordforms; its senses may have concepts of several classes |
| **wordform** | a written form of a lexeme: its lemma, or a variant ("runs", "ran") |
| **sense** | a lexeme in one of its meanings: a pairing of a lexeme and a concept |
| **gloss** | the definition of a concept in one language |
| **example** | a sentence illustrating a sense |
| **concept relation**, **sense relation** | typed links between concepts, or between senses |

> **cyg is a beta.**  Its API may change between minor versions (0.1 → 0.2 → ...) without a deprecation period; the [changelog](CHANGELOG.md) lists every breaking change.  Pin a minor version (`cyg~=0.1.0`) if you need stability.

## Installation

```bash
pip install cyg
```

Requires Python 3.9+.  cyg 0.1 reads Cygnet databases of **schema version 2** (Cygnet releases from December 2026 on).

## Quick start

```python
from cyg import Cygnet

db = Cygnet()
dog = db.concepts(form="dog", langs="en", pos="noun")[0]
print(dog.ili, dog.pos, dog.gloss("en"))
print(dog.hypernyms(), dog.hyponyms())
for sense in dog.senses(["en", "fr"]):
    print(sense.lang, sense.lemma, sense.sense_number, sense.index)
```

`Cygnet()` downloads the newest release of the database the first time it is used (see [Configuration](#configuration)).

## API conventions

One rule decides whether a member is a property or a method:

- **Properties** are single values about the item itself, and take no arguments: `id`, `ili`, `pos`, `index`, `lemma`, `lang`, `text`, `form`, `rank`, `is_lemma`, `is_core`, `sense_number`, `truncated`, `translated_from`, and on the database `release`, `build_version`, `schema_version`, `db_path`.  They run no query: an item is read with what they need.
- **Methods** are everything that returns other items or collections, or takes arguments: `concepts()`, `senses()`, `lexemes()`, `concept(index)`, `lexeme(index)`, `sense(index)`, `glosses()`, `gloss(lang)`, `examples()`, `concept()`, `lexeme()`, `poses()`, `related(type)`, `relations()`, `hypernyms()`, `wordforms()`, `all_forms()`, `pronunciations()`, `pictograms()`, `sense_offsets()`, `langs()`, `resources()`, `relation_types()`, and the actions `upgrade()` and `close()`.

Every item has an `index`, stable across builds, and the database looks each up by it: `db.concept(index)`, `db.lexeme(index)`, `db.sense(index)`.  `id` is the rowid, which changes between builds.

A relation query (`relations()`, `related()`, `hypernyms()`, ...), `Lexeme.concepts()`, `sense_offsets()` and `examples()` run one query, however many items they return.

So `sense.lemma` is a string, while `sense.lexeme()` is a `Lexeme` and `sense.concept().glosses()` a list.  Methods that return lists always return a new list (empty when there is nothing).  The small records `Relation`, `RelationType`, `Pronunciation` and `Resource` are named tuples, read by attribute.

## Concepts

```python
db.concepts()                                  # every concept
db.concepts(pos="noun")                        # by class ("noun" or Class.NOUN)
db.concepts(langs="it")                        # with a lexeme in Italian
db.concepts(form="bal", langs=["nl", "fr"])    # with a wordform "bal" in Dutch or French
db.concepts(startswith="ball", pos="verb")     # prefix of a wordform
db.concepts(contains="bal")                    # substring of a wordform
db.concepts(pattern="hot*")                    # wildcards: * any characters, ? one
db.concepts(form="Cafe", normalized=True)      # ignoring case and accents, as the site
db.concepts(core=True)                         # the core concepts
db.concept("cili.i46360")                      # by its index, or None
db.concept("i46360")                           # by ILI, or None
db.concept("omw-kin.KINx003Abrother")          # a concept without an ILI, by its index
db.glosses("bright", langs="en")               # glosses containing "bright" (the site's def:)
```

Form matches are exact and case-sensitive, against any wordform of a lexeme (lemma or variant).  With `normalized=True`, `form`, `startswith`, `contains` and `pattern` are matched as the site's search does: lower case and without accents, against `Wordform.normalized_form`.  `senses()` and `lexemes()` take the same arguments (but `core`).  An unknown language code or class raises `ValueError`.

Exact, prefix and wildcard searches read an index (`normalized_form`'s), unless the pattern starts with a wildcard; a `contains` search, or a pattern like `"*ness"`, reads every wordform.

```python
c = db.concept("i46360")
c.ili              # "i46360", or None for a concept of one wordnet only
c.pos              # Class.NOUN (a str: c.pos == "noun")
c.index            # "cili.i46360": its Cygnet index, stable across builds
                   # (a concept without an ILI: its wordnet's id, "<wordnet>.<synset>")
c.id               # the rowid in this database (changes between builds)
c.gloss("en")      # a Gloss, or None
c.glosses()        # every gloss, one per language
c.senses("en")     # its senses, optionally by language(s)
c.lexemes("en")    # its lexemes, optionally by language(s)
c.is_core          # one of the ~5,000 core concepts?
c.pictograms()     # ARASAAC pictogram ids
```

The classes (`pos`) are the members of `cyg.Class`: `noun`, `verb`, `adj`, `adv`, `adp`, `cconj`, `sconj`, `nref`, `num`, `det`, `propn`, `aux`, `pron`, `part`, `punct`, `sym`, `phrase`.

## Glosses

```python
g = db.concept("i46360").gloss("en")
g.text                 # the gloss
g.lang                 # "en"
g.truncated            # True if the source wordnet cut it short
g.translated_from      # the language it was machine-translated from, or None
g.sense_offsets()      # [(Sense, start, end), ...]: words of the gloss tagged with senses
g.concept()            # the concept it defines

db.glosses("bright")   # glosses containing "bright", ignoring ASCII case (SQLite LIKE)
```

The English glosses of CILI concepts are sense-tagged (from the Princeton GlossTag corpus): `g.text[start:end]` is the word that `Sense` tags.

## Relations

Each relation is stored once, in the direction its name reads: "dog `class_hyponym_of` animal", "wheel `part_meronym_of` car" (the wheel is a part of the car).  cyg reads both directions for you.

```python
dog.related("class_hyponym_of")                # [animal]: dog class_hyponym_of animal
animal.related("class_hyponym_of", inverse=True)  # [dog, ...]: the other way round
```

**Types form a hierarchy.**  A query for a type includes all its subtypes, and the relations that are typed only with the parent (a source that says "meronym" without saying which kind); a query for a subtype returns only that subtype:

```
hyponym_of      ⊃ class_hyponym_of, instance_hyponym_of
meronym_of      ⊃ member_, part_, substance_, location_, portion_meronym_of
opposite        ⊃ gradable_, complementary_, converse_opposite       (symmetric)
antonym         ⊃ gradable_, complementary_, converse_antonym        (senses, symmetric)
extension_of    ⊃ metaphor_of, metonym_of (⊃ synecdoche_of), generalization_of, specialization_of
derivation      ⊃ zero_derivation, morphological_derivation          (senses, symmetric)
```

```python
car = db.concepts(form="car", langs="en", pos="noun")[0]
car.meronyms()        # every part, member, substance ... of a car, including untyped meronym_of
car.part_meronyms()   # only part_meronym_of: wheel, door, ...
wheel.holonyms()      # [car, ...]: what a wheel is a part (member, ...) of
wheel.part_holonyms() # only part_meronym_of
dog.hypernyms()       # hyponym_of, class_hyponym_of and instance_hyponym_of
dog.class_hypernyms() # class_hyponym_of only
dog.instance_hyponyms()  # the dogs with names
```

Symmetric relations (`opposite`, `similar`, `see_also`, sense `antonym`, ...) are the same from either end; `inverse` makes no difference to them.

| Concept method | Relation |
|---|---|
| `hypernyms()` / `hyponyms()` | `hyponym_of` and its subtypes / the inverse |
| `class_hypernyms()` / `class_hyponyms()` | `class_hyponym_of` |
| `instance_hypernyms()` / `instance_hyponyms()` | `instance_hyponym_of` |
| `holonyms()` / `meronyms()` | `meronym_of` and its subtypes / the inverse |
| `part_holonyms()` / `part_meronyms()` | `part_meronym_of` |
| `member_holonyms()` / `member_meronyms()` | `member_meronym_of` |
| `substance_holonyms()` / `substance_meronyms()` | `substance_meronym_of` |
| `location_holonyms()` / `location_meronyms()` | `location_meronym_of` |
| `portion_holonyms()` / `portion_meronyms()` | `portion_meronym_of` |
| `opposites()` | `opposite` and its subtypes (symmetric) |
| `gradable_opposites()`, `complementary_opposites()`, `converse_opposites()` | the subtypes of `opposite` |
| `similar()`, `see_also()` | `similar`, `see_also` (symmetric) |
| `value_of()` / `values()` | `value_of` (an adjective is a value of an attribute) |
| `state_of()` / `states()` | `state_of` |
| `distinguished_by()` / `distinguishes()` | `distinguished_by` |
| `causes()` / `caused_by()` | `causes` |
| `entails()` / `entailed_by()` | `entails` |
| `subevent_of()` / `subevents()` | `subevent_of` |
| `classifier_of()` / `classified_by()` | `classifier_of` |
| `restrictor_of()` / `restricted_by()` | `restrictor_of` |
| `related(type, inverse=False)` | any type |
| `relations(type=None)` | every relation, both ways, as `Relation(type, target, inverse)` |

| Sense method | Relation |
|---|---|
| `antonyms()` | `antonym` and its subtypes (symmetric) |
| `gradable_antonyms()`, `complementary_antonyms()`, `converse_antonyms()` | the subtypes of `antonym` |
| `similar()`, `see_also()` | `similar`, `see_also` (symmetric) |
| `extension_of()` / `extensions()` | `extension_of` and its subtypes |
| `metaphor_of()` / `metaphors()` | `metaphor_of` |
| `metonym_of()` / `metonyms()` | `metonym_of` (with `synecdoche_of`) |
| `synecdoche_of()` / `synecdoches()` | `synecdoche_of` |
| `generalization_of()` / `generalizations()` | `generalization_of` |
| `specialization_of()` / `specializations()` | `specialization_of` |
| `derivations()` | `derivation` and its subtypes (symmetric) |
| `zero_derivations()`, `morphological_derivations()` | the subtypes of `derivation`: the same lemma (fish n / fish v), or another (deliver / delivery) |
| `pertainym_of()` / `pertainyms()` | `pertainym_of` (atomic pertainym_of atom) |

Every type of the registry has a method, and every asymmetric one a method for each direction: the first reads "self type result", the second the other way round.

```python
hot = db.senses(form="hot", langs="en", pos="adj")[0]
hot.antonyms()                    # [cold]
hot.related("extension_of")       # metaphors, metonyms, ... of this sense
```

`db.relation_types()` lists every type as `RelationType(name, parent, symmetric)`, parents first.

## Lexemes and wordforms

```python
db.lexemes(form="run", langs="en")      # one lexeme per language and set of wordforms
db.lexeme("en:cat")                     # by its index, or None
lx = db.lexemes(form="ran")[0]
lx.index            # "en:run~…": its Cygnet index, made from its own data
                    # ("en:cat" for a lexeme with no variants; else "~" and
                    # a hash of the variants follow)
lx.lemma            # "run"
lx.lang             # "en"
lx.poses()          # [Class.VERB]: the classes of its senses, each once
lx.all_forms()      # ["run", "ran", "runs"]: lemma first
lx.wordforms()      # [Wordform("run"), ...] with .form, .rank, .is_lemma, .pronunciations()
lx.senses()         # its senses
lx.concepts()       # their concepts
```

## Senses and examples

```python
db.senses(form="chaos", langs=["en", "fr"])
s = db.senses(form="plain", langs="en")[0]
s.lang, s.lemma, s.sense_number          # "en", "plain", 1 (plain₁)
s.index                                  # "en:plain::cili.i…": its lexeme's and concept's index
s.concept(), s.lexeme(), s.pos
db.sense(s.index)                        # by its index, or None
for example in s.examples():
    print(example.text)
    for sense, start, end in example.sense_offsets():
        print(example.text[start:end], sense.lemma)   # the annotated tokens
db.examples("bark", langs="en")          # examples containing "bark"
```

A sense's index is `<lexeme index>::<concept index>`, the same in every build: read from `senses.id` where the database stores it, else made from the two.  `db.sense()` splits it at the last `::` (a concept index has none; a lemma may).

An example belongs to the senses its annotations name, and comes with all its annotations: `sense_offsets()` gives every annotated token, with its sense.

## The database

```python
db.langs()          # {"en": "English", ...}: code to name
db.resources()      # the merged wordnets: Resource(code, version, label, lang, url,
                    #   citation, licence, licence_url, email, concept_count, sense_count)
db.build_version    # "20261215093000"
db.release          # the release tag, e.g. "2026.12.20", if downloaded
```

## Configuration

The database is found in this order:

1. `Cygnet(db_path="/path/to/cygnet.db")`;
2. the `CYG_DB` environment variable;
3. the cache directory, one directory per release:
   - Linux: `~/.cache/cyg/<tag>/cygnet.db`
   - macOS: `~/Library/Caches/cyg/<tag>/cygnet.db`
   - Windows: `%LOCALAPPDATA%\cyg\<tag>\cygnet.db`

With the cache directory, `Cygnet()` checks for a newer release at most once a day (it records the time in the cache directory), with a 5-second timeout, and installs one beside the old; without a network, or if the newest release needs a newer cyg, it uses the newest release it already has.  Set `CYG_NO_UPDATE_CHECK=1` to turn the check off.  A database given by path or `CYG_DB` is never replaced unless you call `db.upgrade()`.

A download is checked before it replaces anything: against the SHA-256 digest GitHub gives for the release asset (when it gives one), then as a Cygnet database of the right schema.

```python
Cygnet(download=False)          # never download: DatabaseNotFoundError if missing
Cygnet(version="2026.12.20")    # a particular release
db.upgrade()                    # move to the newest release (or db.upgrade("2026.12.20"))

import cyg
cyg.releases()                  # the release tags upstream, newest first
cyg.prune_cache()               # remove old releases from the cache directory
cyg.prune_cache(keep=2)         #   keeping the two newest
```

`prune_cache()` keeps the `keep` newest releases (default 1) and the release `Cygnet()` opens, whatever `keep` is, and returns the paths it removed.

A database of another schema version raises `cyg.DatabaseError`.

## License

MIT License: see [LICENSE](LICENSE).  The data has the licences of the wordnets it merges (`db.resources()`).

## Links

- Source: https://github.com/omwn/cygnet/tree/main/lib
- Cygnet database: https://github.com/omwn/cygnet
- Online interface: https://cygnet.maudslay.eu/

## Citation

Maudslay, R. H., & Bond, F. (2026). Cygnet: Refactoring the Open Multilingual Wordnet. In Proceedings of the Fifteenth Language Resources and Evaluation Conference (LREC 2026) (pp. 7905–7917). European Language Resources Association (ELRA). https://doi.org/10.63317/2v96snyewr2h.

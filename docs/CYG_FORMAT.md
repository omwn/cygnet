# The Cygnet resource format (`.cyg`)

A `.cyg` file is an XML file that holds one resource in the shape Cygnet
merges.  The resource is concepts, lexemes, senses, glosses, examples and
relations, each kind in its own layer.  The vocabulary is that of the
Cygnet paper (Maudslay and Bond, LREC 2026).

* **The schema is normative for structure.**  [`docs/cygnet.xsd`](cygnet.xsd)
  (XML Schema 1.0) fixes the elements, their order, the attributes, their
  types, the controlled vocabularies and the id cross-references that XSD
  can express.  A file that does not validate is not a `.cyg` file.
* **This document adds what the schema cannot say.**  It covers the id
  formats, the rules the build relies on, how the build checks them
  ([Rules beyond the schema](#rules-beyond-the-schema)), and how the three
  kinds of file differ.  Where this document and the schema disagree,
  the schema wins for structure and this document is wrong.
* The reader, writer and validator are in `cygnet_build/format/cyg.py`.
  `tests/test_cyg_format.py` checks that the schema's enumerations match
  the relation registry (`cygnet_build/relations.toml`) and the classes
  (`cyg.CLASSES`).

Contents: [Where .cyg files come from](#where-cyg-files-come-from) ·
[Vocabulary](#vocabulary) · [A complete example](#a-complete-example) ·
[Element tree](#element-tree) · [Element reference](#element-reference) ·
[Controlled vocabularies](#controlled-vocabularies) ·
[Identifiers and cross-references](#identifiers-and-cross-references) ·
[Text and annotations](#text-and-annotations) ·
[Rules beyond the schema](#rules-beyond-the-schema) ·
[The translation file](#the-translation-file) ·
[The merged export](#the-merged-export-cygnetcyg) ·
[Reading and writing in Python](#reading-and-writing-in-python) ·
[Changes since the LREC 2026 paper](#changes-since-the-lrec-2026-paper)

## Where `.cyg` files come from

| File | Written by | Resource `id` |
|---|---|---|
| `bin/cyg/<lexicon id>-<version>.cyg` | Step 1, the cleaner (`cygnet_build/clean.py`): one file per source WN-LMF file | the source's (first) Lexicon id |
| `bin/cyg/<name>.cyg[.gz\|.xz]` | a wordnet given to the build as a `.cyg` file (a `url` in `wordnets.toml` ending `.cyg`, `.cyg.gz` or `.cyg.xz`): validated against the schema and copied unchanged | its own |
| `bin/cyg/cili.cyg` | Step 1, from `bin/cili.tsv` (`cygnet_build/cili.py`) | `cili` |
| `bin/cyg/glosstag.cyg` | Step 3, the GlossTag layer (`cygnet_build/glosstag.py`), see [The GlossTag layer](#the-glosstag-layer) | `glosstag` |
| `bin/cyg/translations.cyg.gz` | Step 4, the machine-translated glosses of every wordnet (`cygnet_build/mtg.py`), see [The translation file](#the-translation-file) | `mtg` |
| `cygnet.cyg` | Step 9, the whole merged database (`cygnet_build/export.py`, `build.sh --with-cyg-xml`), see [The merged export](#the-merged-export-cygnetcyg) | `cygnet` |

The merge (Step 5, `cygnet_build/merge.py`) reads the `.cyg` files and
nothing else (`docs/SCHEMA.md`).  The cleaned WN-LMF files are a
by-product, written only with `build.sh --with-lmf`.

**Encoding.**  UTF-8, with an XML declaration.  There is no namespace
and no DOCTYPE.  A file may be compressed with gzip or xz, chosen by its
name: `.cyg`, `.cyg.gz` or `.cyg.xz` (`cyg.is_cyg()`).

## Vocabulary

| Term | Is |
|---|---|
| concept | A meaning, shared across languages: `cili.<ili>` when the Collaborative Interlingual Index (CILI) has it |
| class | A concept's grammatical class (`noun`, `verb`, `adj`, ...); every concept has exactly one |
| lexeme | A word of one language: its wordforms, the first being the lemma |
| wordform | One written form of a lexeme, with its pronunciations |
| sense | A lexeme (the *signifier*) meaning a concept (the *signified*) |
| gloss | A definition of a concept (the *definiendum*) in one language |
| example | A sentence illustrating one or more senses, whose words it marks |
| concept relation, sense relation | A typed, directed link between two concepts or two senses |
| provenance | Where an element came from: a resource, its version and the element's id there |

"Synset" is used only for the elements and ids of a source WN-LMF file.

## A complete example

A source wordnet as the cleaner writes it, with at least one of every
element.  The ids and ILIs are only illustrations.
`tests/test_cyg_format.py` validates the XML examples of this document.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<CygnetResource id="ex-en" label="Example English Wordnet" version="1.0" language="en"
                licence="CC BY 4.0" licence_url="https://creativecommons.org/licenses/by/4.0/"
                url="https://example.org/ex-en" citation="A. Author (2026). An example wordnet."
                email="ex@example.org" built_by="cygnet-clean 0123456789abcdef">
  <ConceptLayer>
    <Concept id="cili.i46360" class="noun" ili="i46360">
      <Provenance resource="ex-en" version="1.0" original_id="ex-en-02084071-n"/>
    </Concept>
    <Concept id="cili.i46311" class="noun" ili="i46311"/>
    <Concept id="ex-en.ex-en-90000001-n" class="noun"/>
  </ConceptLayer>
  <LexemeLayer>
    <Lexeme id="ex-en-dog-n" language="en">
      <Wordform form="dog">
        <Pronunciation variety="en-GB" notation="ipa" phonemic="true">dɒɡ</Pronunciation>
      </Wordform>
      <Wordform form="dogs"/>
      <Provenance resource="ex-en" version="1.0" original_id="ex-en-dog-n"/>
    </Lexeme>
    <Lexeme id="ex-en-hound-n" language="en">
      <Wordform form="hound"/>
    </Lexeme>
    <Lexeme id="ex-en-canine-n" language="en">
      <Wordform form="canine"/>
    </Lexeme>
  </LexemeLayer>
  <SenseLayer>
    <Sense id="ex-en-dog-02084071-n" signifier="ex-en-dog-n" signified="cili.i46360"/>
    <Sense id="ex-en-hound-02084071-n" signifier="ex-en-hound-n" signified="cili.i46360"/>
    <Sense id="ex-en-hound-90000001-n" signifier="ex-en-hound-n" signified="ex-en.ex-en-90000001-n"/>
    <Sense id="ex-en-canine-02083346-n" signifier="ex-en-canine-n" signified="cili.i46311"/>
  </SenseLayer>
  <GlossLayer>
    <Gloss definiendum="cili.i46360" language="en">a domesticated carnivorous mammal</Gloss>
    <Gloss definiendum="ex-en.ex-en-90000001-n" language="en"><AnnotatedSentence>a mean and contemptible <AnnotatedToken sense="ex-en-hound-90000001-n">person</AnnotatedToken></AnnotatedSentence></Gloss>
  </GlossLayer>
  <ExampleLayer>
    <Example><AnnotatedSentence>the <AnnotatedToken sense="ex-en-dog-02084071-n">dog</AnnotatedToken> barked all night</AnnotatedSentence></Example>
    <Example><AnnotatedSentence>a <AnnotatedToken sense="ex-en-canine-02083346-n">canine</AnnotatedToken> such as a <AnnotatedToken sense="ex-en-hound-02084071-n">hound</AnnotatedToken></AnnotatedSentence></Example>
  </ExampleLayer>
  <SenseRelationLayer>
    <SenseRelation relation_type="metaphor_of" source="ex-en-hound-90000001-n" target="ex-en-hound-02084071-n"/>
  </SenseRelationLayer>
  <ConceptRelationLayer>
    <ConceptRelation relation_type="class_hyponym_of" source="cili.i46360" target="cili.i46311"/>
  </ConceptRelationLayer>
</CygnetResource>
```

Read as data: the concept `cili.i46360` (a noun) is signified by two
lexemes, *dog* and *hound*.  It is a class hyponym of `cili.i46311`.  A
second sense of *hound*, signifying a concept with no ILI, is a metaphor
of the first.  The second gloss tags the characters 24–30 (`person`) with
that sense.  The first example illustrates the sense *dog* of `cili.i46360`;
the second illustrates two senses, *canine* and *hound*, and is stored once
with a token for each.

## Element tree

`?` is optional, `*` is any number, `+` is one or more; children are in
this order.  Attributes in **bold** are required.

```
CygnetResource  @id @label @version @language
                @licence @licence_url @url @citation @email @built_by
├── ConceptLayer?
│   └── Concept*                @id @class @ili @identifier
│       └── Provenance*
├── LexemeLayer?
│   └── Lexeme*                 @id @language
│       ├── Wordform+           @form @script
│       │   └── Pronunciation*  @variety @notation @phonemic @audio   (text: the pronunciation)
│       └── Provenance*
├── SenseLayer?
│   └── Sense*                  @id @signifier @signified
│       └── Provenance*
├── GlossLayer?
│   └── Gloss*                  @definiendum @language @translated_from @source_text @truncated
│       ├── text, or AnnotatedSentence (AnnotatedToken*)
│       └── Provenance*
├── ExampleLayer?
│   └── Example*                (no attributes)
│       ├── AnnotatedSentence   (AnnotatedToken+)
│       └── Provenance*
├── SenseRelationLayer?
│   └── SenseRelation*          @relation_type @source @target @subtype @subtype_label
│       └── Provenance*
└── ConceptRelationLayer?
    └── ConceptRelation*        @relation_type @source @target @subtype @subtype_label
        └── Provenance*

AnnotatedSentence: mixed text and AnnotatedToken* (@sense; text: the tagged words)
Provenance:        @resource @version @original_id (empty element)
```

The seven layers come in this order, and each may be left out.  The
writer leaves out a layer that has no members.  Unlike WN-LMF, nothing
nests across kinds: a sense is not inside its lexeme, and a gloss is not
inside its concept.  They are joined by id.

## Element reference

Types: *NonEmpty* is a string of at least one character.  *LanguageCode*
is a string matching `[a-z]{2,3}(-[A-Za-z0-9]{2,8})*`, in Cygnet's
canonical form ([Language codes](#language-codes)).  *boolean* is XSD's
`true`/`false`/`1`/`0`; the writer writes `true` or `false`.

### `CygnetResource` (root)

Describes the resource.  The merge stores the descriptive attributes in
its `resources` table, which the site shows on the wordnet's pages.

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `id` | NonEmpty | yes | The resource's id.  For a cleaned source, its Lexicon id (the first Lexicon of a multi-lexicon file).  `cili` for CILI, `mtg` for the translation file, `cygnet` for the merged export.  Provenance names resources by this id. |
| `label` | string | yes | Its name (the Lexicon's `label`, else its id) |
| `version` | string | yes | Its version as the source publishes it, without the suffix Cygnet appends to the version of a cleaned WN-LMF file (`.cyg-lmf`).  For the translation file, the MT model of the run that last wrote it (`argos-1`); for the export, the build version. |
| `language` | LanguageCode | yes | Its language: the first Lexicon's, canonical.  `mul` for CILI, for a multi-lexicon release's concepts file and for the merged export. |
| `licence` | string | no | The licence as a clean name from `cygnet_build/licences.py`: `CC BY 4.0`, `CC BY-SA 3.0`, `WordNet Licence`, `MIT`, `Apache 2.0`, `GPL 3.0`, `ODC-By`, `CeCILL-C`, `COW Licence`, ...  If the table does not know a source's value, the cleaner writes it as given, warns, and records it as `cyg.unknown_licence` in the cleaning log. |
| `licence_url` | anyURI | no | The licence's URL.  It is absent when the licence is unknown. |
| `url` | string | no | The resource's home page |
| `citation` | string | no | How to cite it (free text; sources often use reStructuredText markup) |
| `email` | string | no | A contact address |
| `built_by` | string | no | What wrote the file: `cygnet-clean <16 hex digits>` (the hash of the cleaner's code), `cygnet-mt argostranslate <version>, transformers <version>` or `cygnet_build.export`.  CILI's file has none. |

### `ConceptLayer` / `Concept`

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `id` | NonEmpty | yes | The concept's id, a key ([Identifiers](#identifiers-and-cross-references)) |
| `class` | Class | yes | Its class ([Classes](#classes)).  There is no "unknown" class. |
| `ili` | `i[0-9]+` | no | Its CILI id.  When present, `id` is `cili.<ili>`.  WN-LMF's `ili=""` and `ili="in"` (a proposed new ILI), and any other value that is not an ILI, mean the concept has none: the attribute is left out. |
| `identifier` | string | no | A source's own key for a concept shared across the lexicons of a multi-lexicon release (the source's `dc:identifier`).  The merge uses it to join concepts ([Rules](#concepts-and-classes)). |

Children: `Provenance*`.

The cleaner decides a concept's class in this order:
1. the class CILI gives an ILI-linked concept (its part of speech);
2. the source synset's `partOfSpeech`;
3. the majority of its lemmas' parts of speech;
4. its hypernyms' class in the same file if they agree, else its
   hyponyms', repeated until nothing changes.

A concept still without a class is left out with its senses.  The cleaner
counts these in its log (`cyg.without_class`); `cyg.class_from` says how
each class was found.

### `LexemeLayer` / `Lexeme`

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `id` | NonEmpty | yes | The lexeme's id, a key: the source's LexicalEntry id, or in the export its Cygnet index (`en:dog`, see [Id formats](#id-formats-and-scope)) |
| `language` | LanguageCode | yes | Its language: its Lexicon's, canonical.  It can differ from the root's in a multi-lexicon file. |

Children: `Wordform+` (the lemma first, then the other forms), then
`Provenance*`.  A lexeme has no class of its own.  It takes the classes of
the concepts its senses signify ([Rules](#lexemes-and-senses)).

### `Wordform`

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `form` | NonEmpty | yes | The written form |
| `script` | string | no | Its script (an ISO 15924 code such as `Latn`), when the source gives one |

Children: `Pronunciation*`.

### `Pronunciation`

Text content: the pronunciation (for example IPA).  It may be empty when
there is an `audio`.

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `variety` | string | no | The variety it is a pronunciation in (a language tag such as `en-GB`, as the source gives it) |
| `notation` | string | no | The notation, if not IPA (as the source gives it) |
| `phonemic` | boolean | no | `true` if phonemic, `false` if phonetic |
| `audio` | string | no | A URL or file name of a recording |

### `SenseLayer` / `Sense`

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `id` | NonEmpty | yes | The sense's id, a key: the source's Sense id, or its Cygnet index (`en:dog::cili.i46360`) in the export |
| `signifier` | NonEmpty | yes | The lexeme: a `Lexeme@id` of this file (keyref) |
| `signified` | NonEmpty | yes | The concept: a `Concept@id` of this file (keyref) |

Children: `Provenance*`.  A lexeme's senses come in its order of senses.

### `GlossLayer` / `Gloss`

A gloss's text is the element's own text or, as the source has it, an
`AnnotatedSentence` whose `AnnotatedToken`s tag words of it with senses
([Text and annotations](#text-and-annotations)).  The writer writes a
gloss with no tagged word as plain text.  After the text comes
`Provenance*`.

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `definiendum` | NonEmpty | yes | The concept it defines.  This is **not** a keyref: it may name a concept of another file (a translation file glosses a wordnet's concepts, and any file may gloss `cili.*` concepts). |
| `language` | LanguageCode | yes | The gloss's language: the source Definition's own `language`, canonical, else the wordnet's `gloss_language` in `wordnets.toml` (its Lexicon's for a `wordnets.toml` of the old format, which has none).  A valid label in the source always wins.  The cleaner logs a Definition language that cannot be made valid (`cyg.invalid_gloss_languages`) and uses the `gloss_language` instead; with `gloss_language = "labelled"` (the source labels every gloss) a missing or invalid label is an error.  The log's `cyg.gloss_language_from` counts the glosses of each language by where the language came from (`labelled`, `gloss_language`, `lexicon`). |
| `translated_from` | LanguageCode | no | Set on a machine translation: the language of the gloss it translates |
| `source_text` | string | no | On a machine translation: the text it translates |
| `truncated` | boolean | no (default `false`) | `true` marks a gloss the source cut short (`truncated_suffixes` in `wordnets.toml`: the text ends in one of them), or a translation of one.  The writer leaves the attribute out when it is false. |

The cleaner writes glosses without tokens.  The GlossTag layer's
glosses carry sense annotations ([The GlossTag layer](#the-glosstag-layer)).

### `ExampleLayer` / `Example`

A usage example: a sentence illustrating one or more senses, as in the
Cygnet paper (§4, class 6).  It is an `AnnotatedSentence` with at least
one `AnnotatedToken`; each token marks the words of a sense the sentence
illustrates.  The example belongs to those senses and to nothing else: it
has no attribute, and there are no examples of a concept.  Its language is
its senses' lexemes' language.  After the sentence comes `Provenance*`.

A sentence that illustrates several senses is one `Example` with a token
for each.  Tokens cannot overlap, so where two senses claim the same
words (a source that gives one example to two senses of a word) the
second sense's token is in a second `Example` with the same text; the
merge stores the sentence once (`cyg.examples_of()`).

How the cleaner makes examples from a source's (Cygnet paper §5.1,
"Example Annotation", and Appendix A):
* for an `Example` of a `Sense`, it looks for the sense's wordforms (the
  lemma and the variants, with their inflections) in the sentence;
* for an `Example` of a `Synset`, it tries every sense of the synset and
  gives the example to the one whose word it finds;
* the match is widened to whole tokens, and becomes the token's span.  A
  source's own `note="offsets=start,end"` on a sense's example is used if
  the word is not found;
* an example in which no sense's word is found, or whose span does not fit
  the text, is **discarded and logged**: the cleaning log's
  `cyg.examples` gives `in_source`, `kept`, `discarded` and
  `discarded_by_reason` (`wordform_not_found`, `bad_span`,
  `sense_left_out`), and `statistics.examples.failed_matches` lists up to
  1,000 sentences not matched.  `scripts/report.py` reports them, and
  `paper/paper_facts.py` sums them (`examples.excluded`, `included`).

### `AnnotatedSentence` and `AnnotatedToken`

`AnnotatedSentence` has mixed content: text with `AnnotatedToken`
elements in it, which do not nest.  The sentence's text is all of its
character data in order, tokens included.  In a `Gloss` it has any
number of tokens; in an `Example`, at least one (the schema's
`ExampleSentence` type).

| `AnnotatedToken` attribute | Type | Req. | Meaning |
|---|---|---|---|
| `sense` | NonEmpty | yes | The sense the token's words are an instance of: in an example, a `Sense@id` of this file (keyref); in a gloss, not a keyref ([Identifiers](#identifiers-and-cross-references)). |

Text content: the tagged words, at least one character.

### `SenseRelationLayer` / `SenseRelation` and `ConceptRelationLayer` / `ConceptRelation`

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `relation_type` | SenseRelationType / ConceptRelationType | yes | The relation ([Relation types](#relation-types)) |
| `source` | NonEmpty | yes | X in "X *relation_type* Y": a `Sense@id` / `Concept@id` of this file (keyref) |
| `target` | NonEmpty | yes | Y: likewise |
| `subtype` | string | no | A source's finer code for the relation (its `dc:type`, for example plWordNet's relation numbers), when it differs from the relation's own name |
| `subtype_label` | string | no | That subtype's label (the source's `dc:description` or `dc:relation`) |

Children: `Provenance*`.

### `Provenance`

An empty element; any number of them may close a concept, lexeme, sense,
gloss, example or relation.

| Attribute | Type | Req. | Meaning |
|---|---|---|---|
| `resource` | NonEmpty | yes | The resource the element came from: a resource id (a source's Lexicon id, `cili`, `mtg`) |
| `version` | string | no | That resource's version |
| `original_id` | string | no | The element's id there: a source synset, LexicalEntry or Sense id; for a CILI concept or gloss, the PWN 3.0 synset id CILI gives as its origin (`00001740-a`) |

An element merged from several (two LexicalEntries the cleaner joined, a
sense with duplicates collapsed into it) has one `Provenance` per origin.
An element without `Provenance` comes from the file's own resource.  The
merge then attributes it to (root `id`, root `version`, the element's own
id) for a concept, lexeme or sense, and to (root `id`, root `version`, no
id) for a gloss, example or relation.

## Controlled vocabularies

### Classes

The `Class` type: the eight classes of the Cygnet paper's Table 3 and the
new ones of the WN-LMF 2026 paper's Table 1.  The second column is the
WN-LMF `partOfSpeech` the cleaner reads as that class (`cyg.CLASS_OF_POS`).
WN-LMF `u` (unknown) and anything else give no class.

| Class | WN-LMF | Is | | Class | WN-LMF | Is |
|---|---|---|---|---|---|---|
| `noun` | n | noun | | `num` | b | numeral |
| `verb` | v | verb | | `det` | d | determiner |
| `adj` | a, s | adjective | | `propn` | e | proper noun |
| `adv` | r | adverb | | `aux` | h | auxiliary |
| `adp` | p | adposition | | `pron` | i | pronoun |
| `cconj` | c | coordinating conjunction | | `part` | l | particle |
| `sconj` | o | subordinating conjunction | | `punct` | m | punctuation |
| `nref` | x | non-referential | | `sym` | y | symbol |
| | | | | `phrase` | z, t | phrase |

CILI's own parts of speech map to `noun`, `verb`, `adj` and `adv`.

### Relation types

The relation types are those of `cygnet_build/relations.toml`: Table 5 of
the WN-LMF 2026 paper, in lowercase, and the sense relations `similar`,
`derivation` (with two subtypes) and `pertainym_of`.  Every name reads from source to
target as an English sentence: "X `class_hyponym_of` Y" is "X is a class
hyponym of Y".  A relation is stored once, in that direction, and the
inverse (Y "class hypernym of" X) is implied, never stored.  A subtype
(indented) is a kind of its parent.  A parent is a type in its own right:
a source that says only `meronym` gives `meronym_of`.  A query for a type
covers its subtypes.  A symmetric type (sym.) implies Y r X from X r Y.

The last column gives the WN-LMF `relType`s the cleaner maps to the type,
from relations.toml's `lmf` (X *relType* Y is X *type* Y) and
`lmf_inverse` (turned round: X *relType* Y is Y *type* X).  The type's own
name is accepted too.

**Concept relations** (`ConceptRelationType`)

| Type | Sym. | Reads | From WN-LMF (as is; turned round) |
|---|---|---|---|
| `hyponym_of` | | hyponym of | — |
|   `class_hyponym_of` | | class hyponym of | `hypernym`, `class_hypernym`; `hyponym`, `class_hyponym` |
|   `instance_hyponym_of` | | instance of | `instance_hypernym`; `instance_hyponym` |
| `meronym_of` | | meronym of | `holonym`; `meronym` |
|   `member_meronym_of` | | member of | `holo_member`, `member_holonym`; `mero_member`, `member_meronym` |
|   `part_meronym_of` | | part of | `holo_part`, `part_holonym`; `mero_part`, `part_meronym` |
|   `substance_meronym_of` | | substance of | `holo_substance`, `substance_holonym`; `mero_substance`, `substance_meronym` |
|   `location_meronym_of` | | located in | `holo_location`; `mero_location` |
|   `portion_meronym_of` | | portion of | `holo_portion`; `mero_portion` |
| `opposite` | sym. | opposite of | `antonym`, `opposite` |
|   `gradable_opposite` | sym. | gradable opposite of | `anto_gradable` |
|   `complementary_opposite` | sym. | complementary opposite of | `anto_simple` |
|   `converse_opposite` | sym. | converse opposite of | `anto_converse` |
| `similar` | sym. | similar | `similar` |
| `see_also` | sym. | see also | `also` |
| `value_of` | | value of (adjective → noun) | `attribute`, in either direction¹ |
| `state_of` | | state of | `state_of`; `be_in_state` |
| `distinguished_by` | | distinguished by | `in_manner`; `manner_of` |
| `causes` | | causes | `causes`; `is_caused_by`, `caused_by` |
| `entails` | | entails | `entails`; `is_entailed_by`, `entailed_by` |
| `subevent_of` | | subevent of | `is_subevent_of`; `subevent` |
| `classifier_of` | | classifier of | `classifies`; `classified_by` |
| `restrictor_of` | | restrictor of | `restricts`; `restricted_by` |

¹ Sources store `attribute` both ways.  A `value_of` from a noun concept
to an adjective concept is turned round so that the source is the
adjective (relations.toml's `source_class` and `target_class`).

**Sense relations** (`SenseRelationType`)

| Type | Sym. | Reads | From WN-LMF (as is; turned round) |
|---|---|---|---|
| `antonym` | sym. | antonym of | `antonym` |
|   `gradable_antonym` | sym. | gradable antonym of | `anto_gradable` |
|   `complementary_antonym` | sym. | complementary antonym of | `anto_simple` |
|   `converse_antonym` | sym. | converse antonym of | `anto_converse` |
| `similar` | sym. | similar | `similar` |
| `extension_of` | | extension of | — |
|   `metaphor_of` | | metaphor of | `metaphor`; `has_metaphor` |
|   `metonym_of` | | metonym of | `metonym`; `has_metonym` |
|     `synecdoche_of` | | synecdoche of | — |
|   `generalisation_of` | | generalisation of | — |
|   `specialisation_of` | | specialisation of | — |
| `derivation` | sym. | derivation | `derivation`² |
|   `zero_derivation` | sym. | derivation (zero) | — |
|   `morphological_derivation` | sym. | derivation (morphological) | — |
| `pertainym_of` | | pertainym of | `pertainym` |
| `see_also` | sym. | see also | `also` |

² The cleaner writes a WN-LMF `derivation` as one of its subtypes:
`zero_derivation` when the two senses' lexemes have the same lemma,
ignoring case (*fish* n / *fish* v, *Braille* / *braille*), else
`morphological_derivation` (*deliver* / *delivery*)
(`relations.derivation_subtype()`); its log counts them
(`cyg.derivations`).  A .cyg source may use any of the three.
`pertainym_of` reads as WN-LMF's `pertainym` does: *atomic* pertainym_of
*atom*.

The other WN-LMF relTypes (`domain_topic`, `participle`, `other`, ...,
relations.toml's `[dropped]`) and any type in neither list
have no Cygnet type.  The cleaner drops them and counts them per type in
its log (`cyg.relations_dropped`).

### Language codes

Every language code a file carries is in Cygnet's canonical form, the
form `cygnet_build.languages.normalise_language()` returns.  That covers
the root's `language`, each `Lexeme@language`, and each `Gloss@language` and
`@translated_from`.  The rule:

1. known fixes are applied (`ua` → `uk`, `no` → `nb`);
2. the code takes its BCP 47 canonical form with macrolanguage folding.
   An individual language is written as its macrolanguage where that is
   its usual name (`arb` → `ar`, `cmn` → `zh`, `zsm` → `ms`), and
   deprecated codes are replaced (`tl` → `fil`).  An individual language
   that is its own usual name keeps its code (`yue`, `apc`, `ckb`);
3. a script subtag that is the language's likely script is dropped
   (`cmn-Hans` → `zh`, `ja-Jpan` → `ja`).  Others stay (`zh-Hant`,
   `sr-Latn`), as do region subtags (`pt-BR`).

So a bare code always means the language in its usual script: `zh` beside
`zh-Hant` is two varieties, not two levels.  `mul` (multiple languages) is
kept as it is.  The schema's pattern checks only the shape of a code;
canonical form and levels are [rules beyond the schema](#language-codes-1).

## Identifiers and cross-references

### What the schema checks

| Constraint | Kind | Selector / field |
|---|---|---|
| `ConceptKey` | key | `ConceptLayer/Concept/@id` |
| `LexemeKey` | key | `LexemeLayer/Lexeme/@id` |
| `SenseKey` | key | `SenseLayer/Sense/@id` |
| `SenseSignifierRef` | keyref → LexemeKey | `Sense/@signifier` |
| `SenseSignifiedRef` | keyref → ConceptKey | `Sense/@signified` |
| `ExampleTokenSenseRef` | keyref → SenseKey | `Example/AnnotatedSentence/AnnotatedToken/@sense` |
| `SenseRelationSourceRef`, `SenseRelationTargetRef` | keyref → SenseKey | `SenseRelation/@source`, `@target` |
| `ConceptRelationSourceRef`, `ConceptRelationTargetRef` | keyref → ConceptKey | `ConceptRelation/@source`, `@target` |

So concept ids are unique among a file's concepts, lexeme ids among its
lexemes and sense ids among its senses.  Each kind is its own key, so a
concept and a lexeme could share an id, though no writer makes such
files.  A sense, an example's tokens and a relation name only items of
their own file.

`Gloss@definiendum` and a gloss's `AnnotatedToken@sense` are **not**
keyrefs.  A file of glosses alone (the translation file, the GlossTag
layer) glosses concepts of other files and names senses of other files.

### Id formats and scope

| Item | Id in a cleaned source file | In the merged export | Scope |
|---|---|---|---|
| concept with an ILI | `cili.<ili>` | `cili.<ili>` | **global**: the same id is the same concept in every file |
| concept of a multi-lexicon release (`dc:identifier`, no ILI) | `<concepts lexicon id>.<identifier>`, the identifier encoded with `multilex.encode_for_xml_id()` (ASCII letters and digits kept, any other character `xHHHH`) | the same | global |
| other concept | `<lexicon id>.<source synset id>` | the same | global |
| lexeme | the source's LexicalEntry id | its Cygnet index: `<language>:<lemma>` (`en:dog`), with `~` and 8 hex digits of the SHA-256 of its variants if it has any | the file only; the index is global |
| sense | the source's Sense id | its Cygnet index: its lexeme's index and its concept's, joined by `::` (`en:dog::cili.i46360`); split at the last `::` | the file only; the index is global |

The merge joins concepts by id across files.  A `cili.i46360` in two
wordnets is one concept, and the `<resource>.` prefix keeps the other
concepts of different resources apart: two concepts without an ILI are
never joined for lacking one.  The database keeps the id as the concept's
Cygnet index (`concepts.id`), so it is stable across builds.  Lexeme and
sense ids mean nothing outside their file: the merge makes its own
lexemes and senses ([Rules](#lexemes-and-senses)).  A merged lexeme's
index (`lexemes.id`) is made from its language and wordforms alone, so it
too is the same in every build that has the same data.

`AnnotatedToken@sense` is resolved as follows:
* **in an Example**, it names a sense of the same file (the schema checks
  it).  The merge drops a token whose sense it did not merge, and an
  example left with no token;
* **in a Gloss**, it names a sense of the same file, or a sense of
  another file by its **original id**: the `original_id` of that sense's
  provenance.  The GlossTag layer's glosses name OEWN's senses by their
  OEWN sense ids.
  The merge resolves such tokens once every file is in
  (`resolve_pending_annotations()`), and drops one that names no merged
  sense.

## Text and annotations

* **Whitespace is significant.**  The text of an `Example`, or of a
  `Gloss` with an `AnnotatedSentence`, is exactly the character data of
  the `AnnotatedSentence`, tokens included; that of a plain `Gloss` is the
  element's text before any `Provenance`.  Nothing is stripped.  The
  writer never indents inside a text.  Whitespace between an
  `AnnotatedSentence` and a `Provenance` is not part of the text.
* The cleaner writes text in Unicode NFC, with HTML entities decoded and
  runs of whitespace collapsed to one space (`clean.normalise_text()`).
* **Offsets.**  The reader turns annotated text into a plain string plus
  `(start, end, sense)` spans.  Offsets count Unicode code points (Python
  `str` indices), and `end` is exclusive.  In the example above,
  `(24, 30, 'ex-en-hound-90000001-n')` covers `person`.  The spans of
  one text are in order, do not overlap and are not empty.  The writer
  refuses spans that overlap or fall outside the text
  (`cyg.span_error()`).  The cleaner discards (and logs) an example whose
  span does not fit its text; `cyg.examples_of()` puts a span that
  overlaps another sense's in a second `Example`; CILI drops a gloss
  annotation that overlaps another.
* A gloss is plain text or an `AnnotatedSentence`; both read as a string
  and its spans (none for plain text).  An example's `AnnotatedSentence`
  must have a token.

## Rules beyond the schema

The schema cannot express the rules below.  "Checked" says what
enforces each one.  The cleaner and the exporter write files that keep
all of them.  A `.cyg` source given to the build is checked against the
schema and the language rules, and the merge handles breaches of the rest
as described.

### File and header

1. **Layer order matters to readers.**  The merge and the
   source-gloss pass of Step 4 read a file's concepts, lexemes and senses
   first, and stop at the first record of a later layer.  The schema's
   sequence guarantees the order.
2. **One resource per `id`.**  Two wordnet files should not share a root
   `id`.  If they do, the merge keeps the first file's header as the
   resource's description.
3. A file whose root `id` is `mtg` is a translation file.  The build has
   one, `translations.cyg.gz`.

### Concepts and classes

4. **Every concept has exactly one class**; a source concept with none
   is left out (not written), never given an "unknown" class.
5. **The `ili` and the id agree.**  A concept has `ili="iN"` if and only
   if its id is `cili.iN`.  The cleaner writes no ILI for `""`, `in` (a
   proposed new ILI) or any value that is not `i` and digits (it logs
   those, `junk_ili`), and clears repeated or unknown ILIs.  Such a
   concept keeps its own id.
6. **One class per concept across files.**  When two files give one
   concept different classes, the first file merged decides.  The merge
   order is CILI, the English base wordnet, the multi-lexicon concepts
   files, the other wordnets, the low-trust ones, then the translation
   file.
7. **Shared concepts by identifier.**  A concept with no `ili` whose
   `identifier` is the `identifier` of a concept in a `mul` file (a
   multi-lexicon release's concepts file) is that concept.  The merge and
   Step 4 remap it to the shared concept's id (`merge.concept_of()`).

### Lexemes and senses

8. **Wordforms:** the first is the lemma.  The forms of a lexeme are
   distinct, and so are the (variety, text) pairs of a wordform's
   pronunciations.  A pronunciation has text, an `audio`, or both.
9. **Every lexeme has at least one sense.**  The cleaner writes no
   lexeme without one, and the merge skips such a lexeme.
10. **A lexeme is its language and wordforms.**  It has no class: its
    senses may signify concepts of several classes.  The merge makes one
    lexeme per distinct (language, lemma, variants), the variants in
    code-point order, and merges any two that later hold the same data;
    the database refuses two lexemes with one index.
11. **One sense per lexeme and concept.**  The cleaner collapses
    duplicate senses into one, with a `Provenance` for each.  The merge
    would join them in any case: a merged sense is identified by its
    lexeme and concept.
12. A multi-lexicon release's concepts file (language `mul`) has concepts
    and glosses but no lexemes: the cleaner leaves out its placeholder
    entries, and also the `lexicalized="false"` senses (gaps) of its
    member lexicons.

### Glosses and examples

13. **An example belongs to senses only, through its tokens.**  There are
    no examples of a concept.  The merge stores each sentence once (the
    same text from several senses or files is one row), with an
    annotation per token whose sense it merged, and skips an example with
    none.
14. A gloss's `definiendum` should be a concept of some file of the
    build.  The merge drops a gloss of a concept it does not have.
15. **Glosses per concept and language.**  In a source file a concept
    may have several glosses in one language, but not two with the same
    text.  The merge keeps one gloss per (concept, language).  In English
    it keeps GlossTag's, then CILI's, then OEWN's, then any other's
    (`merge.ENGLISH_GLOSS_PRIORITY`; of two of the same rank the first merged
    wins), whatever the order the files are merged in.  An English gloss that
    loses becomes the kept gloss's provenance, whatever its text: a concept
    never has two English glosses, and a gloss's provenance names every
    source that glosses the concept in English, not only those that give its
    text (case and spacing aside, `fold_gloss()`).  The one exception is a
    machine translation (`translated_from`) of another text, which is
    dropped, as no source's own gloss.  The merge log counts them, per
    resource, by whether the text was the same.  In
    another language it keeps the first, and adds the provenance of later
    ones to it.  It drops a non-English gloss that only copies the
    concept's English one.
16. `source_text` is set only on a machine translation, that is, beside
    `translated_from`.  The translation file sets both on every gloss.
    Step 4 reuses a translation only if its `source_text` is still the
    text of the source gloss, and the merge uses only those.

### Relations

17. **Stored once, in the type's direction.**  The inverse is never
    stored.  A relation whose WN-LMF name reads the other way
    (`hyponym`, `mero_part`, `has_metaphor`, ...) is turned round.
18. **Symmetric relations once, from the lower id.**  For a symmetric
    type (`opposite`, `similar`, `see_also`, `antonym`, `derivation`
    and their subtypes) the source is the id that sorts first in code-point
    order: `source < target`.
19. **No self-relations, no duplicates.**  Source and target differ.  No
    two relations share type, source and target.
20. **No reversed pairs.**  A non-symmetric relation and its reverse (Y r
    X beside X r Y) should not both be present.  The merge keeps the
    first it meets, skips the other, and records the conflict
    (`relation_conflicts.json`).
21. **`value_of` runs from an adjective to a noun** when the two
    concepts have those classes.
22. **Hyponymy across classes and cycles.**  A source file may hold
    hyponymy (`hyponym_of` and its subtypes) between concepts of two
    classes; the cleaner counts it (`cyg.cross_class_hyponymy`).  It may
    also hold hyponymy cycles.  The merge removes edges that close a
    cycle.  It relabels a concept without an ILI to its hypernyms' class
    and then removes the hyponymy that still joins two classes
    (`cross_class_hyponymy.json`).  The merged export therefore has
    neither.

### Language codes

23. **Canonical form.**  Every code is canonical
    ([Language codes](#language-codes)).  The cleaner makes it so, and a
    lexicon whose code cannot be made valid is an error.
24. **One level.**  Across the whole build, no individual language
    appears beside the macrolanguage it folds into (never `cmn` and
    `zh`), and no code is non-canonical (never `zh-Hans` or `tl`).
    Step 1 checks this over every wordnet file, cleaned and `.cyg`
    sources alike (`languages.assert_language_levels()`).  It stops the
    build on any problem.  This matters most for `.cyg` sources, which
    are copied as they are.

## The translation file

Step 4 (`cygnet_build/mtg.py`) keeps every machine-translated English
gloss of the build in one file, `bin/cyg/translations.cyg.gz`, kept
between builds in the rolling `translated-glosses` GitHub release.  It is
an ordinary `.cyg` file with a `GlossLayer` only:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<CygnetResource id="mtg" label="Cygnet Machine-Translated English Glosses" version="2026.12.19"
                language="en" licence="CC BY-SA 4.0" licence_url="https://creativecommons.org/licenses/by-sa/4.0/"
                url="https://github.com/omwn/cygnet/releases/tag/translated-glosses"
                citation="Machine-translated with Argos Translate …; and … with OPUS-MT …"
                built_by="cygnet-mt argostranslate 1.11.0, transformers 5.27.1">
  <GlossLayer>
    <Gloss definiendum="dn.synset-16705" language="en" translated_from="da" source_text="(større) virksomhed hvor der på industriel vis fremstilles" truncated="true">(larger) company where industrially produced<Provenance resource="mtg" version="argos-1"/></Gloss>
    <Gloss definiendum="omw-fi.fi-00012345-n" language="en" translated_from="fi" source_text="paikallinen käsite">a local concept<Provenance resource="mtg" version="argos-1"/></Gloss>
    <Gloss definiendum="inaf.inaf-1-n" language="en" translated_from="af" source_text="'n huisdier">a pet<Provenance resource="mtg" version="opus-mt-af-en@53646a6a13"/></Gloss>
  </GlossLayer>
</CygnetResource>
```

How it differs from a source file:

| | Translation file |
|---|---|
| root `id` | `mtg` |
| root `label` | `Cygnet Machine-Translated English Glosses` (`mtg.MT_LABEL`) |
| root `version` | the date (UTC, `YYYY.MM.DD`, as the database releases) of the run that last changed the translations (`mtg.version_today()`) |
| root `licence` | `CC BY-SA 4.0` (`mtg.MT_LICENCE`), with its URL |
| root `citation` | the MT engines: Argos Translate, and OPUS-MT with each model and its licence (`mt_engines.citation()`) |
| `Provenance@version` of a gloss | the model that made it: `argos-1`, or for a language of `cygnet_build/data/mt_models.toml` its OPUS-MT model and pinned revision (`opus-mt-af-en@53646a6a13`) |
| root `language` | `en` |
| root `built_by` | the translators, `cygnet-mt argostranslate <version>, transformers <version>` |
| layers | `GlossLayer` only |
| `Gloss@definiendum` | a concept of a wordnet of the build, named as the merge names it (after rule 7), so a concept of another file |
| `Gloss@language` | `en` |
| `Gloss@translated_from` | the source gloss's language (always set) |
| `Gloss@source_text` | the source gloss's exact text, whitespace collapsed (always set) |
| `Gloss@truncated` | carried over from the source gloss |
| `Provenance` | `resource="mtg" version="<model>"` on every gloss: the model that made that translation |

The glosses that need translating (the *source glosses*) are the
wordnets' non-English glosses that are not themselves translations, of
concepts that are not CILI's and that no source glosses in English.  A
gloss's (`definiendum`, `translated_from`, `source_text`) identifies its
source gloss, and is unique in the file.

There is no file-level hash: the comparison is per gloss.  Step 4 reuses
a translation when its source gloss is still there with the same text
and its model is the current one; any other source gloss is translated
afresh, and the translation of a gloss that has gone is dropped.  After
a change of model, a gloss not yet translated again keeps its older
translation (its `Provenance` names the older model) until it is.  The
merge reads the translation file last, after every wordnet, and uses only
the translations of the build's source glosses as they are now.

## The GlossTag layer

`bin/cyg/glosstag.cyg`, written by Step 3 (`cygnet_build/glosstag.py`,
`cygnet_build/steps/03_glosstag_layer.py`), holds the sense-tagged English
glosses of the PWN 3.0 concepts: the Princeton WordNet Gloss Corpus as
completed by the own-pt project (GlossTag 2022, `own-pt/glosstag` at a
pinned commit).  Like CILI and the translation file it is not a wordnet:
it is not counted as one, and the Wordnets table leaves it out
(`merge.BOOKKEEPING_RESOURCES`), but it is a resource with its licence
(the WordNet 3.0 licence) and citation.

```xml
<CygnetResource id="glosstag" label="GlossTag: the sense-tagged glosses of WordNet 3.0"
                version="2023-02-10" language="en" licence="WordNet Licence" ...>
  <GlossLayer>
    <Gloss definiendum="cili.i46360" language="en"><AnnotatedSentence>a <AnnotatedToken sense="oewn-member__1.05.00..">member</AnnotatedToken> of the <AnnotatedToken sense="oewn-genus__1.14.00..">genus</AnnotatedToken> Canis ...</AnnotatedSentence><Provenance resource="glosstag" version="2023-02-10" original_id="02084071-n"/></Gloss>
  </GlossLayer>
</CygnetResource>
```

| | GlossTag layer |
|---|---|
| root `id` | `glosstag` |
| root `version` | the date of the pinned own-pt commit |
| layers | `GlossLayer` only |
| `Gloss@definiendum` | `cili.<ili>`: the ILI of the PWN 3.0 synset (`bin/cili.tsv`) |
| text | GlossTag's gloss without its examples: its tokens' forms, each followed by its separator |
| `AnnotatedToken@sense` | an OEWN sense id, resolved by the merge as an original id |
| `Provenance` | `resource="glosstag"`, the PWN 3.0 synset id as `original_id` |

Each tagged word (or the words of a tagged expression, one span per run
of adjacent words) names an OEWN sense.  GlossTag tags with PWN 3.0 sense
keys; Step 3 resolves each to the id OEWN makes from the key
(`necessary%3:00:00::` -> `oewn-necessary__3.00.00..`; in the lemma `-`
is `--` and `'` is `-apos-`), or, where OEWN changed the key, to the
sense of the key's lemma in the OEWN concept of the key's ILI.  A key
resolved neither way is left out: there is no guess by lemma and
lexicographer file (checked by hand, such guesses were often wrong:
`cultivate%2:36:00::`, "foster the growth of", is not OEWN's "prepare
for crops"), and CILI's `superseded_by` names no successor for an ILI
OEWN dropped.  `bin/glosstag_log.json` lists the keys left unresolved.  Of expressions
that share words only one is kept (hand tagging first, then the longer),
since spans may not overlap; a word tagged with several senses takes the
first.

The merge reads the layer after CILI and keeps its gloss as the
concept's English gloss before CILI's and OEWN's (rule 15 of
[Glosses and examples](#glosses-and-examples)).

## The merged export (`cygnet.cyg`)

Step 9 (`build.sh --with-cyg-xml`, `cygnet_build/export.py`) writes the
whole merged database as one `.cyg` file and validates it against the
schema.  It is the same format, with these differences:

| | Merged export |
|---|---|
| root | `id="cygnet" label="Cygnet" language="mul"`, `version` the build version, `licence="CC BY 4.0"` with its URL, Cygnet's `url`, `citation` and `email`, `built_by="cygnet_build.export"` |
| concept ids | the concept's Cygnet index (`concepts.id`): `cili.<ili>`, or the id it had in its .cyg file |
| lexeme ids | the lexeme's Cygnet index (`lexemes.id`): `en:dog`, `en:colour~1a2b3c4d` ([Id formats](#id-formats-and-scope)) |
| sense ids | the sense's Cygnet index (`senses.id`): `en:dog::cili.i46360` |
| lexemes | one per language and wordforms: the lemma, then the variants in code-point order.  A lexeme without wordforms is left out. |
| senses | one per (lexeme, concept); a lexeme's senses may signify concepts of several classes |
| glosses | at most one per (concept, language).  Annotations name senses of the file by their index.  `source_text` is not written. |
| examples | each sentence once, with a token per sense it illustrates (a second `Example` of the same text where two senses' tokens overlap) |
| relations | rules 17–22 hold; no hyponymy joins two classes, none forms a cycle, and none is implied by a longer hyponymy path (the transitive reduction) |
| provenance | every element carries the `Provenance` of every source that contributed it, from `provenance.db` (none if the build has no provenance database) |
| not written | `Concept@identifier`, `Wordform@script`, `Pronunciation@notation` and `@phonemic`.  The merge does not keep them. |

## Reading and writing in Python

`cygnet_build/format/cyg.py` streams both ways, so a file of any size
needs the memory of one record:

* `cyg.Header` holds the root attributes.  The records are `Concept`,
  `Lexeme` (with `Wordform` and `Pronunciation`), `Sense`, `Gloss`,
  `Example` and `Relation` (`kind` `'concept'` or `'sense'`), each with
  a list of `Provenance`.  Annotated text is `text` plus `annotations`,
  a list of `(start, end, sense)` spans; an `Example` has at least one.
  `examples_of(text, spans)` makes the `Example`s of one sentence, and
  `span_error(text, start, end)` says what is wrong with a span.
* `CygWriter(path, header)` takes records in any order and writes each
  to its layer; `close()` puts the layers together in schema order.
  `write_cyg(path, header, records)` does it in one call.  The file
  name's suffix picks the compression.
* `read_header(path)` reads the root alone.  `iter_records(path)`
  streams the records in file order, and `read_cyg(path)` reads it all.
* `validate(path)` checks a file against the schema, streaming, and
  returns the errors.  `languages(path)` gives every language code the
  file carries.  The rules beyond the schema are not checked here: Step 1
  checks the language rules, and the merge handles the rest as above.

## Changes since the LREC 2026 paper

The paper (Maudslay and Bond, LREC 2026) describes the format of its
schema of November 2025 (`git show 0b41b9a9:cygnet.xsd`).  The format
has kept its seven layers, their order and the paper's model; these are
the differences.  `notes/2026-12-16-spec-divergences.md` has the full
comparison, the database included.

* **Concept**: `class` (17 classes, see [Classes](#classes)) replaces
  `ontological_category` (NOUN ... UNK: there is no "unknown" class, and
  a concept without a class is left out).  `ili` and `identifier` are new;
  `status` and `superseded_by` are gone.  The `id` is the paper's concept
  index, kept in the database as `concepts.id`.
* **Lexeme**: no `grammatical_category`.  A lexeme has no class at all;
  its senses may have concepts of several classes.  `Wordform` has a
  `script` attribute instead of the paper's `Script` tag, and
  `Pronunciation` adds `notation`, `phonemic` and `audio`.
* **Gloss**: plain text or an `AnnotatedSentence` (the paper required the
  latter); `translated_from`, `source_text` and `truncated` are new;
  `definiendum` and a gloss's tokens are not keyrefs, so a file may gloss
  another file's concepts.
* **Example**: as in the paper (an `AnnotatedSentence` and provenance),
  except that it must have at least one token: an example belongs to the
  senses its tokens name, and there are no examples of a concept.
* **Relations**: the names are the relation registry's
  (`relations.toml`): `class_hyponym_of` for the paper's `class_hypernym`,
  each relation in one direction, with subtypes, and `subtype` /
  `subtype_label` for a source's finer types.  Symmetric relations are
  stored once, from the lower id.
* **Root and layers**: the root adds `language` (required), the licence,
  `url`, `citation`, `email` and `built_by`.  The layers' `requires_*` attributes are
  gone.  Ids are non-empty strings rather than `xs:ID`, and language codes
  are checked.  `Provenance` is an empty element (`resource`, `version`,
  `original_id`); the paper's could nest further `Provenance`.

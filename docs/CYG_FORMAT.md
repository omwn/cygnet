# The Cygnet resource format (`.cyg`)

A `.cyg` file holds one resource in the shape Cygnet merges: concepts,
lexemes, senses, glosses, examples and relations, each in its own layer.
The schema is [`docs/cygnet.xsd`](cygnet.xsd), and the reader, writer and
validator are in `cygnet_build/format/cyg.py`.

Step 1 of the build writes one `.cyg` file per source lexicon to
`bin/cyg/<lexicon id>-<version>.cyg`, and CILI as `bin/cyg/cili.cyg`;
Step 4 keeps the machine-translated glosses of each wordnet in
`bin/cyg/translations/<wordnet id>.cyg.gz` (see "Translation files"
below).  The
merge reads these files and nothing else (`docs/SCHEMA.md`); the cleaned
WN-LMF files are written only with `build.sh --with-clmf`.  Step 9 can
write the merged database back out as one `.cyg` file
(`--with-cyg-xml`).  A wordnet
can also be given to the build as a `.cyg` file (a `url` in
`wordnets.toml` ending `.cyg`, `.cyg.gz` or `.cyg.xz`): it is validated
against the schema and copied to `bin/cyg/` unchanged.  A file may be
compressed with gzip or xz, chosen by its name.

## Vocabulary

| Term | Is |
|---|---|
| concept | A meaning, shared across languages; `cili.<ili>` when CILI has it |
| class | A concept's grammatical class (`noun`, `verb`, `adj`, ...); every concept has one |
| lexeme | A word of one language: its wordforms, the first being the lemma |
| wordform | One written form of a lexeme, with its pronunciations |
| sense | A lexeme meaning a concept (`signifier` → `signified`) |
| gloss | A definition of a concept in one language |
| example | A sentence using a sense (or, not yet linked to one, a concept) |
| concept relation, sense relation | A typed link between two concepts or two senses |

"Synset" is used only for the elements and ids of a source WN-LMF file.

## Layout

```xml
<CygnetResource id="omw-fi" label="FinnWordNet" version="2.0" language="fi"
                licence="CC BY 4.0" licence_url="https://creativecommons.org/licenses/by/4.0/"
                url="..." citation="..." email="..." built_by="cygnet-clean 0123abcd">
  <ConceptLayer>
    <Concept id="cili.i35545" class="noun" ili="i35545">
      <Provenance resource="omw-fi" version="2.0" original_id="omw-fi-02084071-n"/>
    </Concept>
  </ConceptLayer>
  <LexemeLayer>
    <Lexeme id="omw-fi-koira-n" language="fi">
      <Wordform form="koira"/>
      <Provenance resource="omw-fi" version="2.0" original_id="omw-fi-koira-n"/>
    </Lexeme>
  </LexemeLayer>
  <SenseLayer>
    <Sense id="omw-fi-koira-n-02084071-n" signifier="omw-fi-koira-n" signified="cili.i35545"/>
  </SenseLayer>
  <GlossLayer>
    <Gloss definiendum="cili.i35545" language="fi">kotieläin, joka haukkuu</Gloss>
  </GlossLayer>
  <ExampleLayer>
    <Example sense="omw-fi-koira-n-02084071-n"><AnnotatedSentence>...</AnnotatedSentence></Example>
  </ExampleLayer>
  <SenseRelationLayer>...</SenseRelationLayer>
  <ConceptRelationLayer>
    <ConceptRelation relation_type="class_hyponym_of" source="cili.i35545" target="cili.i35538"/>
  </ConceptRelationLayer>
</CygnetResource>
```

The layers come in this order, each optional.  Ids are unique within a
file: concept, lexeme and sense ids are keys, and senses, examples and
relations must name ones in the same file.  A gloss's `definiendum` and an
annotated token's `sense` are not checked, so a resource of glosses alone
(translations, CILI's definitions) can name another resource's concepts.

### Header

`id`, `label`, `version` and `language` are required.  `version` is the
source's own version.  `licence` is a name from the licence table
(`cygnet_build/licences.py`: "CC BY 4.0", "WordNet Licence", "MIT", ...)
and `licence_url` its URL.  `built_by` names the program that wrote the
file (`cygnet-clean <hash of the cleaner's code>`).  `translates` and
`inventory` are set on a translation file only.

### Concepts

`class` is one of `noun verb adj adv adp cconj sconj nref num det propn aux
pron part punct sym phrase`; there is no unknown class.  The cleaner
decides it in this order: the class CILI gives an ILI-linked concept, the
source synset's part of speech, the majority of its lemmas' parts of
speech, then its hypernyms' (or hyponyms') class in the same file.  A
concept still without one is left out, with its senses, and counted in
the log (`cyg.without_class`).

`ili` is the concept's CILI id.  `identifier` is a source's own key for a
concept shared across files (a multi-lexicon release's `dc:identifier`).

### Glosses and examples

A gloss's text may carry `AnnotatedSentence` / `AnnotatedToken` markup
naming the sense a word has.  `truncated="true"` marks a gloss the source
cut short (`truncated_suffixes` in `wordnets.toml`), or a machine
translation of one; `translated_from` names the language a
machine-translated gloss was translated from, and `source_text` the text
it translates.

An example names its `sense`, with the sense's word marked as an
`AnnotatedToken`.  A source's synset example that could not be linked to
a sense names its `concept` instead.

### Relations

Relation types are those of `cygnet_build/relations.toml` (Table 5 of the
WN-LMF 2026 paper), and the schema's enumerations are tested against it.
Each relation is stored once, in the direction its name reads (`X
class_hyponym_of Y`: X is a kind of Y); a symmetric one (`opposite`,
`similar`, `see_also`, `antonym` and their subtypes) once, from the lower
id.  The inverse is implied.

Concept relations: `hyponym_of` (`class_hyponym_of`,
`instance_hyponym_of`), `meronym_of` (`member_`, `part_`, `substance_`,
`location_`, `portion_meronym_of`), `opposite` (`gradable_`,
`complementary_`, `converse_opposite`), `similar`, `see_also`, `value_of`
(adjective to noun), `state_of`, `distinguished_by`, `causes`, `entails`,
`subevent_of`, `classifier_of`, `restrictor_of`.

Sense relations: `antonym` (`gradable_`, `complementary_`,
`converse_antonym`), `extension_of` (`metaphor_of`, `metonym_of` with
`synecdoche_of`, `generalization_of`, `specialization_of`), `see_also`.

The registry maps each WN-LMF relType to one of these, flipped where the
LMF name reads the other way (`hyponym`, `mero_part`, `has_metaphor`), or
lists it as dropped (`domain_topic`, `derivation`, `pertainym`, `other`,
...).  The cleaner counts what it drops in its log
(`cyg.relations_dropped`).  `subtype` and `subtype_label` keep a source's
finer type (the Polish wordnet's relation numbers, a `dc:type`).

### Provenance

`Provenance` children of a concept, lexeme, sense, gloss, example or
relation name the `resource`, its `version` and the item's `original_id`
in the source.

### Language codes

Every code is canonical (`cygnet_build/languages.py`): an individual
language is written as its macrolanguage where that is its usual name
(`arb` → `ar`, `cmn` → `zh`), deprecated codes are replaced (`tl` →
`fil`), and a script subtag is written only when it is not the language's
usual script (`zh-Hant`, `sr-Latn`, but `zh` for `cmn-Hans`).  `mul` is
the language of a multi-lexicon release's concepts lexicon.  The build
stops if its `.cyg` files carry codes at different levels.

## Translation files

Step 4 (`cygnet_build/mtg.py`) keeps one file of machine-translated
glosses per wordnet whose concepts lack an English gloss:

```xml
<CygnetResource id="mtg" label="Machine-translated glosses" version="argos-1"
                language="en" built_by="cygnet-mt argostranslate 1.9.6"
                translates="dn" inventory="3f9c0a1b2c4d5e6f">
  <GlossLayer>
    <Gloss definiendum="dn.synset-16705" language="en" translated_from="da"
           source_text="(større) virksomhed hvor der på industriel vis fre…"
           truncated="true">(larger) company where industrially ...<Provenance
           resource="mtg" version="argos-1"/></Gloss>
  </GlossLayer>
</CygnetResource>
```

The glosses that need translating (the wordnet's *inventory*) are its
non-English glosses, not themselves translations, of concepts that are not
CILI's and that no source glosses in English, each named by the concept id
the merge gives it.  `inventory` is the first 16 hex digits of the SHA-256
of the sorted, distinct lines `language TAB concept TAB text TAB truncated`
(text with its whitespace collapsed, truncated `0` or `1`) of the source
glosses the file covers: those it translates and those the model has no
translation for.  `version` is the MT model.  A file whose `inventory` and
`version` match the wordnet's inventory now and the current model is used
as it is; any other is rebuilt, reusing the translations whose
`source_text` is unchanged.

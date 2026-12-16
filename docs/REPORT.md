# Wordnet Quality Reports

`scripts/report.py` scans one or more cleaned wordnets (Step 1's `.cyg`
files in `bin/cyg/`, with their logs in `bin/cygnets_presynth/`; a cleaned
WN-LMF file written with `--with-lmf` works too) and produces a human-readable summary of every issue that would cause Cygnet to
silently drop or modify data — phrased for upstream wordnet maintainers who
may not be familiar with Cygnet's internals.

For the complementary question — not "what's wrong" but "how big is it and
what's it made of" — see `paper/db_statistics.py`:

```bash
uv run python paper/db_statistics.py --md > reports/_statistics.md
```

It reports overall counts (languages, concepts, lexemes, senses, relations,
glosses, examples) plus breakdowns by class and relation type,
read directly from the built `web/cygnet.db`.

---

## Generating a report

```bash
# Report for a single wordnet
uv run python scripts/report.py bin/cyg/own-pt-1.0.0.cyg

# Report for every wordnet (appends a separator between each)
uv run python scripts/report.py --all

# Save to a file
uv run python scripts/report.py --all > reports/all.txt

# Markdown output (suitable for GitHub Issues or wikis)
uv run python scripts/report.py --md bin/cyg/dn-2025-07-03.cyg
```

The report is purely informational — it writes to stdout and always exits 0.

---

## One Markdown report per wordnet

`--all`/`--md` concatenates every wordnet into a single stream. To get one
Markdown file per wordnet instead (e.g. for browsing individually in
`reports/`, or linking a specific wordnet's report from an issue), loop over
the .cyg files yourself and redirect each invocation:

```bash
mkdir -p reports
for f in bin/cyg/*.cyg; do
  stem=$(basename "$f" .cyg)
  uv run python scripts/report.py --md "$f" > "reports/${stem}.md"
done
```

This produces `reports/own-pt-1.0.0.md`, `reports/wordnet_lv-1.0.md`, etc. —
one file per resource.

Each `uv run` invocation re-resolves the environment, so looping like this
over all ~200 wordnets takes several minutes.

---

## Cross-wordnet issue summary

`--summary` re-groups every wordnet's issues by *issue type* instead of by
file, so you can see how one kind of problem (e.g. "Concepts without
definitions") is distributed across every wordnet at a glance, ranked
worst-first:

```bash
# Plain text, every wordnet in bin/cyg/
uv run python scripts/report.py --summary

# Markdown
uv run python scripts/report.py --md --summary > reports/_summary.md

# Restrict to specific files (otherwise --summary implies --all)
uv run python scripts/report.py --summary bin/cyg/wordnet_lv-1.0.cyg bin/cyg/estwn-2.7.0.cyg
```

This is the better tool when the question is "which wordnets have issue X
and how much" rather than "what's wrong with wordnet Y" — e.g. it's how the
two `Unrecognised part-of-speech code` entries below were found to span
`estwn`/`odwn-nl`/`wordnet_lv` (shared empty-string code) and `kenet` (code
`'i'`) respectively.

Within a single wordnet's report, when one concept dominates the raw
`failed_matches` log (e.g. a common, heavily-inflected word with many
corpus examples that all fail morphological matching), the **Example
sentences not matched to a sense** section samples across distinct
concepts rather than showing the same one N times — so a 10-item sample is
representative of the file's spread of problems, not just whichever concept
happened to appear first.

`--summary`'s output always opens with a **Senses per lemma, by wordnet**
table, ranked highest-first regardless of issue severity. A healthy wordnet
is usually in the low single digits; a ratio of dozens or more is a strong
signal of a conversion bug rather than genuine polysemy — e.g. a bilingual
dictionary converter linking one lemma to every synset that matches its
gloss, instead of just the correct sense (this is exactly how
`ancientgreek-grc`'s ~37/lemma ratio and the resulting POS-mismatch flood
were traced back to a specific bug in its upstream converter script).

---

## What the report checks

Issues are grouped into three severity levels: **CRITICAL** (data is lost),
**WARNING** (possible errors), and **INFO** (for awareness).

### Sources used

The script combines three sources, using whichever are available:

| Source | When available |
|---|---|
| The cleaned file itself (`.cyg`, or a cleaned WN-LMF file) | Always |
| `bin/cygnets_presynth/{name}_log.json` | After Step 1 (`01_clean.py`), which writes it there for each source |
| `bin/relation_conflicts.json` | After running the full build (`build.sh`) |

---

### CRITICAL issues — data is lost

| Issue | Cause | What Cygnet does |
|---|---|---|
| **Concepts without definitions** | `<Synset>` in this file has no `<Definition>` | Synset and all its senses are deleted |
| **Word entries with no wordforms** | `<LexicalEntry>` whose `<Lemma>` has no `writtenForm` | Entry and all its senses are dropped |
| **Hypernym loops (within this file)** | A set of `hypernym`/`instance_hypernym` relations forms a cycle internally | The relation that closes the loop is removed |
| **Hypernym cycles spanning multiple wordnets** | A relation from this file creates a cycle when combined with relations already merged from other wordnets, caught immediately after this file is merged | The offending relation is removed; the existing cross-wordnet chain is shown. Wordnets merged earlier win, so wordnets in `cygnet_build.merge.LOW_TRUST_RESOURCES` are merged last |
| **Redundant hypernym relations** (INFO) | A hypernym relation joins two concepts that a longer hypernym path of this wordnet's own also joins (A under B under C, and A directly under C) | Removed from the merged database and from the cleaned WN-LMF file (the transitive reduction).  A relation redundant only through another wordnet's relations is removed from the database but not reported, and stays in the file |
| **Relations reversed relative to another wordnet** | This file asserts `A hypernym B` but another wordnet already established `B hypernym A` | The conflicting relation is skipped |
| **Duplicate IDs** | A synset, entry, or sense ID appears more than once | Duplicate concepts crash the build; duplicate entries/senses are merged or skipped |
| **Unrecognised part-of-speech code** | A `<Synset>` or `<Lemma>` uses a `partOfSpeech` value Cygnet doesn't recognise (valid: `n`, `v`, `a`, `r`, `s`, `c`, `p`, `x`, `u`) — including a missing/empty attribute | The concept's class is taken from CILI, its lemmas or its hyponymy neighbours instead (a cleaned WN-LMF file has the part of speech of that class; an entry has its synsets', when they agree) |
| **Concepts with no class** | No class from CILI, the synset's part of speech, its lemmas or its hyponymy neighbours | The concept is left out, with its senses |

### WARNING issues — possible errors

| Issue | Cause | What Cygnet does |
|---|---|---|
| **Contradictory relations within this file** | Same directed relation asserted in both directions (e.g. `A hypernym B` and `B hypernym A`) | First accepted; second skipped. Concept IDs are shown with their wordforms (e.g. `dog hypernym animal`) |
| **Example sentences with no matching sense annotations** | `<Example>` is still under its `<Synset>`: the cleaner found no sense's word in it to move it under | Discarded (not in the `.cyg` file): Cygnet has no examples of concepts |
| **ili values that are not ILIs** | An `ili` attribute that is not `i` and digits, `""` or `"in"` (e.g. with spaces) | Treated as no ILI: the concept gets its own id |
| **Self-referential relations** | A `<SynsetRelation>` or `<SenseRelation>` targets the element it sits in | Dropped by the cleaner |
| **POS mismatches: synset vs CILI concept** | Synset's declared POS differs from CILI's record for the same concept | CILI's class is used; the synset's POS is ignored |
| **POS mismatches: lexeme vs its concept** | An entry's POS differs from the POS of a concept it senses | Cygnet keeps one class, on the concept; the lexeme has none, so the sense stays with it; may indicate a wrong sense link |
| **Relations with incompatible POS categories** | Source and target have POS categories that are incompatible for the relation type | Relation skipped |
| **Senses with unresolvable synset (cleaning time)** | `<Sense synset="…">` named a synset not in the source file | Sense absent from the cleaned file |
| **Example sentences not matched to a sense (cleaning time)** | Two sub-cases: (1) the synset had no senses so no wordforms could be identified — marked `no senses/wordforms found`; (2) the target lemma could not be matched in the sentence after morphological analysis | Discarded, and counted in the log's `cyg.examples` |

### INFO issues — for awareness

| Issue | Cause | What Cygnet does |
|---|---|---|
| **Non-standard relation types** | Relation type is not in the GWA standard set | Not kept unless it is in Cygnet's registry; other tools may not understand it |
| **Relations Cygnet does not keep** | Relation type is not in Cygnet's relation registry (`cygnet_build/relations.toml`, Table 5 of the WN-LMF 2026 paper): `domain_topic`, `derivation`, `pertainym`, the semantic roles, ... | Dropped by the cleaner and counted per type |
| **Concept relations already covered by another wordnet** | Relation is a duplicate of one already loaded from another source | Silently ignored (stored once) |
| **Synsets without a CILI mapping** | Synset has no ILI and becomes a concept of this wordnet only | Not interlinked with other wordnets |
| **Defined concepts with no senses in this file** | Concept has a gloss but no word sense in this file links to it | Remains a concept with a gloss and no senses unless another wordnet provides senses |

---

## Sending a report to an upstream maintainer

When filing a bug report with an upstream wordnet team, the most actionable
sections are:

- **Relations reversed relative to another wordnet** — typically indicates
  hypernym direction is inverted (more-general → more-specific instead of
  more-specific → more-general). Show the table of examples.

- **Hypernym cycles** — the "existing chain" shows the path already in the
  database, helping the maintainer identify which link in their hierarchy
  is incorrect. This can surface a genuine error in a wordnet that looks
  clean on its own — it only becomes visible once other wordnets are merged
  in.

- **Concepts without definitions** — straightforward: a synset ID is missing
  its gloss.

The Markdown output (`--md`) is convenient for pasting directly into a GitHub
Issue or a wiki page.

---

## Relation direction convention

In a WN-LMF source, Cygnet expects the Global WordNet Association's
directions:

| Relation | Direction |
|---|---|
| `hypernym` | more-specific → more-general (`dog hypernym animal`) |
| `hyponym` | more-general → more-specific (the inverse; need not be asserted) |
| `mero_member` | whole → part (`forest mero_member tree`) |
| `holo_member` | part → whole (the inverse) |
| `causes` | cause → effect |
| `entails` | entailing → entailed |

Asserting one direction of each pair is enough.  Cygnet stores each
relation once, under the name of its registry (`cygnet_build/relations.toml`,
Table 5 of the WN-LMF 2026 paper), in the direction the name reads:
`dog class_hyponym_of animal`, `tree member_meronym_of forest`; a reader
(the page, the `cyg` library) supplies the inverse.  A source whose
relations run systematically the wrong way is found by Step 0 and swapped
by the cleaner.

See the [Global WordNet LMF schema](https://globalwordnet.github.io/schemas/)
for the full WN-LMF relation type list.

# Using Cygnet for your own project

This guide walks through everything needed to deploy Cygnet's build pipeline
and web UI for your own wordnet project — from an initial `wordnets.toml` to a
live GitHub Pages site with downloadable databases.

**Working example:** [davidmoeljadi/OJW](https://github.com/davidmoeljadi/OJW)
uses exactly this workflow for the Old Javanese Wordnet.

---

## Overview

The end result is:

- `docs/index.html` — the Cygnet web UI, branded for your project
- `docs/local.json` — your site config
- `docs/relations.json` — the relation names and colours
- `docs/data/` and `docs/summaries/` — the **static data** the page reads:
  the search index, the concepts, the glosses, the relation graph and
  one summary per wordnet, precomputed by the build
- Two gzipped SQLite databases attached to a GitHub release, for people who
  want to query the data themselves (from Python, say):
  - `myproject.db.gz` — main lexical database
  - `myproject-provenance.db.gz` — per-row source attribution

With the static data beside it, the page downloads no database: a search
reads a few kilobytes.  The databases are large, so they are attached to a
GitHub release rather than committed, and the Data tab links to them there.

A site without `docs/data/` still works: the page then downloads the whole
database from beside `index.html` before the first search, as it did before
the static data existed.  The page, its static data and its database must
come from the same Cygnet: since December 2026 the page reads only schema-2
databases and web-data format 2 (`docs/SCHEMA.md`), so a site that takes the
new `index.html` must rebuild its data and databases with the same Cygnet
version.

---

## Prerequisites

- [uv](https://github.com/astral-sh/uv) — Python package manager
- `curl`, `tar`, `xz`, `wget` (for archive downloads)
- `xmlstarlet` (for XML manipulation)
- `libxml2`, `libxslt` (for XML validation)

```bash
# Debian/Ubuntu
sudo apt-get install -y curl tar xz-utils wget xmlstarlet libxml2-dev libxslt-dev

# macOS
brew install curl wget xmlstarlet libxml2 libxslt
```

---

## Step 1 — Set up your project directory

Create a directory for your project alongside the cygnet checkout:

```
myproject/          ← your project
cygnet/             ← this repo (same parent)
```

Inside `myproject/`, you need at minimum:

```
myproject/
├── etc/
│   ├── wordnets.toml   ← which wordnets to include
│   └── local.json      ← UI branding and config
├── build.sh            ← builds XML → DBs → docs/
├── run.sh              ← serves docs/ locally for testing
└── docs/               ← populated by build.sh; served by GitHub Pages
```

---

## Step 2 — Configure `etc/wordnets.toml`

List every wordnet to include as a `[[wordnet]]` table.  Its `url` points
to a file or archive in
[Global WordNet LMF](https://globalwordnet.github.io/schemas/) format, or to
a `.cyg` file (`docs/CYG_FORMAT.md`).  The language of each wordnet is read
from the file itself; the language of its glosses often is not, and
`gloss_language` says where it comes from.

```toml
# etc/wordnets.toml

[[wordnet]]
url = "https://en-word.net/static/english-wordnet-2025.xml.gz"
gloss_language = "en"

[[wordnet]]
url = "https://github.com/omwn/omw-data/releases/download/v2.0/omw-id-2.0.tar.xz"
gloss_language = "id"

# Your own wordnet (pre-built XML will be placed here by build.sh):
[[wordnet]]
url = "https://github.com/yourorg/yourproject/releases/latest/download/yourwn.tar.xz"
gloss_language = "en"     # its glosses are written in English

# A wordnet that gives every Definition a language attribute itself:
[[wordnet]]
url = "https://github.com/omwn/omw-pronoun/releases/download/v0.2.1/omw-pronoun-0.2.1.tar.xz"
gloss_language = "labelled"
```

Each table has two required keys; the others are optional:

| Key | Meaning |
|---|---|
| `url` | Where to download the wordnet (required) |
| `gloss_language` | Where the language of the wordnet's glosses (WN-LMF `Definition`s) comes from (required), set by hand.  **`"labelled"`**: the source gives every `Definition` a `language` attribute, and the labels are used; a `Definition` without one, or with one that cannot be made a valid language code, is an error, and the source fails to clean (Step 1 reports it, naming the synset).  **A language code**: the language of the `Definition`s the source leaves unlabelled (and of any whose label cannot be made valid, which the log counts); a valid label the source gives always wins, so a partly labelled source (the Chinese Open Wordnet, Wordnet Bahasa and the Japanese wordnet label their few English glosses `en`) gives the language of the rest.  Many wordnets give English glosses without saying so, copied from the Princeton WordNet or written in English (FinnWordNet, Open Dutch WordNet, the Latin and Ancient Greek wordnets, the TUFS wordnets), so the code is set by hand, not taken from the lexicon: say `"en"` for those, and the wordnet's own language for the rest.  The language is written on every `Definition` of the cleaned WN-LMF file and every `Gloss` of the `.cyg` file; English glosses then merge with the concept's English gloss, and are not machine-translated.  Step 1 prints, per source and language, how many glosses took their language from the source's labels and how many from `gloss_language` (`cyg.gloss_language_from` in the cleaning log).  The build stops, naming the wordnet, if it is missing or neither `"labelled"` nor a valid language code (`mul` is refused).  A `.cyg` source's glosses already carry their language: there it is checked but not used. |
| `language` | A language code to use instead of the one the source gives, for a source whose code is wrong |
| `truncated_suffixes` | Endings that mark a gloss the source cut short, e.g. `["...", "…"]`; such glosses are marked `truncated="true"` in the `.cyg` file, and so are their machine translations |
| `drop_relations` | Relation types to leave out of the source, as it writes them (the WN-LMF `relType`, or the `dc:type` of an `other`), e.g. `["attribute"]`, for a source that uses a relation for something else than its name means; the cleaning log counts what was left out |
| `publications` | What to cite for the wordnet: a list of keys of `publications.bib`, the main one first (see below).  Without it the site shows the citation the source gives |

Files may be `.xml`, `.xml.gz` or `.xml.xz`, and archives `.tar.gz` or
`.tar.xz`; cygnet's downloader handles them all.  A `.cyg`, `.cyg.gz` or
`.cyg.xz` file is downloaded, validated against `docs/cygnet.xsd` and used
as it is.

**Publications.**  `publications.bib` (beside `wordnets.toml`) has the BibTeX
entries, with keys of the form `surnameYEARkeyword` (`bond2013linking`).  A
resource that is not downloaded from `wordnets.toml` names its own in a
`[[resource]]` table, by the id the site lists it under:

```toml
[[resource]]
code = "cili"
publications = ["bond2016cili"]
```

After a change, write `publications.json`, which goes beside `index.html`
(from a clone of Cygnet; the paths are your project's):

```bash
uv run python -m cygnet_build.publications --bib ../etc/publications.bib \
    --wordnets-toml ../etc/wordnets.toml --local ../etc/local.json \
    --output ../docs/publications.json
```

The build records which wordnet has which keys, so those show after the next
build.  The file is optional: without it the page has the sources' citations.

The older format, one key per language with a list of URLs
(`en = ["https://..."]`, with `mul = [...]` for the multi-lexicon
releases), is still read, with a deprecation warning; convert it to the
list above.  It cannot give `gloss_language`, so its glosses without a
language of their own take their lexicon's.

Language codes are written canonically in the `.cyg` files
(`cygnet_build/languages.py`): an individual language is written as its
macrolanguage where that is its usual name (`arb` → `ar`, `cmn` → `zh`,
`zsm` → `ms`), deprecated codes are replaced (`tl` → `fil`), and a script
subtag is dropped when it is the language's usual script (`cmn-Hans` →
`zh`, while `zh-Hant` keeps it).  A source whose code cannot be made valid
fails, and the build stops if the codes of all its `.cyg` files are not at
one level (say `cmn` beside `zh`).

### Multi-lexicon releases

Some releases, such as omw-pronoun and omw-kin, bundle a *concepts* lexicon
(`language="mul"`) with one lexicon per language.  The concepts lexicon holds
unlexicalised synsets with the definitions and the hierarchy.  Each synset's
`dc:identifier` (e.g. `KinDiv:Fa;Br;So`) links it to its concept, since most of
these concepts have no ILI yet.  List such a release like any other
wordnet; the build recognises it from its concepts lexicon:

```toml
[[wordnet]]
url = "https://github.com/omwn/omw-kinship/releases/download/v0.1/omw-kin-0.1.tar.xz"
gloss_language = "en"
```

Its `gloss_language` holds for all of its lexicons.  The OMW releases give
every `Definition` `language="en"`, so Cygnet's `wordnets.toml` says
`gloss_language = "labelled"` for them.

Cygnet then:

- keeps the concepts lexicon's synsets, relations and code-like lemmas
  (e.g. `Fa;Br;So`, shown under the language "Multiple languages");
- merges every synset with the same `dc:identifier` into one concept (the
  CILI concept if it has an ILI);
- drops recorded lexical gaps (`lexicalized="false"` in a language lexicon);
- by default keeps only languages that already have another wordnet in the
  build (codes compared after normalisation, so a member's `arb` matches a
  wordnet's `ar`).  Pass
  `--all-languages` to `build.sh` to keep every language — for a site built
  just for the release.

A release may also hold the concepts lexicon alone, with the words in each
language's own wordnet (e.g. omw-ntumc, whose concepts the Japanese, Chinese
and Czech wordnets name).  Every other wordnet in the build is linked to the
concepts of the multi-lexicon releases: a synset whose `dc:identifier` is that of a
concept joins it, so its words appear on the shared concept and it needs no
gloss of its own.  If the synset has an ILI, the ILI decides instead; a
gloss the wordnet gives itself is kept.

### Machine-translated glosses

A concept that only has glosses in other languages can get an English one
by machine translation (Step 4, `cygnet_build/mtg.py`).  All the
translations are kept in one file, `<work dir>/bin/cyg/translations.cyg.gz`,
each with the concept, language and exact text of the gloss it
translates.  Every build compares it with the glosses, and the merge uses
the translations whose gloss is unchanged.  To translate, pass
`--with-translate` to `build.sh` (it needs the `translate` extra, installed
with `uv sync --extra translate`: Argos Translate, and transformers for
the languages Argos has no model for, which are translated with the
OPUS-MT models pinned in `cygnet_build/data/mt_models.toml`; a model is
downloaded per language, and a large wordnet takes hours): only the glosses without a translation
of their current text are translated, and the translations of glosses
that have gone are dropped, so keep `translations.cyg.gz` between builds.
`bin/translated_glosses.jsonl` is a journal of every gloss translated: if
a run is interrupted, the next one picks up where it stopped.
`--translate-budget MINUTES` stops translating after so long and builds
with what there is; `--retranslate-all` translates everything again.
Without `--with-translate` the build goes on without the translations it
lacks.  To start from Cygnet's own translations, download its file
(`uv run python -m cygnet_build.mtg fetch <work dir>/bin/cyg/translations.cyg.gz`,
from the `translated-glosses` GitHub release); a wordnet that is in
Cygnet's build then needs only the glosses Cygnet's file lacks.

---

## Step 3 — Configure `etc/local.json`

All fields are optional — omit anything you don't need to override.

```json
{
  "_comment": "Cygnet UI config for My Wordnet.",

  "title":   "My Wordnet",
  "name":    "MWN",
  "tagline": "A lexical resource for Language X",
  "icon":    "📚",

  "databases": {
    "main": {
      "filename":    "mywn.db.gz",
      "url":         "https://github.com/yourorg/yourproject/releases/latest/download/mywn.db.gz",
      "description": "Main lexical database — concepts, lexemes, wordforms, senses, glosses, examples."
    },
    "provenance": {
      "filename":    "mywn-provenance.db.gz",
      "url":         "https://github.com/yourorg/yourproject/releases/latest/download/mywn-provenance.db.gz",
      "description": "Provenance records tracing every data point back to its source."
    }
  },

  "logo": {
    "src": "mylogo.svg",
    "url": "https://github.com/yourorg/yourproject",
    "alt": "My Wordnet",
    "name": "MWN"
  },

  "header": "<strong>Preview build</strong> — data updated 2025-01-01.",

  "footer": {
    "text": "Produced with the support of",
    "logos": [
      { "src": "logo1.png", "alt": "Funder A", "url": "https://fundera.org/" },
      { "src": "logo2.png", "alt": "Funder B", "url": "https://funderb.org/", "height": "4rem" }
    ]
  },

  "about": {
    "intro": "<p>My Wordnet covers Language X.</p><p>Developed by Jane Doe. Source code on <a href='https://github.com/yourorg/yourproject' style='text-decoration:underline'>GitHub</a>.</p>",
    "citation": "If you use My Wordnet, please cite Doe (2025).",
    "languageData": "My Wordnet is a standalone resource covering Language X, linked to English through the concepts of the Collaborative Interlingual Index."
  },

  "searchLanguage": "kaw",
  "displayLanguage": "kaw",

  "publications": [
    "Jane Doe (2025). My Wordnet. In <em>Proceedings of GWC 2025</em>."
  ]
}
```

### Header layout

The header is one row on a wide screen, with two parts that are
independently customisable at its ends:

```
[ icon  title ]  [ tabs ]  [ search box  ⓘ ] [ ⚙ ]  [ logo.name  logo.src ]
  (left side)                                           (right side)
```

On a narrower screen it wraps: the left and right sides on the first line,
then the tabs, then the search box.

- **Left side**: controlled by `icon`, `title`, and optionally `url`.
  By default clicking the title resets the search.  Set `url` to link
  the title to an external page instead (opens in a new tab).
- **Right side**: controlled by the `logo` object.  Set `logo.name`
  to show your project's short name to the left of your logo image,
  mirroring the layout of the left side.  Set `logo` to `null` to hide
  the right side entirely.

### Field reference

| Field | Default | Effect |
|---|---|---|
| `title` | `"Cygnet"` | Page `<title>` and header heading (left side) |
| `name` | value of `title` | Short name used in prose (e.g. "The MWN databases…") |
| `tagline` | — | Appended to `<title>` as `— tagline` |
| `icon` | `"🦢"` | Emoji (or an image's path) shown to the left of the title in the header, and as the tab icon.  The page draws an emoji icon in the device's own emoji font, as in the header, which browsers on a computer show.  Phone browsers (every one on an iPhone) show a tab icon only from image files linked in the page: run `uv run python scripts/make_icons.py <web dir>` to make them (`favicon.ico` and `apple-touch-icon.png`, beside `index.html`; an emoji is drawn from Noto Emoji), and again when the icon changes |
| `url` | — | URL for the title link (left side); omit to use click-to-reset-search behaviour |
| `databases.main.filename` | `"cygnet.db.gz"` | Main DB filename; fetched from the same directory as `index.html` |
| `databases.main.url` | — | Download URL for the main DB (shown in the Data tab). Give it when the database is not served beside the page: without it the Data tab links the file only if it is there, and otherwise shows its name with no link |
| `databases.main.description` | — | One-line description shown in the Data tab |
| `databases.provenance.filename` | `"provenance.db.gz"` | Provenance DB filename; same directory as `index.html` |
| `databases.provenance.url` | — | Download URL for the provenance DB (shown in the Data tab) |
| `databases.provenance.description` | — | One-line description shown in the Data tab |
| `lmf.url` | `"lmf/"` | Where the cleaned WN-LMF archives (`web/lmf/<id>-<version>.tar.gz`, one per wordnet, made only by `build.sh --with-lmf`) are served from; each wordnet's summary page links there. Attach them to the release and give its download URL, or copy `web/lmf/` next to `index.html` |
| `data.url` | `"data/"` | Where the static data (`web/data/`: the manifest, the search index, the packed concepts) is served from. Another host must allow cross-origin reads and answer HTTP `Range` requests |
| `data.wholeFileMax` | `1048576` | Packed data files of a pack smaller than this many bytes are fetched whole, with no `Range` request; larger ones are read in parts. GitHub Pages answers `Range`. On a host that does not, set this above the size of your largest pack (`data/manifest.json` lists them), so that every pack is fetched whole |
| `logo` | OMW logo | Header logo object `{src, url, alt, name}`; `null` to hide right side |
| `logo.src` | — | Image path (relative to `index.html`) or URL |
| `logo.url` | — | Link URL; omit to render image without a hyperlink |
| `logo.alt` | `""` | Alt text for the logo image |
| `logo.name` | — | Short text shown to the left of the logo image (same bold style as `title`) |
| `header` | — | HTML banner shown below the nav bar |
| `footer` | — | Footer content. Object form: `{text?, logos?: [{src, alt, url?, height?}]}`. Also accepts a raw HTML string for backwards compatibility. Omit to hide the footer entirely. |
| `repository` | — | URL of the site's source repository. The About tab then has a "Source code" section linking to it and, for a GitHub repository, to its issues. Omit to leave the section out |
| `about.intro` | — | HTML replacing the About intro paragraphs |
| `about.citation` | — | HTML replacing the citation guidance |
| `about.languageData` | — | HTML introducing the About tab's list of contributing wordnets |
| `publications` | — | Listed as "See also" under the About tab's citations: keys of `publications.json` (Step 2), or HTML strings |
| `citations` | — | Papers to cite, in the About tab's Citation section: keys of `publications.json` (Step 2), or `{key, text, bibtex}`; `text` is HTML, `bibtex` the BibTeX entry, which its Copy button copies exactly |
| `python` | — | `{package, url, docs}`: the Data tab's Python section (a link to PyPI, `url` defaulting to `https://pypi.org/project/<package>/`, and a quickstart for the `cyg` library). Omit to leave it out |
| `searchLanguage` | — | Language code (or array of codes) to pre-select in the search language filter on load; URL params override this. Use the code the lexicon itself gives (see below) |
| `displayLanguage` | `"en"` | Language code for the default display language (glosses and concept labels); overridden by `localStorage` if the user has previously changed it manually. Use the code the lexicon itself gives (see below) |

**Language codes.**  `searchLanguage` and `displayLanguage` take the language
code the build stores, which is the lexicon's `language` attribute written
canonically (see Step 2): the Chinese Open Wordnet's lexicon says
`cmn-Hans`, which the build stores as `zh`, so its site needs `"zh"`.
`languages` in the built `data/manifest.json` lists the codes.  A code the
data does not have gives no error: searches in that language just find
nothing.

A full template is at [`notes/local.json.example`](../notes/local.json.example).

---

## Step 4 — Write `build.sh`

Your `build.sh` should:

1. Build your wordnet XML (project-specific)
2. Call `cygnet/build.sh --work-dir` to run the pipeline
3. Copy the UI and databases to `docs/`

### Starting from a `.tab` file (OMW TSV format)

Many Open Multilingual Wordnet resources are distributed as `.tab` files rather
than WN-LMF XML.  To convert, use the `tsv2lmf.py` script from the
[omw-data](https://github.com/omwn/omw-data) repository and the ILI map from
[cili](https://github.com/globalwordnet/cili):

```bash
git clone https://github.com/omwn/omw-data.git external/omw-data
git clone https://github.com/globalwordnet/cili.git external/cili

pushd external/omw-data/scripts
python3 tsv2lmf.py \
    "$OLDPWD/my-wordnet.tab" \
    "$OLDPWD/build/mywn-VERSION/mywn-VERSION.xml" \
    --id='mywn' \
    --label='My Wordnet' \
    --language='xyz' \
    --version="$VERSION" \
    --email='contact@example.org' \
    --license='https://creativecommons.org/licenses/by/4.0/' \
    --url='https://github.com/yourorg/yourproject' \
    --citation="$(cat etc/citation.rst)" \
    --requires=omw-en:2.0 \
    --ili-map="$OLDPWD/external/cili/ili-map-pwn30.tab"
popd
```

The `.tab` header line must have **four** tab-separated fields (after `##`):
`label`, `language`, `url`, `license`.  If your file only has three (no URL),
prepend a fixed header before passing it to `tsv2lmf.py`:

```bash
{ printf '## My Wordnet\txyz\thttps://github.com/yourorg/yourproject\tCC BY 4.0\n'
  tail -n +2 my-wordnet.tab
} > build/my-wordnet-fixed.tab
```

### Minimal `build.sh` example (adapt to your own XML build):

```bash
#!/usr/bin/env bash
#
# build.sh — builds myproject databases and deploys the web UI to docs/.
#
# Usage: bash build.sh
# Outputs:
#   docs/            — web UI ready for GitHub Pages
#   build/mywn-*.tar.xz — packaged WordNet LMF archive (for release)

set -euo pipefail

VERSION="2026.01.01"
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
CYGNET_DIR="$(cd "$PROJECT_DIR/../cygnet" && pwd)"
CYGNET_WORK="$PROJECT_DIR/build/cygnet-work"

# ── 1. Build your wordnet XML ────────────────────────────────────────────────
# (your own steps here — produce build/mywn-VERSION/mywn-VERSION.xml)

# ── 2. Run the Cygnet pipeline ───────────────────────────────────────────────
mkdir -p "$CYGNET_WORK/bin/raw_wns"
cp "$PROJECT_DIR/etc/wordnets.toml" "$CYGNET_WORK/wordnets.toml"
cp "$PROJECT_DIR/build/mywn-$VERSION/mywn-$VERSION.xml" \
   "$CYGNET_WORK/bin/raw_wns/mywn-$VERSION.xml"

bash "$CYGNET_DIR/build.sh" --work-dir "$CYGNET_WORK"

# ── 3. Deploy to docs/ ───────────────────────────────────────────────────────
mkdir -p "$PROJECT_DIR/docs"
cp "$CYGNET_DIR/web/index.html"          "$PROJECT_DIR/docs/"
cp "$CYGNET_DIR/web/relations.json"      "$PROJECT_DIR/docs/"
cp "$PROJECT_DIR/etc/local.json"         "$PROJECT_DIR/docs/"
cp "$CYGNET_WORK/web/cygnet.db.gz"       "$PROJECT_DIR/docs/mywn.db.gz"
cp "$CYGNET_WORK/web/provenance.db.gz"   "$PROJECT_DIR/docs/mywn-provenance.db.gz"
rm -rf "$PROJECT_DIR/docs/summaries"
cp -r "$CYGNET_WORK/web/summaries"       "$PROJECT_DIR/docs/summaries"
rm -rf "$PROJECT_DIR/docs/data"
cp -r "$CYGNET_WORK/web/data"            "$PROJECT_DIR/docs/data"
```

Step 2 puts your own XML in the work directory before the build.  That is
kept only when `wordnets.toml` gives the wordnet as a single `.xml` file of
the same name.  If it gives an archive (`.tar.xz`), the build downloads the
archive again and replaces the file you put there.  To build from a file or
archive on disk, give its path in `wordnets.toml` as a `file://` URL: a
relative path is relative to the work directory.

`--work-dir` may be relative: it is relative to the directory the build is
started from.

The last two lines copy the **static data** (`web/data/`): the search index,
the concepts, the labels, the glosses and the relation graph, precomputed
so that the page can search, show concepts and find paths without downloading
the database.  It is a few dozen files, named for the build.  Their size
follows the wordnets in the build, and the English base is most of it: OEWN
with one wordnet of 67,000 concepts gives 65 MB in a few dozen files (the packs are cut into parts of at most 4 MB).
See Step 6 for whether to commit it.  It is optional: without
`docs/data/` the page loads the whole database before the first search, as it
always did.  With it, the page loads no database: `mywn.db.gz` and
`mywn-provenance.db.gz` need not be served beside the page, and can be release
downloads only.  Then give each database's `url` in `local.json` (Step 3), so
that the Data tab can link to it.  If you do serve them, copy the static data together with the
databases of the same build, never on its own.  `WEB_UI.md` describes
the files.

The `--work-dir` flag tells cygnet's pipeline to use that directory for
intermediate files instead of cygnet's own `bin/` and `web/`.  Cygnet also
seeds the work directory's `wordnets.toml` from the provided one and skips
running the test suite (tests are cygnet-internal).

The pipeline's first product is your wordnet cleaned into the Cygnet
format, `$CYGNET_WORK/bin/cyg/mywn-VERSION.cyg` (`CYG_FORMAT.md`), with
`$CYGNET_WORK/bin/cygnets_presynth/mywn-VERSION_log.json` listing what was
changed or dropped; the merge reads the `.cyg` files only.
`uv run python scripts/report.py --md <file>` (run in the cygnet
directory) turns the log into a report of the issues found, phrased for
the wordnet's maintainers — see `REPORT.md`.  With `build.sh --with-lmf`
(off by default), Step 1 also writes a cleaned WN-LMF copy,
`bin/cygnets_presynth/mywn-VERSION.xml` (version suffixed `.cyg-lmf`), which
loads in the `wn` library and validates against the WN-LMF 1.4 DTD; after
the merge, the pipeline's `06_package_lmf.py` removes from it the hyponymy
the merge removed, writes the result to
`$CYGNET_WORK/bin/lmf/mywn-VERSION.xml` (the file to send upstream), and
packages it with its log, the release's `citation.bib`, `README` and
`LICENSE` (a `citation.bib` is made from the header when the release has
none) as `$CYGNET_WORK/web/lmf/mywn-VERSION.tar.gz`, which the wordnet's
summary page in the UI then offers for download beside the original release
(see `lmf.url` in the field reference).  Without the flag no archive is made
and the summary page offers only the original release.

### Links by original id

`#/search?id=<synset id>` opens the concept of the synset that a source
wordnet gave that id (e.g. `#/search?id=omw-kin-Fa-Br-So`).  Unlike
`#/search?concept=<rowid>`, it survives rebuilds, so use it for links from
outside, such as a CILI proposal's `dc:source`.  Any wordnet's id for the
synset works, not only that of the wordnet that first brought the concept in.

With the static data (`docs/data/`, above) the link is resolved from the
data's ids pack with one or two small reads.  If several wordnets use the same
id, the one the id begins with is taken (LMF ids begin with their lexicon's
id); name another with `&wn=<resource code>`.  A synset that is not in the
build (one the cleaner left out) gives a message that says so.  Without the static data the page loads the whole provenance
database to resolve the link.

---

## Step 5 — Add `run.sh` for local testing

```bash
#!/usr/bin/env bash
# Serve docs/ locally for testing.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec bash "$SCRIPT_DIR/../cygnet/run.sh" "$SCRIPT_DIR/docs"
```

After running `bash build.sh`, start the server with:

```bash
bash run.sh
```

The terminal prints a URL like `http://localhost:8801`.  Open it in a browser:
the UI reads `docs/local.json` and the static data in `docs/data/`.  Use this
server and not `python3 -m http.server`: the page reads the larger data files
in parts, with HTTP `Range` requests, which the plain server does not answer.

---

## Step 6 — Set up `.gitignore`

The database files are large binaries that belong in a GitHub release, not in
git history.  Add them to `.gitignore`:

```
*~
.venv/
build/
external/
docs/*.db.gz
```

Commit `docs/index.html`, `docs/relations.json`, `docs/local.json` and any
logo you name in `local.json`: these are small and needed for GitHub Pages to
serve the UI.

`docs/summaries/` (one small JSON file per resource, for its page, opened from the About tab's list of wordnets) and
`docs/data/` must also reach the site, and change completely with every
build.  There are two ways:

- **Commit them**, if they are small (check with `du -sh docs/data`).  Each
  rebuild then adds their full size to the repository's history.
- **Attach them to the release** and unpack them when the site is deployed,
  if they are tens of megabytes.  Add `docs/data/` and `docs/summaries/` to
  `.gitignore`, and deploy with a GitHub Actions workflow instead of *Deploy
  from a branch* (Step 7).  Cygnet does this: its
  [`release.yml`](../.github/workflows/release.yml) attaches `data.tar` and
  `summaries.tar.gz`, and its [`pages.yml`](../.github/workflows/pages.yml)
  downloads and unpacks them into the directory it publishes.

Either way, regenerate both whenever you rebuild, together with the page.

---

## Step 7 — Enable GitHub Pages

1. Go to your repository on GitHub → **Settings → Pages**.
2. Under *Source*, choose **Deploy from a branch**.
3. Select branch `main` (or `master`) and folder **`/docs`**.
4. Click **Save**.

GitHub will publish `https://<org>.github.io/<repo>/` within a minute.  If
`docs/data/` is committed the site is complete.  If you attach the static data
to the release instead (Step 6), choose **GitHub Actions** as the source and
deploy with a workflow that unpacks it.

---

## Step 8 — Create a GitHub release and attach the databases

The databases are for download: the Data tab links to the `url` of
`databases.main` and `databases.provenance` in `local.json`.  The page itself
loads `databases.main.filename` and `databases.provenance.filename`, from the
same directory as `index.html`, only when the site has no static data.

### Option A — release manually via the CLI

```bash
# Tag the release
git tag 2026.01.01
git push origin 2026.01.01

# Create the release and upload the databases
gh release create 2026.01.01 \
  --title "My Wordnet 2026.01.01" \
  --notes "Initial release." \
  docs/mywn.db.gz \
  docs/mywn-provenance.db.gz
```

If you also package your wordnet as a WordNet LMF archive (recommended, for
interoperability), attach that too:

```bash
gh release create 2026.01.01 \
  --title "My Wordnet 2026.01.01" \
  --notes "Initial release." \
  docs/mywn.db.gz \
  docs/mywn-provenance.db.gz \
  build/mywn-2026.01.01.tar.xz
```

### Option B — release via the GitHub web UI

1. Go to **Releases → Draft a new release**.
2. Create a new tag (e.g. `2026.01.01`).
3. Drag `mywn.db.gz`, `mywn-provenance.db.gz` (and optionally the `.tar.xz`)
   into the asset upload box.
4. Click **Publish release**.

### Recommended: automate with GitHub Actions

For repeatable releases, add a workflow that builds and uploads the databases
automatically.  See cygnet's own
[`.github/workflows/release.yml`](../.github/workflows/release.yml) for a
complete example — it caches the downloaded source archives so re-builds are
fast.

---

## Step 9 — Verify the live site

Open `https://<org>.github.io/<repo>/` in a browser.

- The page should show your project name and branding.
- The Data tab should list your databases with the correct filenames and URLs.
- Clicking the download links should reach the release assets.
- A search should answer at once.  In the browser's network panel you should
  see requests under `data/` and none for a `.db.gz` file.  If the page says
  it is downloading the database, `data/manifest.json` is not being served.

A site without static data fetches and decompresses the database on first
load, then caches it in IndexedDB.  If the old Cygnet databases appear instead
of yours there, the browser has cached an older version.  The cache is
invalidated automatically when the DB filename or server modification time
changes.  You can also force a reset via
**About → Cache → Clear cached database**.

---

## ARASAAC pictogram images

Cygnet displays [ARASAAC](https://arasaac.org) pictograms alongside concepts
when a matching image exists.  The mapping from ILIs to pictogram IDs
is pre-built and committed to the cygnet repo at `data/araasac-ili.json`.

When you build with `--work-dir`, cygnet automatically copies this file into
your work directory so the ARASAAC step works without any extra configuration.

**To regenerate the mapping** (e.g. after ARASAAC releases new pictograms):

```bash
cd /path/to/cygnet
uv run cygnet_build/steps/08_arasaac.py --rebuild
git add data/araasac-ili.json
git commit -m "Refresh ARASAAC ILI mapping"
```

**To patch an existing external database** without a full rebuild:

```bash
cp /path/to/cygnet/data/araasac-ili.json myproject/build/cygnet-work/data/
cd myproject/build/cygnet-work
uv run --project /path/to/cygnet \
    python3 /path/to/cygnet/cygnet_build/steps/08_arasaac.py
gzip -k -9 -f web/cygnet.db
cp web/cygnet.db.gz myproject/docs/mywn.db.gz
```

---

## Updating to a new Cygnet release

When a new version of cygnet is released:

1. Pull the latest cygnet code: `git -C ../cygnet pull`
2. Re-run `bash build.sh` in your project directory to regenerate `docs/` with
   the updated `index.html`, `relations.json`, static data and databases.
   Never update the page alone across a change of the schema or of the
   web-data format (December 2026: schema 2, format 2).
3. Commit the updated `docs/` static files and publish a new release with the
   new databases attached.

A `wordnets.toml` in the older by-language format still builds, with a
warning; convert it to the `[[wordnet]]` list (Step 2).  Since December
2026 every `[[wordnet]]` needs a `gloss_language` (Step 2): add one to
each before rebuilding.  A site whose
Pages workflow compiles the page with Cygnet's `scripts/compile_page.py`
at a pinned Cygnet commit should check that path when it moves the pin
(the script was briefly in `tools/` during the December 2026 refactor).

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| UI shows `myproject.db.gz` names | Running `cygnet/run.sh` directly instead of your project's `run.sh` | Run `bash run.sh` from your project directory |
| No wordnets / empty browser tab | DB not loaded; check browser console | Confirm the DB file is in `docs/` (for local testing) or published as a release asset (for production) |
| DB filename appears but no data | `wordnets.toml` URLs unreachable during build | Check for download errors in build output |
| Build stops: "language codes are not at one level" | Two sources give the same language at different levels (e.g. a `.cyg` source with `cmn` beside a wordnet with `zh`) | Fix the `.cyg` source's code, or give `language` for the source in `wordnets.toml` |
| Pages shows old content | GitHub Pages cache | Wait a minute; hard-reload with Ctrl+Shift+R |

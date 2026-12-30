# Cygnet

[![Tests](https://github.com/omwn/cygnet/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/omwn/cygnet/actions/workflows/tests.yml)
[![cyg library tests](https://github.com/omwn/cygnet/actions/workflows/lib-tests.yml/badge.svg?branch=main)](https://github.com/omwn/cygnet/actions/workflows/lib-tests.yml)
[![Site](https://github.com/omwn/cygnet/actions/workflows/pages.yml/badge.svg)](https://cygnet.maudslay.eu/)
[![Database release](https://img.shields.io/github/v/release/omwn/cygnet?label=database)](https://github.com/omwn/cygnet/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/cyg?label=cyg)](https://pypi.org/project/cyg/)
[![Licence: MIT](https://img.shields.io/github/license/omwn/cygnet)](LICENSE)

Cygnet is a merged multilingual wordnet covering 67 languages.  It combines [Open English WordNet](https://en-word.net/),
[OMW Data](https://github.com/omwn/omw-data), [TUFS](https://github.com/omwn/tufs),
[OdeNet](https://github.com/hdaSprachtechnologie/odenet),
[DanNet](https://github.com/kuhumcst/DanNet), [plWordNet](https://plwordnet.pwr.wroc.pl/),
and some 200 other wordnets into a single SQLite database, indexed by the
[Collaborative Interlingual Index (CILI)](https://github.com/globalwordnet/cili).

| Metric | Count |
|---|---|
| Concepts | ~408,000 |
| Lexemes | ~2,320,000 |
| Senses | ~3,770,000 |
| Wordnets | 204 |
| Languages | 67 |

(Counts of release 2026.12.19, rounded; each release's summaries give the
exact ones.)

The database is browsable at **[cygnet.maudslay.eu](https://cygnet.maudslay.eu)**
and queryable directly as a SQLite file, or from Python with the
[`cyg`](lib/README.md) library (`pip install cyg`).

It is made and maintained by Rowan Hall Maudslay and Francis Bond.

---

## Languages

Wordnet sources are configured in `wordnets.toml`.  Release 2026.12.19 covers:
[Abui](https://en.wikipedia.org/wiki/Abui_language), Afrikaans, Albanian,
Ancient Greek, Arabic, Basque, Bulgarian, Burmese, Cantonese, Catalan,
Central Kurdish, Chinese, Coptic, Croatian, Danish, Dutch, English,
Estonian, Filipino, Finnish, French, Galician, German, Greek, Hebrew, Hmong
Daw, Hungarian, Icelandic, Indonesian, Irish, Italian, Japanese, Kawi (Old
Javanese), Khmer, Korean, Lao, Latin, Latvian, Lithuanian, Malay, Mongolian,
North Levantine Arabic, Northern Sotho, Norwegian Bokmål, Norwegian Nynorsk,
Old Irish, Polish, Portuguese, Romanian, Russian, Scottish Gaelic, Slovak,
Slovenian, Spanish, Swedish, Tatar, Thai, Tswana, Turkish, Ukrainian, Urdu,
Uzbek, Venda, Vietnamese, Welsh, Xhosa, and Zulu.

To add a wordnet, append a `[[wordnet]]` entry with its `url` and its
`gloss_language` (the language of the glosses it does not label itself,
often `"en"`, or `"labelled"` if it labels every gloss) to `wordnets.toml` and re-run `build.sh`; its languages are read from the
files themselves.

---

## Building

### Prerequisites

- [uv](https://github.com/astral-sh/uv) (Python package manager)
- `curl`, `tar`, `xz`
- `libxml2-dev`, `libxslt-dev` (system packages)

```bash
sudo apt-get install -y libxml2-dev libxslt-dev   # Debian/Ubuntu
brew install libxml2 libxslt                        # macOS
```

### Full build

```bash
bash build.sh
```

This downloads all source wordnet archives (~700 MB), builds the databases, and
runs the test suite.  Intermediate download files are cached in `bin/` so
re-running is fast if the sources haven't changed.

### WN-LMF outputs only

```bash
./scripts/build_lmf.sh                  # or: ./scripts/build_lmf.sh --work-dir DIR
```

One command for anyone who wants the WN-LMF files rather than the web
site: it runs `build.sh --with-lmf --with-lmf-xml --skip-tests` (other
flags are passed on) and writes each source's cleaned WN-LMF file to
`bin/lmf/` (packaged in `web/lmf/`) and the merged Cygnet to `cygnet.xml`
and `cygnet_small.xml`.  `./scripts/build_lmf.sh --help` says more.

### Build options

| Flag | Effect |
|---|---|
| `--download-only` | Download sources without building |
| `--build-only` | Build from existing sources without downloading |
| `--skip-tests` | Skip the test suite |
| `--without-glosstag` | Leave out the GlossTag layer, the sense-tagged English glosses (Steps 2–3), which a build adds by default, and do not download GlossTag |
| `--with-translate` | Machine-translate the glosses that have no translation of their current text by the current model in `bin/cyg/translations.cyg.gz` (requires the `translate` extra, `uv sync --extra translate`: Argos Translate, and OPUS-MT through transformers for the languages Argos has no model for; slow).  Without it Step 4 only reports how many lack one |
| `--retranslate-all` | Translate every gloss again, ignoring the translation file and the journal (implies `--with-translate`).  To resume an interrupted run, run again without it |
| `--translate-budget MINUTES` | Stop translating after `MINUTES`, keep what is done, and build with that; the rest is left for the next run |
| `--with-cyg-xml` | Also export the merged database as one `.cyg` file, `cygnet.cyg`, and validate it against `docs/cygnet.xsd` (Step 9) |
| `--with-lmf-xml` | Also export the merged database as WN-LMF 1.4 and validate it: `cygnet.xml` with provenance in `dc:source` (~680 MB) and `cygnet_small.xml` without (Step 9) |
| `--with-lmf` | Also write each source's cleaned WN-LMF file (Step 1), remove from it the hyponymy the merge removed, write it to `bin/lmf/` and package it for download, as `web/lmf/<id>-<version>.tar.gz` with its log, citation and licence (Step 6), and link each wordnet's summary page to it.  Off by default: the merge reads the `.cyg` files only, and the archives are not part of a Cygnet release |
| `--translate-only` | Run only Steps 0, 1 and 4 with `--with-translate`, to bring the translation file up to date (used by the release workflow and `scripts/upload_translations.sh`) |
| `--all-languages` | Keep every language of the multi-lexicon releases (OMW Kinship, ...), not only those that have another wordnet in the build; for local, per-project builds |
| `--work-dir DIR` | Use `DIR` as the root for `bin/`, `web/` etc. (reads `DIR/wordnets.toml` if there is one); skips the tests |

`bash build.sh --help` lists them all.

### Pipeline

`build.sh` downloads the wordnets listed in `wordnets.toml` into
`bin/raw_wns/`, then:

1. checks every wordnet's relation directions against OEWN (Step 0,
   `cygnet_build/steps/00_check_relation_directions.py`);
2. cleans each source into a `.cyg` file, `bin/cyg/<id>-<version>.cyg`
   (the Cygnet format, `docs/CYG_FORMAT.md`), with a `_log.json` in
   `bin/cygnets_presynth/` listing every change, and writes the CILI
   release (`bin/cili.tsv`) as `bin/cyg/cili.cyg` (Step 1,
   `cygnet_build/clean.py`).  With `--with-lmf` it also writes the best
   WN-LMF 1.4 file it can make of each source,
   `bin/cygnets_presynth/<id>-<version>.xml`, which loads in the `wn`
   library, validates, and can be sent upstream as the wordnet with the
   fixes applied (clean licence and language code, a partOfSpeech where
   the source has none; the source's own partOfSpeech letters and
   relation types are kept).  Each is checked against the WN-LMF 1.4 DTD
   as it is written: the result is in its log (`dtd`), and Step 1 ends
   with the list of the files that are not valid, which are the ones whose
   source has a fault the cleaner does not repair (an id that is not an
   XML name, for one).  A source that is already a `.cyg` file is
   validated and copied to `bin/cyg/` unchanged;
3. writes the GlossTag layer, `bin/cyg/glosstag.cyg` (Steps 2–3,
   `cygnet_build/glosstag.py`): the English gloss of each PWN 3.0
   concept with its words tagged with their senses, from the own-pt
   continuation of the Princeton WordNet Gloss Corpus (downloaded to
   `bin/glosstag/` at a pinned commit, each file checked against
   `cygnet_build/data/glosstag-ann.sha256`).  Each PWN 3.0 sense key is
   resolved to an OEWN sense (by OEWN's sense id for the key, else by
   the ILI of the key's synset and the lemma; no other guess);
   `bin/glosstag_log.json` lists the keys left unresolved, which are left
   out.  The layer is
   not a wordnet.  The merge keeps its gloss as the concept's English
   gloss, before CILI's and OEWN's, and the web page links each tagged
   word to its sense;
4. checks the machine-translated glosses (Step 4,
   `cygnet_build/mtg.py`): one file, `bin/cyg/translations.cyg.gz`, holds
   an English translation of each gloss of a concept that lacks an
   English gloss, with the concept, language and exact text of the gloss
   it translates.  Without `--with-translate` the step only reports how
   many glosses lack a translation; with it, each gloss whose exact text
   has no translation by the current model is translated, and the
   translations of glosses that have gone are dropped.  A release brings
   the file of the rolling `translated-glosses` GitHub release up to
   date the same way, within a time budget;
5. merges the `.cyg` files, and nothing else, into `web/cygnet.db` and
   `web/provenance.db` (Step 5, `cygnet_build/merge.py`; schema in
   `docs/SCHEMA.md`), optionally finishes each cleaned WN-LMF file
   (removing the hyponymy the merge removed: across classes, closing a
   cycle, or the reverse of an earlier wordnet's) into `bin/lmf/` and
   packages it for download (Step 6, `--with-lmf`), then adds language names and ARASAAC
   pictogram ids (Steps 7–8);
6. optionally exports the database back out as one `.cyg` file
   (`--with-cyg-xml`) or as WN-LMF (`--with-lmf-xml`) (Step 9).

Each step is a script in `cygnet_build/steps/`, numbered in the order
`build.sh` runs it (`01_clean.py` … `09_export.py`); the code they share is
the `cygnet_build` package.

The intermediate files and their conventions are described in
[`docs/SCHEMA.md`](docs/SCHEMA.md); the issues
the cleaner finds can be reported per wordnet with `scripts/report.py`
([`docs/REPORT.md`](docs/REPORT.md)).

### Repository layout

| Path | What it is |
|---|---|
| `build.sh`, `run.sh`, `wordnets.toml`, `sites.toml` | The build, the local server, the wordnets built (a flat list of `[[wordnet]]` tables), the sites that deploy the page |
| `publications.bib` | The publications of the wordnets, by the keys `wordnets.toml` gives them; the site's BibTeX comes from it (`uv run python -m cygnet_build.publications`; on a push to main that changes it or `wordnets.toml`, `.github/workflows/publications.yml` does this, commits `web/publications.json` and deploys the site) |
| `cygnet_build/` | The build package: cleaning into `.cyg`, the relation registry (`relations.toml`), merging, the translation files, the static data packs, the exports |
| `cygnet_build/steps/` | The build steps, numbered in the order `build.sh` runs them |
| `web/` | The page (`index.html`), its configuration (`local.json`) and the build's outputs |
| `lib/` | The `cyg` Python library, published on PyPI ([`lib/README.md`](lib/README.md)) |
| `scripts/` | Release and maintenance tools: the dev server, page compiler, release file list, translation upload, Zenodo upload, reports, the WN-LMF build (`build_lmf.sh`), the pre-push hook |
| `paper/` | Figures, tables and `\fact` values for the papers |
| `docs/` | The schema, the `.cyg` format, customisation, the cleaning report, sites, the web UI and publishing `cyg`; `docs/history/` for finished plans |
| `notes/` | Working notes and plans |
| `tests/` | The test suite (the library's own tests are in `lib/tests/`) |
| `.github/workflows/` | Tests, the database release, the Pages deployment, the translation check, the Zenodo upload, and the library's tests and release |

### Outputs

| File | Size | Description |
|---|---|---|
| `bin/cyg/` | | One `.cyg` file per source lexicon, `cili.cyg`, the GlossTag layer `glosstag.cyg`, and the translation file `translations.cyg.gz`: what the merge reads |
| `bin/cygnets_presynth/` | | The cleaning logs (`<id>_log.json`), and with `--with-lmf` the cleaned WN-LMF files as Step 1 writes them |
| `bin/lmf/` | | Only with `--with-lmf`: the cleaned WN-LMF files with the merge's hyponymy removals (Step 6), each with its log |
| `web/lmf/` | ~200 MB | Only with `--with-lmf`: each cleaned file packaged for download (`<id>-<version>.tar.gz` with log, citation and licence); not attached to releases |
| `web/cygnet.db` | ~219 MB | Main SQLite database |
| `web/cygnet.db.gz` | ~89 MB | Compressed (released asset) |
| `web/provenance.db` | ~201 MB | Per-row source attribution |
| `web/provenance.db.gz` | ~70 MB | Compressed (released asset) |
| `web/data/`, `web/summaries/` | | The static data the page reads (packs, labels, glosses, the relation graph, the manifest) and the resources' summaries (released as `data.tar` and `summaries.tar.gz`) |

### Local web UI

```bash
bash run.sh
```

Opens a local HTTP server at `http://localhost:8000` serving `web/index.html`.
The page must be served over HTTP (not `file://`) because it uses `fetch()` to
load its data.

---

## Querying the database

The database is a plain SQLite file.  Any SQLite client can query it:

```python
import sqlite3
con = sqlite3.connect('web/cygnet.db')

# Find all English senses of "dog"
rows = con.execute('''
    SELECT w.form, s.sense_number, substr(g.gloss, 1, 60) AS gloss
    FROM wordforms w
    JOIN lexemes x   ON w.lexeme_rowid = x.rowid
    JOIN languages l ON x.language_rowid = l.rowid
    JOIN senses s    ON s.lexeme_rowid = x.rowid
    LEFT JOIN glosses g ON g.concept_rowid = s.concept_rowid
        AND g.language_rowid = l.rowid
    WHERE w.normalised_form = 'dog' AND l.code = 'en'
    ORDER BY s.sense_number
''').fetchall()
for form, idx, gloss in rows:
    print(f'{form}#{idx}  {gloss}')
```

For detailed schema documentation and more query examples see
[`docs/SCHEMA.md`](docs/SCHEMA.md).

### From Python: the `cyg` library

The [`cyg`](lib/README.md) library (in `lib/`, published on PyPI) queries
the database in the same vocabulary, downloading the latest release the
first time:

```bash
pip install cyg
```

```python
from cyg import Cygnet

db = Cygnet()
dog = db.concepts(form="dog", langs="en", pos="noun")[0]
print(dog.ili, dog.gloss("en").text)
print([s.lemma for s in dog.senses(["fr", "ja"])])
print(dog.hypernyms())        # hyponym_of and its subtypes
```

See [`lib/README.md`](lib/README.md) for the API, and
[`docs/PUBLISHING_CYG.md`](docs/PUBLISHING_CYG.md) for how a new version is
released.

---

## Web UI

The web interface (`web/index.html`) is a single-file React app that runs
entirely in the browser.  It reads the static data the build writes
(`web/data/`: packed concept and search records, labels, glosses and the
relation graph), fetching only the parts it needs, and loads a database
with [sql.js](https://sql.js.org/) (SQLite compiled to WebAssembly) only
for what that data lacks.  No server-side component is needed.

The app is written in JSX, which Babel compiles in the browser, so editing
`web/index.html` needs no build step.  The published site compiles it ahead
(`python3 scripts/compile_page.py web/index.html OUT.html`, which needs
Node.js), so visitors skip about 4 seconds of compiling on every page load.

**Search modes** (detected automatically):

| Input | Mode |
|---|---|
| `dog` | Exact lemma match |
| `dog*`, `*ness` | Glob pattern |
| `i46360`, `cili.i46360` | ILI lookup |
| `def:domesticated animal` | Gloss search |

**Tabs**: *Browse* (search and the concept and sense views); *About* (what
Cygnet is, its statistics, the papers to cite with their BibTeX to copy,
and the contributing wordnets and other resources, ARASAAC's pictograms
among them, each wordnet with a page of its own and its citation); *Data*
(the [`cyg`](https://pypi.org/project/cyg/) Python library, the easiest way
to the data, with a quickstart, and the databases to download).

See [`docs/WEB_UI.md`](docs/WEB_UI.md) for developer documentation.

### Customising the web UI

For a full guide to deploying Cygnet for your own project — including
`wordnets.toml`, `local.json`, `build.sh`, releases, and GitHub Pages — see
**[`docs/CUSTOMISE.md`](docs/CUSTOMISE.md)**.  The
[Old Javanese Wordnet](https://github.com/davidmoeljadi/OJW) is a working
example.

To deploy `web/index.html` for a different project, create a `web/local.json`
file alongside it.  All fields are optional — omit any you don't need:

```json
{
  "title":       "My Wordnet",
    "icon":        "📚",

  "databases": {
    "main":       { "filename": "myproject.db.gz",            "url": "https://github.com/myorg/myproject/releases/latest/download/myproject.db.gz" },
    "provenance": { "filename": "myproject-provenance.db.gz", "url": "https://github.com/myorg/myproject/releases/latest/download/myproject-provenance.db.gz" }
  },

  "logo": {
    "src": "mylogo.svg",
    "url": "https://myproject.org",
    "alt": "My Project",
    "name": "MWN"
  },

  "header": "<strong>Preview build</strong> — data updated 2025-01-01.",
  "footer": "Built by the <a href='https://mylab.org'>My Lab</a> team.",

  "about": {
    "intro":    "<p>My Wordnet covers X languages…</p>",
    "citation": "If you use this resource, please cite Doe (2025)."
  },

  "publications": [
    "Jane Doe (2025). My Wordnet. In <em>Proceedings of GWC 2025</em>."
  ]
}
```

| Field | Effect |
|---|---|
| `title` | Header h1 and browser `<title>` |
| `tagline` | Appended to `<title>` as `— tagline` |
| `icon` | Emoji shown in the header and as the favicon (on phones too, once `scripts/make_icons.py` has made the icon files) |
| `url` | URL for the title (left side of header); omit to use click-to-home behaviour |
| `databases.main` | Main DB: `filename` (loaded by the UI) and `url` + `description` (shown in the Data tab) |
| `databases.provenance` | Provenance DB: same fields |
| `logo` | Header logo (`{src, url, alt, name}`); `name` shown left of image; `null` to hide |
| `header` | HTML banner below the nav bar |
| `footer` | HTML replacing the footer |
| `about.intro` | HTML replacing the About tab intro paragraphs |
| `about.citation` | HTML replacing the citation guidance in About |
| `publications` | Listed as "See also" under the About tab's citations: keys of `publications.json`, or HTML strings |
| `citations` | Papers to cite, in the About tab: keys of `publications.json`, or `{key, text, bibtex}`, `text` HTML, `bibtex` the entry, copied exactly |
| `python` | `{package, url, docs}`: the Data tab's Python section, with its quickstart for the `cyg` library; omit to leave it out |

Fields marked as "HTML" (`header`, `footer`, `about.*`, `publications`, `citations[].text`) are injected as raw HTML — treat them as trusted configuration, equivalent to editing the HTML file directly. Do not populate them from untrusted user input.

This table lists the most commonly used fields. For the full reference (including `name`, `databases`, `about.languageData`, `searchLanguage`, `displayLanguage`, and more) see [`docs/CUSTOMISE.md`](docs/CUSTOMISE.md) or the annotated template at [`notes/local.json.example`](notes/local.json.example).

---

## Tests

```bash
uv run pytest tests/ -v
```

- **Unit tests** (`tests/test_*.py`) — Python pipeline logic
- **UI tests** (`tests/test_ui.py`) — Playwright/Chromium end-to-end tests
  against a small test database built from `tests/wordnets/`

The suite runs on 4 workers by default (pytest-xdist, set in `pyproject.toml`);
add `-n 0` to run serially, e.g. when debugging a single test.

The core tests take about 20 seconds; the UI tests under a minute.  The UI
tests load the page as it is published, with its JSX compiled
(`scripts/compile_page.py`, which needs Node.js), and serve the CDN
libraries from `.pytest_cache/d/cdn`.
To run only the core tests:

```bash
uv run pytest tests/ -q --ignore=tests/test_ui.py
```

GitHub Actions (`.github/workflows/tests.yml`) runs the full suite on every
push to `main` and every pull request, and before each release build.

A pre-push hook in `scripts/hooks/` runs the core tests before each push,
and the UI tests as well when the push changes `web/`, `cygnet_build/`, `scripts/` or `tests/`
(`CYGNET_UI_TESTS=1 git push` runs them anyway), and the `cyg` library's
tests when it changes `lib/`.  Install it
once per clone:

```bash
git config core.hooksPath scripts/hooks
```

The `cyg` library's tests are separate (`lib/tests/`, run in CI by
`.github/workflows/lib-tests.yml`); the main suite does not collect them.
To run them: `cd lib && uv run --isolated --with pytest --with pytest-cov
--with-editable . pytest -q`.

---

## Releases

Releases are published automatically by GitHub Actions when a tag is pushed.

### Tag format

Tags use a **date-based** scheme: `YYYY.MM.DD` (e.g. `2026.03.14`).
If more than one release is needed on the same day, append a counter:
`2026.03.14.1`.

### How to make a release

**Option A — tag locally and push:**
```bash
git tag 2026.03.14
git push origin 2026.03.14
```

**Option B — trigger manually via GitHub Actions:**
```bash
gh workflow run release.yml -f tag=2026.03.14
```

Or go to *Actions → Build and release databases → Run workflow* in the GitHub UI.
A manual run also takes `translate_budget` (minutes to spend translating,
default 240) and `retranslate_all` (translate every gloss again), e.g.
`gh workflow run release.yml -f tag=2026.03.14 -f translate_budget=300`.

### What the release workflow does

`.github/workflows/release.yml`:

1. Runs the test suite (`tests.yml`).
2. Restores cached wordnet source archives from GitHub's cache (keyed on
   `build.sh`); downloads any missing archives on a cache miss.
3. Fetches the translation file (`translations.cyg.gz`) from the rolling
   `translated-glosses` release; none yet is not an error.
4. Translates the glosses that are new or changed since it was made
   (Steps 0, 1 and 4, `build.sh --translate-only`; every gloss with
   `retranslate_all`), with the Argos models restored from GitHub's
   cache, for at most `translate_budget` minutes (default 240, under
   GitHub's 6-hour job limit).  What does not fit is left for the next
   release, and the log says how many glosses that is.
5. If the file changed, uploads it to the `translated-glosses` release,
   with the run's status (`translations-status.json`).
6. Builds `web/cygnet.db` and `web/provenance.db` from scratch
   (`build.sh --build-only --skip-tests`), with the translations of the
   glosses as they are now.
7. Creates a GitHub release named `Cygnet <tag>`, its notes written by
   `scripts/release_notes.py`: the pull requests merged since the last
   release (GitHub's notes), then every commit since it, so work pushed
   straight to `main` is listed too.  It attaches:
   - `cygnet.db.gz` (~430 MB)
   - `provenance.db.gz` (~210 MB)
   - `summaries.tar.gz`, the wordnets' summary pages;
   - `data.tar`, the static data the page reads.
8. Starts the GitHub Pages deployment of that release (`pages.yml`).

No cleaned WN-LMF archives and no merged export are attached: those are
local options (`--with-lmf`, `--with-cyg-xml`, `--with-lmf-xml`).

### Machine-translated glosses

All machine-translated glosses are in one file, `translations.cyg.gz`, on
the rolling `translated-glosses` GitHub release.  Every release translates
what is new or changed, within its time budget.  To translate without a
budget, e.g. after adding a large wordnet or changing the MT model
(`mtg.MT_MODEL` for Argos, a pinned revision in
`cygnet_build/data/mt_models.toml` for an OPUS-MT language), run it
locally and publish the file.  Step 4 ends by saying how many concepts
still have no English gloss, and why (no gloss at all, no MT model for
their languages, or a translation that failed or was not run):

```bash
uv sync --extra translate
./scripts/upload_translations.sh                    # new and changed glosses
./scripts/upload_translations.sh --retranslate-all  # every gloss, reusing nothing
./scripts/upload_translations.sh --resume           # go on after an interruption
```

It fetches the published file (not with `--retranslate-all` or
`--resume`), runs `build.sh --translate-only`, and uploads the file if it
changed.  The local journal `bin/translated_glosses.jsonl` records every
gloss as it is translated, so an interrupted run resumes where it
stopped; it is never published.  `.github/workflows/check-wordnets.yml`
opens an issue each day while `wordnets.toml` names a wordnet that no
complete translation run has seen, or the last run left glosses
untranslated.

### The `cyg` library

The library has its own tags, `cyg-vX.Y.Z`, and its own workflow
(`lib-release.yml`), which publishes it to PyPI by Trusted Publishing; a
`cyg-v` tag never starts a database build.  See
[`docs/PUBLISHING_CYG.md`](docs/PUBLISHING_CYG.md).

### GitHub Pages

The web interface is automatically deployed to GitHub Pages when a release is
published. Forks that mirror the site need to trigger the Pages workflow
manually after each upstream release:

```bash
gh workflow run pages.yml
```

---

## Sources and acknowledgements

Each wordnet's publications and licence are on its page (from the site's
About tab); the BibTeX is in `publications.bib`, by the keys that
`wordnets.toml` gives.  Besides the wordnets:

* **CILI**, the concepts and their English glosses: Francis Bond, Piek
  Vossen, John McCrae and Christiane Fellbaum. 2016. CILI: the
  Collaborative Interlingual Index. In *Proceedings of the 8th Global
  WordNet Conference*, pages 50–57.  CC BY 4.0.
* **GlossTag**, the sense tags of the English glosses: the Princeton
  WordNet Gloss Corpus (WordNet Gloss Disambiguation Project, Princeton
  University, 2008), as completed and corrected by the own-pt project,
  [own-pt/glosstag](https://github.com/own-pt/glosstag) (commit
  `1a900ac`, 2023):
  * Alexandre Rademaker, Bruno Cuconato, Alessandra Cid, Alexandre
    Tessarollo and Henrique Andrade. 2019. Completing the Princeton
    Annotated Gloss Corpus Project. In *Proceedings of the 10th Global
    Wordnet Conference*, pages 378–386, Wroclaw, Poland. Global Wordnet
    Association. DOI: 10.18653/v1/2019.gwc-1.48
  * Alexandre Rademaker, Abhishek Basu and Rajkiran Veluri. 2023.
    Semantic Parsing and Sense Tagging the Princeton WordNet Gloss
    Corpus. In *Proceedings of the 12th Global Wordnet Conference*,
    pages 243–253, Donostia - San Sebastian. Global Wordnet
    Association. DOI: 10.18653/v1/2023.gwc-1.30

  It is distributed under the WordNet 3.0 licence (free use, copying,
  modification and distribution, keeping Princeton's copyright notice:
  "WordNet Gloss Disambiguation Project Copyright 2008 by Princeton
  University").
* **Cygnet Machine-Translated English Glosses** (resource `mtg`, CC BY-SA
  4.0, versioned by the date of the run that last changed them): the English glosses of
  concepts that no source glosses in English are machine-translated with
  [Argos Translate](https://github.com/argosopentech/argos-translate)
  (MIT licence) and, for the languages it has no model for (Afrikaans,
  Scottish Gaelic, Sepedi, Setswana, Tshivenda, isiXhosa, isiZulu), with
  [OPUS-MT](https://github.com/Helsinki-NLP/Opus-MT) models of the
  University of Helsinki (Apache 2.0), listed with their pinned revisions
  in `cygnet_build/data/mt_models.toml`: Jörg Tiedemann and Santhosh
  Thottingal. 2020. OPUS-MT – Building open translation services for the
  World. In *Proceedings of the 22nd Annual Conference of the European
  Association for Machine Translation*, pages 479–480, Lisboa, Portugal.
  Each translation names the model that made it.

---

## Contributing

To add a wordnet, see **[`CONTRIBUTING.md`](CONTRIBUTING.md)** for the full
guide — format requirements, licence rules, validation steps, and how to
submit.

Bug reports and pull requests are welcome on
[GitHub](https://github.com/omwn/cygnet).

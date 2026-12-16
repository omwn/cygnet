# Cygnet

Cygnet is a merged multilingual wordnet covering 30+ languages and ~121,000
concepts.  It combines [Open English WordNet](https://en-word.net/),
[OMW Data](https://github.com/omwn/omw-data), [TUFS](https://github.com/omwn/tufs),
[OdeNet](https://github.com/hdaSprachtechnologie/odenet),
[DanNet](https://github.com/kuhumcst/DanNet), and several other wordnets into a
single SQLite database, indexed by the
[Collaborative Interlingual Index (CILI)](https://github.com/globalwordnet/cili).

| Metric | Count |
|---|---|
| Concepts | ~180,000 |
| Lexemes (entries) | ~1,400,000 |
| Senses | ~2,100,000 |
| Languages | 40+ |

The database is browsable at  **[cygnet.maudslay.eu](http://cygnet.maudslay.eu)** or **[fcbond.github.io/cygnet](https://fcbond.github.io/cygnet)**
and queryable directly as a SQLite file.

It is made and maintained by Rowan Hall Maudslay and Francis Bond.

---

## Languages

Wordnet sources are configured in `wordnets.toml`.  Current coverage includes:
Arabic, Assamese, Basque, Bulgarian, Burmese, Cantonese, Catalan, Chinese
(Mandarin), Croatian, Danish, Dutch, Finnish, Filipino, French, Galician,
German, Greek, Hebrew, Icelandic, Indonesian, Italian, Japanese, Khmer, Korean,
Kurdish (Kurmanji), Lao, Latvian, Lithuanian, Malay, Mongolian, Norwegian
(Bokmål & Nynorsk), Polish, Portuguese, Romanian, Russian, Slovak, Slovenian,
Albanian, Spanish, Swedish, Thai, Turkish, Urdu, Vietnamese, and
[Abui](https://en.wikipedia.org/wiki/Abui_language).

To add a wordnet, append a `[[wordnet]]` entry with its `url` to
`wordnets.toml` and re-run `build.sh`; its languages are read from the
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

### Build options

| Flag | Effect |
|---|---|
| `--download-only` | Download sources without building |
| `--build-only` | Build from existing sources without downloading |
| `--skip-tests` | Skip the test suite |
| `--with-glosstag` | Add Princeton GlossTag sense annotations (requires WordNet 3.0 GlossTag corpus in `bin/WordNet-3.0/`) |
| `--with-translate` | Machine-translate the glosses of the wordnets whose translation file is stale or missing (requires argostranslate, `uv sync --extra translate`; slow).  Without it Step 4 checks the translation files and reports the stale ones |
| `--with-cyg-xml` | Also export the merged database as one `.cyg` file, `cygnet.cyg`, and validate it against `docs/cygnet.xsd` (Step 9) |
| `--with-lmf-xml` | Also export the merged database as WN-LMF 1.4 and validate it: `cygnet.xml` with provenance in `dc:source` (~680 MB) and `cygnet_small.xml` without (Step 9) |
| `--with-clmf` | Also write each source's cleaned WN-LMF file (Step 1) and package it for download, as `web/lmf/<id>-<version>.tar.gz` with its log, citation and licence (Step 6), and link each wordnet's summary page to it.  Off by default: the merge reads the `.cyg` files only, and the archives are not part of a Cygnet release |

### Pipeline

`build.sh` downloads the wordnets listed in `wordnets.toml` into
`bin/raw_wns/`, then:

1. checks every wordnet's relation directions against OEWN (Step 0,
   `cygnet_build/steps/00_check_relation_directions.py`);
2. cleans each source into a `.cyg` file, `bin/cyg/<id>-<version>.cyg`
   (the Cygnet format, `docs/CYG_FORMAT.md`), with a `_log.json` in
   `bin/cygnets_presynth/` listing every change, and writes the CILI
   release (`bin/cili.tsv`) as `bin/cyg/cili.cyg` (Step 1,
   `cygnet_build/clean.py`).  With `--with-clmf` it also writes the best
   WN-LMF 1.4 file it can make of each source,
   `bin/cygnets_presynth/<id>-<version>.xml`, which loads in the `wn`
   library, validates, and can be sent upstream as the wordnet with the
   fixes applied.  A source that is already a `.cyg` file is validated and
   copied to `bin/cyg/` unchanged;
3. optionally adds GlossTag sense annotations to `cili.cyg` (Steps 2–3);
4. checks the machine-translated glosses (Step 4,
   `cygnet_build/mtg.py`): one file per wordnet whose concepts lack an
   English gloss, `bin/cyg/translations/<id>.cyg.gz`, holding English
   translations of its glosses.  Its root records a hash of the source
   glosses it covers and the MT model; a file whose hash and model match
   the wordnet's glosses now is used as it is, a stale one is reported
   (and pruned of translations of glosses that changed) or, with
   `--with-translate`, rebuilt, translating only the new and changed
   glosses.  A release takes the files from the rolling
   `translated-glosses` GitHub release, which
   `scripts/upload_translations.sh` brings up to date (translation never
   runs in CI);
5. merges the `.cyg` files, and nothing else, into `web/cygnet.db` and
   `web/provenance.db` (Step 5, `cygnet_build/merge.py`; schema in
   `docs/SCHEMA.md`), optionally packages each cleaned WN-LMF file for
   download (Step 6, `--with-clmf`), then adds language names and ARASAAC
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
| `build.sh`, `run.sh`, `wordnets.toml`, `sites.toml` | The build, the local server, the wordnets built, the sites that deploy the page |
| `cygnet_build/` | The build package: cleaning, merging, the static data packs, the export |
| `cygnet_build/steps/` | The build steps, numbered in the order `build.sh` runs them |
| `web/` | The page (`index.html`), its configuration (`local.json`) and the build's outputs |
| `scripts/` | Release and maintenance tools: the dev server, page compiler, release file list, Zenodo upload, reports, the pre-push hook |
| `paper/` | Figures and tables for the papers |
| `docs/` | Schema, customisation, report, sites and web UI documentation; `docs/history/` for finished plans |
| `notes/` | Working notes and plans |
| `tests/` | The test suite |

### Outputs

| File | Size | Description |
|---|---|---|
| `bin/cygnets_presynth/` | ~1 GB | One cleaned WN-LMF file per source wordnet, with its log |
| `web/lmf/` | ~200 MB | Only with `--with-clmf`: each cleaned file packaged for download (`<id>-<version>.tar.gz` with log, citation and licence); not attached to releases |
| `web/cygnet.db` | ~219 MB | Main SQLite database |
| `web/cygnet.db.gz` | ~89 MB | Compressed (released asset) |
| `web/provenance.db` | ~201 MB | Per-row source attribution |
| `web/provenance.db.gz` | ~70 MB | Compressed (released asset) |

### Local web UI

```bash
bash run.sh
```

Opens a local HTTP server at `http://localhost:8000` serving `web/index.html`.
The page must be served over HTTP (not `file://`) because it uses `fetch()` to
load the databases.

---

## Querying the database

The database is a plain SQLite file.  Any SQLite client can query it:

```python
import sqlite3
con = sqlite3.connect('web/cygnet.db')

# Find all English senses of "dog"
rows = con.execute('''
    SELECT w.form, s.sense_index, substr(g.gloss, 1, 60) AS gloss
    FROM wordforms w
    JOIN lexemes x   ON w.lexeme_rowid = x.rowid
    JOIN languages l ON x.language_rowid = l.rowid
    JOIN senses s    ON s.lexeme_rowid = x.rowid
    LEFT JOIN glosses g ON g.concept_rowid = s.concept_rowid
        AND g.language_rowid = l.rowid
    WHERE w.normalized_form = 'dog' AND l.code = 'en'
    ORDER BY s.sense_index
''').fetchall()
for form, idx, gloss in rows:
    print(f'{form}#{idx}  {gloss}')
```

For detailed schema documentation and more query examples see
[`docs/SCHEMA.md`](docs/SCHEMA.md) and
[`notes/api-demo.md`](notes/api-demo.md).

---

## Web UI

The web interface (`web/index.html`) is a single-file React app that runs
entirely in the browser using [sql.js](https://sql.js.org/) (SQLite compiled to
WebAssembly).  No server-side component is needed after the initial file loads.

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

See [`docs/WEB_UI.md`](docs/WEB_UI.md) for developer documentation.

### Customising the web UI

For a full guide to deploying Cygnet for your own project — including
`wordnets.toml`, `local.json`, `build.sh`, releases, and GitHub Pages — see
**[`docs/CUSTOMIZE.md`](docs/CUSTOMIZE.md)**.  The
[Old Javanese Wordnet](https://github.com/davidmoeljadi/OJW) is a working
example.

To deploy `web/index.html` for a different project, create a `web/local.json`
file alongside it.  All fields are optional — omit any you don't need:

```json
{
  "title":       "My Wordnet",
  "tagline":     "A multilingual lexical resource",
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
| `icon` | Emoji shown in the header and as the favicon |
| `url` | URL for the title (left side of header); omit to use click-to-home behaviour |
| `databases.main` | Main DB: `filename` (loaded by the UI) and `url` + `description` (shown in About tab) |
| `databases.provenance` | Provenance DB: same fields |
| `logo` | Header logo (`{src, url, alt, name}`); `name` shown left of image; `null` to hide |
| `header` | HTML banner below the nav bar |
| `footer` | HTML replacing the footer |
| `about.intro` | HTML replacing the About tab intro paragraphs |
| `about.citation` | HTML replacing the citation guidance in About |
| `publications` | HTML strings prepended to the Publications list |

Fields marked as "HTML" (`header`, `footer`, `about.*`, `publications`) are injected as raw HTML — treat them as trusted configuration, equivalent to editing the HTML file directly. Do not populate them from untrusted user input.

This table lists the most commonly used fields. For the full reference (including `name`, `databases`, `about.languageData`, `searchLanguage`, `displayLanguage`, and more) see [`docs/CUSTOMIZE.md`](docs/CUSTOMIZE.md) or the annotated template at [`notes/local.json.example`](notes/local.json.example).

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
and the UI tests as well when the push changes `web/`, `cygnet_build/` or `tests/`
(`CYGNET_UI_TESTS=1 git push` runs them anyway).  Install it
once per clone:

```bash
git config core.hooksPath scripts/hooks
```

(The hook used to live in `scripts/hooks/`; a clone set up before the move
must run the command again.)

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

### What the release workflow does

1. Checks out the repository.
2. Restores cached wordnet source archives from GitHub's cache (keyed on
   `build.sh`); downloads any missing archives on a cache miss.
3. Builds `web/cygnet.db` and `web/provenance.db` from scratch.
4. Compresses both databases with gzip.
5. Creates a GitHub release named `Cygnet <tag>`, attaching:
   - `cygnet.db.gz` (~89 MB)
   - `provenance.db.gz` (~70 MB)

Tests are not run during a release build; they run separately via
`.github/workflows/tests.yml`.

### GitHub Pages

The web interface is automatically deployed to GitHub Pages when a release is
published. Forks that mirror the site need to trigger the Pages workflow
manually after each upstream release:

```bash
gh workflow run pages.yml
```

---

## Contributing

To add a wordnet, see **[`CONTRIBUTING.md`](CONTRIBUTING.md)** for the full
guide — format requirements, license rules, validation steps, and how to
submit.

Bug reports and pull requests are welcome on
[GitHub](https://github.com/omwn/cygnet).

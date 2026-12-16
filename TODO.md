# TODO

The live plan is [`notes/2026-12-15-review-and-plan.md`](notes/2026-12-15-review-and-plan.md)
(part 4, "Implementation plan", part 5, "Final decisions", and the "Phase N
done" notes at its end).  Phases 0–7 are done on the `cygnet-v2` branch,
apart from what is listed here.

## Before the next release

- [ ] **Full rebuild** (`bash build.sh`) on schema 2, with a before/after
      comparison against the October 2026 build: per table, per resource
      and per relation type (what decision A dropped, what the class rules
      relabelled or left out, cross-class hyponymy removed).
- [ ] **Translations**: run `./scripts/upload_translations.sh` once, so the
      `translated-glosses` release has `translations.cyg.gz` (the old
      `mtg.tsv` is no longer read).  A release would otherwise translate
      everything itself, 4 hours at a time, over several releases.  The
      script also deletes any per-wordnet `<id>.cyg.gz` there.
- [ ] Merge `cygnet-v2` into `main`, tag the release (`YYYY.MM.DD`), check
      the site it deploys.
- [ ] Release the `cyg` library 0.1.0 (date its `lib/CHANGELOG.md`
      heading, tag `cyg-v0.1.0`; [`docs/PUBLISHING_CYG.md`](docs/PUBLISHING_CYG.md))
      once that database release exists: cyg 0.1 reads schema 2 only.
- [ ] Upload the release to Zenodo (`zenodo.yml`).

## Manual steps for others

- [ ] **msuzanne** (owner of `cyg` on PyPI): add the trusted publisher —
      owner `omwn`, repository `cygnet`, workflow `lib-release.yml`,
      environment `pypi` ([`docs/PUBLISHING_CYG.md`](docs/PUBLISHING_CYG.md)).
- [ ] **A repository admin**: create the `pypi` environment in
      Settings → Environments (required reviewers; tags `cyg-v*` only).
- [ ] **The owners of `omwn/cyg`**: replace its README with the pointer
      drafted in `docs/PUBLISHING_CYG.md`, then archive it.

## Downstream

- [ ] **Paper**: the `\fact` keys `cygnet.synsets`, `cygnet.entries` and
      `cygnet.definitions` are now `cygnet.concepts`, `cygnet.lexemes` and
      `cygnet.glosses` (`paper/paper_facts.py`); rename them in the LaTeX
      sources.  `paper_facts.NEVER_RELEASED` still leaves DanNet (`dn`) out.
- [ ] **Sites** ([`docs/SITES.md`](docs/SITES.md)): the new page needs
      schema-2 databases and web-data format 2, so each site must be
      rebuilt, not only given the new `index.html` and `relations.json`;
      `local.json` language codes become canonical (`cmn-Hans` → `zh`,
      `zsm` → `ms`).  Sites whose Pages workflow compiles the page with
      Cygnet's `scripts/compile_page.py` at the commit in
      `cygnet-commit.txt` (COW, Wordnet Bahasa, the Japanese Wordnet)
      should check that path when they move the pin: it was `tools/` for
      a few commits of the refactor.  `sites.toml` still lists those sites'
      old codes until they are rebuilt.

## Smaller items

- [ ] `notes/api-demo.md` and `notes/local.json.example` still use the
      schema-1 tables and wording (synsets, entries, definitions); the
      README and `docs/CUSTOMIZE.md` no longer point to the former.
- [ ] The page's `glossTruncation()` should check `gtf` before the gloss's
      own `truncated` flag, so a translation of a truncated gloss shows the
      "gloss this translates" note (Phases 3–4 note in the plan).
- [ ] `check-wordnets.yml` still compares wordnets.toml URLs (and reads
      the last run's `pending` count); Step 4 makes the exact, per-gloss
      check in every build.
- [ ] Installing the `translate` extra on the release runner pulls in
      PyTorch with its CUDA libraries (argostranslate → stanza → torch);
      a CPU-only torch index for Linux in `pyproject.toml` would make it
      much smaller and faster.
- [ ] `docs/schema.svg` was drawn by a stand-in script; regenerate it with
      mermaid-cli (`docs/SCHEMA.md`).

The finished WN-LMF migration plan that used to be this file is in
[`docs/history/2026-11-lmf-migration.md`](docs/history/2026-11-lmf-migration.md).

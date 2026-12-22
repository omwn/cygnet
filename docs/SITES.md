<!-- Generated from sites.toml by scripts/sites.py; do not edit. -->

# Sites using Cygnet

| Site | Repository | Languages | Maintainer | Web maintainer | Notes |
|---|---|---|---|---|---|
| [Cygnet](https://cygnet.maudslay.eu/) | [omwn/cygnet](https://github.com/omwn/cygnet) (`main`) | all | Francis Bond | Francis Bond | Upstream: the source of the shared files. |
| [Old Javanese Wordnet](https://omwn.github.io/OJW/) | [omwn/OJW](https://github.com/omwn/OJW) (`master`) | kaw | David Moeljadi, Zakariya Pamuji Aminullah | Francis Bond | Origin repository is davidmoeljadi/OJW; the site is deployed from the omwn/OJW fork. |
| [Myanmar Open Wordnet](https://wordnet.burmese.sg/) | [omwn/mow](https://github.com/omwn/mow) (`master`) | my | Wenjie Wang, Francis Bond | Francis Bond | Also served at https://omwn.github.io/mow/. |
| [OMW Kinship](https://omwn.org/omw-kinship/) | [omwn/omw-kinship](https://github.com/omwn/omw-kinship) (`main`) | mul | Francis Bond | Francis Bond | A 'mul' release built with --all-languages. v0.1 is a draft: synset ids may still change. |
| [OMW Pronouns](https://omwn.org/omw-pronoun/) | [omwn/omw-pronoun](https://github.com/omwn/omw-pronoun) (`main`) | mul | Francis Bond | Francis Bond | A 'mul' release built with --all-languages. v0.1 is a draft: synset ids may still change. |
| [Chinese Open Wordnet](https://bond-lab.github.io/cow/search/) | [bond-lab/cow](https://github.com/bond-lab/cow) (`master`) | cmn-Hans | Francis Bond | Francis Bond | The search page of the project site in docs/. Its data/ and summaries/ are release assets, unpacked by a Pages workflow, which also compiles the page with Cygnet's scripts/compile_page.py at the commit in cygnet-commit.txt. |
| [Wordnet Bahasa](https://bond-lab.github.io/Bahasa-Wordnet/search/) | [bond-lab/Bahasa-Wordnet](https://github.com/bond-lab/Bahasa-Wordnet) (`master`) | zsm, id | Francis Bond | Francis Bond | The search page of the project site in docs/. Its data/ and summaries/ are release assets, unpacked by a Pages workflow, which also compiles the page with Cygnet's scripts/compile_page.py at the commit in cygnet-commit.txt. |
| [Japanese Wordnet](https://bond-lab.github.io/wnja/search/) | [bond-lab/wnja](https://github.com/bond-lab/wnja) (`master`) | ja, en | Francis Bond | Francis Bond | The search page of the project site in docs/. Its data/ and summaries/ are release assets, unpacked by a Pages workflow, which also compiles the page with Cygnet's scripts/compile_page.py at the commit in cygnet-commit.txt. |
| [OpenWordnet-PT](https://own-pt.github.io/openWordnet-PT/) | [own-pt/openWordnet-PT](https://github.com/own-pt/openWordnet-PT) (`master`) | pt | Alexandre Rademaker, Valeria de Paiva | Francis Bond | Deployed by a Pages workflow on each release. The local clone's origin is the omwn/openWordnet-PT fork; open update PRs against own-pt, adding --head omwn:cygnet-$C to gh pr create. |

## Update policy

* `web/index.html` is generic: all branding comes from each site's
  `local.json`, so the shared files can be copied without editing.
* Updates are never pushed directly to a site.  After a Cygnet change to a
  shared file, the web maintainer copies it to each site on a new branch,
  checks the site locally (`run.sh`), and opens a pull request naming the
  Cygnet commit it came from, e.g. `Update index.html from cygnet (148b4ffd)`.
  The site's maintainer reviews and merges it.
* If a change needs a new `local.json` key, document it in `docs/CUSTOMISE.md`
  and give it a default in `index.html`, so sites that have not updated
  their config keep working.
* Run `scripts/sites.py status` to see which sites are out of date.
* A page reads only the static data and databases of its own schema and
  web-data format.  Across a change of either (December 2026: schema 2,
  format 2), copying the shared files is not enough: the site must also be
  rebuilt with the same Cygnet, its `data/`, `summaries/` and databases
  replaced together, and its `local.json` language codes made canonical
  (`cmn-Hans` becomes `zh`, `zsm` becomes `ms`: `docs/CUSTOMISE.md`).
* Since December 2026 every `[[wordnet]]` in a site's own `wordnets.toml`
  needs a `gloss_language` (the language of its glosses that do not give
  one, often `"en"`, or `"labelled"` for a source that labels every gloss:
  `docs/CUSTOMISE.md`, Step 2); the build stops, naming the wordnet, until
  it has one.

Shared files: `index.html`, `relations.json`.

## Opening update PRs

Set `C` to the Cygnet commit being propagated (`C=$(git -C ~/git/cygnet rev-parse --short HEAD)`), then for each site:

### Old Javanese Wordnet

```bash
cd ~/git/OJW
git switch master && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/
git add docs/index.html docs/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R omwn/OJW --base master --fill
```

### Myanmar Open Wordnet

```bash
cd ~/git/mow
git switch master && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/
git add docs/index.html docs/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R omwn/mow --base master --fill
```

### OMW Kinship

```bash
cd ~/git/omw-kinship
git switch main && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/
git add docs/index.html docs/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R omwn/omw-kinship --base main --fill
```

### OMW Pronouns

```bash
cd ~/git/omw-pronoun
git switch main && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/
git add docs/index.html docs/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R omwn/omw-pronoun --base main --fill
```

### Chinese Open Wordnet

```bash
cd ~/git/cow
git switch master && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/search/
git add docs/search/index.html docs/search/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R bond-lab/cow --base master --fill
```

### Wordnet Bahasa

```bash
cd ~/git/Bahasa-Wordnet
git switch master && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/search/
git add docs/search/index.html docs/search/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R bond-lab/Bahasa-Wordnet --base master --fill
```

### Japanese Wordnet

```bash
cd ~/git/wnja
git switch master && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/search/
git add docs/search/index.html docs/search/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R bond-lab/wnja --base master --fill
```

### OpenWordnet-PT

```bash
cd ~/git/openWordnet-PT
git switch master && git pull
git switch -c "cygnet-$C"
cp ~/git/cygnet/web/index.html ~/git/cygnet/web/relations.json docs/
git add docs/index.html docs/relations.json
git commit -m "Update web UI from cygnet ($C)"
git push -u origin HEAD
gh pr create -R own-pt/openWordnet-PT --base master --fill
```

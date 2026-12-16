# Publishing the `cyg` library

The `cyg` Python library lives in `lib/` of this repository (it was
`omwn/cyg`).  It is tested and released by two workflows of its own,
independent of the database release:

| Workflow | Runs on | Does |
|---|---|---|
| `.github/workflows/lib-tests.yml` | pushes to `main` and pull requests that touch `lib/**`, `cygnet_build/merge.py` or `cygnet_build/relations.toml` | the library's tests on Python 3.9–3.14 with the 100% coverage gate; `ruff check`, `ruff format --check` and `mypy` |
| `.github/workflows/lib-release.yml` | a pushed tag `cyg-vX.Y.Z` | the tests; checks the tag against the version and the changelog; builds the sdist and the wheel from `lib/`; publishes them to PyPI by Trusted Publishing from the `pypi` environment; makes a GitHub release `cyg-vX.Y.Z` with the same files |

The two build files are watched because `lib/tests/test_fixture.py`
checks the library's fixture database against them: a change to the
schema (`SCHEMA` in `merge.py`) or to the relation registry must be made
in the library's fixture too.

The database release (`release.yml`) runs only on tags that start with a
digit (`2026.12.20`), so a `cyg-v` tag never starts a database build, and
a `cyg-v` release is never marked as the repository's latest release
(`pages.yml` deploys the latest release when it is run without a tag,
and refuses a `cyg-v` tag).  The library itself downloads only releases
that carry `cygnet.db.gz`, so it never mistakes its own releases for
database releases.

## Running the library's tests locally

```bash
cd lib
uv run --isolated --with pytest --with pytest-cov --with-editable . pytest -q
uvx ruff check src tests && uvx ruff format --check src tests
uv run --isolated --with mypy --with-editable . mypy
```

The main suite (`pytest tests/` at the top) does not collect `lib/tests`
(`testpaths` in the top-level `pyproject.toml`).

## Making a release

1. Set the new version in `lib/src/cyg/__init__.py` (`__version__`;
   `pyproject.toml` reads it from there).  Use plain PEP 440 versions:
   `0.2.0`, or `0.2.0b1` / `0.2.0rc1` for a pre-release (made a GitHub
   pre-release too).
2. In `lib/CHANGELOG.md`, give the version's heading its date, e.g.
   `## 0.2.0 (2027-01-15)`.  The release fails while the heading is
   missing or still says "unreleased".  The section under the heading
   becomes the GitHub release's notes.
3. If the library needs a newer database schema, say so in the changelog
   and in `lib/README.md` ("cyg 0.x reads Cygnet databases of schema
   version N").
4. Commit, push to `main`, and wait for `lib-tests.yml` to pass.
5. Tag the commit and push the tag:
   ```bash
   git tag -a cyg-v0.2.0 -m "cyg 0.2.0"
   git push origin cyg-v0.2.0
   ```
6. Approve the `publish` job if the `pypi` environment has required
   reviewers (Actions → the run → Review deployments).

A failed run can be re-run from the Actions page.  PyPI never accepts the
same version twice: if the upload succeeded and only the GitHub release
failed, re-run just that job; if a bad version reached PyPI, yank it there
and release the next version.

## One-time setup

No API token is stored anywhere: PyPI trusts the workflow through
OpenID Connect.  Two things have to be set up once.

### On PyPI (by an owner of the `cyg` project: msuzanne)

On <https://pypi.org/manage/project/cyg/settings/publishing/> (project
`cyg` → Manage → Publishing), add a **GitHub** trusted publisher:

| Field | Value |
|---|---|
| Owner | `omwn` |
| Repository name | `cygnet` |
| Workflow name | `lib-release.yml` |
| Environment name | `pypi` |

Any trusted publisher left over from `omwn/cyg`, and any API token made
for it, can then be removed.  Alternatively, an owner can add another
maintainer, who then adds the publisher.

### On GitHub (by an admin of `omwn/cygnet`)

Settings → Environments → **New environment** `pypi`.  Recommended:

* **Required reviewers**: one or two maintainers, so a pushed tag alone
  cannot publish;
* **Deployment branches and tags**: "Selected branches and tags", with a
  tag rule `cyg-v*`.

The environment needs no secrets.

## Archiving `omwn/cyg`

Once the first release from here is on PyPI, the owners of `omwn/cyg`
replace its README with a pointer and archive the repository (Settings →
General → Danger Zone → Archive this repository).  Its history is already
in this repository (`git log -- lib`).  A pointer README:

```markdown
# cyg (moved)

The `cyg` library, a Python library to query the Cygnet multilingual
wordnet database, now lives in the Cygnet repository:

**https://github.com/omwn/cygnet/tree/main/lib**

Its issues, releases and history are there; it is still published on
PyPI as [`cyg`](https://pypi.org/project/cyg/) (`pip install cyg`).
This repository is archived and read-only.  Versions 0.0.x here read the
schema-1 Cygnet databases; cyg 0.1.0 and later read schema 2.
```

# Cygnet — Agent Guidelines

## Testing

**Always add tests for new functionality.**

- Every new feature or behaviour change must be accompanied by at least one test.
- UI features go in `tests/test_ui.py` as Playwright tests against the test DB.
- Python logic goes in the appropriate `tests/test_*.py` unit-test file.
- Run the full suite (`pytest tests/`) before committing to confirm nothing regresses.
  For changes that cannot affect the web UI, the core tests
  (`pytest tests/ --ignore=tests/test_ui.py`, about 20 s) are enough; CI runs
  the full suite on push.

## Layout

- The build package is `cygnet_build/` (not `cyg`: that name is kept for the
  PyPI query library).  Build steps are `cygnet_build/steps/NN_*.py`,
  numbered in the order `build.sh` runs them.
- Release and maintenance tools are in `scripts/`, paper tooling in `paper/`,
  documentation in `docs/`; the current plan is
  `notes/2026-12-15-review-and-plan.md`.

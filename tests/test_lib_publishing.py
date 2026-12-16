"""The cyg library (lib/) is tested and published from this repository by
its own workflows (docs/PUBLISHING_CYG.md).  These checks keep the pieces
in step: the tag patterns, Trusted Publishing, the version and changelog,
and the main suite leaving lib/tests alone.

The workflow files are read as text (PyYAML is not a dependency).
"""

import ast
import fnmatch
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
LIB = ROOT / "lib"


def _tag_patterns(workflow: str) -> list[str]:
    """The `on: push: tags:` patterns of a workflow file."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    block = re.search(r"^    tags:\n((?:      - .*\n)+)", text, re.M)
    assert block, f"{workflow} has no push tags"
    return [line.split("- ", 1)[1].strip().strip("'\"") for line in block.group(1).splitlines()]


def _lib_version() -> str:
    tree = ast.parse((LIB / "src" / "cyg" / "__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "__version__" for t in node.targets
        ):
            return node.value.value
    raise AssertionError("no __version__")


def test_tags_start_only_their_own_release():
    lib_tag = f"cyg-v{_lib_version()}"
    assert any(fnmatch.fnmatch(lib_tag, p) for p in _tag_patterns("lib-release.yml"))
    assert not any(fnmatch.fnmatch(lib_tag, p) for p in _tag_patterns("release.yml"))
    assert not any(fnmatch.fnmatch("2026.12.20", p) for p in _tag_patterns("lib-release.yml"))


def test_release_uses_trusted_publishing():
    text = (WORKFLOWS / "lib-release.yml").read_text(encoding="utf-8")
    assert "pypa/gh-action-pypi-publish@" in text
    assert "id-token: write" in text
    assert re.search(r"environment:\n\s+name: pypi\n", text)
    # No API token: Trusted Publishing only.
    assert "password:" not in text
    assert "secrets." not in text.replace("secrets.GITHUB_TOKEN", "")
    assert "--latest=false" in text  # the database release stays the latest


def test_lib_tests_watch_the_files_the_fixture_is_checked_against():
    fixture = (LIB / "tests" / "test_fixture.py").read_text(encoding="utf-8")
    checked = re.findall(r'REPO / "([^"]+)" / "([^"]+)"', fixture)
    assert checked
    text = (WORKFLOWS / "lib-tests.yml").read_text(encoding="utf-8")
    assert "- 'lib/**'" in text
    for parts in checked:
        assert f"- '{'/'.join(parts)}'" in text


def test_version_has_a_changelog_entry():
    version = _lib_version()
    changelog = (LIB / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## {re.escape(version)}( |$)", changelog, re.M)


def test_library_metadata_points_here():
    with (LIB / "pyproject.toml").open("rb") as fh:
        project = tomllib.load(fh)["project"]
    assert project["name"] == "cyg"
    urls = project["urls"]
    assert all("omwn/cyg/" not in u and not u.endswith("omwn/cyg") for u in urls.values())
    assert urls["Repository"] == "https://github.com/omwn/cygnet"


def test_main_suite_does_not_collect_lib_tests():
    with (ROOT / "pyproject.toml").open("rb") as fh:
        options = tomllib.load(fh)["tool"]["pytest"]["ini_options"]
    assert options["testpaths"] == ["tests"]
    assert "lib" in options["norecursedirs"]

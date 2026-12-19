"""scripts/release_notes.py: a database release's notes list the pull
requests and every commit since the last release."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

_script = Path(__file__).resolve().parent.parent / 'scripts' / 'release_notes.py'
_spec = importlib.util.spec_from_file_location('release_notes', _script)
release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_notes)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """Releases 2026.01.01 and 2026.02.01, a cyg-v tag, a merged branch,
    and two commits since: 'later' and 'latest'."""
    _git(tmp_path, 'init', '-q', '-b', 'main')
    _git(tmp_path, 'config', 'user.name', 'Ada')
    _git(tmp_path, 'config', 'user.email', 'ada@example.com')

    def commit(subject):
        (tmp_path / 'f').write_text(subject)
        _git(tmp_path, 'add', 'f')
        _git(tmp_path, 'commit', '-qm', subject)

    commit('first')
    _git(tmp_path, 'tag', '2026.01.01')
    commit('second')
    _git(tmp_path, 'tag', '2026.02.01')
    commit('later')
    _git(tmp_path, 'tag', 'cyg-v0.1.0')
    _git(tmp_path, 'checkout', '-qb', 'side')
    commit('on a branch')
    _git(tmp_path, 'checkout', '-q', 'main')
    _git(tmp_path, 'merge', '-q', '--no-ff', '-m', 'Merge side', 'side')
    commit('latest')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(release_notes, 'pull_requests',
                        lambda repo, tag, commit, previous: f'## What\'s Changed\n(since {previous})')
    return tmp_path


def test_the_previous_release_is_the_newest_date_tag_before(repo):
    assert release_notes.previous_release('2026.03.01', 'HEAD') == '2026.02.01'
    # Rebuilding a release: its own tag is not its previous one.
    assert release_notes.previous_release('2026.02.01', 'HEAD') == '2026.01.01'
    assert release_notes.previous_release('2026.01.01', '2026.01.01') is None


def test_every_commit_since_is_listed_without_merges(repo):
    lines = release_notes.commits('o/r', 'HEAD', '2026.02.01')
    subjects = [line.split(' ([')[0][2:] for line in lines]
    assert subjects[0] == 'latest'
    assert sorted(subjects) == ['later', 'latest', 'on a branch']
    full = _git(repo, 'rev-parse', 'HEAD')
    short = _git(repo, 'rev-parse', '--short', 'HEAD')
    assert lines[0] == f'- latest ([{short}](https://github.com/o/r/commit/{full})) by Ada'


def test_the_notes_have_the_pull_requests_then_the_commits(repo):
    notes = release_notes.notes('o/r', '2026.03.01', 'HEAD')
    assert notes.startswith("## What's Changed\n(since 2026.02.01)\n\n## Commits since 2026.02.01 (3)\n\n- latest")
    assert notes.endswith('by Ada\n')


def test_a_first_release_lists_every_commit(repo):
    notes = release_notes.notes('o/r', '2026.01.01', '2026.01.01')
    assert '## Commits in this release (1)\n\n- first' in notes

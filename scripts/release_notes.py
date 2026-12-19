#!/usr/bin/env python3
"""The notes of a database release (release.yml).

GitHub's generated notes list only the pull requests merged since the last
release, so work pushed straight to main would not show.  These notes are
GitHub's (the pull requests, and the "Full Changelog" link), then every
commit since the last release, each with its author and a link.

The last release is the newest date tag (YYYY.MM.DD, as the database
releases are tagged; never a cyg-v* tag) that is an ancestor of the
release's commit, other than the release's own tag.

Usage: scripts/release_notes.py TAG COMMIT [--repo OWNER/NAME] > notes.md
Requires git (the history and tags: actions/checkout with fetch-depth 0)
and gh, authenticated (GH_TOKEN).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

DATE_TAG = re.compile(r'^\d{4}\.\d{2}\.\d{2}$')


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def previous_release(tag: str, commit: str) -> str | None:
    """The newest date tag that is an ancestor of *commit*, other than *tag*."""
    tags = [t for t in run('git', 'tag', '--merged', commit).split()
            if DATE_TAG.match(t) and t != tag]
    return max(tags, default=None)


def pull_requests(repo: str, tag: str, commit: str, previous: str | None) -> str:
    """GitHub's generated notes (the pull requests merged since *previous*)."""
    args = ['gh', 'api', f'repos/{repo}/releases/generate-notes',
            '-f', f'tag_name={tag}', '-f', f'target_commitish={commit}']
    if previous:
        args += ['-f', f'previous_tag_name={previous}']
    return json.loads(run(*args))['body'].strip()


def commits(repo: str, commit: str, previous: str | None) -> list[str]:
    """One Markdown line per commit since *previous*, newest first, without
    merge commits."""
    span = f'{previous}..{commit}' if previous else commit
    out = run('git', 'log', '--no-merges', '--format=%H%x1f%h%x1f%an%x1f%s', span)
    lines = []
    for record in out.splitlines():
        full, short, author, subject = record.split('\x1f', 3)
        lines.append(f'- {subject} ([{short}](https://github.com/{repo}/commit/{full})) '
                     f'by {author}')
    return lines


def notes(repo: str, tag: str, commit: str) -> str:
    previous = previous_release(tag, commit)
    parts = [pull_requests(repo, tag, commit, previous)]
    listed = commits(repo, commit, previous)
    since = f'since {previous}' if previous else 'in this release'
    if listed:
        heading = f'## Commits {since} ({len(listed)})'
        parts.append(heading + '\n\n' + '\n'.join(listed))
    return '\n\n'.join(parts) + '\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('tag')
    parser.add_argument('commit')
    parser.add_argument('--repo', default='omwn/cygnet')
    args = parser.parse_args(argv)
    sys.stdout.write(notes(args.repo, args.tag, args.commit))
    return 0


if __name__ == '__main__':
    sys.exit(main())

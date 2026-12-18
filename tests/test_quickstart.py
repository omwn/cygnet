"""The Data tab's quickstart for the cyg library (QUICKSTART in
web/index.html): every snippet runs, in order, against a Cygnet database
(the cyg library's own test fixture, lib/tests/conftest.py's make_db()),
and the page names the library as PyPI does."""

import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent
LIB = ROOT / 'lib'


def _quickstart() -> list[str]:
    """The code of each step of QUICKSTART, as the page has it."""
    page = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
    start = page.index('const QUICKSTART = [')
    block = page[start:page.index('\n        ];\n', start)]
    return [a or b for a, b in re.findall(r"code: (?:'([^']*)'|`([^`]*)`)", block)]


def _make_db(path: Path) -> Path:
    """The cyg library's fixture database, written to *path*, with the
    languages the snippets name that it lacks (cyg refuses an unknown
    language code; Cygnet has them all)."""
    sys.path.insert(0, str(LIB / 'src'))
    try:
        spec = importlib.util.spec_from_file_location('cyg_fixture', LIB / 'tests' / 'conftest.py')
        fixture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixture)
        fixture.make_db(path)
    finally:
        sys.path.remove(str(LIB / 'src'))
    with sqlite3.connect(path) as conn:
        conn.executemany('INSERT OR IGNORE INTO languages (code, name) VALUES (?, ?)',
                         [('ja', 'Japanese'), ('zh', 'Chinese'), ('fr', 'French')])
    return path


def test_the_first_step_installs_the_library_pypi_has():
    name = tomllib.loads((LIB / 'pyproject.toml').read_text(encoding='utf-8'))['project']['name']
    assert _quickstart()[0] == f'pip install {name}'
    own = json.loads((ROOT / 'web' / 'local.json').read_text(encoding='utf-8'))
    assert own['python']['package'] == name
    assert own['python']['url'] == f'https://pypi.org/project/{name}/'


def test_every_snippet_runs(tmp_path):
    db = _make_db(tmp_path / 'cygnet.db')
    code = '\n'.join(_quickstart()[1:])
    env = {**os.environ, 'CYG_DB': str(db), 'CYG_NO_UPDATE_CHECK': '1',
           'PYTHONPATH': str(LIB / 'src')}
    done = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert "['cold']" in done.stdout       # hot's antonym, in the fixture as in Cygnet

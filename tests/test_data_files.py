"""Tests for scripts/data_files.py: the list of files a release ships."""

import importlib.util
import json
import shutil
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / 'scripts' / 'data_files.py'
_spec = importlib.util.spec_from_file_location('data_files', SCRIPT)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
data_files = _module.data_files


def _copy(source: Path, target: Path) -> None:
    shutil.copytree(source, target)


def test_lists_what_the_manifest_names(test_db_dir):
    data_dir = test_db_dir / 'data'
    manifest = json.loads((data_dir / 'manifest.json').read_text())

    names = {str(file.relative_to(data_dir)) for file in data_files(data_dir)}

    assert {'manifest.json', 'ili-index.json', 'labels/en.json', 'labels/fr.json',
            'labels/fallback.json', 'definitions/en.json',
            manifest['graph']['file'], manifest['forms']['file']} <= names
    for name in ('search', 'concepts', 'senses'):
        assert {manifest['packs'][name]['index'], *manifest['packs'][name]['files']} <= names
    assert names == {str(file.relative_to(data_dir)) for file in data_dir.rglob('*') if file.is_file()}


def test_files_of_an_earlier_build_are_not_listed(test_db_dir, tmp_path):
    data_dir = tmp_path / 'data'
    _copy(test_db_dir / 'data', data_dir)
    (data_dir / 'concepts').mkdir()
    (data_dir / 'concepts' / '1.json').write_text('{}')
    (data_dir / 'labels' / '0.json').write_text('{}')

    names = {str(file.relative_to(data_dir)) for file in data_files(data_dir)}

    assert 'concepts/1.json' not in names and 'labels/0.json' not in names


def test_a_file_the_manifest_names_must_be_there(test_db_dir, tmp_path):
    data_dir = tmp_path / 'data'
    _copy(test_db_dir / 'data', data_dir)
    next(data_dir.glob('search-*.gz')).unlink()

    with pytest.raises(FileNotFoundError, match='search-'):
        data_files(data_dir)


def test_a_manifest_without_packs_is_refused(test_db_dir, tmp_path):
    data_dir = tmp_path / 'data'
    _copy(test_db_dir / 'data', data_dir)
    manifest = json.loads((data_dir / 'manifest.json').read_text())
    del manifest['packs']
    (data_dir / 'manifest.json').write_text(json.dumps(manifest))

    with pytest.raises(ValueError, match='lists no packs'):
        data_files(data_dir)


def test_the_list_makes_an_archive_that_unpacks_as_data(test_db_dir, tmp_path):
    """As the release workflow uses it: the paths start at ``data/``."""
    listed = subprocess.run([sys.executable, str(SCRIPT), str(test_db_dir / 'data')],
                            capture_output=True, text=True, check=True).stdout
    archive = tmp_path / 'data.tar'
    # macOS tar adds AppleDouble (._*) members unless told not to; the
    # release runs on Linux, where the variable is ignored.
    subprocess.run(['tar', '-cf', str(archive), '-C', str(test_db_dir), '-T', '-'],
                   input=listed, text=True, check=True,
                   env={**os.environ, 'COPYFILE_DISABLE': '1'})

    with tarfile.open(archive) as tar:
        names = tar.getnames()

    assert names == listed.split()
    assert 'data/manifest.json' in names and all(name.startswith('data/') for name in names)


def test_the_command_fails_with_a_message(tmp_path):
    result = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)],
                            capture_output=True, text=True, check=False)

    assert result.returncode != 0
    assert 'manifest.json' in result.stderr and result.stdout == ''

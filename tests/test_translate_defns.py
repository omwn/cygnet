"""Unit tests for cygnet_build/steps/04_translate.py.

argostranslate is an optional dependency (the "translate" extra), so a stub
module stands in for it here; the step itself imports it only when asked
to translate.
"""

import importlib.util
import sys
import types
from pathlib import Path

import pytest
from test_mtg import write_source

from cygnet_build.format import cyg

_script = Path(__file__).parent.parent / 'cygnet_build' / 'steps' / '04_translate.py'
_spec = importlib.util.spec_from_file_location('translate_defns', _script)
_mod = importlib.util.module_from_spec(_spec)
sys.modules['translate_defns'] = _mod
_spec.loader.exec_module(_mod)


class _Package:
    def __init__(self, from_code, fail=False):
        self.from_code, self.to_code, self.fail = from_code, 'en', fail

    def download(self):
        if self.fail:
            raise ConnectionError('no network')
        return f'/models/{self.from_code}-en.argosmodel'


class _Language:
    def __init__(self, code):
        self.code = code

    def get_translation(self, _to):
        return types.SimpleNamespace(translate=lambda text: f'[{self.code}] {text}')


def _stub_argos(packages):
    """argostranslate.package and argostranslate.translate, as stub modules."""
    installed = [_Language('en')]
    package = types.ModuleType('argostranslate.package')
    package.calls = []
    package.update_package_index = lambda: package.calls.append('index')
    package.get_available_packages = lambda: packages

    def install_from_path(path):
        package.calls.append(path)
        installed.append(_Language(path.split('/')[-1].split('-')[0]))
    package.install_from_path = install_from_path
    translate = types.ModuleType('argostranslate.translate')
    translate.get_installed_languages = lambda: installed
    root = types.ModuleType('argostranslate')
    root.package, root.translate = package, translate
    return {'argostranslate': root, 'argostranslate.package': package,
            'argostranslate.translate': translate}


@pytest.fixture()
def argos(monkeypatch):
    modules = _stub_argos([_Package('da'), _Package('zh'), _Package('sv', fail=True)])
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(_mod, 'RETRY_BASE_DELAY', 0)
    return modules['argostranslate.package']


@pytest.fixture()
def no_argos(monkeypatch):
    for name in ('argostranslate', 'argostranslate.package', 'argostranslate.translate'):
        monkeypatch.setitem(sys.modules, name, None)   # import fails


class TestArgosTranslator:
    def test_translates_with_the_installed_model(self, argos):
        translator = _mod.load_translator()
        translate = translator.for_language('da')
        assert translate('en hund') == '[da] en hund'
        assert argos.calls == ['index', '/models/da-en.argosmodel']
        translator.for_language('da')
        assert argos.calls.count('index') == 1       # the index is updated once

    def test_a_variety_uses_its_base_language(self, argos):
        assert _mod.load_translator().for_language('zh-Hant')('x') == '[zh] x'

    def test_no_model(self, argos):
        assert _mod.load_translator().for_language('kl') is None

    def test_a_download_that_keeps_failing_raises(self, argos):
        with pytest.raises(ConnectionError):
            _mod.load_translator().for_language('sv')

    def test_none_without_argostranslate(self, no_argos):
        assert _mod.load_translator() is None


def _cyg_dir(tmp_path):
    d = tmp_path / 'cyg'
    d.mkdir()
    write_source(d, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat…')])
    return d


class TestMain:
    def test_translate(self, argos, tmp_path):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d), '--translate',
                          '--cache', str(tmp_path / 'cache.jsonl')]) == 0
        glosses = [r for r in cyg.iter_records(d / 'translations' / 'dn.cyg.gz')
                   if isinstance(r, cyg.Gloss)]
        assert [(g.text, g.truncated) for g in glosses] == [
            ('[da] en hund', False), ('[da] en kat…', True)]
        assert (d / 'translations' / 'status.json').exists()
        assert (tmp_path / 'cache.jsonl').read_text(encoding='utf-8').count('\n') == 2

    def test_a_failing_language_does_not_stop_the_rest(self, argos, tmp_path, capsys):
        d = _cyg_dir(tmp_path)
        write_source(d, [('sw.s1', 'sv', 'en hund')], 'sw', 'sv')
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--cache',
                          str(tmp_path / 'c.jsonl')]) == 0
        assert (d / 'translations' / 'dn.cyg.gz').exists()
        out = capsys.readouterr().out
        assert 'no translator for sv' in out and 'not yet translated: sw' in out

    def test_without_argostranslate_stale_files_are_reported(self, no_argos, tmp_path, capsys):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d), '--translate']) == 0
        out = capsys.readouterr().out
        assert 'argostranslate is not installed' in out
        assert 'not yet translated: dn' in out

    def test_require_current_makes_a_stale_file_an_error(self, no_argos, tmp_path):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d), '--require-current']) == 1

    def test_checking_only_never_imports_argostranslate(self, no_argos, tmp_path):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d)]) == 0

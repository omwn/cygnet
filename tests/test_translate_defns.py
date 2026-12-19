"""Unit tests for cygnet_build/steps/04_translate.py.

argostranslate is an optional dependency (the "translate" extra), so a stub
module stands in for it here; the step itself imports it only when asked
to translate.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from test_mtg import write_source

from cygnet_build import mtg
from cygnet_build.format import cyg
from cygnet_build.mtg import read_translations, update_translations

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


@pytest.fixture()
def no_mt(no_argos, monkeypatch):
    """Neither argostranslate nor transformers is installed."""
    monkeypatch.setitem(sys.modules, 'transformers', None)


class _FakeOpusMt:
    """Stands in for an OPUS-MT model: '<model name>: text'."""

    def __init__(self):
        self.loaded = []

    def __call__(self, model):
        self.loaded.append(model.name)
        return lambda text: f'<{model.name}> {text}'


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

    def test_none_without_any_engine(self, no_mt):
        assert _mod.load_translator() is None


class TestSentenceSplitting:
    """Argos's sentence splitter (stanza) does not support every language
    Argos has a model for (Malay): such a language falls back to a simple
    splitter instead of failing."""

    class _Stanza:
        def split_sentences(self, text):
            raise ValueError('No processors to load for language ms.  Language ms is '
                             'currently unsupported')

    def test_an_unsupported_splitter_is_replaced(self, capsys):
        translation = types.SimpleNamespace(sentencizer=self._Stanza())
        _mod._check_sentencizer(translation, 'ms')
        assert isinstance(translation.sentencizer, _mod.SimpleSentencizer)
        assert 'cannot be used' in capsys.readouterr().out

    def test_a_wrapped_translation_is_unwrapped(self):
        """Argos's get_translation() wraps the translation that splits."""
        inner = types.SimpleNamespace(sentencizer=self._Stanza())
        _mod._check_sentencizer(types.SimpleNamespace(underlying=inner), 'ms')
        assert isinstance(inner.sentencizer, _mod.SimpleSentencizer)

    def test_a_working_splitter_is_kept(self):
        kept = types.SimpleNamespace(split_sentences=lambda text: [text])
        translation = types.SimpleNamespace(sentencizer=kept)
        _mod._check_sentencizer(translation, 'da')
        assert translation.sentencizer is kept

    def test_simple_sentencizer(self):
        split = _mod.SimpleSentencizer().split_sentences
        assert split('Satu. Dua? Tiga') == ['Satu.', 'Dua?', 'Tiga']
        assert split('e.g.x') == ['e.g.x']


class TestOpusMt:
    """OPUS-MT translates the languages of mt_models.toml, which never go
    to Argos; each translation records its pinned model."""

    def test_listed_languages_go_to_opus_mt(self, argos, monkeypatch):
        fake = _FakeOpusMt()
        monkeypatch.setattr(_mod, 'load_opus_mt', lambda: _mod.mt_engines.OpusMtTranslator(
            _mod.mt_engines.load_models(), load=fake))
        translator = _mod.load_translator()
        assert translator.for_language('af')('n hond') == '<opus-mt-af-en@53646a6a13> n hond'
        assert translator.for_language('zu')('inja').startswith('<opus-mt-bnt-en@')
        assert translator.for_language('da')('en hund') == '[da] en hund'   # Argos
        assert 'af' not in str(argos.calls)
        assert translator.name.startswith('cygnet-mt argostranslate')
        assert 'transformers' in translator.name

    def test_a_fallback_language_goes_to_argos_and_falls_back_to_opus_mt(self, monkeypatch):
        modules = _stub_argos([_Package('ja')])
        for name, module in modules.items():
            monkeypatch.setitem(sys.modules, name, module)
        fake = _FakeOpusMt()
        monkeypatch.setattr(_mod, 'load_opus_mt', lambda: _mod.mt_engines.OpusMtTranslator(
            _mod.mt_engines.load_models(), load=fake))
        translator = _mod.load_translator()
        assert translator.for_language('ja')('犬') == '[ja] 犬'               # Argos
        assert translator.fallback_for('ja')('犬') == '<opus-mt-ja-en@0770961a39> 犬'
        assert translator.fallback_for('da') is None
        assert translator.fallback_for('af') is None    # OPUS-MT is af's first engine
        monkeypatch.setattr(_mod, 'load_opus_mt', lambda: None)
        assert _mod.load_translator().fallback_for('ja') is None

    def test_translations_record_their_engine(self, argos, monkeypatch, tmp_path):
        fake = _FakeOpusMt()
        monkeypatch.setattr(_mod, 'load_opus_mt', lambda: _mod.mt_engines.OpusMtTranslator(
            _mod.mt_engines.load_models(), load=fake))
        d = _cyg_dir(tmp_path)
        write_source(d, [('inaf.s1', 'af', 'n hond')], 'inaf', 'af')
        journal = tmp_path / 'j.jsonl'
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--journal', str(journal)]) == 0
        records = [json.loads(line) for line in journal.read_text().splitlines()]
        assert {r['source_language']: r['model'] for r in records} == {
            'da': 'argos-1', 'af': 'opus-mt-af-en@53646a6a13'}
        glosses = {g.translated_from: g for g in cyg.iter_records(d / 'translations.cyg.gz')
                   if isinstance(g, cyg.Gloss)}
        assert glosses['af'].provenance[0].version == 'opus-mt-af-en@53646a6a13'
        assert glosses['da'].provenance[0].version == 'argos-1'
        header = cyg.read_header(d / 'translations.cyg.gz')
        assert header.version == mtg.version_today() and header.licence == 'CC BY-SA 4.0'
        assert 'Argos Translate' in header.citation and 'OPUS-MT' in header.citation
        assert 'Helsinki-NLP/opus-mt-af-en (Apache-2.0)' in header.citation
        # a second run reuses both (each is current for its language)
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--journal', str(journal)]) == 0
        status = json.loads((d / 'translations-status.json').read_text())
        assert (status['translated'], status['reused']) == (0, 3)
        assert fake.loaded == ['opus-mt-af-en@53646a6a13']

    def test_an_opus_mt_language_without_transformers_waits(self, argos, monkeypatch,
                                                            tmp_path, capsys):
        monkeypatch.setattr(_mod, 'load_opus_mt', lambda: None)
        d = _cyg_dir(tmp_path)
        write_source(d, [('inaf.s1', 'af', 'n hond')], 'inaf', 'af')
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--journal',
                          str(tmp_path / 'j.jsonl')]) == 0
        out = capsys.readouterr().out
        assert 'transformers is not installed' in out
        status = json.loads((d / 'translations-status.json').read_text())
        assert (status['pending'], status['failed'], status['no_model']) == (1, 1, 0)
        assert status['without_english'] == {'not_translated': 1}
        assert 'Concepts without an English gloss: 1 of 3' in out


class TestEnglishGapsLines:
    def test_left_out_concepts_are_a_line_of_their_own(self):
        from cygnet_build.mtg import Report
        report = Report(concepts=407_731, without_english={'not_translated': 2},
                        left_out={'norwegian-nb': 301_768, 'plwn': 67_335, 'russian-ru': 29_637,
                                  'a': 3, 'b': 2, 'c': 1})
        lines = _mod.english_gaps_lines(report)
        assert lines[0].startswith('  Concepts without an English gloss: 2 of 407,731')
        assert 'have glosses whose translation failed' in lines[1]
        assert lines[2] == ('  Concepts the merge leaves out (no gloss in any language; not '
                            'English gaps): 398,746 (norwegian-nb 301,768, plwn 67,335, '
                            'russian-ru 29,637, a 3, b 2, 1 more)')
        assert len(lines) == 3

    def test_no_left_out_line_when_none_are(self):
        from cygnet_build.mtg import Report
        lines = _mod.english_gaps_lines(Report(concepts=3))
        assert lines == ['  Concepts without an English gloss: 0 of 3 (the concepts with a '
                         'gloss, which the merge keeps)']


def _cyg_dir(tmp_path):
    d = tmp_path / 'cyg'
    d.mkdir()
    write_source(d, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat…')])
    return d


class TestMain:
    def test_translate(self, argos, tmp_path):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d), '--translate',
                          '--journal', str(tmp_path / 'journal.jsonl')]) == 0
        glosses = [r for r in cyg.iter_records(d / 'translations.cyg.gz')
                   if isinstance(r, cyg.Gloss)]
        assert [(g.text, g.truncated) for g in glosses] == [
            ('[da] en hund', False), ('[da] en kat…', True)]
        status = json.loads((d / 'translations-status.json').read_text())
        assert status['complete'] is True and status['translated'] == 2
        assert (tmp_path / 'journal.jsonl').read_text(encoding='utf-8').count('\n') == 2

    def test_a_failing_language_does_not_stop_the_rest(self, argos, tmp_path, capsys):
        d = _cyg_dir(tmp_path)
        write_source(d, [('sw.s1', 'sv', 'en hund')], 'sw', 'sv')
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--journal',
                          str(tmp_path / 'j.jsonl')]) == 0
        assert len(read_translations(d / 'translations.cyg.gz')) == 2
        out = capsys.readouterr().out
        assert 'no translator for sv' in out and '1 gloss(es) without a current translation' in out

    def test_retranslate_all(self, argos, tmp_path):
        d = _cyg_dir(tmp_path)
        journal = tmp_path / 'j.jsonl'
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--journal', str(journal)]) == 0
        assert _mod.main(['--cyg-dir', str(d), '--retranslate-all',
                          '--journal', str(journal)]) == 0
        status = json.loads((d / 'translations-status.json').read_text())
        assert (status['translated'], status['reused']) == (2, 0)
        assert (tmp_path / 'j.jsonl.bak').exists()

    def test_retranslate_all_is_not_for_some_wordnets(self, argos, tmp_path):
        with pytest.raises(SystemExit):
            _mod.main(['--cyg-dir', str(_cyg_dir(tmp_path)), '--retranslate-all',
                       '--wordnet', 'dn'])

    def test_time_budget(self, argos, tmp_path, monkeypatch, capsys):
        d = _cyg_dir(tmp_path)
        seen = {}

        def update(*args, **kwargs):
            seen.update(kwargs)
            return update_translations(*args, **{**kwargs, 'budget': 0.5,
                                                 'clock': iter(range(100)).__next__})
        monkeypatch.setattr(_mod, 'update_translations', update)
        assert _mod.main(['--cyg-dir', str(d), '--translate', '--time-budget', '90',
                          '--journal', str(tmp_path / 'j.jsonl')]) == 0
        assert seen['budget'] == 90 * 60
        out = capsys.readouterr().out
        assert 'Time budget: 90 minutes' in out
        assert 'The time budget (90 min) ran out: 2 gloss(es) are left for the next run' in out
        status = json.loads((d / 'translations-status.json').read_text())
        assert status['out_of_time'] is True and status['complete'] is False

    def test_without_an_engine_missing_translations_are_reported(self, no_mt, tmp_path,
                                                                  capsys):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d), '--translate']) == 0
        out = capsys.readouterr().out
        assert 'neither argostranslate nor transformers is installed' in out
        assert '2 gloss(es) without a current translation' in out
        assert not (d / 'translations.cyg.gz').exists()

    def test_require_current_makes_a_missing_translation_an_error(self, no_argos, tmp_path):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d), '--require-current']) == 1

    def test_checking_only_never_imports_argostranslate(self, no_argos, tmp_path):
        d = _cyg_dir(tmp_path)
        assert _mod.main(['--cyg-dir', str(d)]) == 0

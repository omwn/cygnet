"""Tests for cygnet_build/mtg.py: the machine-translated glosses, one
translation .cyg file per wordnet, rebuilt only when its inventory hash or
MT model no longer matches."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from cygnet_fixtures import cygnet_to_lmf, lmf_to_cyg

from cygnet_build import mtg
from cygnet_build.format import cyg
from cygnet_build.mtg import (
    Inventory,
    SourceGloss,
    inventories,
    inventory_hash,
    is_current,
    read_translations,
    select_translations,
    translation_path,
    update_translations,
)

_WORDNETS = Path(__file__).parent / 'wordnets'


# ------------------------------------------------------------------ helpers

def write_source(cyg_dir: Path, glosses: list[tuple[str, str, str]], wid: str = 'dn',
                 language: str = 'da') -> Path:
    """A wordnet .cyg file whose concepts each have the glosses given as
    (concept id, language, text); a text ending in '…' is truncated."""
    concepts = sorted({c for c, _l, _t in glosses})
    records = [cyg.Concept(c, 'noun', ili=c.removeprefix('cili.') if c.startswith('cili.') else None)
               for c in concepts]
    records += [cyg.Gloss(c, lang, text, truncated=text.endswith('…'))
                for c, lang, text in glosses]
    return cyg.write_cyg(cyg_dir / f'{wid}-1.cyg', cyg.Header(wid, f'{wid} wordnet', '1', language),
                         records)


class StubTranslator(mtg.Translator):
    """Upper-cases its input.  No model for 'xx'; 'yy' fails as a network
    would."""

    name = 'stub'

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.translated: list[str] = []

    def for_language(self, language):
        self.asked.append(language)
        if language == 'xx':
            return None
        if language == 'yy':
            raise ConnectionError('no network')

        def translate(text):
            self.translated.append(text)
            return text.upper()
        return translate


_DN = [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat der…'),
       ('cili.i3', 'da', 'en køter'),                   # CILI has its English gloss
       ('dn.s3', 'da', 'et dyr'), ('dn.s3', 'en', 'an animal')]   # has an English gloss


@pytest.fixture()
def cyg_dir(tmp_path):
    d = tmp_path / 'cyg'
    d.mkdir()
    write_source(d, _DN)
    return d


def _glosses(path: Path) -> list[cyg.Gloss]:
    return [r for r in cyg.iter_records(path) if isinstance(r, cyg.Gloss)]


# ---------------------------------------------------------------- inventory

class TestInventories:
    def test_non_english_glosses_of_local_concepts_without_an_english_one(self, cyg_dir):
        inv = inventories(cyg_dir)['dn']
        assert inv.glosses == [SourceGloss('dn.s1', 'da', 'en hund'),
                               SourceGloss('dn.s2', 'da', 'en kat der…', truncated=True)]

    def test_lmf_definitions_of_non_cili_concepts_in_other_languages(self, tmp_path):
        lmf_to_cyg(_WORDNETS / 'lmf-xx.xml', tmp_path / 'lmf-xx-1.0.cyg', language='fi')
        # xx-ghost is the only local concept; its gloss is in the lexicon's
        # language (written as fi).  The English gloss of xx-dog and every
        # CILI concept are left out.
        assert inventories(tmp_path)['lmf-xx'].glosses == [
            SourceGloss('lmf-xx.xx-ghost', 'fi', 'paikallinen käsite')]

    def test_whitespace_collapsed_and_a_concept_with_an_english_gloss_left_out(self, tmp_path):
        (tmp_path / 'wn-zz-1.0.xml').write_text(cygnet_to_lmf(
            '<CygnetResource id="wn-zz" language="zz" version="1.0">'
            '<Concept id="wn-zz.i1" ontological_category="NOUN"/>'
            '<Concept id="wn-zz.i2" ontological_category="NOUN"/>'
            '<Gloss definiendum="wn-zz.i1" language="zz"><AnnotatedSentence>un  chien</AnnotatedSentence></Gloss>'
            '<Gloss definiendum="wn-zz.i2" language="zz"><AnnotatedSentence>un chat</AnnotatedSentence></Gloss>'
            '<Gloss definiendum="wn-zz.i2" language="en"><AnnotatedSentence>a cat</AnnotatedSentence></Gloss>'
            '<Gloss definiendum="cili.i3" language="zz"><AnnotatedSentence>chien</AnnotatedSentence></Gloss>'
            '</CygnetResource>'), encoding='utf-8')
        lmf_to_cyg(tmp_path / 'wn-zz-1.0.xml', tmp_path / 'wn-zz-1.0.cyg', language='fi')
        assert inventories(tmp_path)['wn-zz'].glosses == [
            SourceGloss('wn-zz.wn-zz.i1', 'fi', 'un chien')]

    def test_linked_wordnet_gloss_goes_to_the_shared_concept(self, tmp_path):
        """A wordnet outside a 'mul' release names its concepts by
        dc:identifier; its gloss is of the release's concept, as in the
        merge, and is not translated when the release glosses that concept
        in English.  The file names sort the wordnet before the release."""
        head = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<LexicalResource xmlns:dc="https://globalwordnet.github.io/schemas/dc/">\n')
        (tmp_path / 'zkin-0.2.xml').write_text(
            head + '<Lexicon id="zkin" label="K" language="mul" email="e" license="l" version="0.2">'
            '<Synset id="zkin-Fa" ili="in" partOfSpeech="n" dc:identifier="k:Fa">'
            '<Definition language="en">father</Definition></Synset>'
            '<Synset id="zkin-Mo" ili="in" partOfSpeech="n" dc:identifier="k:Mo"/>'
            '</Lexicon></LexicalResource>', encoding='utf-8')
        (tmp_path / 'wn-cs-1.0.xml').write_text(
            head + '<Lexicon id="wn-cs" label="C" language="cs" email="e" license="l" version="1.0">'
            '<Synset id="wn-cs-Fa" ili="" partOfSpeech="n" dc:identifier="k:Fa">'
            '<Definition>mužský rodič</Definition></Synset>'
            '<Synset id="wn-cs-Mo" ili="" partOfSpeech="n" dc:identifier="k:Mo">'
            '<Definition>ženský rodič</Definition></Synset>'
            '<Synset id="wn-cs-dog" ili="" partOfSpeech="n" dc:identifier="other:dog">'
            '<Definition>psovitá šelma</Definition></Synset>'
            '</Lexicon></LexicalResource>', encoding='utf-8')
        for name in ('zkin-0.2', 'wn-cs-1.0'):
            lmf_to_cyg(tmp_path / f'{name}.xml', tmp_path / f'{name}.cyg')
        found = inventories(tmp_path)
        assert found['wn-cs'].glosses == [SourceGloss('zkin.zkin-Mo', 'cs', 'ženský rodič'),
                                          SourceGloss('wn-cs.wn-cs-dog', 'cs', 'psovitá šelma')]
        assert found['zkin'].glosses == []

    def test_cili_and_translation_files_are_not_wordnets(self, cyg_dir):
        cyg.write_cyg(cyg_dir / 'cili.cyg', cyg.Header('cili', 'CILI', '1', 'en'),
                      [cyg.Concept('cili.i3', 'noun', 'i3')])
        cyg.write_cyg(cyg_dir / 'mtg.cyg', cyg.Header('mtg', 'old', '1', 'en'), [])
        assert list(inventories(cyg_dir)) == ['dn']


class TestInventoryHash:
    def test_is_the_sha256_of_the_sorted_lines(self):
        glosses = [SourceGloss('dn.s2', 'da', 'b…', True), SourceGloss('dn.s1', 'da', 'a')]
        lines = 'da\tdn.s1\ta\t0\nda\tdn.s2\tb…\t1'
        assert inventory_hash(glosses) == hashlib.sha256(lines.encode()).hexdigest()[:16]

    def test_order_and_repeats_make_no_difference(self):
        a, b = SourceGloss('dn.s1', 'da', 'a'), SourceGloss('dn.s2', 'da', 'b')
        assert inventory_hash([a, b]) == inventory_hash([b, a, b])

    @pytest.mark.parametrize('other', [
        SourceGloss('dn.s1', 'da', 'a!'), SourceGloss('dn.s9', 'da', 'a'),
        SourceGloss('dn.s1', 'sv', 'a'), SourceGloss('dn.s1', 'da', 'a', True)])
    def test_any_change_changes_it(self, other):
        assert inventory_hash([SourceGloss('dn.s1', 'da', 'a')]) != inventory_hash([other])

    def test_stable_across_reads(self, cyg_dir):
        assert inventories(cyg_dir)['dn'].hash == inventories(cyg_dir)['dn'].hash


# ------------------------------------------------------------------- update

class TestUpdate:
    def test_without_a_translator_a_missing_file_is_reported(self, cyg_dir):
        (outcome,) = update_translations(cyg_dir)
        assert (outcome.status, outcome.glosses, outcome.written) == ('missing', 2, 0)
        assert outcome.needs_translation
        assert not translation_path(cyg_dir / 'translations', 'dn').exists()

    def test_built_with_a_translator(self, cyg_dir):
        stub = StubTranslator()
        (outcome,) = update_translations(cyg_dir, translator=stub)
        assert (outcome.status, outcome.translated, outcome.written) == ('rebuilt', 2, 2)
        path = cyg_dir / 'translations' / 'dn.cyg.gz'
        assert cyg.validate(path) == []
        header = cyg.read_header(path)
        assert (header.id, header.version, header.translates, header.language) == (
            'mtg', mtg.MT_MODEL, 'dn', 'en')
        assert header.inventory == inventories(cyg_dir)['dn'].hash
        assert header.built_by == 'stub'
        assert _glosses(path) == [
            cyg.Gloss('dn.s1', 'en', 'EN HUND', translated_from='da',
                      provenance=[cyg.Provenance('mtg', mtg.MT_MODEL)], source_text='en hund'),
            cyg.Gloss('dn.s2', 'en', 'EN KAT DER…', translated_from='da', truncated=True,
                      provenance=[cyg.Provenance('mtg', mtg.MT_MODEL)], source_text='en kat der…')]
        assert is_current(path, inventories(cyg_dir)['dn'])

    def test_a_current_file_is_reused(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        before = (cyg_dir / 'translations' / 'dn.cyg.gz').read_bytes()
        stub = StubTranslator()
        (outcome,) = update_translations(cyg_dir, translator=stub)
        assert (outcome.status, outcome.written) == ('current', 2)
        assert stub.asked == []
        assert (cyg_dir / 'translations' / 'dn.cyg.gz').read_bytes() == before

    def test_a_stale_file_is_rebuilt_translating_only_what_changed(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat'),
                               ('dn.s4', 'da', 'en fugl')])
        stub = StubTranslator()
        (outcome,) = update_translations(cyg_dir, translator=stub)
        assert stub.translated == ['en kat', 'en fugl']
        assert (outcome.status, outcome.reused, outcome.translated) == ('rebuilt', 1, 2)
        path = cyg_dir / 'translations' / 'dn.cyg.gz'
        assert [(g.definiendum, g.text, g.truncated) for g in _glosses(path)] == [
            ('dn.s1', 'EN HUND', False), ('dn.s2', 'EN KAT', False), ('dn.s4', 'EN FUGL', False)]
        assert is_current(path, inventories(cyg_dir)['dn'])

    def test_a_new_model_translates_everything_again(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        stub = StubTranslator()
        (outcome,) = update_translations(cyg_dir, translator=stub, model='argos-2')
        assert (outcome.status, outcome.translated) == ('rebuilt', 2)
        assert cyg.read_header(cyg_dir / 'translations' / 'dn.cyg.gz').version == 'argos-2'

    def test_without_a_translator_a_stale_file_is_pruned(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat')])
        (outcome,) = update_translations(cyg_dir)
        assert (outcome.status, outcome.written, outcome.untranslated) == ('pruned', 1, 1)
        path = cyg_dir / 'translations' / 'dn.cyg.gz'
        assert [g.source_text for g in _glosses(path)] == ['en hund']
        assert not is_current(path, inventories(cyg_dir)['dn'])
        # still stale, and left as it is, until a translator is at hand
        (outcome,) = update_translations(cyg_dir)
        assert outcome.status == 'stale' and outcome.needs_translation

    def test_without_a_translator_a_file_with_nothing_left_goes(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        write_source(cyg_dir, [('dn.s1', 'da', 'ny tekst')])
        (outcome,) = update_translations(cyg_dir)
        assert outcome.status == 'missing'
        assert not (cyg_dir / 'translations' / 'dn.cyg.gz').exists()

    def test_a_language_without_a_model_counts_as_covered(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('xw.s1', 'xx', 'blah'), ('xw.s2', 'da', 'en hund')], 'xw', 'xx')
        stub = StubTranslator()
        (outcome,) = update_translations(d, translator=stub)
        assert (outcome.status, outcome.written, outcome.untranslated) == ('rebuilt', 1, 1)
        stub = StubTranslator()
        (outcome,) = update_translations(d, translator=stub)
        assert outcome.status == 'current' and stub.asked == []

    def test_a_failing_language_is_left_for_a_later_run(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('yw.s1', 'yy', 'blah'), ('yw.s2', 'da', 'en hund')], 'yw', 'yy')
        (outcome,) = update_translations(d, translator=StubTranslator(), log=lambda _m: None)
        assert (outcome.status, outcome.written) == ('stale', 1)
        assert outcome.needs_translation

    def test_the_cache_is_reused_and_appended_to(self, cyg_dir, tmp_path):
        cache = tmp_path / 'translated_glosses.jsonl'
        cache.write_text(json.dumps({'translated_definition': 'a dog', 'definiendum_id': 'dn.s1',
                                     'source_language': 'da', 'source_text': 'en hund'}) + '\n',
                         encoding='utf-8')
        stub = StubTranslator()
        (outcome,) = update_translations(cyg_dir, translator=stub, cache=cache)
        assert stub.translated == ['en kat der…']
        assert (outcome.reused, outcome.translated) == (1, 1)
        records = [json.loads(line) for line in cache.read_text(encoding='utf-8').splitlines()]
        assert records[-1] == {'translated_definition': 'EN KAT DER…', 'definiendum_id': 'dn.s2',
                               'source_language': 'da', 'source_text': 'en kat der…',
                               'model': mtg.MT_MODEL}

    def test_the_file_of_a_wordnet_with_nothing_to_translate_goes(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        write_source(cyg_dir, [('dn.s1', 'en', 'a dog')])
        (outcome,) = update_translations(cyg_dir)
        assert outcome.status == 'removed'
        assert not (cyg_dir / 'translations' / 'dn.cyg.gz').exists()

    def test_only_the_wordnets_asked_for(self, cyg_dir):
        write_source(cyg_dir, [('sv.s1', 'sv', 'en hund')], 'swn', 'sv')
        outcomes = update_translations(cyg_dir, translator=StubTranslator(), only=['swn'])
        assert [o.wordnet for o in outcomes] == ['swn']
        assert not (cyg_dir / 'translations' / 'dn.cyg.gz').exists()

    def test_status_is_written(self, cyg_dir):
        outcomes = update_translations(cyg_dir, translator=StubTranslator())
        mtg.write_status(cyg_dir / 'status.json', outcomes)
        status = json.loads((cyg_dir / 'status.json').read_text())
        assert status['dn']['status'] == 'rebuilt' and status['dn']['translated'] == 2


class TestFiles:
    def test_read_translations_by_source_gloss(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator())
        header, found = read_translations(cyg_dir / 'translations' / 'dn.cyg.gz')
        assert header.translates == 'dn'
        assert found[('da', 'dn.s2', 'en kat der…')] == mtg.Translation(
            'EN KAT DER…', True, mtg.MT_MODEL)

    def test_select_translations_of_the_build(self, tmp_path):
        for wid in ('dn', 'gone'):
            inv = Inventory(wid, wid, [SourceGloss(f'{wid}.s1', 'da', 'x')])
            mtg.write_translations(translation_path(tmp_path, wid), inv, {}, inv.glosses)
        assert [p.name for p in select_translations(tmp_path, {'dn'})] == ['dn.cyg.gz']
        assert len(select_translations(tmp_path, None)) == 2
        assert select_translations(tmp_path / 'none', None) == []


# ------------------------------------------------------------------ release

class _FakeGh:
    """Stands in for subprocess.run of `gh release download`."""

    def __init__(self, returncode=0, stderr='', files=()):
        self.returncode, self.stderr, self.files = returncode, stderr, files
        self.args = None

    def __call__(self, args, **_kwargs):
        self.args = args
        if self.returncode == 0:
            out = Path(args[args.index('--dir') + 1])
            for name in self.files:
                (out / name).write_text(name)
        return subprocess.CompletedProcess(args, self.returncode, '', self.stderr)


class TestFetchRelease:
    def test_downloads_the_files_replacing_the_old_ones(self, tmp_path):
        (tmp_path / 'old.cyg.gz').write_text('old')
        gh = _FakeGh(files=['dn.cyg.gz', 'omw-fi.cyg.gz'])
        fetched = mtg.fetch_release(tmp_path, run=gh)
        assert [p.name for p in fetched] == ['dn.cyg.gz', 'omw-fi.cyg.gz']
        assert sorted(p.name for p in tmp_path.iterdir()) == ['dn.cyg.gz', 'omw-fi.cyg.gz']
        assert gh.args[:4] == ['gh', 'release', 'download', 'translated-glosses']
        assert '*.cyg.gz' in gh.args

    @pytest.mark.parametrize('stderr', ['release not found', 'no assets match the file pattern'])
    def test_a_first_run_keeps_what_is_there(self, tmp_path, stderr, capsys):
        (tmp_path / 'dn.cyg.gz').write_text('local')
        assert mtg.fetch_release(tmp_path, run=_FakeGh(1, stderr)) == []
        assert (tmp_path / 'dn.cyg.gz').read_text() == 'local'
        assert stderr in capsys.readouterr().out

    def test_without_gh(self, tmp_path):
        def missing(*_a, **_k):
            raise FileNotFoundError('gh')
        assert mtg.fetch_release(tmp_path / 'new', run=missing) == []
        assert (tmp_path / 'new').is_dir()

    def test_the_command_line(self, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(mtg, 'fetch_release', lambda dest, tag: calls.append((dest, tag)))
        mtg.main(['fetch', str(tmp_path)])
        assert calls == [(tmp_path, 'translated-glosses')]

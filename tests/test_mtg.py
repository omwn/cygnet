"""Tests for cygnet_build/mtg.py: the machine-translated glosses, one
translation .cyg file for the whole build, compared with the source glosses
gloss by gloss."""

import gzip
import json
import re
import subprocess
from pathlib import Path

import pytest
from cygnet_fixtures import cygnet_to_lmf, lmf_to_cyg

from cygnet_build import mtg
from cygnet_build.format import cyg
from cygnet_build.mtg import (
    SourceGloss,
    Translation,
    read_journal,
    read_translations,
    select_translations,
    source_glosses,
    update_translations,
    wordnet_ids,
    write_translations,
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
    would.  After *stop_after* texts it raises KeyboardInterrupt, as a
    run interrupted by hand."""

    name = 'stub'

    def __init__(self, stop_after: int | None = None) -> None:
        self.asked: list[str] = []
        self.translated: list[str] = []
        self.stop_after = stop_after

    def for_language(self, language):
        self.asked.append(language)
        if language == 'xx':
            return None
        if language == 'yy':
            raise ConnectionError('no network')

        def translate(text):
            if self.stop_after is not None and len(self.translated) >= self.stop_after:
                raise KeyboardInterrupt
            self.translated.append(text)
            return text.upper()
        return translate


class FakeClock:
    """A clock that moves one second each time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 1
        return self.now


_DN = [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat der…'),
       ('cili.i3', 'da', 'en køter'),                   # CILI has its English gloss
       ('dn.s3', 'da', 'et dyr'), ('dn.s3', 'en', 'an animal')]   # has an English gloss


@pytest.fixture()
def cyg_dir(tmp_path):
    d = tmp_path / 'cyg'
    d.mkdir()
    write_source(d, _DN)
    return d


def _quiet(_message):
    pass


def _path(cyg_dir: Path) -> Path:
    return cyg_dir / 'translations.cyg.gz'


def _glosses(path: Path) -> list[cyg.Gloss]:
    return [r for r in cyg.iter_records(path) if isinstance(r, cyg.Gloss)]


def _texts(path: Path) -> dict[str, str]:
    return {g.source_text: g.text for g in _glosses(path)}


# ------------------------------------------------------------ source glosses

class TestSourceGlosses:
    def test_non_english_glosses_of_local_concepts_without_an_english_one(self, cyg_dir):
        assert source_glosses(cyg_dir) == [
            SourceGloss('dn.s1', 'da', 'en hund', wordnet='dn'),
            SourceGloss('dn.s2', 'da', 'en kat der…', truncated=True, wordnet='dn')]

    def test_lmf_definitions_of_non_cili_concepts_in_other_languages(self, tmp_path):
        lmf_to_cyg(_WORDNETS / 'lmf-xx.xml', tmp_path / 'lmf-xx-1.0.cyg', language='fi')
        # xx-ghost is the only local concept; its gloss is in the lexicon's
        # language (written as fi).  The English gloss of xx-dog and every
        # CILI concept are left out.
        assert source_glosses(tmp_path) == [
            SourceGloss('lmf-xx.xx-ghost', 'fi', 'paikallinen käsite', wordnet='lmf-xx')]

    def test_english_glosses_of_a_non_english_wordnet_are_not_translated(self, tmp_path):
        """A Finnish wordnet whose glosses are labelled English
        (gloss_language = "en" in wordnets.toml) has nothing to translate,
        and its concepts need no translation of other glosses either."""
        write_source(tmp_path, [('fi.s1', 'en', 'a dog'),
                                ('fi.s2', 'en', 'next week'), ('fi.s2', 'fi', 'ensi viikko'),
                                ('fi.s3', 'fi', 'kissa')], wid='fi', language='fi')
        assert source_glosses(tmp_path) == [SourceGloss('fi.s3', 'fi', 'kissa', wordnet='fi')]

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
        assert source_glosses(tmp_path) == [
            SourceGloss('wn-zz.wn-zz.i1', 'fi', 'un chien', wordnet='wn-zz')]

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
        assert source_glosses(tmp_path) == [
            SourceGloss('zkin.zkin-Mo', 'cs', 'ženský rodič', wordnet='wn-cs'),
            SourceGloss('wn-cs.wn-cs-dog', 'cs', 'psovitá šelma', wordnet='wn-cs')]
        assert wordnet_ids(tmp_path) == ['wn-cs', 'zkin']

    def test_cili_and_translation_files_are_not_wordnets(self, cyg_dir):
        cyg.write_cyg(cyg_dir / 'cili.cyg', cyg.Header('cili', 'CILI', '1', 'en'),
                      [cyg.Concept('cili.i3', 'noun', 'i3')])
        cyg.write_cyg(cyg_dir / 'mtg.cyg', cyg.Header('mtg', 'old', '1', 'en'), [])
        update_translations(cyg_dir, translator=StubTranslator())
        assert (cyg_dir / 'translations.cyg.gz').exists()
        assert wordnet_ids(cyg_dir) == ['dn']
        assert [g.concept for g in source_glosses(cyg_dir)] == ['dn.s1', 'dn.s2']

    def test_a_gloss_shared_by_two_wordnets_is_translated_once(self, cyg_dir):
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund')], 'dn2', 'da')
        assert [(g.concept, g.wordnet) for g in source_glosses(cyg_dir)] == [
            ('dn.s1', 'dn'), ('dn.s2', 'dn')]


# ------------------------------------------------------------------- update

class TestUpdate:
    def test_without_a_translator_nothing_is_written(self, cyg_dir):
        report = update_translations(cyg_dir)
        assert (report.glosses, report.written, report.pending) == (2, 0, 2)
        assert not report.complete and not report.changed
        assert not _path(cyg_dir).exists()

    def test_written_with_a_translator(self, cyg_dir):
        report = update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        assert (report.translated, report.written, report.pending) == (2, 2, 0)
        assert report.complete and report.changed
        path = _path(cyg_dir)
        assert cyg.validate(path) == []
        header = cyg.read_header(path)
        assert (header.id, header.version, header.language, header.built_by) == (
            'mtg', mtg.version_today(), 'en', 'stub')
        assert re.fullmatch(r'\d{4}\.\d{2}\.\d{2}', header.version)
        assert (header.label, header.licence, header.licence_url) == (
            'Cygnet Machine-Translated English Glosses', 'CC BY-SA 4.0',
            'https://creativecommons.org/licenses/by-sa/4.0/')
        prov = [cyg.Provenance('mtg', mtg.MT_MODEL)]
        assert _glosses(path) == [
            cyg.Gloss('dn.s1', 'en', 'EN HUND', translated_from='da', provenance=prov,
                      source_text='en hund'),
            cyg.Gloss('dn.s2', 'en', 'EN KAT DER…', translated_from='da', truncated=True,
                      provenance=prov, source_text='en kat der…')]
        assert report.wordnets == {'dn': {'glosses': 2, 'translated': 2}}

    def test_the_version_is_the_date_of_the_run(self):
        assert mtg.version_today(0) == '1970.01.01'
        assert mtg.version_today(1797699228) == '2026.12.19'

    def test_a_file_from_before_the_licence_is_written_again(self, cyg_dir):
        """An older file (no licence, the model as its version): its
        translations are kept, and it is written again with the licence
        and a date."""
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        path = _path(cyg_dir)
        mtg.write_translations(path, mtg.source_glosses(cyg_dir), mtg.read_translations(path),
                               'argos-1', 'stub')
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            text = f.read()
        text = re.sub(r' licen[cs]e(_url)?="[^"]*"', '', text)
        text = text.replace('label="Cygnet Machine-Translated English Glosses"',
                            'label="Machine-translated glosses"')
        with gzip.open(path, 'wt', encoding='utf-8') as f:
            f.write(text)
        assert cyg.read_header(path).licence is None
        report = update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        assert report.changed and (report.translated, report.reused) == (0, 2)
        header = cyg.read_header(path)
        assert (header.label, header.licence, header.version) == (
            mtg.MT_LABEL, mtg.MT_LICENCE, mtg.version_today())

    def test_one_file_for_every_wordnet(self, cyg_dir):
        write_source(cyg_dir, [('sw.s1', 'sv', 'en hund')], 'swn', 'sv')
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        assert [(g.definiendum, g.translated_from) for g in _glosses(_path(cyg_dir))] == [
            ('dn.s1', 'da'), ('dn.s2', 'da'), ('sw.s1', 'sv')]
        assert sorted(p.name for p in cyg_dir.iterdir()) == [
            'dn-1.cyg', 'swn-1.cyg', 'translations.cyg.gz']

    def test_unchanged_translations_are_reused_and_the_file_left_alone(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        before = _path(cyg_dir).read_bytes()
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, log=_quiet)
        assert (report.reused, report.translated, report.changed) == (2, 0, False)
        assert stub.asked == []
        assert _path(cyg_dir).read_bytes() == before

    def test_a_changed_text_is_translated_again(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat'),
                               ('dn.s4', 'da', 'en fugl')])
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, log=_quiet)
        assert stub.translated == ['en kat', 'en fugl']
        assert (report.reused, report.translated, report.dropped) == (1, 2, 1)
        assert [(g.definiendum, g.text, g.truncated) for g in _glosses(_path(cyg_dir))] == [
            ('dn.s1', 'EN HUND', False), ('dn.s2', 'EN KAT', False), ('dn.s4', 'EN FUGL', False)]

    def test_the_translation_of_a_gloss_that_has_gone_is_dropped(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund')])
        report = update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        assert (report.dropped, report.translated, report.changed) == (1, 0, True)
        assert list(_texts(_path(cyg_dir))) == ['en hund']

    def test_without_a_translator_the_file_is_only_compared(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        before = _path(cyg_dir).read_bytes()
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat')])
        report = update_translations(cyg_dir)
        assert (report.written, report.pending, report.dropped) == (1, 1, 1)
        assert _path(cyg_dir).read_bytes() == before

    def test_a_concept_given_an_english_gloss_loses_its_translation(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s1', 'en', 'a dog'),
                               ('dn.s2', 'da', 'en kat der…')])
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        assert list(_texts(_path(cyg_dir))) == ['en kat der…']

    def test_a_new_model_translates_everything_again(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, model='argos-2', log=_quiet)
        assert (report.translated, report.reused) == (2, 0)
        assert cyg.read_header(_path(cyg_dir)).version == mtg.version_today()
        assert {g.provenance[0].version for g in _glosses(_path(cyg_dir))} == {'argos-2'}

    def test_until_then_an_older_models_translation_is_kept(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        report = update_translations(cyg_dir, translator=StubTranslator(), model='argos-2',
                                     budget=0.5, clock=FakeClock(), log=_quiet)
        assert (report.translated, report.pending, report.outdated) == (0, 2, 2)
        assert report.out_of_time
        header = cyg.read_header(_path(cyg_dir))
        assert header.version == mtg.version_today()
        assert {g.provenance[0].version for g in _glosses(_path(cyg_dir))} == {mtg.MT_MODEL}
        stub = StubTranslator()
        update_translations(cyg_dir, translator=stub, model='argos-2', log=_quiet)
        assert stub.translated == ['en hund', 'en kat der…']

    def test_a_language_without_a_model(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('xw.s1', 'xx', 'blah'), ('xw.s2', 'da', 'en hund')], 'xw', 'xx')
        report = update_translations(d, translator=StubTranslator(), log=_quiet)
        assert (report.written, report.no_model, report.pending) == (1, 1, 0)
        assert report.complete

    def test_a_failing_language_is_left_for_a_later_run(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('yw.s1', 'yy', 'blah'), ('yw.s2', 'da', 'en hund')], 'yw', 'yy')
        report = update_translations(d, translator=StubTranslator(), log=_quiet)
        assert (report.written, report.pending) == (1, 1)
        assert not report.complete

    def test_only_the_wordnets_asked_for_are_translated(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        write_source(cyg_dir, [('sw.s1', 'sv', 'en hund')], 'swn', 'sv')
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'ny')])
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, only=['swn'], log=_quiet)
        assert stub.translated == ['en hund']
        assert (report.reused, report.translated, report.pending) == (1, 1, 1)
        assert _texts(_path(cyg_dir)) == {'en hund': 'EN HUND'}
        assert [g.definiendum for g in _glosses(_path(cyg_dir))] == ['dn.s1', 'sw.s1']

    def test_status_is_written(self, cyg_dir):
        report = update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        mtg.write_status(cyg_dir / 'status.json', report)
        status = json.loads((cyg_dir / 'status.json').read_text())
        assert status['complete'] is True and status['translated'] == 2
        assert status['model'] == mtg.MT_MODEL
        assert status['wordnets'] == {'dn': {'glosses': 2, 'translated': 2}}


class TestRetranslateAll:
    def test_everything_is_translated_again(self, cyg_dir, tmp_path):
        journal = tmp_path / 'journal.jsonl'
        update_translations(cyg_dir, translator=StubTranslator(), journal=journal, log=_quiet)
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, journal=journal,
                                     retranslate_all=True, log=_quiet)
        assert stub.translated == ['en hund', 'en kat der…']
        assert (report.reused, report.translated, report.changed) == (0, 2, True)
        # The old file and journal are set aside, and the new journal has
        # only this run's translations.
        assert (cyg_dir / 'translations.cyg.gz.bak').exists()
        assert len((tmp_path / 'journal.jsonl.bak').read_text().splitlines()) == 2
        assert len(journal.read_text().splitlines()) == 2

    def test_it_really_ignores_the_journal_and_the_old_file(self, cyg_dir, tmp_path):
        journal = tmp_path / 'journal.jsonl'
        journal.write_text(json.dumps({
            'translated_definition': 'stale', 'definiendum_id': 'dn.s1', 'source_language': 'da',
            'source_text': 'en hund', 'model': mtg.MT_MODEL}) + '\n', encoding='utf-8')
        write_translations(_path(cyg_dir), source_glosses(cyg_dir),
                           {('da', 'dn.s2', 'en kat der…'): Translation('old', mtg.MT_MODEL)})
        update_translations(cyg_dir, translator=StubTranslator(), journal=journal,
                            retranslate_all=True, log=_quiet)
        assert _texts(_path(cyg_dir)) == {'en hund': 'EN HUND', 'en kat der…': 'EN KAT DER…'}

    def test_an_interrupted_run_resumes_without_the_option(self, cyg_dir, tmp_path):
        journal = tmp_path / 'journal.jsonl'
        update_translations(cyg_dir, translator=StubTranslator(), journal=journal, log=_quiet)
        with pytest.raises(KeyboardInterrupt):
            update_translations(cyg_dir, translator=StubTranslator(stop_after=1),
                                journal=journal, retranslate_all=True, log=_quiet)
        assert not _path(cyg_dir).exists()       # set aside, not yet written again
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, journal=journal, log=_quiet)
        assert stub.translated == ['en kat der…']
        assert (report.reused, report.translated) == (1, 1)

    def test_not_with_some_wordnets(self, cyg_dir):
        with pytest.raises(ValueError):
            update_translations(cyg_dir, translator=StubTranslator(), only=['dn'],
                                retranslate_all=True)

    def test_without_a_translator_nothing_is_set_aside(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        update_translations(cyg_dir, retranslate_all=True)
        assert _path(cyg_dir).exists()


class TestTimeBudget:
    def _cyg_dir(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [(f'dn.s{i}', 'da', f'tekst {i}') for i in range(6)]
                     + [('sw.s1', 'sv', 'en hund')])
        return d

    def test_what_does_not_fit_is_left_for_the_next_run(self, tmp_path):
        d = self._cyg_dir(tmp_path)
        messages = []
        # The clock moves a second each read: the start (1, so the budget
        # ends at 5.5), then once before each language (2) and each gloss
        # (3, 4, 5 are translated; 6 is too late).
        report = update_translations(d, translator=StubTranslator(), budget=4.5,
                                     clock=FakeClock(), log=messages.append)
        assert report.out_of_time and not report.complete
        assert (report.translated, report.pending, report.written) == (3, 4, 3)
        assert report.changed and len(_glosses(d / 'translations.cyg.gz')) == 3
        assert any('Time budget used up: 4 gloss(es) left' in m for m in messages)
        stub = StubTranslator()
        report = update_translations(d, translator=stub, log=_quiet)
        assert (report.reused, report.translated) == (3, 4)
        assert report.complete

    def test_no_budget_no_limit(self, tmp_path):
        d = self._cyg_dir(tmp_path)
        report = update_translations(d, translator=StubTranslator(), clock=FakeClock(),
                                     log=_quiet)
        assert (report.translated, report.out_of_time) == (7, False)


class TestJournal:
    def test_an_interrupted_run_resumes_from_the_journal(self, cyg_dir, tmp_path):
        journal = tmp_path / 'journal.jsonl'
        with pytest.raises(KeyboardInterrupt):
            update_translations(cyg_dir, translator=StubTranslator(stop_after=1),
                                journal=journal, log=_quiet)
        assert not _path(cyg_dir).exists()
        assert [json.loads(line) for line in journal.read_text().splitlines()] == [{
            'translated_definition': 'EN HUND', 'definiendum_id': 'dn.s1',
            'source_language': 'da', 'source_text': 'en hund', 'model': mtg.MT_MODEL}]
        stub = StubTranslator()
        report = update_translations(cyg_dir, translator=stub, journal=journal, log=_quiet)
        assert stub.translated == ['en kat der…']
        assert (report.reused, report.translated) == (1, 1)
        assert _texts(_path(cyg_dir)) == {'en hund': 'EN HUND', 'en kat der…': 'EN KAT DER…'}

    def test_the_journal_wins_over_the_file(self, cyg_dir, tmp_path):
        journal = tmp_path / 'journal.jsonl'
        write_translations(_path(cyg_dir), source_glosses(cyg_dir),
                           {('da', 'dn.s1', 'en hund'): Translation('from the file', mtg.MT_MODEL)})
        journal.write_text(json.dumps({
            'translated_definition': 'from the journal', 'definiendum_id': 'dn.s1',
            'source_language': 'da', 'source_text': 'en hund'}) + '\n', encoding='utf-8')
        update_translations(cyg_dir, translator=StubTranslator(), journal=journal, log=_quiet)
        assert _texts(_path(cyg_dir))['en hund'] == 'from the journal'

    def test_records_that_cannot_be_matched_are_skipped(self, tmp_path):
        journal = tmp_path / 'journal.jsonl'
        journal.write_text(
            '{"translated_definition": "old", "definiendum_id": "x.i1", "source_language": "de"}\n'
            + json.dumps({'translated_definition': 'a dog', 'definiendum_id': 'dn.s1',
                          'source_language': 'da', 'source_text': 'en hund',
                          'model': 'argos-0'}) + '\n'
            + '{"translated_definition": "cut sh', encoding='utf-8')
        assert read_journal(journal) == {('da', 'dn.s1', 'en hund'): Translation('a dog', 'argos-0')}
        assert read_journal(tmp_path / 'none.jsonl') == {}


# -------------------------------------------------------------------- files

class TestFiles:
    def test_read_translations_by_source_gloss_with_each_glosss_model(self, cyg_dir):
        glosses = source_glosses(cyg_dir)
        write_translations(_path(cyg_dir), glosses, {
            ('da', 'dn.s1', 'en hund'): Translation('A DOG', 'argos-0'),
            ('da', 'dn.s2', 'en kat der…'): Translation('A CAT', 'argos-1')}, 'argos-1')
        assert read_translations(_path(cyg_dir)) == {
            ('da', 'dn.s1', 'en hund'): Translation('A DOG', 'argos-0'),
            ('da', 'dn.s2', 'en kat der…'): Translation('A CAT', 'argos-1', True)}
        assert cyg.validate(_path(cyg_dir)) == []

    def test_the_header_has_no_translates_or_inventory(self, cyg_dir):
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        with __import__('gzip').open(_path(cyg_dir), 'rt', encoding='utf-8') as f:
            start = f.read(400)
        assert 'translates=' not in start and 'inventory=' not in start


class TestSelectTranslations:
    def test_only_translations_of_glosses_of_the_build_as_they_are_now(self, cyg_dir, tmp_path):
        write_source(cyg_dir, [('sw.s1', 'sv', 'en hund')], 'swn', 'sv')
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        # swn leaves the build, and a dn gloss changes (not yet translated)
        (cyg_dir / 'swn-1.cyg').unlink()
        write_source(cyg_dir, [('dn.s1', 'da', 'en hund'), ('dn.s2', 'da', 'en kat')])
        dest = tmp_path / 'sel' / 'selected.cyg.gz'
        assert select_translations(cyg_dir, dest, log=_quiet) == [dest]
        assert [(g.definiendum, g.text) for g in _glosses(dest)] == [('dn.s1', 'EN HUND')]
        assert cyg.read_header(dest).id == 'mtg'

    def test_the_manifest_limits_the_wordnets(self, cyg_dir, tmp_path):
        write_source(cyg_dir, [('sw.s1', 'sv', 'en hund')], 'swn', 'sv')
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        (cyg_dir / 'manifest.txt').write_text('swn-1.cyg\n', encoding='utf-8')
        dest = tmp_path / 'selected.cyg.gz'
        select_translations(cyg_dir, dest, log=_quiet)
        assert [g.definiendum for g in _glosses(dest)] == ['sw.s1']

    def test_nothing_to_select(self, cyg_dir, tmp_path):
        assert select_translations(cyg_dir, tmp_path / 's.cyg.gz', log=_quiet) == []
        update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        write_source(cyg_dir, [('dn.s1', 'da', 'ny')])
        assert select_translations(cyg_dir, tmp_path / 's.cyg.gz', log=_quiet) == []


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
                (out / name).write_text('new')
        return subprocess.CompletedProcess(args, self.returncode, '', self.stderr)


class TestFetchRelease:
    def test_downloads_the_file_replacing_the_old_one(self, tmp_path):
        dest = tmp_path / 'translations.cyg.gz'
        dest.write_text('old')
        gh = _FakeGh(files=['translations.cyg.gz'])
        assert mtg.fetch_release(dest, run=gh) == dest
        assert dest.read_text() == 'new'
        assert sorted(p.name for p in tmp_path.iterdir()) == ['translations.cyg.gz']
        assert gh.args[:4] == ['gh', 'release', 'download', 'translated-glosses']
        assert gh.args[gh.args.index('--pattern') + 1] == 'translations.cyg.gz'

    @pytest.mark.parametrize('stderr', ['release not found', 'no assets match the file pattern'])
    def test_a_first_run_keeps_what_is_there(self, tmp_path, stderr, capsys):
        dest = tmp_path / 'translations.cyg.gz'
        dest.write_text('local')
        assert mtg.fetch_release(dest, run=_FakeGh(1, stderr)) is None
        assert dest.read_text() == 'local'
        assert stderr in capsys.readouterr().out

    def test_without_gh(self, tmp_path):
        def missing(*_a, **_k):
            raise FileNotFoundError('gh')
        assert mtg.fetch_release(tmp_path / 'new' / 'translations.cyg.gz', run=missing) is None
        assert (tmp_path / 'new').is_dir()

    def test_the_command_line(self, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(mtg, 'fetch_release', lambda dest, tag: calls.append((dest, tag)))
        mtg.main(['fetch', str(tmp_path / 't.cyg.gz')])
        mtg.main(['fetch'])
        assert calls == [(tmp_path / 't.cyg.gz', 'translated-glosses'),
                         (Path('bin/cyg/translations.cyg.gz'), 'translated-glosses')]


# ------------------------------------------------- engines and English gaps

class TestPerLanguageModels:
    """A language another engine translates (OPUS-MT) has its own model:
    its translations are current when made by that model."""

    def test_each_language_is_checked_against_its_model(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('w.s1', 'da', 'en hund'), ('w.s2', 'af', "'n hond")], 'w')
        models = {'af': 'opus-mt-af-en@0000000000'}
        update_translations(d, translator=StubTranslator(), models=models, log=_quiet)
        versions = {g.translated_from: g.provenance[0].version for g in _glosses(_path(d))}
        assert versions == {'da': mtg.MT_MODEL, 'af': 'opus-mt-af-en@0000000000'}
        stub = StubTranslator()
        report = update_translations(d, translator=stub, models=models, log=_quiet)
        assert stub.translated == [] and report.reused == 2
        # a new pinned revision translates that language's glosses again
        stub = StubTranslator()
        update_translations(d, translator=stub, models={'af': 'opus-mt-af-en@1111111111'},
                            log=_quiet)
        assert stub.translated == ["'n hond"]

    def test_the_default_models_are_mt_models_toml(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('w.s1', 'af', "'n hond")], 'w')
        update_translations(d, translator=StubTranslator(), log=_quiet)
        [gloss] = _glosses(_path(d))
        assert gloss.provenance[0].version == 'opus-mt-af-en@53646a6a13'


class TestEnglishGaps:
    """After Step 4, how many of the concepts the merge keeps have no
    English gloss, and why; and, apart, how many it leaves out."""

    def test_reasons(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('w.s1', 'da', 'en hund'),      # translated
                         ('w.s2', 'xx', 'blah'),         # no model
                         ('w.s3', 'yy', 'blah'),         # failed
                         ('w.s4', 'en', 'an animal'),    # English
                         ('cili.i9', 'da', 'en køter')], 'w')   # CILI has none here
        cyg.write_cyg(d / 'x-1.cyg', cyg.Header('x', 'x', '1', 'da'),
                      [cyg.Concept('x.s5', 'noun')])    # no gloss at all
        report = update_translations(d, translator=StubTranslator(), log=_quiet)
        # x.s5 has no gloss: the merge leaves it out, so it is no English gap
        assert report.concepts == 5
        assert report.without_english == {'cili': 1, 'no_model': 1, 'not_translated': 1}
        assert report.left_out == {'x': 1}
        assert report.no_model_languages == {'xx': 1}
        assert report.failed == 1

    def test_left_out_by_wordnet_most_first(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('w.s1', 'da', 'en hund')], 'w')
        cyg.write_cyg(d / 'x-1.cyg', cyg.Header('x', 'x', '1', 'da'),
                      [cyg.Concept('x.s1', 'noun')])
        cyg.write_cyg(d / 'y-1.cyg', cyg.Header('y', 'y', '1', 'da'),
                      [cyg.Concept('y.s1', 'noun'), cyg.Concept('y.s2', 'noun'),
                       cyg.Concept('w.s1', 'noun')])   # w.s1 has w's gloss
        report = update_translations(d, log=_quiet)
        assert report.left_out == {'y': 2, 'x': 1}
        assert report.concepts == 1
        mtg.write_status(d / 'status.json', report)
        assert json.loads((d / 'status.json').read_text())['left_out'] == {'y': 2, 'x': 1}

    def test_the_counts_are_those_of_the_merged_database(self, tmp_path):
        """What Step 4 counts is what the merge makes: its concepts are the
        merged database's, and so are those without an English gloss."""
        from cygnet_build.merge import MergeBuilder
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('w.s1', 'da', 'en hund'),      # translated
                         ('w.s2', 'xx', 'blah'),         # no model
                         ('w.s4', 'en', 'an animal'),    # English
                         ('cili.i9', 'da', 'en køter')], 'w')
        cyg.write_cyg(d / 'x-1.cyg', cyg.Header('x', 'x', '1', 'da'),
                      [cyg.Concept('x.s5', 'noun'), cyg.Concept('x.s6', 'noun')])
        cyg.write_cyg(d / 'cili.cyg', cyg.Header('cili', 'CILI', '1', 'en'),
                      [cyg.Concept('cili.i8', 'noun', ili='i8'),
                       cyg.Gloss('cili.i8', 'en', 'a thing')])
        report = update_translations(d, translator=StubTranslator(), log=_quiet)
        b = MergeBuilder(tmp_path / 'c.db', tmp_path / 'p.db')
        for f in (d / 'cili.cyg', d / 'w-1.cyg', d / 'x-1.cyg', _path(d)):
            b.process_file(f)
        removed = b.cascade_delete()
        b.conn.commit()
        merged = b.cur.execute("""SELECT COUNT(*) FROM concepts WHERE id NOT IN
                                  (SELECT id FROM concepts WHERE id = 'cili.i8')""").fetchone()[0]
        english = b.cur.execute("""SELECT COUNT(DISTINCT g.concept_rowid) FROM glosses g
                                   JOIN languages l ON l.rowid = g.language_rowid
                                   JOIN concepts c ON c.rowid = g.concept_rowid
                                   WHERE l.code = 'en' AND c.id != 'cili.i8'""").fetchone()[0]
        assert removed['concepts'] == sum(report.left_out.values()) == 2
        assert merged == report.concepts == 4
        assert merged - english == sum(report.without_english.values()) == 2

    def test_none_when_every_concept_has_one(self, cyg_dir):
        cyg.write_cyg(cyg_dir / 'cili.cyg', cyg.Header('cili', 'CILI', '1', 'en'),
                      [cyg.Concept('cili.i3', 'noun', ili='i3'),
                       cyg.Gloss('cili.i3', 'en', 'a mongrel')])
        report = update_translations(cyg_dir, translator=StubTranslator(), log=_quiet)
        assert report.without_english == {}
        mtg.write_status(cyg_dir / 'status.json', report)
        status = json.loads((cyg_dir / 'status.json').read_text())
        assert status['without_english'] == {} and status['concepts'] == 4


class FallbackStub(StubTranslator):
    """Translates 'ja' as nothing for a text in *empty*; its fallback
    translates as '<fb> TEXT', or as nothing for a text in *fallback_empty*;
    with *broken* the fallback cannot be had."""

    def __init__(self, empty=(), fallback_empty=(), broken=False, has_fallback=True):
        super().__init__()
        self.empty, self.fallback_empty = set(empty), set(fallback_empty)
        self.broken, self.has_fallback = broken, has_fallback
        self.fallback_asked: list[str] = []
        self.by_fallback: list[str] = []

    def for_language(self, language):
        upper = super().for_language(language)
        return lambda text: '  ' if text in self.empty else upper(text)

    def fallback_for(self, language):
        self.fallback_asked.append(language)
        if self.broken:
            raise ConnectionError('no network')
        if not self.has_fallback:
            return None

        def translate(text):
            self.by_fallback.append(text)
            return '' if text in self.fallback_empty else f'<fb> {text.upper()}'
        return translate


_FALLBACKS = {'ja': 'opus-mt-ja-en@0770961a39'}


class TestFallback:
    """A gloss its engine translates as nothing goes to the language's
    fallback model; failing that, it has failed."""

    @pytest.fixture()
    def ja(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('wnja.s1', 'ja', '犬'), ('wnja.s2', 'ja', '極限に至る'),
                         ('wnja.s3', 'ja', '無理矢理起こす')], 'wnja', 'ja')
        return d

    def test_an_empty_translation_goes_to_the_fallback(self, ja, tmp_path):
        journal = tmp_path / 'j.jsonl'
        stub = FallbackStub(empty={'極限に至る', '無理矢理起こす'})
        report = update_translations(ja, translator=stub, journal=journal, models={},
                                     fallbacks=_FALLBACKS, log=_quiet)
        assert stub.by_fallback == ['極限に至る', '無理矢理起こす']
        assert stub.fallback_asked == ['ja']              # loaded once
        assert (report.translated, report.fallback, report.failed) == (3, 2, 0)
        assert report.complete
        models = {g.source_text: (g.text, g.provenance[0].version) for g in _glosses(_path(ja))}
        assert models == {'犬': ('犬', 'argos-1'),
                          '極限に至る': ('<fb> 極限に至る', 'opus-mt-ja-en@0770961a39'),
                          '無理矢理起こす': ('<fb> 無理矢理起こす', 'opus-mt-ja-en@0770961a39')}
        records = {r['source_text']: r['model'] for r in map(json.loads, journal.open())}
        assert records['極限に至る'] == 'opus-mt-ja-en@0770961a39'
        assert records['犬'] == 'argos-1'
        # the next run reuses them all, from the file or from the journal alone
        for path in (_path(ja), None):
            if path is None:
                _path(ja).unlink()
            stub = FallbackStub(empty={'極限に至る', '無理矢理起こす'})
            report = update_translations(ja, translator=stub, journal=journal, models={},
                                         fallbacks=_FALLBACKS, log=_quiet)
            assert (report.reused, report.translated) == (3, 0)
            assert stub.translated == stub.by_fallback == []

    def test_an_empty_journal_translation_is_tried_again(self, ja, tmp_path):
        journal = tmp_path / 'j.jsonl'
        journal.write_text(''.join(
            json.dumps({'translated_definition': text, 'definiendum_id': c,
                        'source_language': 'ja', 'source_text': s, 'model': 'argos-1'},
                       ensure_ascii=False) + '\n'
            for c, s, text in (('wnja.s1', '犬', 'dog'), ('wnja.s2', '極限に至る', ''),
                               ('wnja.s3', '無理矢理起こす', ' '))), encoding='utf-8')
        stub = FallbackStub(empty={'極限に至る'})
        report = update_translations(ja, translator=stub, journal=journal, models={},
                                     fallbacks=_FALLBACKS, log=_quiet)
        assert stub.translated == ['無理矢理起こす']   # 極限に至る came back empty again
        assert stub.by_fallback == ['極限に至る']
        assert (report.reused, report.translated, report.fallback) == (1, 2, 1)
        assert _texts(_path(ja)) == {'犬': 'dog', '極限に至る': '<fb> 極限に至る',
                                     '無理矢理起こす': '無理矢理起こす'}

    @pytest.mark.parametrize('stub, fallbacks', [
        (FallbackStub(empty={'極限に至る'}), {}),                                 # none listed
        (FallbackStub(empty={'極限に至る'}, has_fallback=False), _FALLBACKS),     # not installed
        (FallbackStub(empty={'極限に至る'}, broken=True), _FALLBACKS),            # cannot be had
        (FallbackStub(empty={'極限に至る'}, fallback_empty={'極限に至る'}), _FALLBACKS),
    ])
    def test_otherwise_the_gloss_has_failed(self, ja, tmp_path, stub, fallbacks):
        journal = tmp_path / 'j.jsonl'
        report = update_translations(ja, translator=stub, journal=journal, models={},
                                     fallbacks=fallbacks, log=_quiet)
        assert (report.translated, report.failed, report.pending) == (2, 1, 1)
        assert not report.complete
        assert '極限に至る' not in _texts(_path(ja))
        assert '極限に至る' not in journal.read_text(encoding='utf-8')
        assert report.without_english == {'not_translated': 1}

    def test_a_language_without_a_fallback_is_not_offered_one(self, tmp_path):
        d = tmp_path / 'cyg'
        d.mkdir()
        write_source(d, [('w.s1', 'da', 'en hund')], 'w')
        stub = FallbackStub(empty={'en hund'})
        report = update_translations(d, translator=stub, models={}, fallbacks=_FALLBACKS,
                                     log=_quiet)
        assert stub.fallback_asked == [] and report.failed == 1


class TestMtModelsFile:
    def test_every_model_is_pinned_and_redistributable(self):
        from cygnet_build import mt_engines
        models = mt_engines.load_models()
        assert set(models) >= {'af', 'gd', 'nso', 'tn', 've', 'xh', 'zu'}
        for m in models.values():
            assert m.model.startswith('Helsinki-NLP/opus-mt-') and m.model.endswith('-en')
            assert len(m.revision) == 40
            # no non-commercial licences: the output is released CC BY-style
            assert m.licence in {'Apache-2.0', 'MIT', 'CC-BY-4.0'}

    def test_japanese_is_a_fallback(self):
        from cygnet_build import mt_engines
        models = mt_engines.load_models()
        assert models['ja'].fallback and not models['af'].fallback
        assert 'ja' not in mt_engines.model_names(models)
        assert mt_engines.fallback_names(models) == {'ja': 'opus-mt-ja-en@0770961a39'}
        assert 'glosses Argos translates as nothing' in mt_engines.citation(models)

    @pytest.mark.parametrize('entry, message', [
        ('[af]\nmodel = "m"\nrevision = "' + 'a' * 40 + '"\nlicence = "Apache-2.0"\n'
         'fallback = "yes"\n', 'fallback must be'),
        ('[af]\nmodel = "m"\nrevision = "main"\nlicence = "Apache-2.0"\n', 'full commit'),
        ('[af]\nrevision = "' + 'a' * 40 + '"\nlicence = "Apache-2.0"\n', 'model and a licence'),
    ])
    def test_bad_entries_are_refused(self, tmp_path, entry, message):
        from cygnet_build import mt_engines
        path = tmp_path / 'm.toml'
        path.write_text(entry)
        with pytest.raises(ValueError, match=message):
            mt_engines.load_models(path)

    def test_the_translator_loads_a_model_once(self):
        from cygnet_build import mt_engines
        loaded = []
        opus = mt_engines.OpusMtTranslator(
            mt_engines.load_models(), load=lambda m: loaded.append(m.name) or str.upper)
        assert opus.for_language('xh')('inja') == 'INJA'
        opus.for_language('xh')
        assert opus.for_language('da') is None
        assert loaded == ['opus-mt-xh-en@f5d16b7ee5']

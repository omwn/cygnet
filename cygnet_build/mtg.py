"""The machine-translated glosses (Step 4): one translation ``.cyg`` file
for the whole build.

All machine-translated glosses live in ``bin/cyg/translations.cyg.gz``,
resource ``mtg``: English glosses, each with what identifies the gloss it
translates: its concept (``definiendum``), its language
(``translated_from``), its exact text (``source_text``) and ``truncated``.
Each gloss's ``Provenance`` names the MT model that made it
(``version``): ``argos-1`` (:data:`MT_MODEL`, Argos Translate) or, for a
language Argos has no model for, the pinned OPUS-MT model of
``cygnet_build/data/mt_models.toml`` (:mod:`cygnet_build.mt_engines`, e.g.
``opus-mt-af-en@53646a6a13``).  When the engine of a language translates
a gloss as nothing (an empty string), the language's fallback OPUS-MT
model is tried, if mt_models.toml lists one (``fallback = true``), and
the gloss records that model; a gloss no engine translates is counted as
failed, and tried again by the next run.  The root's ``version`` is
the date of the run that last changed the translations (YYYY.MM.DD), its
licence CC BY-SA 4.0, its ``citation`` credits both engines.

Which glosses need translating (the build's **source glosses**): the
wordnets' non-English glosses, not themselves translations, of concepts
that are not CILI's and that no source glosses in English.  A concept is
named as the merge names it (:func:`cygnet_build.merge.concept_of`): the
source's own id, or the shared concept of a multi-lexicon release.

The comparison is per gloss.  A translation is **reused** when its
(language, concept, exact source text) is still a source gloss and its
model is the current one for its language (:data:`MT_MODEL`, or the
language's OPUS-MT model, or its fallback model) and its text is not
empty; any other source gloss is translated afresh, and a translation whose source gloss has gone is
dropped.  ``retranslate_all`` reuses nothing.  Translation can be given a
time budget: what does not fit is left for the next run, and the file is
written with what there is.

The append-only journal ``bin/translated_glosses.jsonl`` records each
gloss as it is translated, so an interrupted run resumes without
translating anything twice.  It stays on the machine that made it.

The file is kept in the rolling ``translated-glosses`` GitHub release
(``python -m cygnet_build.mtg fetch`` downloads it; the release workflow
and scripts/upload_translations.sh use it).  The merge reads it through
:func:`select_translations`, which keeps only the translations of glosses
still in the build.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cygnet_build import mt_engines
from cygnet_build.format import cyg
from cygnet_build.lmf import collapse_whitespace
from cygnet_build.merge import concept_of, is_english, kept_concepts, shared_concept_ids
from cygnet_build.presynth import read_manifest

# The resource the translations are attributed to.  Its version is the
# date (UTC, YYYY.MM.DD, as the database releases) of the run that last
# changed the translations (version_today()); each gloss's Provenance
# names the MT model that made it.
MT_RESOURCE = 'mtg'
MT_LABEL = 'Cygnet Machine-Translated English Glosses'
MT_URL = 'https://github.com/omwn/cygnet/releases/tag/translated-glosses'
MT_LICENCE = 'CC BY-SA 4.0'
MT_LICENCE_URL = 'https://creativecommons.org/licenses/by-sa/4.0/'
# The MT model.  Change it to have every gloss translated again.
MT_MODEL = 'argos-1'
# Journal records written before they named their model.
_LEGACY_MODEL = 'argos-1'

# The translation file, in the .cyg directory, and the rolling GitHub
# release that holds it (as an asset of the same name).
TRANSLATIONS_NAME = 'translations.cyg.gz'
RELEASE_TAG = 'translated-glosses'
# What Step 4 found, beside the file.
STATUS_NAME = 'translations-status.json'
# The translations the merge reads (select_translations()).
SELECTED_NAME = 'translations-selected.cyg.gz'
# The journal: one JSON record per translated gloss (translated_definition,
# definiendum_id, source_language, source_text, model).
JOURNAL_FILE = Path('bin/translated_glosses.jsonl')

Key = tuple[str, str, str]   # (language, concept, source text)


@dataclass(frozen=True)
class SourceGloss:
    """A gloss that needs translating."""

    concept: str
    language: str
    text: str
    truncated: bool = False
    wordnet: str = ''        # the id of the first wordnet that has it

    @property
    def key(self) -> Key:
        return (self.language, self.concept, self.text)


def _sources(cyg_dir: Path) -> list[Path]:
    """The .cyg files of the wordnets in a .cyg directory: those its
    manifest lists (all of them if it has none), without CILI's and the
    translations'."""
    files = sorted(f for f in cyg_dir.iterdir() if f.is_file() and cyg.is_cyg(f))
    manifest = read_manifest(cyg_dir)
    if manifest is not None:
        files = [f for f in files if f.name in set(manifest)]
    return [f for f in files
            if cyg.read_header(f).id not in ('cili', 'glosstag', MT_RESOURCE)
            and f.name not in ('cili.cyg', 'glosstag.cyg')]


@dataclass
class _Scan:
    """What source_glosses() reads: the glosses to translate, and which of
    the wordnets' concepts have any gloss, and an English one."""

    glosses: list[SourceGloss]
    concepts: set[str]
    glossed: set[str]
    english: set[str]
    wordnet_of: dict[str, str] = field(default_factory=dict)   # its first wordnet

    @property
    def kept(self) -> set[str]:
        """The concepts the merge keeps (merge.kept_concepts()): those with
        a gloss.  A translation is only ever of a glossed concept."""
        return kept_concepts(self.concepts, self.glossed)


def source_glosses(cyg_dir: Path) -> list[SourceGloss]:
    """The glosses of a .cyg directory's wordnets that need translating.

    Args:
        cyg_dir: bin/cyg.

    Returns:
        The glosses, in file order, each (language, concept, text) once.
    """
    return _scan(cyg_dir).glosses


def _scan(cyg_dir: Path) -> _Scan:
    files = _sources(Path(cyg_dir))
    shared = shared_concept_ids(files)
    english: set[str] = set()
    concepts: set[str] = set()
    wordnet_of: dict[str, str] = {}
    glossed: set[str] = set()
    found: list[SourceGloss] = []
    for path in files:
        wordnet = cyg.read_header(path).id
        remap: dict[str, str] = {}
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Concept):
                cid = concept_of(rec, shared)
                concepts.add(cid)
                wordnet_of.setdefault(cid, wordnet)
                if cid != rec.id:
                    remap[rec.id] = cid
            elif isinstance(rec, cyg.Gloss):
                cid = remap.get(rec.definiendum, rec.definiendum)
                if rec.translated_from:
                    continue
                glossed.add(cid)
                if is_english(rec.language):
                    english.add(cid)
                    continue
                text = collapse_whitespace(rec.text)
                if text and not cid.startswith('cili.'):
                    found.append(SourceGloss(cid, rec.language, text, rec.truncated, wordnet))
            elif not isinstance(rec, (cyg.Lexeme, cyg.Sense)):
                break
    # CILI's (and GlossTag's) English glosses of the CILI concepts
    for name in ('cili.cyg', 'glosstag.cyg'):
        path = Path(cyg_dir) / name
        if not path.exists():
            continue
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Gloss):
                if rec.definiendum in concepts:
                    glossed.add(rec.definiendum)
                    if is_english(rec.language):
                        english.add(rec.definiendum)
            elif not isinstance(rec, (cyg.Concept, cyg.Lexeme, cyg.Sense)):
                break
    seen: set[Key] = set()
    glosses = []
    for g in found:
        if g.concept not in english and g.key not in seen:
            seen.add(g.key)
            glosses.append(g)
    return _Scan(glosses, concepts, glossed, english, wordnet_of)


def wordnet_ids(cyg_dir: Path) -> list[str]:
    """The ids of the wordnets of a .cyg directory, in file order."""
    return list(dict.fromkeys(cyg.read_header(f).id for f in _sources(Path(cyg_dir))))


# ------------------------------------------------------------ the file

@dataclass(frozen=True)
class Translation:
    """One translated gloss."""

    text: str
    model: str
    truncated: bool = False


def read_translations(path: Path) -> dict[Key, Translation]:
    """A translation file's translations by source gloss.  A gloss's model
    is its mtg Provenance's version (else argos-1, the only model before
    glosses named theirs)."""
    found: dict[Key, Translation] = {}
    for rec in cyg.iter_records(path):
        if isinstance(rec, cyg.Gloss) and rec.translated_from and rec.source_text is not None:
            model = next((p.version for p in rec.provenance
                          if p.resource == MT_RESOURCE and p.version), _LEGACY_MODEL)
            found[(rec.translated_from, rec.definiendum, rec.source_text)] = Translation(
                rec.text, model, rec.truncated)
    return found


def version_today(now: float | None = None) -> str:
    """The translations' version made now: the date, UTC, as YYYY.MM.DD."""
    return time.strftime('%Y.%m.%d', time.gmtime(now))


def write_translations(path: Path, glosses: Iterable[SourceGloss],
                       translations: Mapping[Key, Translation], version: str | None = None,
                       built_by: str | None = None, citation: str | None = None) -> int:
    """Write the translation file.

    Args:
        path: The file (bin/cyg/translations.cyg.gz).
        glosses: The source glosses; those that have a translation with
            text are written, in this order, each once.
        translations: Translations by source gloss.
        version: The root's version (default: today's, version_today()).
            Each gloss's Provenance names the model that made it.
        built_by: What made the translations.
        citation: What the resource cites (default: the MT engines,
            mt_engines.citation()).

    Returns:
        The number of glosses written.
    """
    if citation is None:
        citation = mt_engines.citation(mt_engines.load_models())
    header = cyg.Header(id=MT_RESOURCE, label=MT_LABEL, version=version or version_today(),
                        language='en', licence=MT_LICENCE, licence_url=MT_LICENCE_URL,
                        url=MT_URL, citation=citation, built_by=built_by)
    n = 0
    seen: set[Key] = set()
    with cyg.CygWriter(path, header) as out:
        for g in glosses:
            done = translations.get(g.key)
            text = collapse_whitespace(done.text) if done else ''
            if not text or g.key in seen:
                continue
            seen.add(g.key)
            out.write(cyg.Gloss(g.concept, 'en', text, translated_from=g.language,
                                truncated=g.truncated,
                                provenance=[cyg.Provenance(MT_RESOURCE, done.model)],
                                source_text=g.text))
            n += 1
    return n


# ---------------------------------------------------------- the journal

def read_journal(path: Path | None) -> dict[Key, Translation]:
    """The journal, by source gloss (the last record of a gloss wins).
    Records without a source text (from before it was recorded) cannot be
    matched to a gloss and are skipped."""
    found: dict[Key, Translation] = {}
    if path is None or not Path(path).exists():
        return found
    with open(path, encoding='utf-8') as f:
        for line in f:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                key = (r['source_language'], r['definiendum_id'], r['source_text'])
            except (ValueError, KeyError, TypeError):
                continue   # a line cut short by an interruption, or an old record
            found[key] = Translation(r.get('translated_definition') or '',
                                     r.get('model', _LEGACY_MODEL))
    return found


def _journal_record(g: SourceGloss, text: str, model: str) -> str:
    return json.dumps({'translated_definition': text, 'definiendum_id': g.concept,
                       'source_language': g.language, 'source_text': g.text,
                       'model': model}, ensure_ascii=False) + '\n'


def set_aside(path: Path, log: Callable[[str], None] = print) -> Path | None:
    """Move a file to <name>.bak (replacing an older one), so a run
    ignores it.  Returns the new path, or None if there was no file."""
    path = Path(path)
    if not path.exists():
        return None
    backup = path.with_name(path.name + '.bak')
    path.replace(backup)
    log(f'  Set aside {path} as {backup.name}')
    return backup


# ------------------------------------------------------------ the update

# A translator: for_language(code) returns a function translating one text
# of that language into English, or None when the model has no translation
# from it; it raises when it cannot tell (a network failure, say), and the
# language is left for a later run.
TranslateOne = Callable[[str], str]


class Translator:
    """What update_translations() needs of a translator (see
    cygnet_build/steps/04_translate.py for the Argos one)."""

    name = 'translator'

    def for_language(self, language: str) -> TranslateOne | None:   # pragma: no cover
        raise NotImplementedError

    def fallback_for(self, language: str) -> TranslateOne | None:
        """A function translating *language* into English for the glosses
        for_language()'s translates as nothing, or None if there is none.
        It may raise, as for_language() does."""
        return None


@dataclass
class Report:
    """What update_translations() did."""

    glosses: int = 0        # source glosses
    written: int = 0        # translations in the file (or that it would have)
    reused: int = 0         # from the file or the journal, with the current model
    translated: int = 0     # newly translated
    pending: int = 0        # left for a later run (no translator, out of time, a failure)
    no_model: int = 0       # in a language the model cannot translate
    failed: int = 0         # of the pending: a model that could not be had, or that failed
                            # (an exception, or nothing but an empty translation)
    fallback: int = 0       # of the translated: by the fallback model (the first was empty)
    outdated: int = 0       # kept, with an older model, until translated again
    dropped: int = 0        # translations in the old file whose source gloss has gone
    out_of_time: bool = False
    changed: bool = False   # the file was written
    wordnets: dict[str, dict[str, int]] = field(default_factory=dict)
    # the languages without a model, and their glosses
    no_model_languages: dict[str, int] = field(default_factory=dict)
    # the concepts the merge keeps without an English gloss once the
    # translations are merged, by reason (english_gaps())
    without_english: dict[str, int] = field(default_factory=dict)
    concepts: int = 0       # the wordnets' concepts the merge keeps (those with a gloss)
    # the wordnets' concepts the merge leaves out, having no gloss in any
    # language, by (first) wordnet (left_out())
    left_out: dict[str, int] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        """Whether every source gloss has a current translation (or no model)."""
        return self.pending == 0


def update_translations(cyg_dir: Path, path: Path | None = None,
                        translator: Translator | None = None, model: str = MT_MODEL,
                        journal: Path | None = None, only: Iterable[str] | None = None,
                        retranslate_all: bool = False, budget: float | None = None,
                        log: Callable[[str], None] = print,
                        clock: Callable[[], float] = time.monotonic,
                        models: Mapping[str, str] | None = None,
                        fallbacks: Mapping[str, str] | None = None) -> Report:
    """Bring the translation file up to date with a .cyg directory's glosses.

    Without a *translator* nothing is written: the file is only compared
    with the source glosses, and the merge uses what still matches.  With
    one, each source gloss's translation is reused if the file or the
    journal has it with *model*, and otherwise translated; the file is then
    written with the translations of the source glosses (those of glosses
    that have gone are dropped), unless nothing changed.

    Args:
        cyg_dir: bin/cyg.
        path: The file (default cyg_dir/translations.cyg.gz).
        translator: The translator, or None.
        model: The MT model (Argos'), and the file's version.
        journal: The journal (read, and appended to as glosses are
            translated), or None.
        only: Wordnet ids whose glosses to translate (default all); the
            translations of the others are kept as they are.
        retranslate_all: Reuse nothing: the file and the journal are set
            aside (as <name>.bak) and every gloss is translated afresh.  An
            interrupted run is resumed by running again without it.  Needs
            a translator.
        budget: Seconds to spend translating (None: no limit).  When they
            are up, the rest is left for the next run.
        log: Where progress goes.
        clock: The time in seconds (replaced in tests).
        models: The model of each language another engine translates
            (default: the OPUS-MT models of mt_models.toml); a gloss is
            current when its translation is by its language's model (or
            its fallback model) and is not empty.
        fallbacks: The fallback model of each language that has one, tried
            for a gloss its model translates as nothing (default: the
            mt_models.toml models marked fallback).

    Returns:
        The report.

    Raises:
        ValueError: If *retranslate_all* is given with *only*.
    """
    if retranslate_all and only is not None:
        raise ValueError('retranslate_all translates every gloss: it cannot be limited '
                         'to some wordnets')
    cyg_dir = Path(cyg_dir)
    path = Path(path or cyg_dir / TRANSLATIONS_NAME)
    start = clock()
    deadline = start + budget if budget else None
    if models is None or fallbacks is None:
        listed = mt_engines.load_models()
        models = mt_engines.model_names(listed) if models is None else models
        fallbacks = mt_engines.fallback_names(listed) if fallbacks is None else fallbacks

    def model_of(language: str) -> str:
        return models.get(language, model)

    def current(language: str, t: Translation) -> bool:
        return bool(collapse_whitespace(t.text)) and t.model in (
            model_of(language), fallbacks.get(language))

    scan = _scan(cyg_dir)
    glosses = scan.glosses
    report = Report(glosses=len(glosses))
    if retranslate_all and translator is not None:
        log('  Retranslating every gloss: the old file and journal are not used')
        set_aside(path, log)
        if journal is not None:
            set_aside(Path(journal), log)
    old = read_translations(path) if path.exists() else {}
    known = dict(old)
    if translator is not None:
        known.update(read_journal(journal))
    wanted = set(only) if only is not None else None

    done: dict[Key, Translation] = {}
    todo: dict[str, list[SourceGloss]] = {}
    for g in glosses:
        t = known.get(g.key)
        if t is not None and current(g.language, t):
            done[g.key] = Translation(collapse_whitespace(t.text), t.model, g.truncated)
            report.reused += 1
        elif translator is not None and (wanted is None or g.wordnet in wanted):
            todo.setdefault(g.language, []).append(g)
        else:
            report.pending += 1
    keys = {g.key for g in glosses}
    report.dropped = sum(1 for k in old if k not in keys)

    if translator is not None:
        _translate(todo, translator, model_of, fallbacks, journal, deadline, clock, done,
                   report, log)
        # A gloss not translated again keeps its translation by an older
        # model until it is.
        for g in glosses:
            t = known.get(g.key)
            if g.key not in done and t is not None and collapse_whitespace(t.text):
                done[g.key] = Translation(collapse_whitespace(t.text), t.model, g.truncated)
                report.outdated += 1
        report.written = sum(1 for g in glosses if g.key in done and done[g.key].text)
        if _differs(path, old, done):
            write_translations(path, glosses, done, built_by=translator.name)
            report.changed = True
    else:
        report.written = sum(1 for g in glosses if old.get(g.key) and old[g.key].text)
    current = done if translator is not None else old
    _per_wordnet(cyg_dir, glosses, current, report)
    report.concepts = len(scan.kept)
    report.left_out = left_out(scan)
    report.without_english = english_gaps(scan, current, report.no_model_languages)
    return report


def left_out(scan: _Scan) -> dict[str, int]:
    """The wordnets' concepts the merge leaves out because they have no
    gloss in any language (merge.kept_concepts()), by the first wordnet
    that has each, most first."""
    counts: dict[str, int] = {}
    for cid in scan.concepts - scan.kept:
        wordnet = scan.wordnet_of.get(cid, '')
        counts[wordnet] = counts.get(wordnet, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def english_gaps(scan: _Scan, translations: Mapping[Key, Translation],
                 no_model: Iterable[str] = ()) -> dict[str, int]:
    """The concepts the merge keeps (those with a gloss: left_out()
    counts the others) that have no English gloss, from a source or a
    translation, by reason.

    Returns:
        Counts under 'no_model' (its glosses are in languages no engine
        translates), 'cili' (a CILI concept with neither an English gloss
        nor CILI's: not translated by design) and 'not_translated' (a
        translation failed, ran out of time or was not tried, or is
        empty); only the reasons that occur.
    """
    translated = {g.concept for g in scan.glosses
                  if (t := translations.get(g.key)) is not None and t.text}
    languages: dict[str, set[str]] = {}
    for g in scan.glosses:
        languages.setdefault(g.concept, set()).add(g.language)
    no_model = set(no_model)
    gaps: dict[str, int] = {}
    for cid in scan.kept - scan.english - translated:
        if cid.startswith('cili.'):
            reason = 'cili'
        elif languages.get(cid) and languages[cid] <= no_model:
            reason = 'no_model'
        else:
            reason = 'not_translated'
        gaps[reason] = gaps.get(reason, 0) + 1
    return dict(sorted(gaps.items()))


def _translate(todo: dict[str, list[SourceGloss]], translator: Translator,
               model_of: Callable[[str], str], fallbacks: Mapping[str, str],
               journal: Path | None, deadline: float | None, clock: Callable[[], float],
               done: dict[Key, Translation], report: Report,
               log: Callable[[str], None]) -> None:
    """Translate the glosses of *todo*, language by language, until done or
    out of time, journalling each.  A gloss translated as nothing is given
    to the language's fallback model, if it has one; if that gives nothing
    too (or there is none), the gloss has failed and is left for a later
    run."""
    if not todo:
        return
    log(f'  {sum(map(len, todo.values())):,} gloss(es) to translate')
    out = None
    if journal is not None:
        Path(journal).parent.mkdir(parents=True, exist_ok=True)
        out = open(journal, 'a', encoding='utf-8')
    try:
        for language, glosses in sorted(todo.items()):
            if deadline is not None and clock() >= deadline:
                report.out_of_time = True
            if report.out_of_time:
                report.pending += len(glosses)
                continue
            try:
                translate = translator.for_language(language)
            except Exception as exc:   # a model that could not be had this time
                log(f'  Warning: no translator for {language} ({exc}); '
                    f'{len(glosses):,} gloss(es) left for a later run')
                report.pending += len(glosses)
                report.failed += len(glosses)
                continue
            if translate is None:
                log(f'  No {language} -> en model: {len(glosses):,} gloss(es) left untranslated')
                report.no_model += len(glosses)
                report.no_model_languages[language] = len(glosses)
                continue
            model = model_of(language)
            log(f'  Translating {len(glosses):,} {language} gloss(es) with {model}')
            fallback = _Fallback(translator, language, fallbacks.get(language), log)
            for i, g in enumerate(glosses):
                if deadline is not None and clock() >= deadline:
                    report.out_of_time = True
                    report.pending += len(glosses) - i
                    break
                try:
                    text, used = collapse_whitespace(translate(g.text)), model
                    if not text:
                        text, used = fallback.translate(g.text), fallback.model or model
                except Exception as exc:   # one language failing must not stop the rest
                    log(f'  Warning: translating {language} failed ({exc}); '
                        f'{len(glosses) - i:,} gloss(es) left for a later run')
                    report.pending += len(glosses) - i
                    report.failed += len(glosses) - i
                    break
                if not text:
                    log(f'  Warning: no translation of {language} gloss {g.text!r} '
                        f'({g.concept}); left for a later run')
                    report.pending += 1
                    report.failed += 1
                    continue
                done[g.key] = Translation(text, used, g.truncated)
                report.translated += 1
                if used != model:
                    report.fallback += 1
                    log(f'    {g.text!r} ({g.concept}): {model} gave nothing; '
                        f'{used} gave {text!r}')
                if out is not None:
                    out.write(_journal_record(g, text, used))
                    out.flush()
                if (i + 1) % 1000 == 0:
                    log(f'    {i + 1:,}/{len(glosses):,}')
    finally:
        if out is not None:
            out.close()
    if report.out_of_time:
        log(f'  Time budget used up: {report.pending:,} gloss(es) left for the next run')


class _Fallback:
    """The fallback model of one language, loaded when first needed."""

    def __init__(self, translator: Translator, language: str, model: str | None,
                 log: Callable[[str], None]) -> None:
        self.translator, self.language, self.model, self.log = translator, language, model, log
        self._translate: TranslateOne | None = None
        self._tried = False

    def translate(self, text: str) -> str:
        """The fallback's translation of *text*: '' if there is no fallback,
        or it cannot be had (it is not tried again this run), or it fails
        (the gloss is then left for a later run, like one it translates as
        nothing)."""
        if self.model is None:
            return ''
        if not self._tried:
            self._tried = True
            try:
                self._translate = self.translator.fallback_for(self.language)
            except Exception as exc:   # a model that could not be had this time
                self.log(f'  Warning: no {self.language} fallback model {self.model} ({exc})')
            else:
                if self._translate is None:
                    self.log(f'  Note: the {self.language} fallback model {self.model} '
                             'is not available')
        if self._translate is None:
            return ''
        try:
            return collapse_whitespace(self._translate(text))
        except Exception as exc:
            self.log(f'  Warning: the {self.language} fallback model {self.model} '
                     f'failed ({exc})')
            return ''


def _differs(path: Path, old: Mapping[Key, Translation], done: Mapping[Key, Translation]) -> bool:
    """Whether the file needs writing: it is missing (and there is
    something to write), its root is not as write_translations() writes it
    now (label, licence), or its translations are not those of *done*."""
    now = {k: t for k, t in done.items() if t.text}
    if not path.exists():
        return bool(now)
    header = cyg.read_header(path)
    return header.label != MT_LABEL or header.licence != MT_LICENCE or now != old


def _per_wordnet(cyg_dir: Path, glosses: list[SourceGloss],
                 translations: Mapping[Key, Translation], report: Report) -> None:
    for wid in wordnet_ids(cyg_dir):
        report.wordnets[wid] = {'glosses': 0, 'translated': 0}
    for g in glosses:
        counts = report.wordnets.setdefault(g.wordnet, {'glosses': 0, 'translated': 0})
        counts['glosses'] += 1
        t = translations.get(g.key)
        if t is not None and t.text:
            counts['translated'] += 1


def write_status(path: Path, report: Report, model: str = MT_MODEL) -> None:
    """Record what update_translations() found (translations-status.json)."""
    status = {'model': model, 'complete': report.complete,
              'out_of_time': report.out_of_time,
              **{k: getattr(report, k) for k in (
                  'glosses', 'written', 'reused', 'translated', 'pending', 'no_model',
                  'failed', 'fallback', 'outdated', 'dropped', 'concepts')},
              'no_model_languages': report.no_model_languages,
              'without_english': report.without_english,
              'left_out': report.left_out,
              'wordnets': report.wordnets}
    Path(path).write_text(json.dumps(status, indent=1, ensure_ascii=False) + '\n',
                          encoding='utf-8')


# ------------------------------------------------------------- the merge

def select_translations(cyg_dir: Path, dest: Path,
                        log: Callable[[str], None] = print) -> list[Path]:
    """The translations to merge: those of the translation file whose
    source gloss is a source gloss of this build (same language, concept and
    text), written to *dest*.  The translations of wordnets not in the
    build, and of glosses that have changed or gone, are left out.

    Args:
        cyg_dir: bin/cyg (its translations.cyg.gz, and the build's wordnets).
        dest: Where to write the selection.

    Returns:
        [dest], or [] if there is no translation file or nothing in it to use.
    """
    path = Path(cyg_dir) / TRANSLATIONS_NAME
    if not path.exists():
        return []
    header = cyg.read_header(path)
    translations = read_translations(path)
    glosses = source_glosses(cyg_dir)
    used = {g.key: translations[g.key] for g in glosses if g.key in translations}
    log(f'  Translations: {len(used):,} of {len(translations):,} in {path.name} are of '
        f'glosses in this build ({len(glosses):,} glosses need one)')
    if not used:
        return []
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    write_translations(Path(dest), glosses, used, header.version, header.built_by,
                       header.citation)
    return [Path(dest)]


# ------------------------------------------------------------ the release

def fetch_release(dest: Path, tag: str = RELEASE_TAG,
                  run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> Path | None:
    """Download the translation file of the rolling release to *dest*,
    replacing the one there.  If the release or its file cannot be had
    (none published yet, no network, no ``gh``), *dest* is left as it is.

    Args:
        dest: bin/cyg/translations.cyg.gz.
        tag: The release.
        run: subprocess.run (replaced in tests).

    Returns:
        *dest* if it was downloaded, else None.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    kept = 'keeping the local one' if dest.exists() else 'none here yet'
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        try:
            result = run(['gh', 'release', 'download', tag, '--pattern', TRANSLATIONS_NAME,
                          '--dir', tmp, '--clobber'], capture_output=True, text=True)
        except OSError as exc:
            print(f'  Could not run gh ({exc}); {kept}')
            return None
        fetched = Path(tmp) / TRANSLATIONS_NAME
        if result.returncode != 0 or not fetched.exists():
            message = (result.stderr or result.stdout or '').strip()
            print(f'  No {TRANSLATIONS_NAME} fetched from the {tag} release ({message}); {kept}')
            return None
        shutil.move(str(fetched), dest)
    print(f'  Fetched {dest.name} from the {tag} release')
    return dest


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description='The translation file of the build.')
    sub = parser.add_subparsers(dest='command', required=True)
    fetch = sub.add_parser('fetch', help=f'download {TRANSLATIONS_NAME} from the '
                                         f'{RELEASE_TAG} release')
    fetch.add_argument('dest', type=Path, nargs='?', default=Path('bin/cyg') / TRANSLATIONS_NAME)
    fetch.add_argument('--tag', default=RELEASE_TAG)
    args = parser.parse_args(argv)
    if args.command == 'fetch':
        fetch_release(args.dest, args.tag)


if __name__ == '__main__':
    sys.exit(main())

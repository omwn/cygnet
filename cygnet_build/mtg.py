"""The machine-translated glosses (Step 4): one translation ``.cyg`` file
per source wordnet.

A wordnet whose concepts lack an English gloss gets
``translations/<wordnet id>.cyg.gz`` (in bin/cyg): English glosses with
``translated_from`` (the source gloss's language), ``source_text`` (the
text translated) and ``truncated`` carried over from the source gloss.
The merge reads these files like any other .cyg file; their resource is
``mtg``.

Which glosses need translating (the wordnet's **inventory**): its
non-English glosses, not themselves translations, of concepts that are not
CILI's and that no source glosses in English.  A concept is named as the
merge names it (:func:`cygnet_build.merge.concept_of`): the source's own id,
or the shared concept of a multi-lexicon release, so a rebuild never
renames it.

The file's root records, in ``inventory``, the hash of the source glosses
it covers (:func:`inventory_hash`), and in ``version`` the MT model
(:data:`MT_MODEL`).  A file is **current** when both match the wordnet's
inventory now; it is then used as it is.  Otherwise it is stale and, with
a translator, rebuilt: translations of unchanged glosses are reused (from
the old file, or the per-gloss cache bin/translated_glosses.jsonl) and only
the rest is translated.  Without a translator a stale file is only pruned of
translations whose source gloss has gone or changed, and reported.

The files are kept in the rolling ``translated-glosses`` GitHub release
(``python -m cygnet_build.mtg fetch`` downloads them; the release workflow
and scripts/upload_translations.sh use it).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from cygnet_build.format import cyg
from cygnet_build.lmf import collapse_whitespace
from cygnet_build.merge import concept_of, is_english, shared_concept_ids
from cygnet_build.presynth import read_manifest

# The resource the translations are attributed to.
MT_RESOURCE = 'mtg'
MT_LABEL = 'Machine-translated glosses'
# The MT model.  Change it to have every wordnet translated again.
MT_MODEL = 'argos-1'
# Per-gloss cache records written before they named their model.
_LEGACY_MODEL = 'argos-1'

# Where the translation files go, under the .cyg directory, and their suffix.
TRANSLATIONS_DIR = 'translations'
TRANSLATION_SUFFIX = '.cyg.gz'
# The rolling GitHub release that holds them.
RELEASE_TAG = 'translated-glosses'
RELEASE_PATTERN = '*' + TRANSLATION_SUFFIX
# What Step 4 found, beside the files.
STATUS_NAME = 'status.json'
# The per-gloss cache: one JSON record per line (translated_definition,
# definiendum_id, source_language, source_text, model).
CACHE_FILE = Path('bin/translated_glosses.jsonl')

Key = tuple[str, str, str]   # (language, concept, text)


@dataclass(frozen=True)
class SourceGloss:
    """A gloss that needs translating."""

    concept: str
    language: str
    text: str
    truncated: bool = False

    @property
    def key(self) -> Key:
        return (self.language, self.concept, self.text)


@dataclass
class Inventory:
    """The glosses of one wordnet that need translating."""

    wordnet: str                     # the source .cyg file's id
    label: str
    glosses: list[SourceGloss] = field(default_factory=list)

    @property
    def hash(self) -> str:
        return inventory_hash(self.glosses)


def inventory_hash(glosses: Iterable[SourceGloss]) -> str:
    """The hash of a set of source glosses: the first 16 hex digits of the
    SHA-256 of their sorted, distinct (language, concept, text, truncated)
    lines.  Order and repeats make no difference.

    Args:
        glosses: The glosses.

    Returns:
        The hash.
    """
    lines = sorted({f'{g.language}\t{g.concept}\t{g.text}\t{int(g.truncated)}'
                    for g in glosses})
    return hashlib.sha256('\n'.join(lines).encode('utf-8')).hexdigest()[:16]


def _sources(cyg_dir: Path) -> list[Path]:
    """The .cyg files of the wordnets in a .cyg directory: those its
    manifest lists (all of them if it has none), without CILI's and any
    translations'."""
    files = sorted(f for f in cyg_dir.iterdir() if f.is_file() and cyg.is_cyg(f))
    manifest = read_manifest(cyg_dir)
    if manifest is not None:
        files = [f for f in files if f.name in set(manifest)]
    return [f for f in files
            if cyg.read_header(f).id not in ('cili', MT_RESOURCE) and f.name != 'cili.cyg']


def inventories(cyg_dir: Path) -> dict[str, Inventory]:
    """The glosses each wordnet of a .cyg directory needs translated.

    Args:
        cyg_dir: bin/cyg.

    Returns:
        wordnet id -> its inventory, for every wordnet of the build (an
        inventory may be empty), in file order.
    """
    files = _sources(cyg_dir)
    shared = shared_concept_ids(files)
    english: set[str] = set()
    found: dict[str, Inventory] = {}
    for path in files:
        header = cyg.read_header(path)
        inventory = found.setdefault(header.id, Inventory(header.id, header.label))
        remap: dict[str, str] = {}
        for rec in cyg.iter_records(path):
            if isinstance(rec, cyg.Concept):
                cid = concept_of(rec, shared)
                if cid != rec.id:
                    remap[rec.id] = cid
            elif isinstance(rec, cyg.Gloss):
                cid = remap.get(rec.definiendum, rec.definiendum)
                if rec.translated_from:
                    continue
                if is_english(rec.language):
                    english.add(cid)
                    continue
                text = collapse_whitespace(rec.text)
                if text and not cid.startswith('cili.'):
                    inventory.glosses.append(SourceGloss(cid, rec.language, text, rec.truncated))
            elif not isinstance(rec, (cyg.Lexeme, cyg.Sense)):
                break
    for inventory in found.values():
        seen: set[Key] = set()
        glosses = []
        for g in inventory.glosses:
            if g.concept not in english and g.key not in seen:
                seen.add(g.key)
                glosses.append(g)
        inventory.glosses = glosses
    return found


def translation_path(translations_dir: Path, wordnet: str) -> Path:
    """The translation file of a wordnet."""
    return Path(translations_dir) / f'{wordnet}{TRANSLATION_SUFFIX}'


@dataclass
class Translation:
    """One translated gloss."""

    text: str
    truncated: bool
    model: str


def read_translations(path: Path) -> tuple[cyg.Header, dict[Key, Translation]]:
    """A translation file's header and its translations by source gloss."""
    header = cyg.read_header(path)
    found: dict[Key, Translation] = {}
    for rec in cyg.iter_records(path):
        if isinstance(rec, cyg.Gloss) and rec.translated_from and rec.source_text is not None:
            found[(rec.translated_from, rec.definiendum, rec.source_text)] = Translation(
                rec.text, rec.truncated, header.version)
    return header, found


def is_current(path: Path, inventory: Inventory, model: str = MT_MODEL) -> bool:
    """Whether a wordnet's translation file covers its inventory now, with
    *model*."""
    if not path.exists():
        return False
    header = cyg.read_header(path)
    return header.inventory == inventory.hash and header.version == model


def write_translations(path: Path, inventory: Inventory, translations: dict[Key, Translation],
                       covered: Iterable[SourceGloss], model: str = MT_MODEL,
                       built_by: str | None = None) -> int:
    """Write a wordnet's translation file.

    Args:
        path: The file (translations/<wordnet>.cyg.gz).
        inventory: The wordnet's inventory; its glosses that have a
            translation are written, in inventory order.
        translations: Translations by source gloss.
        covered: The source glosses the file covers: those translated, and
            those the model could not translate.  Their hash goes in the
            root's ``inventory``.
        model: The MT model, written as the version.
        built_by: What made the translations.

    Returns:
        The number of glosses written.
    """
    header = cyg.Header(id=MT_RESOURCE, label=MT_LABEL, version=model, language='en',
                        built_by=built_by, translates=inventory.wordnet,
                        inventory=inventory_hash(covered))
    provenance = [cyg.Provenance(MT_RESOURCE, model)]
    n = 0
    with cyg.CygWriter(path, header) as out:
        for g in inventory.glosses:
            done = translations.get(g.key)
            text = collapse_whitespace(done.text) if done else ''
            if not text:
                continue
            out.write(cyg.Gloss(g.concept, 'en', text, translated_from=g.language,
                                truncated=g.truncated, provenance=provenance,
                                source_text=g.text))
            n += 1
    return n


# ---------------------------------------------------------------- the cache

def read_cache(path: Path | None) -> dict[Key, Translation]:
    """The per-gloss cache, by source gloss (the last record of a gloss wins)."""
    found: dict[Key, Translation] = {}
    if path is None or not Path(path).exists():
        return found
    with open(path, encoding='utf-8') as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            found[(r['source_language'], r['definiendum_id'], r['source_text'])] = Translation(
                r.get('translated_definition') or '', False, r.get('model', _LEGACY_MODEL))
    return found


def _cache_record(g: SourceGloss, text: str, model: str) -> str:
    return json.dumps({'translated_definition': text, 'definiendum_id': g.concept,
                       'source_language': g.language, 'source_text': g.text,
                       'model': model}, ensure_ascii=False) + '\n'


# ------------------------------------------------------------ the update

# A translator: for_language(code) returns a function translating one text
# of that language into English, or None when the model has no translation
# from it (the glosses then count as covered); it raises when it cannot
# tell (a network failure, say), and the language is left for a later run.
TranslateOne = Callable[[str], str]


class Translator:
    """What update_translations() needs of a translator (see
    cygnet_build/steps/04_translate.py for the Argos one)."""

    name = 'translator'

    def for_language(self, language: str) -> TranslateOne | None:   # pragma: no cover
        raise NotImplementedError


@dataclass
class Outcome:
    """What update_translations() did with one wordnet."""

    wordnet: str
    status: str            # current | rebuilt | stale | pruned | missing | removed
    glosses: int = 0       # in the inventory
    written: int = 0       # translations in the file
    translated: int = 0    # newly translated
    reused: int = 0        # from the old file or the cache
    untranslated: int = 0  # glosses the file does not cover
    path: str | None = None

    @property
    def needs_translation(self) -> bool:
        return self.status in ('stale', 'pruned', 'missing')


def update_translations(cyg_dir: Path, translations_dir: Path | None = None,
                        translator: Translator | None = None, model: str = MT_MODEL,
                        cache: Path | None = None, only: Iterable[str] | None = None,
                        log: Callable[[str], None] = print) -> list[Outcome]:
    """Bring the translation files of a .cyg directory's wordnets up to date.

    A current file is left as it is.  A stale or missing one is rebuilt if
    there is a *translator*: translations made with *model* are reused from
    the old file and the cache, and the rest translated.  Without one, a
    stale file is pruned of translations whose source gloss has gone or
    changed (a file left with none is removed), and reported.  The file of a
    wordnet with nothing to translate is removed.

    Args:
        cyg_dir: bin/cyg.
        translations_dir: Where the files are (default cyg_dir/translations).
        translator: The translator, or None.
        model: The MT model.
        cache: The per-gloss cache (read, and appended to as glosses are
            translated), or None.
        only: Wordnet ids to update (default all).
        log: Where progress goes.

    Returns:
        One Outcome per wordnet.
    """
    translations_dir = Path(translations_dir or Path(cyg_dir) / TRANSLATIONS_DIR)
    translations_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(only) if only is not None else None
    cached = read_cache(cache) if translator is not None else {}
    outcomes = []
    for wordnet, inventory in inventories(Path(cyg_dir)).items():
        if wanted is not None and wordnet not in wanted:
            continue
        path = translation_path(translations_dir, wordnet)
        outcome = Outcome(wordnet, 'current', len(inventory.glosses), path=str(path))
        if not inventory.glosses:
            if path.exists():
                path.unlink()
                outcome.status = 'removed'
                outcomes.append(outcome)
            continue
        if is_current(path, inventory, model):
            outcome.written = sum(1 for r in cyg.iter_records(path) if isinstance(r, cyg.Gloss))
            outcomes.append(outcome)
            continue
        old_header, old = read_translations(path) if path.exists() else (None, {})
        if translator is None:
            _prune(path, inventory, old_header, old, outcome)
        else:
            _rebuild(path, inventory, old, cached, translator, model, cache, outcome, log)
        outcomes.append(outcome)
    return outcomes


def _prune(path: Path, inventory: Inventory, old_header: cyg.Header | None,
           old: dict[Key, Translation], outcome: Outcome) -> None:
    """Without a translator: keep the old file's translations of glosses
    still in the inventory."""
    keys = {g.key for g in inventory.glosses}
    kept = {k: t for k, t in old.items() if k in keys}
    outcome.written = outcome.reused = len(kept)
    outcome.untranslated = len(inventory.glosses) - len(kept)
    if old_header is None:
        outcome.status = 'missing'
        return
    outcome.status = 'stale'
    if len(kept) == len(old):
        return
    if not kept:
        path.unlink()
        outcome.status = 'missing'
        return
    covered = [g for g in inventory.glosses if g.key in kept]
    write_translations(path, inventory, kept, covered, old_header.version, old_header.built_by)
    outcome.status = 'pruned'


def _rebuild(path: Path, inventory: Inventory, old: dict[Key, Translation],
             cached: dict[Key, Translation], translator: Translator, model: str,
             cache: Path | None, outcome: Outcome, log: Callable[[str], None]) -> None:
    """With a translator: reuse what was translated with *model*, translate
    the rest, and write the file."""
    done: dict[Key, Translation] = {}
    covered: list[SourceGloss] = []
    todo: dict[str, list[SourceGloss]] = {}
    for g in inventory.glosses:
        known = next((t for t in (old.get(g.key), cached.get(g.key))
                      if t is not None and t.model == model), None)
        if known is not None:
            done[g.key] = known
            covered.append(g)
            outcome.reused += 1
        else:
            todo.setdefault(g.language, []).append(g)
    if todo:
        log(f'  {inventory.wordnet}: {sum(map(len, todo.values())):,} gloss(es) to translate')
    out = open(cache, 'a', encoding='utf-8') if cache is not None else None
    try:
        for language, glosses in sorted(todo.items()):
            try:
                translate = translator.for_language(language)
            except Exception as exc:   # a model that could not be had this time
                log(f'  Warning: no translator for {language} ({exc}); '
                    f'{len(glosses):,} gloss(es) left for a later run')
                continue
            if translate is None:
                log(f'  No {language} -> en model: {len(glosses):,} gloss(es) left untranslated')
                covered.extend(glosses)
                continue
            log(f'  Translating {len(glosses):,} {language} gloss(es)')
            try:
                for i, g in enumerate(glosses, 1):
                    text = collapse_whitespace(translate(g.text))
                    done[g.key] = Translation(text, g.truncated, model)
                    covered.append(g)
                    outcome.translated += 1
                    if out is not None:
                        out.write(_cache_record(g, text, model))
                    if i % 1000 == 0:
                        log(f'    {i:,}/{len(glosses):,}')
            except Exception as exc:   # one language failing must not stop the rest
                log(f'  Warning: translating {language} failed ({exc}); '
                    f'the rest is left for a later run')
    finally:
        if out is not None:
            out.close()
    outcome.written = write_translations(path, inventory, done, covered, model, translator.name)
    outcome.untranslated = len(inventory.glosses) - outcome.written
    outcome.status = 'rebuilt' if len(covered) == len(inventory.glosses) else 'stale'


def write_status(path: Path, outcomes: list[Outcome]) -> None:
    """Record what update_translations() found (translations/status.json)."""
    path.write_text(json.dumps({o.wordnet: {
        'status': o.status, 'glosses': o.glosses, 'written': o.written,
        'translated': o.translated, 'reused': o.reused, 'untranslated': o.untranslated,
    } for o in outcomes}, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')


def select_translations(translations_dir: Path, wordnets: Iterable[str] | None) -> list[Path]:
    """The translation files to merge: those of *wordnets* (all if None)."""
    translations_dir = Path(translations_dir)
    if not translations_dir.is_dir():
        return []
    wanted = set(wordnets) if wordnets is not None else None
    files = []
    for path in sorted(translations_dir.iterdir()):
        if not path.is_file() or not cyg.is_cyg(path):
            continue
        header = cyg.read_header(path)
        if header.id == MT_RESOURCE and (wanted is None or header.translates in wanted):
            files.append(path)
    return files


# ------------------------------------------------------------ the release

def fetch_release(dest: Path, tag: str = RELEASE_TAG,
                  run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[Path]:
    """Download the translation files of the rolling release into *dest*,
    replacing the ones there.  If the release or its files cannot be had
    (none published yet, no network, no ``gh``), *dest* is left as it is.

    Args:
        dest: bin/cyg/translations.
        tag: The release.
        run: subprocess.run (replaced in tests).

    Returns:
        The files downloaded (empty if none).
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        try:
            result = run(['gh', 'release', 'download', tag, '--pattern', RELEASE_PATTERN,
                          '--dir', tmp, '--clobber'], capture_output=True, text=True)
        except OSError as exc:
            print(f'  Could not run gh ({exc}); keeping {len(list(dest.glob(RELEASE_PATTERN)))} '
                  f'local translation file(s)')
            return []
        if result.returncode != 0:
            message = (result.stderr or result.stdout or '').strip()
            print(f'  No translation files fetched from the {tag} release ({message})')
            return []
        fetched = sorted(Path(tmp).glob(RELEASE_PATTERN))
        for old in dest.glob(RELEASE_PATTERN):
            old.unlink()
        moved = []
        for f in fetched:
            target = dest / f.name
            shutil.move(str(f), target)
            moved.append(target)
    print(f'  Fetched {len(moved)} translation file(s) from the {tag} release')
    return moved


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description='The translation files of the build.')
    sub = parser.add_subparsers(dest='command', required=True)
    fetch = sub.add_parser('fetch', help='download the files of the translated-glosses release')
    fetch.add_argument('dest', type=Path, nargs='?', default=Path('bin/cyg') / TRANSLATIONS_DIR)
    fetch.add_argument('--tag', default=RELEASE_TAG)
    args = parser.parse_args(argv)
    if args.command == 'fetch':
        fetch_release(args.dest, args.tag)


if __name__ == '__main__':
    sys.exit(main())

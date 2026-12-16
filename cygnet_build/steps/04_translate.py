#!/usr/bin/env python3
"""
Step 4: the machine-translated glosses, one translation .cyg file for the
whole build (cygnet_build.mtg): bin/cyg/translations.cyg.gz.

Every build runs this step.  Without --translate it only compares the file
with the wordnets' glosses and reports how many lack a current
translation; the file is left as it is (the merge uses the translations
whose source gloss is unchanged).  With --translate (build.sh
--with-translate, which needs argostranslate, the "translate" extra) each
gloss without a translation of its exact text by the current model is
translated, the translations of glosses that have gone are dropped, and
the file is written if anything changed.  The journal
(bin/translated_glosses.jsonl) records each translation as it is made, so
an interrupted run resumes where it stopped.

--retranslate-all reuses nothing: the file and the journal are set aside
(<name>.bak) and every gloss is translated again.  --time-budget stops
translating after so many minutes and writes what there is; the rest is
left for the next run.  --require-current makes a gloss still without a
current translation at the end an error.
"""

import argparse
import sys
import time
from pathlib import Path

from cygnet_build.mtg import (
    JOURNAL_FILE,
    MT_MODEL,
    STATUS_NAME,
    TRANSLATIONS_NAME,
    Translator,
    update_translations,
    write_status,
)

RETRY_ATTEMPTS = 3
RETRY_BASE_DELAY = 5  # seconds; doubles each retry


def _retry_network_call(fn, description):
    """Run fn(), retrying on failure with exponential backoff.

    A transient network blip must not abort a multi-hour translation run.
    """
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            return fn()
        except Exception as e:
            if attempt == RETRY_ATTEMPTS:
                raise
            delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
            print(f"  Warning: {description} failed ({e}); "
                  f"retrying in {delay}s (attempt {attempt}/{RETRY_ATTEMPTS})")
            time.sleep(delay)


class ArgosTranslator(Translator):
    """Argos Translate (offline models, one per language pair)."""

    def __init__(self, argos_package, argos_translate, version: str = '') -> None:
        self.package = argos_package
        self.translate = argos_translate
        self.name = f'cygnet-mt argostranslate {version}'.strip()
        self._index_updated = False

    def _codes(self, language: str) -> list[str]:
        """Argos codes to try for a Cygnet language code: itself, then its
        base language (zh-Hant -> zh)."""
        base = language.split('-')[0]
        return [language] if base == language else [language, base]

    def for_language(self, language: str):
        """A function translating *language* into English, or None if Argos
        has no model for it.  Raises if the package index or the model
        cannot be downloaded."""
        if not self._index_updated:
            _retry_network_call(self.package.update_package_index, 'updating package index')
            self._index_updated = True
        available = self.package.get_available_packages()
        pkg = next((p for code in self._codes(language) for p in available
                    if p.from_code == code and p.to_code == 'en'), None)
        if pkg is None:
            return None
        path = _retry_network_call(pkg.download, f'downloading the {language} model')
        self.package.install_from_path(path)
        installed = self.translate.get_installed_languages()
        source = next((t for t in installed if t.code == pkg.from_code), None)
        english = next((t for t in installed if t.code == 'en'), None)
        if source is None or english is None:
            raise RuntimeError(f'the {pkg.from_code} -> en model did not install')
        return source.get_translation(english).translate


def load_translator() -> Translator | None:
    """The Argos translator, or None if argostranslate is not installed."""
    try:
        import argostranslate.package
        import argostranslate.translate
    except ImportError:
        return None
    from importlib.metadata import PackageNotFoundError, version
    try:
        v = version('argostranslate')
    except PackageNotFoundError:
        v = ''
    return ArgosTranslator(argostranslate.package, argostranslate.translate, v)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description='The translation .cyg file of the build.')
    parser.add_argument('--cyg-dir', type=Path, default=Path('bin/cyg'),
                        help='the .cyg files of the build (bin/cyg)')
    parser.add_argument('--translations', type=Path, default=None,
                        help=f'the translation file (default <cyg-dir>/{TRANSLATIONS_NAME})')
    parser.add_argument('--translate', action='store_true',
                        help='translate the glosses without a current translation '
                             '(needs argostranslate)')
    parser.add_argument('--retranslate-all', action='store_true',
                        help='ignore the file and the journal and translate every gloss '
                             'again (implies --translate)')
    parser.add_argument('--time-budget', type=float, default=None, metavar='MINUTES',
                        help='stop translating after this many minutes and keep what is '
                             'done; the rest is left for the next run (default: no limit)')
    parser.add_argument('--require-current', action='store_true',
                        help='fail if a gloss is still without a current translation at the end')
    parser.add_argument('--wordnet', action='append', default=None, metavar='ID',
                        help='translate only the glosses of this wordnet (may be repeated); '
                             'the translations of the others are kept')
    parser.add_argument('--journal', type=Path, default=JOURNAL_FILE,
                        help='the journal of translated glosses (default %(default)s)')
    args = parser.parse_args(argv)
    if args.retranslate_all and args.wordnet:
        parser.error('--retranslate-all translates every gloss; it cannot be given --wordnet')
    if args.time_budget is not None and args.time_budget <= 0:
        args.time_budget = None

    path = args.translations or args.cyg_dir / TRANSLATIONS_NAME
    translator = None
    if args.translate or args.retranslate_all:
        translator = load_translator()
        if translator is None:
            print('  Warning: argostranslate is not installed (uv sync --extra translate); '
                  'the glosses without a translation are reported, not translated')
    print(f'MT model: {MT_MODEL}')
    if translator is not None and args.time_budget:
        print(f'  Time budget: {args.time_budget:g} minutes')
    report = update_translations(
        args.cyg_dir, path, translator,
        journal=args.journal if translator else None, only=args.wordnet,
        retranslate_all=args.retranslate_all,
        budget=args.time_budget * 60 if args.time_budget else None)
    write_status(path.with_name(STATUS_NAME), report)

    width = max((len(w) for w in report.wordnets), default=0)
    for wid, counts in report.wordnets.items():
        if counts['glosses']:
            print(f'  {wid:<{width}}  {counts["translated"]:>7,} of {counts["glosses"]:>7,} '
                  f'glosses translated')
    print(f'\n  {report.written:,} of {report.glosses:,} glosses have a translation in '
          f'{path.name}' + (' (written)' if report.changed else ''))
    if translator is not None:
        print(f'  {report.translated:,} translated now, {report.reused:,} reused, '
              f'{report.dropped:,} dropped (their gloss has gone or changed)')
    if report.no_model:
        print(f'  {report.no_model:,} in languages the model cannot translate')
    if report.out_of_time:
        print(f'  The time budget ({args.time_budget:g} min) ran out: '
              f'{report.pending:,} gloss(es) are left for the next run, and the build '
              f'goes on with the translations it has')
    elif report.pending:
        print(f'  {report.pending:,} gloss(es) without a current translation'
              + ('' if translator else '; run build.sh --with-translate (or '
                 'scripts/upload_translations.sh) to translate them'))
    if report.outdated:
        print(f'  ({report.outdated:,} of them keep a translation by an older model until '
              f'translated again)')
    if report.pending and args.require_current:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

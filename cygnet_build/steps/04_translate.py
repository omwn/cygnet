#!/usr/bin/env python3
"""
Step 4: the machine-translated glosses, one translation .cyg file per
wordnet (cygnet_build.mtg): bin/cyg/translations/<wordnet id>.cyg.gz.

Every build runs this step.  A wordnet's file is current when the hash of
the glosses it covers and its MT model match the wordnet's glosses now;
it is then used as it is.  Without --translate a stale file is only pruned
of translations of glosses that have gone or changed, and reported.  With
--translate (build.sh --with-translate, which needs argostranslate, the
"translate" extra) the stale ones are rebuilt, translating only what the
old file and the per-gloss cache (bin/translated_glosses.jsonl) do not
have.  --require-current makes a file still stale at the end an error.
"""

import argparse
import sys
import time
from pathlib import Path

from cygnet_build.mtg import (
    CACHE_FILE,
    MT_MODEL,
    STATUS_NAME,
    TRANSLATIONS_DIR,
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
    parser = argparse.ArgumentParser(description='The translation .cyg file of each wordnet.')
    parser.add_argument('--cyg-dir', type=Path, default=Path('bin/cyg'),
                        help='the .cyg files of the build (bin/cyg)')
    parser.add_argument('--translations-dir', type=Path, default=None,
                        help=f'where the translation files are (default <cyg-dir>/{TRANSLATIONS_DIR})')
    parser.add_argument('--translate', action='store_true',
                        help='rebuild the stale files (needs argostranslate)')
    parser.add_argument('--require-current', action='store_true',
                        help='fail if a file is still stale or missing at the end')
    parser.add_argument('--wordnet', action='append', default=None, metavar='ID',
                        help='only this wordnet (may be repeated)')
    parser.add_argument('--cache', type=Path, default=CACHE_FILE,
                        help='the per-gloss cache (default %(default)s)')
    args = parser.parse_args(argv)

    translations_dir = args.translations_dir or args.cyg_dir / TRANSLATIONS_DIR
    translator = None
    if args.translate:
        translator = load_translator()
        if translator is None:
            print('  Warning: argostranslate is not installed (uv sync --extra translate); '
                  'stale translation files are reported, not rebuilt')
    print(f'MT model: {MT_MODEL}')
    outcomes = update_translations(args.cyg_dir, translations_dir, translator,
                                   cache=args.cache if translator else None,
                                   only=args.wordnet)
    translations_dir.mkdir(parents=True, exist_ok=True)
    write_status(translations_dir / STATUS_NAME, outcomes)

    width = max((len(o.wordnet) for o in outcomes), default=0)
    for o in outcomes:
        print(f'  {o.wordnet:<{width}}  {o.status:<8} {o.written:>7,} of {o.glosses:>7,} glosses'
              + (f'  ({o.translated:,} translated, {o.reused:,} reused)' if o.translated else ''))
    stale = [o.wordnet for o in outcomes if o.needs_translation]
    if stale:
        print(f'\n  {len(stale)} wordnet(s) with glosses not yet translated: {" ".join(stale)}')
        print('  Run scripts/upload_translations.sh (or build.sh --with-translate) to translate them.')
        if args.require_current:
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

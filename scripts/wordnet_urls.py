#!/usr/bin/env python3
"""Print every resource URL in wordnets.toml, one per line, sorted.

Used by scripts/upload_translations.sh (to snapshot what a translation run
covered) and .github/workflows/check-wordnets.yml (to detect new resources
that haven't been translated yet) — kept in one place so both stay in sync.
Reads the [[wordnet]] list and, with a warning, the old by-language format
(cygnet_build.wordnets).
"""
import argparse
from pathlib import Path

from cygnet_build.wordnets import wordnet_urls


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("toml", nargs="?", type=Path, default=Path("wordnets.toml"))
    args = parser.parse_args()
    print("\n".join(wordnet_urls(args.toml)))


if __name__ == "__main__":
    main()

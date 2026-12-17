#!/usr/bin/env bash
# upload_translations.sh
#
# Brings the machine-translated glosses up to date locally and publishes
# the translation file to the rolling "translated-glosses" GitHub Release.
# Every release does the same (release.yml) within a time budget; this
# script is the way to seed or refresh the file without one, e.g. after
# adding a large wordnet or changing the MT model.
#
# All translations are in one file, translations.cyg.gz
# (cygnet_build/mtg.py).  This script
#   1. downloads the release's file into bin/cyg/;
#   2. runs Steps 0, 1 and 4 (build.sh --translate-only), which translates
#      only the glosses without a translation of their current text by the
#      current model, and drops the translations of glosses that have gone.
#      The journal bin/translated_glosses.jsonl records each translation as
#      it is made, so an interrupted run picks up where it stopped;
#   3. uploads the file if it changed, the run's status, and the list of
#      wordnets.toml URLs the run covered (for
#      .github/workflows/check-wordnets.yml), and deletes the per-wordnet
#      files that earlier versions published.
#
# Usage: ./scripts/upload_translations.sh [--retranslate-all] [--resume]
#   --retranslate-all  translate every gloss again, reusing nothing (the
#                      release's file is not downloaded; the local file and
#                      journal are set aside as *.bak)
#   --resume           do not download the release's file: go on from the
#                      local file and journal (after an interrupted
#                      --retranslate-all run, use this, not the option again)
# Requires: gh (GitHub CLI), authenticated with push access to this repo;
# argostranslate and transformers (uv sync --extra translate, which build.sh does).

set -euo pipefail

RETRANSLATE_ALL=false
FETCH=true
while [[ $# -gt 0 ]]; do
    case "$1" in
        --retranslate-all) RETRANSLATE_ALL=true; FETCH=false; shift ;;
        --resume)          FETCH=false; shift ;;
        --help|-h)
            sed -n '2,/^$/{ /^#/!d; s/^# \{0,1\}//; p; }' "$0"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

command -v gh >/dev/null 2>&1 || { echo "Error: gh (GitHub CLI) is required" >&2; exit 1; }

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

RELEASE="translated-glosses"
FILE="bin/cyg/translations.cyg.gz"
STATUS="bin/cyg/translations-status.json"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

checksum() {
    if [[ -f "$1" ]]; then shasum -a 256 "$1" | cut -d' ' -f1; else echo none; fi
}

mkdir -p bin/cyg
if $FETCH; then
    echo "=== Fetching the published translation file ==="
    uv run python -m cygnet_build.mtg fetch "$FILE"
fi
BEFORE=$(checksum "$FILE")

echo "=== Translating (this can take hours) ==="
BUILD_ARGS=(--translate-only)
if $RETRANSLATE_ALL; then BUILD_ARGS+=(--retranslate-all); fi
./build.sh "${BUILD_ARGS[@]}"

ASSETS=("$STATUS")
# Once every gloss has a translation, a snapshot of every resource URL the
# run covered, so check-wordnets.yml can tell whether a future
# wordnets.toml edit introduces anything new (see that workflow).
if uv run python -c 'import json, sys; sys.exit(not json.load(open(sys.argv[1]))["complete"])' \
        "$STATUS"; then
    BASELINE_FILE="$TMP_DIR/translated_wordnets_baseline.txt"
    uv run python scripts/wordnet_urls.py > "$BASELINE_FILE"
    ASSETS+=("$BASELINE_FILE")
else
    echo "Some glosses are still without a translation (see $STATUS); run again to finish them."
fi
if [[ "$(checksum "$FILE")" != "$BEFORE" ]]; then
    echo "=== $FILE changed: publishing it to the '$RELEASE' release ==="
    ASSETS=("$FILE" "${ASSETS[@]}")
else
    echo "=== $FILE is unchanged ==="
fi

if gh release view "$RELEASE" &>/dev/null; then
    gh release upload "$RELEASE" "${ASSETS[@]}" --clobber
else
    gh release create "$RELEASE" \
        --title "Machine-translated glosses (rolling)" \
        --notes "Not a Cygnet release: it holds translations.cyg.gz, the machine-translated glosses that release.yml merges and brings up to date. Refresh it locally with scripts/upload_translations.sh." \
        --prerelease \
        "${ASSETS[@]}"
fi

# The per-wordnet files (<wordnet id>.cyg.gz) of earlier versions.
gh release view "$RELEASE" --json assets --jq '.assets[].name' |
    while read -r name; do
        if [[ "$name" == *.cyg.gz && "$name" != "$(basename "$FILE")" ]]; then
            echo "Removing $name from the release"
            gh release delete-asset "$RELEASE" "$name" --yes || true
        fi
    done

echo "Done."

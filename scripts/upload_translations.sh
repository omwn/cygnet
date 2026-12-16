#!/usr/bin/env bash
# upload_translations.sh
#
# Brings the machine-translated glosses up to date locally and publishes
# the changed files to the rolling "translated-glosses" GitHub Release,
# which release.yml reads (translation is never run in CI).
#
# Each wordnet with glosses needing translation has one file there,
# <wordnet id>.cyg.gz (cygnet_build/mtg.py).  This script
#   1. downloads the release's files into bin/cyg/translations/;
#   2. runs Steps 0, 1 and 4 (build.sh --translate-only), which rebuilds
#      only the files whose inventory hash or MT model no longer matches,
#      translating only the glosses the old file and the per-gloss cache
#      (bin/translated_glosses.jsonl) do not have;
#   3. uploads the files that changed, and the list of wordnets.toml URLs
#      the run covered (for .github/workflows/check-wordnets.yml).
#
# Usage: ./scripts/upload_translations.sh
# Requires: gh (GitHub CLI), authenticated with push access to this repo.

set -euo pipefail

command -v gh >/dev/null 2>&1 || { echo "Error: gh (GitHub CLI) is required" >&2; exit 1; }

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

TRANSLATIONS_DIR="bin/cyg/translations"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# The checksum of each translation file, one "sum  name" line per file.
checksums() {
    (cd "$TRANSLATIONS_DIR" && for f in *.cyg.gz; do
        [[ -f "$f" ]] && shasum -a 256 "$f"
    done) || true
}

echo "=== Fetching the published translation files ==="
mkdir -p "$TRANSLATIONS_DIR"
uv run python -m cygnet_build.mtg fetch "$TRANSLATIONS_DIR"
checksums > "$TMP_DIR/before.txt"

echo "=== Translating what is stale (this can take a while) ==="
./build.sh --translate-only

checksums > "$TMP_DIR/after.txt"
CHANGED=()
while read -r sum name; do
    grep -qxF "$sum  $name" "$TMP_DIR/before.txt" || CHANGED+=("$TRANSLATIONS_DIR/$name")
done < "$TMP_DIR/after.txt"

# Snapshot of every resource URL this translation run covered, so
# check-wordnets.yml can tell whether a future wordnets.toml edit
# introduces anything new (see that workflow for the comparison logic).
BASELINE_FILE="$TMP_DIR/translated_wordnets_baseline.txt"
uv run python scripts/wordnet_urls.py > "$BASELINE_FILE"

echo "=== Publishing ${#CHANGED[@]} changed file(s) to the 'translated-glosses' release ==="
if gh release view translated-glosses &>/dev/null; then
    gh release upload translated-glosses ${CHANGED[@]+"${CHANGED[@]}"} "$BASELINE_FILE" --clobber
else
    gh release create translated-glosses \
        --title "Pre-translated glosses (rolling)" \
        --notes "Not a Cygnet release — holds the machine-translated glosses, one <wordnet id>.cyg.gz per wordnet, consumed by release.yml. Update with scripts/upload_translations.sh after adding, removing, or changing a wordnet." \
        --prerelease \
        ${CHANGED[@]+"${CHANGED[@]}"} \
        "$BASELINE_FILE"
fi

# A wordnet that no longer has glosses to translate has lost its file.
while read -r _sum name; do
    if [[ ! -f "$TRANSLATIONS_DIR/$name" ]]; then
        echo "Removing $name from the release"
        gh release delete-asset translated-glosses "$name" --yes || true
    fi
done < "$TMP_DIR/before.txt"

echo "Done."

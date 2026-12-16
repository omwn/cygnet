#!/usr/bin/env bash
#
# build_lmf.sh - Build all of Cygnet's WN-LMF outputs with one command
#
# For a collaborator who wants the WN-LMF files rather than the web site.
# It downloads the wordnets listed in wordnets.toml and the CILI files,
# then runs the whole build (build.sh) with the cleaned WN-LMF files
# (--with-lmf) and the merged WN-LMF export (--with-lmf-xml), and writes:
#
#   bin/lmf/<id>-<version>.xml       each source wordnet's cleaned WN-LMF
#                                    file, with its log (<...>_log.json)
#   web/lmf/<id>-<version>.tar.gz    the same, packaged with its log,
#                                    citation and licence
#   cygnet.xml                       the merged Cygnet as WN-LMF 1.4
#   cygnet_small.xml                 the same without provenance
#
# The cleaned files carry the fixes Cygnet makes to each source (clean
# licence and language code, a partOfSpeech where there is none, and the
# hyponymy the merge removes); see docs/SCHEMA.md, "The cleaned WN-LMF
# files".  The test suite is skipped.
#
# Usage:
#   ./scripts/build_lmf.sh [--work-dir DIR] [other build.sh flags]
#
#   --work-dir DIR   Put the downloads and outputs under DIR instead of
#                    this project directory (as build.sh --work-dir).
#   Any other flag is passed on to build.sh (./build.sh --help lists
#   them), e.g. --build-only to rebuild without downloading again.
#
# Requires: uv, curl, tar, xz (as build.sh); xmlstarlet makes the
# validation of cygnet.xml faster.  cygnet.xml is large and slow to
# export and validate.
#
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    sed -n '3,/^$/{ /^#/!d; s/^# \{0,1\}//; p; }' "$0"
    exit 0
fi

for tool in uv curl tar xz; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo "Error: $tool is required (see ./scripts/build_lmf.sh --help)" >&2
        exit 1
    }
done

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Where build.sh writes: the --work-dir given, else the project directory.
OUT_DIR="$PROJECT_DIR"
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    if [[ "${args[$i]}" == "--work-dir" && $((i + 1)) -lt ${#args[@]} ]]; then
        mkdir -p "${args[$((i + 1))]}"
        OUT_DIR="$(cd "${args[$((i + 1))]}" && pwd)"
    fi
done

"$PROJECT_DIR/build.sh" --with-lmf --with-lmf-xml --skip-tests "$@"

echo
echo "=== WN-LMF outputs ==="
echo "  $OUT_DIR/bin/lmf/          - each source wordnet's cleaned WN-LMF file, with its log"
echo "  $OUT_DIR/web/lmf/          - the same, packaged (<id>-<version>.tar.gz)"
echo "  $OUT_DIR/cygnet.xml        - the merged Cygnet as WN-LMF 1.4"
echo "  $OUT_DIR/cygnet_small.xml  - the same without provenance"

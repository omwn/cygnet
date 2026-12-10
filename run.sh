#!/usr/bin/env bash
# Usage: run.sh [dir]  — serves dir (default: web/) in a browser.
# The server answers HTTP Range requests, which the page's packed data needs.
here="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$here/scripts/serve.py" "${1:-$here/web}"

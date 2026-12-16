"""Tests for scripts/build_lmf.sh, the one command that builds the WN-LMF
outputs (it runs build.sh, so only its wiring is tested here)."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'build_lmf.sh'
BUILD = ROOT / 'build.sh'


def _build_flags() -> set[str]:
    """The flags build.sh's argument loop accepts."""
    text = BUILD.read_text(encoding='utf-8')
    loop = text[text.index('while [[ $# -gt 0 ]]'):text.index('esac')]
    return set(re.findall(r'^\s+(--[a-z-]+)(?:\|-h)?\)', loop, re.MULTILINE))


def test_the_script_parses():
    subprocess.run(['bash', '-n', str(SCRIPT)], check=True)


def test_the_flags_it_passes_are_build_sh_flags():
    text = SCRIPT.read_text(encoding='utf-8')
    call = next(line for line in text.splitlines() if 'build.sh"' in line)
    passed = set(re.findall(r'--[a-z-]+', call))
    assert passed == {'--with-lmf', '--with-lmf-xml', '--skip-tests'}
    assert passed <= _build_flags()


def test_help_prints_the_usage():
    out = subprocess.run(['bash', str(SCRIPT), '--help'], check=True,
                         capture_output=True, text=True).stdout
    assert 'Usage:' in out and 'cygnet.xml' in out and 'bin/lmf/' in out

"""Compile web/index.html's JSX, for publishing.

web/index.html keeps its app as JSX in a <script type="text/babel">, which
Babel compiles in the browser on every page load (about 4 s of CPU).  This
writes a copy with the script compiled by esbuild (run with npx, so Node.js
is needed) and without Babel.  The script runs where it was, at the end of
<body>, so the page it builds on is already there.

Usage:
    python3 scripts/compile_page.py [IN.html [OUT.html]]

IN defaults to web/index.html and OUT to IN (compiled in place, as the
Pages deploy does on its own checkout).
"""

import re
import subprocess
import sys
from pathlib import Path

ESBUILD = 'esbuild@0.24.2'
BABEL_SCRIPT = re.compile(r'<script type="text/babel">(.*?)</script>', re.DOTALL)
BABEL_LOADER = re.compile(r'\s*<script src="https://unpkg\.com/@babel/standalone[^"]*"></script>')


def compile_jsx(src: str) -> str:
    """Compile JSX to JavaScript that browsers since 2020 run.

    Args:
        src: The JSX source.

    Returns:
        The JavaScript.

    Raises:
        OSError: npx (Node.js) is not installed.
        subprocess.CalledProcessError: esbuild could not compile it.
    """
    done = subprocess.run(
        ['npx', '--yes', ESBUILD, '--loader=jsx', '--target=es2020', '--log-level=warning'],
        input=src, capture_output=True, text=True, encoding='utf-8', check=False,
    )
    if done.returncode:
        raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout,
                                            done.stderr)
    return done.stdout


def compile_page(html: str) -> str:
    """Return the page with its Babel script compiled and Babel removed.

    Args:
        html: The page, as web/index.html.

    Returns:
        The compiled page.

    Raises:
        ValueError: The page has no <script type="text/babel">.
        OSError, subprocess.CalledProcessError: As compile_jsx().
    """
    match = BABEL_SCRIPT.search(html)
    if not match:
        raise ValueError('no <script type="text/babel"> to compile')
    code = compile_jsx(match.group(1)).replace('</script', '<\\/script')
    page = html[:match.start()] + '<script>\n' + code + '    </script>' + html[match.end():]
    return BABEL_LOADER.sub('', page, count=1)


def main() -> None:
    """Compile IN to OUT (see the module docstring)."""
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('web/index.html')
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else src
    out.write_text(compile_page(src.read_text(encoding='utf-8')), encoding='utf-8')
    print(f'Compiled {src} to {out}')


if __name__ == '__main__':
    main()

"""Tests for scripts/compile_page.py: the page's JSX compiled for publishing.

The UI tests load the compiled web/index.html (see conftest._published_page),
so they check the compiled app itself.
"""

import importlib.util
import shutil
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).parent.parent / 'scripts' / 'compile_page.py'
_spec = importlib.util.spec_from_file_location('compile_page_script', _SCRIPT_PATH)
compile_page = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compile_page)

needs_node = pytest.mark.skipif(shutil.which('npx') is None, reason='needs Node.js (npx)')

_PAGE = """<html><head>
    <script src="https://unpkg.com/react@18/umd/react.production.min.js"></script>
    <script src="https://unpkg.com/@babel/standalone@7.24.7/babel.min.js"></script>
</head><body>
    <div id="root"></div>
    <script type="text/babel">
        const App = () => <p className="x">{'<\\/script>'}</p>;
    </script>
</body></html>
"""


@needs_node
def test_jsx_is_compiled_and_babel_removed():
    page = compile_page.compile_page(_PAGE)
    assert 'text/babel' not in page and '@babel/standalone' not in page
    assert 'React.createElement("p"' in page
    assert 'react.production.min.js' in page


@needs_node
def test_script_stays_after_the_root_and_cannot_close_early():
    page = compile_page.compile_page(_PAGE)
    assert page.index('<div id="root">') < page.index('React.createElement')
    # A '</script' in the compiled code would end the element early
    assert page.count('</script') == _PAGE.count('</script') - 1


def test_page_without_babel_script_is_an_error():
    with pytest.raises(ValueError):
        compile_page.compile_page('<html><body></body></html>')


def test_compile_page_stays_at_scripts_path():
    """Downstream sites (COW, Wordnet Bahasa, wnja) run
    scripts/compile_page.py at a pinned Cygnet commit: never move it."""
    assert _SCRIPT_PATH == Path(__file__).parent.parent / 'scripts' / 'compile_page.py'
    assert _SCRIPT_PATH.is_file()

"""scripts/make_icons.py: the site's icons, made from local.json's "icon"
(the script itself fetches Noto Emoji, so it is not run here)."""

import importlib.util
import json
import struct
from pathlib import Path

ROOT = Path(__file__).parent.parent
WEB = ROOT / 'web'

_spec = importlib.util.spec_from_file_location('make_icons', ROOT / 'scripts' / 'make_icons.py')
make_icons = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_icons)


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    return struct.unpack('>II', data[16:24])


def test_noto_names_leave_out_the_variation_selector():
    assert make_icons.noto_url('🦢').endswith('/svg/emoji_u1f9a2.svg')
    assert make_icons.noto_url('❤️').endswith('/svg/emoji_u2764.svg')
    assert make_icons.noto_url('🇫🇷').endswith('/svg/emoji_u1f1eb_1f1f7.svg')


def test_an_ico_holds_its_pngs():
    pngs = {16: b'a' * 10, 32: b'b' * 20}
    data = make_icons.ico(pngs)
    reserved, kind, count = struct.unpack('<HHH', data[:6])
    assert (reserved, kind, count) == (0, 1, 2)
    for i, (size, png) in enumerate(sorted(pngs.items())):
        width, height, *_, length, offset = struct.unpack('<BBBBHHII', data[6 + 16 * i:22 + 16 * i])
        assert (width, height) == (size, size)
        assert data[offset:offset + length] == png


def test_cygnet_has_its_icons():
    """web/ has the icons index.html links, of the sizes it says."""
    assert json.loads((WEB / 'local.json').read_text(encoding='utf-8'))['icon']
    data = (WEB / 'favicon.ico').read_bytes()
    count = struct.unpack('<HHH', data[:6])[2]
    sizes = []
    for i in range(count):
        *_, length, offset = struct.unpack('<BBBBHHII', data[6 + 16 * i:22 + 16 * i])
        sizes.append(_png_size(data[offset:offset + length]))
    assert sizes == [(s, s) for s in make_icons.ICO_SIZES]
    for name, (size, _) in make_icons.PNGS.items():
        assert _png_size((WEB / name).read_bytes()) == (size, size), name
    page = (WEB / 'index.html').read_text(encoding='utf-8')
    for name in ('favicon.ico', *make_icons.PNGS):
        assert f'href="{name}"' in page

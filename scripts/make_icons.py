#!/usr/bin/env python3
"""Make the site's icons from its local.json "icon": favicon.ico (16, 32
and 48 px) and apple-touch-icon.png (180 px, on white), beside index.html.

Browsers on phones (Safari and every iPhone browser, some on Android) show
a tab icon only from real image files linked in the page, not the emoji
the page draws as an SVG when it loads (in the device's own emoji font,
which browsers on a computer show), so a site whose icon should show there
needs these.  index.html links them; a site without them gets only the
drawn one.

An emoji icon is drawn from Google's Noto Emoji (Apache 2.0), fetched from
its repository, not with this machine's emoji font; an icon that is an
image (a path, relative to the web directory) is scaled.  Playwright's
Chromium renders them.

Usage:
    uv run python scripts/make_icons.py [WEB_DIR]

Run it again when the icon changes, and commit the files.
"""
from __future__ import annotations

import argparse
import base64
import json
import struct
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
NOTO = 'https://raw.githubusercontent.com/googlefonts/noto-emoji/{tag}/svg/emoji_u{name}.svg'
NOTO_TAG = 'v2.047'
ICO_SIZES = (16, 32, 48)
PNGS = {'apple-touch-icon.png': (180, '#ffffff')}


def noto_url(emoji: str) -> str:
    """The URL of an emoji's SVG in Noto Emoji (its file names leave out
    the variation selector U+FE0F)."""
    name = '_'.join(f'{ord(c):04x}' for c in emoji if c != '\ufe0f')
    return NOTO.format(tag=NOTO_TAG, name=name)


def source_image(icon: str, web: Path) -> tuple[bytes, str]:
    """The icon's picture and its MIME type."""
    if '.' in icon:
        path = web / icon
        mime = {'.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg',
                '.jpeg': 'image/jpeg', '.webp': 'image/webp'}.get(path.suffix.lower())
        if mime is None:
            raise SystemExit(f'{icon}: not an SVG, PNG, JPEG or WebP image')
        return path.read_bytes(), mime
    url = noto_url(icon)
    with urllib.request.urlopen(url, timeout=60) as response:   # noqa: S310 (a fixed https host)
        return response.read(), 'image/svg+xml'


def render(picture: bytes, mime: str, size: int, background: str | None) -> bytes:
    """The picture as a square PNG of ``size`` px, centred, transparent
    unless ``background`` is given (with a margin then, as iOS crops)."""
    src = f'data:{mime};base64,{base64.b64encode(picture).decode()}'
    inset = round(size * 0.1) if background else 0
    html = (f'<html><body style="margin:0;background:{background or "transparent"}">'
            f'<img src="{src}" style="display:block;width:{size - 2 * inset}px;'
            f'height:{size - 2 * inset}px;object-fit:contain;margin:{inset}px"></body></html>')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={'width': size, 'height': size})
        page.set_content(html)
        page.wait_for_function('document.images[0].complete')
        png = page.screenshot(omit_background=background is None)
        browser.close()
    return png


def ico(pngs: dict[int, bytes]) -> bytes:
    """An ICO file holding PNGs (as every browser reads), by size."""
    header = struct.pack('<HHH', 0, 1, len(pngs))
    offset = len(header) + 16 * len(pngs)
    entries, data = b'', b''
    for size, png in sorted(pngs.items()):
        entries += struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32, len(png),
                               offset + len(data))
        data += png
    return header + entries + data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('web', nargs='?', type=Path, default=ROOT / 'web',
                        help='the directory of index.html and local.json (default: web/)')
    args = parser.parse_args(argv)
    icon = json.loads((args.web / 'local.json').read_text(encoding='utf-8')).get('icon')
    if not icon:
        print('local.json has no "icon": nothing to do', file=sys.stderr)
        return 1
    picture, mime = source_image(icon, args.web)
    (args.web / 'favicon.ico').write_bytes(
        ico({size: render(picture, mime, size, None) for size in ICO_SIZES}))
    for name, (size, background) in PNGS.items():
        (args.web / name).write_bytes(render(picture, mime, size, background))
    print(f'Wrote favicon.ico, {", ".join(PNGS)} in {args.web} from {icon}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

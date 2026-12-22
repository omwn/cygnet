"""Serve a directory over HTTP, with byte ranges, for the web UI.

The page reads its packed data (``data/*.gz``) one group at a time with
HTTP ``Range`` requests, which Python's own ``http.server`` ignores.  This
is that server with ranges added.  ``.gz`` files are sent as raw bytes, so
the browser does not decompress them.

Usage:
    python3 scripts/serve.py [DIR] [--port N] [--no-browser] [--no-range] [--cors]

``run.sh`` runs it on ``web/``; the UI tests use ``RangeRequestHandler``.
"""

import argparse
import functools
import getpass
import http.server
import os
import re
import socket
import webbrowser
from http import HTTPStatus
from pathlib import Path

RANGE = re.compile(r'bytes=(\d*)-(\d*)')
CHUNK = 64 * 1024


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Parse a ``Range`` header for a file of a known size.

    Args:
        header: The header's value, or ``None`` if the request had none.
        size: The file's size in bytes.

    Returns:
        ``(start, end)``, both inclusive; ``None`` when there is no header
        or it is not one simple byte range, in which case the whole file is
        the answer.

    Raises:
        ValueError: If the range lies outside the file (HTTP 416).
    """
    match = RANGE.fullmatch(header.strip()) if header else None
    if not match or not (match[1] or match[2]):
        return None
    if match[1]:
        start = int(match[1])
        end = min(int(match[2]), size - 1) if match[2] else size - 1
    else:
        start, end = max(0, size - int(match[2])), size - 1
    if start > end or start >= size:
        raise ValueError(f'range {header} is outside a file of {size} bytes')
    return start, end


class RangeRequestHandler(http.server.SimpleHTTPRequestHandler):
    """``SimpleHTTPRequestHandler`` that answers single byte ranges.

    Class attributes, to override in a subclass:
        ranges: Answer ``Range`` requests (``False``: always the whole file).
        cors: Let pages from other origins read the files, as a separate
            data host must (see ``data.url`` in docs/CUSTOMISE.md).
        quiet: Do not log requests.
    """
    ranges = True
    cors = False
    quiet = False

    def guess_type(self, path: str) -> str:
        """Send ``.gz`` files as raw bytes, not as gzip-encoded content."""
        if str(path).endswith('.gz'):
            return 'application/octet-stream'
        return super().guess_type(path)

    def log_message(self, format: str, *args: object) -> None:
        """Log a request, unless the handler is quiet."""
        if not self.quiet:
            super().log_message(format, *args)

    def send_head(self):
        """Send the headers; return the file to copy from, or ``None``."""
        self._remaining = None
        path = self.translate_path(self.path)
        if not (self.ranges and self.headers.get('Range') and os.path.isfile(path)):
            return super().send_head()
        size = os.path.getsize(path)
        try:
            span = byte_range(self.headers.get('Range'), size)
        except ValueError:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header('Content-Range', f'bytes */{size}')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return None
        if span is None:
            return super().send_head()
        start, end = span
        file = open(path, 'rb')  # noqa: SIM115 (the caller closes it)
        file.seek(start)
        self._remaining = end - start + 1
        self.send_response(HTTPStatus.PARTIAL_CONTENT)
        self.send_header('Content-Type', self.guess_type(path))
        self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header('Content-Length', str(self._remaining))
        self.send_header('Last-Modified', self.date_time_string(os.path.getmtime(path)))
        self.end_headers()
        return file

    def end_headers(self) -> None:
        """Say that ranges are accepted and other origins allowed, when they are."""
        if self.ranges:
            self.send_header('Accept-Ranges', 'bytes')
        if self.cors:
            self.send_header('Access-Control-Allow-Origin', '*')
        super().end_headers()

    def copyfile(self, source, outputfile) -> None:
        """Copy the file, or only the range asked for."""
        if self._remaining is None:
            super().copyfile(source, outputfile)
            return
        while self._remaining > 0:
            chunk = source.read(min(CHUNK, self._remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            self._remaining -= len(chunk)


def free_port(start: int = 8801) -> int:
    """Return the first port from ``start`` that nothing is listening on."""
    for port in range(start, 65535):
        with socket.socket() as probe:
            try:
                probe.bind(('', port))
            except OSError:
                continue
            return port
    raise OSError('no free port')


def main() -> None:
    """Serve a directory until interrupted."""
    parser = argparse.ArgumentParser(description='Serve a directory for the web UI, with byte ranges.')
    parser.add_argument('directory', nargs='?', type=Path,
                        default=Path(__file__).resolve().parent.parent / 'web')
    parser.add_argument('--port', type=int, help='default: the first free port from 8801')
    parser.add_argument('--no-browser', action='store_true', help='do not open a browser')
    parser.add_argument('--no-range', action='store_true',
                        help='ignore Range headers, as a host without range support does')
    parser.add_argument('--cors', action='store_true',
                        help='let pages from other origins read the files')
    args = parser.parse_args()

    port = args.port or free_port()
    host = socket.gethostname()
    try:
        host = socket.gethostbyname(host)
    except OSError:
        pass
    handler = functools.partial(
        type('Handler', (RangeRequestHandler,), {'ranges': not args.no_range, 'cors': args.cors}),
        directory=str(args.directory))
    print(f'Serving {args.directory} at http://localhost:{port}')
    print(f'To access remotely: ssh -L {port}:localhost:{port} {getpass.getuser()}@{host}')
    if not args.no_browser:
        webbrowser.open(f'http://localhost:{port}')
    with http.server.ThreadingHTTPServer(('0.0.0.0', port), handler) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print('\nStopped.')


if __name__ == '__main__':
    main()

"""Tests for scripts/serve.py: the static server with byte ranges."""

import http.client
import threading
from http.server import ThreadingHTTPServer

import pytest
from conftest import _make_handler, run_serve_script, serve

BODY = bytes(range(256)) * 40          # 10,240 bytes


@pytest.fixture()
def site(tmp_path):
    (tmp_path / 'pack.gz').write_bytes(BODY)
    (tmp_path / 'page.html').write_text('<p>hello</p>')
    return tmp_path


def request(site, path, ranges=True, **headers):
    server = ThreadingHTTPServer(('localhost', 0), _make_handler(str(site), ranges))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection('localhost', server.server_address[1], timeout=10)
        conn.request('GET', path, headers=headers)
        response = conn.getresponse()
        return response, response.read()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(('header', 'start', 'end'), [
    ('bytes=0-99', 0, 99),
    ('bytes=1000-1999', 1000, 1999),
    ('bytes=10000-', 10000, 10239),          # open-ended
    ('bytes=-240', 10000, 10239),            # the last 240 bytes
    ('bytes=10200-99999', 10200, 10239),     # end past the file is clipped
])
def test_a_range_gets_only_its_bytes(site, header, start, end):
    response, body = request(site, '/pack.gz', Range=header)

    assert response.status == 206
    assert body == BODY[start:end + 1]
    assert response.getheader('Content-Range') == f'bytes {start}-{end}/10240'
    assert response.getheader('Content-Length') == str(end - start + 1)
    assert response.getheader('Accept-Ranges') == 'bytes'


def test_gz_files_are_sent_raw(site):
    response, _ = request(site, '/pack.gz', Range='bytes=0-9')

    assert response.getheader('Content-Type') == 'application/octet-stream'
    assert response.getheader('Content-Encoding') is None


def test_a_range_outside_the_file_is_416(site):
    response, body = request(site, '/pack.gz', Range='bytes=20000-20100')

    assert response.status == 416
    assert response.getheader('Content-Range') == 'bytes */10240'
    assert body == b''


@pytest.mark.parametrize('header', ['bytes=0-9,20-29', 'lines=1-2', 'bytes=-'])
def test_a_range_it_cannot_serve_gets_the_whole_file(site, header):
    response, body = request(site, '/pack.gz', Range=header)

    assert response.status == 200
    assert body == BODY


def test_without_a_range_the_whole_file_is_sent(site):
    response, body = request(site, '/page.html')

    assert response.status == 200
    assert body == b'<p>hello</p>'
    assert response.getheader('Accept-Ranges') == 'bytes'


def test_a_missing_file_is_404_with_or_without_a_range(site):
    assert request(site, '/nothing.gz')[0].status == 404
    assert request(site, '/nothing.gz', Range='bytes=0-9')[0].status == 404


def test_with_ranges_off_a_range_request_gets_the_whole_file(site):
    response, body = request(site, '/pack.gz', ranges=False, Range='bytes=0-99')

    assert response.status == 200
    assert body == BODY
    assert response.getheader('Accept-Ranges') is None


def test_the_no_range_flag_sends_the_whole_file(site):
    """``serve.py --no-range`` ignores Range headers, as some hosts and
    proxies do: the UI tests use it to check that the page copes."""
    process, url = run_serve_script(site, '--no-range')
    try:
        conn = http.client.HTTPConnection(url.removeprefix('http://'), timeout=10)
        conn.request('GET', '/pack.gz', headers={'Range': 'bytes=0-99'})
        response = conn.getresponse()
        assert response.status == 200
        assert response.read() == BODY
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_byte_range_parsing():
    assert serve.byte_range(None, 100) is None
    assert serve.byte_range('bytes=5-', 100) == (5, 99)
    assert serve.byte_range('bytes=-5', 100) == (95, 99)
    assert serve.byte_range('bytes=-500', 100) == (0, 99)
    with pytest.raises(ValueError, match='outside'):
        serve.byte_range('bytes=7-3', 100)

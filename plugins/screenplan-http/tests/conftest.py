# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""A local HTTP server for the httpRequest tests: no network beyond 127.0.0.1."""
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self, status, body, content_type='application/json', headers=()):
        data = body if isinstance(body, bytes) else (json.dumps(body) if content_type == 'application/json' else body).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):  # the client gave up (the timeout test)
                pass

    def _handle(self):
        parts = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length).decode() if length else ''
        seen = {'method': self.command, 'path': parts.path, 'query': dict(urllib.parse.parse_qsl(parts.query)),
                'headers': {k.lower(): v for k, v in self.headers.items()}, 'body': body}
        self.server.requests.append(seen)
        if parts.path == '/json':
            return self._answer(200, {'data': {'id': 42, 'items': [1, 2], 'a/b': 'slash'}})
        if parts.path == '/echo':
            return self._answer(200, seen)
        if parts.path.startswith('/status/'):
            return self._answer(int(parts.path.rsplit('/', 1)[1]), {'error': 'nope'})
        if parts.path == '/redirect':
            return self._answer(302, '', 'text/plain', headers=[('Location', '/json')])
        if parts.path == '/slow':
            time.sleep(2)
            return self._answer(200, {'late': True})
        if parts.path == '/big':
            return self._answer(200, 'x' * 2000, 'text/plain')
        if parts.path == '/text':
            return self._answer(200, 'plain words', 'text/plain; charset=utf-8')
        if parts.path == '/not-json':
            return self._answer(200, '<html>', 'text/html')
        return self._answer(404, {'error': 'no route'})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _handle


@pytest.fixture
def server(monkeypatch):
    # The requests go to 127.0.0.1, never through a proxy the environment names.
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    httpd.requests = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    httpd.url = 'http://127.0.0.1:{}'.format(httpd.server_address[1])
    yield httpd
    httpd.shutdown()
    httpd.server_close()

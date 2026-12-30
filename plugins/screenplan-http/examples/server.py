# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""A stand-in for httpbin's /bearer on 127.0.0.1:8765, for running CallAnApi with no network:

    python examples/server.py &
    echo '{"base_url": "http://127.0.0.1:8765"}' > local.json
    SCREENPLAN_SECRET_DEMO_TOKEN=any-token screenplan run examples/CallAnApi --allow-plugin httpRequest --inputs local.json
"""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


class Bearer(BaseHTTPRequestHandler):
    def do_GET(self):
        auth = self.headers.get('Authorization') or ''
        ok = self.path == '/bearer' and auth.startswith('Bearer ')
        body = json.dumps({'authenticated': True, 'token': auth[len('Bearer '):]} if ok else {}).encode()
        self.send_response(200 if ok else 401)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    HTTPServer(('127.0.0.1', 8765), Bearer).serve_forever()

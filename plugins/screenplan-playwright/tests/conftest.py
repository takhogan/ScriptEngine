# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""A local web site for browserSteps' tests: a sign-in form that sets a
cookie, a page that needs it, a list, an element that appears late."""
import glob
import html
import http.server
import os
import threading
import urllib.parse

import pytest

PAGES = {
    '/': '<title>Home</title><h1>Shop</h1><a id="signin" href="/login">Sign in</a>',
    '/login': '''<title>Sign in</title>
        <form method="post" action="/login">
          <label>User <input id="user" name="user"></label>
          <label>Password <input id="password" name="password" type="password"></label>
          <select id="team" name="team"><option value="a">Alpha</option><option value="b">Bravo</option></select>
          <label><input id="remember" name="remember" type="checkbox"> Remember me</label>
          <button type="submit">Sign in</button>
        </form>''',
    '/list': '''<title>Orders</title><ul>
        <li class="order" data-id="17">Order 17: shipped</li>
        <li class="order" data-id="18">Order 18: packed</li>
        <li class="order" data-id="19">Order 19: new</li></ul>
        <input id="qty" value="3">''',
    '/late': '''<title>Late</title><div id="box"></div>
        <script>setTimeout(() => { document.getElementById('box').innerHTML = '<p id="ready">Ready now</p>' }, 600)</script>''',
    '/broken': '<title>Broken</title><script>throw new Error("page script broke")</script><p>still here</p>',
    '/keys': '''<title>Keys</title><input id="k"><p id="out"></p>
        <script>document.getElementById('k').addEventListener('keyup', e => {
          document.getElementById('out').textContent = 'typed ' + e.target.value })</script>''',
}


def chromium_executable():
    """The machine's Playwright Chromium when the installed playwright's own build is not there."""
    found = sorted(glob.glob('/opt/pw-browsers/chromium-*/chrome-linux64/chrome'))
    return found[-1] if found else None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body, headers=()):
        data = body.encode('utf-8')
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        cookie = self.headers.get('Cookie') or ''
        if path == '/account':
            if 'session=ok' not in cookie:
                return self._send(302, '', [('Location', '/login')])
            return self._send(200, '<title>Account</title><h1 id="welcome">Welcome back</h1>')
        if path in PAGES:
            return self._send(200, '<!doctype html><meta charset="utf-8">' + PAGES[path])
        return self._send(404, '<title>Not found</title>')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode('utf-8'))
        user = form.get('user', [''])[0]
        if form.get('password', [''])[0] != 'hunter2':
            return self._send(401, '<title>Denied</title><p id="error">Wrong password</p>')
        body = '<title>Signed in</title><h1 id="welcome">Welcome, {}</h1><p id="team">team {}</p><p id="remember">{}</p>'.format(
            html.escape(user), html.escape(form.get('team', [''])[0]), 'remembered' if form.get('remember') else 'once')
        self._send(200, body, [('Set-Cookie', 'session=ok; Path=/')])


@pytest.fixture(scope='session')
def site():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield 'http://127.0.0.1:{}'.format(server.server_address[1])
    server.shutdown()


@pytest.fixture(autouse=True)
def local_browser(monkeypatch):
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
    executable = os.environ.get('SCREENPLAN_PLAYWRIGHT_EXECUTABLE') or chromium_executable()
    if executable:
        monkeypatch.setenv('SCREENPLAN_PLAYWRIGHT_EXECUTABLE', executable)
    import screenplan_playwright
    screenplan_playwright.forget_sessions()

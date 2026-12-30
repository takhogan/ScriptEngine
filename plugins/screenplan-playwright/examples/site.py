# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""A small shop on 127.0.0.1:8766 for running the SignIn example: a sign-in
form (any user, the password "demo-password") and an orders page that needs
the sign-in's cookie.

    python examples/site.py &
    SCREENPLAN_SECRET_DEMO_PASSWORD=demo-password screenplan run examples/SignIn --allow-plugin browserSteps
"""
import html
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PASSWORD = 'demo-password'
LOGIN = '''<!doctype html><meta charset="utf-8"><title>Sign in</title>
<form method="post" action="/login">
  <label>User <input id="user" name="user"></label>
  <label>Password <input id="password" name="password" type="password"></label>
  <button type="submit">Sign in</button>
</form>'''
ORDERS = '''<!doctype html><meta charset="utf-8"><title>Orders</title>
<h1 id="welcome">Orders for {user}</h1>
<ul><li class="order">Order 17: shipped</li><li class="order">Order 18: packed</li><li class="order">Order 19: new</li></ul>'''


class Shop(BaseHTTPRequestHandler):
    def _send(self, status, body, headers=()):
        data = body.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        cookies = dict(part.strip().split('=', 1) for part in (self.headers.get('Cookie') or '').split(';') if '=' in part)
        if self.path.startswith('/orders'):
            if 'user' not in cookies:
                return self._send(302, '', [('Location', '/login')])
            return self._send(200, ORDERS.format(user=html.escape(urllib.parse.unquote(cookies['user']))))
        return self._send(200, LOGIN)

    def do_POST(self):
        form = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode('utf-8'))
        if form.get('password', [''])[0] != PASSWORD:
            return self._send(401, '<!doctype html><title>Denied</title><p id="error">Wrong password</p>')
        user = urllib.parse.quote(form.get('user', [''])[0])
        self._send(303, '', [('Location', '/orders'), ('Set-Cookie', 'user={}; Path=/'.format(user))])


if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', 8766), Shop).serve_forever()

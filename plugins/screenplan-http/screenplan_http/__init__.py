# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""httpRequest: an HTTP request as a ScreenPlan script step (Phase 3, H2.1).

The request is made with the standard library (urllib), so the plugin adds
nothing to install. The answer goes to the action's output variable as
``{"status", "ok", "headers", "body", "url", "elapsed_ms"}`` (``body`` parsed
as JSON when the answer is JSON) and, through ``extract``, parts of it to
variables of their own.

Secrets are never typed into the action: ``secretName`` names a secret,
which is read through the run's secret lookup (``context.get_secret``) and
sent as a bearer token, basic auth, a header or a query parameter. The
engine replaces its value with ``***`` in every log line, summary, result
field and file of the action, and the plugin keeps it out of the output.
"""
import base64
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from screenplan.plugins import ActionPlugin, ActionResult

__version__ = '0.1.0'

METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS')
AUTH_TYPES = ('none', 'bearer', 'basic', 'header', 'query')
RESPONSE_TYPES = ('auto', 'json', 'text')
# What the action's run folder keeps of an answer.
RESPONSE_FILE_BYTES = 256 * 1024


class HttpRequestError(Exception):
    """A request that cannot be made as written (not a failed answer)."""


SCHEMA = {
    'type': 'object',
    'required': ['url'],
    'additionalProperties': False,
    'properties': {
        'method': {'type': 'string', 'enum': list(METHODS), 'default': 'GET', 'title': 'Method'},
        'url': {
            'type': 'string', 'title': 'URL', 'x-screenplan-input': 'template',
            'description': 'http:// or https://. {expression} puts a variable in, for example https://api.example.com/items/{item_id}.',
        },
        'query': {
            'type': 'object', 'title': 'Query parameters', 'additionalProperties': {'type': ['string', 'number', 'boolean']},
            'description': 'Added to the URL, for example {"page": "{page}"}. Each value is a template.',
        },
        'headers': {
            'type': 'object', 'title': 'Headers', 'additionalProperties': {'type': 'string'},
            'description': 'For example {"Accept": "application/json"}. Each value is a template. Never put a secret here: use Auth.',
        },
        'json': {
            'title': 'JSON body', 'x-screenplan-input': 'expression',
            'description': 'A Python expression whose value is sent as the JSON body, for example {"name": name}. Sets Content-Type: application/json.',
        },
        'body': {
            'type': 'string', 'title': 'Text body', 'x-screenplan-input': 'template', 'x-screenplan-widget': 'textarea',
            'description': 'Sent as it is when JSON body is empty. Set its Content-Type in Headers.',
        },
        'auth': {'type': 'string', 'enum': list(AUTH_TYPES), 'default': 'none', 'title': 'Auth'},
        'secretName': {
            'type': 'string', 'title': 'Secret', 'x-screenplan-secret': True,
            'description': 'bearer: the token. basic: the password. header or query: the key.',
        },
        'username': {'type': 'string', 'title': 'Username (basic auth)', 'x-screenplan-input': 'template'},
        'authName': {
            'type': 'string', 'title': 'Header or parameter name',
            'description': 'For header auth, the header (default X-Api-Key); for query auth, the parameter (default api_key).',
        },
        'expectStatus': {
            'type': 'string', 'default': '2xx', 'title': 'Expected status',
            'description': 'The statuses that count as success: 2xx, 200, 200-299, a list such as 200,201,404, or any.',
        },
        'responseType': {'type': 'string', 'enum': list(RESPONSE_TYPES), 'default': 'auto', 'title': 'Read the answer as'},
        'extract': {
            'type': 'object', 'title': 'Extract to variables', 'additionalProperties': {'type': 'string'},
            'description': 'Variable name to a JSON pointer in the answer\'s body, for example {"orderId": "/data/id"}. A pointer that finds nothing sets None.',
        },
        'timeoutSeconds': {'type': 'number', 'default': 30, 'exclusiveMinimum': 0, 'title': 'Timeout (s)'},
        'followRedirects': {'type': 'boolean', 'default': True, 'title': 'Follow redirects'},
        'verifyTls': {'type': 'boolean', 'default': True, 'title': 'Verify TLS certificates'},
        'maxResponseBytes': {'type': 'integer', 'default': 10 * 1024 * 1024, 'minimum': 1, 'title': 'Largest answer (bytes)'},
    },
}


def expected_statuses(text):
    """A predicate for `text`: 2xx, 200, 200-299, 200,201,404 or any."""
    text = (text or '2xx').strip().lower().replace(' ', '')
    if text in ('any', '*', ''):
        return lambda status: True
    tests = []
    for part in text.split(','):
        if len(part) == 3 and part.endswith('xx') and part[0].isdigit():
            hundred = int(part[0])
            tests.append(lambda status, hundred=hundred: status // 100 == hundred)
        elif '-' in part:
            low, high = (int(bound) for bound in part.split('-', 1))
            tests.append(lambda status, low=low, high=high: low <= status <= high)
        else:
            code = int(part)
            tests.append(lambda status, code=code: status == code)
    return lambda status: any(test(status) for test in tests)


def json_pointer(document, pointer):
    """RFC 6901: the value at `pointer` ('' or '/a/0/b') in `document`, or None."""
    if pointer in ('', '/'):
        return document if pointer == '' else (document.get('') if isinstance(document, dict) else None)
    if not pointer.startswith('/'):
        pointer = '/' + pointer
    value = document
    for token in pointer[1:].split('/'):
        token = token.replace('~1', '/').replace('~0', '~')
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif isinstance(value, list) and token.isdigit() and int(token) < len(value):
            value = value[int(token)]
        else:
            return None
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _ssl_context(verify):
    if not verify:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _text_values(mapping, render, what):
    if mapping in (None, ''):
        return {}
    if not isinstance(mapping, dict):
        raise HttpRequestError('{} must be an object, not {!r}'.format(what, mapping))
    return {str(key): render(value) if isinstance(value, str) else json.dumps(value) if isinstance(value, bool) else str(value)
            for key, value in mapping.items()}


def build_request(params, context):
    """(urllib Request, the method, the URL as logged: with a query secret as ***) for the params."""
    method = (params.get('method') or 'GET').upper()
    url = params.get('url') or ''
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise HttpRequestError('url must be an http:// or https:// URL, not {!r}'.format(url))

    query = _text_values(params.get('query'), context.render, 'query')
    headers = _text_values(params.get('headers'), context.render, 'headers')
    auth = params.get('auth') or 'none'
    shown_query = None
    secret_name = (params.get('secretName') or '').strip()
    if auth != 'none':
        if not secret_name:
            raise HttpRequestError('auth {} needs secretName: the name of the secret to send'.format(auth))
        secret = context.get_secret(secret_name)
        if auth == 'bearer':
            headers['Authorization'] = 'Bearer ' + secret
        elif auth == 'basic':
            username = params.get('username') or ''
            token = base64.b64encode('{}:{}'.format(username, secret).encode('utf-8')).decode('ascii')
            context.mark_secret(token)
            headers['Authorization'] = 'Basic ' + token
        elif auth == 'header':
            headers[params.get('authName') or 'X-Api-Key'] = secret
        elif auth == 'query':
            key = params.get('authName') or 'api_key'
            shown_query = dict(query, **{key: '***'})
            query[key] = secret
            # As it appears in the URL.
            context.mark_secret(urllib.parse.quote_plus(secret))

    def with_query(values):
        if not values:
            return url
        joined = urllib.parse.urlencode(list(values.items()), safe='*')
        return urllib.parse.urlunsplit(parts._replace(query=(parts.query + '&' if parts.query else '') + joined))
    shown_url = with_query(shown_query if shown_query is not None else query)
    url = with_query(query)

    data = None
    json_body = params.get('json')
    if json_body is not None and json_body != '':
        data = json.dumps(json_body).encode('utf-8')
        headers.setdefault('Content-Type', 'application/json')
    elif params.get('body'):
        data = str(params['body']).encode('utf-8')
    headers.setdefault('User-Agent', 'screenplan-http/' + __version__)
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return request, method, shown_url


def _read(response, limit):
    body = response.read(limit + 1)
    if len(body) > limit:
        raise HttpRequestError('the answer is larger than maxResponseBytes ({} bytes)'.format(limit))
    return body


def _decode(body, content_type, response_type):
    charset = 'utf-8'
    for part in (content_type or '').split(';')[1:]:
        key, _, value = part.strip().partition('=')
        if key.lower() == 'charset' and value:
            charset = value.strip('"')
    text = body.decode(charset, errors='replace')
    wants_json = response_type == 'json' or (
        response_type == 'auto' and ('json' in (content_type or '').lower()))
    if wants_json and text.strip():
        try:
            return json.loads(text), text
        except ValueError:
            if response_type == 'json':
                raise HttpRequestError('the answer is not JSON: {}'.format(text[:200]))
    return text, text


class HttpRequest(ActionPlugin):
    name = 'httpRequest'
    title = 'HTTP request'
    description = ('Calls an HTTP API: the answer goes to the output variable ({status, ok, headers, body, url, '
                   'elapsed_ms}) and, with Extract, parts of its JSON body to variables. A status other than the '
                   'expected one is a failure, so the action\'s firstMatch siblings are tried next. Secrets come from '
                   'the host\'s secret store by name.')
    targets = ('none',)
    schema = SCHEMA

    def run(self, action_data, context):
        request, method, url = build_request(action_data, context)
        opener_handlers = [urllib.request.HTTPSHandler(context=_ssl_context(action_data.get('verifyTls', True)))]
        if not action_data.get('followRedirects', True):
            opener_handlers.append(_NoRedirect())
        opener = urllib.request.build_opener(*opener_handlers)
        timeout = float(action_data.get('timeoutSeconds') or 30)
        remaining = context.timeout_seconds
        if remaining is not None:
            timeout = max(1.0, min(timeout, remaining))
        limit = int(action_data.get('maxResponseBytes') or SCHEMA['properties']['maxResponseBytes']['default'])

        started = time.monotonic()
        try:
            try:
                response = opener.open(request, timeout=timeout)
            except urllib.error.HTTPError as error:  # an answer, with a status urllib counts as an error
                response = error
            with response:
                status = response.status if hasattr(response, 'status') else response.getcode()
                body = _read(response, limit) if method != 'HEAD' else b''
                headers = {key.lower(): value for key, value in response.headers.items()}
                final_url = response.geturl() if hasattr(response, 'geturl') else request.full_url
                # The URL answered, with a query secret as *** (as `url` shows it).
                final_url = url if final_url == request.full_url else context.redact(final_url)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError) as error:
            reason = getattr(error, 'reason', error)
            elapsed = int((time.monotonic() - started) * 1000)
            summary = '{} {} failed: {}'.format(method, url, reason)
            context.log(summary, level='warning')
            return ActionResult.failure(
                summary,
                output={'status': None, 'ok': False, 'error': str(reason), 'url': url, 'elapsed_ms': elapsed},
                fields={'method': method, 'url': url, 'status': None, 'error': str(reason), 'elapsed_ms': elapsed})
        elapsed = int((time.monotonic() - started) * 1000)

        parsed, text = _decode(body, headers.get('content-type'), action_data.get('responseType') or 'auto')
        ok = expected_statuses(action_data.get('expectStatus'))(status)
        output = {'status': status, 'ok': ok, 'headers': headers, 'body': parsed, 'url': final_url, 'elapsed_ms': elapsed}
        variables = {}
        for variable, pointer in (action_data.get('extract') or {}).items():
            variables[variable] = json_pointer(parsed, pointer) if isinstance(parsed, (dict, list)) else None
        if text:
            context.add_file('response.txt', text[:RESPONSE_FILE_BYTES])
        fields = {
            'method': method, 'url': url, 'status': status, 'elapsed_ms': elapsed, 'response_bytes': len(body),
            'content_type': headers.get('content-type'), 'extracted': sorted(variables),
        }
        summary = '{} {} -> {}{}'.format(method, url, status, '' if ok else ' (expected {})'.format(
            action_data.get('expectStatus') or '2xx'))
        context.log(summary)
        return ActionResult(status='success' if ok else 'failure', output=output, variables=variables,
                            fields=fields, summary=summary)

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""httpRequest (H2.1) against a local HTTP server: the plugin on its own, then
in a script run by `screenplan run`, where its secret must never reach a log,
a result or a file."""
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ScriptEngine import plugins as engine_plugins
from ScriptEngine.plugins import EnginePluginContext, PluginActionError, prepare_params, validate_params
from screenplan_http import HttpRequest, HttpRequestError, expected_statuses, json_pointer

PLUGIN = HttpRequest()
TOKEN = 'tok-Zq9/very+secret'


def run(params, state=None, secrets=None):
    context = EnginePluginContext.for_test('httpRequest', state=state or {}, secrets=secrets or {})
    prepared = prepare_params(PLUGIN.schema, params, context.eval, context.unwrap)
    validate_params(PLUGIN.schema, prepared, 'httpRequest')
    return PLUGIN.run(prepared, context), context


def test_get_json_with_a_templated_url_and_query_and_extract(server):
    result, _ = run({'url': server.url + '/json?fixed=1', 'query': json.dumps({'page': '{page}', 'n': 3}),
                     'extract': json.dumps({'orderId': '/data/id', 'second': '/data/items/1', 'slash': '/data/a~1b',
                                            'missing': '/data/nope'})},
                    state={'page': 2})
    assert result.succeeded
    assert result.output['status'] == 200 and result.output['ok'] is True
    assert result.output['body'] == {'data': {'id': 42, 'items': [1, 2], 'a/b': 'slash'}}
    assert result.variables == {'orderId': 42, 'second': 2, 'slash': 'slash', 'missing': None}
    assert server.requests[-1]['query'] == {'fixed': '1', 'page': '2', 'n': '3'}
    assert result.fields['status'] == 200 and result.fields['extracted'] == ['missing', 'orderId', 'second', 'slash']


def test_post_a_json_body_from_an_expression(server):
    result, _ = run({'method': 'POST', 'url': server.url + '/echo', 'json': "{'name': name, 'n': 1}",
                     'headers': '{"X-Trace": "t-{n}"}'}, state={'name': 'Ada', 'n': 7})
    seen = result.output['body']
    assert seen['method'] == 'POST'
    assert json.loads(seen['body']) == {'name': 'Ada', 'n': 1}
    assert seen['headers']['content-type'] == 'application/json'
    assert seen['headers']['x-trace'] == 't-7'


def test_a_text_body(server):
    result, _ = run({'method': 'PUT', 'url': server.url + '/echo', 'body': 'line {n}',
                     'headers': '{"Content-Type": "text/plain"}'}, state={'n': 1})
    assert result.output['body']['body'] == 'line 1'


@pytest.mark.parametrize('auth,extra,check', [
    ('bearer', {}, lambda seen: seen['headers']['authorization'] == 'Bearer ' + TOKEN),
    ('basic', {'username': 'ada'}, lambda seen: seen['headers']['authorization'] ==
     'Basic ' + base64.b64encode(('ada:' + TOKEN).encode()).decode()),
    ('header', {'authName': 'X-Key'}, lambda seen: seen['headers']['x-key'] == TOKEN),
    ('query', {}, lambda seen: seen['query']['api_key'] == TOKEN),
])
def test_auth_reads_the_secret_by_name_and_keeps_it_out_of_the_output(server, auth, extra, check):
    result, context = run({'url': server.url + '/echo', 'auth': auth, 'secretName': 'api-token', **extra},
                          secrets={'api-token': TOKEN})
    seen = server.requests[-1]
    assert check(seen)
    # The output is what the server answered (here an echo, which holds the secret);
    # everything the engine records goes through the redactor.
    recorded = json.dumps(context.redact({'fields': result.fields, 'summary': result.summary}))
    assert TOKEN not in recorded
    assert 'secret' not in json.dumps(result.fields)
    if auth == 'query':
        assert '***' in context.redact(result.fields['url'])


def test_auth_needs_a_secret_name(server):
    with pytest.raises(HttpRequestError, match='secretName'):
        run({'url': server.url + '/echo', 'auth': 'bearer'})


def test_a_missing_secret_is_an_error(server):
    with pytest.raises(PluginActionError, match='not found'):
        run({'url': server.url + '/echo', 'auth': 'bearer', 'secretName': 'nope'})


def test_an_unexpected_status_is_a_failure_and_an_expected_one_is_not(server):
    result, _ = run({'url': server.url + '/status/404'})
    assert not result.succeeded and result.output['status'] == 404 and result.output['body'] == {'error': 'nope'}
    assert 'expected 2xx' in result.summary
    result, _ = run({'url': server.url + '/status/404', 'expectStatus': '200,404'})
    assert result.succeeded
    result, _ = run({'url': server.url + '/status/503', 'expectStatus': 'any'})
    assert result.succeeded and result.output['ok'] is True


def test_redirects(server):
    result, _ = run({'url': server.url + '/redirect'})
    assert result.output['status'] == 200 and result.output['url'].endswith('/json')
    result, _ = run({'url': server.url + '/redirect', 'followRedirects': False, 'expectStatus': '3xx'})
    assert result.succeeded and result.output['status'] == 302


def test_a_timeout_is_a_failure(server):
    result, _ = run({'url': server.url + '/slow', 'timeoutSeconds': 0.3})
    assert not result.succeeded and result.output['status'] is None
    assert 'timed out' in result.output['error']


def test_an_unreachable_host_is_a_failure():
    result, _ = run({'url': 'http://127.0.0.1:9/'})
    assert not result.succeeded and result.output['ok'] is False


def test_text_head_and_size_limit(server):
    result, _ = run({'url': server.url + '/text'})
    assert result.output['body'] == 'plain words'
    result, _ = run({'method': 'HEAD', 'url': server.url + '/json'})
    assert result.output['body'] == '' and result.output['headers']['content-type'] == 'application/json'
    with pytest.raises(HttpRequestError, match='maxResponseBytes'):
        run({'url': server.url + '/big', 'maxResponseBytes': 100})
    with pytest.raises(HttpRequestError, match='not JSON'):
        run({'url': server.url + '/not-json', 'responseType': 'json'})


def test_a_url_that_is_not_http_is_refused():
    with pytest.raises(HttpRequestError, match='http'):
        run({'url': 'file:///etc/passwd'})


def test_params_the_schema_does_not_know_are_refused():
    with pytest.raises(PluginActionError):
        run({'url': 'http://127.0.0.1/', 'password': 'x'})


@pytest.mark.parametrize('spec,yes,no', [
    ('2xx', [200, 204], [301, 404]), ('200', [200], [201]), ('200-299', [250], [300]),
    ('200,404', [404], [500]), ('any', [500], []), (None, [200], [400]),
])
def test_expected_statuses(spec, yes, no):
    check = expected_statuses(spec)
    assert all(check(code) for code in yes) and not any(check(code) for code in no)


def test_json_pointer():
    doc = {'a': [{'b': 1}], 'c~d': 2}
    assert json_pointer(doc, '/a/0/b') == 1 and json_pointer(doc, '/c~0d') == 2
    assert json_pointer(doc, '') == doc and json_pointer(doc, '/a/5') is None and json_pointer(doc, 'a/0/b') == 1


def test_the_plugin_is_found_by_its_entry_point(monkeypatch):
    monkeypatch.setenv(engine_plugins.ALLOWED_ENV, 'httpRequest')
    engine_plugins.reset()
    info = engine_plugins.discover(refresh=True)['httpRequest']
    assert info.distribution == 'screenplan-http' and info.license == 'Apache-2.0'
    assert isinstance(engine_plugins.load_plugin('httpRequest'), HttpRequest)


# ---------------------------------------------------------------- in a script


def write_script(folder, actions, outputs=()):
    folder.mkdir(parents=True)
    props = {'targetSystem': 'none', 'width': None, 'height': None, 'scriptMode': 'train', 'deploymentToLibrary': False,
             'scriptReference': {'actionName': 'scriptReference', 'actionGroup': 0, 'childGroups': [], 'parentGroups': [],
                                 'actionData': {'targetSystem': 'none', 'scriptName': folder.name, 'scriptAttributes': [],
                                                'branchingBehavior': 'firstMatch', 'actionOrder': 'sequential',
                                                'scriptMaxActionAttempts': '3', 'onOutOfActionAttempts': 'returnFailure',
                                                'runMode': 'run', 'libraryScript': False, 'postActionDelay': '0'}}}
    (folder / 'actionRows.json').write_text(json.dumps([{'actions': actions, 'actionRowIndex': 0, 'rowID': 0}]))
    (folder / 'props.json').write_text(json.dumps(props))
    (folder / 'inputs.json').write_text('[]')
    (folder / 'outputs.json').write_text(json.dumps([[name, '', True] for name in outputs]))


def action(group, name, data, children=()):
    # As ScriptEngine's tests/test_screenplan_cli.py writes one: row 0, firstMatch links.
    return {'actionName': name, 'actionGroup': group, 'actionLabel': None, 'rowIndex': 0, 'actionIndex': group - 1,
            'childGroups': [{'srcGroup': group, 'destGroup': c, 'destRowIndex': 0, 'destActionIndex': c - 1,
                             'type': 'firstMatch'} for c in children],
            'parentGroups': [], 'actionData': dict(data, postActionDelay='')}


def http_action(group, params, output_var='response', children=()):
    return action(group, 'pluginAction', {'plugin': 'httpRequest', 'targetSystem': 'none', 'outputVarName': output_var,
                                          'params': params, 'pluginSchema': None, 'pluginVersion': ''}, children)


def assignment(group, name, expression, children=()):
    return action(group, 'variableAssignment', {'targetSystem': 'none', 'outputVarName': name,
                                                'inputExpression': expression, 'inputParser': 'eval',
                                                'setIfNull': False}, children)


def run_cli(tmp_path, folder, *args, env_extra=None):
    env = dict(os.environ, PYTHONUTF8='1', PIKVM_LIB_LOG_FILE=os.devnull, NO_PROXY='127.0.0.1,localhost',
               no_proxy='127.0.0.1,localhost')
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH', engine_plugins.ALLOWED_ENV,
                 'HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(name, None)
    env.update(env_extra or {})
    completed = subprocess.run(
        [sys.executable, '-m', 'ScriptEngine.cli', 'run', str(folder), *[str(a) for a in args], '--json',
         '--data-root', str(tmp_path / 'data')],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding='utf-8', timeout=240,
        stdin=subprocess.DEVNULL)
    try:
        return completed, json.loads(completed.stdout)
    except ValueError:
        raise AssertionError(completed.stdout[-2000:] + completed.stderr[-3000:])


def test_in_a_script_the_answer_reaches_variables_and_the_secret_reaches_nothing(tmp_path, server):
    script = tmp_path / 'scripts' / 'CallsAnApi'
    write_script(script, [
        assignment(1, 'item', '42', children=[2]),
        http_action(2, {'url': server.url + '/echo', 'query': '{"item": "{item}"}', 'auth': 'query',
                        'secretName': 'api-token', 'extract': '{"seen": "/query/item"}'},
                    children=[3]),
        assignment(3, 'summary', "str(response['status']) + ':' + seen", children=[4]),
        # The server echoes the key back: the script sees *** in its place.
        assignment(4, 'echoed_key', "response['body']['query']['api_key']"),
    ], outputs=['summary', 'echoed_key'])
    completed, result = run_cli(
        tmp_path, script, '--allow-plugin', 'httpRequest', '--log-level', 'debug',
        env_extra={'SCREENPLAN_SECRET_API_TOKEN': TOKEN, 'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:test-http'})
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['summary']['value'] == '200:42'
    assert result['outputs']['echoed_key']['value'] == '***'
    assert server.requests[-1]['query']['api_key'] == TOKEN
    encoded = [TOKEN.encode(), TOKEN.replace('/', '%2F').replace('+', '%2B').encode()]
    assert not any(secret.decode() in completed.stdout + completed.stderr for secret in encoded)
    leaked = [str(path) for path in Path(result['runFolder']).rglob('*') if path.is_file()
              and any(secret in path.read_bytes() for secret in encoded)]
    assert not leaked, 'the secret was written to {}'.format(leaked)
    recorded = json.loads(next(Path(result['runFolder']).rglob('*-pluginAction-2-result.json')).read_text())
    assert recorded['fields']['plugin'] == 'httpRequest' and recorded['fields']['status'] == 'success'
    assert recorded['fields']['result']['status'] == 200
    assert '***' in recorded['fields']['result']['url']


def test_in_a_script_a_failed_call_tries_the_next_sibling(tmp_path, server):
    script = tmp_path / 'scripts' / 'FallsBack'
    write_script(script, [
        http_action(1, {'url': server.url + '/status/500'}, children=[]),
        assignment(2, 'fallback', "'used'"),
    ], outputs=['fallback'])
    # Both are roots, tried in order (firstMatch): the failed call moves on to the assignment.
    completed, result = run_cli(tmp_path, script, '--allow-plugin', 'httpRequest')
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['fallback']['value'] == 'used'

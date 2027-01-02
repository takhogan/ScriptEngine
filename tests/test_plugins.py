# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Plugin actions (H1): finding plugins, the allowlist, the load check, the
listing, and running a pluginAction, in process and through `screenplan run`.

The plugins are a fake package written to a plugin path folder
(plugin_fixtures.py), so these tests also cover a bundled engine's way of
finding plugins installed after it was built."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from plugin_fixtures import plugin_action, write_plugin_package
from test_screenplan_cli import ENGINE_ROOT, assignment, result_of, write_script

from ScriptEngine import plugins
from screenplan.plugins import ActionResult


@pytest.fixture
def plugin_env(tmp_path, monkeypatch):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    monkeypatch.setenv(plugins.PLUGIN_PATH_ENV, str(folder))
    monkeypatch.delenv(plugins.ALLOWED_ENV, raising=False)
    monkeypatch.setenv('SCREENPLAN_DATA_ROOT', str(tmp_path / 'data'))
    plugins.reset()
    yield folder
    plugins.reset()
    sys.modules.pop('fake_screenplan_plugins', None)
    if str(folder) in sys.path:
        sys.path.remove(str(folder))


# ---------------------------------------------------------------- allowlist


@pytest.mark.parametrize('value, expected', [
    (None, frozenset()),
    ('', frozenset()),
    ('httpRequest', frozenset({'httpRequest'})),
    ('httpRequest, playwrightStep  accessibilityLocator', frozenset({'httpRequest', 'playwrightStep',
                                                                    'accessibilityLocator'})),
    ('echo,*', plugins.ALLOW_ALL),
])
def test_allowlist_parses_names_and_star(value, expected):
    environ = {} if value is None else {plugins.ALLOWED_ENV: value}
    assert plugins.allowlist(environ) == expected


def test_default_allows_nothing():
    assert not plugins.is_allowed('echo', plugins.allowlist({}))


def test_allowlist_value():
    assert plugins.allowlist_value(['b', 'a', 'b']) == 'a,b'
    assert plugins.allowlist_value(['a', '*']) == '*'
    assert plugins.allowlist_value([]) == ''


# ---------------------------------------------------------------- discovery and loading


def test_discovers_plugins_on_the_plugin_path(plugin_env):
    found = plugins.discover(refresh=True)
    assert {'echo', 'secretive', 'box'} <= set(found)
    assert found['echo'].distribution == 'fake-screenplan-plugins'
    assert found['echo'].version == '0.0.1'


def test_a_plugin_not_allowed_is_never_imported(plugin_env, tmp_path, monkeypatch):
    marker = tmp_path / 'imported.txt'
    monkeypatch.setenv('FAKE_PLUGIN_IMPORT_MARKER', str(marker))
    with pytest.raises(plugins.PluginUnavailableError) as raised:
        plugins.load_plugin('echo')
    assert raised.value.reason == plugins.PluginUnavailableError.NOT_ALLOWED
    listing = plugins.describe_plugins()
    echo = next(p for p in listing['plugins'] if p['name'] == 'echo')
    assert echo['allowed'] is False and echo['schema'] is None
    assert not marker.exists(), 'a plugin that is not allowed was imported'


def test_load_and_list_an_allowed_plugin(plugin_env, monkeypatch):
    monkeypatch.setenv(plugins.ALLOWED_ENV, 'echo')
    plugin = plugins.load_plugin('echo')
    assert plugin.name == 'echo'
    listing = plugins.describe_plugins()
    assert listing['allowlist'] == ['echo']
    entries = {p['name']: p for p in listing['plugins']}
    assert entries['echo']['allowed'] and entries['echo']['schema']['required'] == ['text']
    assert entries['echo']['targets'] == ['none'] and entries['echo']['license'] == 'Apache-2.0'
    assert entries['box']['allowed'] is False and entries['box']['schema'] is None


def test_missing_plugin(plugin_env, monkeypatch):
    monkeypatch.setenv(plugins.ALLOWED_ENV, '*')
    with pytest.raises(plugins.PluginUnavailableError) as raised:
        plugins.load_plugin('nothingLikeThis')
    assert raised.value.reason == plugins.PluginUnavailableError.NOT_INSTALLED
    assert "'nothingLikeThis' is not installed" in str(raised.value)


def test_a_plugin_whose_name_differs_from_its_entry_point_is_refused(tmp_path, monkeypatch):
    folder = write_plugin_package(tmp_path / 'p', entry_points={'wrong': 'fake_screenplan_plugins:Wrong'})
    monkeypatch.setenv(plugins.PLUGIN_PATH_ENV, str(folder))
    monkeypatch.setenv(plugins.ALLOWED_ENV, '*')
    plugins.reset()
    try:
        with pytest.raises(plugins.PluginUnavailableError) as raised:
            plugins.load_plugin('wrong')
        assert raised.value.reason == plugins.PluginUnavailableError.BROKEN
    finally:
        plugins.reset()
        sys.modules.pop('fake_screenplan_plugins', None)


def test_two_packages_claiming_one_name_conflict(tmp_path, monkeypatch):
    one = write_plugin_package(tmp_path / 'one', entry_points={'echo': 'fake_one:Echo'}, distribution='one',
                               module='fake_one')
    two = write_plugin_package(tmp_path / 'two', entry_points={'echo': 'fake_two:Echo'}, distribution='two',
                               module='fake_two')
    monkeypatch.setenv(plugins.PLUGIN_PATH_ENV, os.pathsep.join([str(one), str(two)]))
    monkeypatch.setenv(plugins.ALLOWED_ENV, 'echo')
    plugins.reset()
    try:
        with pytest.raises(plugins.PluginUnavailableError) as raised:
            plugins.load_plugin('echo')
        assert raised.value.reason == plugins.PluginUnavailableError.CONFLICT
        assert 'one' in str(raised.value) and 'two' in str(raised.value)
    finally:
        plugins.reset()


# ---------------------------------------------------------------- the load check


def test_check_script_plugins_names_the_missing_plugin(plugin_env, monkeypatch):
    monkeypatch.setenv(plugins.ALLOWED_ENV, '*')
    rows = [{'actions': [plugin_action(1, 'echo', {'text': 'a'}), plugin_action(2, 'httpRequestNotHere', {})]}]
    with pytest.raises(plugins.PluginUnavailableError) as raised:
        plugins.check_script_plugins('MyScript', rows)
    message = str(raised.value)
    assert "'httpRequestNotHere' is not installed" in message and 'MyScript' in message
    assert 'pluginAction-2' in message


def test_check_script_plugins_refuses_a_plugin_not_allowed(plugin_env):
    rows = [{'actions': [plugin_action(1, 'echo', {'text': 'a'})]}]
    with pytest.raises(plugins.PluginUnavailableError) as raised:
        plugins.check_script_plugins('MyScript', rows)
    assert raised.value.reason == plugins.PluginUnavailableError.NOT_ALLOWED
    assert 'allowedPlugins' in str(raised.value)


# ---------------------------------------------------------------- params


def test_prepare_params_templates_expressions_defaults_and_coercion():
    schema = {
        'type': 'object',
        'properties': {
            'url': {'type': 'string', 'x-screenplan-input': 'template'},
            'body': {'type': 'object', 'x-screenplan-input': 'expression'},
            'timeout': {'type': 'number', 'default': 30},
            'retries': {'type': 'integer'},
            'verify': {'type': 'boolean'},
            'headers': {'type': 'object'},
        },
    }
    state = {'item': 7, 'name': 'x'}
    from ScriptEngine.common.script_engine_utils import state_eval
    prepared = plugins.prepare_params(schema, {
        'url': 'https://example.com/items/{item}?q={{literal}}',
        'body': "{'name': name}",
        'retries': '3',
        'verify': 'false',
        'headers': '{"Accept": "application/json"}',
    }, lambda e: state_eval(e, {}, state), lambda v: v)
    assert prepared == {'url': 'https://example.com/items/7?q={literal}', 'body': {'name': 'x'}, 'timeout': 30,
                        'retries': 3, 'verify': False, 'headers': {'Accept': 'application/json'}}


def test_an_empty_optional_non_text_field_is_unset():
    # The editor's form holds '' for a number, flag or JSON field left empty.
    schema = {'type': 'object', 'required': ['count'], 'properties': {
        'timeout': {'type': 'number', 'default': 30}, 'retries': {'type': 'integer'},
        'headers': {'type': 'object'}, 'count': {'type': 'integer'}, 'note': {'type': 'string'}}}
    prepared = plugins.prepare_params(schema, {'timeout': '', 'retries': '', 'headers': '', 'count': '', 'note': ''},
                                      lambda e: e, lambda v: v)
    assert prepared == {'timeout': 30, 'count': '', 'note': ''}
    with pytest.raises(plugins.PluginActionError):
        plugins.validate_params(schema, prepared, 'echo')


def test_params_that_do_not_fit_the_schema_are_refused():
    schema = {'type': 'object', 'properties': {'count': {'type': 'integer', 'minimum': 0}}, 'required': ['count']}
    with pytest.raises(plugins.PluginActionError) as raised:
        plugins.validate_params(schema, {'count': -1}, 'echo')
    assert 'count' in str(raised.value)
    with pytest.raises(plugins.PluginActionError):
        plugins.validate_params(schema, {}, 'echo')


def test_redactor_replaces_secrets_everywhere():
    redact = plugins.Redactor()
    redact.add('s3cret')
    assert redact({'a': 'x s3cret y', 'b': ['s3cret'], 'c': 1}) == {'a': 'x *** y', 'b': ['***'], 'c': 1}


def test_unwrap_a_secure_secret_remembers_it():
    from ScriptEngine.helpers.user_secrets_helper import SecureSecret
    context = plugins.EnginePluginContext.for_test()
    assert context.unwrap(SecureSecret('abc123')) == 'abc123'
    assert context.redact('token abc123') == 'token ***'


def test_get_secret_goes_through_the_gate(monkeypatch):
    from ScriptEngine.common import secret_gate
    context = plugins.EnginePluginContext.for_test(secrets={'token': 'tok-value'})
    try:
        secret_gate.configure([])
        with pytest.raises(secret_gate.SecretApprovalRequired):
            context.get_secret('token')
        secret_gate.configure(['token'])
        assert context.get_secret('token') == 'tok-value'
        assert context.redact('Bearer tok-value') == 'Bearer ***'
    finally:
        secret_gate.configure(None)


def test_secret_names_finds_every_marked_field_at_any_depth():
    schema = {'type': 'object', 'properties': {
        'secretName': {'type': 'string', 'x-screenplan-secret': True},
        'steps': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'secret': {'type': 'string', 'x-screenplan-secret': True}}}},
        'headers': {'type': 'object', 'additionalProperties': {'type': 'string'}},
    }}
    params = {'secretName': 'api-token', 'headers': {'secret': 'not a name'},
              'steps': [{'do': 'fill', 'value': 'x'}, {'do': 'fill', 'secret': 'SHOP_PASSWORD'},
                        {'do': 'type', 'secret': 'api-token'}]}
    assert plugins.secret_names(schema, params) == ['api-token', 'SHOP_PASSWORD']
    assert plugins.secret_names(schema, {'secretName': ''}) == []


def test_browser_steps_schema_marks_a_steps_secret():
    playwright_plugin = pytest.importorskip('screenplan_playwright')
    schema = playwright_plugin.SCHEMA
    assert schema['properties']['steps']['items']['properties']['secret']['x-screenplan-secret'] is True
    assert plugins.secret_names(schema, {'steps': [{'do': 'fill', 'selector': '#p', 'secret': 'DEMO_PASSWORD'}]}) == ['DEMO_PASSWORD']


def test_the_gate_names_the_secret_the_action_and_the_plugin():
    from ScriptEngine.common import secret_gate
    context = plugins.EnginePluginContext.for_test(plugin_name='httpRequest', secrets={'token': 'v'},
                                                   action_label='pluginAction-4')
    try:
        secret_gate.configure([])
        with pytest.raises(secret_gate.SecretApprovalRequired) as caught:
            context.get_secret('token')
        assert str(caught.value) == "secret 'token' needs the user's approval for this run (pluginAction-4, plugin httpRequest)"
        assert caught.value.to_dict() == {'status': secret_gate.NEEDS_APPROVAL, 'secret': 'token', 'script': None,
                                          'action': 'pluginAction-4', 'plugin': 'httpRequest'}
    finally:
        secret_gate.configure(None)


def test_match_from_box_is_a_detect_shaped_match_a_click_lands_in():
    from screenplan.plugins import match_from_box
    from ScriptEngine.common.types import is_screenplan_image_result
    from ScriptEngine.helpers.click_action_helper import ClickActionHelper
    screen = np.zeros((400, 300, 3), dtype=np.uint8)
    match = match_from_box(screen, 40, 100, 50, 20, score=0.9)
    assert is_screenplan_image_result(match)
    assert match['point'] == (40, 100) and (match['width'], match['height']) == (50, 20)
    for _ in range(20):
        point, _, _, _ = ClickActionHelper.get_point_choice(
            {'detectActionType': 'floatingObject', 'positiveExamples': []}, 'match', [], {'match': match}, 300, 400, 1)
        assert 40 <= point[0] < 90 and 100 <= point[1] < 120


def test_action_result_status_is_checked():
    with pytest.raises(ValueError):
        ActionResult(status='ok')
    assert ActionResult.failure('no').status == 'failure'


# ---------------------------------------------------------------- end to end


def run_cli(tmp_path, folder, *args, env_extra=None):
    env = dict(os.environ, PYTHONPATH=str(ENGINE_ROOT), PYTHONUTF8='1', PIKVM_LIB_LOG_FILE=os.devnull)
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH', plugins.ALLOWED_ENV):
        env.pop(name, None)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, '-m', 'ScriptEngine.cli', 'run', str(folder), *[str(a) for a in args], '--json',
         '--data-root', str(tmp_path / 'data')],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding='utf-8', timeout=240,
        stdin=subprocess.DEVNULL)


def test_a_plugin_action_runs_and_sets_variables(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    script = tmp_path / 'scripts' / 'UsesEcho'
    write_script(script, [
        assignment(1, 'who', "'world'", children=[2]),
        plugin_action(2, 'echo', {'text': 'hello {who}', 'count': '2', 'value': "{'n': 1}", 'tags': '["a"]'},
                      output_var='echoed', children=[3]),
        assignment(3, 'text_out', "echoed['text'] + '/' + str(echo_count) + '/' + str(echoed['value']['n'])"),
    ], outputs=['text_out'])
    completed = run_cli(tmp_path, script, '--allow-plugin', 'echo',
                        env_extra={plugins.PLUGIN_PATH_ENV: str(folder)})
    result = result_of(completed)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['text_out']['value'] == 'hello world/2/1'
    result_files = list(Path(result['runFolder']).rglob('*-pluginAction-2-result.json'))
    assert result_files, 'no result file for the plugin action'
    recorded = json.loads(result_files[0].read_text(encoding='utf-8'))
    assert recorded['action'] == 'pluginAction'
    assert recorded['fields']['plugin'] == 'echo' and recorded['fields']['status'] == 'success'
    assert recorded['fields']['result'] == {'text': 'hello world'}
    assert recorded['fields']['variables'] == ['echo_count']
    validate_action_result(recorded)


def validate_action_result(document):
    """Against the contracts' script-action-result schema, when it knows pluginAction."""
    try:
        import jsonschema
        import screenplan_contracts_schemas
    except ImportError:
        return
    schemas = Path(screenplan_contracts_schemas.__file__).parent / 'schemas'
    schema = json.loads((schemas / 'script-action-result.schema.json').read_text(encoding='utf-8'))
    if 'PluginActionResult' not in schema.get('$defs', {}):
        pytest.skip('these contracts predate pluginAction (screenplan-contracts branch claude/phase3-h-plugin-actions)')
    jsonschema.Draft202012Validator(schema).validate(document)


def test_a_failing_plugin_action_tries_the_next_sibling(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    script = tmp_path / 'scripts' / 'EchoFails'
    write_script(script, [
        plugin_action(1, 'echo', {'text': 'x', 'fail': True}, output_var='echoed', children=[]),
        assignment(2, 'after', "'second'"),
    ], outputs=['after'])
    completed = run_cli(tmp_path, script, '--allow-plugin', '*', env_extra={plugins.PLUGIN_PATH_ENV: str(folder)})
    result = result_of(completed)
    # Row 0's first action failed, so the firstMatch row went on to the second.
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['after']['value'] == 'second'


def test_a_script_needing_a_plugin_not_allowed_fails_to_load(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    marker = tmp_path / 'imported.txt'
    script = tmp_path / 'scripts' / 'NotAllowed'
    write_script(script, [plugin_action(1, 'echo', {'text': 'x'})])
    completed = run_cli(tmp_path, script, env_extra={plugins.PLUGIN_PATH_ENV: str(folder),
                                                     'FAKE_PLUGIN_IMPORT_MARKER': str(marker)})
    result = result_of(completed)
    assert result['status'] == 'error'
    assert result['error']['code'] == 'PLUGIN_UNAVAILABLE', result['error']
    assert "'echo' is installed but not allowed" in result['error']['message']
    assert result['exitCode'] == 2
    assert not marker.exists()


def test_a_script_needing_a_missing_plugin_fails_to_load_naming_it(tmp_path):
    script = tmp_path / 'scripts' / 'Missing'
    write_script(script, [assignment(1, 'a', '1', children=[2]), plugin_action(2, 'accessibilityLocator', {})])
    completed = run_cli(tmp_path, script, '--allow-plugin', '*')
    result = result_of(completed)
    assert result['error']['code'] == 'PLUGIN_UNAVAILABLE'
    assert "'accessibilityLocator' is not installed" in result['error']['message']
    assert 'Missing' in result['error']['message']
    # Nothing ran: the script failed to load.
    assert not list(Path(result['runFolder']).rglob('*-variableAssignment-1-action-log.json'))


def test_secrets_never_reach_logs_or_results(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    script = tmp_path / 'scripts' / 'Secretive'
    write_script(script, [plugin_action(1, 'secretive', {'secretName': 'api-token', 'message': 'm'},
                                        output_var='length', children=[2]),
                          assignment(2, 'n', 'length')], outputs=['n', 'echoed'])
    secret = 'tok-Zq9-very-secret'
    completed = run_cli(tmp_path, script, '--allow-plugin', 'secretive', '--log-level', 'debug',
                        env_extra={plugins.PLUGIN_PATH_ENV: str(folder), 'SCREENPLAN_SECRET_API_TOKEN': secret,
                                   # No keychain here: the lookup goes on to the environment.
                                   'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:test-plugins'})
    result = result_of(completed)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['n']['value'] == len(secret)
    # A secret a plugin hands back never reaches the script's variables.
    assert result['outputs']['echoed']['value'] == 'key=***'
    assert secret not in completed.stdout and secret not in completed.stderr
    leaked = [str(path) for path in Path(result['runFolder']).rglob('*') if path.is_file()
              and secret.encode() in path.read_bytes()]
    assert not leaked, 'the secret was written to {}'.format(leaked)
    recorded = json.loads(next(Path(result['runFolder']).rglob('*-pluginAction-1-result.json')).read_text())
    assert recorded['fields']['result']['echo'] == '***'


@pytest.mark.parametrize('approved', [[], ['other-secret']])
def test_an_unlisted_plugin_secret_stops_the_run_before_the_plugin_runs(tmp_path, approved):
    """The controller's agent runs pass --approved-secrets, empty when nothing
    was approved: a plugin's secret not on the list stops the run as
    NEEDS_APPROVAL, naming the secret, the action and the plugin, and the
    plugin never runs (it writes a file when it does)."""
    folder = write_plugin_package(tmp_path / 'plugin-path')
    script = tmp_path / 'scripts' / 'Secretive'
    write_script(script, [plugin_action(1, 'secretive', {'secretName': 'api-token', 'message': 'm'}, output_var='length')])
    completed = run_cli(tmp_path, script, '--allow-plugin', 'secretive', '--approved-secrets', *approved,
                        env_extra={plugins.PLUGIN_PATH_ENV: str(folder), 'SCREENPLAN_SECRET_API_TOKEN': 'tok-1',
                                   'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:test-plugins'})
    result = result_of(completed)
    assert result['status'] == 'needs_approval', completed.stderr[-3000:]
    assert result['needsApproval'] == {'status': 'NEEDS_APPROVAL', 'secret': 'api-token', 'script': 'Secretive',
                                       'action': 'pluginAction-1', 'plugin': 'secretive'}
    run_folder = Path(result['runFolder'])
    assert not list(run_folder.rglob('*secretive-note.txt'))
    node = json.loads(next(run_folder.rglob('*-pluginAction-1-action-log.json')).read_text())
    assert node['status'] == 'NEEDS_APPROVAL'
    assert 'needs approval: secret api-token (plugin secretive)' in node['summary']


def test_an_approved_plugin_secret_is_read(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    script = tmp_path / 'scripts' / 'Secretive'
    write_script(script, [plugin_action(1, 'secretive', {'secretName': 'api-token', 'message': 'm'}, output_var='length',
                                        children=[2]), assignment(2, 'n', 'length')], outputs=['n'])
    completed = run_cli(tmp_path, script, '--allow-plugin', 'secretive', '--approved-secrets', 'api-token',
                        env_extra={plugins.PLUGIN_PATH_ENV: str(folder), 'SCREENPLAN_SECRET_API_TOKEN': 'tok-1',
                                   'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:test-plugins'})
    result = result_of(completed)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['n']['value'] == 5


def test_screenplan_plugins_list(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    env = dict(os.environ, PYTHONPATH=str(ENGINE_ROOT), PYTHONUTF8='1', **{plugins.PLUGIN_PATH_ENV: str(folder)})
    env.pop(plugins.ALLOWED_ENV, None)
    completed = subprocess.run([sys.executable, '-m', 'ScriptEngine.cli', 'plugins', 'list', '--json',
                                '--allow-plugin', 'echo'], env=env, capture_output=True, text=True, timeout=120)
    assert completed.returncode == 0, completed.stderr
    listing = json.loads(completed.stdout)
    entries = {p['name']: p for p in listing['plugins']}
    assert entries['echo']['allowed'] and entries['echo']['schema'] is not None
    assert entries['secretive']['allowed'] is False


def test_agent_tool_list_plugins(tmp_path, plugin_env, monkeypatch):
    from ScriptEngine import agent_tools
    request = tmp_path / 'request.json'
    output = tmp_path / 'out.json'
    request.write_text(json.dumps({'allowed': ['box']}))
    monkeypatch.setattr(agent_tools, '_quiet_logger', lambda: None)
    assert agent_tools.main(['list-plugins', '--request', str(request), '--output', str(output)]) == 0
    listing = json.loads(output.read_text())
    entries = {p['name']: p for p in listing['plugins']}
    assert entries['box']['allowed'] and entries['box']['targets'] == ['device']
    assert entries['echo']['allowed'] is False


def test_a_device_plugin_reads_the_device_and_answers_a_match(tmp_path):
    import cv2
    folder = write_plugin_package(tmp_path / 'plugin-path')
    screen = tmp_path / 'screen.png'
    cv2.imwrite(str(screen), np.full((200, 120, 3), 90, dtype=np.uint8))
    script = tmp_path / 'scripts' / 'Box'
    write_script(script, [
        plugin_action(1, 'box', {'x': 10, 'y': 20, 'width': 30, 'height': 40}, output_var='match',
                      target='phone0', children=[2]),
        assignment(2, 'where', "[match['point'][0], match['point'][1], match['width'], match['height'], "
                               "match['original_width']]"),
    ], outputs=['where'])
    completed = run_cli(tmp_path, script, '--device', 'phone0=file:' + str(screen), '--allow-plugin', 'box',
                        env_extra={plugins.PLUGIN_PATH_ENV: str(folder)})
    result = result_of(completed)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['where']['value'] == [10, 20, 30, 40, 120]


def test_a_device_plugin_on_target_none_is_an_error(tmp_path):
    folder = write_plugin_package(tmp_path / 'plugin-path')
    script = tmp_path / 'scripts' / 'BoxNone'
    write_script(script, [plugin_action(1, 'box', {'x': 1, 'y': 1, 'width': 1, 'height': 1})])
    completed = run_cli(tmp_path, script, '--allow-plugin', 'box', env_extra={plugins.PLUGIN_PATH_ENV: str(folder)})
    result = result_of(completed)
    assert result['status'] == 'error'
    assert 'acts on a device' in result['error']['message']

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""browserSteps (H2.3) against a local web site, in a real headless Chromium."""
import json
import re
import os
import subprocess
import sys
from pathlib import Path

import pytest

import screenplan_playwright as module
from screenplan_playwright import BrowserSteps, BrowserStepsError, check_steps
from ScriptEngine import plugins as engine_plugins
from ScriptEngine.plugins import EnginePluginContext, prepare_params, validate_params

PLUGIN = BrowserSteps()


class Context(EnginePluginContext):
    def __init__(self, state=None, secrets=None, run_folder=None):
        base = EnginePluginContext.for_test('browserSteps', state=state, secrets=secrets)
        self.__dict__.update(base.__dict__)
        self._folder = run_folder
        self.lines = []

    @property
    def run_folder(self):
        return self._folder

    def log(self, *parts, level='info'):
        self.lines.append(self.redact(' '.join(str(p) for p in parts)))


def run(params, **kwargs):
    context = Context(**kwargs)
    prepared = prepare_params(PLUGIN.schema, params, context.eval, context.unwrap)
    validate_params(PLUGIN.schema, prepared, 'browserSteps')
    return PLUGIN.run(prepared, context), context


def sign_in(user='{name}', secret='SHOP_PASSWORD'):
    return [
        {'do': 'click', 'selector': '#signin'},
        {'do': 'waitForUrl', 'url': '**/login'},
        {'do': 'fill', 'selector': '#user', 'value': user},
        {'do': 'fill', 'selector': '#password', 'secret': secret},
        {'do': 'select', 'selector': '#team', 'value': 'Bravo'},
        {'do': 'check', 'selector': '#remember'},
        {'do': 'click', 'selector': 'role=button[name="Sign in"]'},
        {'do': 'expectText', 'selector': '#welcome', 'text': 'Welcome'},
        {'do': 'extract', 'selector': '#welcome', 'name': 'greeting'},
        {'do': 'extract', 'selector': '#team', 'name': 'team'},
        {'do': 'extract', 'selector': '#remember', 'name': 'remember'},
    ]


def test_signs_in_with_a_secret_and_extracts_to_variables(site, tmp_path):
    result, context = run({'url': site + '/', 'steps': sign_in()}, state={'name': 'Ada'},
                          secrets={'SHOP_PASSWORD': 'hunter2'}, run_folder=str(tmp_path))
    assert result.succeeded, result.summary
    assert result.variables == {'greeting': 'Welcome, Ada', 'team': 'team b', 'remember': 'remembered'}
    assert result.output['title'] == 'Signed in' and result.output['completed'] == 11
    assert result.fields['url'] == site + '/login' and result.fields['extracted'] == ['greeting', 'remember', 'team']
    logged = '\n'.join(context.lines)
    assert 'hunter2' not in logged and 'secret SHOP_PASSWORD' in logged
    assert not list(tmp_path.glob('*.png'))  # screenshot onFailure: none on a pass


def test_a_wrong_password_is_a_failure_with_a_screenshot(site, tmp_path):
    result, context = run({'url': site + '/', 'steps': sign_in(), 'stepTimeoutSeconds': 2},
                          state={'name': 'Ada'}, secrets={'SHOP_PASSWORD': 'wrong'}, run_folder=str(tmp_path))
    assert not result.succeeded
    assert 'step 8 (expectText)' in result.summary and "no element '#welcome'" in result.summary
    assert result.fields['completed'] == 7
    assert len(list(tmp_path.glob('*-browserSteps-end.png'))) == 1


def test_a_session_carries_the_cookie_and_the_page_to_the_next_action(site):
    first, _ = run({'url': site + '/', 'steps': sign_in(), 'session': 'shop'}, state={'name': 'Ada'},
                   secrets={'SHOP_PASSWORD': 'hunter2'})
    assert first.succeeded
    # No url: the session's last page. Then a page that needs the cookie.
    second, _ = run({'steps': [{'do': 'evaluate', 'script': 'location.pathname', 'name': 'where'},
                               {'do': 'goto', 'url': '/account'},
                               {'do': 'extract', 'selector': '#welcome', 'name': 'welcome'}], 'session': 'shop'})
    assert second.succeeded, second.summary
    assert second.variables == {'where': '/login', 'welcome': 'Welcome back'}
    # Without the session, /account sends the browser to sign in.
    third, _ = run({'url': site + '/account', 'steps': [{'do': 'evaluate', 'script': 'location.pathname',
                                                         'name': 'where'}]})
    assert third.variables == {'where': '/login'}


def test_extract_all_attributes_values_and_html(site):
    result, _ = run({'url': site + '/list', 'steps': [
        {'do': 'extractAll', 'selector': 'li.order', 'name': 'orders'},
        {'do': 'extractAll', 'selector': 'li.order', 'name': 'ids', 'attribute': 'data-id'},
        {'do': 'extract', 'selector': '#qty', 'name': 'qty', 'attribute': 'value'},
        {'do': 'evaluate', 'script': 'document.querySelectorAll("li").length', 'name': 'count'},
        {'do': 'extractAll', 'selector': 'li.missing', 'name': 'none', 'wait': False},
    ]})
    assert result.succeeded, result.summary
    assert result.variables['orders'][0] == 'Order 17: shipped' and result.variables['ids'] == ['17', '18', '19']
    assert result.variables['qty'] == '3' and result.variables['count'] == 3 and result.variables['none'] == []


def test_it_waits_for_an_element_that_appears_late(site):
    result, _ = run({'url': site + '/late', 'steps': [{'do': 'waitFor', 'selector': '#ready'},
                                                      {'do': 'expectText', 'selector': '#box', 'text': 'ready now'}]})
    assert result.succeeded, result.summary


def test_a_step_that_times_out_is_a_failure(site):
    result, _ = run({'url': site + '/late', 'stepTimeoutSeconds': 0.3,
                     'steps': [{'do': 'click', 'selector': '#never'}]})
    assert not result.succeeded and result.summary.startswith('step 1 (click) timed out')


def test_an_http_error_page_is_a_failure(site):
    result, _ = run({'url': site + '/nowhere', 'steps': []})
    assert not result.succeeded and 'step 0 (goto) answered HTTP 404' in result.summary
    result, _ = run({'steps': [{'do': 'goto', 'url': site + '/nowhere', 'allowErrorStatus': True}]})
    assert result.succeeded


def test_keys_type_and_press(site):
    result, _ = run({'url': site + '/keys', 'steps': [
        {'do': 'type', 'selector': '#k', 'value': 'abc'},
        {'do': 'press', 'selector': '#k', 'key': 'Backspace'},
        {'do': 'extract', 'selector': '#out', 'name': 'out'}]})
    assert result.variables['out'] == 'typed ab'


def test_page_script_errors_are_recorded(site, tmp_path):
    result, _ = run({'url': site + '/broken', 'steps': [], 'screenshot': 'always'}, run_folder=str(tmp_path))
    assert result.succeeded and 'page script broke' in result.fields['page_errors'][0]
    assert len(list(tmp_path.glob('*-browserSteps-end.png'))) == 1


def test_a_screenshot_step_writes_a_png(site, tmp_path):
    result, _ = run({'url': site + '/list', 'steps': [{'do': 'screenshot', 'name': 'orders', 'selector': 'ul'}]},
                    run_folder=str(tmp_path))
    assert result.succeeded
    png = list(tmp_path.glob('*-browserSteps-orders.png'))
    assert len(png) == 1 and png[0].read_bytes()[:8] == b'\x89PNG\r\n\x1a\n'


def test_steps_given_as_json_text_from_the_editor(site):
    steps = json.dumps([{'do': 'extract', 'selector': 'h1', 'name': 'heading'}])
    result, _ = run({'url': site + '/', 'steps': steps})
    assert result.variables == {'heading': 'Shop'}


@pytest.mark.parametrize('steps,message', [
    ([{'do': 'teleport'}], 'step 1: "do" must be one of'),
    ([{'do': 'click'}], 'step 1 (click) needs a selector'),
    ([{'do': 'fill', 'selector': '#a'}], 'needs one of value and secret'),
    ([{'do': 'fill', 'selector': '#a', 'value': 'x', 'secret': 'Y'}], 'needs one of value and secret'),
    ([{'do': 'extract', 'selector': 'h1'}], 'needs a name'),
    ([{'do': 'goto', 'url': '/'}, {'do': 'wait'}], 'step 2 (wait) needs ms'),
])
def test_a_wrong_step_list_ends_the_run(steps, message):
    with pytest.raises(BrowserStepsError, match=re.escape(message)):
        check_steps(steps)


def test_a_browser_that_will_not_start_names_the_fix(monkeypatch):
    monkeypatch.setenv(module.EXECUTABLE_ENV, '/nonexistent/chrome')
    with pytest.raises(BrowserStepsError, match='playwright install chromium'):
        run({'url': 'about:blank', 'steps': []})


def test_shown_url_drops_the_query():
    assert module._shown_url('https://example.test/cb?code=abc#x') == 'https://example.test/cb'


# ---------------------------------------------------------------- in a script


def test_the_plugin_is_found_by_its_entry_point(monkeypatch):
    monkeypatch.setenv(engine_plugins.ALLOWED_ENV, 'browserSteps')
    engine_plugins.reset()
    info = engine_plugins.discover(refresh=True)['browserSteps']
    assert info.distribution == 'screenplan-playwright' and info.license == 'Apache-2.0'


def write_script(folder, actions, inputs=(), outputs=()):
    folder.mkdir(parents=True)
    props = {'targetSystem': 'none', 'width': None, 'height': None, 'scriptMode': 'train', 'deploymentToLibrary': False,
             'scriptReference': {'actionName': 'scriptReference', 'actionGroup': 0, 'childGroups': [], 'parentGroups': [],
                                 'actionData': {'targetSystem': 'none', 'scriptName': folder.name, 'scriptAttributes': [],
                                                'branchingBehavior': 'firstMatch', 'actionOrder': 'sequential',
                                                'scriptMaxActionAttempts': '3', 'onOutOfActionAttempts': 'returnFailure',
                                                'runMode': 'run', 'libraryScript': False, 'postActionDelay': '0'}}}
    (folder / 'actionRows.json').write_text(json.dumps([{'actions': actions, 'actionRowIndex': 0, 'rowID': 0}]))
    (folder / 'props.json').write_text(json.dumps(props))
    (folder / 'inputs.json').write_text(json.dumps([[name, value, True] for name, value in inputs]))
    (folder / 'outputs.json').write_text(json.dumps([[name, '', True] for name in outputs]))


def action(group, name, data, children=()):
    return {'actionName': name, 'actionGroup': group, 'actionLabel': None, 'rowIndex': 0, 'actionIndex': group - 1,
            'childGroups': [{'srcGroup': group, 'destGroup': c, 'destRowIndex': 0, 'destActionIndex': c - 1,
                             'type': 'firstMatch'} for c in children],
            'parentGroups': [], 'actionData': dict(data, postActionDelay='')}


def steps_action(group, params, children=()):
    return action(group, 'pluginAction', {'plugin': 'browserSteps', 'targetSystem': 'none', 'outputVarName': 'page',
                                          'params': params, 'pluginSchema': None, 'pluginVersion': ''}, children)


def assignment(group, name, expression):
    return action(group, 'variableAssignment', {'targetSystem': 'none', 'outputVarName': name,
                                                'inputExpression': expression, 'inputParser': 'eval',
                                                'setIfNull': False})


def run_cli(tmp_path, folder, env_extra=None):
    env = dict(os.environ, PYTHONUTF8='1', PIKVM_LIB_LOG_FILE=os.devnull, NO_PROXY='127.0.0.1,localhost')
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH', engine_plugins.ALLOWED_ENV):
        env.pop(name, None)
    env.update(env_extra or {})
    completed = subprocess.run(
        [sys.executable, '-m', 'ScriptEngine.cli', 'run', str(folder), '--allow-plugin', 'browserSteps', '--json',
         '--data-root', str(tmp_path / 'data')],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding='utf-8', timeout=300,
        stdin=subprocess.DEVNULL)
    try:
        return completed, json.loads(completed.stdout)
    except ValueError:
        raise AssertionError(completed.stdout[-2000:] + completed.stderr[-3000:])


def test_in_a_script_with_a_secret_from_the_engine(site, tmp_path):
    script = tmp_path / 'scripts' / 'SignIn'
    write_script(script, [
        steps_action(1, {'url': '{base_url}/', 'steps': sign_in(user='{user}')}, children=[2]),
        assignment(2, 'greeting_out', "page['values']['greeting']"),
    ], inputs=[('base_url', json.dumps(site)), ('user', '"Ada"')], outputs=['greeting_out', 'team'])
    completed, result = run_cli(tmp_path, script, {'SCREENPLAN_SECRET_SHOP_PASSWORD': 'hunter2'})
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['greeting_out']['value'] == 'Welcome, Ada'
    assert result['outputs']['team']['value'] == 'team b'
    run_folder = Path(result['runFolder'])
    recorded = json.loads(next(run_folder.rglob('*-pluginAction-1-result.json')).read_text())
    assert recorded['fields']['result']['completed'] == 11
    for path in run_folder.rglob('*'):
        if path.is_file() and path.suffix != '.png':
            assert b'hunter2' not in path.read_bytes(), path
    assert 'hunter2' not in completed.stdout + completed.stderr


def test_in_a_script_a_failed_page_falls_back_to_the_sibling(site, tmp_path):
    script = tmp_path / 'scripts' / 'FallBack'
    write_script(script, [
        steps_action(1, {'url': site + '/late', 'stepTimeoutSeconds': 0.3,
                         'steps': [{'do': 'click', 'selector': '#never'}]}),
        assignment(2, 'used', "'the other way'"),
    ], outputs=['used'])
    completed, result = run_cli(tmp_path, script)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['used']['value'] == 'the other way'

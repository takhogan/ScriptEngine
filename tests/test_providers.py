# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""providers.py: the local provider set used with no controller (A3)."""
import pytest

from ScriptEngine import providers
from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.common.run_stops import UserInputRequired
import ScriptEngine.helpers.user_prompt_helper as user_prompt_helper_mod
from ScriptEngine.helpers.user_prompt_helper import TerminalPromptHelper, UserPromptHelper


from ScriptEngine.secrets_store import MemoryKeychain, Namespace, NoKeychain, SecretsStore

NAMESPACE = Namespace('screenplan:venv:0000000000000000', '/venvs/a', 'venv')


class BrokenKeychain(MemoryKeychain):
    def get(self, namespace, name):
        raise RuntimeError('no backend')

    set = get


def local(environ=None, keychain=None):
    keychain = MemoryKeychain() if keychain is None else keychain
    environ = {} if environ is None else environ
    return providers.LocalSecretsProvider(environ, SecretsStore(NAMESPACE, keychain, environ)), keychain


class FakeActionLog:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class FakeLogger:
    def log(self, *args, **kwargs):
        pass

    def get_action_log(self):
        return FakeActionLog()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(user_prompt_helper_mod, 'script_logger', FakeLogger())


def test_secret_env_names():
    assert providers.secret_env_name('api-key') == 'SCREENPLAN_SECRET_API_KEY'
    assert providers.secret_env_name('Mail.Password 2') == 'SCREENPLAN_SECRET_MAIL_PASSWORD_2'


def test_the_keychain_comes_before_the_environment():
    keychain = MemoryKeychain()
    keychain.set(NAMESPACE.name, 'token', 'from-keychain')
    provider, _ = local({'SCREENPLAN_SECRET_TOKEN': 'from-env'}, keychain)
    assert provider.get_secret('token') == 'from-keychain'


def test_the_environment_answers_when_the_keychain_has_nothing_or_breaks():
    environ = {'SCREENPLAN_SECRET_TOKEN': 'from-env'}
    assert local(environ)[0].get_secret('token') == 'from-env'
    assert local(environ, BrokenKeychain())[0].get_secret('token') == 'from-env'
    assert local(environ, NoKeychain('none here'))[0].get_secret('token') == 'from-env'


def test_a_missing_secret_is_unavailable_and_says_where_it_looked():
    with pytest.raises(providers.SecretUnavailable, match='SCREENPLAN_SECRET_TOKEN'):
        local()[0].get_secret('token')


def test_update_writes_the_keychain_with_the_venv_in_the_comment():
    provider, keychain = local()
    provider.update_secret('token', 'v')
    assert keychain.items[(NAMESPACE.name, 'token')]['value'] == 'v'
    assert keychain.items[(NAMESPACE.name, 'token')]['comment'] == '/venvs/a'
    with pytest.raises(providers.SecretUnavailable, match='needs a keychain'):
        local(keychain=NoKeychain('a container'))[0].update_secret('token', 'v')


def test_the_controller_set_is_selected_by_attached_mode():
    assert isinstance(providers.prompt_helper(False), TerminalPromptHelper)
    assert providers.ControllerSecretsProvider(api_client=object()).name == 'controller'
    assert isinstance(providers.secrets_provider(False), providers.LocalSecretsProvider)


def prompt_action(prompt_type='text', default=''):
    return {'actionName': 'userPromptAction', 'actionGroup': 5, 'actionData': {
        'promptMessage': "'Code?'", 'promptType': prompt_type, 'defaultValue': default, 'outputVarName': 'answer'}}


def test_no_terminal_stops_with_needs_user():
    helper = TerminalPromptHelper(interactive=lambda: False)
    with pytest.raises(UserInputRequired) as stop:
        helper.handle_action(prompt_action(), {}, 'Script')
    assert stop.value.to_dict() == {'status': 'NEEDS_USER', 'script': None, 'action': 'userPromptAction-5',
                                    'message': 'Code?', 'promptType': 'text'}


def test_a_terminal_answer_is_stored():
    written = []
    helper = TerminalPromptHelper(interactive=lambda: True, read_line=lambda: '1234\n', write=written.append)
    status, state = helper.handle_action(prompt_action(), {}, 'Script')
    assert status == ScriptExecutionState.SUCCESS
    assert state['answer'] == '1234'
    assert 'Code?' in written[0]


@pytest.mark.parametrize('line, expected', [('y\n', True), ('no\n', False), ('ok\n', True)])
def test_terminal_choices(line, expected):
    helper = TerminalPromptHelper(interactive=lambda: True, read_line=lambda: line, write=lambda text: None)
    status, state = helper.handle_action(prompt_action('yesno'), {}, 'Script')
    assert state['answer'] is expected
    assert status == (ScriptExecutionState.SUCCESS if expected else ScriptExecutionState.FAILURE)


def test_an_empty_line_takes_the_default():
    helper = TerminalPromptHelper(interactive=lambda: True, read_line=lambda: '\n', write=lambda text: None)
    status, state = helper.handle_action(prompt_action(default="'abc'"), {}, 'Script')
    assert (status, state['answer']) == (ScriptExecutionState.SUCCESS, 'abc')


def test_the_controller_prompt_helper_is_unchanged():
    assert issubclass(TerminalPromptHelper, UserPromptHelper)

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""providers.py: the local provider set used with no controller (A3)."""
import pytest

from ScriptEngine import providers
from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.common.run_stops import UserInputRequired
import ScriptEngine.helpers.user_prompt_helper as user_prompt_helper_mod
from ScriptEngine.helpers.user_prompt_helper import TerminalPromptHelper, UserPromptHelper


class FakeKeyring:
    def __init__(self, stored=None, broken=False):
        self.stored = dict(stored or {})
        self.broken = broken

    def get_password(self, service, name):
        if self.broken:
            raise RuntimeError('no backend')
        return self.stored.get((service, name))

    def set_password(self, service, name, value):
        if self.broken:
            raise RuntimeError('no backend')
        self.stored[(service, name)] = value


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


def test_keyring_comes_before_the_environment():
    provider = providers.LocalSecretsProvider(
        environ={'SCREENPLAN_SECRET_TOKEN': 'from-env'},
        keyring_module=FakeKeyring({('screenplan', 'token'): 'from-keyring'}))
    assert provider.get_secret('token') == 'from-keyring'


def test_the_environment_answers_when_keyring_has_nothing_or_breaks():
    environ = {'SCREENPLAN_SECRET_TOKEN': 'from-env'}
    assert providers.LocalSecretsProvider(environ, FakeKeyring()).get_secret('token') == 'from-env'
    assert providers.LocalSecretsProvider(environ, FakeKeyring(broken=True)).get_secret('token') == 'from-env'


def test_a_missing_secret_is_unavailable():
    with pytest.raises(providers.SecretUnavailable):
        providers.LocalSecretsProvider({}, FakeKeyring()).get_secret('token')


def test_update_writes_the_keychain():
    keyring = FakeKeyring()
    providers.LocalSecretsProvider({}, keyring).update_secret('token', 'v')
    assert keyring.stored == {('screenplan', 'token'): 'v'}
    with pytest.raises(providers.SecretUnavailable):
        providers.LocalSecretsProvider({}, FakeKeyring(broken=True)).update_secret('token', 'v')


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

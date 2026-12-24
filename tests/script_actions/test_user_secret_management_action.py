# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
from ScriptEngine.common.enums import ScriptExecutionState
import ScriptEngine.helpers.user_secrets_helper as user_secrets_helper_mod
from ScriptEngine.providers import LocalSecretsProvider
from ScriptEngine.secrets_store import Namespace, NoKeychain, SecretsStore
from conftest import FakeLogger


def local_provider(environ):
    """The local provider on a machine with no keychain."""
    store = SecretsStore(Namespace('screenplan:venv:0000000000000000', None, 'venv'), NoKeychain('no keychain'), environ)
    return LocalSecretsProvider(environ=environ, store=store)


def get_secret_action(name='api-key'):
    return {"actionName": "userSecretManagementAction", "actionGroup": 3, "actionData": {
        "targetSystem": "none", "userSecretActionType": "getSecret", "secretName": name, "outputVarName": "secret"}}


def test_user_secret_management_action_server_absent_reads_the_environment(system_executor, base_context, run_queue, monkeypatch):
    """With no controller, secrets come from the keychain, then SCREENPLAN_SECRET_<NAME>."""
    monkeypatch.setattr(user_secrets_helper_mod, 'script_logger', FakeLogger())
    executor, _, _ = system_executor
    executor.user_secrets_helper.provider = local_provider({'SCREENPLAN_SECRET_API_KEY': 's3cret'})
    _, status, state, _, _, _ = executor.handle_action(get_secret_action(), {}, base_context, run_queue)
    assert status == ScriptExecutionState.SUCCESS
    assert state['secret'].get_value() == 's3cret'
    assert 's3cret' not in repr(state['secret'])


def test_user_secret_management_action_server_absent_missing_secret_fails(system_executor, base_context, run_queue, monkeypatch):
    monkeypatch.setattr(user_secrets_helper_mod, 'script_logger', FakeLogger())
    executor, _, _ = system_executor
    executor.user_secrets_helper.provider = local_provider({})
    _, status, state, _, _, _ = executor.handle_action(get_secret_action(), {}, base_context, run_queue)
    assert status == ScriptExecutionState.FAILURE
    assert 'secret' not in state

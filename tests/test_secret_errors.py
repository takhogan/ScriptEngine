# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Why a getSecret could not read its secret (common/secret_errors.py): the
controller's typed reason is noted, the executor names the script, and the
run folder gets secret_errors.json with names and reasons only. The action
still ends FAILURE."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ScriptEngine.helpers.user_secrets_helper as helper_mod
from ScriptEngine.common import secret_errors, secret_gate
from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.helpers.user_secrets_helper import UserSecretsHelper
from ScriptEngine.providers import ControllerSecretsProvider

SECRET_VALUE = 'Known-Test-Value-8b1f'


class RefusingAPI:
    """The controller answered an error body, as screenplan_api.send_request keeps it."""

    def __init__(self, body):
        self.body = body
        self.last_error_body = None

    def send_request(self, request):
        self.last_error_body = self.body
        return None


class FakeActionLog:
    def __init__(self):
        self.files = {}

    def set_status(self, status):
        pass

    def set_summary(self, summary):
        pass

    def add_post_file(self, file_type, name, text):
        self.files[name] = text


class FakeLogger:
    def __init__(self):
        self.action_log = FakeActionLog()
        self.lines = []

    def log(self, *args, **kwargs):
        self.lines.append(' '.join(str(a) for a in args))

    def get_action_log(self):
        return self.action_log


def get_secret(name='officeLogin'):
    return {
        'actionName': 'userSecretManagementAction', 'actionGroup': 3,
        'actionData': {'userSecretActionType': 'getSecret', 'secretName': name, 'outputVarName': 'pw', 'targetSystem': 'none'},
    }


@pytest.fixture(autouse=True)
def clean():
    secret_errors.reset()
    secret_gate.configure(None)
    yield
    secret_errors.reset()


@pytest.mark.parametrize('reason', ['not-in-store', 'signed-out', 'backend-unreachable', 'decrypt-failed'])
def test_a_typed_reason_is_noted_and_written(monkeypatch, tmp_path, reason):
    logger = FakeLogger()
    monkeypatch.setattr(helper_mod, 'script_logger', logger)
    api = RefusingAPI({'error': 'SECRET_UNREADABLE', 'reason': reason, 'message': 'x'})
    helper = UserSecretsHelper(provider=ControllerSecretsProvider(api_client=api))
    status, state = helper.handle_action(get_secret(), {})
    assert status == ScriptExecutionState.FAILURE
    assert 'pw' not in state
    secret_errors.fill_script('OfficeSignIn')
    assert secret_errors.write(str(tmp_path))
    written = json.loads((tmp_path / 'secret_errors.json').read_text())
    assert written == {'errors': [{'secret': 'officeLogin', 'script': 'OfficeSignIn', 'action': 'userSecretManagementAction-3', 'reason': reason}]}


def test_no_reason_notes_nothing_and_writes_no_file(monkeypatch, tmp_path):
    monkeypatch.setattr(helper_mod, 'script_logger', FakeLogger())
    helper = UserSecretsHelper(provider=ControllerSecretsProvider(api_client=RefusingAPI(None)))
    status, _ = helper.handle_action(get_secret(), {})
    assert status == ScriptExecutionState.FAILURE
    assert secret_errors.errors() == []
    assert not secret_errors.write(str(tmp_path))
    assert not (tmp_path / 'secret_errors.json').exists()


def test_an_unknown_reason_counts_as_backend_unreachable():
    secret_errors.note('x', 'a-1', 'something-else')
    assert secret_errors.errors()[0]['reason'] == 'backend-unreachable'


def test_a_value_in_the_error_body_never_reaches_the_file_or_the_log(monkeypatch, tmp_path):
    logger = FakeLogger()
    monkeypatch.setattr(helper_mod, 'script_logger', logger)
    api = RefusingAPI({'error': 'SECRET_UNREADABLE', 'reason': 'decrypt-failed', 'secret': SECRET_VALUE, 'raw': SECRET_VALUE})
    UserSecretsHelper(provider=ControllerSecretsProvider(api_client=api)).handle_action(get_secret(), {})
    secret_errors.write(str(tmp_path))
    assert SECRET_VALUE not in (tmp_path / 'secret_errors.json').read_text()
    assert all(SECRET_VALUE not in line for line in logger.lines)
    assert all(SECRET_VALUE not in text for text in logger.action_log.files.values())

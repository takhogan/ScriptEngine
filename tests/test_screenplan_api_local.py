# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""ScreenPlanAPI sends its requests through screenplan-client-local-interface."""

import pytest

LocalInterfaceError = pytest.importorskip(
    'screenplan_client_local_interface', reason='needs the [controller] extra').LocalInterfaceError

import ScriptEngine.clients.screenplan_api as api
from ScriptEngine.clients.screenplan_api import ScreenPlanAPI, ScreenPlanAPIRequest


class FakeLocal:
    def __init__(self, answer=None, error=None):
        self.calls = []
        self.answer = answer
        self.error = error

    def request(self, method, path, body=None, files=None):
        self.calls.append((method, path, body, files))
        if self.error:
            raise self.error
        return self.answer


def make_api(local):
    client = ScreenPlanAPI.__new__(ScreenPlanAPI)
    client.local = local
    return client


def test_a_post_goes_to_the_api_path_with_its_payload():
    local = FakeLocal(answer={'ok': True})
    request = ScreenPlanAPIRequest('POST', 'user-secrets/get', {'name': 'x'})
    assert make_api(local).send_request(request) == {'ok': True}
    assert local.calls == [('POST', '/api/user-secrets/get', {'name': 'x'}, None)]


def test_a_get_sends_no_body_and_files_go_up_as_files():
    local = FakeLocal(answer='plain text')
    assert make_api(local).send_request(ScreenPlanAPIRequest('GET', '/status', {'a': 1})) == {'data': 'plain text'}
    files = [('file', ('a.png', b'x', 'image/png'))]
    make_api(local).send_request(ScreenPlanAPIRequest('POST', 'prompt', {'k': 1}, files))
    assert local.calls == [('GET', '/api/status', None, None), ('POST', '/api/prompt', {'k': 1}, files)]


def test_a_refused_request_answers_none():
    local = FakeLocal(error=LocalInterfaceError('409', status=409, body={'error': 'REFUSED'}))
    assert make_api(local).send_request(ScreenPlanAPIRequest('POST', 'x', {})) is None


def test_the_interface_follows_the_engine_data_root(monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'DATA_ROOT', str(tmp_path))
    client = ScreenPlanAPI()
    assert client.local.paths.data_root == str(tmp_path)
    assert client.local.timeout is None

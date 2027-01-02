# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""actions/run/trigger.py, the Action's hosted-runner path: fires a job
trigger with client "GitHub Action", polls its run, and writes the run's
run-result.json and the step's outputs. Against a local stand-in for the door."""
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('action_trigger', Path(__file__).resolve().parents[1] / 'actions' / 'run' / 'trigger.py')
trigger = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trigger)

ID = 'trg_AAAAAAAAAAAAAAAA'
SECRET = 'spt_' + 'x' * 43
RUN = 'trn_RRRRRRRRRRRRRRRRRRRR'


class Door:
    """The remote door's answers: 202 on a fire, then the states in order."""

    def __init__(self, states, fire_status=202, fire_body=None):
        self.states = list(states)
        self.fire_status = fire_status
        self.fire_body = fire_body
        self.requests = []

    def handler(self):
        door = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                door.requests.append(('POST', self.path, dict(self.headers), json.loads(self.rfile.read(length) or b'null')))
                if door.fire_status != 202:
                    return self.answer(door.fire_status, door.fire_body or {})
                self.answer(202, {'runId': RUN, 'status': 'waiting', 'trigger': ID, 'poll': '/api/triggers/{}/runs/{}'.format(ID, RUN)})

            def do_GET(self):
                door.requests.append(('GET', self.path, dict(self.headers), None))
                state = door.states.pop(0) if len(door.states) > 1 else door.states[0]
                self.answer(200, state)

        return Handler


@pytest.fixture
def serve(monkeypatch, tmp_path):
    servers = []

    def start(door):
        server = ThreadingHTTPServer(('127.0.0.1', 0), door.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        output = tmp_path / 'github_output'
        monkeypatch.setenv('GITHUB_OUTPUT', str(output))
        monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
        monkeypatch.setenv('SP_TRIGGER', ID)
        monkeypatch.setenv('SP_TRIGGER_SECRET', SECRET)
        monkeypatch.setenv('SP_TRIGGER_URL', 'http://127.0.0.1:{}'.format(server.server_address[1]))
        monkeypatch.setenv('SP_TIMEOUT', '30')
        monkeypatch.setattr(trigger.time, 'sleep', lambda seconds: None)
        return output

    yield start
    for server in servers:
        server.shutdown()


def outputs(path):
    text = path.read_text()
    found = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        name, _, delimiter = lines[i].partition('<<')
        value = []
        i += 1
        while lines[i] != delimiter:
            value.append(lines[i])
            i += 1
        found[name] = '\n'.join(value)
        i += 1
    return found


def test_fires_as_the_github_action_and_writes_the_result(serve, tmp_path, monkeypatch):
    result = {'status': 'passed', 'script': {'name': 'MonthlyReport'}, 'outputs': {'total': {'value': 3}},
              'startedBy': 'GitHub Action'}
    door = Door([{'status': 'collected'}, {'status': 'running'}, {'status': 'ended', 'hostRunId': '1001', 'result': result}])
    output = serve(door)
    monkeypatch.setenv('SP_INPUTS_JSON', '{"month": "2026-12", "count": 2, "dry": true}')
    out = tmp_path / 'out'
    assert trigger.main(str(out)) == 0
    method, path, headers, body = door.requests[0]
    assert (method, path) == ('POST', '/api/triggers/' + ID)
    assert headers['Authorization'] == 'Bearer ' + SECRET
    # Inputs go as the JSON values they are: the host never evaluates them.
    assert body == {'inputs': {'month': '2026-12', 'count': 2, 'dry': True}, 'client': 'GitHub Action'}
    assert json.loads((out / 'run-result.json').read_text()) == result
    found = outputs(output)
    assert found['status'] == 'passed'
    assert found['exit-code'] == '0'
    assert found['run-id'] == RUN
    assert json.loads(found['outputs']) == {'total': 3}
    assert SECRET not in (tmp_path / 'summary.md').read_text()


def test_a_run_that_failed_exits_1(serve, tmp_path):
    output = serve(Door([{'status': 'ended', 'result': {'status': 'failed', 'outputs': {}}}]))
    assert trigger.main(str(tmp_path / 'out')) == 1
    assert outputs(output)['status'] == 'failed'


def test_a_refused_fire_or_run_exits_2(serve, tmp_path):
    output = serve(Door([], fire_status=429, fire_body={'error': 'RATE_LIMITED', 'message': 'its limit'}))
    assert trigger.main(str(tmp_path / 'out')) == 2
    assert outputs(output)['exit-code'] == '2'
    assert 'RATE_LIMITED' in (tmp_path / 'summary.md').read_text()

    serve(Door([{'status': 'refused', 'error': {'code': 'TRIGGER_UNCHECKED', 'message': 'not checked for a day'}}]))
    assert trigger.main(str(tmp_path / 'out2')) == 2
    assert 'TRIGGER_UNCHECKED' in (tmp_path / 'summary.md').read_text()


def test_bad_settings_are_refused_before_any_request(monkeypatch, tmp_path):
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'o'))
    monkeypatch.setenv('SP_TRIGGER', 'not-an-id')
    monkeypatch.setenv('SP_TRIGGER_SECRET', SECRET)
    assert trigger.main(str(tmp_path / 'out')) == 2
    monkeypatch.setenv('SP_TRIGGER', ID)
    monkeypatch.setenv('SP_TRIGGER_URL', 'http://example.com')
    assert trigger.main(str(tmp_path / 'out')) == 2
    monkeypatch.setenv('SP_TRIGGER_URL', 'https://screenplan.io')
    monkeypatch.setenv('SP_TRIGGER_SECRET', '')
    assert trigger.main(str(tmp_path / 'out')) == 2


def test_the_secret_is_masked_on_github_and_never_printed_elsewhere(serve, tmp_path, monkeypatch, capsys):
    # The Phase 2 test: run outside GitHub, the script printed
    # "::add-mask::<secret>", which only GitHub's runner hides.
    done = Door([{'status': 'ended', 'result': {'status': 'passed', 'outputs': {}}}])
    serve(done)
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    assert trigger.main(str(tmp_path / 'out')) == 0
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err

    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    assert trigger.main(str(tmp_path / 'out2')) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines().count('::add-mask::' + SECRET) == 1
    assert (captured.out + captured.err).count(SECRET) == 1

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The Action's hosted-runner path: fire a ScreenPlan job trigger and wait for its run.

    python trigger.py OUT_DIR

A trigger runs one script or tool on one ScreenPlan host with one device
mapping (workspace docs/specs/job-triggers.md). This fires it with
`client: "GitHub Action"`, so the run shows as "started by: GitHub Action",
polls the run until it ends, and writes its run-result.json to OUT_DIR. The
run folder stays on the host. Standard library only: no venv needed.

Environment: SP_TRIGGER (the trigger's id), SP_TRIGGER_SECRET, SP_TRIGGER_URL
(the door: https://screenplan.io, or a host's own https://127.0.0.1:3849),
SP_TRIGGER_CA (a CA file for that door's certificate), SP_INPUTS or
SP_INPUTS_JSON (literals, sent as Python expressions), SP_TIMEOUT (seconds),
SP_POLL_SECONDS.

Exit code: 0 for a run that passed, 1 for one that ended otherwise, 2 when
the trigger refused it or no result came in time. The secret is never printed:
on GitHub (GITHUB_ACTIONS=true) it is only registered with the runner's log
mask (`::add-mask::`), which GitHub hides, and anywhere else not at all.
"""
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid

CLIENT = 'GitHub Action'
TRIGGER_ID = re.compile(r'^trg_[A-Za-z0-9]{16}$')
DONE = ('ended', 'refused', 'expired')


def mask(secret):
    """Registers the secret with GitHub's log mask, on GitHub only.

    `::add-mask::` is a workflow command: GitHub's runner reads it and hides the
    value in every later log line. Run anywhere else (a shell, another CI) the
    line is just printed, secret and all.
    """
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print('::add-mask::' + secret)


def write_output(name, value):
    path = os.environ.get('GITHUB_OUTPUT')
    if not path:
        print('{}={}'.format(name, value))
        return
    delimiter = 'EOF_' + uuid.uuid4().hex
    with open(path, 'a', encoding='utf-8') as output:
        output.write('{}<<{}\n{}\n{}\n'.format(name, delimiter, value, delimiter))


def write_summary(lines):
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as summary:
            summary.write('\n'.join(lines) + '\n')


def as_expression(value):
    """A JSON literal as the Python expression a trigger input is (repr parses back to the value)."""
    return repr(value)


def read_inputs():
    path = os.environ.get('SP_INPUTS') or ''
    text = os.environ.get('SP_INPUTS_JSON') or ''
    if path:
        with open(os.path.join(os.environ.get('GITHUB_WORKSPACE', '.'), path), encoding='utf-8') as source:
            text = source.read()
    if not text.strip():
        return {}
    values = json.loads(text)
    if not isinstance(values, dict):
        raise ValueError('inputs is a JSON object of {input name: value}')
    return {str(name): as_expression(value) for name, value in values.items()}


class Door:
    def __init__(self, base, secret, ca=None):
        self.base = base.rstrip('/')
        self.secret = secret
        self.context = ssl.create_default_context(cafile=ca) if ca else None

    def call(self, method, path, body=None):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method, headers={
            'Authorization': 'Bearer ' + self.secret,
            'Content-Type': 'application/json',
            'User-Agent': 'ScreenPlan-GitHub-Action/1',
            'X-ScreenPlan-Client': CLIENT,
        })
        try:
            with urllib.request.urlopen(request, timeout=30, context=self.context) as response:
                return response.status, json.loads(response.read() or b'null')
        except urllib.error.HTTPError as error:
            try:
                answer = json.loads(error.read() or b'null')
            except ValueError:
                answer = None
            return error.code, answer


def fail(message, out_dir=None):
    print('::error title=ScreenPlan trigger::{}'.format(message))
    write_output('status', '')
    write_output('exit-code', '2')
    write_output('out-dir', out_dir or '')
    write_summary(['### ScreenPlan trigger did not run', '', message])
    return 2


def main(out_dir):
    trigger = (os.environ.get('SP_TRIGGER') or '').strip()
    secret = (os.environ.get('SP_TRIGGER_SECRET') or '').strip()
    base = (os.environ.get('SP_TRIGGER_URL') or 'https://screenplan.io').strip()
    timeout = float(os.environ.get('SP_TIMEOUT') or 1800)
    poll = max(2.0, float(os.environ.get('SP_POLL_SECONDS') or 5))
    if not TRIGGER_ID.match(trigger):
        return fail('trigger is a trigger id, trg_ and 16 letters or digits (Manage → Triggers in the studio)')
    if not secret:
        return fail('trigger-secret is empty: give it from a GitHub secret')
    mask(secret)
    if not base.startswith('https://') and not re.match(r'^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$', base):
        return fail('trigger-url is https://, or http:// to this machine')
    try:
        inputs = read_inputs()
    except (OSError, ValueError) as error:
        return fail('the inputs could not be read: {}'.format(error))
    door = Door(base, secret, os.environ.get('SP_TRIGGER_CA') or None)

    try:
        status, answer = door.call('POST', '/api/triggers/' + trigger, {'inputs': inputs, 'client': CLIENT})
    except (urllib.error.URLError, OSError) as error:
        return fail('{} could not be reached: {}'.format(base, error))
    if status != 202 or not isinstance(answer, dict) or not answer.get('runId'):
        detail = answer if isinstance(answer, dict) else {}
        return fail('the trigger refused the run: HTTP {} {} {}'.format(status, detail.get('error', ''), detail.get('message', '')).strip())
    run_id = answer['runId']
    poll_path = answer.get('poll') or '/api/triggers/{}/runs/{}'.format(trigger, run_id)
    write_output('run-id', run_id)
    print('ScreenPlan: {} queued run {} on its host; waiting up to {:.0f} s'.format(trigger, run_id, timeout))

    deadline = time.monotonic() + timeout + 120
    state = answer
    last = None
    while time.monotonic() < deadline:
        time.sleep(poll)
        try:
            code, read = door.call('GET', poll_path)
        except (urllib.error.URLError, OSError) as error:
            print('ScreenPlan: the run could not be read ({}); trying again'.format(error))
            continue
        if code >= 500 or code == 429:
            continue
        if code != 200 or not isinstance(read, dict):
            return fail('the run could not be read: HTTP {} {}'.format(code, (read or {}).get('message', '') if isinstance(read, dict) else ''))
        state = read
        if state.get('status') != last:
            last = state.get('status')
            print('ScreenPlan: run {} is {}'.format(run_id, last))
        if last in DONE:
            break
    else:
        return fail('run {} had not ended after {:.0f} s; it may still be running on its host'.format(run_id, timeout))

    if state.get('status') != 'ended' or not isinstance(state.get('result'), dict):
        error = state.get('error') or {}
        return fail('run {} was {}: {} {}'.format(run_id, state.get('status'), error.get('code', ''), error.get('message', '')).strip())

    result = state['result']
    os.makedirs(out_dir, exist_ok=True)
    result_path = os.path.join(out_dir, 'run-result.json')
    with open(result_path, 'w', encoding='utf-8') as result_file:
        json.dump(result, result_file, indent=2)
    exit_code = 0 if result.get('status') == 'passed' else 1
    write_output('status', result.get('status', ''))
    write_output('exit-code', str(exit_code))
    write_output('run-result', result_path)
    write_output('run-folder', '')
    write_output('out-dir', out_dir)
    write_output('outputs', json.dumps({k: (v or {}).get('value') for k, v in (result.get('outputs') or {}).items()}))
    error = result.get('error') or {}
    lines = ['### ScreenPlan run: {} `{}`'.format((result.get('script') or {}).get('name'), result.get('status')), '',
             '| | |', '|---|---|',
             '| trigger | {} |'.format(trigger),
             '| run | {} (host run {}) |'.format(run_id, state.get('hostRunId')),
             '| host | {} |'.format(result.get('host') or state.get('host') or ''),
             '| devices | {} |'.format(', '.join('{}={}'.format(k, v) for k, v in (result.get('devices') or {}).items()))]
    if error:
        lines.append('| error | {}: {} |'.format(error.get('code'), str(error.get('message')).replace('|', '\\|')))
    lines += ['', 'The run folder stays on its host; run-result.json is in the artifact.']
    write_summary(lines)
    return exit_code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))

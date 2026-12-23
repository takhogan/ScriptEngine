# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""`screenplan run` (ScriptEngine/cli.py) end to end, in a subprocess with no
display: run-result.json, --json, the exit codes, and scriptReference
resolving a script folder's siblings first (A4, A5)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ENGINE_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ENGINE_ROOT / 'examples' / 'Example'


def run_cli(tmp_path, *args, stdin=subprocess.DEVNULL):
    env = dict(os.environ, PYTHONPATH=str(ENGINE_ROOT), PYTHONUTF8='1', PIKVM_LIB_LOG_FILE=os.devnull)
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH'):
        env.pop(name, None)
    completed = subprocess.run(
        [sys.executable, '-m', 'ScriptEngine.cli', 'run', *[str(a) for a in args], '--json',
         '--data-root', str(tmp_path / 'data')],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding='utf-8', timeout=240, stdin=stdin)
    return completed


def result_of(completed):
    try:
        result = json.loads(completed.stdout)
    except ValueError:
        raise AssertionError('stdout is not run-result.json:\n' + completed.stdout[-2000:] + completed.stderr[-3000:])
    on_disk = json.loads((Path(result['runFolder']) / 'run-result.json').read_text(encoding='utf-8'))
    assert on_disk == result
    assert completed.returncode == result['exitCode'], completed.stderr[-3000:]
    validate = schema_validator()
    if validate is not None:
        validate(result)
    return result


def schema_validator():
    """screenplan-contracts' validate_run_result (0.2 and later), or None."""
    try:
        from screenplan_contracts import validate_run_result
    except ImportError:
        return None
    return validate_run_result


def action(group, name, data, children=()):
    return {'actionName': name, 'actionGroup': group, 'actionLabel': None, 'rowIndex': 0, 'actionIndex': group - 1,
            'childGroups': [{'srcGroup': group, 'destGroup': c, 'destRowIndex': 0, 'destActionIndex': c - 1,
                             'type': 'firstMatch'} for c in children],
            'parentGroups': [], 'actionData': dict(data, postActionDelay='')}


def write_script(folder, actions, outputs=(), inputs=()):
    folder.mkdir(parents=True)
    props = {'targetSystem': 'none', 'width': None, 'height': None, 'scriptMode': 'train', 'deploymentToLibrary': False,
             'scriptReference': {'actionName': 'scriptReference', 'actionGroup': 0, 'childGroups': [], 'parentGroups': [],
                                 'actionData': {'targetSystem': 'none', 'scriptName': folder.name, 'scriptAttributes': [],
                                                'branchingBehavior': 'firstMatch', 'actionOrder': 'sequential',
                                                'scriptMaxActionAttempts': '3', 'onOutOfActionAttempts': 'returnFailure',
                                                'runMode': 'run', 'libraryScript': False, 'postActionDelay': '0'}}}
    (folder / 'actionRows.json').write_text(json.dumps([{'actions': actions, 'actionRowIndex': 0, 'rowID': 0}]))
    (folder / 'props.json').write_text(json.dumps(props))
    (folder / 'inputs.json').write_text(json.dumps([list(i) for i in inputs]))
    (folder / 'outputs.json').write_text(json.dumps([[name, '', True] for name in outputs]))


def assignment(group, name, expression, children=()):
    return action(group, 'variableAssignment', {'targetSystem': 'none', 'outputVarName': name,
                                                'inputExpression': expression, 'inputParser': 'eval',
                                                'setIfNull': False}, children)


def test_the_example_passes_on_a_sim_device(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / 'Example')
    inputs = tmp_path / 'inputs.json'
    inputs.write_text(json.dumps({'greeting': 'from the inputs file'}))
    result = result_of(run_cli(tmp_path, './Example', '--device', 'phone0=sim:./Example/sim', '--inputs', inputs))
    assert result['status'] == 'passed' and result['exitCode'] == 0 and result['error'] is None
    assert result['outputs'] == {'found': {'type': 'json', 'value': True},
                                 'greeting': {'type': 'json', 'value': 'from the inputs file'}}
    assert result['script']['name'] == 'Example'
    assert result['script']['id'] == '00000000-0000-4000-8000-000000000001'
    assert result['startedBy'] == 'cli'
    assert result['devices'] == {'*': 'sim:' + str(tmp_path / 'Example' / 'sim')}
    assert (Path(result['runFolder']) / 'outputs.json').exists()


def test_a_detect_that_finds_nothing_fails_the_run(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / 'Example')
    # Another screen of noise: the template is not on it. (A flat image would
    # not do: normalised matching scores a template against it as a match.)
    blank = tmp_path / 'other.png'
    cv2.imwrite(str(blank), np.random.default_rng(99).integers(0, 255, (200, 120, 3), dtype=np.uint8))
    result = result_of(run_cli(tmp_path, './Example', '--device', 'phone0=file:' + str(blank)))
    assert result['status'] == 'failed' and result['exitCode'] == 1
    assert result['error']['code'] == 'SCRIPT_FAILED'
    assert result['error']['action'] == 'detectObject-1'


def test_a_script_reference_finds_the_folders_siblings_first(tmp_path):
    write_script(tmp_path / 'scripts' / 'Child', [assignment(1, 'child_value', '"from the sibling"')],
                 outputs=['child_value'])
    reference = action(1, 'scriptReference', {
        'targetSystem': 'none', 'scriptName': 'Child', 'scriptAttributes': [], 'branchingBehavior': 'firstMatch',
        'actionOrder': 'sequential', 'scriptMaxActionAttempts': '3', 'onOutOfActionAttempts': 'returnFailure',
        'runMode': 'run', 'libraryScript': True, 'inputs': [], 'outputs': [['child_value', 'child_value', True]],
    }, children=[2])
    write_script(tmp_path / 'scripts' / 'Parent', [reference, assignment(2, 'seen', 'child_value')], outputs=['seen'])
    result = result_of(run_cli(tmp_path, tmp_path / 'scripts' / 'Parent'))
    assert result['status'] == 'passed', result
    assert result['outputs']['seen'] == {'type': 'json', 'value': 'from the sibling'}


def test_a_prompt_with_no_terminal_stops_with_needs_user(tmp_path):
    prompt = action(1, 'userPromptAction', {'targetSystem': 'none', 'promptMethod': 'web', 'promptType': 'text',
                                            'promptMessage': "'Enter the code'", 'defaultValue': '',
                                            'timeoutSeconds': '60', 'outputVarName': 'code'})
    write_script(tmp_path / 'Prompting', [prompt], outputs=['code'])
    completed = run_cli(tmp_path, tmp_path / 'Prompting')
    result = result_of(completed)
    assert result['status'] == 'needs_user' and result['exitCode'] == 4
    assert result['needsUser']['message'] == 'Enter the code'
    assert result['error']['code'] == 'NEEDS_USER'
    assert (Path(result['runFolder']) / 'needs_user.json').exists()
    assert not (Path(result['runFolder']) / 'errors.txt').exists()


def test_a_secret_comes_from_the_environment(tmp_path, monkeypatch):
    get = action(1, 'userSecretManagementAction', {'targetSystem': 'none', 'userSecretActionType': 'getSecret',
                                                   'secretName': 'api-key', 'outputVarName': 'key'}, children=[2])
    write_script(tmp_path / 'Secretive', [get, assignment(2, 'key_length', 'len(key.get_value())')],
                 outputs=['key_length'])
    monkeypatch.setenv('SCREENPLAN_SECRET_API_KEY', 'abcdef')
    # No keychain in a test: keyring's null backend answers nothing.
    monkeypatch.setenv('PYTHON_KEYRING_BACKEND', 'keyring.backends.null.Keyring')
    result = result_of(run_cli(tmp_path, tmp_path / 'Secretive'))
    assert result['status'] == 'passed', result
    assert result['outputs']['key_length'] == {'type': 'json', 'value': 6}


def test_an_unbound_slot_is_device_unavailable(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / 'Example')
    result = result_of(run_cli(tmp_path, './Example'))
    assert result['status'] == 'error' and result['exitCode'] == 6
    assert result['error']['code'] == 'DEVICE_UNAVAILABLE'
    assert 'phone0' in result['error']['message']


def test_an_adb_device_the_host_does_not_know_is_device_unavailable(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / 'Example')
    result = result_of(run_cli(tmp_path, './Example', '--device', 'phone0=adb:emulator-5554'))
    assert result['error']['code'] == 'DEVICE_UNAVAILABLE' and result['exitCode'] == 6


def test_bad_inputs_are_an_invalid_invocation(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / 'Example')
    bad = tmp_path / 'bad.json'
    bad.write_text('[1, 2]')
    completed = run_cli(tmp_path, './Example', '--device', 'phone0=sim:./Example/sim', '--inputs', bad)
    result = json.loads(completed.stdout)
    assert result['error']['code'] == 'INPUT_INVALID' and result['exitCode'] == 2


def test_a_folder_that_is_not_a_script(tmp_path):
    (tmp_path / 'Nothing').mkdir()
    completed = run_cli(tmp_path, tmp_path / 'Nothing')
    assert completed.returncode == 2
    assert 'not a script folder' in completed.stderr


def test_two_sims_are_refused():
    from ScriptEngine.cli import UsageError, device_arguments
    assert device_arguments(['phone0=sim:/p?seed=3&start=a/b']) == ['sim:/p?seed=3&start=a/b']
    assert device_arguments(['phone0=adb:X', 'desktop0=host']) == ['phone0=adb:X', 'desktop0=host']
    with pytest.raises(UsageError):
        device_arguments(['phone0=sim:/a', 'phone1=sim:/b'])
    with pytest.raises(UsageError):
        device_arguments(['phone0=sim:/a', 'desktop0=host'])

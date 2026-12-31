# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Typing on an Android device (adb): every printable ASCII character is
typed, a key that cannot be typed fails the action by its position, and no
key reaches a run's logs.

Each key used to be logged ('ADB CONTROLLER: sending key event KEYCODE_P',
or 'key not found!' and the key), one line a key, so a typed password could
be read back from stdout.txt and global-stdout.txt; a search for the whole
password found none of it. The log test here searches every log file the run
writes, and the engine's stdout, for every run of two or more characters of
the secret, for any keycode or `input` command, and checks that a run typing
another secret of the same length logs the same lines.
"""
import itertools
import os
import re
import stat
import string
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.common.logging import script_action_log as script_action_log_mod
from ScriptEngine.common.logging.script_action_log import ScriptActionLog
from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.helpers.adb_typing import (
    KEY_TO_KEYCODE, adb_key_args, prepare_adb_typed_keys, shell_quote,
)
from ScriptEngine.helpers.device_action_interpreter import DeviceActionInterpreter
from ScriptEngine.helpers.typeable_text import UntypeableTextError
from ScriptEngine.helpers.user_secrets_helper import SecureSecret
from ScriptEngine.managers.adb_device_manager import ADBDeviceManager

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='the fake adb is a shell script')

PRINTABLE = string.ascii_letters + string.digits + string.punctuation + ' '
# Two secrets of one length with no character in common, each holding
# capitals, punctuation, a digit, a quote and the "%s" `input text` reads as
# a space. Their pairs of characters are ones no ordinary log line holds, so
# finding any of them in a log means the secret leaked.
SECRET = "Qz#Vx]Jq'%sK!wY7"
OTHER_SECRET = 'Pb-Hk)Ud"&tR?mN3'
CODE_TO_CHAR = {code: key for key, code in KEY_TO_KEYCODE.items() if len(key) == 1}
CODE_TO_CHAR['KEYCODE_ENTER'] = '\n'


# A fake adb that is the device's shell: it joins what follows `shell` with
# spaces and evaluates it, as adb and the device's sh do, with `input` writing
# what it was given, one call per line.
FAKE_ADB = r'''#!/bin/sh
shift 2
[ "$1" = shell ] || exit 0
shift
input() { printf '%s\t%s\n' "$1" "$2" >> "$TYPED_LOG"; }
eval "$*"
'''


@pytest.fixture
def adb(tmp_path, monkeypatch):
    script = tmp_path / 'adb'
    script.write_text(FAKE_ADB)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    typed_log = tmp_path / 'typed.tsv'
    monkeypatch.setenv('TYPED_LOG', str(typed_log))

    manager = ADBDeviceManager.__new__(ADBDeviceManager)
    manager.adb_path = str(script)
    manager.full_ip = '127.0.0.1:5565'
    manager.dummy_mode = False
    manager.device_init_lock = threading.RLock()
    manager._input_activity_condition = threading.Condition()
    manager._inputs_running = 0
    manager.ensure_device_initialized = lambda *args, **kwargs: None

    def typed():
        """What reached the device, as text."""
        if not typed_log.exists():
            return ''
        out = []
        for line in typed_log.read_text().splitlines():
            command, arg = line.split('\t', 1)
            out.append(CODE_TO_CHAR.get(arg, '<{}>'.format(arg)) if command == 'keyevent' else arg)
        return ''.join(out)

    manager.typed = typed
    return manager


class Controller:
    def __init__(self, device):
        self.device = device

    def get_device_attribute(self, target, name, params=None):
        return getattr(self.device, name)

    def get_device_action(self, target, name, params=None):
        return getattr(self.device, name)


def keyboard(expression, group=3):
    return {'actionName': 'keyboardAction', 'actionGroup': group,
            'actionData': {'keyboardActionType': 'keyPress', 'keyboardExpression': expression, 'targetSystem': 'adb'}}


@pytest.fixture
def run_logger():
    """The run's logger as a run sets it up, at debug: stdout.txt in the run
    folder and every line on stdout (global-stdout.txt), with a real action
    log writing its action-log.json, result and post files."""
    logger = ScriptLogger()
    saved = (logger.log_file_path, logger.log_folder_path, logger.log_level, logger.log_to_stdout,
             logger.action_log, logger.log_header, logger.log_path_prefix)

    def start(folder, action):
        folder = str(folder) + os.sep
        logger.set_log_folder(folder)
        logger.set_log_file_path(folder + 'stdout.txt')
        logger.set_log_level('debug')
        logger.set_log_to_stdout(True)
        logger.set_log_header('00042-keyboardAction-3')
        logger.set_log_path_prefix(folder + '00042-keyboardAction-3-')
        logger.set_action_log(ScriptActionLog(action, folder, '00042-keyboardAction-3', 42))
        return logger.get_action_log()

    yield start
    (logger.log_file_path, logger.log_folder_path, logger.log_level, logger.log_to_stdout,
     logger.action_log, logger.log_header, logger.log_path_prefix) = saved


def drain(logger):
    """Waits for the logger's writer thread and the action log's writer."""
    script_action_log_mod._log_executor.submit(lambda: None).result()
    deadline = time.monotonic() + 5
    while not logger._write_queue.empty() and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.2)


def type_in_a_run(adb, run_logger, capfd, folder, secret):
    folder.mkdir()
    action = keyboard('{password}{enter}')
    action_log = run_logger(folder, action)
    status, _, _ = DeviceActionInterpreter.parse_keyboard_action(
        Controller(adb), action, {'password': SecureSecret(secret)}, {})
    action_log.set_summary(action_log.summary)
    action_log.set_status('SUCCESS')
    drain(ScriptLogger())
    stdout, stderr = capfd.readouterr()
    logs = {'global-stdout.txt': stdout + stderr}
    for path in folder.rglob('*'):
        if path.is_file():
            logs[path.name] = path.read_text(encoding='utf-8', errors='replace')
    return status, logs


def runs_of(secret, shortest=2):
    """Every run of `shortest` or more characters of `secret`."""
    return {secret[i:j] for i, j in itertools.combinations(range(len(secret) + 1), 2) if j - i >= shortest}


def normalized(text, folder):
    text = text.replace(str(folder), '<run>')
    text = re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '<id>', text)
    return re.sub(r'\d+(\.\d+)?', 'N', text)


def test_a_typed_secret_is_in_no_log_of_the_run(adb, run_logger, capfd, tmp_path):
    status, logs = type_in_a_run(adb, run_logger, capfd, tmp_path / 'run', SECRET)
    assert status == ScriptExecutionState.SUCCESS
    assert adb.typed() == SECRET + '\n'
    assert 'stdout.txt' in logs and logs['global-stdout.txt'].strip(), 'the run logged nothing: the test reads the wrong place'
    assert any(name.endswith('-action-log.json') for name in logs)
    everything = '\n'.join(logs.values())
    found = sorted(run for run in runs_of(SECRET) if run in everything)
    assert found == [], 'parts of the secret are in the run logs: {}'.format(found)
    # The keys as sent: a keycode or the command names the key.
    assert 'KEYCODE_' not in everything
    assert 'input text' not in everything and 'input keyevent' not in everything
    assert 'key not found' not in everything


def test_another_secret_of_the_same_length_logs_the_same_lines(adb, run_logger, capfd, tmp_path):
    assert len(SECRET) == len(OTHER_SECRET) and not set(SECRET) & set(OTHER_SECRET)
    _, first = type_in_a_run(adb, run_logger, capfd, tmp_path / 'one', SECRET)
    _, second = type_in_a_run(adb, run_logger, capfd, tmp_path / 'two', OTHER_SECRET)
    assert adb.typed() == SECRET + '\n' + OTHER_SECRET + '\n'
    assert sorted(first) == sorted(second)
    for name in first:
        assert normalized(first[name], tmp_path / 'one') == normalized(second[name], tmp_path / 'two'), name


def test_every_printable_ascii_character_reaches_the_device(adb):
    for char in PRINTABLE:
        assert adb_key_args(char) is not None, repr(char)
    keys, flags = prepare_adb_typed_keys(list(PRINTABLE), [True] * len(PRINTABLE))
    for key in keys:
        adb.key_press(key)
    assert adb.typed() == PRINTABLE


def test_a_mixed_case_password_is_typed_as_it_is(adb, run_logger, capfd, tmp_path):
    folder = tmp_path / 'run'
    folder.mkdir()
    action = keyboard('{user}\t{password}\r\n')
    run_logger(folder, action)
    status, _, _ = DeviceActionInterpreter.parse_keyboard_action(
        Controller(adb), action, {'user': 'Ann.Lee', 'password': SecureSecret('Pa$$ W0rd"\\`!')}, {})
    assert status == ScriptExecutionState.SUCCESS
    # "\r\n" is one Enter.
    assert adb.typed() == 'Ann.Lee\tPa$$ W0rd"\\`!\n'


def test_capitals_and_punctuation_go_as_quoted_text_and_the_rest_as_keycodes():
    assert adb_key_args('a') == ['shell', 'input', 'keyevent', 'KEYCODE_A']
    assert adb_key_args('7') == ['shell', 'input', 'keyevent', 'KEYCODE_7']
    assert adb_key_args(' ') == ['shell', 'input', 'keyevent', 'KEYCODE_SPACE']
    assert adb_key_args('enter') == ['shell', 'input', 'keyevent', 'KEYCODE_ENTER']
    assert adb_key_args('A') == ['shell', 'input', 'text', "'A'"]
    assert adb_key_args("'") == ['shell', 'input', 'text', "''\\'''"]
    assert shell_quote('$(x)') == "'$(x)'"


@pytest.mark.parametrize('keys,secret,position,named', [
    (list('abé'), False, 2, False),
    (list('pässwort'), True, 1, False),
    (['a', 'win', 'b'], False, 1, True),
    (list('ok') + ['\x00'], True, 2, False),
])
def test_a_key_android_cannot_type_fails_by_its_position_and_not_by_itself(keys, secret, position, named):
    with pytest.raises(UntypeableTextError) as refused:
        prepare_adb_typed_keys(keys, [secret] * len(keys))
    message = str(refused.value)
    assert 'position {}'.format(position) in message
    assert ('named key' in message) == named
    assert keys[position] not in message
    assert 'U+' not in message


def test_a_keyboard_action_that_cannot_be_typed_fails_and_types_nothing(adb, monkeypatch):
    import ScriptEngine.helpers.device_action_interpreter as dai_mod

    class ActionLog:
        def __init__(self):
            self.text = ''
            self.summary = None

        def update_result(self, fields):
            pass

        def add_post_file(self, file_type, name, text, *args, **kwargs):
            self.text += text

        def append_post_file(self, file_type, name, text, *args, **kwargs):
            self.text += text

        def set_summary(self, summary):
            self.summary = summary

    action_log = ActionLog()
    lines = []
    monkeypatch.setattr(dai_mod.script_logger, 'get_action_log', lambda: action_log)
    monkeypatch.setattr(dai_mod.script_logger, 'log', lambda *args, **kwargs: lines.append(' '.join(map(str, args))))
    status, _, _ = DeviceActionInterpreter.parse_keyboard_action(
        Controller(adb), keyboard('{password}'), {'password': SecureSecret('Grüße')}, {})
    assert status == ScriptExecutionState.FAILURE
    assert adb.typed() == ''
    assert 'position 2' in action_log.summary
    for text in [action_log.text, action_log.summary] + lines:
        assert 'ü' not in text and 'Grüße' not in text


def test_a_failing_adb_command_names_no_key(adb, monkeypatch):
    lines = []
    import ScriptEngine.managers.adb_device_manager as adb_mod
    monkeypatch.setattr(adb_mod.ScriptLogger, 'get_logger', staticmethod(lambda: type('L', (), {
        'log': staticmethod(lambda *args, **kwargs: lines.append(' '.join(map(str, args))))})()))
    adb.adb_path = '/bin/false'
    with pytest.raises(Exception):
        adb.key_press('Q')
    assert lines and not any("'Q'" in line or 'KEYCODE' in line or 'input text' in line for line in lines)


def test_the_device_controller_logs_no_live_typed_text():
    """The editor's live keyboard (send_keys) is typed text, which can be a
    password typed by hand: its request is logged without it."""
    from ScriptEngine.device_controller import loggable_inputs
    request = ['id-1', 'adb:emulator-5554', 'send_keys', '{"actionData":{"keyboardExpression":"Qz#Vx]Jq"}}']
    shown = loggable_inputs(request)
    assert 'Qz#Vx]Jq' not in ' '.join(shown)
    assert shown[:3] == request[:3]
    click = ['id-2', 'adb:emulator-5554', 'click', '10', '20']
    assert loggable_inputs(click) == click

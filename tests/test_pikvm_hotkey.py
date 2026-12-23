# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A hotkey keyboardAction on a PiKVM: each key down in order, then up in
reverse. The PiKVM manager's hotkey took *keys while the interpreter passes
the keys as one list, so pikvm_lib's keyDown got the list as a key and failed
(TypeError: unhashable type: 'list'): {enter} and {ctrl}a crashed the action.
No key here reaches a real PiKVM: the keyboard is a fake."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.helpers import device_action_interpreter as dai_mod
from ScriptEngine.helpers.device_action_interpreter import DeviceActionInterpreter
from ScriptEngine.helpers.typeable_text import TYPEABLE_CHARACTERS, UntypeableTextError
from ScriptEngine.managers import pikvm_device_manager as pikvm_mod
from ScriptEngine.managers.pikvm_device_manager import PiKVMDeviceManager

from test_keyboard_key_log import FakeActionLog, FakeController, keyboard


class FakeKeyboard:
    """pikvm_lib's PiKVM keyboard calls, recording each key event. Like the
    real keyDown, a key must be one string: a list fails as it did on
    2026-12-03."""

    def __init__(self, fail_on=None):
        self.events = []
        self.fail_on = fail_on

    def _check(self, key):
        if len(key) == 1 and key not in TYPEABLE_CHARACTERS:  # TypeError for a list
            raise ValueError(key)

    def keyDown(self, key):
        self._check(key)
        if key == self.fail_on:
            raise ConnectionError('websocket closed')
        self.events.append(('down', key))

    def keyUp(self, key):
        self._check(key)
        self.events.append(('up', key))

    def hotkey(self, *keys):
        raise AssertionError('the manager presses the keys itself')


def kvm_manager(keyboard_instance):
    manager = PiKVMDeviceManager.__new__(PiKVMDeviceManager)
    manager.instance = keyboard_instance
    manager.dummy_mode = False
    manager.hid_state = lambda: None
    # The connection check before input has its own tests (test_pikvm_capture_hang).
    manager.check_input_connection = lambda: None
    return manager


@pytest.fixture(autouse=True)
def no_key_delays(monkeypatch):
    monkeypatch.setattr(pikvm_mod.time, 'sleep', lambda seconds: None)


@pytest.fixture
def action_log(monkeypatch):
    log = FakeActionLog()
    monkeypatch.setattr(dai_mod.script_logger, 'get_action_log', lambda: log)
    dai_mod.script_logger.set_log_file_path(os.devnull)
    dai_mod.script_logger.set_log_to_stdout(False)
    return log


def run_hotkey(manager, expression):
    status, _, _ = DeviceActionInterpreter.parse_keyboard_action(
        FakeController(manager), keyboard('hotkey', expression), {}, {})
    return status


def test_the_old_signature_fails_as_on_the_pikvm():
    """What the engine did: the list reached keyDown as one key."""
    fake = FakeKeyboard()
    with pytest.raises(TypeError, match="unhashable type: 'list'"):
        fake.keyDown(['enter'])


def test_enter_is_pressed_and_released(action_log):
    fake = FakeKeyboard()
    assert run_hotkey(kvm_manager(fake), '{enter}') == ScriptExecutionState.SUCCESS
    assert fake.events == [('down', 'enter'), ('up', 'enter')]
    assert action_log.result['keys'] == ['enter']


@pytest.mark.parametrize('expression', ['{ctrl},{a}', 'ctrl,a', ' ctrl , a '])
def test_ctrl_a_goes_down_in_order_and_up_in_reverse(action_log, expression):
    fake = FakeKeyboard()
    assert run_hotkey(kvm_manager(fake), expression) == ScriptExecutionState.SUCCESS
    assert fake.events == [('down', 'ctrl'), ('down', 'a'), ('up', 'a'), ('up', 'ctrl')]
    assert 'hotkey ctrl+a' in action_log.files['keyboardAction-log.txt']


def test_a_three_key_chord(action_log):
    fake = FakeKeyboard()
    assert run_hotkey(kvm_manager(fake), '{ctrl},{shift},{esc}') == ScriptExecutionState.SUCCESS
    assert fake.events == [('down', 'ctrl'), ('down', 'shift'), ('down', 'esc'),
                           ('up', 'esc'), ('up', 'shift'), ('up', 'ctrl')]


def test_a_chord_with_an_untypeable_key_presses_nothing(action_log):
    fake = FakeKeyboard()
    assert run_hotkey(kvm_manager(fake), 'ctrl,é') == ScriptExecutionState.FAILURE
    assert fake.events == []
    assert 'Refused: cannot type' in action_log.files['keyboardAction-log.txt']


def test_keys_already_down_are_released_when_one_fails():
    fake = FakeKeyboard(fail_on='a')
    with pytest.raises(ConnectionError):
        kvm_manager(fake).hotkey(['ctrl', 'shift', 'a'])
    assert fake.events == [('down', 'ctrl'), ('down', 'shift'), ('up', 'shift'), ('up', 'ctrl')]


@pytest.mark.parametrize('expression, keys', [
    ('{enter}', ['enter']),
    ('ctrl,a', ['ctrl', 'a']),
    ('{ctrl},{alt},{delete}', ['ctrl', 'alt', 'delete']),
    ('alt, f4', ['alt', 'f4']),
    ('ctrl,{', ['ctrl', '{']),
    ('', []),
])
def test_hotkey_expressions(expression, keys):
    assert DeviceActionInterpreter.parse_hotkey_keys(expression) == keys


def test_pikvm_libs_own_keyboard_gets_one_key_at_a_time():
    """The library's keyboard, its websocket replaced by a recorder: the
    keycodes a chord sends."""
    keyboard_module = pytest.importorskip('pikvm_lib.pikvm_keyboard')
    keymaps = pytest.importorskip('pikvm_lib.keymaps')

    class RecordingSocket:
        map_csv = keymaps.KEYMAP_BASE
        map_shift_csv = keymaps.KEYMAP_SHIFT

        def __init__(self):
            self.sent = []

        def _create_event(self, code, state):
            return (code, state)

        def _send_with_retry(self, event):
            self.sent.append(event)

    library_keyboard = keyboard_module.PiKVMKeyboard()
    library_keyboard.ws_client = RecordingSocket()
    kvm_manager(library_keyboard).hotkey(['ctrl', 'a'])
    assert library_keyboard.ws_client.sent == [
        ('ControlLeft', 'true'), ('KeyA', 'true'), ('KeyA', 'false'), ('ControlLeft', 'false')]

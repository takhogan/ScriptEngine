# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""The engine's key names (common/keyboard_keys.py) are pyautogui's, without
importing pyautogui to read a keyboard action (A2)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ScriptEngine.common.keyboard_keys import KEYBOARD_KEYS

ENGINE_ROOT = Path(__file__).resolve().parents[1]


def test_the_key_names_match_pyautogui():
    try:
        import pyautogui
    except BaseException as e:  # no display, no tkinter, or no [desktop] extra
        pytest.skip('pyautogui cannot be imported here: {!r}'.format(e))
    assert KEYBOARD_KEYS == frozenset(pyautogui.KEYBOARD_KEYS)


def test_importing_the_engine_needs_no_display():
    code = ('import sys, ScriptEngine.script_manager, ScriptEngine.device_controller, '
            'ScriptEngine.managers.adb_device_manager, ScriptEngine.managers.simulated_device_manager, '
            'ScriptEngine.system_script_action_executor, ScriptEngine.cli\n'
            'loaded = [m for m in ("pyautogui", "mss", "pymongo", "pymobiledevice3", "pikvm_lib", '
            '"screenplan_client_local_interface") if m in sys.modules]\n'
            'assert not loaded, loaded')
    env = {'PATH': '', 'PYTHONPATH': str(ENGINE_ROOT)}
    if 'SYSTEMROOT' in os.environ:  # Windows Python does not start without it
        env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
    completed = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=120)
    assert completed.returncode == 0, completed.stderr[-2000:]

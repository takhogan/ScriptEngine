# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""ADBDeviceManager.get_device_name_to_emulator_name_mapping against a fake adb.

The mapping is how an Android emulator (avd) that is already running is
found: `adb devices` lists `emulator-5554`, and `adb -s emulator-5554 emu avd
name` names its AVD. Its call passed stdout and stderr to safe_subprocess_run,
which captures output itself, so subprocess.run refused it and configuring a
running AVD failed: a stopDevice run on one ended ERROR (2026-11-04).
"""

import os
import stat
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ScriptEngine.common import script_engine_utils
from ScriptEngine.managers.adb_device_manager import ADBDeviceManager


@pytest.fixture(autouse=True, scope='module')
def logger_writes_somewhere(tmp_path_factory):
    """The shared ScriptLogger needs a file, or its writer thread prints a
    traceback after the run (see test_ios_device_manager.py)."""
    from ScriptEngine.common.logging.script_logger import ScriptLogger

    logger = ScriptLogger()
    logger.set_log_file_path(str(tmp_path_factory.mktemp('emulator-name-logs') / 'test.txt'))
    return logger


FAKE_ADB = r"""
import sys

args = sys.argv[1:]
out = sys.stdout.buffer
if args[:1] == ['devices']:
    # adb on Windows ends its lines with CRLF.
    out.write(b'List of devices attached\r\nemulator-5554\tdevice\r\n'
              b'emulator-5556\tdevice\r\n10.0.0.20:5555\tdevice\r\n\r\n')
    sys.exit(0)
if args[2:5] == ['emu', 'avd', 'name']:
    if NAME_EXIT:
        sys.stderr.write('error: no emulator\n')
        sys.exit(NAME_EXIT)
    # The emulator console answers with CRLF, then OK.
    names = {'emulator-5554': b'Small_Phone_API_34', 'emulator-5556': b'Pixel_7_API_35'}
    out.write(names.get(args[1], b'') + b'\r\nOK\r\n')
    sys.exit(0)
sys.exit(1)
"""


def fake_adb(tmp_path, name_exit=0):
    """An adb that lists two emulators and a network device, and names the
    emulators as the emulator console does. A Python script, started by a
    .cmd on Windows and a shell script elsewhere, so it runs on both."""
    script = tmp_path / 'fake_adb.py'
    script.write_text(FAKE_ADB.replace('NAME_EXIT', str(name_exit)))
    if sys.platform == 'win32':
        adb = tmp_path / 'adb.cmd'
        adb.write_text('@"{}" "{}" %*\r\n'.format(sys.executable, script))
    else:
        adb = tmp_path / 'adb'
        adb.write_text('#!/bin/sh\nexec "{}" "{}" "$@"\n'.format(sys.executable, script))
        adb.chmod(adb.stat().st_mode | stat.S_IXUSR)
    return str(adb)


def manager_with(adb_path):
    manager = ADBDeviceManager.__new__(ADBDeviceManager)
    manager.adb_path = adb_path
    return manager


def test_each_running_emulator_is_found_by_its_avd_name(tmp_path):
    mapping = manager_with(fake_adb(tmp_path)).get_device_name_to_emulator_name_mapping()
    assert mapping == {'Small_Phone_API_34': 'emulator-5554', 'Pixel_7_API_35': 'emulator-5556'}


def test_an_emulator_that_cannot_be_named_is_left_out(tmp_path):
    mapping = manager_with(fake_adb(tmp_path, name_exit=1)).get_device_name_to_emulator_name_mapping()
    assert mapping == {}


def test_a_command_that_times_out_once_answers_the_retry(tmp_path, monkeypatch):
    """The retry after a timeout used to drop its result, so the caller got None."""
    import subprocess

    calls = []
    real_run = subprocess.run

    def run(args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args, kwargs.get('timeout'))
        return real_run(args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', run)
    result = script_engine_utils.safe_subprocess_run([fake_adb(tmp_path), 'devices'])
    assert result is not None and result.returncode == 0
    assert b'emulator-5554' in result.stdout
    assert len(calls) == 2

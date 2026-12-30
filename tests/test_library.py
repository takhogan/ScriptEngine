# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The screenplan library facade (A6): screenplan.run, RunResult and
screenplan.devices, on the sim device, still images and a fake adb."""
import json
import os
import shutil
import stat
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

import screenplan
from screenplan import RunResult, ScreenplanError, ScriptRunFailed
from screenplan._runner import device_arguments

ENGINE_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ENGINE_ROOT / 'examples' / 'Example'
HOME_FRAME = EXAMPLE / 'sim' / 'frames' / 'home.png'


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    shutil.copytree(EXAMPLE, tmp_path / 'Example')
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('SCREENPLAN_KEYCHAIN', 'none')
    monkeypatch.setenv('PIKVM_LIB_LOG_FILE', os.devnull)
    # The child imports this checkout's ScriptEngine when the tests run from source.
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(filter(None, [str(ENGINE_ROOT), os.environ.get('PYTHONPATH')])))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def noise(path):
    cv2.imwrite(str(path), np.random.default_rng(99).integers(0, 255, (200, 120, 3), dtype=np.uint8))
    return path


def test_run_passes_on_the_sim_and_answers_typed_outputs(workdir):
    result = screenplan.run('Example', devices={'phone0': 'sim:Example/sim'}, inputs={'greeting': 'from python'},
                            data_root='data', echo_log=False)
    assert isinstance(result, RunResult)
    assert result.passed and result.exit_code == 0 and result.error is None
    assert result.outputs == {'found': True, 'greeting': 'from python'}
    assert result.started_by == 'library'
    assert result.script.name == 'Example' and result.script.id == '00000000-0000-4000-8000-000000000001'
    assert result.run_folder.is_dir() and result.run_folder.parent == workdir / 'data' / 'logs'
    assert result.started_at <= result.ended_at
    assert RunResult.from_file(result.run_folder) == result
    assert result.raise_for_status() is result
    assert result.failing_screenshot is None


def test_a_failed_run_is_a_result_with_its_failing_action_and_screenshot(workdir):
    noise(workdir / 'other.png')
    result = screenplan.run('Example', devices=['phone0=file:other.png'], data_root='data', echo_log=False,
                            started_by='a test')
    assert not result.passed and result.status == 'failed' and result.exit_code == 1
    assert result.error.code == 'SCRIPT_FAILED' and result.failing_action == 'detectObject-1'
    shot = result.failing_screenshot
    assert shot is not None and shot.name.endswith('-detectObject-1-capture.png') and shot.is_file()
    assert result.started_by == 'a test'
    summary = result.summary()
    assert 'detectObject-1' in summary and str(shot) in summary and str(result.run_folder) in summary
    with pytest.raises(ScriptRunFailed) as raised:
        result.raise_for_status()
    assert raised.value.result is result


def test_a_device_object_binds_by_its_uri(workdir):
    with screenplan.devices.connect('sim:Example/sim') as phone:
        result = screenplan.run('Example', devices={'phone0': phone}, data_root='data', echo_log=False)
    assert result.passed, result.summary()


def test_a_missing_folder_and_bad_bindings_raise(workdir):
    with pytest.raises(FileNotFoundError):
        screenplan.run('Nowhere')
    (workdir / 'NotAScript').mkdir()
    with pytest.raises(ScreenplanError, match='not a script folder'):
        screenplan.run('NotAScript', echo_log=False)
    with pytest.raises(TypeError):
        device_arguments(['adb:SERIAL'])
    with pytest.raises(TypeError):
        device_arguments({'phone0': 3})
    assert device_arguments('phone0=adb:X') == ['phone0=adb:X']
    assert device_arguments({'phone0': 'adb:X', 'desktop0': 'host'}) == ['phone0=adb:X', 'desktop0=host']


def test_the_sim_device_takes_every_input(workdir):
    phone = screenplan.devices.connect('sim:Example/sim')
    assert isinstance(phone, screenplan.Device)
    assert phone.kind == 'sim' and phone.size == (120, 200)
    assert phone.screenshot().shape == (200, 120, 3)
    phone.click(60, 100)
    phone.drag(10, 10, 50, 50)
    phone.drag(10, 10, 50, 50, duration_ms=200)
    phone.key('enter')
    phone.key('ctrl+a')
    phone.type_text('hi')
    phone.scroll(0, 40)
    from ScriptEngine.common import sim_clock
    assert sim_clock.is_virtual()
    phone.close()
    assert not sim_clock.is_virtual()
    with pytest.raises(screenplan.DeviceUnavailable, match='closed'):
        phone.screenshot()


def test_a_still_image_records_its_inputs(workdir):
    with screenplan.devices.connect('file:' + str(HOME_FRAME)) as still:
        assert still.kind == 'file' and still.size == (120, 200)
        assert np.array_equal(still.screenshot(), cv2.imread(str(HOME_FRAME)))
        still.click(1, 2)
        still.type_text('ab')
        still.key('ctrl+c')
        still.scroll(0, 30)
        assert still._manager.inputs == [('click', 1, 2), ('key', 'a'), ('key', 'b'), ('hotkey', ('ctrl', 'c')),
                                         ('drag', 60, 100, 60, 70)]


def test_uris_that_name_no_device(workdir):
    for uri in ('', 'bogus', 'ftp:x'):
        with pytest.raises(screenplan.DeviceUnavailable):
            screenplan.devices.connect(uri)
    with pytest.raises(screenplan.DeviceUnavailable, match='not an image'):
        screenplan.devices.connect('file:' + str(workdir / 'missing.png'))


# --- adb:SERIAL on this machine's adb, with no controller config -----------

FAKE_ADB = r'''
import os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_ADB_LOG'], 'a') as log:
    log.write(' '.join(args) + '\n')
out = sys.stdout.buffer
if args[:1] == ['devices']:
    out.write(b'List of devices attached\r\nSERIAL123\tdevice\r\nOFFLINE9\toffline\r\n\r\n')
    sys.exit(0)
if args[:1] == ['-s']:
    args = args[2:]
if args[:3] == ['exec-out', 'screencap', '-p']:
    with open(os.environ['FAKE_ADB_SCREEN'], 'rb') as screen:
        out.write(screen.read())
sys.exit(0)
'''


@pytest.fixture
def fake_adb(workdir, monkeypatch):
    folder = workdir / 'platform-tools'
    folder.mkdir()
    script = folder / 'fake_adb.py'
    script.write_text(FAKE_ADB)
    if sys.platform == 'win32':
        (folder / 'adb.cmd').write_text('@"{}" "{}" %*\r\n'.format(sys.executable, script))
    else:
        adb = folder / 'adb'
        adb.write_text('#!/bin/sh\nexec "{}" "{}" "$@"\n'.format(sys.executable, script))
        adb.chmod(adb.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv('PATH', str(folder) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('FAKE_ADB_LOG', str(workdir / 'adb.log'))
    monkeypatch.setenv('FAKE_ADB_SCREEN', str(HOME_FRAME))
    return workdir / 'adb.log'


@pytest.mark.skipif(sys.platform == 'win32', reason='the adb manager runs a .cmd fake adb only through a shell')
def test_an_attached_phone_connects_by_its_serial(fake_adb):
    from ScriptEngine.device_controller import attached_adb_params
    assert attached_adb_params('adb:OFFLINE9') is None
    assert attached_adb_params('adb:ELSEWHERE') is None
    params = attached_adb_params('adb:SERIAL123')
    assert params['serial'] == 'SERIAL123' and params['type'] == 'adb'

    phone = screenplan.devices.connect('adb:SERIAL123')
    assert phone.kind == 'adb' and phone.size == (120, 200)
    assert phone.screenshot().shape == (200, 120, 3)
    phone.key('enter')
    with pytest.raises(screenplan.UnsupportedInput):
        phone.key('ctrl+a')
    commands = fake_adb.read_text().splitlines()
    assert '-s SERIAL123 exec-out screencap -p' in commands
    assert '-s SERIAL123 shell input keyevent KEYCODE_ENTER' in commands
    # Already listed: no connect, no port scan.
    assert not any(' connect ' in c or c.startswith('connect') for c in commands)


@pytest.mark.skipif(sys.platform == 'win32', reason='the adb manager runs a .cmd fake adb only through a shell')
def test_a_run_on_an_attached_phone_passes(fake_adb):
    result = screenplan.run('Example', devices={'phone0': 'adb:SERIAL123'}, data_root='data', echo_log=False)
    assert result.passed, result.summary()
    assert result.devices == {'phone0': 'adb:SERIAL123'}


@pytest.mark.skipif(sys.platform == 'win32', reason='the adb manager runs a .cmd fake adb only through a shell')
def test_the_phone_check_example_screenshots_and_presses_home(fake_adb, workdir):
    shutil.copytree(ENGINE_ROOT / 'examples' / 'PhoneCheck', workdir / 'PhoneCheck')
    result = screenplan.run('PhoneCheck', devices={'phone0': 'adb:SERIAL123'}, data_root='data', echo_log=False)
    assert result.passed, result.summary()
    assert result.outputs == {'checked': True}
    assert '-s SERIAL123 shell input keyevent KEYCODE_HOME' in fake_adb.read_text().splitlines()
    assert any(name.endswith('-logImage.png') for _, _, files in os.walk(result.run_folder) for name in files)


def test_a_phone_adb_does_not_list_is_device_unavailable(fake_adb):
    result = screenplan.run('Example', devices={'phone0': 'adb:ELSEWHERE'}, data_root='data', echo_log=False)
    assert result.error.code == 'DEVICE_UNAVAILABLE' and result.exit_code == 6
    assert '`adb devices` does not list' in result.error.message


def test_the_cli_help_says_scripts_are_code():
    from ScriptEngine.cli import build_parser
    run_help = build_parser()._subparsers._group_actions[0].choices['run'].format_help()
    assert 'runs its Python' in ' '.join(run_help.split())
    assert '--started-by' in run_help

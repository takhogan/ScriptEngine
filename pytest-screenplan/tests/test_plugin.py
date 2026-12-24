# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""pytest-screenplan end to end, through pytester, on the engine's sim example."""
import shutil
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import cv2
import numpy as np
import pytest

from pytest_screenplan.plugin import parse_bindings

pytest_plugins = ['pytester']

# The engine repo's example script; SCREENPLAN_EXAMPLE overrides it (a test
# run from an installed wheel, away from the repo).
EXAMPLE = Path(__file__).resolve().parents[2] / 'examples' / 'Example'


@pytest.fixture
def project(pytester, monkeypatch):
    import os
    example = Path(os.environ.get('SCREENPLAN_EXAMPLE') or EXAMPLE)
    shutil.copytree(example, pytester.path / 'scripts' / 'Example')
    cv2.imwrite(str(pytester.path / 'other.png'),
                np.random.default_rng(99).integers(0, 255, (200, 120, 3), dtype=np.uint8))
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('SCREENPLAN_KEYCHAIN', 'none')
    return pytester


SIM = 'phone0=sim:scripts/Example/sim'


def test_run_script_passes_on_the_sim(project):
    project.makepyfile(test_login='''
        def test_example(run_script):
            result = run_script("scripts/Example", inputs={"greeting": "from pytest"})
            assert result.passed, result.summary()
            assert result.outputs == {"found": True, "greeting": "from pytest"}
            assert result.started_by == "pytest"
            assert result.devices == {"*": result.devices["*"]} and result.devices["*"].startswith("sim:")
    ''')
    outcome = project.runpytest_subprocess('--screenplan-device', SIM, '--screenplan-data-root', 'data', '-p',
                                           'no:cacheprovider')
    outcome.assert_outcomes(passed=1)


def test_a_failing_run_attaches_the_action_its_screenshot_and_the_run_folder(project):
    project.makepyfile(test_fails='''
        def test_example(run_script):
            result = run_script("scripts/Example", devices={"phone0": "file:other.png"})
            assert result.passed, result.summary()
    ''')
    outcome = project.runpytest_subprocess('--screenplan-data-root', 'data', '--junitxml', 'junit.xml',
                                           '-o', 'junit_logging=system-out', '-p', 'no:cacheprovider')
    outcome.assert_outcomes(failed=1)
    text = outcome.stdout.str()
    assert 'Captured stdout screenplan' in text
    assert 'failing action: detectObject-1' in text
    assert 'detectObject-1-capture.png' in text
    assert 'run folder:' in text
    case = ElementTree.parse(str(project.path / 'junit.xml')).getroot().find('.//testcase')
    properties = {p.get('name'): p.get('value') for p in case.iter('property')}
    assert properties['screenplan_failing_action'] == 'detectObject-1'
    assert Path(properties['screenplan_screenshot']).is_file()
    assert (Path(properties['screenplan_run_folder']) / 'run-result.json').is_file()
    assert '[[ATTACHMENT|' in case.find('system-out').text


def test_the_device_fixture_connects_the_first_binding(project):
    project.makepyfile(test_device='''
        def test_screen(screenplan_device):
            assert screenplan_device.kind == "sim"
            assert screenplan_device.screenshot().shape == (200, 120, 3)
            screenplan_device.click(10, 10)
            assert screenplan_device.size == (120, 200)
    ''')
    project.runpytest_subprocess('--screenplan-device', SIM, '-p', 'no:cacheprovider').assert_outcomes(passed=1)


def test_no_device_skips(project):
    project.makepyfile(test_device='''
        def test_screen(screenplan_device):
            raise AssertionError("not reached")
    ''')
    project.runpytest_subprocess('-p', 'no:cacheprovider').assert_outcomes(skipped=1)


def test_devices_from_the_ini_file(project):
    project.makeini('[pytest]\nscreenplan_devices =\n    {}\n'.format(SIM))
    project.makepyfile(test_ini='''
        def test_bindings(screenplan_bindings, screenplan_devices):
            assert list(screenplan_bindings) == ["phone0"]
            assert screenplan_devices["phone0"].kind == "sim"
    ''')
    project.runpytest_subprocess('-p', 'no:cacheprovider').assert_outcomes(passed=1)


def test_a_host_is_not_available_yet(project):
    project.makepyfile(test_host='''
        import pytest
        from pytest_screenplan.remote import HostRunsUnavailable

        def test_host(run_script):
            with pytest.raises(HostRunsUnavailable):
                run_script("scripts/Example")
    ''')
    project.runpytest_subprocess('--screenplan-host', 'https://host.example', '-p',
                                 'no:cacheprovider').assert_outcomes(passed=1)


def test_bindings_are_slot_equals_uri():
    assert parse_bindings(['phone0=adb:SERIAL', 'desktop0=pikvm:a,phone1=sim:/p?seed=2']) == {
        'phone0': 'adb:SERIAL', 'desktop0': 'pikvm:a', 'phone1': 'sim:/p?seed=2'}
    for bad in (['adb:SERIAL'], ['phone0='], ['phone0=a:b', 'phone0=c:d']):
        with pytest.raises(pytest.UsageError):
            parse_bindings(bad)

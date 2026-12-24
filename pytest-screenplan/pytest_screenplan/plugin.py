# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The pytest plugin (entry point ``pytest11: screenplan``).

Options:

    --screenplan-device SLOT=URI   bind a device, repeatable (phone0=adb:SERIAL); also the
                                   ``screenplan_devices`` ini option, one binding per line
    --screenplan-data-root DIR     the runs' data root (run folders, host_devices_config.json)
    --screenplan-timeout SECONDS   each run's timeout (default 1800)
    --screenplan-host URL          run on a ScreenPlan host instead (not available yet: remote.py)

Fixtures:

    screenplan_device    the Device bound first (screenplan.devices.connect); skips the
                         test when no device was given
    screenplan_devices   {slot: Device} for every binding
    run_script           run_script(path, inputs=None, devices=None, **options) -> RunResult,
                         on the bound devices unless ``devices`` says otherwise

A test that fails after running a script gets, for each run, a report section
with the failing action, its screenshot and the run folder; the same as
``user_properties`` (``screenplan_run_folder``, ``screenplan_failing_action``,
``screenplan_screenshot``, in the JUnit XML), ``[[ATTACHMENT|path]]`` lines
for CI servers that read them from the XML's system-out (with
``-o junit_logging=system-out``), and pytest-html extras when it is installed.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

import pytest

import screenplan
from pytest_screenplan import remote

RESULTS_KEY = pytest.StashKey[List[screenplan.RunResult]]() if hasattr(pytest, 'StashKey') else None
_RESULTS_ATTRIBUTE = '_screenplan_results'


def pytest_addoption(parser):
    group = parser.getgroup('screenplan', 'ScreenPlan scripts and devices')
    group.addoption('--screenplan-device', action='append', default=[], dest='screenplan_device',
                    metavar='SLOT=URI', help='bind a device to a slot, repeatable: phone0=adb:SERIAL, '
                                             'desktop0=pikvm:NAME, phone0=sim:PACK_FOLDER')
    group.addoption('--screenplan-data-root', dest='screenplan_data_root', metavar='DIR',
                    help='the runs\' data root (default $SCREENPLAN_DATA_ROOT, then the per-user app data folder)')
    group.addoption('--screenplan-timeout', dest='screenplan_timeout', type=float, default=None, metavar='SECONDS',
                    help='each run\'s timeout (default 1800)')
    group.addoption('--screenplan-host', dest='screenplan_host', metavar='URL',
                    help='run scripts on a ScreenPlan host with $SCREENPLAN_API_KEY (not available yet)')
    parser.addini('screenplan_devices', type='linelist', default=[],
                  help='device bindings, one SLOT=URI per line (--screenplan-device adds to them)')


def parse_bindings(values) -> Dict[str, str]:
    bindings: Dict[str, str] = {}
    for value in values:
        for entry in str(value).split(','):
            entry = entry.strip()
            if not entry:
                continue
            slot, sep, uri = entry.partition('=')
            if not sep or not slot.strip() or not uri.strip() or ':' in slot:
                raise pytest.UsageError('--screenplan-device takes SLOT=URI (phone0=adb:SERIAL), not {!r}'.format(entry))
            if slot.strip() in bindings:
                raise pytest.UsageError('slot {} is bound twice'.format(slot.strip()))
            bindings[slot.strip()] = uri.strip()
    return bindings


@pytest.fixture(scope='session')
def screenplan_bindings(pytestconfig) -> Dict[str, str]:
    """{slot: device URI}, from the ini option, then --screenplan-device."""
    return parse_bindings(list(pytestconfig.getini('screenplan_devices')) +
                          list(pytestconfig.getoption('screenplan_device') or []))


@pytest.fixture(scope='session')
def screenplan_devices(screenplan_bindings):
    """{slot: Device} for every binding, connected on first use and closed after the session."""
    opened: Dict[str, screenplan.Device] = {}

    class Devices(dict):
        def __missing__(self, slot):
            if slot not in screenplan_bindings:
                raise KeyError('no device is bound to {} (--screenplan-device {}=URI)'.format(slot, slot))
            device = screenplan.devices.connect(screenplan_bindings[slot])
            opened[slot] = device
            self[slot] = device
            return device

    devices = Devices()
    yield devices
    for device in opened.values():
        device.close()


@pytest.fixture(scope='session')
def screenplan_device(screenplan_bindings, screenplan_devices):
    """The Device bound first. Skips the test when no device was given."""
    if not screenplan_bindings:
        pytest.skip('no device: pass --screenplan-device SLOT=URI (phone0=adb:SERIAL)')
    return screenplan_devices[next(iter(screenplan_bindings))]


def _results(node) -> List[screenplan.RunResult]:
    if RESULTS_KEY is not None:
        return node.stash.setdefault(RESULTS_KEY, [])
    if not hasattr(node, _RESULTS_ATTRIBUTE):
        setattr(node, _RESULTS_ATTRIBUTE, [])
    return getattr(node, _RESULTS_ATTRIBUTE)


def _resolve_script(path, test_file: Optional[Path]) -> Path:
    path = Path(path)
    if path.is_absolute():
        return path
    if test_file is not None and (test_file.parent / path).is_dir():
        return test_file.parent / path
    return Path.cwd() / path


@pytest.fixture
def run_script(request, pytestconfig, screenplan_bindings):
    """run_script(path, inputs=None, devices=None, **options) -> RunResult.

    ``path`` is a script folder, relative to the test file's folder or to the
    working directory. ``devices`` defaults to the bound ones. ``options`` go
    to screenplan.run (timeout, data_root, approved_secrets, env...). A run
    that fails answers a RunResult with ``passed`` False; assert on it:

        result = run_script("scripts/Login", inputs={"user": "a"})
        assert result.passed, result.summary()
    """
    host = pytestconfig.getoption('screenplan_host')
    test_file = Path(str(request.node.fspath)) if getattr(request.node, 'fspath', None) else None

    def run(path, inputs=None, devices=None, **options):
        bound = dict(screenplan_bindings) if devices is None else devices
        if host:
            return remote.run_on_host(host, os.environ.get(remote.API_KEY_ENV), str(path), inputs, bound)
        options.setdefault('started_by', 'pytest')
        if pytestconfig.getoption('screenplan_data_root') and 'data_root' not in options:
            options['data_root'] = pytestconfig.getoption('screenplan_data_root')
        if pytestconfig.getoption('screenplan_timeout') and 'timeout' not in options:
            options['timeout'] = pytestconfig.getoption('screenplan_timeout')
        result = screenplan.run(_resolve_script(path, test_file), devices=bound, inputs=inputs, **options)
        _results(request.node).append(result)
        return result

    return run


def describe(result: screenplan.RunResult) -> List[str]:
    lines = ['{}: {}'.format(result.script.name or '(script)', result.status)]
    if result.error:
        lines.append('  error: {}: {}'.format(result.error.code, result.error.message))
        if result.error.action:
            lines.append('  failing action: {}'.format(result.error.action))
    screenshot = result.failing_screenshot
    if screenshot is not None:
        lines.append('  screenshot: {}'.format(screenshot))
    lines.append('  run folder: {}'.format(result.run_folder))
    if screenshot is not None:
        lines.append('[[ATTACHMENT|{}]]'.format(screenshot))
    if result.run_folder is not None:
        lines.append('[[ATTACHMENT|{}]]'.format(result.run_folder / 'run-result.json'))
    return lines


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if not report.failed:
        return
    results = _results(item)
    if not results or getattr(item, '_screenplan_reported', False):
        return
    item._screenplan_reported = True
    # The runs that did not pass; all of them when each passed and the test
    # failed on its own assertions.
    shown = [r for r in results if not r.passed] or results
    lines = []
    for result in shown:
        lines.extend(describe(result))
        properties = [('screenplan_run_folder', str(result.run_folder))]
        if result.failing_action:
            properties.append(('screenplan_failing_action', result.failing_action))
        if result.failing_screenshot is not None:
            properties.append(('screenplan_screenshot', str(result.failing_screenshot)))
        # On the report for this phase, and on the item, which the JUnit XML
        # reads at teardown.
        report.user_properties.extend(properties)
        item.user_properties.extend(p for p in properties if p not in item.user_properties)
    text = '\n'.join(lines) + '\n'
    # Shown with this report; and on the item as captured stdout, which the
    # JUnit XML's system-out takes from the teardown report.
    report.sections.append(('Captured stdout screenplan', text))
    item.add_report_section('screenplan', 'stdout', text)
    _html_extras(item, report, shown)


def _html_extras(item, report, results):
    plugin = item.config.pluginmanager.getplugin('html')
    if plugin is None:
        return
    try:
        from pytest_html import extras
    except ImportError:
        return
    attribute = 'extras' if hasattr(report, 'extras') else 'extra'
    current = list(getattr(report, attribute, []) or [])
    for result in results:
        if result.failing_screenshot is not None:
            current.append(extras.image(str(result.failing_screenshot), name=result.failing_action or 'screenshot'))
        if result.run_folder is not None:
            current.append(extras.url(result.run_folder.as_uri(), name='run folder'))
    setattr(report, attribute, current)

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A script in a newer format than this engine runs is refused when it loads
(VERSION_TOO_NEW), before any of its actions, rather than failing at the first
action the engine does not know."""
from pathlib import Path

import pytest

from test_plugins import run_cli
from test_screenplan_cli import assignment, result_of, write_script

import ScriptEngine.script_loader as script_loader_mod
from ScriptEngine.script_loader import SUPPORTED_INTERFACE_VERSION


def script_in_format(tmp_path, version):
    folder = tmp_path / 'scripts' / 'Formatted'
    write_script(folder, [assignment(1, 'ran', "'yes'")], outputs=['ran'])
    (folder / 'interfaceVersion.txt').write_text(str(version), encoding='utf-8')
    return folder


def test_a_newer_format_is_refused_before_any_action_runs(tmp_path):
    newer = SUPPORTED_INTERFACE_VERSION + 1
    result = result_of(run_cli(tmp_path, script_in_format(tmp_path, newer)))
    assert result['status'] == 'error'
    assert result['error']['code'] == 'VERSION_TOO_NEW', result['error']
    assert 'Formatted is in script format {}'.format(newer) in result['error']['message']
    assert 'up to format {}'.format(SUPPORTED_INTERFACE_VERSION) in result['error']['message']
    assert result['exitCode'] == 2
    assert not list(Path(result['runFolder']).rglob('*-variableAssignment-1-action-log.json'))


@pytest.mark.parametrize('version', [SUPPORTED_INTERFACE_VERSION, SUPPORTED_INTERFACE_VERSION - 1])
def test_an_equal_or_older_format_runs(tmp_path, version):
    result = result_of(run_cli(tmp_path, script_in_format(tmp_path, version)))
    assert result['status'] == 'passed', result['error']
    assert result['outputs']['ran']['value'] == 'yes'


def test_no_interface_version_still_loads():
    script_loader_mod.check_interface_version('Old', None)


def test_this_engine_runs_the_format_paddle_ocr_came_with():
    # Raised together with @screenplan/script-vcs CURRENT_INTERFACE_VERSION.
    assert SUPPORTED_INTERFACE_VERSION == 25

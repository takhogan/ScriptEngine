# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""What setup/venv_requirements.txt and pyproject.toml ask pip for."""
import re
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
SETUP_DIR = ROOT / 'setup'


def venv_requirements():
    """{name: Requirement} of setup/venv_requirements.txt."""
    lines = (SETUP_DIR / 'venv_requirements.txt').read_text(encoding='utf-8').splitlines()
    requirements = [Requirement(line.split(' #')[0]) for line in lines
                    if line.strip() and not line.startswith('#')]
    return {requirement.name: requirement for requirement in requirements}


@pytest.fixture
def setup_paddle_models(monkeypatch):
    monkeypatch.syspath_prepend(str(SETUP_DIR))
    import setup_paddle_models
    return setup_paddle_models


def test_the_venv_requirements_leave_paddle_out_where_it_has_no_wheel(setup_paddle_models):
    """paddlepaddle 3.3.1 has no wheel for Python 3.14: pip then refused the whole file."""
    requirements = venv_requirements()
    for name in ('paddlepaddle', 'paddleocr'):
        marker = requirements[name].marker
        assert all(marker.evaluate({'python_version': version}) for version in ('3.10', '3.11', '3.12', '3.13'))
        assert not marker.evaluate({'python_version': '{}.{}'.format(*setup_paddle_models.PADDLE_UNSUPPORTED_PYTHON)})


def test_setup_says_why_a_python_3_14_venv_has_no_paddle(setup_paddle_models, monkeypatch):
    monkeypatch.setattr(subprocess, 'check_output', lambda *_, **__: b'3 14\n')
    monkeypatch.setattr(subprocess, 'run', lambda *_, **__: pytest.fail('it tried to download the models'))
    with pytest.raises(RuntimeError, match=r'no wheel for Python 3\.14.*Python 3\.10 to 3\.13'):
        setup_paddle_models.setup_paddle_models(sys.executable)


def test_the_engine_package_keeps_the_venvs_opencv():
    """Both distributions install cv2/: a newer headless one, which a plugin's
    install brought in through the engine package, replaced the pinned version."""
    pyproject = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
    headless = Requirement(re.search(r'^    "(opencv-python-headless[^"]*)",$', pyproject, re.MULTILINE).group(1))
    (pin,) = venv_requirements()['opencv-contrib-python'].specifier
    assert pin.operator == '==' and pin.version in headless.specifier
    major, minor = pin.version.split('.')[:2]
    newer = ('{}.{}.0.0'.format(major, int(minor) + 1), '{}.0.0.0'.format(int(major) + 1), '5.1.0.95')
    assert not [version for version in newer if version in headless.specifier]

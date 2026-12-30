# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""script_engine.spec refuses to build with a pikvm_lib other than the pinned one
(setup/pinned_packages.py)."""

import importlib.util
import json
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parent.parent / 'setup'
_spec = importlib.util.spec_from_file_location('pinned_packages', SETUP / 'pinned_packages.py')
pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pins)

PIN = 'https://github.com/example/pikvm-lib/archive/0123abc.zip'


class FakeDist:
    def __init__(self, direct_url):
        self.direct_url = direct_url

    def read_text(self, name):
        assert name == 'direct_url.json'
        return None if self.direct_url is None else json.dumps(self.direct_url)


@pytest.fixture
def requirements(tmp_path):
    path = tmp_path / 'venv_requirements.txt'
    path.write_text('numpy\npikvm_lib @ {}\npillow\n'.format(PIN))
    return path


def installed(monkeypatch, direct_url):
    monkeypatch.setattr(pins, 'distribution', lambda package: FakeDist(direct_url))


def test_the_pinned_archive_passes(monkeypatch, requirements):
    installed(monkeypatch, {'url': PIN, 'archive_info': {}})
    assert pins.pin_problem(requirements, 'pikvm_lib') is None


def test_another_archive_is_refused(monkeypatch, requirements):
    installed(monkeypatch, {'url': PIN.replace('0123abc', '4567def'), 'archive_info': {}})
    problem = pins.pin_problem(requirements, 'pikvm_lib')
    assert '4567def' in problem and PIN in problem and 'pip install -r' in problem


def test_an_editable_checkout_is_refused(monkeypatch, requirements):
    installed(monkeypatch, {'url': 'file:///home/dev/pikvm-lib', 'dir_info': {'editable': True}})
    assert 'editable' in pins.pin_problem(requirements, 'pikvm_lib')


def test_an_index_install_is_refused(monkeypatch, requirements):
    installed(monkeypatch, None)
    assert 'from an index' in pins.pin_problem(requirements, 'pikvm_lib')


def test_a_missing_package_is_refused(monkeypatch, requirements):
    def missing(package):
        raise pins.PackageNotFoundError(package)
    monkeypatch.setattr(pins, 'distribution', missing)
    assert 'not installed' in pins.pin_problem(requirements, 'pikvm_lib')


def test_no_url_pin_means_no_check(monkeypatch, tmp_path):
    path = tmp_path / 'venv_requirements.txt'
    path.write_text('pikvm_lib==0.5.0\n')
    installed(monkeypatch, None)
    assert pins.pin_problem(path, 'pikvm_lib') is None


def test_the_real_requirements_pin_pikvm_lib_to_an_archive():
    assert pins.pinned_url(SETUP / 'venv_requirements.txt', 'pikvm_lib').startswith(
        'https://github.com/takhogan/pikvm-lib/archive/')

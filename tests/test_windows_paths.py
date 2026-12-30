# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Paths as Windows has them, checked on every platform: a drive letter's colon
in a file: device, and a log path on another drive than the logs folder."""
import os

import cv2
import numpy as np
import pytest

from ScriptEngine.common.logging import log_overlay
from ScriptEngine.device_controller import load_file_input


@pytest.fixture(autouse=True, scope='module')
def logger_writes_somewhere(tmp_path_factory):
    from ScriptEngine.common.logging.script_logger import ScriptLogger
    ScriptLogger().set_log_file_path(str(tmp_path_factory.mktemp('windows-path-logs') / 'test.txt'))


def test_a_file_device_keeps_every_colon_after_the_scheme(tmp_path):
    # C:\...\still.png lost its drive's colon: the image did not load.
    png = tmp_path / 'drive:still.png'
    cv2.imwrite(str(png), np.zeros((4, 6, 3), dtype=np.uint8))
    source = load_file_input('file:' + str(png))
    assert source['screenshot']().shape == (4, 6, 3)


def cross_drive(path, start=os.curdir):
    raise ValueError("path is on mount 'D:', start on mount 'C:'")


def test_a_path_on_another_drive_is_outside_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(log_overlay.os.path, 'relpath', cross_drive)
    path = str(tmp_path / 'capture.png')
    assert log_overlay.LogImageStore._run_root(path) == os.path.dirname(os.path.abspath(path))


def test_a_page_links_an_image_on_another_drive_by_its_file_url(tmp_path, monkeypatch):
    monkeypatch.setattr(log_overlay.os.path, 'relpath', cross_drive)
    assert log_overlay._href(str(tmp_path / 'capture.png'), str(tmp_path / 'page.html')).startswith('file:')

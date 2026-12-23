# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Tests that need an optional extra skip when it is not installed, so the
device-free suite runs on a plain `pip install screenplan[test]`."""
import pytest


def desktop_unavailable():
    """Why the desktop driver (the [desktop] extra: pyautogui and mss, and a
    display) cannot be imported here, or None when it can."""
    try:
        import mss  # noqa: F401
        import pyautogui  # noqa: F401
    except (Exception, SystemExit) as error:
        return 'needs the [desktop] extra and a display ({!r})'.format(error)
    return None


@pytest.fixture
def desktop_extra():
    reason = desktop_unavailable()
    if reason:
        pytest.skip(reason)

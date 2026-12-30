# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Android's accessibility tree through uiautomator2 (the [android] extra, MIT).

uiautomator2 runs a small server on the phone and answers the window
hierarchy as uiautomator XML, over the same adb the engine uses (it finds the
phone by its adb serial through the adb server on 127.0.0.1:5037). The first
connection to a phone installs that server's APK, which takes a few seconds.
"""
import threading

from . import tree

_connections = {}
_lock = threading.Lock()


class AndroidUnavailable(Exception):
    pass


def _u2():
    try:
        import uiautomator2
    except ImportError as e:
        raise AndroidUnavailable(
            'uiautomator2 is not installed: pip install "screenplan-accessibility[android]"') from e
    return uiautomator2


def connect(serial):
    """uiautomator2's device for an adb serial, kept for the process."""
    if not serial:
        raise AndroidUnavailable('the device has no adb serial')
    with _lock:
        device = _connections.get(serial)
        if device is None:
            device = _connections[serial] = _u2().connect(serial)
        return device


def dump(serial):
    """The phone's current window hierarchy, as uiautomator XML."""
    device = connect(serial)
    try:
        return device.dump_hierarchy(compressed=False)
    except TypeError:  # an older uiautomator2 without the keyword
        return device.dump_hierarchy()


def load(serial):
    return tree.from_uiautomator_xml(dump(serial))


def forget(serial=None):
    with _lock:
        if serial is None:
            _connections.clear()
        else:
            _connections.pop(serial, None)

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""ScreenPlan as a library: run scripts and drive devices from Python.

    import screenplan

    result = screenplan.run("./MyScript", devices={"phone0": "adb:SERIAL"}, inputs={"user": "a"})
    assert result.passed, result.summary()
    print(result.outputs)

    phone = screenplan.devices.connect("adb:SERIAL")
    phone.click(100, 200)

``ScriptEngine`` stays the internal module (the controller and its PyInstaller
build use it); this package is the public face over it.

Running a script runs its Python: its expressions and shellScript actions run
with your access to this machine. Run only scripts you trust.
"""
from screenplan import devices
from screenplan._runner import run
from screenplan.devices import Device, DeviceUnavailable, UnsupportedInput, connect
from screenplan.result import RunError, RunResult, ScreenplanError, ScriptInfo, ScriptRunFailed


def _version():
    try:
        from importlib.metadata import version
        return version('screenplan')
    except Exception:
        from ScriptEngine import __version__
        return __version__


__version__ = _version()

__all__ = ['run', 'RunResult', 'RunError', 'ScriptInfo', 'ScreenplanError', 'ScriptRunFailed', 'devices', 'Device',
           'DeviceUnavailable', 'UnsupportedInput', 'connect', '__version__']

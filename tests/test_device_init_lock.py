# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A device whose manager takes long to build does not hold up the others.

On 2026-12-31 an ADB device that did not answer had its ports scanned
(ADBDeviceManager.PORT_SCAN_DEADLINE, up to a minute) inside the device
controller's one initialize lock, so every other device's capture waited
behind it and the emulator's captures timed out after 30 s. The lock is now
the device's own.
"""

import asyncio
import base64
import json
import threading

import numpy as np
import pytest

from ScriptEngine import device_controller as dc
from ScriptEngine.device_controller import DeviceController, process_input

SLOW = 'adb:01-10.0.0.9'
FAST = 'avd:Pixel_7'


@pytest.fixture(autouse=True, scope='module')
def logger_writes_somewhere(tmp_path_factory):
    from ScriptEngine.common.logging.script_logger import ScriptLogger

    logger = ScriptLogger()
    logger.set_log_file_path(str(tmp_path_factory.mktemp('device-init-lock-logs') / 'test.txt'))
    return logger


class WorkingManager:
    width = 1280
    height = 720

    def screenshot(self):
        return np.zeros((720, 1280, 3), np.uint8)


def controller_building_slowly(release, entered, built):
    """A controller whose SLOW device's manager takes until `release` to build
    (a port scan), and whose FAST device is set up already."""
    controller = DeviceController.__new__(DeviceController)
    controller._initialize_device_lock = threading.RLock()
    controller.devices = {FAST: WorkingManager()}
    controller.input_source = None
    controller.screenshot_failures = {}
    controller.screenshot_failure_limit_s = 300

    def build(target, device_params=None):
        key = device_params['deviceId']
        if key in controller.devices:
            return controller.devices[key]
        entered.set()
        release.wait(10)
        manager = WorkingManager()
        built.append(key)
        controller.devices[key] = manager
        return manager
    controller._initialize_device_unlocked = build
    return controller


@pytest.fixture
def responses(monkeypatch):
    monkeypatch.setattr(dc, 'device_locks', {})
    monkeypatch.setattr(dc, 'device_locks_lock', asyncio.Lock())
    monkeypatch.setattr(dc, 'response_lock', asyncio.Lock())
    answers = {}
    real_log = dc.script_logger.log

    def capture(*args, **kwargs):
        if args and isinstance(args[0], str) and args[0].startswith('<--'):
            request_id = args[0][3:args[0].index('-->')]
            frame = '<--{}-->'.format(request_id)
            answers[request_id] = json.loads(args[0][len(frame):-len(frame)])
        return real_log(*args, **kwargs)
    monkeypatch.setattr(dc.script_logger, 'log', capture)
    return answers


def test_a_slow_device_does_not_delay_another_devices_capture(responses):
    release, entered, built = threading.Event(), threading.Event(), []
    controller = controller_building_slowly(release, entered, built)

    async def go():
        slow = asyncio.create_task(process_input(controller, ['slow', SLOW, 'screen_capture']))
        await asyncio.to_thread(entered.wait, 5)
        # The slow device is being set up; the other one's capture answers now.
        await asyncio.wait_for(process_input(controller, ['fast', FAST, 'screen_capture']), 2)
        assert 'slow' not in responses
        release.set()
        await asyncio.wait_for(slow, 5)
    try:
        asyncio.run(go())
    finally:
        release.set()

    assert base64.b64decode(responses['fast']['data'])[:2] == b'\xff\xd8'
    assert base64.b64decode(responses['slow']['data'])[:2] == b'\xff\xd8'
    assert built == [SLOW]


def test_one_device_is_still_built_once_when_both_lanes_ask_at_once():
    release, entered, built = threading.Event(), threading.Event(), []
    controller = controller_building_slowly(release, entered, built)
    managers = []

    def ask():
        managers.append(controller.initialize_device('adb', {'deviceId': SLOW}))
    threads = [threading.Thread(target=ask) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert entered.wait(5)
    release.set()
    for thread in threads:
        thread.join(5)

    assert built == [SLOW]
    assert len(managers) == 2 and managers[0] is managers[1]

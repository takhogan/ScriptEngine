# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A PiKVM capture never waits forever, and one that hangs does not block the
device's later captures.

On 2026-12-10 the device controller's PiKVM capture sat in the streamer
websocket's recv() for good after a network drop: pikvm_lib then set no
timeout on any socket. The device's capture lane runs one capture at a time, so every
later capture_screen queued behind it and timed out, while engine runs, each
with new connections, captured fine.

pikvm_lib has timeouts since takhogan/pikvm-lib e26217e, and its own tests
check them against a silent server. These check that the manager uses them,
and use fake_pikvm.
"""

import asyncio
import base64
import inspect
import json
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / 'script_actions'))

import ScriptEngine.managers.pikvm_device_manager as pikvm_mod
from ScriptEngine import device_controller as dc
from ScriptEngine.device_controller import DeviceController, capture_deadline_seconds, process_input
from ScriptEngine.managers.pikvm_device_manager import PiKVMDeviceManager

from fake_pikvm import FakeClock, install


@pytest.fixture(autouse=True, scope='module')
def logger_writes_somewhere(tmp_path_factory):
    from ScriptEngine.common.logging.script_logger import ScriptLogger

    logger = ScriptLogger()
    logger.set_log_file_path(str(tmp_path_factory.mktemp('capture-hang-logs') / 'test.txt'))
    return logger


# ---- pikvm_lib's timeouts, as the manager uses them -------------------------
# pikvm_lib's own tests cover the sockets: a silent server's HTTP request,
# websocket recv and streamer wait all end within their timeouts.

def test_the_installed_pikvm_lib_has_the_timeouts_the_manager_passes():
    """An older pikvm_lib (before takhogan/pikvm-lib e26217e) rejects these
    arguments with a TypeError, and has none of these methods."""
    pikvm_lib = pytest.importorskip('pikvm_lib', reason='needs the [pikvm] extra')

    parameters = inspect.signature(pikvm_lib.PiKVM.__init__).parameters
    assert {'http_timeout', 'ws_timeout'} <= set(parameters)
    for method in ('_new_websocket', 'reset_streamer', 'check_connection'):
        assert callable(getattr(pikvm_lib.PiKVM, method, None)), method


def test_the_manager_passes_its_timeouts_to_pikvm_lib(manager):
    assert manager.instance.timeouts == {
        'http_timeout': pikvm_mod.PIKVM_HTTP_TIMEOUT_SECONDS,
        'ws_timeout': pikvm_mod.PIKVM_WEBSOCKET_TIMEOUT_SECONDS,
    }


def test_the_streamer_websocket_comes_from_pikvm_libs_factory(manager, kvmd, monkeypatch):
    """So it has the client's websocket timeout, like every websocket pikvm_lib opens."""
    built = []
    factory = manager.instance._new_websocket
    monkeypatch.setattr(manager.instance, '_new_websocket',
                        lambda activate_streamer=False: built.append(activate_streamer) or factory(activate_streamer))
    kvmd.video = True
    manager.screenshot()
    assert built == [True]
    assert manager.instance.ws_client.streamer_active


# ---- input checks the connection after an idle spell ------------------------

def test_the_first_input_after_an_idle_spell_checks_the_connection(manager, clock):
    manager.key_press('a')
    manager.key_press('b')
    clock.now += pikvm_mod.INPUT_IDLE_CHECK_SECONDS - 1
    manager.click(10, 10)
    assert manager.instance.connection_checks == 1

    clock.now += pikvm_mod.INPUT_IDLE_CHECK_SECONDS + 1
    manager.scroll(-5)
    assert manager.instance.connection_checks == 2
    assert manager.instance.pressed == ['a', 'b']


def test_input_on_a_websocket_that_gives_no_pong_reconnects_it_first(manager, kvmd, clock):
    kvmd.video = True
    manager.screenshot()
    clock.now += 60
    manager.instance.pong = False
    checked_at = clock.now

    manager.key_press('a')

    assert manager.instance.pong is True
    assert manager.instance.pressed == ['a']
    # kvmd restarts the stream for the new connection: warming up again.
    assert manager.streamer_started_at == checked_at


def test_input_fails_when_the_reconnect_cannot_reach_the_pikvm(manager, kvmd):
    manager.instance.pong = False
    kvmd.reachable = False
    with pytest.raises(ConnectionError):
        manager.key_press('a')
    assert manager.instance.pressed == []


# ---- the manager recovers after a failed capture ----------------------------

@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def kvmd(monkeypatch, clock):
    return install(monkeypatch, pikvm_mod, clock)


@pytest.fixture
def manager(kvmd):
    return PiKVMDeviceManager('10.0.0.2', 'admin', 'unused')


def test_a_failed_capture_leaves_no_streamer_websocket_to_trust(manager, kvmd):
    kvmd.video = True
    manager.screenshot()
    streamer_ws = manager.instance.ws_client
    assert streamer_ws.streamer_active and not streamer_ws.closed

    kvmd.reachable = False
    with pytest.raises(ConnectionError):
        manager.screenshot()
    assert streamer_ws.closed
    assert streamer_ws.streamer_active is False

    kvmd.reachable = True
    frame = manager.screenshot()
    assert (frame.shape[1], frame.shape[0]) == kvmd.live_size
    assert manager.instance.ws_client is not streamer_ws
    assert manager.instance.ws_client.streamer_active


def test_a_streamer_kvmd_does_not_report_is_reopened_before_pikvm_libs_snapshot(manager, kvmd):
    kvmd.video = True
    manager.screenshot()
    old_ws = manager.instance.ws_client
    kvmd.reports_source = False

    manager.screenshot()

    assert kvmd.pikvm_lib_snapshots == 1
    assert old_ws.closed
    # pikvm_lib's snapshot ran on a streamer websocket of ours, not one it opened.
    assert manager.instance.ws_client is not old_ws
    assert manager.instance.ws_client.streamer_active


# ---- the device controller: a capture that never returns ---------------------

class StuckManager:
    """A PiKVM manager whose screenshot waits until released."""

    def __init__(self):
        self.release = threading.Event()
        self.entered = threading.Event()

    def screenshot(self):
        self.entered.set()
        self.release.wait(10)
        raise ConnectionError('the connection finally failed')


class WorkingManager:
    def screenshot(self):
        return np.zeros((720, 1280, 3), np.uint8)


DEVICE = 'pikvm:02-10.0.0.2'


def controller_with(manager, built):
    controller = DeviceController.__new__(DeviceController)
    controller._initialize_device_lock = threading.RLock()
    controller.devices = {DEVICE: manager}
    controller.input_source = None
    controller.screenshot_failures = {}
    controller.screenshot_failure_limit_s = 300

    def build(target, device_params=None):
        if device_params['deviceId'] in controller.devices:
            return controller.devices[device_params['deviceId']]
        manager = WorkingManager()
        built.append(manager)
        controller.devices[device_params['deviceId']] = manager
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


def test_a_capture_that_never_returns_frees_the_lane_and_drops_the_manager(monkeypatch, responses):
    monkeypatch.setattr(dc, 'KVM_CAPTURE_DEADLINE_SECONDS', 0.3)
    stuck = StuckManager()
    built = []
    controller = controller_with(stuck, built)

    async def go():
        first = asyncio.create_task(process_input(controller, ['stuck', DEVICE, 'screen_capture']))
        await asyncio.sleep(0.05)
        # Queued behind the stuck one on the device's capture lane.
        second = asyncio.create_task(process_input(controller, ['next', DEVICE, 'screen_capture']))
        await asyncio.wait_for(asyncio.gather(first, second), 5)
        # Let the stuck thread end, or asyncio.run waits for it on exit.
        stuck.release.set()
    asyncio.run(go())

    assert responses['stuck']['data'] is None
    assert responses['stuck']['code'] == 'DEVICE_CAPTURE_STALLED'
    assert DEVICE in responses['stuck']['error']
    # The next capture built a new manager, on new connections, and answered.
    assert len(built) == 1
    assert controller.devices[DEVICE] is built[0]
    assert base64.b64decode(responses['next']['data'])[:2] == b'\xff\xd8'


def test_a_capture_that_returns_in_time_is_answered_as_before(monkeypatch, responses):
    monkeypatch.setattr(dc, 'KVM_CAPTURE_DEADLINE_SECONDS', 5)
    built = []
    working = WorkingManager()
    controller = controller_with(working, built)

    asyncio.run(process_input(controller, ['r1', DEVICE, 'screen_capture']))

    assert base64.b64decode(responses['r1']['data'])[:2] == b'\xff\xd8'
    assert controller.devices[DEVICE] is working and built == []


def test_a_failed_capture_is_not_taken_for_a_stall(monkeypatch, responses):
    """A socket timeout inside the capture is the capture's own error (builtin
    TimeoutError, as socket.timeout is), not a missed deadline."""
    monkeypatch.setattr(dc, 'KVM_CAPTURE_DEADLINE_SECONDS', 5)

    class TimingOut:
        def screenshot(self):
            raise TimeoutError('timed out')

    timing_out = TimingOut()
    controller = controller_with(timing_out, [])

    asyncio.run(process_input(controller, ['r1', DEVICE, 'screen_capture']))

    assert responses['r1'] == {'data': 'device controller error'}
    assert controller.devices[DEVICE] is timing_out


def test_only_a_pikvm_capture_has_a_deadline():
    assert capture_deadline_seconds('pikvm:02-10.0.0.2', 'screen_capture') == dc.KVM_CAPTURE_DEADLINE_SECONDS
    assert capture_deadline_seconds('pikvm:02-10.0.0.2', 'check_status') == dc.KVM_CAPTURE_DEADLINE_SECONDS
    assert capture_deadline_seconds('pikvm:02-10.0.0.2', 'send_keys') is None
    assert capture_deadline_seconds('bluestacks:Pie64_1', 'screen_capture') is None
    assert capture_deadline_seconds('host', 'screen_capture') is None

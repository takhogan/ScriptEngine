"""A PiKVM capture never waits forever, and one that hangs does not block the
device's later captures.

On 2026-12-10 the device controller's PiKVM capture sat in the streamer
websocket's recv() for good after a network drop: pikvm_lib sets no timeout on
any socket. The device's capture lane runs one capture at a time, so every
later capture_screen queued behind it and timed out, while engine runs, each
with new connections, captured fine.

The socket tests talk to a silent server on 127.0.0.1 (it accepts, or answers
the websocket handshake, and then sends nothing), which is what a connection
the network dropped looks like from this side. The rest use fake_pikvm.
"""

import asyncio
import base64
import hashlib
import json
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import requests
import websocket

sys.path.insert(0, str(Path(__file__).resolve().parent / 'script_actions'))

import ScriptEngine.managers.pikvm_device_manager as pikvm_mod
from ScriptEngine import device_controller as dc
from ScriptEngine.device_controller import DeviceController, capture_deadline_seconds, process_input
from ScriptEngine.managers.pikvm_device_manager import PiKVMDeviceManager
from pikvm_lib.pikvm_streamer import PiKVMStreamer

from fake_pikvm import FakeClock, install


@pytest.fixture(autouse=True, scope='module')
def logger_writes_somewhere(tmp_path_factory):
    from ScriptEngine.common.logging.script_logger import ScriptLogger

    logger = ScriptLogger()
    logger.set_log_file_path(str(tmp_path_factory.mktemp('capture-hang-logs') / 'test.txt'))
    return logger


# ---- a server that goes silent ----------------------------------------------

class SilentServer:
    """Accepts connections on 127.0.0.1 and, with `websocket`, completes the
    websocket handshake; then sends nothing, ever. Closed by stop()."""

    def __init__(self, websocket_handshake=False):
        self.websocket_handshake = websocket_handshake
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.connections = []
        self.stopped = threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while not self.stopped.is_set():
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.connections.append(connection)
            if self.websocket_handshake:
                request = b''
                while b'\r\n\r\n' not in request:
                    request += connection.recv(4096)
                key = next(line.split(b':', 1)[1].strip() for line in request.split(b'\r\n')
                           if line.lower().startswith(b'sec-websocket-key'))
                accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
                connection.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                                   b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')

    def stop(self):
        self.stopped.set()
        self.listener.close()
        for connection in self.connections:
            connection.close()


@pytest.fixture
def silent_websocket():
    server = SilentServer(websocket_handshake=True)
    yield server
    server.stop()


@pytest.fixture
def silent_http():
    server = SilentServer()
    yield server
    server.stop()


def local_websocket_client(port):
    """The engine's PiKVMWebsocket, on ws:// to the local server: its own
    _connect, without the PiKVM's TLS and login."""
    client = pikvm_mod.PiKVMWebsocket.__new__(pikvm_mod.PiKVMWebsocket)
    client.base_url = 'ws://127.0.0.1:{}/'.format(port)
    client.base_wss = '/api/ws?stream=1'
    client.headers = {}
    client.certificate_trusted = True
    client.max_retries = 1
    client.retry_delay = 0
    client.streamer_active = True
    import logging
    client.logger = logging.getLogger('test-pikvm')
    client.ws = client._connect()
    return client


def test_the_streamer_wait_ends_on_a_websocket_that_sends_nothing(monkeypatch, silent_websocket):
    """pikvm_lib's own streamer wait, as in the stuck capture's stack: it ends
    within its limit plus one read, where it waited forever before."""
    monkeypatch.setattr(pikvm_mod, 'PIKVM_WEBSOCKET_TIMEOUT_SECONDS', 0.3)
    client = local_websocket_client(silent_websocket.port)
    assert client.ws.gettimeout() == 0.3
    streamer = SimpleNamespace(ws_client=client, logger=client.logger)

    started = time.monotonic()
    assert PiKVMStreamer._await_streamer_initialization(streamer, timeout=1) is False
    assert time.monotonic() - started < 3


def test_a_recv_on_a_websocket_that_sends_nothing_times_out(monkeypatch, silent_websocket):
    monkeypatch.setattr(pikvm_mod, 'PIKVM_WEBSOCKET_TIMEOUT_SECONDS', 0.3)
    client = local_websocket_client(silent_websocket.port)
    with pytest.raises(websocket.WebSocketTimeoutException):
        client.get_json_message()


def bare_client():
    """The engine's PiKVM client without its constructor's requests."""
    client = pikvm_mod.PiKVM.__new__(pikvm_mod.PiKVM)
    client.headers = {}
    client.certificate_trusted = False
    return client


def test_an_http_request_to_a_server_that_sends_nothing_times_out(monkeypatch, silent_http):
    monkeypatch.setattr(pikvm_mod, 'PIKVM_HTTP_TIMEOUT_SECONDS', (1.0, 0.3))
    client = bare_client()
    client._call = lambda path, options=None: 'http://127.0.0.1:{}{}'.format(silent_http.port, path)

    started = time.monotonic()
    with pytest.raises(requests.exceptions.ReadTimeout):
        client._get('/api/streamer')
    assert time.monotonic() - started < 3


def test_every_request_has_a_timeout(monkeypatch):
    sent = []
    monkeypatch.setattr(pikvm_mod, 'requests', SimpleNamespace(
        get=lambda url, **kwargs: sent.append(('get', url, kwargs)),
        post=lambda url, **kwargs: sent.append(('post', url, kwargs)),
    ))
    client = bare_client()
    client._call = lambda path, options=None: 'https://pikvm' + path

    client._get('/api/streamer')
    client._post('/api/hid/events/send_key', 'key=Enter')
    client._post('/api/msd/write', timeout=600)

    assert [kwargs['timeout'] for _, _, kwargs in sent] == [
        pikvm_mod.PIKVM_HTTP_TIMEOUT_SECONDS, pikvm_mod.PIKVM_HTTP_TIMEOUT_SECONDS, 600]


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

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A stand-in for a PiKVM, at pikvm_lib's seams: the PiKVM client and the
websocket the manager opens to keep kvmd's streamer running.

FakeKvmd is the PiKVM's side: whether the target sends video, whether the PiKVM
answers at all, and kvmd's answers to GET /api/streamer and
GET /api/streamer/snapshot as kvmd gives them:
- the streamer runs only while a stream=1 websocket is open, and its state is
  {"streamer": null} until then;
- a streamer that has just started reports its source offline for a moment
  even when the target sends video;
- a snapshot refuses (503, JSON) while the source is offline, unless asked with
  allow_offline=1, when it answers the streamer's 640x480 no-video frame.
"""

from types import SimpleNamespace

import cv2
import numpy as np
from PIL import Image

NO_VIDEO_SIZE = (640, 480)
LIVE_FILL = 200


class FakeClock:
    """time.monotonic and time.sleep, by hand: sleep only moves the clock."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def as_time_module(self):
        return SimpleNamespace(monotonic=self, sleep=self.sleep, time=self)


class FakeResponse:
    def __init__(self, status_code, content_type, content=b''):
        self.status_code = status_code
        self.headers = {'Content-Type': content_type}
        self.content = content


def jpeg(image):
    return cv2.imencode('.jpg', image)[1].tobytes()


def no_video_image():
    width, height = NO_VIDEO_SIZE
    image = np.zeros((height, width, 3), np.uint8)
    cv2.putText(image, '< NO LIVE VIDEO >', (180, 245), cv2.FONT_HERSHEY_PLAIN, 1.5, (160, 160, 160), 2)
    return image


def is_no_video_frame(frame):
    return (frame.shape[1], frame.shape[0]) == NO_VIDEO_SIZE and frame.mean() < 50


class FakeKvmd:
    def __init__(self, clock):
        self.clock = clock
        self.video = False
        self.reachable = True
        self.live_size = (1280, 720)
        # How long a streamer that has just started reports its source offline
        # even though the target sends video.
        self.source_online_after_s = 0.5
        self.streamer_started_at = None
        # Set to drop the video just before the next snapshot.
        self.drop_video_before_snapshot = False
        # Set for a kvmd whose streamer state never reports a source.
        self.reports_source = True
        self.requests = 0
        self.state_requests = 0
        self.snapshots = []
        self.pikvm_lib_snapshots = 0

    def answer(self):
        self.requests += 1
        if not self.reachable:
            raise ConnectionError('PiKVM 10.0.0.2 does not answer')

    def start_streamer(self):
        self.streamer_started_at = self.clock()

    def stop_streamer(self):
        self.streamer_started_at = None

    def source_online(self):
        return (
            self.video
            and self.streamer_started_at is not None
            and self.clock() - self.streamer_started_at >= self.source_online_after_s
        )

    def streamer_state(self):
        if self.streamer_started_at is None:
            return {'streamer': None}
        if not self.reports_source:
            return {'streamer': {}}
        return {'streamer': {'source': {'online': self.source_online()}}}

    def live_image(self):
        width, height = self.live_size
        return np.full((height, width, 3), LIVE_FILL, np.uint8)

    def snapshot(self, allow_offline):
        if self.drop_video_before_snapshot:
            self.drop_video_before_snapshot = False
            self.video = False
        self.snapshots.append(allow_offline)
        if self.streamer_started_at is None:
            return FakeResponse(503, 'application/json', b'{"ok": false}')
        if self.source_online():
            return FakeResponse(200, 'image/jpeg', jpeg(self.live_image()))
        if allow_offline:
            return FakeResponse(200, 'image/jpeg', jpeg(no_video_image()))
        return FakeResponse(503, 'application/json', b'{"ok": false}')


class FakeWebsocket:
    def __init__(self, kvmd, activate_streamer=False):
        if activate_streamer:
            kvmd.answer()
        self.kvmd = kvmd
        self.streamer_active = activate_streamer
        self.closed = False
        if activate_streamer:
            kvmd.start_streamer()

    def _ensure_connection(self):
        return True

    def close(self, **kwargs):
        self.closed = True
        if self.streamer_active:
            self.kvmd.stop_streamer()


class FakePiKVM:
    """pikvm_lib's PiKVM client. `kvmd` is set by the test before the manager
    builds one."""

    kvmd = None

    def __init__(self, hostname, username, password, **timeouts):
        self.timeouts = timeouts
        self.hostname = hostname
        self.username = username
        self.password = password
        self.secret = None
        self.certificate_trusted = False
        # pikvm_lib opens it in the constructor (the run's device set-up), for
        # keys and the mouse; the manager replaces it with a stream=1 one.
        self.ws_client = FakeWebsocket(self.kvmd)
        self.width = None
        self.height = None
        self.pressed = []
        self.clicks = []
        self.moves = []
        self.connection_checks = 0
        # Set for a websocket that gives no pong: check_connection reconnects it.
        self.pong = True

    def _new_websocket(self, activate_streamer=False):
        return FakeWebsocket(self.kvmd, activate_streamer=activate_streamer)

    def reset_streamer(self):
        if self.ws_client is None or not self.ws_client.streamer_active:
            return
        self.ws_client.close(timeout=0)
        self.ws_client.streamer_active = False

    def check_connection(self, timeout=3.0, reconnect=True):
        self.connection_checks += 1
        if self.pong:
            return True
        if reconnect:
            self.kvmd.answer()
            self.pong = True
            if self.ws_client.streamer_active:
                self.kvmd.start_streamer()
        return False

    def get_streamer_state(self):
        self.kvmd.answer()
        self.kvmd.state_requests += 1
        return self.kvmd.streamer_state()

    def _get(self, path, options=None):
        self.kvmd.answer()
        assert path == '/api/streamer/snapshot'
        return self.kvmd.snapshot(options == 'allow_offline=1')

    def get_streamer_image(self):
        """pikvm_lib's own snapshot: waits 30 s for the source, then raises."""
        self.kvmd.answer()
        self.kvmd.pikvm_lib_snapshots += 1
        if not self.kvmd.video:
            self.kvmd.clock.now += 30
            raise Exception('Failed to initialize streamer')
        return Image.fromarray(self.kvmd.live_image())

    def press(self, key, delay=0.05):
        self.pressed.append(key)

    def send_mouse_move_event(self, x, y):
        self.moves.append((x, y, self.width, self.height))

    def send_click(self, button):
        self.clicks.append(button)

    def send_mouse_wheel_event(self, delta):
        self.wheel = getattr(self, 'wheel', []) + [delta]


def install(monkeypatch, pikvm_mod, clock):
    """Replace pikvm_lib in the manager's module with a fake PiKVM; answers its kvmd."""
    kvmd = FakeKvmd(clock)
    monkeypatch.setattr(FakePiKVM, 'kvmd', kvmd)
    monkeypatch.setattr(pikvm_mod, 'PiKVM', FakePiKVM)
    monkeypatch.setattr(pikvm_mod, 'time', clock.as_time_module())
    return kvmd

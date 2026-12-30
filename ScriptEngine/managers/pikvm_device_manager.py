# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors

from .device_manager import DeviceManager
from typing import List
import os

from ScriptEngine.common.constants.script_engine_constants import LOGS_FOLDER

# pikvm_lib opens its log file when it is imported, at PIKVM_LIB_LOG_FILE or
# else a cwd-relative pikvm.log. The packaged controller runs us from its
# install folder (the directory containing the .app on macOS), so point it at
# the logs folder before the import.
if 'PIKVM_LIB_LOG_FILE' not in os.environ:
    os.makedirs(LOGS_FOLDER, exist_ok=True)
    os.environ['PIKVM_LIB_LOG_FILE'] = os.path.join(LOGS_FOLDER, 'pikvm.log')

try:
    from pikvm_lib import PiKVM
except ImportError:
    # pikvm-lib is the [pikvm] extra (GPL-3.0); without it the manager still
    # imports, and only connecting to a PiKVM fails.
    PiKVM = None
import cv2
import numpy
import threading
import time
from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.helpers.click_path_generator import ClickPathGenerator
from ScriptEngine.helpers.live_input import clamp_live_duration_ms, live_drag_points
from ScriptEngine.helpers.typeable_text import prepare_typed_keys

script_logger = ScriptLogger()

KEY_HOLD_SECONDS = 0.1
KEY_GAP_SECONDS = 0.1

SNAPSHOT_PATH = '/api/streamer/snapshot'
# kvmd runs its streamer (ustreamer) only while a client asks for the stream,
# and a streamer that has just started reports its source offline until the
# first frames arrive. So "offline" counts as no video only once the streamer
# has run this long; "online" counts at once.
STREAMER_WARMUP_SECONDS = 3.0
# How long a screenshot waits for kvmd to report the source either way before
# it falls back to pikvm_lib's own snapshot, which waits up to 30 s.
SOURCE_STATE_TIMEOUT_SECONDS = STREAMER_WARMUP_SECONDS + 3.0
SOURCE_STATE_POLL_SECONDS = 0.25
NO_VIDEO_CAUSE = 'no HDMI signal: target asleep, off, disconnected, or in firmware that drives no display'

# pikvm_lib's timeouts, tighter than its defaults. Before it had any, a call on
# a connection the network dropped waited forever: on 2026-12-10 the device
# controller's capture sat in the streamer websocket's recv() from 09:38 on,
# after a ZeroTier drop, and every later capture_screen of the PiKVM queued
# behind it. With these a dead connection fails the call within seconds, and
# the next one reconnects.
# (connect, read) for HTTP: read is the longest gap between bytes, so a
# snapshot that is still arriving is not cut off.
PIKVM_HTTP_TIMEOUT_SECONDS = (10.0, 15.0)
# A websocket's connect, and each send and recv on it.
PIKVM_WEBSOCKET_TIMEOUT_SECONDS = 15.0
# A websocket the network dropped without either side noticing takes sends
# without an error, so keys and clicks would go nowhere. The first input after
# the websocket has been idle this long waits for kvmd's pong to a ping
# (pikvm_lib's check_connection), and reconnects when none comes within
# INPUT_CHECK_TIMEOUT_SECONDS. A burst of input pays for one check.
INPUT_IDLE_CHECK_SECONDS = 10.0
INPUT_CHECK_TIMEOUT_SECONDS = 3.0


class PiKVMDeviceManager(DeviceManager):
    def __init__(self, hostname, username, password, input_source=None):
        if PiKVM is None:
            from ScriptEngine.common.device_errors import DEVICE_EXTRAS, MissingDeviceExtraError
            raise MissingDeviceExtraError(DEVICE_EXTRAS['pikvm'][1])
        try:
            self.instance = PiKVM(
                hostname, username, password,
                http_timeout=PIKVM_HTTP_TIMEOUT_SECONDS,
                ws_timeout=PIKVM_WEBSOCKET_TIMEOUT_SECONDS,
            )
        except TypeError as e:
            if 'timeout' not in str(e):
                raise
            # PyPI's pikvm-lib 0.5.0 has no timeouts; the engine needs the fork
            # the [pikvm] extra and setup/venv_requirements.txt pin.
            from ScriptEngine.common.device_errors import DeviceUnavailableError
            raise DeviceUnavailableError(
                'PiKVM: the installed pikvm-lib takes no timeouts ({}). Install the one '
                "pip install 'screenplan[pikvm]' pins.".format(e)) from e
        if input_source is not None:
            self.input_source = input_source
            self.dummy_mode = True
        else:
            self.dummy_mode = False
        self.hostname = hostname
        self.width = None
        self.height = None
        self.xmax = None
        self.ymax = None
        self.video_online = None
        # When the streamer websocket was last (re)opened: see STREAMER_WARMUP_SECONDS.
        self.streamer_started_at = None
        # Log threads take screenshots of their own; one websocket for all of them.
        self.screenshot_lock = threading.Lock()
        # When input was last sent: see INPUT_IDLE_CHECK_SECONDS.
        self.last_input_at = None

    
    def ensure_device_initialized(self):
        if self.width is None or self.height is None:
            if self.dummy_mode:
                self.width = self.input_source["width"]
                self.height = self.input_source["height"]
                self.xmax = self.width
                self.ymax = self.height
                script_logger.log('PiKVMDeviceManager: script in dummy mode, initialized to input source')
                return
            # screenshot() sets the size from the frame it gets.
            self.screenshot()

    def set_screen_size(self, width, height):
        """The size clicks are placed in. A live frame sets it whenever it
        differs (the target's resolution changes between its firmware, the boot
        and Windows), and the no-video frame only while there is no other."""
        if (width, height) == (self.width, self.height):
            return
        if self.width is not None:
            script_logger.log('PiKVMDeviceManager: {} screen size changed from {}x{} to {}x{}'.format(
                self.hostname, self.width, self.height, width, height))
        self.width = width
        self.height = height
        self.xmax = width
        self.ymax = height
        self.click_path_generator = ClickPathGenerator(2, 3, width, height, 45, 0.4)
        # pikvm_lib scales mouse moves by the size it took from its first
        # snapshot, and never updates it.
        self.instance.width = width
        self.instance.height = height

    
    def get_status(self):
        try:
            screenshot = self.screenshot()
            return "online"
        except Exception as e:
            script_logger.log('PiKVMDeviceManager: get_status', e, level='error')
            return "offline"

    def start_device(self):
        return self.instance.set_atx_power(action="on")
    
    def stop_device(self):
        return self.instance.set_atx_power(action="off")
    
    def screenshot(self):
        """The target's screen, or, while it sends no video, the PiKVM's own
        no-video frame (640x480, "< NO LIVE VIDEO >"), within a second or two
        either way. kvmd's streamer state says whether its source is online.
        pikvm_lib's snapshot instead waits up to 30 s for the source to come
        online and then raises, so a target with no signal (a BitLocker PIN
        prompt, a sleeping or switched-off PC) cost every detect 30 s and
        could not be told apart from a PiKVM that cannot be reached."""
        with self.screenshot_lock:
            try:
                return self.screenshot_unlocked()
            except Exception:
                # The streamer websocket may be the connection that failed
                # (or one the network dropped without either side noticing):
                # the next screenshot opens a new one rather than trusting it.
                self.reset_streamer()
                raise

    def screenshot_unlocked(self):
        self.start_streamer()
        online = self.source_online()
        if online:
            frame = self.snapshot(allow_offline=False)
            if frame is not None:
                return self.live_frame(frame)
            # The source went away between the two requests.
            online = self.source_online()
        if online is False:
            frame = self.snapshot(allow_offline=True)
            if frame is None:
                raise Exception('PiKVM streamer reports no video source ({}) and gave no no-video frame'.format(NO_VIDEO_CAUSE))
            return self.no_video_frame(frame)
        # kvmd did not report the source in time: pikvm_lib's own snapshot.
        # kvmd reports no source when it runs no streamer, which it does
        # when our stream=1 websocket is gone on its side however alive it
        # looks on ours, so it starts from a new one.
        script_logger.log('PiKVMDeviceManager: {} streamer state did not report its source within {:.0f}s, taking pikvm_lib\'s snapshot on a new streamer websocket'.format(
            self.hostname, SOURCE_STATE_TIMEOUT_SECONDS), level='info')
        self.reset_streamer()
        self.start_streamer()
        return self.live_frame(self.pikvm_lib_snapshot())

    def reset_streamer(self):
        """Close the streamer websocket and mark it inactive, so the next
        screenshot (start_streamer, or pikvm_lib's own) opens a new one. Keys
        sent in between reconnect it themselves: pikvm_lib pings before each
        send and reconnects a closed websocket."""
        self.instance.reset_streamer()
        self.streamer_started_at = None

    def start_streamer(self):
        """Open the websocket that keeps kvmd's streamer running (stream=1),
        as pikvm_lib does before a snapshot, without its 30 s wait."""
        ws_client = self.instance.ws_client
        if ws_client is not None and getattr(ws_client, 'streamer_active', False):
            # It pings, and reconnects (so restarts the stream) when that fails.
            if not ws_client._ensure_connection():
                self.streamer_started_at = time.monotonic()
            return
        if ws_client is not None:
            try:
                ws_client.close()
            except Exception:
                pass
        self.instance.ws_client = None
        # With the client's websocket timeout, like every websocket it opens.
        self.instance.ws_client = self.instance._new_websocket(activate_streamer=True)
        self.streamer_started_at = time.monotonic()

    def source_online(self):
        """kvmd's word on the streamer's video source (GET /api/streamer): True,
        False, or None when it gave neither in SOURCE_STATE_TIMEOUT_SECONDS."""
        started = time.monotonic()
        while True:
            state = self.instance.get_streamer_state() or {}
            streamer = state.get('streamer') or {}
            source = streamer.get('source') or {}
            if 'online' in source:
                if source['online']:
                    return True
                warm_since = self.streamer_started_at or 0
                if time.monotonic() - warm_since >= STREAMER_WARMUP_SECONDS:
                    return False
            if time.monotonic() - started >= SOURCE_STATE_TIMEOUT_SECONDS:
                return None
            time.sleep(SOURCE_STATE_POLL_SECONDS)

    def snapshot(self, allow_offline):
        """kvmd's snapshot as a BGR image, or None when it has none: without
        allow_offline it refuses while the source is offline; with it, it
        answers the streamer's no-video frame."""
        response = self.instance._get(SNAPSHOT_PATH, 'allow_offline=1' if allow_offline else None)
        content_type = response.headers.get('Content-Type', '')
        if response.status_code != 200 or not content_type.startswith('image/'):
            return None
        frame = cv2.imdecode(numpy.frombuffer(response.content, numpy.uint8), cv2.IMREAD_COLOR)
        return frame

    def pikvm_lib_snapshot(self):
        try:
            pil_image = self.instance.get_streamer_image()
        except Exception as e:
            # pikvm_lib waits 30s for the streamer to report its video source
            # online, then raises this.
            if str(e) == 'Failed to initialize streamer':
                raise Exception('PiKVM streamer reported no video source within 30s ({})'.format(NO_VIDEO_CAUSE)) from e
            raise
        return cv2.cvtColor(numpy.array(pil_image), cv2.COLOR_RGB2BGR)

    def live_frame(self, frame):
        if self.video_online is False:
            script_logger.log('PiKVMDeviceManager: {} has video again ({}x{})'.format(
                self.hostname, frame.shape[1], frame.shape[0]))
        self.video_online = True
        self.set_screen_size(frame.shape[1], frame.shape[0])
        return frame

    def no_video_frame(self, frame):
        if self.video_online is not False:
            script_logger.log('PiKVMDeviceManager: {} has no video source ({}): screenshots are the PiKVM\'s {}x{} no-video frame until it has'.format(
                self.hostname, NO_VIDEO_CAUSE, frame.shape[1], frame.shape[0]))
        self.video_online = False
        if self.width is None:
            # Clicks need a size; the first live frame replaces it.
            self.set_screen_size(frame.shape[1], frame.shape[0])
        return frame
    
    def check_input_connection(self):
        """Before input, after the websocket has been idle INPUT_IDLE_CHECK_SECONDS:
        wait for kvmd's pong, and reconnect when none comes (the reconnect's own
        error, a PiKVM that cannot be reached, is raised). Under the screenshot
        lock, so it never reads the websocket while a screenshot waits on it."""
        if self.dummy_mode:
            return
        now = time.monotonic()
        idle = self.last_input_at is None or now - self.last_input_at > INPUT_IDLE_CHECK_SECONDS
        self.last_input_at = now
        if not idle:
            return
        with self.screenshot_lock:
            if self.instance.check_connection(timeout=INPUT_CHECK_TIMEOUT_SECONDS):
                return
            script_logger.log('PiKVMDeviceManager: {} websocket gave no pong within {:.0f}s; reconnected it before sending input'.format(
                self.hostname, INPUT_CHECK_TIMEOUT_SECONDS), level='info')
            ws_client = self.instance.ws_client
            if ws_client is not None and getattr(ws_client, 'streamer_active', False):
                # kvmd starts the stream again for the new connection.
                self.streamer_started_at = time.monotonic()

    def key_down(self, key):
        self.check_input_connection()
        return self.instance.keyDown(key)
    
    def key_up(self, key):
        self.check_input_connection()
        return self.instance.keyUp(key)
    
    def prepare_typed_keys(self, keys, secret_flags):
        """The keys of a keyboard action as they are to be sent, or
        UntypeableTextError when its text holds a character this keyboard has
        no key for (typeable_text). The engine's own check: an older pikvm_lib
        would drop such a character, or type a CRLF as two Enters."""
        return prepare_typed_keys(keys, secret_flags)

    def key_press(self, key):
        # Back-to-back key events get dropped by a target in firmware (the
        # BitLocker PIN prompt lost digits and its Enter), so hold each key
        # and leave a gap before the next one.
        self.check_input_connection()
        self.instance.press(key, delay=KEY_HOLD_SECONDS)
        time.sleep(KEY_GAP_SECONDS)
    
    def hid_state(self):
        """What kvmd reports of the keyboard it emulates (GET /api/hid):
        whether the target has it online as a USB keyboard, and its LEDs, which
        the target sets. A key sent while the keyboard is offline goes nowhere.
        kvmd acknowledges no key event, so this is the only word from the target
        side while there is no video."""
        if self.dummy_mode:
            return None
        state = self.instance.get_endpoint_state('/api/hid')
        keyboard = state.get('keyboard') or {}
        return {
            'online': state.get('online'),
            'keyboard_online': keyboard.get('online'),
            'leds': keyboard.get('leds') or {},
        }

    def hotkey(self, keys):
        """A chord, its keys as one list as every device manager takes them:
        each key down in order, then up in reverse (ctrl, a: ctrl down, a down,
        a up, ctrl up). This took *keys and passed the list on as one key, and
        pikvm_lib's keyDown failed on it (unhashable type: 'list'), so no
        hotkey worked on a PiKVM.

        Every key is checked before any is sent, so a chord with a character
        the keyboard has no key for presses nothing (UntypeableTextError). A
        key that went down is released even if a later one fails, so no Ctrl
        stays held on the target. Held and spaced like key_press: a target in
        firmware drops back-to-back key events."""
        keys = [keys] if isinstance(keys, str) else list(keys)
        prepare_typed_keys(keys, [False] * len(keys))
        self.check_input_connection()
        pressed = []
        try:
            for key in keys:
                self.instance.keyDown(key)
                pressed.append(key)
                time.sleep(KEY_HOLD_SECONDS)
        finally:
            for key in reversed(pressed):
                self.instance.keyUp(key)
                time.sleep(KEY_GAP_SECONDS)
    
    def mouse_down(self, x, y, button="left"):
        self.check_input_connection()
        self.instance.send_mouse_move_event(x, y)
        return self.instance.send_mouse_event(button, "true")
    
    def mouse_up(self, x, y, button="left"):
        self.check_input_connection()
        self.instance.send_mouse_move_event(x, y)
        return self.instance.send_mouse_event(button, "false")
    
    def smooth_move(self, source_x, source_y, target_x, target_y, drag=False,button="left"):
        frac_source_x = (source_x / self.width)
        frac_target_x = (target_x / self.width)
        frac_source_y = (source_y / self.height)
        frac_target_y = (target_y / self.height)
        delta_x, delta_y = self.click_path_generator.generate_click_path(
            frac_source_x, frac_source_y,
            frac_target_x, frac_target_y
        )
        if self.dummy_mode:
            script_logger.log('PiKVM CONTROLLER: script running in dummy mode, adb click and drag returning')
            return delta_x, delta_y

        self.check_input_connection()
        traverse_x = source_x
        traverse_y = source_y
        for delta_pair in zip(delta_x, delta_y):
            self.instance.send_mouse_move_event(traverse_x + delta_pair[0], traverse_y + delta_pair[1])
            traverse_x += delta_pair[0]
            traverse_y += delta_pair[1]
        script_logger.log(f'PiKVM CONTROLLER: smooth move ${str(frac_source_x)}, ${str(frac_source_y)}, ${str(frac_target_x)}, ${str(frac_target_y)}=', level='debug')
        return delta_x, delta_y
    
    def click(self, x, y, button="left"):
        self.check_input_connection()
        self.instance.send_mouse_move_event(x, y)
        return self.instance.send_click(button)
    
    def click_and_drag(self, x1, y1, x2, y2, mouse_down=True, mouse_up=True):
        if mouse_down:
            self.mouse_down(x1, y1)
        delta_x, delta_y = self.smooth_move(x1, y1, x2, y2)
        if mouse_up:
            self.mouse_up(x2, y2)
        return delta_x, delta_y

    def live_drag(self, x1, y1, x2, y2, duration_ms):
        """The editor's drag (helpers/live_input.py): button down at the start,
        a few absolute moves over duration_ms, up at the end."""
        if self.dummy_mode:
            script_logger.log('PiKVM CONTROLLER: script running in dummy mode, live drag returning')
            return
        duration_ms = clamp_live_duration_ms(duration_ms)
        points = live_drag_points(x1, y1, x2, y2)
        pause = duration_ms / 1000 / len(points)
        self.mouse_down(x1, y1)
        try:
            for x, y in points:
                self.instance.send_mouse_move_event(x, y)
                time.sleep(pause)
        finally:
            self.mouse_up(x2, y2)
    
    def scroll(self, delta):
        self.check_input_connection()
        return self.instance.send_mouse_wheel_event(delta)
    
    def list_applications(self) -> dict[str, str]:
        """List installed applications on PiKVM device - not implemented"""
        script_logger.log(f"PiKVMDeviceManager: list_applications not implemented for PiKVM")
        return {}
    
    def start_application(self, application_path : str, args : List[str] | None):
        """Start an application on PiKVM device - not implemented"""
        script_logger.log(f"PiKVMDeviceManager: start_application not implemented for PiKVM - {application_path}")
        pass
    
    def stop_application(self, application_name):
        """Stop an application on PiKVM device - not implemented"""
        script_logger.log(f"PiKVMDeviceManager: stop_application not implemented for PiKVM - {application_name}")
        pass
    

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""screenplan.devices: one typed Device over the engine's device managers.

    from screenplan import devices
    phone = devices.connect("adb:SERIAL")
    screen = phone.screenshot()          # numpy array, H x W x 3, BGR (OpenCV's order)
    phone.click(540, 1200)
    phone.type_text("hello")
    phone.close()

URIs, as ``screenplan run --device`` takes them:

* ``adb:SERIAL``: an Android device. A ``host_devices_config.json`` entry of
  that id is used (a controller registered it); otherwise any device that
  ``adb devices`` lists as ready under that serial, such as a phone on this
  machine's USB.
* ``pikvm:NAME``: a PiKVM from ``host_devices_config.json`` (the ``[pikvm]``
  extra).
* ``host``: this machine's own screen (the ``[desktop]`` extra and a display).
* ``ios:UDID``: an iOS device, screenshots only (the ``[ios]`` extra).
* ``sim:PACK_FOLDER[?seed=N&start=RUN]``: a simulated device replaying a sim
  pack; with no ``start``, its first recorded run. While one is open, the
  engine's own clock in this process is the sim's virtual clock; close it
  (or use ``with``) to put the wall clock back.
* ``file:IMAGE``: a still image; inputs are accepted and do nothing.

``host_devices_config.json`` is read from the data root
(``$SCREENPLAN_DATA_ROOT``, else the per-user app data folder), fixed the
first time the engine is imported in this process.

Coordinates are screenshot pixels. ``scroll(dx, dy)``: positive ``dy`` moves
the view down (the content up), as a finger swiping up or a wheel turned
toward you; on a touch device it is a swipe of that many pixels, on a mouse a
number of wheel steps.
"""
from __future__ import annotations

import json
import os
from typing import Any, List, Optional, Protocol, Sequence, runtime_checkable
from urllib.parse import parse_qsl

__all__ = ['Device', 'DeviceUnavailable', 'UnsupportedInput', 'connect']

_SCHEMES = ('adb', 'avd', 'bluestacks', 'pikvm', 'ios', 'sim', 'file')
_SLOT = 'device0'


class DeviceUnavailable(Exception):
    """The device cannot be reached, or the URI names none."""


class UnsupportedInput(NotImplementedError):
    """This kind of device cannot take this input."""


@runtime_checkable
class Device(Protocol):
    """A screen to read and to send input to."""

    uri: str
    kind: str  # 'adb', 'kvm', 'host', 'ios', 'sim' or 'file'

    @property
    def size(self) -> tuple:
        """(width, height) in screenshot pixels."""

    def screenshot(self) -> Any:
        """The screen now: a numpy array, height x width x 3, BGR."""

    def click(self, x: int, y: int) -> None:
        """A tap or a left click."""

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration_ms: Optional[int] = None) -> None:
        """Press at (x1, y1), move to (x2, y2), release."""

    def key(self, key: str) -> None:
        """Press one key by its engine name ("enter", "a", "backspace"), or a
        chord joined by "+" ("ctrl+a") where the device has a keyboard."""

    def type_text(self, text: str) -> None:
        """Type text, one key per character."""

    def scroll(self, dx: int, dy: int, x: Optional[int] = None, y: Optional[int] = None) -> None:
        """Scroll at (x, y), the middle of the screen by default."""

    def close(self) -> None:
        """Let the device go."""


class _Device:
    """A Device over one engine device manager; each kind's differing
    signatures are adapted here."""

    def __init__(self, uri: str, kind: str, manager, controller=None):
        self.uri = uri
        self.kind = kind
        self._manager = manager
        self._controller = controller
        self._closed = False

    def __repr__(self):
        return '<screenplan Device {} ({})>'.format(self.uri, self.kind)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _live(self):
        if self._closed:
            raise DeviceUnavailable('{} is closed'.format(self.uri))
        return self._manager

    @property
    def size(self) -> tuple:
        manager = self._live()
        width, height = getattr(manager, 'width', None), getattr(manager, 'height', None)
        if width is None or height is None:
            shape = self.screenshot().shape
            width, height = shape[1], shape[0]
        return int(width), int(height)

    def screenshot(self):
        image = self._live().screenshot()
        if image is None:
            raise DeviceUnavailable('{} gave no screenshot'.format(self.uri))
        return image

    def click(self, x: int, y: int) -> None:
        manager = self._live()
        if self.kind in ('host', 'kvm'):
            manager.click(int(x), int(y), 'left')
        elif self.kind == 'ios':
            raise UnsupportedInput('iOS devices are read-only for now: no click')
        else:
            manager.click(int(x), int(y))

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration_ms: Optional[int] = None) -> None:
        manager = self._live()
        if self.kind == 'ios':
            raise UnsupportedInput('iOS devices are read-only for now: no drag')
        points = (int(x1), int(y1), int(x2), int(y2))
        if duration_ms is not None and hasattr(manager, 'live_drag'):
            manager.live_drag(*points, int(duration_ms))
        else:
            manager.click_and_drag(*points)

    def key(self, key: str) -> None:
        manager = self._live()
        if self.kind == 'ios':
            raise UnsupportedInput('iOS devices are read-only for now: no keys')
        keys = [part for part in str(key).split('+') if part] if len(str(key)) > 1 else [str(key)]
        if len(keys) > 1:
            if self.kind == 'adb':
                # The adb manager would send a chord to this machine's own keyboard.
                raise UnsupportedInput('an Android device takes one key at a time, not {!r}'.format(key))
            manager.hotkey(keys)
        else:
            manager.key_press(keys[0])

    def type_text(self, text: str) -> None:
        manager = self._live()
        if self.kind == 'ios':
            raise UnsupportedInput('iOS devices are read-only for now: no typing')
        keys, flags = list(str(text)), [False] * len(str(text))
        prepare = getattr(manager, 'prepare_typed_keys', None)
        if prepare is not None:
            # A PiKVM checks it can type the text exactly, or refuses it.
            keys, flags = prepare(keys, flags)
        for key in keys:
            manager.key_press(key)

    def scroll(self, dx: int, dy: int, x: Optional[int] = None, y: Optional[int] = None) -> None:
        manager = self._live()
        if x is None or y is None:
            width, height = self.size
            x = width // 2 if x is None else x
            y = height // 2 if y is None else y
        x, y, dx, dy = int(x), int(y), int(dx), int(dy)
        if self.kind in ('adb', 'sim', 'file'):
            # A swipe: the finger moves against the scroll.
            manager.click_and_drag(x, y, x - dx, y - dy)
        elif self.kind in ('host', 'kvm'):
            if dx:
                raise UnsupportedInput('{} scrolls vertically only'.format(self.kind))
            # The wheel's own sign: positive is up.
            if self.kind == 'host':
                manager.scroll(x, y, -dy)
            else:
                manager.scroll(-dy)
        else:
            raise UnsupportedInput('{} devices do not scroll'.format(self.kind))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.kind == 'sim':
            _sim_closed()
        closer = getattr(self._manager, 'close', None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass


class _StillImage:
    """A file: device: the image, and inputs that do nothing (recorded in ``inputs``)."""

    def __init__(self, path: str):
        import cv2
        self.image = cv2.imread(path)
        if self.image is None:
            raise DeviceUnavailable('file:{} is not an image this engine reads'.format(path))
        self.height, self.width = self.image.shape[:2]
        self.inputs: List[tuple] = []

    def screenshot(self, *args, **kwargs):
        return self.image.copy()

    def click(self, x, y, *args, **kwargs):
        self.inputs.append(('click', x, y))

    def click_and_drag(self, x1, y1, x2, y2, *args, **kwargs):
        self.inputs.append(('drag', x1, y1, x2, y2))

    def live_drag(self, x1, y1, x2, y2, duration_ms):
        self.click_and_drag(x1, y1, x2, y2)

    def key_press(self, key):
        self.inputs.append(('key', key))

    def hotkey(self, keys):
        self.inputs.append(('hotkey', tuple(keys)))


# A sim device runs the engine's clock (common/sim_clock.py) virtual in this
# process while it is open; the last one closed puts the wall clock back.
_open_sims = 0


def _sim_opened():
    global _open_sims
    _open_sims += 1


def _sim_closed():
    global _open_sims
    _open_sims = max(0, _open_sims - 1)
    if _open_sims == 0:
        from ScriptEngine.common import sim_clock
        sim_clock.reset()


def _sim_params(uri: str):
    from ScriptEngine.script_manager import sim_device_params
    pack, _, query = uri[len('sim:'):].partition('?')
    options = dict(parse_qsl(query))
    if pack and not os.path.isabs(pack):
        pack = os.path.abspath(pack)
    if 'start' not in options and 'script' not in options:
        try:
            with open(os.path.join(pack, 'sim-pack.json'), encoding='utf-8') as pack_file:
                runs = json.load(pack_file).get('runs') or []
        except (OSError, ValueError) as e:
            raise DeviceUnavailable('{} has no readable sim-pack.json: {}'.format(pack, e))
        if not runs:
            raise DeviceUnavailable('the sim pack {} holds no recorded run'.format(pack))
        options['start'] = runs[0]['id']
    value = 'sim:' + pack + ('?' + '&'.join('{}={}'.format(k, v) for k, v in options.items()) if options else '')
    params = sim_device_params(value, options.get('script', 'library'), None)
    params.pop('log_folder', None)
    return params


def _scheme(uri: str) -> str:
    if uri == 'host':
        return 'host'
    scheme = uri.split(':', 1)[0] if ':' in uri else ''
    if scheme not in _SCHEMES:
        raise DeviceUnavailable('{!r} is not a device URI: give adb:SERIAL, pikvm:NAME, host, ios:UDID, '
                                'sim:PACK_FOLDER or file:IMAGE'.format(uri))
    return scheme


def connect(uri: str, *, initialize: bool = True) -> Device:
    """Open the device ``uri`` names (see the module's help for the URIs).

    With ``initialize`` (the default) the device is reached now, so a phone
    that is not there fails here with DeviceUnavailable rather than at the
    first screenshot."""
    if not isinstance(uri, str) or not uri.strip():
        raise DeviceUnavailable('a device URI is a non-empty string, not {!r}'.format(uri))
    uri = uri.strip()
    scheme = _scheme(uri)
    if scheme == 'file':
        path = uri.split(':', 1)[1]
        return _Device(uri, 'file', _StillImage(os.path.abspath(path)))

    from ScriptEngine.device_controller import DeviceController
    from ScriptEngine.managers.device_secrets_manager import DeviceSecretsManager
    from ScriptEngine.common.device_errors import DeviceUnavailableError
    props = {'width': None, 'height': None, 'scriptMode': 'train'}
    try:
        if scheme == 'sim':
            controller = DeviceController(props, _sim_params(uri), None, DeviceSecretsManager(),
                                          screenshot_failure_limit_s=None)
            kind = 'sim'
        else:
            controller = DeviceController(props, {}, None, DeviceSecretsManager(), bindings={_SLOT: uri},
                                          screenshot_failure_limit_s=None)
            kind = {'python': 'host', 'adb': 'adb', 'kvm': 'kvm', 'ios': 'ios'}[controller.resolve(_SLOT).device_type]
        manager = controller.initialize_device(_SLOT)
        if initialize:
            controller.ensure_device_initialized(_SLOT)
    except DeviceUnavailable:
        raise
    except DeviceUnavailableError as e:
        raise DeviceUnavailable(str(e).replace('DEVICE CONTROLLER: ', '')) from e
    except Exception as e:
        raise DeviceUnavailable('{} could not be opened: {}: {}'.format(uri, type(e).__name__, e)) from e
    if kind == 'sim':
        _sim_opened()
    return _Device(uri, kind, manager, controller)

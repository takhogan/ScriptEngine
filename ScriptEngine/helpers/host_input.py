# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Keyboard and mouse input on the machine the engine runs on.

On Windows every key and click goes through pydirectinput_rgx, which sends
scan codes with SendInput. pyautogui sends virtual-key codes through
keybd_event, and some targets read those twice: in the Citrix Workspace viewer
every typed character arrived doubled. Other platforms keep pyautogui.
Screenshots never come from here.

Scan codes go through the keyboard layout of the window that has the focus.
Where that layout has dead keys (US-International and many European layouts:
' " ` ~ ^ on US-International), a dead key waits for the next key and
combines with it: ' then a types á. So a character whose key is dead in the
active layout is followed by a Space, the layout's own way to type the
character itself. The layout checked is this machine's, for the foreground
window. A remote viewer (Citrix, RDP) that passes scan codes on has them read
by the remote session's layout: the fix holds there only while the two
layouts agree on dead keys, which they do when the viewer syncs the client
layout to the session (Citrix's keyboard layout sync).

On macOS posted clicks and keys reach the screen only while the process is
trusted for Accessibility, and macOS asks that of the app responsible for the
process: the app that launched the controller, whose child this is. When it is
not trusted (a controller started from Claude Code, say), macOS drops every
event without an error, so input_denied() asks once and the desktop driver
refuses input instead of reporting it done. Screenshots need Screen Recording,
not Accessibility, and are unaffected.

See https://github.com/reggx/pydirectinput_rgx
"""
import ctypes
import platform
import sys
import time

IS_WINDOWS = platform.system() == 'Windows'
IS_MAC = sys.platform == 'darwin'

APPLICATION_SERVICES = '/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices'

HOST_INPUT_DENIED_CODE = 'HOST_INPUT_DENIED'
HOST_INPUT_DENIED_MESSAGE = (
    'macOS denied Accessibility to the app that launched the controller, so it drops every click, '
    'drag, scroll and key sent to this Mac\'s own screen. Start the controller from a terminal app '
    'that has Accessibility, or grant it to the launching app in System Settings → Privacy & '
    'Security → Accessibility and restart the controller. Screenshots and detects still work.'
)


class HostInputDeniedError(Exception):
    """Input on the host's own screen that macOS would drop: the process is not
    trusted for Accessibility. Ends a run, as every input after it would fail
    too."""
    code = HOST_INPUT_DENIED_CODE

    def __init__(self, message=HOST_INPUT_DENIED_MESSAGE):
        super().__init__(message)


def accessibility_trusted():
    """AXIsProcessTrusted() for this process: True off macOS, None when macOS
    cannot be asked."""
    if not IS_MAC:
        return True
    try:
        application_services = ctypes.cdll.LoadLibrary(APPLICATION_SERVICES)
        application_services.AXIsProcessTrusted.argtypes = []
        application_services.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(application_services.AXIsProcessTrusted())
    except Exception:
        return None


_UNCHECKED = object()
_accessibility_trusted = _UNCHECKED


def input_denied():
    """Whether macOS drops this process's clicks and keys. Asked once per
    process: trust granted later reaches only a restarted controller. A Mac
    that cannot be asked counts as allowing input, as before the check."""
    global _accessibility_trusted
    if _accessibility_trusted is _UNCHECKED:
        _accessibility_trusted = accessibility_trusted()
    return _accessibility_trusted is False


def require_input():
    """Raise HostInputDeniedError when input on this machine's screen would be
    dropped."""
    if input_denied():
        raise HostInputDeniedError()


def input_status():
    """Whether the host's own screen takes input, for check_status:
    {'input': 'ok'}, or 'denied' with the error and its code."""
    if input_denied():
        return {'input': 'denied', 'inputError': HOST_INPUT_DENIED_MESSAGE, 'inputErrorCode': HOST_INPUT_DENIED_CODE}
    return {'input': 'ok'}

def __getattr__(name):
    """pyautogui and input_module, imported the first time they are asked for.

    Only input on the host's own screen needs them, and on Linux importing
    pyautogui needs a display: a run on a sim, a file, a phone over ADB or a
    PiKVM never asks, so it runs headless. They need the [desktop] extra.
    """
    if name == 'pyautogui':
        try:
            import pyautogui as module
        except ImportError as e:
            raise ImportError(
                "Input on this machine's own screen needs pyautogui: pip install 'screenplan[desktop]'") from e
        except (KeyError, SystemExit) as e:
            # On Linux pyautogui reads $DISPLAY (KeyError without one) and
            # its mouseinfo exits when tkinter is missing.
            raise RuntimeError(
                "Input on this machine's own screen needs a display and tkinter (pyautogui could "
                'not start: {!r}). Runs on sim:, file:, adb: and pikvm: devices need neither.'.format(e)) from None
    elif name == 'input_module':
        if IS_WINDOWS:
            import pydirectinput as module  # type: ignore[import-not-found]
        else:
            module = __getattr__('pyautogui')
    else:
        raise AttributeError('module {!r} has no attribute {!r}'.format(__name__, name))
    globals()[name] = module
    return module


def _loaded(name):
    module = globals().get(name)
    return module if module is not None else __getattr__(name)


# What pyautogui slept after every press (pyautogui.PAUSE), kept so typing on
# Windows goes at the speed it always has. pydirectinput's own pause is 0.01 s.
TYPED_KEY_PAUSE_S = 0.1

# The characters typed with Shift held on a US keyboard, and the key under each.
# pydirectinput maps these too, but only shifts them when asked (auto_shift)
# and then releases Shift before the key; holding Shift here keeps the order a
# person types in: Shift down, key down, key up, Shift up.
SHIFTED_KEYS = dict(zip(
    'ABCDEFGHIJKLMNOPQRSTUVWXYZ~!@#$%^&*()_+{}|:"<>?',
    'abcdefghijklmnopqrstuvwxyz`1234567890-=[]\\;\',./',
))

# Characters pyautogui typed that pydirectinput has no name for.
KEY_ALIASES = {'\r': 'enter'}

# What follows a dead key to type the character itself: in Windows layouts a
# dead key then Space gives the character alone, with no space.
DEAD_KEY_RELEASE = 'space'

# winuser.h
_MAPVK_VSC_TO_VK = 1
_VK_SHIFT = 0x10
_VK_SPACE = 0x20
_TOUNICODE_KEEP_STATE = 0x4  # Windows 10 1607+: leave the keyboard state as is


def _load_user32():
    """user32 with the signatures the dead-key check calls, or None off
    Windows."""
    if not IS_WINDOWS:
        return None
    from ctypes import wintypes
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
    user32.GetKeyboardLayout.restype = wintypes.HKL
    user32.MapVirtualKeyExW.argtypes = (wintypes.UINT, wintypes.UINT, wintypes.HKL)
    user32.MapVirtualKeyExW.restype = wintypes.UINT
    user32.ToUnicodeEx.argtypes = (
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_ubyte),
        wintypes.LPWSTR, ctypes.c_int, wintypes.UINT, wintypes.HKL,
    )
    user32.ToUnicodeEx.restype = ctypes.c_int
    return user32


try:
    _user32 = _load_user32()
except Exception:  # an unusual Windows: type as if no key were dead
    _user32 = None

# The keys a character is typed with: every printable key of a US keyboard.
CHARACTER_KEYS = frozenset(SHIFTED_KEYS.values())

# layout -> the (scan code, shifted) pairs that are dead keys in it.
_dead_keys_by_layout = {}


def _active_keyboard_layout():
    """The keyboard layout (HKL) of the thread that owns the foreground window:
    the one that turns the scan codes sent next into characters. With no
    foreground window, this thread's layout."""
    thread_id = _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), None)
    return _user32.GetKeyboardLayout(thread_id)


def _is_dead_key(module, key, shifted):
    """Whether `key` (a key name of `module`), with Shift held when `shifted`,
    is a dead key in the active keyboard layout. False off Windows, for a key
    that types no character, and whenever Windows cannot say."""
    if _user32 is None or key not in CHARACTER_KEYS:
        return False
    try:
        dead_keys = _layout_dead_keys(module, _active_keyboard_layout())
        return dead_keys is not None and (module.KEYBOARD_MAPPING.get(key), shifted) in dead_keys
    except Exception:
        return False


def _layout_dead_keys(module, layout):
    """The layout's dead keys, worked out once per layout and before a key of
    the text is sent. Windows keeps one pending dead key for the session and
    ToUnicodeEx reads it: asked about a dead key while the target still holds
    one (the key just sent, say), it answers the two combined. So the table is
    built only while nothing is pending, which a Space showing as a space
    proves; otherwise None, and the next key asks again."""
    if layout in _dead_keys_by_layout:
        return _dead_keys_by_layout[layout]
    if _to_unicode(layout, _VK_SPACE, 0x39, False) != (1, ' '):
        return None
    dead_keys = set()
    for key in CHARACTER_KEYS:
        scancode = module.KEYBOARD_MAPPING.get(key)
        if not isinstance(scancode, int) or not 0 < scancode < 0x80:
            continue
        vk = _user32.MapVirtualKeyExW(scancode, _MAPVK_VSC_TO_VK, layout)
        if not vk:
            continue
        for shifted in (False, True):
            if _to_unicode(layout, vk, scancode, shifted)[0] < 0:
                dead_keys.add((scancode, shifted))
                # Before Windows 10 1607 the keep-state flag is ignored and the
                # dead key is left pending: a Space clears it.
                _to_unicode(layout, _VK_SPACE, 0x39, False)
    _dead_keys_by_layout[layout] = frozenset(dead_keys)
    return _dead_keys_by_layout[layout]


def _to_unicode(layout, vk, scancode, shifted):
    """ToUnicodeEx for one key, without changing the keyboard state: (its
    result, the characters it gives)."""
    key_state = (ctypes.c_ubyte * 256)()
    if shifted:
        key_state[_VK_SHIFT] = 0x80
    buffer = ctypes.create_unicode_buffer(8)
    result = _user32.ToUnicodeEx(vk, scancode, key_state, buffer, len(buffer),
                                 _TOUNICODE_KEEP_STATE, layout)
    return result, buffer.value[:max(result, 0)]


def press_key(key, module=None):
    """Press and release one key: a single character, or a key name such as
    'enter' or 'f5'. Answers whether it was sent. Never logs the key: a
    character may be part of a secret."""
    module = _loaded('input_module') if module is None else module
    if getattr(module, '__name__', None) == 'pyautogui':
        module.press(key)
        return True
    sent = _press_scancode_key(module, key)
    time.sleep(TYPED_KEY_PAUSE_S)
    return sent


def _press_scancode_key(module, key):
    key = KEY_ALIASES.get(key, key)
    if len(key) > 1:
        key = key.lower()
    base_key = SHIFTED_KEYS.get(key)
    if base_key is not None:
        # Asked before the key goes out: see _layout_dead_keys.
        dead = _is_dead_key(module, base_key, True)
        module.keyDown('shift', _pause=False)
        try:
            sent = bool(module.press(base_key, _pause=False))
        finally:
            module.keyUp('shift', _pause=False)
        return _release_dead_key(module, dead, sent)
    if key in module.KEYBOARD_MAPPING:
        dead = _is_dead_key(module, key, False)
        sent = bool(module.press(key, _pause=False))
        return _release_dead_key(module, dead, sent)
    if len(key) == 1:
        # Not on a US keyboard (an accented letter, say): send the character
        # itself. A remote viewer may not pass these on.
        return bool(module.unicode_press(key, _pause=False))
    return False


def _release_dead_key(module, dead, sent):
    """After a character's key: if that key is dead in the active layout, press
    Space so the character is typed by itself instead of combining with the
    next one. Answers whether the character went out."""
    if sent and dead:
        return bool(module.press(DEAD_KEY_RELEASE, _pause=False))
    return sent

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""How an Android device (adb) types a keyboard action's keys, checked before
any key is sent.

`adb shell input keyevent` has a keycode for a lowercase letter or a digit but
none for a capital or for punctuation: KEYCODE_A is "a", and a shifted key
cannot be sent with it on every Android version. Those keys used to be
skipped with a log line naming them, and the action still succeeded, so a
mixed-case password was typed wrong, and each skipped character of it was in
the run log. They are typed with `input text` instead, one character a call:
Android maps the character to its key events (KeyCharacterMap's virtual
keyboard has all of printable ASCII), and one character at a time keeps
"%s", which `input text` reads as a space, from ever being two of them.

A key Android cannot type (a character outside printable ASCII, or a named key
with no keycode) fails the action before anything is typed. The message names
its position, never the character: the key may be part of a secret, and the
message goes to the run log. Nothing here logs a key.
"""
import string

from .typeable_text import UntypeableTextError

# One keycode per key: what `input keyevent` sends. Lowercase letters and
# digits, and the named keys a keyboard expression can hold ({enter}).
KEY_TO_KEYCODE = {
    **{letter: 'KEYCODE_' + letter.upper() for letter in string.ascii_lowercase},
    **{digit: 'KEYCODE_' + digit for digit in string.digits},
    "alt": "KEYCODE_ALT_LEFT",
    "altleft": "KEYCODE_ALT_LEFT",
    "altright": "KEYCODE_ALT_RIGHT",
    "backspace": "KEYCODE_DEL",
    "capslock": "KEYCODE_CAPS_LOCK",
    "ctrl": "KEYCODE_CTRL_LEFT",
    "ctrlleft": "KEYCODE_CTRL_LEFT",
    "ctrlright": "KEYCODE_CTRL_RIGHT",
    "delete": "KEYCODE_DEL",
    "down": "KEYCODE_DPAD_DOWN",
    "end": "KEYCODE_MOVE_END",
    "enter": "KEYCODE_ENTER",
    "esc": "KEYCODE_ESCAPE",
    "f1": "KEYCODE_F1",
    "f2": "KEYCODE_F2",
    "f3": "KEYCODE_F3",
    "f4": "KEYCODE_F4",
    "f5": "KEYCODE_F5",
    "f6": "KEYCODE_F6",
    "f7": "KEYCODE_F7",
    "f8": "KEYCODE_F8",
    "f9": "KEYCODE_F9",
    "f10": "KEYCODE_F10",
    "f11": "KEYCODE_F11",
    "f12": "KEYCODE_F12",
    "home": "KEYCODE_HOME",
    "insert": "KEYCODE_INSERT",
    "left": "KEYCODE_DPAD_LEFT",
    "menu": "KEYCODE_MENU",
    "numlock": "KEYCODE_NUM_LOCK",
    "pageup": "KEYCODE_PAGE_UP",
    "pagedown": "KEYCODE_PAGE_DOWN",
    "pause": "KEYCODE_MEDIA_PAUSE",
    "printscreen": "KEYCODE_SYSRQ",
    "right": "KEYCODE_DPAD_RIGHT",
    "scrolllock": "KEYCODE_SCROLL_LOCK",
    "shift": "KEYCODE_SHIFT_LEFT",
    "shiftleft": "KEYCODE_SHIFT_LEFT",
    "shiftright": "KEYCODE_SHIFT_RIGHT",
    "space": "KEYCODE_SPACE",
    "tab": "KEYCODE_TAB",
    "up": "KEYCODE_DPAD_UP",
    # Whitespace a typed text holds; "\r\n" is one Enter (prepare_adb_typed_keys).
    " ": "KEYCODE_SPACE",
    "\t": "KEYCODE_TAB",
    "\n": "KEYCODE_ENTER",
    "\r": "KEYCODE_ENTER",
}

# Typed with `input text`: the printable ASCII that has no keycode of its own.
TEXT_CHARACTERS = frozenset(string.ascii_uppercase + string.punctuation)


def shell_quote(text):
    """`text` as one word for the device's shell. adb joins a shell command's
    arguments with spaces and the device's sh parses the line again, so
    `input text` gets exactly `text` only inside single quotes, a quote itself
    as '\\''."""
    return "'" + text.replace("'", "'\\''") + "'"


def adb_key_args(key):
    """The `adb shell` arguments that type `key` (one character, or a named
    key such as 'enter'), or None when Android has no way to type it."""
    keycode = KEY_TO_KEYCODE.get(key)
    if keycode is not None:
        return ['shell', 'input', 'keyevent', keycode]
    if len(key) == 1 and key in TEXT_CHARACTERS:
        return ['shell', 'input', 'text', shell_quote(key)]
    return None


def describe_untypeable(position, is_named_key):
    what = 'the named key' if is_named_key else 'the character'
    return ('cannot type {} at position {} of the typed text: Android has no key for it, '
            'so nothing was typed').format(what, position)


def prepare_adb_typed_keys(keys, secret_flags):
    """The keys to send for a keyboard action's keys, with which came from a
    secret, or UntypeableTextError at the first key Android cannot type, by
    its position among `keys`, before anything is typed. "\\r\\n" becomes one
    "\\n", so each line break is one Enter."""
    for position, key in enumerate(keys):
        if adb_key_args(key) is None:
            raise UntypeableTextError(describe_untypeable(position, len(key) > 1))
    prepared_keys = []
    prepared_flags = []
    position = 0
    while position < len(keys):
        key, is_secret = keys[position], secret_flags[position]
        if key == '\r':
            key = '\n'
            if position + 1 < len(keys) and keys[position + 1] == '\n':
                is_secret = is_secret or secret_flags[position + 1]
                position += 1
        prepared_keys.append(key)
        prepared_flags.append(is_secret)
        position += 1
    return prepared_keys, prepared_flags

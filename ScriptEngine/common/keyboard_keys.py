# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""The key names a keyboard action may name in braces ({enter}, {f5}).

The same names pyautogui accepts (its KEYBOARD_KEYS), kept here so that
reading a keyboard action, on any device, does not import pyautogui: on Linux
importing it needs a display, and only the host's own screen uses it.
tests/test_keyboard_keys.py checks the list still matches pyautogui's when
pyautogui can be imported.
"""

KEYBOARD_KEY_NAMES = (
    '\t', '\n', '\r', ' ', '!', '"', '#', '$',
    '%', '&', "'", '(', ')', '*', '+', ',',
    '-', '.', '/', '0', '1', '2', '3', '4',
    '5', '6', '7', '8', '9', ':', ';', '<',
    '=', '>', '?', '@', '[', '\\', ']', '^',
    '_', '`', 'a', 'b', 'c', 'd', 'e', 'f',
    'g', 'h', 'i', 'j', 'k', 'l', 'm', 'n',
    'o', 'p', 'q', 'r', 's', 't', 'u', 'v',
    'w', 'x', 'y', 'z', '{', '|', '}', '~',
    'accept', 'add', 'alt', 'altleft', 'altright', 'apps', 'backspace', 'browserback',
    'browserfavorites', 'browserforward', 'browserhome', 'browserrefresh', 'browsersearch', 'browserstop', 'capslock', 'clear',
    'convert', 'ctrl', 'ctrlleft', 'ctrlright', 'decimal', 'del', 'delete', 'divide',
    'down', 'end', 'enter', 'esc', 'escape', 'execute', 'f1', 'f10',
    'f11', 'f12', 'f13', 'f14', 'f15', 'f16', 'f17', 'f18',
    'f19', 'f2', 'f20', 'f21', 'f22', 'f23', 'f24', 'f3',
    'f4', 'f5', 'f6', 'f7', 'f8', 'f9', 'final', 'fn',
    'hanguel', 'hangul', 'hanja', 'help', 'home', 'insert', 'junja', 'kana',
    'kanji', 'launchapp1', 'launchapp2', 'launchmail', 'launchmediaselect', 'left', 'modechange', 'multiply',
    'nexttrack', 'nonconvert', 'num0', 'num1', 'num2', 'num3', 'num4', 'num5',
    'num6', 'num7', 'num8', 'num9', 'numlock', 'pagedown', 'pageup', 'pause',
    'pgdn', 'pgup', 'playpause', 'prevtrack', 'print', 'printscreen', 'prntscrn', 'prtsc',
    'prtscr', 'return', 'right', 'scrolllock', 'select', 'separator', 'shift', 'shiftleft',
    'shiftright', 'sleep', 'space', 'stop', 'subtract', 'tab', 'up', 'volumedown',
    'volumemute', 'volumeup', 'win', 'winleft', 'winright', 'yen', 'command', 'option',
    'optionleft', 'optionright',
)

KEYBOARD_KEYS = frozenset(KEYBOARD_KEY_NAMES)

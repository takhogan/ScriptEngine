# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Windows' accessibility tree through UI Automation, with pywinauto (the
[windows] extra, BSD-3-Clause).

The tree starts at the desktop (UI Automation's root element) and holds the
visible top-level windows and their descendants, at most MAX_DEPTH deep and
MAX_NODES in all, which keeps a walk of a busy desktop to a second or two.
The `window` query key narrows the walk to the top-level windows whose title
contains it, which is much faster.
"""
from . import tree

MAX_DEPTH = 30
MAX_NODES = 20000


class WindowsUnavailable(Exception):
    pass


def _root_element():
    try:
        from pywinauto.uia_element_info import UIAElementInfo
    except ImportError as e:
        raise WindowsUnavailable(
            'pywinauto is not installed: pip install "screenplan-accessibility[windows]"') from e
    return UIAElementInfo()


def _rect(element):
    rect = getattr(element, 'rectangle', None)
    if rect is None:
        return [0, 0, 0, 0]
    return [int(rect.left), int(rect.top), max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top))]


def _get(element, name, default=''):
    try:
        value = getattr(element, name)
        return value() if callable(value) else value
    except Exception:  # a COM call on an element that went away
        return default


def _process_name(element, cache):
    pid = _get(element, 'process_id', None)
    if pid in cache:
        return cache[pid]
    name = ''
    try:
        import psutil
        name = psutil.Process(pid).name() if pid else ''
    except Exception:
        name = ''
    cache[pid] = name
    return name


def tree_from_element(root, window_filter=None, max_depth=MAX_DEPTH, max_nodes=MAX_NODES):
    """The tree under a UI Automation element (pywinauto's element_info), in this
    package's shape. `window_filter`: only the top-level windows whose name
    contains it (case ignored)."""
    count = [0]
    processes = {}

    def convert(element, depth, window):
        count[0] += 1
        children = []
        if depth < max_depth:
            for child in _get(element, 'children', []) or []:
                if count[0] >= max_nodes:
                    break
                if not _get(child, 'visible', True):
                    continue
                children.append(convert(child, depth + 1, window))
        return tree.node(
            text=_get(element, 'name'), id=_get(element, 'automation_id'),
            description=_get(element, 'help_text') if hasattr(element, 'help_text') else '',
            className=_get(element, 'control_type') or _get(element, 'class_name'),
            package=_process_name(element, processes), window=window, bounds=_rect(element), children=children,
            enabled=bool(_get(element, 'enabled', True)), visible=bool(_get(element, 'visible', True)),
            # UI Automation has no "clickable": an element that can be invoked is one.
            clickable=_get(element, 'control_type') in ('Button', 'Hyperlink', 'MenuItem', 'ListItem', 'TabItem',
                                                        'CheckBox', 'RadioButton', 'SplitButton', 'TreeItem'))

    windows = []
    for window in _get(root, 'children', []) or []:
        if count[0] >= max_nodes:
            break
        title = _get(window, 'name') or ''
        if not _get(window, 'visible', True):
            continue
        if window_filter and window_filter.lower() not in title.lower():
            continue
        windows.append(convert(window, 1, title))
    return tree.finish(tree.node(className='Desktop', bounds=_rect(root), children=windows))


def load(window_filter=None):
    return tree_from_element(_root_element(), window_filter=window_filter)

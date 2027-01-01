# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""accessibilityLocate: finds an element in the device's accessibility tree and
answers it as a detectObject match (Phase 3, H2.2).

The tree comes from uiautomator2 on an Android phone (an adb device) and from
UI Automation through pywinauto on Windows (this machine's screen, a
`python`/host device). The element's bounds become a match of the shape
detectObject answers (screenplan.plugins.match_from_box, on a screenshot taken
now), so a mouse action whose input is the output variable clicks inside the
element, as it would on a detect's match.

No element is a failure, as a detect that found nothing is: put a detectObject
beside it as its firstMatch sibling and the script tries the tree first and
falls back to pixels.

SCREENPLAN_ACCESSIBILITY_TREE names a file that stands in for the device's
tree (a uiautomator XML dump, or this package's JSON), for tests and for
writing a query against a dump taken earlier.
"""
import os
import time

from screenplan.plugins import ActionPlugin, ActionResult, match_from_box

from . import tree

__version__ = '0.1.0'

TREE_FILE_ENV = 'SCREENPLAN_ACCESSIBILITY_TREE'
SOURCES = ('auto', 'uiautomator2', 'uia')
POLL_SECONDS = 0.5
FLAG = {'type': 'string', 'enum': ['any', 'true', 'false'], 'default': 'any'}


class AccessibilityUnavailable(Exception):
    """No accessibility tree can be read for this device."""


SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'text': {'type': 'string', 'title': 'Text', 'x-screenplan-input': 'template',
                 'description': 'The element\'s text exactly (Android text, Windows Name).'},
        'textContains': {'type': 'string', 'title': 'Text contains', 'x-screenplan-input': 'template',
                         'description': 'Part of the text, case ignored.'},
        'textMatches': {'type': 'string', 'title': 'Text matches (regex)',
                        'description': 'A Python regular expression searched in the text.'},
        'id': {'type': 'string', 'title': 'Id', 'x-screenplan-input': 'template',
               'description': 'Android resource-id (com.app:id/login, or just login), Windows AutomationId.'},
        'description': {'type': 'string', 'title': 'Description', 'x-screenplan-input': 'template',
                        'description': 'Android content-desc exactly (the label of an icon), Windows HelpText.'},
        'descriptionContains': {'type': 'string', 'title': 'Description contains', 'x-screenplan-input': 'template'},
        'className': {'type': 'string', 'title': 'Class',
                      'description': 'Android class (android.widget.Button, or just Button), Windows ControlType (Button, Edit…).'},
        'package': {'type': 'string', 'title': 'Package or program',
                    'description': 'Android package (com.android.settings), Windows executable (notepad.exe).'},
        'window': {'type': 'string', 'title': 'Window', 'x-screenplan-input': 'template',
                   'description': 'Windows: part of the top-level window\'s title (also makes the search faster).'},
        'clickable': dict(FLAG, title='Clickable'),
        'enabled': dict(FLAG, title='Enabled'),
        'checked': dict(FLAG, title='Checked'),
        'selected': dict(FLAG, title='Selected'),
        'focused': dict(FLAG, title='Focused'),
        'index': {'type': 'integer', 'default': 0, 'minimum': 0, 'title': 'Which match',
                  'description': '0 for the first matching element in the tree\'s order, 1 for the second…'},
        'timeoutSeconds': {'type': 'number', 'default': 0, 'minimum': 0, 'title': 'Wait up to (s)',
                           'description': 'Read the tree again until an element matches, or this long has passed.'},
        'source': {'type': 'string', 'enum': list(SOURCES), 'default': 'auto', 'title': 'Tree',
                   'description': 'auto: uiautomator2 for an adb device, UI Automation for this Windows machine.'},
        'onUnavailable': {'type': 'string', 'enum': ['error', 'fail'], 'default': 'error', 'title': 'If there is no tree',
                          'description': 'error ends the run; fail counts as no match, so a pixel detect beside it runs.'},
        'elementVarName': {'type': 'string', 'title': 'Element variable',
                           'description': 'A variable for the element itself (its text, id, class, bounds…).'},
    },
}


def choose_source(source, device):
    if os.environ.get(TREE_FILE_ENV):
        return 'file'
    if source and source != 'auto':
        return source
    if device.kind == 'adb':
        return 'uiautomator2'
    if device.kind == 'python' and os.name == 'nt':
        return 'uia'
    raise AccessibilityUnavailable('no accessibility tree for a {} device: this plugin reads Android phones over adb '
                                   'and this Windows machine\'s screen'.format(device.kind))


def read_tree(source, device, query, log=None):
    if source == 'file':
        path = os.environ[TREE_FILE_ENV]
        with open(path, 'r', encoding='utf-8') as handle:
            return tree.load(handle.read())
    if source == 'uiautomator2':
        from . import android
        try:
            return android.load(device.serial, log)
        except android.AndroidUnavailable as e:
            raise AccessibilityUnavailable(str(e)) from e
    if source == 'uia':
        from . import windows
        try:
            return windows.load(window_filter=query.get('window'))
        except windows.WindowsUnavailable as e:
            raise AccessibilityUnavailable(str(e)) from e
    raise AccessibilityUnavailable('unknown tree source {!r}'.format(source))


def to_screenshot(bounds, root_bounds, screenshot):
    """The node's bounds in the screenshot's pixels, clipped to it."""
    shot_height, shot_width = screenshot.shape[0:2]
    root_x, root_y, root_width, root_height = root_bounds
    scale_x = shot_width / root_width if root_width else 1.0
    scale_y = shot_height / root_height if root_height else 1.0
    x, y, width, height = bounds
    left = max(0, int(round((x - root_x) * scale_x)))
    top = max(0, int(round((y - root_y) * scale_y)))
    right = min(shot_width, int(round((x - root_x + width) * scale_x)))
    bottom = min(shot_height, int(round((y - root_y + height) * scale_y)))
    return left, top, right - left, bottom - top


class AccessibilityLocate(ActionPlugin):
    name = 'accessibilityLocate'
    title = 'Find in the accessibility tree'
    description = ('Finds an element by its text, id, description or class in the device\'s accessibility tree '
                   '(uiautomator2 on Android, UI Automation on Windows) and answers it as a detectObject match, so '
                   'a click on the output variable clicks the element. No element is a failure, as for a detect: '
                   'put a detectObject beside it to fall back to pixels.')
    targets = ('device',)
    schema = SCHEMA

    def run(self, action_data, context):
        device = context.device()
        query = tree.query_from(action_data)
        wanted = tree.describe(query)
        index = int(action_data.get('index') or 0)
        try:
            source = choose_source(action_data.get('source') or 'auto', device)
        except AccessibilityUnavailable as e:
            return self._unavailable(action_data, str(e))

        deadline = time.monotonic() + float(action_data.get('timeoutSeconds') or 0)
        remaining = context.timeout_seconds
        if remaining is not None:
            deadline = min(deadline, time.monotonic() + remaining)
        reads = 0
        while True:
            try:
                root = read_tree(source, device, query, context.log)
            except AccessibilityUnavailable as e:
                return self._unavailable(action_data, str(e))
            reads += 1
            found = tree.find(root, query)
            if len(found) > index or time.monotonic() >= deadline:
                break
            time.sleep(POLL_SECONDS)

        nodes = sum(1 for _ in tree.walk(root)) - 1
        fields = {'source': source, 'query': query, 'nodes': nodes, 'matches': len(found), 'reads': reads}
        if len(found) <= index:
            summary = 'no element with {} in the {} tree ({} nodes{})'.format(
                wanted, source, nodes, '' if not found else '; {} matched, index {} asked'.format(len(found), index))
            context.log(summary)
            return ActionResult.failure(summary, fields=fields)

        element = found[index]
        screenshot = device.screenshot()
        x, y, width, height = to_screenshot(element['bounds'], root['bounds'], screenshot)
        if width <= 0 or height <= 0:
            summary = 'the element with {} is off the screen ({})'.format(wanted, element['bounds'])
            return ActionResult.failure(summary, fields=dict(fields, element=tree.summary(element)))
        match = match_from_box(screenshot, x, y, width, height, score=1.0, n_matches=len(found))
        details = tree.summary(element)
        variables = {}
        variable = (action_data.get('elementVarName') or '').strip()
        if variable:
            variables[variable] = details
        summary = 'found {} {!r} with {} at ({}, {}) {}x{}'.format(
            details['className'] or 'element', details['text'] or details['id'] or details['description'],
            wanted, x, y, width, height)
        context.log(summary)
        return ActionResult(output=match, variables=variables,
                            fields=dict(fields, chosen=index, element=details, box=[x, y, width, height]),
                            summary=summary)

    def _unavailable(self, action_data, reason):
        if (action_data.get('onUnavailable') or 'error') == 'fail':
            return ActionResult.failure('no accessibility tree: ' + reason, fields={'error': reason})
        raise AccessibilityUnavailable(reason)

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""One shape for an accessibility tree, whichever platform it came from, and
the query a locate action matches against it.

A node is a dict:

    text         Android text, Windows Name
    id           Android resource-id (com.app:id/login), Windows AutomationId
    description  Android content-desc, Windows HelpText
    className    Android class (android.widget.Button), Windows ControlType (Button)
    package      Android package, Windows the process's executable name
    window       the top-level window's text (Windows), the package (Android)
    bounds       [x, y, width, height] in the tree's own coordinates
    clickable, enabled, focused, selected, checked, scrollable, visible: bools
    depth, path  where it is: path is the indexes from the root, "0/3/1"
    children     its child nodes

The root's bounds are the whole screen in the tree's coordinates, so a node's
bounds can be scaled to a screenshot of another size.
"""
import json
import re
import xml.etree.ElementTree as ElementTree

FLAGS = ('clickable', 'enabled', 'focused', 'selected', 'checked', 'scrollable', 'visible')
_BOUNDS = re.compile(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]')


def node(text='', id='', description='', className='', package='', window='', bounds=(0, 0, 0, 0), children=(),
         **flags):
    made = {'text': text or '', 'id': id or '', 'description': description or '', 'className': className or '',
            'package': package or '', 'window': window or '', 'bounds': [int(v) for v in bounds],
            'children': list(children)}
    for flag in FLAGS:
        made[flag] = bool(flags.get(flag, flag in ('enabled', 'visible')))
    return made


def finish(root):
    """Sets depth and path on every node of `root`, in place; answers root."""
    stack = [(root, 0, '0')]
    while stack:
        current, depth, path = stack.pop()
        current['depth'] = depth
        current['path'] = path
        for index, child in enumerate(current.get('children') or []):
            stack.append((child, depth + 1, '{}/{}'.format(path, index)))
    return root


def parse_bounds(text):
    found = _BOUNDS.match(text or '')
    if not found:
        return [0, 0, 0, 0]
    left, top, right, bottom = (int(v) for v in found.groups())
    return [left, top, max(0, right - left), max(0, bottom - top)]


def _bool(value):
    return str(value).lower() == 'true'


def from_uiautomator_xml(text):
    """The tree of a uiautomator dump (`uiautomator dump`, uiautomator2's dump_hierarchy)."""
    document = ElementTree.fromstring(text.encode('utf-8') if isinstance(text, str) else text)

    def convert(element):
        attrs = element.attrib
        made = node(
            text=attrs.get('text'), id=attrs.get('resource-id'), description=attrs.get('content-desc'),
            className=attrs.get('class'), package=attrs.get('package'), window=attrs.get('package'),
            bounds=parse_bounds(attrs.get('bounds')),
            children=[convert(child) for child in element if child.tag == 'node'],
            clickable=_bool(attrs.get('clickable')), enabled=attrs.get('enabled', 'true') != 'false',
            focused=_bool(attrs.get('focused')), selected=_bool(attrs.get('selected')),
            checked=_bool(attrs.get('checked')), scrollable=_bool(attrs.get('scrollable')),
            visible=attrs.get('visible-to-user', 'true') != 'false')
        return made

    children = [convert(child) for child in document if child.tag == 'node']
    # The hierarchy element has no bounds: the screen is the union of its windows.
    right = max([c['bounds'][0] + c['bounds'][2] for c in children] or [0])
    bottom = max([c['bounds'][1] + c['bounds'][3] for c in children] or [0])
    width, height = document.attrib.get('width'), document.attrib.get('height')
    screen = [0, 0, int(width) if width else right, int(height) if height else bottom]
    return finish(node(className='hierarchy', bounds=screen, children=children))


def from_json(text):
    """A tree saved as JSON in this module's shape (to_json of a tree)."""
    def convert(raw):
        return node(**{key: value for key, value in raw.items() if key not in ('depth', 'path', 'children')},
                    children=[convert(child) for child in raw.get('children') or []])
    return finish(convert(json.loads(text)))


def load(text):
    """A tree from a file's text: uiautomator XML or this module's JSON."""
    stripped = text.lstrip()
    return from_json(stripped) if stripped.startswith('{') else from_uiautomator_xml(stripped)


def walk(root):
    """Every node of the tree, the root first, in document order."""
    stack = [root]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.get('children') or []))


def summary(current):
    """The node without its children, for a result file or a variable."""
    return {key: value for key, value in current.items() if key != 'children'}


# ---------------------------------------------------------------- the query

QUERY_KEYS = ('text', 'textContains', 'textMatches', 'id', 'description', 'descriptionContains', 'className',
              'package', 'window', 'clickable', 'enabled', 'checked', 'selected', 'focused')


def query_from(params):
    """The query keys `params` sets (a blank text, an 'any' flag is unset)."""
    query = {}
    for key in QUERY_KEYS:
        value = params.get(key)
        if value is None or value == '' or value == 'any':
            continue
        if key in ('clickable', 'enabled', 'checked', 'selected', 'focused') and isinstance(value, str):
            value = value == 'true'
        query[key] = value
    return query


def _suffix_match(actual, wanted, separators):
    """`wanted` is all of `actual`, or its last part after one of `separators`."""
    if actual == wanted:
        return True
    for separator in separators:
        if actual.endswith(separator + wanted):
            return True
    return False


def matches(current, query, regex_cache=None):
    if not current.get('visible', True):
        return False
    text = current.get('text') or ''
    for key, wanted in query.items():
        if key == 'text' and text != wanted:
            return False
        if key == 'textContains' and str(wanted).lower() not in text.lower():
            return False
        if key == 'textMatches':
            pattern = (regex_cache or {}).get(wanted) or re.compile(wanted)
            if regex_cache is not None:
                regex_cache[wanted] = pattern
            if not pattern.search(text):
                return False
        if key == 'id' and not _suffix_match(current.get('id') or '', wanted, (':id/', '.', '/')):
            return False
        if key == 'description' and (current.get('description') or '') != wanted:
            return False
        if key == 'descriptionContains' and str(wanted).lower() not in (current.get('description') or '').lower():
            return False
        if key == 'className' and not _suffix_match(current.get('className') or '', wanted, ('.',)):
            return False
        if key == 'package' and (current.get('package') or '') != wanted:
            return False
        if key == 'window' and str(wanted).lower() not in (current.get('window') or '').lower():
            return False
        if key in FLAGS and bool(current.get(key)) != bool(wanted):
            return False
    return True


def find(root, query):
    """The nodes that match, in document order, with a size on the screen."""
    cache = {}
    return [current for current in walk(root)
            if current is not root and current['bounds'][2] > 0 and current['bounds'][3] > 0
            and matches(current, query, cache)]


def describe(query):
    return ', '.join('{}={!r}'.format(key, value) for key, value in query.items()) or 'any element'

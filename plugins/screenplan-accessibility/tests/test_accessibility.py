# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""accessibilityLocate (H2.2) on fake trees: a uiautomator dump standing in for
an Android phone, element_info objects standing in for UI Automation, and a
saved tree in a script run on a file: device. No phone, no Windows."""
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest

import screenplan_accessibility as plugin_module
from screenplan_accessibility import AccessibilityLocate, AccessibilityUnavailable, android, tree, windows
from ScriptEngine import plugins as engine_plugins
from ScriptEngine.common.types import is_screenplan_image_result
from ScriptEngine.helpers.click_action_helper import ClickActionHelper
from ScriptEngine.plugins import EnginePluginContext, prepare_params, validate_params

HERE = Path(__file__).resolve().parent
SETTINGS_XML = (HERE / 'settings.xml').read_text(encoding='utf-8')
PLUGIN = AccessibilityLocate()


class FakeDevice:
    def __init__(self, kind='adb', width=1080, height=2400, serial='emulator-5554'):
        self.kind = kind
        self.serial = serial if kind == 'adb' else None
        self._shape = (height, width, 3)
        self.screenshots = 0

    def screenshot(self):
        self.screenshots += 1
        return np.full(self._shape, 120, dtype=np.uint8)


class Context(EnginePluginContext):
    def __init__(self, device, **kwargs):
        super().__init__('accessibilityLocate', 'phone0', kwargs.pop('state', {}), **kwargs)
        self._fake_device = device

    def device(self, target=None):
        return self._fake_device


@pytest.fixture
def phone(monkeypatch):
    """A fake uiautomator2 whose phone answers `dumps` in turn (the last one again)."""
    monkeypatch.delenv(plugin_module.TREE_FILE_ENV, raising=False)
    monkeypatch.setattr(plugin_module, 'POLL_SECONDS', 0.01)
    android.forget()
    state = {'dumps': [SETTINGS_XML], 'connected': []}

    class Device:
        def dump_hierarchy(self, compressed=False):
            return state['dumps'].pop(0) if len(state['dumps']) > 1 else state['dumps'][0]

    fake = types.ModuleType('uiautomator2')
    fake.connect = lambda serial: state['connected'].append(serial) or Device()
    monkeypatch.setitem(sys.modules, 'uiautomator2', fake)
    yield state
    android.forget()


def locate(params, device=None):
    device = device or FakeDevice()
    context = Context(device)
    prepared = prepare_params(PLUGIN.schema, params, context.eval, context.unwrap)
    validate_params(PLUGIN.schema, prepared, 'accessibilityLocate')
    return PLUGIN.run(prepared, context), device


def click_point(match, width, height):
    point, _, _, _ = ClickActionHelper.get_point_choice(
        {'detectActionType': 'floatingObject', 'positiveExamples': []}, 'match', [], {'match': match}, width, height, 1)
    return point


# ---------------------------------------------------------------- the tree


def test_a_uiautomator_dump_becomes_a_tree():
    root = tree.from_uiautomator_xml(SETTINGS_XML)
    assert root['bounds'] == [0, 0, 1080, 2400]
    nodes = list(tree.walk(root))
    assert len(nodes) == 12
    search = next(n for n in nodes if n['description'] == 'Search settings')
    assert search['clickable'] and search['className'] == 'android.widget.ImageButton'
    assert search['bounds'] == [900, 180, 140, 120] and search['path'] == '0/0/1' and search['depth'] == 2
    dark = next(n for n in nodes if n['text'] == 'Dark theme')
    assert dark['checked'] and not dark['enabled']
    assert next(n for n in nodes if n['text'] == 'Hidden row')['visible'] is False


@pytest.mark.parametrize('query,texts', [
    ({'text': 'Connected devices'}, ['Connected devices']),
    ({'textContains': 'INTERNET'}, ['Network & internet']),
    ({'textMatches': r'^(Network|Connected)'}, ['Network & internet', 'Connected devices']),
    ({'id': 'title'}, ['Settings', 'Network & internet', 'Connected devices']),
    ({'id': 'com.android.settings:id/title'}, ['Settings']),
    ({'className': 'Switch'}, ['Dark theme']),
    ({'className': 'TextView', 'textContains': 'net'}, ['Network & internet']),
    ({'checked': True}, ['Dark theme']),
    ({'enabled': False}, ['Dark theme']),
    ({'description': 'Search settings'}, ['']),
    ({'package': 'com.android.settings', 'text': 'Settings'}, ['Settings']),
    ({'text': 'Hidden row'}, []),
    ({'text': 'Collapsed'}, []),
])
def test_queries(query, texts):
    root = tree.from_uiautomator_xml(SETTINGS_XML)
    assert [n['text'] for n in tree.find(root, query)] == texts


def test_query_from_params_drops_blanks_and_any():
    assert tree.query_from({'text': '', 'id': 'x', 'clickable': 'any', 'enabled': 'false', 'index': 2}) == \
        {'id': 'x', 'enabled': False}


def test_a_tree_saved_as_json_loads_back():
    root = tree.from_uiautomator_xml(SETTINGS_XML)
    again = tree.load(json.dumps(root))
    assert [n['text'] for n in tree.walk(again)] == [n['text'] for n in tree.walk(root)]


# ---------------------------------------------------------------- Android


def test_finds_an_element_and_answers_a_detect_shaped_match_a_click_lands_in(phone):
    result, device = locate({'description': 'Search settings', 'elementVarName': 'search'})
    assert result.succeeded, result.summary
    match = result.output
    assert is_screenplan_image_result(match)
    assert match['point'] == (900, 180) and (match['width'], match['height']) == (140, 120)
    assert (match['original_width'], match['original_height']) == (1080, 2400)
    for _ in range(20):
        x, y = click_point(match, 1080, 2400)
        assert 900 <= x < 1040 and 180 <= y < 300
    assert result.variables['search']['id'] == 'com.android.settings:id/search_action_bar'
    assert result.fields['source'] == 'uiautomator2' and result.fields['matches'] == 1
    assert result.fields['box'] == [900, 180, 140, 120]
    assert phone['connected'] == ['emulator-5554']


def test_bounds_are_scaled_to_the_screenshot(phone):
    result, _ = locate({'text': 'Connected devices'}, device=FakeDevice(width=540, height=1200))
    assert result.output['point'] == (90, 350) and (result.output['width'], result.output['height']) == (260, 30)


def test_index_picks_among_matches(phone):
    result, _ = locate({'id': 'android:id/title', 'index': 1})
    assert result.succeeded and result.fields['element']['text'] == 'Connected devices'
    assert result.fields['matches'] == 2
    result, _ = locate({'id': 'android:id/title', 'index': 5})
    assert not result.succeeded and 'index 5' in result.summary


def test_no_element_is_a_failure_that_takes_no_screenshot(phone):
    result, device = locate({'text': 'Bluetooth'})
    assert not result.succeeded and result.output is None
    assert "text='Bluetooth'" in result.summary and result.fields['matches'] == 0
    assert device.screenshots == 0


def test_it_waits_for_the_element(phone):
    empty = '<hierarchy rotation="0"><node class="android.widget.FrameLayout" bounds="[0,0][1080,2400]" /></hierarchy>'
    phone['dumps'] = [empty, empty, SETTINGS_XML]
    result, _ = locate({'text': 'Settings', 'timeoutSeconds': 5})
    assert result.succeeded and result.fields['reads'] == 3


def test_a_template_param_reads_the_script_variables(phone):
    context = Context(FakeDevice(), state={'row': 'Connected'})
    prepared = prepare_params(PLUGIN.schema, {'textContains': '{row}'}, context.eval, context.unwrap)
    assert PLUGIN.run(prepared, context).fields['element']['text'] == 'Connected devices'


def test_without_uiautomator2_the_message_names_the_extra(monkeypatch):
    monkeypatch.delenv(plugin_module.TREE_FILE_ENV, raising=False)
    android.forget()
    monkeypatch.setitem(sys.modules, 'uiautomator2', None)
    with pytest.raises(AccessibilityUnavailable, match=r'screenplan-accessibility\[android\]'):
        locate({'text': 'Settings'})
    result, _ = locate({'text': 'Settings', 'onUnavailable': 'fail'})
    assert not result.succeeded and 'uiautomator2' in result.summary


def test_a_device_with_no_tree(monkeypatch):
    monkeypatch.delenv(plugin_module.TREE_FILE_ENV, raising=False)
    with pytest.raises(AccessibilityUnavailable, match='sim device'):
        locate({'text': 'x'}, device=FakeDevice(kind='sim'))
    result, _ = locate({'text': 'x', 'onUnavailable': 'fail'}, device=FakeDevice(kind='kvm'))
    assert not result.succeeded


# ---------------------------------------------------------------- Windows


class Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class Element:
    """What pywinauto's UIAElementInfo offers, for the attributes the tree reads."""

    def __init__(self, name='', control_type='Pane', automation_id='', rect=(0, 0, 0, 0), children=(), visible=True,
                 enabled=True, process_id=None):
        self.name, self.control_type, self.automation_id = name, control_type, automation_id
        self.class_name = control_type
        self.rectangle = Rect(*rect)
        self._children = list(children)
        self.visible, self.enabled, self.process_id = visible, enabled, process_id

    def children(self):
        return self._children


def desktop():
    notepad = Element('Untitled - Notepad', 'Window', rect=(100, 100, 900, 700), children=[
        Element('Text Editor', 'Document', '15', rect=(110, 160, 890, 690)),
        Element('File', 'MenuItem', rect=(110, 130, 150, 155)),
    ])
    calculator = Element('Calculator', 'Window', rect=(1000, 100, 1400, 700), children=[
        Element('Seven', 'Button', 'num7Button', rect=(1010, 400, 1100, 460)),
        Element('Hidden', 'Button', rect=(1010, 470, 1100, 530), visible=False),
    ])
    return Element('Desktop 1', 'Pane', rect=(0, 0, 1920, 1080), children=[notepad, calculator])


def test_a_ui_automation_tree():
    root = windows.tree_from_element(desktop())
    assert root['bounds'] == [0, 0, 1920, 1080]
    seven = tree.find(root, {'id': 'num7Button'})[0]
    assert seven['className'] == 'Button' and seven['clickable'] and seven['window'] == 'Calculator'
    assert seven['bounds'] == [1010, 400, 90, 60]
    assert tree.find(root, {'text': 'Hidden'}) == []
    only = windows.tree_from_element(desktop(), window_filter='notepad')
    assert [n['text'] for n in only['children']] == ['Untitled - Notepad']


def test_locates_on_windows_through_ui_automation(monkeypatch):
    monkeypatch.delenv(plugin_module.TREE_FILE_ENV, raising=False)
    monkeypatch.setattr(windows, '_root_element', desktop)
    # A screenshot at 150% scaling: the tree is in logical pixels.
    result, _ = locate({'text': 'Seven', 'className': 'Button', 'source': 'uia'},
                       device=FakeDevice(kind='python', width=2880, height=1620))
    assert result.succeeded
    assert result.output['point'] == (1515, 600) and (result.output['width'], result.output['height']) == (135, 90)


def test_without_pywinauto_the_message_names_the_extra(monkeypatch):
    monkeypatch.delenv(plugin_module.TREE_FILE_ENV, raising=False)
    monkeypatch.setitem(sys.modules, 'pywinauto', None)
    monkeypatch.setitem(sys.modules, 'pywinauto.uia_element_info', None)
    with pytest.raises(AccessibilityUnavailable, match=r'screenplan-accessibility\[windows\]'):
        locate({'text': 'x', 'source': 'uia'}, device=FakeDevice(kind='python'))


# ---------------------------------------------------------------- in a script


def test_the_plugin_is_found_by_its_entry_point(monkeypatch):
    monkeypatch.setenv(engine_plugins.ALLOWED_ENV, 'accessibilityLocate')
    engine_plugins.reset()
    info = engine_plugins.discover(refresh=True)['accessibilityLocate']
    assert info.distribution == 'screenplan-accessibility' and info.license == 'Apache-2.0'
    assert isinstance(engine_plugins.load_plugin('accessibilityLocate'), AccessibilityLocate)


def write_script(folder, actions, outputs=()):
    folder.mkdir(parents=True)
    props = {'targetSystem': 'none', 'width': None, 'height': None, 'scriptMode': 'train', 'deploymentToLibrary': False,
             'scriptReference': {'actionName': 'scriptReference', 'actionGroup': 0, 'childGroups': [], 'parentGroups': [],
                                 'actionData': {'targetSystem': 'none', 'scriptName': folder.name, 'scriptAttributes': [],
                                                'branchingBehavior': 'firstMatch', 'actionOrder': 'sequential',
                                                'scriptMaxActionAttempts': '3', 'onOutOfActionAttempts': 'returnFailure',
                                                'runMode': 'run', 'libraryScript': False, 'postActionDelay': '0'}}}
    (folder / 'actionRows.json').write_text(json.dumps([{'actions': actions, 'actionRowIndex': 0, 'rowID': 0}]))
    (folder / 'props.json').write_text(json.dumps(props))
    (folder / 'inputs.json').write_text('[]')
    (folder / 'outputs.json').write_text(json.dumps([[name, '', True] for name in outputs]))


def action(group, name, data, children=()):
    return {'actionName': name, 'actionGroup': group, 'actionLabel': None, 'rowIndex': 0, 'actionIndex': group - 1,
            'childGroups': [{'srcGroup': group, 'destGroup': c, 'destRowIndex': 0, 'destActionIndex': c - 1,
                             'type': 'firstMatch'} for c in children],
            'parentGroups': [], 'actionData': dict(data, postActionDelay='')}


def assignment(group, name, expression, children=()):
    return action(group, 'variableAssignment', {'targetSystem': 'none', 'outputVarName': name,
                                                'inputExpression': expression, 'inputParser': 'eval',
                                                'setIfNull': False}, children)


def locate_action(group, params, children=()):
    return action(group, 'pluginAction', {'plugin': 'accessibilityLocate', 'targetSystem': 'phone0',
                                          'outputVarName': 'element_match', 'params': params, 'pluginSchema': None,
                                          'pluginVersion': ''}, children)


def run_cli(tmp_path, folder, *args, env_extra=None):
    import cv2
    screen = tmp_path / 'screen.png'
    cv2.imwrite(str(screen), np.full((2400, 1080, 3), 90, dtype=np.uint8))
    env = dict(os.environ, PYTHONUTF8='1', PIKVM_LIB_LOG_FILE=os.devnull)
    for name in ('DISPLAY', 'SCREENPLAN_DATA_ROOT', 'SCREENPLAN_SCRIPT_PATH', engine_plugins.ALLOWED_ENV):
        env.pop(name, None)
    env[plugin_module.TREE_FILE_ENV] = str(HERE / 'settings.xml')
    env.update(env_extra or {})
    completed = subprocess.run(
        [sys.executable, '-m', 'ScriptEngine.cli', 'run', str(folder), '--device', 'phone0=file:' + str(screen),
         '--allow-plugin', 'accessibilityLocate', *[str(a) for a in args], '--json', '--data-root', str(tmp_path / 'data')],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding='utf-8', timeout=240,
        stdin=subprocess.DEVNULL)
    try:
        return completed, json.loads(completed.stdout)
    except ValueError:
        raise AssertionError(completed.stdout[-2000:] + completed.stderr[-3000:])


def test_in_a_script_the_match_goes_to_the_output_variable(tmp_path):
    script = tmp_path / 'scripts' / 'TreeFirst'
    write_script(script, [
        locate_action(1, {'text': 'Connected devices'}, children=[2]),
        assignment(2, 'where', "[element_match['point'][0], element_match['point'][1], element_match['width'], "
                               "element_match['height']]"),
    ], outputs=['where'])
    completed, result = run_cli(tmp_path, script)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['where']['value'] == [180, 700, 520, 60]
    recorded = json.loads(next(Path(result['runFolder']).rglob('*-pluginAction-1-result.json')).read_text())
    assert recorded['fields']['result']['element']['text'] == 'Connected devices'
    assert recorded['fields']['result']['source'] == 'file'


def test_in_a_script_no_element_falls_back_to_the_next_sibling(tmp_path):
    # The sibling stands in for a pixel detect: the tree is tried first.
    script = tmp_path / 'scripts' / 'FallBack'
    write_script(script, [
        locate_action(1, {'text': 'Bluetooth'}),
        assignment(2, 'used', "'pixels'"),
    ], outputs=['used'])
    completed, result = run_cli(tmp_path, script)
    assert result['status'] == 'passed', completed.stderr[-3000:]
    assert result['outputs']['used']['value'] == 'pixels'

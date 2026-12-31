# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Fake plugin packages for the plugin tests: a folder holding a module and
its .dist-info (METADATA and entry_points.txt), found through
SCREENPLAN_PLUGIN_PATH, the way a bundled engine finds a plugin installed
with `pip install --target`."""
import json
import textwrap
from pathlib import Path

FAKE_PLUGIN_MODULE = textwrap.dedent('''
    import os
    from screenplan.plugins import ActionPlugin, ActionResult, match_from_box

    IMPORTED = os.environ.get('FAKE_PLUGIN_IMPORT_MARKER')
    if IMPORTED:
        open(IMPORTED, 'a').write('imported\\n')


    class Echo(ActionPlugin):
        name = 'echo'
        title = 'Echo'
        description = 'Answers its params.'
        targets = ('none',)
        schema = {
            'type': 'object',
            'properties': {
                'text': {'type': 'string', 'x-screenplan-input': 'template'},
                'count': {'type': 'integer', 'default': 1, 'minimum': 0},
                'value': {'type': 'object', 'x-screenplan-input': 'expression'},
                'tags': {'type': 'array', 'items': {'type': 'string'}},
                'fail': {'type': 'boolean', 'default': False},
            },
            'required': ['text'],
            'additionalProperties': False,
        }

        def run(self, action_data, context):
            if action_data['fail']:
                return ActionResult.failure('asked to fail')
            return ActionResult(output=dict(action_data), variables={'echo_count': action_data['count']},
                                fields={'text': action_data['text']},
                                summary='echoed {}'.format(action_data['text']))


    class Secretive(ActionPlugin):
        name = 'secretive'
        schema = {
            'type': 'object',
            'properties': {
                'secretName': {'type': 'string', 'x-screenplan-secret': True},
                'message': {'type': 'string', 'x-screenplan-input': 'template'},
            },
            'required': ['secretName'],
        }

        def run(self, action_data, context):
            value = context.get_secret(action_data['secretName'])
            context.log('read the secret', value)
            context.add_file('note.txt', 'value=' + value)
            message = action_data.get('message') or ''
            return ActionResult(output=len(value), variables={'echoed': 'key=' + value},
                                fields={'echo': value, 'message': message},
                                summary='secret {} has {} characters'.format(value, len(value)))


    class Box(ActionPlugin):
        name = 'box'
        targets = ('device',)
        schema = {
            'type': 'object',
            'properties': {
                'x': {'type': 'integer'}, 'y': {'type': 'integer'},
                'width': {'type': 'integer'}, 'height': {'type': 'integer'},
            },
            'required': ['x', 'y', 'width', 'height'],
        }

        def run(self, action_data, context):
            device = context.device()
            screen = device.screenshot()
            match = match_from_box(screen, action_data['x'], action_data['y'], action_data['width'],
                                   action_data['height'])
            return ActionResult(output=match, fields={'kind': device.kind, 'device_id': device.device_id},
                                summary='box on {}'.format(device.kind))


    class Wrong:
        name = 'notTheEntryPointName'
        schema = {'type': 'object'}

        def run(self, action_data, context):
            return ActionResult()
''')


def write_plugin_package(folder, entry_points=None, distribution='fake-screenplan-plugins', version='0.0.1',
                         module='fake_screenplan_plugins', source=FAKE_PLUGIN_MODULE):
    """Writes the package into `folder` (a plugin path folder) and answers it."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if entry_points is None:
        entry_points = {'echo': module + ':Echo', 'secretive': module + ':Secretive', 'box': module + ':Box'}
    (folder / (module + '.py')).write_text(source, encoding='utf-8')
    dist_info = folder / '{}-{}.dist-info'.format(distribution.replace('-', '_'), version)
    dist_info.mkdir(exist_ok=True)
    (dist_info / 'METADATA').write_text(
        'Metadata-Version: 2.1\nName: {}\nVersion: {}\nLicense-Expression: Apache-2.0\n'.format(distribution, version),
        encoding='utf-8')
    lines = ['[screenplan.actions]'] + ['{} = {}'.format(name, value) for name, value in entry_points.items()]
    (dist_info / 'entry_points.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return folder


def plugin_action(group, plugin, params, output_var='', target='none', children=()):
    return {'actionName': 'pluginAction', 'actionGroup': group, 'actionLabel': None, 'rowIndex': 0,
            'actionIndex': group - 1,
            'childGroups': [{'srcGroup': group, 'destGroup': c, 'destRowIndex': 0, 'destActionIndex': c - 1,
                             'type': 'firstMatch'} for c in children],
            'parentGroups': [],
            'actionData': {'targetSystem': target, 'plugin': plugin, 'params': params,
                           'outputVarName': output_var, 'pluginSchema': None, 'pluginVersion': None,
                           'postActionDelay': ''}}


def json_dump(value):
    return json.dumps(value)

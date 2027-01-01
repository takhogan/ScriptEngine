# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import json
import os
import sys
import glob

from ScriptEngine.common.constants.script_engine_constants import SCRIPT_LIBRARY_FOLDER, SYSTEM_SCRIPTS_FOLDER
import cv2
import numpy as np

from zipfile import ZipFile
from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.common.device_slots import map_v22_script
script_logger = ScriptLogger()


# Script files are UTF-8, whatever the host's code page: the editor and the
# controller write them so, and an action's text (a conditional's icon, a typed
# string, a variable's value) can hold any character. Opened without an
# encoding, Python on Windows reads them as cp1252, which has no character for
# the bytes 0x81, 0x8D, 0x8F, 0x90 and 0x9D: a script holding 🔐 or ⌨️ then
# stopped with "'charmap' codec can't decode byte 0x90". The frozen engine
# runs in an isolated interpreter that ignores the controller's PYTHONUTF8, so
# the encoding is given here. utf-8-sig also takes a file saved with a BOM, as
# json.loads already does for the bytes of a zipped script.
def _open_script_json(path):
    return open(path, 'r', encoding='utf-8-sig')


def _not_utf8(path, error):
    return ValueError(
        "SCRIPT LOAD: %s is not UTF-8 text: byte 0x%02x at offset %d cannot be read. "
        "A script saved by the editor or write_script is always UTF-8; this file was changed "
        "or damaged outside them. Save the script again from the editor."
        % (path, error.object[error.start], error.start))


def _load_json(file_obj):
    try:
        return json.load(file_obj)
    except UnicodeDecodeError as e:
        raise _not_utf8(getattr(file_obj, 'name', '<script file>'), e) from e


def _set_by_path(root, path, value):
    """Write a value at a dot-path inside `root` (mirrors the writer-side
    helper). Numeric segments traverse arrays; everything else is treated as
    object-key access. Parent containers must already exist."""
    parts = path.split('.')
    cur = root
    for part in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur[part]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def _read_asset_payload(asset_path, asset_type, dir_path, script_zip, script_path_in_zip):
    """Load a single asset file as the appropriate Python type for its
    `assetType`. Returns None if the file cannot be located."""
    image_types = {'image'}
    json_types = {'json', 'pointList'}
    text_types = {'text', 'shellScript'}

    if script_zip is not None and script_path_in_zip is not None:
        zip_path = (script_path_in_zip + '/' + asset_path.lstrip('/')).replace('\\', '/')
        if zip_path not in script_zip.namelist():
            return None
        with script_zip.open(zip_path, 'r') as f:
            blob = f.read()
        try:
            if asset_type in json_types:
                return json.loads(blob.decode('utf-8'))
            if asset_type in text_types:
                return blob.decode('utf-8')
        except UnicodeDecodeError as e:
            raise _not_utf8(zip_path, e) from e
        # default: image bytes → ndarray via cv2.imdecode
        arr = np.frombuffer(blob, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)

    full_path = os.path.join(dir_path, asset_path) if dir_path else asset_path
    if not os.path.exists(full_path):
        return None
    if asset_type in json_types:
        with _open_script_json(full_path) as f:
            return _load_json(f)
    if asset_type in text_types:
        with open(full_path, 'r', encoding='utf-8') as f:
            try:
                return f.read()
            except UnicodeDecodeError as e:
                raise _not_utf8(full_path, e) from e
    return cv2.imread(full_path)


def _walk_action_assets(action, dir_path, script_zip, script_path_in_zip):
    """Apply each entry in `action.actionAssets` to the action: load the
    referenced file and place it at the entry's `attributePath`. No-op when
    an action carries no asset entries.

    Raises if any registered asset cannot be loaded or placed — a missing
    or unreadable asset means the on-disk script is malformed and we'd
    otherwise run with silently-dropped images at runtime."""
    action_name = action.get("actionName", "<unknown>")
    asset_entries = action.get("actionAssets") or []
    for entry in asset_entries:
        if not isinstance(entry, dict):
            continue
        file_path = entry.get("filePath")
        attribute_path = entry.get("attributePath")
        if not file_path or not attribute_path:
            msg = f"actionAssets: malformed entry on {action_name} (missing filePath or attributePath): {entry!r}"
            script_logger.log(msg, level='error')
            raise ValueError(msg)
        asset_type = entry.get("assetType", "image")
        value = _read_asset_payload(file_path, asset_type, dir_path, script_zip, script_path_in_zip)
        if value is None:
            msg = f"actionAssets: missing payload for {file_path} (action {action_name}, attribute {attribute_path})"
            script_logger.log(msg, level='error')
            raise FileNotFoundError(msg)
        try:
            _set_by_path(action, attribute_path, value)
        except (KeyError, IndexError, TypeError) as e:
            msg = f"actionAssets: could not set {attribute_path} on {action_name}: {e}"
            script_logger.log(msg, level='error')
            raise RuntimeError(msg) from e


def set_output_mask(positive_example, img_type_prefix, include_contained_area, exclude_matched_area):
    if include_contained_area and exclude_matched_area:
        if "containedAreaMask" not in positive_example:
            return positive_example
        positive_example[img_type_prefix + "outputMask"] = positive_example[
            img_type_prefix + "containedAreaMask"].copy()
    elif include_contained_area and not exclude_matched_area:
        if "containedAreaMask" not in positive_example or "mask" not in positive_example:
            return positive_example
        positive_example[img_type_prefix + "outputMask"] = cv2.bitwise_or(
            positive_example[img_type_prefix + "mask"].copy(),
            positive_example[img_type_prefix + "containedAreaMask"].copy()
        )
    elif not include_contained_area and exclude_matched_area:
        if "containedAreaMask" not in positive_example or "mask" not in positive_example:
            return positive_example
        positive_example[img_type_prefix + "outputMask"] = cv2.bitwise_and(
            positive_example[img_type_prefix + "mask"].copy(),
            positive_example[img_type_prefix + "containedAreaMask"].copy()
        )
    else:
        if "mask" not in positive_example:
            return positive_example
        positive_example[img_type_prefix + "outputMask"] = positive_example[img_type_prefix + "mask"].copy()
    positive_example[img_type_prefix + "outputMask_single_channel"] = np.uint8(
        cv2.cvtColor(positive_example[img_type_prefix + "outputMask"].copy(), cv2.COLOR_BGR2GRAY)
    )
    return positive_example

def script_to_string(script_name, action_rows):
    def childGroupLink_to_child(childGroupLink):
        if not childGroupLink["type"] == "outOfAttemptsHandler":
            return action_rows[childGroupLink["destRowIndex"]]["actions"][childGroupLink["destActionIndex"]]
        return None
    def dfs(action, depth, visited, unpack_childLink=True):
        string = ' ' * depth + str(action["actionName"]) + "-" + str(action["actionGroup"]) + '\n'
        for childGroupLink in action["childGroups"]:
            if unpack_childLink:
                child = childGroupLink_to_child(childGroupLink)
            else:
                child = childGroupLink
            if child is None:
                continue
            link_key = str(action["actionGroup"]) + "-" + str(child["actionGroup"])
            if link_key in visited:
                continue
            else:
                visited.add(link_key)
            string += dfs(child, depth + 1, visited)
        return string
    if len(action_rows) > 0:
        return dfs({
            "actionName" : "script",
            "actionGroup" : script_name,
            "childGroups" : action_rows[0]["actions"]
        }, 0, set(), unpack_childLink=False)
    else:
        return "script-" + script_name


# The newest script format (interfaceVersion.txt) this engine runs: the same
# number as @screenplan/script-vcs CURRENT_INTERFACE_VERSION, raised with it.
SUPPORTED_INTERFACE_VERSION = 25


class ScriptVersionTooNewError(Exception):
    """A script saved in a newer format than this engine runs (run-result.json
    error code VERSION_TOO_NEW): running it would fail at the first action
    this engine does not know."""

    code = 'VERSION_TOO_NEW'

    def __init__(self, script_name, interface_version, supported=SUPPORTED_INTERFACE_VERSION):
        self.script = script_name
        self.interface_version = interface_version
        self.supported = supported
        super().__init__(
            'VERSION_TOO_NEW: {} is in script format {}, and this engine runs up to format {}: '
            'update ScreenPlan on this host'.format(script_name, interface_version, supported))


def check_interface_version(script_name, interface_version):
    """Raises ScriptVersionTooNewError for a format newer than this engine runs.
    None (no interfaceVersion.txt, or an unreadable one) passes, as before."""
    if interface_version is not None and interface_version > SUPPORTED_INTERFACE_VERSION:
        raise ScriptVersionTooNewError(script_name, interface_version)


def _read_interface_version(dir_path, script_zip=None, script_path_in_zip=None):
    """interfaceVersion.txt as an int, or None when it is missing or unreadable."""
    try:
        if script_zip is not None:
            with script_zip.open(script_path_in_zip + '/interfaceVersion.txt', 'r') as f:
                return int(f.read().decode('utf-8').strip())
        with open(os.path.join(dir_path, 'interfaceVersion.txt'), 'r', encoding='utf-8') as f:
            return int(f.read().strip())
    except Exception:
        return None


def parse_script_file(
        script_name,
        action_rows_file_obj,
        props_file_obj,
        inputs_file_obj,
        outputs_file_obj,
        dir_path,
        script_zip=None,
        script_path_in_zip=None):
    script_logger.log('SCRIPT LOAD: loading script ', script_name)
    interface_version = _read_interface_version(dir_path, script_zip, script_path_in_zip)
    check_interface_version(script_name, interface_version)
    with action_rows_file_obj as action_rows_file:
        action_rows = _load_json(action_rows_file)
    script_logger.log(script_to_string(script_name, action_rows), level='info')
    # A pluginAction whose plugin is not installed or not allowed here: the
    # script fails to load, naming the plugin, before any action runs.
    from ScriptEngine.plugins import check_script_plugins
    check_script_plugins(script_name, action_rows)
    for action_row in action_rows:
        for action in action_row["actions"]:
            _walk_action_assets(action, dir_path, script_zip, script_path_in_zip)

            detect_type_action = action["actionName"] in {
                "clickAction",
                "mouseScrollAction",
                "declareScene",
                "dragLocationSource",
                "dragLocationTarget",
                "detectObject"
            }
            if detect_type_action:
                include_contained_area = action["actionData"].get('includeContainedAreaInOutput', False)
                exclude_matched_area = action["actionData"].get('excludeMatchedAreaFromOutput', False)
                for pair in action["actionData"]["positiveExamples"]:
                    for obj_key in ("floatingObject", "fixedObject"):
                        if obj_key not in pair:
                            continue
                        positive_example = pair[obj_key]
                        mask_value = positive_example.get("mask")
                        if mask_value is not None:
                            positive_example["mask_single_channel"] = np.uint8(cv2.cvtColor(mask_value.copy(), cv2.COLOR_BGR2GRAY))
                        set_output_mask(positive_example, '', include_contained_area, exclude_matched_area)

    with props_file_obj as props_file:
        props = _load_json(props_file)

    # Device slots: a file still at interface version 22 (a rollback, or a
    # deploy from before the bulk migration) has driver types for targets.
    # Map them the way @screenplan/script-vcs migrateV22ToV23 does.
    if map_v22_script(action_rows, props, interface_version):
        script_logger.log('SCRIPT LOAD: {} is at interface version {}: mapped its targets to device slots'.format(
            script_name, interface_version), level='info')

    with inputs_file_obj as inputs_file:
        inputs = _load_json(inputs_file)

    with outputs_file_obj as outputs_file:
        outputs = _load_json(outputs_file)

    return {
        'actionRows': action_rows,
        'props': props,
        'inputs' : inputs,
        'outputs' : outputs
    }
# self.use_library = use_library if use_library is not None \
#             else (True if self.props['deploymentToLibrary'] == 'true' else False)
SCRIPT_PATH_ENV = 'SCREENPLAN_SCRIPT_PATH'


def script_search_path():
    """The folders searched for a script before the library, in order:
    $SCREENPLAN_SCRIPT_PATH, split on os.pathsep. `screenplan run ./MyScript`
    sets it to the script folder's parent, so a scriptReference finds the
    folder's siblings first (a repo of scripts runs in CI), then the library.
    An environment variable rather than a module setting, so the detect and
    parallel workers the run spawns search the same folders."""
    value = os.environ.get(SCRIPT_PATH_ENV) or ''
    return [folder for folder in value.split(os.pathsep) if folder]


def _resolve_library_script_path(script_name, system_script, workspace):
    """Resolve a (non-zip) script directory to load from.

    Regular runs read `scripts/scriptLibrary/{workspace}/{name}`. For a
    testScript run (`system_script=True`) resolve the first existing directory
    among the `.system` scratch workspace, the user's workspace, then the legacy
    `systemScripts/` location — so changed scripts staged in `.system` win,
    unchanged ones fall back to the user workspace, and any handled/legacy system
    script still resolves to systemScripts. Falls back to the systemScripts path
    string when nothing exists (preserves the legacy `.zip` handling below for a
    `.zip` script_name).
    """
    for search_dir in script_search_path():
        candidate = os.path.join(search_dir, script_name).replace('\\', '/')
        if os.path.isdir(candidate):
            return candidate
    if not system_script:
        return SCRIPT_LIBRARY_FOLDER + '/' + workspace + '/' + script_name
    candidates = [
        SCRIPT_LIBRARY_FOLDER + '/.system/' + script_name,
        SCRIPT_LIBRARY_FOLDER + '/' + workspace + '/' + script_name,
        SYSTEM_SCRIPTS_FOLDER + '/' + script_name,
    ]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return SYSTEM_SCRIPTS_FOLDER + '/' + script_name


def parse_script(script_name, system_script=False, workspace="Default"):
    # is_backslash_system = script_file_path.count('/') > script_file_path.count('\\')
    script_file_path = _resolve_library_script_path(script_name, system_script, workspace)
    dir_path = os.path.splitext(script_file_path)[0]
    if system_script and os.path.splitext(script_file_path)[1] == '.zip':
        script_path = os.path.splitext(os.path.basename(script_file_path))[0]
        # TODO this method is referencing files outside of the zip, will not work if uncompressed file is not there
        with ZipFile(script_file_path) as script_zip:
            action_rows_file_obj = script_zip.open(script_path + '/actionRows.json', 'r')
            props_file_obj = script_zip.open(script_path + '/props.json', 'r')
            inputs_file_obj = script_zip.open(script_path + '/inputs.json', 'r')
            outputs_file_obj = script_zip.open(script_path + '/outputs.json', 'r')
            script_name = script_path
            script_obj = parse_script_file(
                script_name,
                action_rows_file_obj,
                props_file_obj,
                inputs_file_obj,
                outputs_file_obj,
                dir_path,
                script_zip,
                script_path
            )
            use_library_scripts = script_obj['props']['deploymentToLibrary'] == 'true'
            if use_library_scripts:
                script_logger.log('mode use_library_scripts not supported for zip file, extract zip file to a directory', level='error')
                sys.exit(1)
            script_obj['props']["script_path"] = script_file_path
            script_obj['props']["script_name"] = script_name
            include_scripts = {}
            for file_path_split in filter(lambda namelist: namelist[-1] == 'props.json',
                                          filter(lambda namelist: len(namelist) == 4,
                                                 filter(lambda namelist: namelist[0] != '__MACOSX',
                                                        map(lambda namelist: namelist.split('/'),
                                                            script_zip.namelist())))):
                file_path_split = file_path_split[:-1]
                include_script_name = file_path_split[-1]
                include_file_path = '/'.join(file_path_split)
                action_rows_file_obj = script_zip.open(include_file_path + '/actionRows.json', 'r')
                props_file_obj = script_zip.open(include_file_path + '/props.json', 'r')
                inputs_file_obj = script_zip.open(include_file_path + '/inputs.json', 'r')
                outputs_file_obj = script_zip.open(include_file_path + '/outputs.json', 'r')
                include_dir_path = '/'.join(dir_path.split('/')[:-1] + include_file_path.split('/'))
                include_script_obj = parse_script_file(
                    include_script_name,
                    action_rows_file_obj,
                    props_file_obj,
                    inputs_file_obj,
                    outputs_file_obj,
                    include_dir_path,
                    script_zip,
                    include_file_path
                )
                include_script_obj['props']['script_name'] = include_script_name
                include_script_obj['props']["dir_path"] = include_dir_path
                include_scripts[include_script_name] = include_script_obj
    else:
        script_path = script_file_path
        action_rows_file_obj = _open_script_json(script_path + '/actionRows.json')
        props_file_obj = _open_script_json(script_path + '/props.json')
        inputs_file_obj = _open_script_json(script_path + '/inputs.json')
        outputs_file_obj = _open_script_json(script_path + '/outputs.json')
        script_name = script_path.split('/')[-1]
        script_obj = parse_script_file(
            script_name,
            action_rows_file_obj,
            props_file_obj,
            inputs_file_obj,
            outputs_file_obj,
            dir_path,
            None,
            None
        )
        use_library_scripts = script_obj['props']['deploymentToLibrary'] == 'true'
        action_rows_file_obj.close()
        props_file_obj.close()
        inputs_file_obj.close()

        script_obj['props']["script_path"] = script_file_path
        script_obj['props']["script_name"] = script_name
        include_scripts = {}
        for include_file_path in map(lambda filepath: filepath.replace('\\','/'), glob.glob(script_path + '/include/*/')):
            include_file_path = include_file_path[:-1]
            include_script_name = include_file_path.split('/')[-1]
            include_parse_file_path = _resolve_library_script_path(os.path.basename(include_file_path), system_script, workspace) \
                if use_library_scripts else include_file_path
            action_rows_file_obj = _open_script_json(include_parse_file_path + '/actionRows.json')
            props_file_obj = _open_script_json(include_parse_file_path + '/props.json')
            inputs_file_obj = _open_script_json(include_parse_file_path + '/inputs.json')
            outputs_file_obj = _open_script_json(include_parse_file_path + '/outputs.json')
            include_dir_path = include_file_path
            include_script_obj = parse_script_file(
                include_script_name,
                action_rows_file_obj,
                props_file_obj,
                inputs_file_obj,
                outputs_file_obj,
                include_parse_file_path,
                None,
                None
            )
            action_rows_file_obj.close()
            props_file_obj.close()
            inputs_file_obj.close()
            include_script_obj['props']['script_name'] = include_script_name
            include_script_obj['props']["dir_path"] = include_dir_path
            include_scripts[include_script_name] = include_script_obj
    script_obj['props']["dir_path"] = dir_path
    include_scripts[script_name] = script_obj
    script_obj['include'] = include_scripts
    return script_obj


def parse_zip(script_name, system_script=False, workspace="Default"):
    return parse_script(script_name, system_script, workspace)

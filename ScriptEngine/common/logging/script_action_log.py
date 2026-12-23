# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import datetime
import os
import uuid
import json
from concurrent.futures import ThreadPoolExecutor

from ScriptEngine.common.constants.script_engine_constants import relative_data_path
from ScriptEngine.common.logging import action_result

# Shared cross-project contract. The on-disk shape of action-log.json is
# defined by `ScriptActionLog` in screenplan_contracts (packages/screenplan-contracts).
# We validate every flush against that schema when SHARED_CONTRACTS_VALIDATE=1
# is set so the contract is enforced opt-in during development without
# affecting production runs.
try:  # soft import — engine still runs if screenplan_contracts isn't installed
    from screenplan_contracts import validate_script_action_log as _validate_action_log
    from screenplan_contracts import ContractValidationError as _ContractValidationError
except Exception:  # pragma: no cover - dev fallback
    _validate_action_log = None
    _ContractValidationError = Exception
_CONTRACTS_ENABLED = os.environ.get('SHARED_CONTRACTS_VALIDATE') == '1'

# Single worker keeps JSON writes ordered and off the main thread.
# Non-daemon by default so pending writes complete before interpreter exit.
_log_executor = ThreadPoolExecutor(max_workers=1)



class ScriptActionLog:
    # (target) -> (slot, device id): the run's DeviceController.describe_target.
    device_describer = None

    def __init__(self, action, log_folder, log_header, script_counter):
        self.default_path_header = log_folder + log_header + '-'
        self.base_path = log_folder
        self.pre_file = None
        self.post_file = None
        self.supporting_files = []
        self.children = []
        self.id = str(uuid.uuid4())
        self.name = action["actionName"] + '-' + str(action["actionGroup"])
        self.script_counter = script_counter
        self.status = 'RUNNING'
        self.summary = ''
        self.start_time = datetime.datetime.now(datetime.timezone.utc)
        self.sync_end_time = None
        self.script_log_folder = None
        self.target_system = action['actionData']['targetSystem']
        # Device slots: the run-level slot the target resolved to (after the
        # calling scripts' deviceMaps) and the device bound there. Set by the
        # run's DeviceController through device_describer; None for an action
        # that needs no device, and outside a run.
        self.device_slot, self.device_id = None, None
        describer = ScriptActionLog.device_describer
        if describer is not None and self.target_system != 'none' and action["actionName"] != "scriptReference":
            try:
                self.device_slot, self.device_id = describer(self.target_system)
            except Exception:
                pass
        self.attributes = {}
        if action["actionName"] == "scriptReference":
            self.type = "script"
            self.script_name = action["actionData"]["scriptName"]
        else:
            self.type = "action"
            self.script_name = None

        if action["actionName"] == "scriptReference":
            self.attributes = {
                "branchingBehavior": action["actionData"]["branchingBehavior"],
                "runMode": action["actionData"]["runMode"],
                "actionOrder": action["actionData"]["actionOrder"],
                "scriptMaxActionAttempts": action["actionData"]["scriptMaxActionAttempts"]
            }
        elif action["actionName"] == "detectObject":
            self.attributes = {
                "detectActionType": action["actionData"]["detectActionType"]
            }

        # Every action writes a result file (see action_result.py), listed
        # first among its supporting files.
        self.result_path = None
        if self._capture_file('result'):
            self.result_path = self.default_path_header + action_result.RESULT_FILE_SUFFIX
            self._result_envelope = action_result.envelope(
                action["actionName"], action.get("actionGroup"), script_counter
            )
            self.supporting_files.append(('text', self.result_path))
            self.update_result({})

        self.to_dict()

    def _write_text_file(self, path, mode, contents, end):
        with open(path, mode, encoding='utf-8', errors='replace') as f:
            f.write(contents + end)

    @staticmethod
    def _capture_file(role):
        # Gate artifact capture by log level. pre files (an action's inputs, so
        # it can be diagnosed and replayed) and post files (which feed the log
        # video) survive at info and debug but are dropped at error; supporting
        # files are debug-only detail. Lazy import avoids the
        # script_logger <-> script_action_log import cycle.
        from ScriptEngine.common.logging.script_logger import ScriptLogger
        min_level = 'debug' if role == 'supporting' else 'info'  # pre, post, result
        return ScriptLogger.get_logger().should_log(min_level)

    def _flush(self):
        # Paths are recorded relative to the data root (see relative_data_path).
        # Only the serialised payload is converted — every in-memory value stays
        # absolute, because this process writes to them directly.
        payload = {
                'base_path' : relative_data_path(self.base_path),
                'action_log_path' : relative_data_path(self.get_action_log_path()),
                'id' : self.id,
                'name' : self.name,
                'target_system' : self.target_system,
                'device_slot' : self.device_slot,
                'device_id' : self.device_id,
                'script_name' : self.script_name,
                'script_log_folder': relative_data_path(self.get_script_log_folder()),
                'script_counter' : self.get_script_counter(),
                'log_object_type' : self.type,
                'tree_entity_type' : 'node',
                'status' : self.get_status(),
                'summary' : self.summary,
                'start_time' : self.start_time.strftime("%Y-%m-%d %H:%M:%S.%f"),
                'elapsed' : (
                    (self.sync_end_time - self.start_time).total_seconds()
                    if self.sync_end_time is not None
                    else (datetime.datetime.now(datetime.timezone.utc) - self.start_time).total_seconds()
                ),
                'async_elapsed' : (datetime.datetime.now(datetime.timezone.utc) - self.start_time).total_seconds(),
                'pre_file' : {
                    'file_type' : self.pre_file[0],
                    'file_path' : relative_data_path(self.pre_file[1])
                } if self.pre_file is not None else {},
                'post_file' : {
                    'file_type' : self.post_file[0],
                    'file_path' : relative_data_path(self.post_file[1])
                } if self.post_file is not None else {},
                'supporting_files' : [
                    {
                        'file_type' : supporting_file[0],
                        'file_path' : relative_data_path(supporting_file[1])
                    } for supporting_file in self.supporting_files
                ],
                'children' : [
                    {
                        'id' : child.get_id(),
                        'script_counter' : child.get_script_counter(),
                        'log_object_type' : child.get_type(),
                        'tree_entity_type' : 'child',
                        'action_log_path' : relative_data_path(child.get_action_log_path())
                    } for child in self.children
                ],
                'attributes' : self.attributes
            }
        if _CONTRACTS_ENABLED and _validate_action_log is not None:
            try:
                _validate_action_log(payload)
            except _ContractValidationError as exc:
                # Fail fast in dev; never silently corrupt the contract.
                raise
        with open(self.default_path_header + 'action-log.json', 'w') as action_log_file:
            json.dump(payload, action_log_file)
    def to_dict(self):
        _log_executor.submit(self._flush)

    def flush_now(self):
        """Writes the file and waits for it, after every write queued before:
        for a status the controller must read once the process has exited."""
        _log_executor.submit(self._flush).result()

    def set_pre_file(self, file_type, relative_path : str, log_header : bool =True, absolute_path : bool =False):
        if not self._capture_file('pre'):
            return
        self.pre_file = (
            file_type,
            (
                (self.default_path_header if log_header else self.base_path) + relative_path
            ) if not absolute_path else relative_path
        )
        self.to_dict()

    def add_pre_file(self, file_type, relative_path, file_contents, end='\n', log_header=True):
        if not self._capture_file('pre'):
            return
        self.pre_file = (
            file_type,
            (self.default_path_header if log_header else self.base_path) + relative_path
        )
        self.to_dict()
        if file_type == 'text':
            _log_executor.submit(self._write_text_file, self.pre_file[1], 'w', file_contents, end)
        else:
            raise Exception('Unsupported File Type')

    def append_pre_file(self, file_type, file_contents, end='\n'):
        if not self._capture_file('pre'):
            return
        if self.pre_file[0] != file_type:
            raise Exception(
                'Attempting to append contents of type ' + file_type +
                ' to file ' + str(self.pre_file) + ' of type ' + self.pre_file[0] +
                ' contents: ' + str(file_contents)
            )
        if file_type == 'text':
            _log_executor.submit(self._write_text_file, self.pre_file[1], 'a', file_contents, end)
        else:
            raise Exception('Unsupported File Type')

    def set_post_file(self, file_type, relative_path, log_header=True, absolute_path=False):
        if not self._capture_file('post'):
            return
        self.post_file = (
            file_type,
            (
                (self.default_path_header if log_header else self.base_path) + relative_path
            ) if not absolute_path else relative_path
        )
        self.to_dict()

    def add_post_file(self, file_type, relative_path, file_contents, end='\n', log_header=True):
        if not self._capture_file('post'):
            return
        self.post_file = (
            file_type,
            (self.default_path_header if log_header else self.base_path) + relative_path
        )
        self.to_dict()
        if file_type == 'text':
            _log_executor.submit(self._write_text_file, self.post_file[1], 'w', file_contents, end)
        else:
            raise Exception('Unsupported File Type')

    def append_post_file(self, file_type, file_contents, end='\n'):
        if not self._capture_file('post'):
            return
        if self.post_file[0] != file_type:
            raise Exception(
                'Attempting to append contents of type ' + file_type +
                ' to file ' + str(self.post_file) + ' of type ' + self.post_file[0] +
                ' contents: ' + str(file_contents)
            )
        if file_type == 'text':
            _log_executor.submit(self._write_text_file, self.post_file[1], 'a', file_contents, end)
        else:
            raise Exception('Unsupported File Type')

    def add_supporting_file_reference(self, file_type, relative_path, log_header=True, force=False):
        # force keeps a supporting file even at error level. Used for the run log
        # (global-stdout.txt), which stays relevant when no other artifacts exist.
        if not force and not self._capture_file('supporting'):
            return
        new_supporting_file_path = (
           self.default_path_header if log_header else self.base_path
        ) + relative_path
        for supporting_file_type,supporting_file_path in self.supporting_files:
            if supporting_file_path == new_supporting_file_path:
                raise Exception('Attempting to add supporting file reference with path ' + new_supporting_file_path + ' but file already exists with path ' + supporting_file_path)
        self.supporting_files.append((file_type, new_supporting_file_path))
        self.to_dict()

    def add_supporting_absolute_file_reference(self, file_type, absolute_path, force=False):
        # force keeps a supporting file even at error level. Used for the run log
        # (stdout.txt), which stays relevant when no other artifacts exist.
        if not force and not self._capture_file('supporting'):
            return
        for supporting_file_type,supporting_file_path in self.supporting_files:
            if supporting_file_path == absolute_path:
                raise Exception('Attempting to add supporting file reference with absolute path ' + absolute_path + ' but file already exists with path ' + supporting_file_path)
        self.supporting_files.append((file_type, absolute_path))
        self.to_dict()

    def add_supporting_file(self, file_type, relative_path, file_contents, end='\n', log_header=True, force=False):
        # force keeps a supporting file even at error level. Used for run-outcome
        # logs (errors.txt / completed.txt), which stay relevant at any log level.
        if not force and not self._capture_file('supporting'):
            return
        new_supporting_file_path = (
            self.default_path_header if log_header else self.base_path
        ) + relative_path
        for supporting_file_type, supporting_file_path in self.supporting_files:
            if supporting_file_path == new_supporting_file_path:
                raise Exception('Attempting to add supporting file with path ' + new_supporting_file_path + ' but file already exists with path ' + supporting_file_path)
        self.supporting_files.append((file_type, new_supporting_file_path))
        self.to_dict()
        if file_type == 'text':
            _log_executor.submit(self._write_text_file, new_supporting_file_path, 'w', file_contents, end)
        else:
            raise Exception('Unsupported File Type')

    def append_supporting_file(self, file_type, relative_path, file_contents, end='\n', log_header=True):
        if not self._capture_file('supporting'):
            return
        existing_supporting_file_path = (
            self.default_path_header if log_header else self.base_path
        ) + relative_path
        file_exists = False
        for supporting_file_type, supporting_file_path in self.supporting_files:
            if supporting_file_path == existing_supporting_file_path:
                file_exists = True
                if supporting_file_type != file_type:
                    raise Exception(
                        'Attempting to append contents of type ' + file_type +
                        ' to file ' + str(supporting_file_path) + ' of type ' + supporting_file_type +
                        ' contents: ' + str(file_contents)
                    )
        if not file_exists:
            raise Exception('Attempting to append to non-existent file, contents of type ' + file_type +
                        ' to file ' + str(existing_supporting_file_path) +
                        ' contents: ' + str(file_contents))
        if file_type == 'text':
            _log_executor.submit(self._write_text_file, existing_supporting_file_path, 'a', file_contents, end)
        else:
            raise Exception('Unsupported File Type')

    def update_result(self, fields):
        """Merge `fields` into this action's result file (see action_result.py).

        Nested objects merge, so `{'target': {'screenshot_point': ...}}` adds to
        a target recorded earlier rather than replacing it.
        """
        if self.result_path is None:
            return
        _log_executor.submit(
            action_result.write_result,
            self.result_path,
            dict(self._result_envelope, fields={}),
            action_result.jsonable(fields)
        )

    def set_capture(self, capture):
        """Record the screenshot behind the pre file (capture_log.py)."""
        if self.result_path is None:
            return
        _log_executor.submit(
            action_result.write_result,
            self.result_path,
            dict(self._result_envelope, fields={}),
            {},
            {'capture': action_result.jsonable(capture)}
        )

    def add_child(self, action_logger):
        self.children.append(action_logger)
        self.to_dict()

    def get_id(self):
        return self.id

    def get_type(self):
        return self.type

    def get_action_log_path(self):
        return self.default_path_header + 'action-log.json'

    def get_status(self):
        return self.status

    def set_status(self, status):
        self.status = status
        if status != 'RUNNING' and self.sync_end_time is None:
            self.sync_end_time = datetime.datetime.now(datetime.timezone.utc)
        self.to_dict()
    
    def set_summary(self, summary):
        self.summary = summary

    def get_script_counter(self):
        return self.script_counter

    def get_script_log_folder(self):
        return self.script_log_folder

    def set_script_log_folder(self, script_log_folder_path):
        self.script_log_folder = script_log_folder_path
        self.to_dict()


class DetachedActionLog:
    """The action log when no action is being logged: every call does nothing.

    It is what ScriptLogger.get_action_log() returns outside a run, so the
    helpers an action uses (detects, colour compares) can run as a library,
    as the UI mapper's template re-evaluation does, without a run folder or an
    action to report to (UI_MAPPER.md §5.1).
    """

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


DETACHED_ACTION_LOG = DetachedActionLog()

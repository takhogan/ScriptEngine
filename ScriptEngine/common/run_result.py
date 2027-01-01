# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""run-result.json: one machine-readable answer for a run, beside outputs.json.

Every run folder gets one, however the run ends, written whole or not at all
(a temporary file renamed into place). Its schema is
run-result.schema.json in screenplan-contracts; the fields:

    version      1
    status       passed | failed | timed_out | cancelled | needs_approval
                 | needs_user | error
    exitCode     the code `screenplan run` exits with for this result (EXIT_CODES)
    script       {name, id, commit, path}: id from the folder's id.txt, commit
                 the git commit of a script run from a path (else null)
    runId        the run's id (--script-id)
    devices      {slot: device} as bound; "*" is a device for every slot
    startedAt    ISO 8601, UTC
    endedAt      ISO 8601, UTC
    outputs      as outputs.json's "outputs": {name: {type, value}}
    error        null, or {code, message, action}: code is one of ERROR_CODES,
                 action the failing "{actionName}-{actionGroup}" when known
    needsApproval  null, or needs_approval.json's content
    needsUser    null, or needs_user.json's content
    startedBy    who started it: "cli", "controller", or what --started-by says
    runFolder    the run folder's absolute path
    engine       {name, version}

`script-engine` keeps its own exit codes, which the controller reads (0 even
for a script whose root ends FAILURE: the controller reads the root node's
status); exitCode here is `screenplan run`'s.
"""
import datetime
import json
import os

RUN_RESULT_FILENAME = 'run-result.json'
RUN_RESULT_VERSION = 1

PASSED = 'passed'
FAILED = 'failed'
TIMED_OUT = 'timed_out'
CANCELLED = 'cancelled'
NEEDS_APPROVAL = 'needs_approval'
NEEDS_USER = 'needs_user'
ERROR = 'error'

# screenplan run's exit code for each status (error: by error code).
EXIT_CODES = {
    PASSED: 0,
    FAILED: 1,
    ERROR: 1,
    NEEDS_APPROVAL: 3,
    NEEDS_USER: 4,
    TIMED_OUT: 5,
    CANCELLED: 7,
}
INVALID_INVOCATION_EXIT_CODE = 2
DEVICE_UNAVAILABLE_EXIT_CODE = 6

ERROR_CODES = (
    'SCRIPT_FAILED',       # the script ran and its root ended FAILURE
    'TIMEOUT',             # the run reached its end time
    'CANCELLED',           # the controller cancelled it
    'NEEDS_APPROVAL',      # a secret it is not approved to read
    'NEEDS_USER',          # a prompt with nobody to ask
    'DEVICE_UNAVAILABLE',  # a slot unbound, a device unknown or not answering
    'SCRIPT_NOT_FOUND',    # no script folder where the run looked
    'INPUT_INVALID',       # inputs or device bindings that cannot be used
    'PLUGIN_UNAVAILABLE',  # a pluginAction's plugin is not installed, or not allowed, here
    'VERSION_TOO_NEW',     # a script saved in a newer format than this engine runs
    'ENGINE_ERROR',        # anything else that stopped the run
)

# Root node statuses (the 00001-scriptReference-0 action log).
_ROOT_STATUS = {
    'SUCCESS': PASSED,
    'FINISHED': PASSED,
    'RETURN': PASSED,
    'FAILURE': FAILED,
    'FINISHED_FAILURE': FAILED,
    'OUT_OF_ATTEMPTS': FAILED,
    'TIMED_OUT': TIMED_OUT,
    'CANCELLED': CANCELLED,
}
_FAILING_NODE_STATUSES = {'FAILURE', 'FINISHED_FAILURE', 'OUT_OF_ATTEMPTS', 'ERROR', 'TIMED_OUT', 'CANCELLED',
                          'NEEDS_APPROVAL', 'NEEDS_USER'}


def iso_utc(moment):
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')


def engine_version():
    try:
        from importlib.metadata import version
        return version('screenplan')
    except Exception:
        from ScriptEngine import __version__
        return __version__


def failing_action(action_log):
    """The deepest action under action_log that failed, last one first:
    "{actionName}-{actionGroup}", or None."""
    if action_log is None:
        return None
    for child in reversed(getattr(action_log, 'children', None) or []):
        if getattr(child, 'status', None) in _FAILING_NODE_STATUSES:
            return failing_action(child) or child.name
    return None


def classify_exception(error):
    """(error code, message) for an exception that ended a run."""
    from ScriptEngine.common.device_slots import DeviceBindingError
    from ScriptEngine.common.device_errors import DeviceUnavailableError
    from ScriptEngine.common.screenshot_failures import ScreenshotFailureLimitError
    message = str(error) or type(error).__name__
    if isinstance(error, DeviceBindingError):
        return 'INPUT_INVALID', message
    from ScriptEngine.plugins import PluginUnavailableError
    if isinstance(error, PluginUnavailableError):
        return 'PLUGIN_UNAVAILABLE', message
    from ScriptEngine.script_loader import ScriptVersionTooNewError
    if isinstance(error, ScriptVersionTooNewError):
        return 'VERSION_TOO_NEW', message
    if isinstance(error, (DeviceUnavailableError, ScreenshotFailureLimitError)):
        return 'DEVICE_UNAVAILABLE', message
    try:
        from ScriptEngine.managers.simulated_device_manager import SimulatedDeviceError
        if isinstance(error, SimulatedDeviceError):
            return 'DEVICE_UNAVAILABLE', message
    except Exception:
        pass
    return 'ENGINE_ERROR', '{}: {}'.format(type(error).__name__, message)


def build_run_result(run_record, run_folder, outputs):
    """The run-result.json document for a run, from load_and_run's run_record."""
    run_stop = run_record.get('run_stop')
    error = run_record.get('error')
    root_action_log = run_record.get('root_action_log')
    root_status = getattr(root_action_log, 'status', None) if root_action_log is not None else None
    error_doc = None
    needs_approval = needs_user = None
    exit_code = None

    if run_stop is not None:
        stop = run_stop.to_dict()
        if run_stop.status == 'NEEDS_USER':
            status, needs_user = NEEDS_USER, stop
        else:
            status, needs_approval = NEEDS_APPROVAL, stop
        error_doc = {'code': run_stop.status, 'message': str(run_stop), 'action': run_stop.action}
    elif error is not None:
        code, message = classify_exception(error)
        if code == 'ENGINE_ERROR' and not run_record.get('script_loaded') and isinstance(error, (FileNotFoundError, NotADirectoryError)):
            code = 'SCRIPT_NOT_FOUND'
        status = ERROR
        error_doc = {'code': code, 'message': message, 'action': run_record.get('error_action')}
        if code in ('INPUT_INVALID', 'SCRIPT_NOT_FOUND', 'PLUGIN_UNAVAILABLE', 'VERSION_TOO_NEW'):
            exit_code = INVALID_INVOCATION_EXIT_CODE
        elif code == 'DEVICE_UNAVAILABLE':
            exit_code = DEVICE_UNAVAILABLE_EXIT_CODE
    elif run_record.get('input_error') is not None:
        status = ERROR
        error_doc = {'code': 'INPUT_INVALID', 'message': str(run_record['input_error']), 'action': None}
        exit_code = INVALID_INVOCATION_EXIT_CODE
    else:
        # Ran to the end. A run whose root never got a status (a system
        # script that returned at once) passed.
        status = _ROOT_STATUS.get(root_status, PASSED if root_status in (None, 'RUNNING') else FAILED)
        if status == FAILED:
            error_doc = {'code': 'SCRIPT_FAILED', 'message': 'the script ended {}'.format(root_status),
                         'action': failing_action(root_action_log)}
        elif status == TIMED_OUT:
            error_doc = {'code': 'TIMEOUT', 'message': 'the run reached its end time',
                         'action': failing_action(root_action_log)}
        elif status == CANCELLED:
            error_doc = {'code': 'CANCELLED', 'message': 'the run was cancelled', 'action': None}
    if exit_code is None:
        exit_code = EXIT_CODES[status]

    bindings = dict(run_record.get('device_bindings') or {})
    if run_record.get('all_slots_value'):
        bindings['*'] = run_record['all_slots_value']
    return {
        'version': RUN_RESULT_VERSION,
        'status': status,
        'exitCode': exit_code,
        'script': {
            'name': run_record.get('script_name'),
            'id': run_record.get('script_identity'),
            'commit': run_record.get('script_commit'),
            'path': run_record.get('script_path'),
        },
        'runId': None if run_record.get('run_id') is None else str(run_record.get('run_id')),
        'devices': bindings,
        'startedAt': iso_utc(run_record.get('started_at')),
        'endedAt': iso_utc(run_record.get('ended_at') or datetime.datetime.now(datetime.timezone.utc)),
        'outputs': outputs,
        'error': error_doc,
        'needsApproval': needs_approval,
        'needsUser': needs_user,
        'startedBy': run_record.get('started_by'),
        'runFolder': os.path.abspath(run_folder) if run_folder else None,
        'engine': {'name': 'screenplan', 'version': engine_version()},
    }


def write_run_result(path, document):
    temporary_path = path + '.tmp'
    with open(temporary_path, 'w', encoding='utf-8') as result_file:
        json.dump(document, result_file, indent=2)
    os.replace(temporary_path, path)
    return document


def read_script_identity(script_dir):
    """id.txt in a script folder, or None."""
    if not script_dir:
        return None
    try:
        with open(os.path.join(script_dir, 'id.txt'), encoding='utf-8-sig') as id_file:
            return id_file.read().strip() or None
    except OSError:
        return None

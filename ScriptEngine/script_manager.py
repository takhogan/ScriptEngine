# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import sys

# `script_manager secrets ...`: the controller's local secrets (E2) go through
# this program, the one that reads them in a run, so macOS sees one program
# create and read every item and never asks. Dispatched before the engine's
# imports, which are slow and read --data-root from sys.argv.
if __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == 'secrets':
    from ScriptEngine.cli import main as _cli_main
    sys.exit(_cli_main(sys.argv[1:]))


import time
import functools

start_time = time.time()

from dateutil import tz
# print(f"builtin initialization completed at {time.time() - start_time:.2f} seconds", flush=True)

from ScriptEngine.custom_thread_pool import CustomThreadPool
from ScriptEngine.custom_process_pool import CustomProcessPool
# print(f"non builtin initialization 1 completed at {time.time() - start_time:.2f} seconds", flush=True)

from ScriptEngine.common.constants.script_engine_constants import *
from ScriptEngine.common.script_engine_utils import datetime_to_local_str, imageFileExtensions, StateEvaluator, is_script_cancelled
# print(f"non builtin initialization 2 completed at {time.time() - start_time:.2f} seconds", flush=True)

from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.system_script_handler import SystemScriptHandler
# print(f"non builtin initialization 3 completed at {time.time() - start_time:.2f} seconds", flush=True)

from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.common.logging.script_run_summary import log_run_summary
from ScriptEngine.common.host_statistics import describe_host_capabilities
script_logger = ScriptLogger()

# DEVICES_CONFIG_PATH comes from script_engine_constants (data root).
# print(f"script logger initialization completed at {time.time() - start_time:.2f} seconds", flush=True)





def _devices_config():
    """host_devices_config.json, or {} when it cannot be read."""
    try:
        with open(DEVICES_CONFIG_PATH, 'r') as devices_config_file:
            return json.load(devices_config_file)
    except (OSError, ValueError):
        return {}


def sim_device_params(value, script_name, run_folder):
    """The params of a bare --device sim: value (UI_MAPPER.md §4).

    A host_devices_config.json entry of that id (sim:{workspace}/{appKey}) is
    used as it is; any other sim: value names the sim pack folder, with options
    after '?': sim:/path/to/pack?seed=3&start=HOST/run-folder.
    """
    config = _devices_config()
    if value in config:
        params = dict(config[value])
        params.setdefault('deviceId', value)
    else:
        from urllib.parse import parse_qsl
        pack_path, _, query = value[len('sim:'):].partition('?')
        params = dict(parse_qsl(query))
        params.update({'deviceId': 'sim:' + pack_path, 'path': pack_path})
    params['script-engine-device-type'] = 'sim'
    params.setdefault('script', script_name)
    params['log_folder'] = run_folder
    return params


def hot_swap(current_action_group, current_script, include_scripts, recovery_script=None):
    if recovery_script is not None:
        pass
    pass

def str_timeout_to_datetime_timeout(timeout, src=None):
    import datetime
    if not isinstance(timeout, str):
        return timeout
    if src == 'deployment_server':
        timeout = datetime.datetime.strptime(timeout, "%Y-%m-%d %H:%M:%S")
        timeout = timeout.replace(tzinfo=tz.tzutc())
    else:
        dt, _, us = timeout.partition(".")
        utc_tz = tz.gettz('UTC')
        timeout = datetime.datetime.strptime(timeout[:-1], "%Y-%m-%dT%H:%M:%S")
        timeout = timeout.replace(tzinfo=tz.tzutc())

    return timeout


def parse_constants(raw_constants):
    """Split each --constants argument into [name, value, False].

    An argument is name:value, where value is a Python expression (the
    controller and ScriptScheduler pass repr()s), so a value can hold colons
    of its own (C:\\, https://) and meaningful whitespace: split on the first
    colon only and strip only the name. Returns (constants, rejected), where
    rejected are the arguments with no colon or no name, for the caller to log.
    """
    constants = []
    rejected = []
    for const in raw_constants or []:
        name, colon, value = const.partition(':')
        name = name.strip()
        if not colon or not name:
            rejected.append(const)
            continue
        constants.append([name, value, False])
    return constants, rejected


class InputsFileError(ValueError):
    """--inputs-file names a file that is not a UTF-8 JSON object."""


def load_inputs_file(path):
    """Reads --inputs-file: a UTF-8 JSON object of {input name: value}.

    The values are literals (an agent tool call's inputs): they are assigned to
    the run's inputs as they are and never evaluated, so nothing in them can run
    as Python. Raises InputsFileError for a file that cannot be read or is not
    a JSON object.
    """
    import json
    try:
        # utf-8-sig: a byte order mark, as some Windows editors write, is not text.
        with open(path, 'r', encoding='utf-8-sig') as inputs_file:
            inputs = json.load(inputs_file)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise InputsFileError('--inputs-file {}: cannot read it as UTF-8 JSON: {}'.format(path, e)) from None
    if not isinstance(inputs, dict):
        raise InputsFileError('--inputs-file {}: must hold a JSON object of input names to values, not {}'.format(
            path, type(inputs).__name__))
    return {name.strip(): value for name, value in inputs.items()}


def merge_literal_inputs(constants, literal_inputs):
    """The top-level run's input rows: one per --inputs-file value, then the
    --constants not named in the file (the file wins).

    A file value's row is [name, '', True]: like a caller's value for a default
    input, parse_inputs takes it from the input state as it is, without eval.
    The values themselves go in the input state (see load_and_run).
    """
    literal_inputs = literal_inputs or {}
    rows = [[name, '', True] for name in literal_inputs]
    rows += [constant for constant in (constants or []) if constant[0] not in literal_inputs]
    return rows


def write_root_outputs(run_folder, run_record):
    """{run folder}/outputs.json: the outputs of the script that was run, the
    names its outputs.json defines with the values the top-level executor's
    state holds for them when the run ends, however it ends. Names with no value
    are left out; a run that never loaded its script has none."""
    import os
    from ScriptEngine.common.run_outputs import OUTPUTS_JSON_FILENAME, outputs_from_state, write_outputs_json
    main_script = run_record.get('main_script')
    state = main_script.state if main_script is not None else {}
    outputs = outputs_from_state(run_record.get('output_names') or [], state)
    try:
        write_outputs_json(os.path.join(run_folder, OUTPUTS_JSON_FILENAME), outputs)
    except Exception as e:
        script_logger.log('SCRIPT MANAGER: could not write the run\'s outputs.json', e, level='error')


def format_env_outputs(env_dict):
    """
    Format environment variables in a cross-platform manner.
    Returns a string that can be used with:
    - Mac/Linux: source <(python3 script.py --write-env)
    - Windows: python script.py --write-env | Invoke-Expression
    """
    import os
    import platform
    import shlex
    
    lines = []
    system = platform.system().lower()
    
    for key, value in env_dict.items():
        # Convert value to string and escape special characters
        value_str = str(value)
        
        if system == 'windows':
            # PowerShell format: Set-Item -Path Env:VAR -Value "value"
            # Escape quotes and backticks for PowerShell
            escaped_value = value_str.replace('"', '`"').replace('$', '`$').replace('`', '``')
            lines.append(f'Set-Item -Path Env:{key} -Value "{escaped_value}"')
        else:
            # Unix/Mac format: export VAR="value"
            # Use shlex.quote for proper shell escaping
            escaped_value = shlex.quote(value_str)
            lines.append(f'export {key}={escaped_value}')
    
    return '\n'.join(lines)

async def close_threads_and_processes(io_executor, process_executor, timeout=30):
    import asyncio
    await asyncio.gather(io_executor.soft_shutdown(script_logger, timeout), process_executor.soft_shutdown(script_logger, timeout))

# The last run's run-result.json document, for a caller in this process
# (`screenplan run`, ScriptEngine/cli.py).
LAST_RUN_RESULT = None


def write_run_result_file(run_folder, run_record):
    """{run folder}/run-result.json (common/run_result.py), beside outputs.json."""
    global LAST_RUN_RESULT
    import os
    from ScriptEngine.common.run_outputs import outputs_document, outputs_from_state
    from ScriptEngine.common.run_result import RUN_RESULT_FILENAME, build_run_result, write_run_result
    try:
        main_script = run_record.get('main_script')
        state = main_script.state if main_script is not None else {}
        outputs = outputs_document(outputs_from_state(run_record.get('output_names') or [], state))['outputs']
        document = build_run_result(run_record, run_folder, outputs)
        LAST_RUN_RESULT = document
        write_run_result(os.path.join(run_folder, RUN_RESULT_FILENAME), document)
    except Exception as e:
        script_logger.log('SCRIPT MANAGER: could not write the run\'s run-result.json', e, level='error')


def load_and_run(script_name, script_id, timeout, constants=None, start_time=None, start_time_str : str=None, device_details=None, system_script=False, screen_plan_server_attached=False, read_env=False, write_env=False, workspace="Default", restart_device_on_crash=False, literal_inputs=None, approved_secrets=None, started_by=None):
    """Runs the script. literal_inputs are --inputs-file's values; approved_secrets
    is --approved-secrets (None: no secret gate). However the run ends, the run
    folder gets an outputs.json (write_root_outputs) and a run-result.json
    (write_run_result_file)."""
    import datetime
    import os
    from ScriptEngine.common import secret_gate, secret_errors
    run_folder = script_logger.get_log_folder()
    secret_gate.configure(approved_secrets)
    secret_errors.reset()
    run_record = {
        'script_name': script_name,
        'run_id': script_id,
        'started_at': start_time if start_time is not None else datetime.datetime.now(datetime.timezone.utc),
        'started_by': started_by or ('controller' if screen_plan_server_attached else 'cli'),
        'script_commit': os.environ.get('SCREENPLAN_SCRIPT_COMMIT') or None,
        'script_path': os.environ.get('SCREENPLAN_SCRIPT_FOLDER') or None,
    }
    try:
        _load_and_run(
            script_name, script_id, timeout, constants=constants, start_time=start_time,
            start_time_str=start_time_str, device_details=device_details, system_script=system_script,
            screen_plan_server_attached=screen_plan_server_attached, read_env=read_env, write_env=write_env,
            workspace=workspace, restart_device_on_crash=restart_device_on_crash,
            literal_inputs=literal_inputs, run_record=run_record
        )
    except SystemExit:
        raise
    except BaseException as e:
        # Raised before the run's own handler (a script that would not load,
        # device bindings that do not parse): the run never started.
        if run_record.get('error') is None:
            run_record['error'] = e
        raise
    finally:
        run_record['ended_at'] = datetime.datetime.now(datetime.timezone.utc)
        write_root_outputs(run_folder, run_record)
        write_run_result_file(run_folder, run_record)
        secret_errors.write(run_folder)


def check_run_bindings(device_controller, script_object, system_script, workspace):
    """The run-start check (device slots): every slot the top script and its statically named
    children list, other than device0 and desktop0, must be bound. Raises one error listing
    each missing slot and its description; a kind mismatch is only a warning in stage 1."""
    from ScriptEngine.common.device_slots import static_required_slots
    from ScriptEngine.script_loader import parse_script
    include_scripts = script_object.get('include') or {}

    def load(name):
        if name in include_scripts:
            return include_scripts[name]
        try:
            child = parse_script(name, system_script, workspace)
        except Exception as load_error:
            script_logger.log('SCRIPT MANAGER: device check could not load', name, load_error, level='debug')
            return None
        include_scripts[name] = child
        return child

    required, adb_slots = static_required_slots(script_object, load)
    errors, warnings = device_controller.check_bindings(required, adb_slots)
    for warning in warnings:
        script_logger.log(warning, level='error')
    if errors:
        from ScriptEngine.common.device_errors import DeviceUnavailableError
        raise DeviceUnavailableError('\n'.join(errors))


def end_run_for_stop(stop, run_folder, root_action_log):
    """The run reached a step it cannot take without someone (run_stops.py): a
    secret it is not approved to read (NEEDS_APPROVAL), or a prompt with nobody
    to ask (NEEDS_USER). Says so where the controller looks: the stop's file
    (needs_approval.json, needs_user.json), and its status as the root action
    log's, written before this returns. No errors.txt and nothing on stderr,
    either of which would make the run an ERROR."""
    import json
    import os
    script_logger.log(
        'SCRIPT MANAGER: run stopped ({}): {} in {} ({})'.format(stop.status, stop, stop.script, stop.action),
        level='error'
    )
    with open(os.path.join(run_folder, stop.filename), 'w', encoding='utf-8') as stop_file:
        json.dump(stop.to_dict(), stop_file)
    if root_action_log is not None:
        root_action_log.add_supporting_file_reference('text', stop.filename, log_header=False, force=True)
        secret = getattr(stop, 'secret', None)
        root_action_log.set_summary('{}: secret {}'.format(stop.summary, secret) if secret else stop.summary)
        root_action_log.set_status(stop.status)
        root_action_log.flush_now()


# The name it had while approval was the only stop.
end_run_for_approval = end_run_for_stop


def _load_and_run(script_name, script_id, timeout, constants=None, start_time=None, start_time_str : str=None, device_details=None, system_script=False, screen_plan_server_attached=False, read_env=False, write_env=False, workspace="Default", restart_device_on_crash=False, literal_inputs=None, run_record=None):
    import os
    import json
    import datetime
    import traceback
    import sys
    import asyncio
    script_logger.log('SCRIPT_MANAGER: ', ' script trigger time: ',
          datetime_to_local_str(str_timeout_to_datetime_timeout(start_time_str, src='deployment_server')),
          'actual script start time: ', datetime.datetime.now(), ' scheduled end time: ',
          datetime_to_local_str(timeout), level='info')
    import numpy as np
    np.set_printoptions(threshold=3, edgeitems=0, linewidth=80, precision=2, suppress=True)
    script_logger.log('constants : ', constants, level='info')
    if literal_inputs:
        # The values go to inputs.txt; a value can be 100 KB of file content.
        script_logger.log('inputs from --inputs-file : ', sorted(literal_inputs), level='info')
    from ScriptEngine.common.run_stops import RunStopRequired
    run_folder = script_logger.get_log_folder()
    run_record = {} if run_record is None else run_record
    # Runs off the main thread; ScriptExecutor.check_if_done raises between
    # actions once it finds 2 GB or less free, which lands in the except below.
    from ScriptEngine.common import disk_space_monitor
    disk_space_stop = disk_space_monitor.start(script_logger.get_log_folder())
    from ScriptEngine.script_loader import parse_script
    script_object = parse_script(script_name, system_script, workspace)
    run_record['script_loaded'] = True
    from ScriptEngine.common.run_result import read_script_identity
    run_record['script_identity'] = read_script_identity(script_object['props'].get('dir_path'))
    from ScriptEngine.common.run_outputs import script_output_names
    run_record['output_names'] = script_output_names(script_object)
    # Device slots: the --device values are a binding list, slot=device. The
    # bare values are the whole-run devices: file:<png>, a still image for
    # every slot, and sim:<pack>, a simulated device for every slot (alone);
    # any other bare value is an error naming the slot to write. The
    # run-start check below needs every slot the scripts list, except device0
    # and desktop0.
    from ScriptEngine.common.device_slots import parse_device_bindings
    device_bindings, all_slots_value = parse_device_bindings(device_details)
    device_params = {}
    device_selection = None if not device_bindings and all_slots_value is None else (
        ', '.join('{}={}'.format(slot, value) for slot, value in sorted(device_bindings.items()))
        or all_slots_value
    )
    script_logger.log('SCRIPT MANAGER: device bindings', device_bindings,
                      'every slot: ' + all_slots_value if all_slots_value else '', level='info')
    run_record['device_bindings'] = dict(device_bindings)
    run_record['all_slots_value'] = all_slots_value
    # A device whose driver is an extra that is not installed (ios:, pikvm:)
    # fails here, before any action runs.
    from ScriptEngine.common.device_errors import require_device_extra
    for bound_device in device_bindings.values():
        require_device_extra(bound_device)
    try:
        with open(os.path.join(run_folder, 'device_bindings.json'), 'w', encoding='utf-8') as bindings_file:
            json.dump({'bindings': device_bindings, 'allSlots': all_slots_value}, bindings_file)
    except Exception as write_error:
        script_logger.log('SCRIPT MANAGER: could not write device_bindings.json', write_error, level='error')
    if all_slots_value is not None and all_slots_value.startswith('sim:'):
        # The sim backs every slot, the host included (DeviceController.resolve).
        device_params = sim_device_params(all_slots_value, script_name, run_folder)
        script_logger.log('SCRIPT MANAGER: simulated device', device_params, level='info')
        from ScriptEngine.managers.simulated_device_manager import seed_engine
        seed_engine(device_params.get('seed', 0))
    errored = False
    run_stop = None
    root_action_log = None
    from ScriptEngine.device_controller import DeviceController
    from ScriptEngine.script_executor import ScriptExecutor
    from ScriptEngine.engine_manager import EngineManager
    from ScriptEngine.script_action_executor import ScriptActionExecutor
    from ScriptEngine.parallelized_script_executor import ParallelizedScriptExecutor
    from ScriptEngine.managers.device_secrets_manager import DeviceSecretsManager
    with CustomThreadPool(max_workers=50) as io_executor, CustomProcessPool(max_workers=os.cpu_count()) as process_executor:
        # Samples the write queues while the run happens; see backpressure_monitor
        # for why the after-the-fact async_elapsed gap is not enough.
        from ScriptEngine.common.logging import backpressure_monitor
        backpressure_stop = backpressure_monitor.start(io_executor, process_executor)
        secrets_manager = DeviceSecretsManager()
        # The selection goes along with the resolved params: when it names a device
        # host_devices_config.json does not hold, device_params is left empty above and
        # only the original selection can say why.
        # The script's end time doubles as the deadline for restart_device_on_crash:
        # past it there is no run left to recover the device for.
        # Cancelling the run likewise leaves nothing to recover it for.
        device_controller = DeviceController(
            script_object['props'], device_params, io_executor, secrets_manager, device_selection,
            restart_device_on_crash=restart_device_on_crash, restart_deadline=timeout,
            cancel_check=functools.partial(is_script_cancelled, script_id) if screen_plan_server_attached else None,
            bindings=device_bindings, all_slots_value=all_slots_value
        )
        # Each action log records the slot its target resolved to and the device there.
        from ScriptEngine.common.logging.script_action_log import ScriptActionLog
        ScriptActionLog.device_describer = device_controller.describe_target
        engine_manager = EngineManager(script_id, script_logger.get_log_folder())
        script_action_executor = ScriptActionExecutor(device_controller, io_executor, script_object['props'], screen_plan_server_attached)
        # TODO: might need fixing
        # logger = multiprocessing.log_to_stderr()
        # logger.setLevel(multiprocessing.SUBDEBUG)

        base_script_object = script_object.copy()
        base_script_object['inputs'] = merge_literal_inputs(constants, literal_inputs)
        base_include_scripts = script_object['include']

        # action logger for the script running the scriptReference
        script_logger.configure_action_logger(script_object['props']['scriptReference'], 1, None)
        main_script = ScriptExecutor(
            base_script_object,
            base_include_scripts,
            timeout,
            script_name,
            start_time_str,
            script_id,
            device_controller,
            engine_manager,
            io_executor,
            script_action_executor,
            process_executor,
            script_start_time=start_time,
            screen_plan_server_attached=screen_plan_server_attached,
            workspace=workspace,
            system_script=system_script
        )
        run_record['main_script'] = main_script

        try:
            # Prepare input state - include environment variables if read-env is enabled
            input_state = {}
            if read_env:
                import os
                input_state.update(os.environ)
            # Literal values, never evaluated; they win over --constants and
            # the environment (merge_literal_inputs).
            input_state.update(literal_inputs or {})

            if not system_script:
                check_run_bindings(device_controller, script_object, system_script, workspace)
            main_script.parse_inputs(input_state)
            # action logger for the scriptReference
            main_script.context["script_counter"] += 1
            script_logger.configure_action_logger(
                script_object['props']['scriptReference'],
                main_script.context["script_counter"],
                script_logger.get_action_log()
            )
            # The run's root node, 00001-scriptReference-0: the controller takes
            # the run's status from it.
            root_action_log = script_logger.get_action_log()
            run_record['root_action_log'] = root_action_log
            # force keeps the global run log as a supporting file even at error
            # level, where supporting artifacts are otherwise dropped.
            script_logger.get_action_log().add_supporting_file_reference('text', 'global-stdout.txt', log_header=False, force=True)
            if system_script:
                handle_result = SystemScriptHandler.handle_system_script(device_controller, script_name, {})
                if handle_result == "return":
                    script_logger.get_action_log().set_status(ScriptExecutionState.SUCCESS.name)
                else:
                    main_script.handle_action(
                        script_object['props']['scriptReference']
                    )
            else:
                main_script.handle_action(
                    script_object['props']['scriptReference']
                )
        except RunStopRequired as stop:
            asyncio.run(close_threads_and_processes(io_executor, process_executor))
            end_run_for_stop(stop, run_folder, root_action_log)
            run_stop = stop
            run_record['run_stop'] = stop
        except:
            run_record['error'] = sys.exc_info()[1]
            try:
                current_action_log = script_logger.get_action_log()
                run_record['error_action'] = current_action_log.name if current_action_log is not root_action_log else None
            except Exception:
                pass
            script_logger.log('Script Execution interrupted by exception', level='error')
            asyncio.run(close_threads_and_processes(io_executor, process_executor))

            traceback.print_exc()
            # force keeps the error log as a supporting file even at error level,
            # where supporting artifacts are otherwise dropped.
            script_logger.get_action_log().add_supporting_file('text', 'errors.txt', traceback.format_exc(), log_header=False, force=True)
            errored = True
        else:
            script_logger.log('Script Execution completed', level='error')
            asyncio.run(close_threads_and_processes(io_executor, process_executor))
            # force keeps the completion log as a supporting file even at error
            # level, where supporting artifacts are otherwise dropped.
            script_logger.get_action_log().add_supporting_file('text', 'completed.txt', 'Script Execution completed', log_header=False, force=True)
            
            if write_env:
                output_state = {}
                outputs_log_file_path = script_logger.get_log_folder() + 'outputs.txt'
                main_script.parse_outputs(output_state, outputs_log_file_path)
                env_output = format_env_outputs(output_state)
                print(env_output, flush=True)
                sys.exit(0)
    
    try:
        backpressure_stop.set()
    except Exception:
        pass
    disk_space_stop.set()
    log_run_summary(locals().get('process_executor'))
    script_logger.log('Script Manager process completed', level='error')
    if run_stop is not None:
        sys.exit(run_stop.exit_code)
    if errored:
        sys.exit(1)
    # script_logger.log('completed script ', script_name, datetime.datetime.now())
    # update_running_scripts_file(script_name, 'pop')


# print(f"Final Method initialization took {time.time() - start_time:.2f} seconds", flush=True)

def redirect_stdout_to_stderr():
    """Points file descriptor 1 (and sys.stdout) at stderr; answers a file on
    the original stdout, for print_run_result."""
    import os
    import sys
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    return os.fdopen(saved, 'w', encoding='utf-8')


def print_run_result(json_stdout):
    """With --json: the run's run-result.json, on the original stdout."""
    import json
    import sys
    if json_stdout is None:
        return
    try:
        sys.stdout.flush()
    except Exception:
        pass
    json.dump(LAST_RUN_RESULT, json_stdout, indent=2)
    json_stdout.write('\n')
    json_stdout.flush()


def main():
    json_stdout = None
    import multiprocessing
    import os
    import sys
    import datetime
    import traceback
    multiprocessing.freeze_support()
    # force: Python 3.14's freeze_support has already set the default one.
    multiprocessing.set_start_method('spawn', force=True)
    try:
        import argparse
        parser = argparse.ArgumentParser(description='Script Manager CLI')
        
        # Required arguments
        parser.add_argument('--script-name', '-s', required=True, help='Name of the script to run')
        
        # Optional arguments
        parser.add_argument('--start-time', '-st', help='Script start time (format: YYYY-MM-DD HH:MM:SS)')
        parser.add_argument('--end-time', '-et', help='Script end time (format: YYYY-MM-DD HH:MM:SS)')
        parser.add_argument('--log-level', '-l', default='info', choices=['debug', 'info', 'error'],
                            help='Logging level: debug = all logs + all files (pre/post/supporting); '
                                 'info = info/error logs + post files only (enough to render the log video); '
                                 'error = high-level logs only, no files, no video')
        parser.add_argument('--script-id', '-id', help='Script ID (UUID)')
        parser.add_argument('--device', '-d', action='append',
                            help='A device binding, slot=device (phone0=avd:Pixel_7, desktop0=pikvm:office-pc, '
                                 'desktop0=host, phone0=file:<png>), repeatable, or a comma-separated list. Every '
                                 'device names its slot; the bare values are file:<png>, a still image for every slot, '
                                 'and sim:<pack folder>?seed=N&start=HOST/folder (or a sim: id in '
                                 'host_devices_config.json), a simulated device for every slot, given alone.')
        parser.add_argument('--system-script', '-sys', action='store_true', help='Whether this is a system script')
        parser.add_argument('--workspace', '-w', default='Default', help='Workspace name (defaults to "Default"). Only used for library scripts.')
        parser.add_argument('--screen-plan-server-attached', '-spsa', action='store_true', help='Whether a screenplan client server is attached')
        parser.add_argument('--constants', '-c', nargs='*', help='Constants in format key:value')
        parser.add_argument('--inputs-file',
                            help='A UTF-8 JSON object of {input name: value}: literal values for the run\'s inputs, '
                                 'assigned as they are, never evaluated. A name also given in --constants takes '
                                 'the value from this file.')
        parser.add_argument('--approved-secrets', nargs='*', metavar='NAME',
                            help='Turns on the secret gate: a getSecret for a secret not named here reads nothing '
                                 'and stops the run with status NEEDS_APPROVAL (needs_approval.json, exit code 3). '
                                 'Given with no names, no secret may be read. Absent, every secret is read as before.')
        parser.add_argument('--read-env', action='store_true', help='Read environment variables and pass them to parse_inputs')
        parser.add_argument('--restart-device-on-crash', '-rdc', action='store_true',
                            help='When reconnecting to the device fails, stop the device, wait a few seconds, '
                                 'start it again and retry the connection. Keeps retrying until the script end time.')
        # parser.add_argument('--write-env', action='store_true', help='Output script outputs as environment variable exports (cross-platform)')
        parser.add_argument('--log-stdout', action=argparse.BooleanOptionalAction, default=True,
                            help='Log to stdout as well as to the run folder (default: on; --no-log-stdout turns it off).')
        parser.add_argument('--json', action='store_true',
                            help='Print the run\'s run-result.json to stdout when it ends, and nothing else: '
                                 'every log line and anything else the run prints goes to stderr instead.')
        parser.add_argument('--started-by',
                            help='Who started the run, recorded as run-result.json\'s startedBy '
                                 '(default: controller with --screen-plan-server-attached, else cli).')
        parser.add_argument('--high-compatibility', action=argparse.BooleanOptionalAction, default=None,
                            help='On a screen whose size differs from the one a template was cut on, search other '
                                 'template sizes and learn per device which work (on by default; '
                                 'docs/multiscale-template-matching.md). --no-high-compatibility keeps the old '
                                 'matching: the stored size, then the capture stretched to the template\'s screen.')
        # Declared so --data-root is a documented argument and this strict
        # parser does not reject it. Its value is read straight from sys.argv by
        # script_engine_constants at import time, because the path constants
        # there are resolved long before this parser runs.
        parser.add_argument('--data-root',
                            help="Root of the controller's data folder (tmp/, logs/, certs/, scripts/). "
                                 'Defaults to $SCREENPLAN_DATA_ROOT, then the per-user app data folder.')

        args = parser.parse_args()
        if args.json:
            # Only the result goes to stdout: file descriptor 1 becomes stderr
            # for this process and the ones it starts, and the result is
            # written to the real stdout at the end (print_run_result).
            json_stdout = redirect_stdout_to_stderr()
        # Before any detect, and in the environment, so the detect pool's workers see it too.
        from ScriptEngine.helpers.image_matcher import ImageMatcher
        ImageMatcher.set_high_compatibility(args.high_compatibility)

        script_name = args.script_name
        
        if args.start_time:
            start_time_str = args.start_time
            start_time = str_timeout_to_datetime_timeout(start_time_str, src='deployment_server')
        else:
            start_time = datetime.datetime.now(datetime.timezone.utc)
            start_time_str = start_time.strftime('%Y-%m-%d %H:%M:%S')
        
        end_time = str_timeout_to_datetime_timeout(args.end_time, src='deployment_server') if args.end_time else None
        log_level = args.log_level
        import uuid
        script_id = args.script_id if args.script_id else uuid.uuid4()
        # Every --device value, in order (parse_device_bindings reads them).
        device_details = [value for value in (args.device or []) if value not in ('', 'null')] or None
        system_script = args.system_script
        
        constants, rejected_constants = parse_constants(args.constants)
        
        log_folder = LOGS_FOLDER + '/' + str(0).zfill(5) + '-' +\
                    script_name + '-' + datetime_to_local_str(start_time, delim='-') + '/'
        os.makedirs(log_folder, exist_ok=True)
    except Exception as e:
        print(f"Error in initial setup: {e}", file=sys.stderr)
        traceback.print_exc()

    script_logger.set_log_file_path(log_folder + 'global-stdout.txt')
    script_logger.set_log_folder(log_folder)
    script_logger.set_log_header('SCRIPT MANAGER')
    script_logger.set_log_path_prefix(script_logger.get_log_folder() + script_logger.get_log_header() + '-')

    script_logger.set_log_level(log_level)
    script_logger.set_log_to_stdout(args.log_stdout)
    script_logger.log(f'SCRIPT MANAGER: Process ID: {os.getpid()}', level='info')
    script_logger.log('SCRIPT MANAGER: host capabilities', describe_host_capabilities(), level='info')
    script_logger.log('SCRIPT MANAGER: parsed args ', sys.argv, level='debug')
    for rejected in rejected_constants:
        script_logger.log('SCRIPT MANAGER: ignoring constant with no name:value form', repr(rejected), level='error')
    script_logger.log('SCRIPT MANAGER: log_folder', log_folder, start_time, level='info')

    literal_inputs = None
    if args.inputs_file is not None:
        try:
            literal_inputs = load_inputs_file(args.inputs_file)
        except InputsFileError as e:
            script_logger.log('SCRIPT MANAGER: ' + str(e), level='error')
            print(str(e), file=sys.stderr, flush=True)
            write_root_outputs(log_folder, {})
            write_run_result_file(log_folder, {
                'script_name': script_name, 'run_id': script_id, 'started_at': start_time,
                'started_by': args.started_by or ('controller' if args.screen_plan_server_attached else 'cli'),
                'input_error': e,
                'script_commit': os.environ.get('SCREENPLAN_SCRIPT_COMMIT') or None,
                'script_path': os.environ.get('SCREENPLAN_SCRIPT_FOLDER') or None,
            })
            print_run_result(json_stdout)
            sys.exit(1)

    script_logger.log('SCRIPT MANAGER: loading script {} and running with log level {}'.format(
        script_name, script_logger.get_log_level()), level='error'
    )
    script_timeout = (start_time + datetime.timedelta(minutes=30)).astimezone(tz=tz.tzutc()) if end_time is None else end_time

    StateEvaluator.configure_script_context(
        script_name=script_name,
        script_id=str(script_id),
        timeout=script_timeout,
        script_start_time=start_time,
        # Expressions read it as script.device_details: one string, as before slots.
        device_details=','.join(device_details) if device_details else None,
    )

    try:
        _run_from_main(args, script_name, script_id, script_timeout, start_time, start_time_str, constants,
                       device_details, system_script, literal_inputs)
    finally:
        print_run_result(json_stdout)


def _run_from_main(args, script_name, script_id, script_timeout, start_time, start_time_str, constants,
                   device_details, system_script, literal_inputs):
    load_and_run(
        script_name,
        script_id,
        timeout=script_timeout,
        start_time=start_time,
        start_time_str=start_time_str,
        constants=constants,
        device_details=device_details,
        system_script=system_script,
        screen_plan_server_attached=args.screen_plan_server_attached,
        read_env=args.read_env,
        workspace=args.workspace,
        restart_device_on_crash=args.restart_device_on_crash,
        literal_inputs=literal_inputs,
        approved_secrets=args.approved_secrets,
        started_by=args.started_by,
        # write_env=args.write_env
    )

if __name__ == '__main__':
    main()

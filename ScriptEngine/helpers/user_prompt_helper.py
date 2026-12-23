# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import datetime
import sys
import time

from dateutil import tz

from ScriptEngine.common.logging.script_logger import ScriptLogger
from ScriptEngine.clients.screenplan_api import ScreenPlanAPIRequest
from ScriptEngine.common.enums import ScriptExecutionState
from ScriptEngine.common.script_engine_utils import state_eval, is_script_cancelled
script_logger = ScriptLogger()

DEFAULT_TIMEOUT_SECONDS = 600
# Each poll asks the controller to hold the request this long for an answer.
# Between polls the helper checks for a cancelled run and the deadlines, so
# this bounds how late it notices either.
POLL_WAIT_MS = 5000
# A poll the controller did not answer (it is restarting, say) is retried
# after this long.
POLL_RETRY_SECONDS = 2

# How a default value that is a string answers a Yes/No or OK/Cancel prompt
# (True and False answer it as themselves).
AFFIRMATIVE_DEFAULTS = {'yes', 'y', 'ok', 'true', '1'}
NEGATIVE_DEFAULTS = {'no', 'n', 'cancel', 'false', '0'}


class UserPromptHelper:
    """Runs a userPromptAction: hands the question to the controller, which
    shows it to the user (promptMethod 'web': a popup on screenplan.io), and
    waits for the answer.

    The controller keeps the prompt (POST /api/user-prompts) and answers each
    poll (GET /api/user-prompts/{id}) when the prompt is answered, or after
    POLL_WAIT_MS with it still pending. Polls double as the engine's
    heartbeat: the controller drops a prompt nobody has polled for a while,
    so a run that was killed does not leave a popup behind.

    Returns (status, state). Yes/OK and a submitted text are SUCCESS; No,
    Cancel, no answer by the timeout (with no default value) and a cancelled
    run are FAILURE.
    """

    def __init__(self, api_client=None, clock=time.monotonic, sleep=time.sleep):
        if api_client is None:
            from ScriptEngine.clients.screenplan_api import ScreenPlanAPI
            api_client = ScreenPlanAPI()
        self.api_client = api_client
        self.clock = clock
        self.sleep = sleep

    def handle_action(self, action, state, script_name):
        action_data = action['actionData']
        prompt_method = action_data.get('promptMethod') or 'web'
        prompt_type = action_data.get('promptType') or 'text'
        output_var_name = (action_data.get('outputVarName') or '').strip()
        # The default is a Python expression too; empty or None is no default.
        default_expression = (action_data.get('defaultValue') or '').strip()
        default_value = state_eval(default_expression, {}, state) if default_expression else None
        message_expression = (action_data.get('promptMessage') or '').strip()
        message = str(state_eval(message_expression, {}, state)) if message_expression else ''
        timeout_seconds = self._timeout_seconds(action_data, state)
        script_context = state.get('SCRIPT_CONTEXT', {})
        script_id = script_context.get('script_id')
        run_timeout = script_context.get('timeout')

        log_lines = [
            'prompt method: {}'.format(prompt_method),
            'prompt type: {}'.format(prompt_type),
            'message: {}'.format(message),
        ]
        log_lines.append('timeout: {}s'.format(timeout_seconds))

        if prompt_method != 'web':
            return self._finish(state, output_var_name, None, ScriptExecutionState.FAILURE, log_lines,
                                'unknown prompt method {}'.format(prompt_method))

        prompt_payload = {
            'promptMethod': prompt_method,
            'promptType': prompt_type,
            'message': message,
            'defaultValue': '' if default_value is None else str(default_value),
            'timeoutSeconds': timeout_seconds,
            'scriptName': script_name,
            'baseScriptName': script_context.get('base_script_name'),
            'scriptId': script_id,
            'actionGroup': action.get('actionGroup'),
        }
        prompt = self._create_prompt(prompt_payload)
        if prompt is None:
            return self._finish(state, output_var_name, None, ScriptExecutionState.FAILURE, log_lines,
                                'the controller did not take the prompt')
        script_logger.log('user prompt {} waiting for an answer: {}'.format(prompt['id'], message))

        deadline = self.clock() + timeout_seconds
        while True:
            if script_id is not None and is_script_cancelled(script_id):
                self._cancel_prompt(prompt['id'])
                return self._finish(state, output_var_name, None, ScriptExecutionState.FAILURE, log_lines,
                                    'run cancelled before an answer')
            if run_timeout is not None and datetime.datetime.now().astimezone(tz=tz.tzutc()) > run_timeout:
                self._cancel_prompt(prompt['id'])
                return self._answer_with_default(state, output_var_name, prompt_type, default_value, log_lines,
                                                 'no answer before the run timed out')
            remaining = deadline - self.clock()
            if remaining <= 0:
                self._cancel_prompt(prompt['id'])
                return self._answer_with_default(state, output_var_name, prompt_type, default_value, log_lines,
                                                 'no answer in {}s'.format(timeout_seconds))

            wait_ms = int(min(POLL_WAIT_MS, remaining * 1000))
            response = self.api_client.send_request(ScreenPlanAPIRequest(
                method='GET',
                path='user-prompts/{}?waitMs={}'.format(prompt['id'], wait_ms),
                payload={}
            ))
            if response is None:
                self.sleep(POLL_RETRY_SECONDS)
                continue
            polled = response.get('prompt')
            if polled is None:
                # The controller restarted and lost it: ask again, keeping
                # this action's deadline.
                prompt_payload['timeoutSeconds'] = max(1, int(deadline - self.clock()))
                recreated = self._create_prompt(prompt_payload)
                if recreated is None:
                    self.sleep(POLL_RETRY_SECONDS)
                else:
                    prompt = recreated
                continue

            prompt_status = polled.get('status')
            if prompt_status == 'answered':
                answer = polled.get('response') or {}
                return self._answer(state, output_var_name, prompt_type, answer, log_lines)
            if prompt_status == 'expired':
                return self._answer_with_default(state, output_var_name, prompt_type, default_value, log_lines,
                                                 'no answer in {}s'.format(timeout_seconds))
            if prompt_status == 'cancelled':
                return self._finish(state, output_var_name, None, ScriptExecutionState.FAILURE, log_lines,
                                    'prompt cancelled by the controller')

    def _timeout_seconds(self, action_data, state):
        timeout_expression = str(action_data.get('timeoutSeconds') or '').strip()
        if not timeout_expression:
            return DEFAULT_TIMEOUT_SECONDS
        return max(1, int(float(state_eval(timeout_expression, {}, state))))

    def _create_prompt(self, payload):
        response = self.api_client.send_request(ScreenPlanAPIRequest(
            method='POST',
            path='user-prompts',
            payload=payload
        ))
        if response is None:
            return None
        return response.get('prompt')

    def _cancel_prompt(self, prompt_id):
        self.api_client.send_request(ScreenPlanAPIRequest(
            method='POST',
            path='user-prompts/{}/cancel'.format(prompt_id),
            payload={}
        ))

    def _answer(self, state, output_var_name, prompt_type, answer, log_lines):
        accepted = bool(answer.get('accepted'))
        answered_at = answer.get('answeredAt') or ''
        if prompt_type == 'text':
            value = answer.get('value') if accepted else None
            if value is not None:
                value = str(value)
            outcome = 'answered {!r}'.format(value) if accepted else 'cancelled by the user'
        else:
            value = accepted
            outcome = 'answered {}'.format(_choice_label(prompt_type, accepted))
        if answered_at:
            log_lines = log_lines + ['answered at: ' + answered_at]
        status = ScriptExecutionState.SUCCESS if accepted else ScriptExecutionState.FAILURE
        return self._finish(state, output_var_name, value, status, log_lines, outcome)

    def _answer_with_default(self, state, output_var_name, prompt_type, default_value, log_lines, reason):
        if default_value is None:
            return self._finish(state, output_var_name, None, ScriptExecutionState.FAILURE, log_lines, reason)
        if prompt_type == 'text':
            # As a typed answer would be.
            answer = str(default_value)
            return self._finish(state, output_var_name, answer, ScriptExecutionState.SUCCESS, log_lines,
                                '{}, used the default {!r}'.format(reason, answer))
        if isinstance(default_value, bool):
            accepted = default_value
        else:
            normalized = str(default_value).strip().lower()
            accepted = (True if normalized in AFFIRMATIVE_DEFAULTS
                        else False if normalized in NEGATIVE_DEFAULTS
                        else None)
        if accepted is not None:
            status = ScriptExecutionState.SUCCESS if accepted else ScriptExecutionState.FAILURE
            return self._finish(state, output_var_name, accepted, status, log_lines,
                                '{}, used the default {}'.format(reason, _choice_label(prompt_type, accepted)))
        return self._finish(state, output_var_name, None, ScriptExecutionState.FAILURE, log_lines,
                            '{}; the default {!r} is not a {} answer'.format(reason, default_value, prompt_type))

    def _finish(self, state, output_var_name, value, status, log_lines, outcome):
        if output_var_name:
            state[output_var_name] = value
        script_logger.log('user prompt: ' + outcome)
        script_logger.get_action_log().add_post_file(
            'text',
            'user-prompt.txt',
            '\n'.join(log_lines + ['outcome: ' + outcome])
        )
        summary = outcome if len(outcome) <= 60 else outcome[:57] + '...'
        script_logger.get_action_log().set_summary(summary)
        return status, state


class TerminalPromptHelper(UserPromptHelper):
    """Runs a userPromptAction with no controller (providers.py's local set).

    Asks on the terminal when stdin is one: the message on stderr (stdout may
    be carrying --json), then reads a line. An empty line takes the default
    value, when there is one. With no terminal there is nobody to ask, so it
    raises UserInputRequired and the run stops with NEEDS_USER (exit code 4)
    instead of guessing an answer. The action's timeout does not apply on a
    terminal: whoever started the run is there.
    """

    def __init__(self, interactive=None, read_line=None, write=None):
        from ScriptEngine import providers
        self.interactive = providers.stdin_is_interactive if interactive is None else interactive
        self.read_line = read_line if read_line is not None else (lambda: sys.stdin.readline())
        self.write = write if write is not None else (lambda text: (sys.stderr.write(text), sys.stderr.flush()))

    def handle_action(self, action, state, script_name):
        from ScriptEngine.common.run_stops import UserInputRequired
        action_data = action['actionData']
        prompt_type = action_data.get('promptType') or 'text'
        output_var_name = (action_data.get('outputVarName') or '').strip()
        default_expression = (action_data.get('defaultValue') or '').strip()
        default_value = state_eval(default_expression, {}, state) if default_expression else None
        message_expression = (action_data.get('promptMessage') or '').strip()
        message = str(state_eval(message_expression, {}, state)) if message_expression else ''
        log_lines = [
            'prompt method: terminal',
            'prompt type: {}'.format(prompt_type),
            'message: {}'.format(message),
        ]
        action_name = '{}-{}'.format(action.get('actionName', 'userPromptAction'), action.get('actionGroup'))
        if not self.interactive():
            script_logger.log('user prompt: no terminal and no controller to ask: ' + message, level='error')
            script_logger.get_action_log().add_post_file(
                'text', 'user-prompt.txt', '\n'.join(log_lines + ['outcome: needs the user']))
            script_logger.get_action_log().set_summary('needs the user: no terminal')
            script_logger.get_action_log().set_status(ScriptExecutionState.NEEDS_USER.name)
            raise UserInputRequired(message, prompt_type, action_name)

        hint = {'yesno': ' [y/n]', 'okcancel': ' [ok/cancel]'}.get(prompt_type, '')
        if default_value is not None:
            hint += ' (default: {})'.format(default_value)
        self.write('{} prompt ({}): {}{}\n> '.format(script_name, action_name, message, hint))
        line = self.read_line()
        if line == '':
            # End of input: nobody will answer.
            return self._answer_with_default(state, output_var_name, prompt_type, default_value, log_lines,
                                             'end of input on the terminal')
        answer = line.rstrip('\r\n')
        if answer.strip() == '' and default_value is not None:
            return self._answer_with_default(state, output_var_name, prompt_type, default_value, log_lines,
                                             'empty answer')
        if prompt_type == 'text':
            return self._answer(state, output_var_name, prompt_type, {'accepted': True, 'value': answer}, log_lines)
        normalized = answer.strip().lower()
        accepted = normalized in AFFIRMATIVE_DEFAULTS
        return self._answer(state, output_var_name, prompt_type, {'accepted': accepted}, log_lines)


def _choice_label(prompt_type, accepted):
    if prompt_type == 'okcancel':
        return 'OK' if accepted else 'Cancel'
    return 'Yes' if accepted else 'No'

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Run stops: a step the run cannot take without someone, so the whole run
stops there with a status of its own instead of failing.

Two kinds today:

* NEEDS_APPROVAL (secret_gate.SecretApprovalRequired): a getSecret for a secret
  --approved-secrets does not list. needs_approval.json, exit code 3.
* NEEDS_USER (UserInputRequired): a userPromptAction in a run with no
  controller and no terminal to ask on. needs_user.json, exit code 4.

The action raises one; nothing between the action and script_manager's
load_and_run catches it except to name the script holding the action and to
mark each script node on the way up; load_and_run writes the file and exits
with the code. No errors.txt and nothing on stderr, either of which would make
the run an ERROR.
"""


class RunStopRequired(Exception):
    """The run must stop here, with `status`, until someone acts.

    `script` is the name of the script holding the action. The action does not
    know it, so the ScriptExecutor that ran the action fills it in on the way
    up (ScriptExecutor.handle_action)."""

    status = None
    exit_code = 1
    filename = None
    summary = 'stopped'

    def __init__(self, message, action, script=None):
        self.action = action
        self.script = script
        super().__init__(message)

    def to_dict(self):
        return {'status': self.status, 'script': self.script, 'action': self.action}


NEEDS_USER = 'NEEDS_USER'
NEEDS_USER_FILENAME = 'needs_user.json'
NEEDS_USER_EXIT_CODE = 4


class UserInputRequired(RunStopRequired):
    """A userPromptAction needs an answer and nobody can be asked: no
    controller (--screen-plan-server-attached) and no interactive terminal."""

    status = NEEDS_USER
    exit_code = NEEDS_USER_EXIT_CODE
    filename = NEEDS_USER_FILENAME
    summary = 'needs the user'

    def __init__(self, prompt_message, prompt_type, action, script=None):
        self.prompt_message = prompt_message
        self.prompt_type = prompt_type
        super().__init__(
            'a prompt needs an answer and there is no terminal or controller to ask on: {!r} ({})'.format(
                prompt_message, action),
            action, script)

    def to_dict(self):
        document = super().to_dict()
        document.update({'message': self.prompt_message, 'promptType': self.prompt_type})
        return document

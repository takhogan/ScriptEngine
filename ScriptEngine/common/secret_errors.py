# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Why a getSecret could not read its secret, kept for the controller.

The controller's getUserSecret answers a typed reason when a secret cannot be
read: not-in-store, signed-out, backend-unreachable or decrypt-failed. The
action still ends FAILURE, as before; the reason is noted here, the script
that holds the action is filled in by the executor that ran it, and
load_and_run writes the run's notes to secret_errors.json in the run folder,
where the controller reads them (the controller's src/host/triggerSecrets.mjs):

    {"errors": [{"secret": "officeLogin", "script": "OfficeSignIn",
                 "action": "userSecretManagementAction-3", "reason": "signed-out"}]}

Only names and reasons: never a value, its encrypted form or a backend answer.
"""
import json
import os
import threading

SECRET_ERRORS_FILENAME = 'secret_errors.json'
REASONS = ('not-in-store', 'signed-out', 'backend-unreachable', 'decrypt-failed')

_lock = threading.Lock()
_errors = []


def reset():
    with _lock:
        _errors.clear()


def note(secret, action, reason):
    """A getSecret's secret could not be read. An unknown reason counts as
    backend-unreachable: the controller did not say why."""
    with _lock:
        _errors.append({
            'secret': str(secret),
            'script': None,
            'action': action,
            'reason': reason if reason in REASONS else 'backend-unreachable',
        })


def fill_script(script_name):
    """The executor that ran the action names its script."""
    with _lock:
        for error in _errors:
            if error['script'] is None:
                error['script'] = script_name


def errors():
    with _lock:
        return [dict(e) for e in _errors]


def write(run_folder):
    """Writes the run's notes, if there are any. Never raises."""
    noted = errors()
    if not noted or not run_folder:
        return False
    try:
        with open(os.path.join(run_folder, SECRET_ERRORS_FILENAME), 'w', encoding='utf-8') as out:
            json.dump({'errors': noted}, out)
        return True
    except OSError:
        return False

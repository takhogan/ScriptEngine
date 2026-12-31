# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Providers: what a run gets from outside the engine, one interface each.

Two provider sets exist:

* the controller set, selected by --screen-plan-server-attached: secrets and
  prompts go to this machine's ScreenPlan controller through
  clients/screenplan_api.py (screenplan-client-local-interface), exactly as
  before providers existed;
* the local set, for every other run (``screenplan run``, a bare
  ``script-engine``): no controller and no account.

  - Secrets: secrets_store.py. The OS keychain in this installation's
    namespace (``screenplan:venv:<id>`` for a pip installation,
    ``$SCREENPLAN_SECRETS_PROFILE`` or ``$SCREENPLAN_SECRETS_NAMESPACE`` when
    set), then the environment variable ``SCREENPLAN_SECRET_<NAME>``, where
    <NAME> is the secret's name upper-cased with every character that is not
    a letter or a digit turned into ``_`` (``api-key`` → SCREENPLAN_SECRET_API_KEY),
    then a file named after the secret in ``$SCREENPLAN_SECRETS_DIR``.
  - Prompts: asked on the terminal when stdin is one; otherwise the run stops
    with NEEDS_USER (common/run_stops.py), exit code 4.

Messages, calendar actions and cancellation keep their controller-only
behaviour for now (A3's later items).
"""
import os
import sys

from ScriptEngine.secrets_store import (  # noqa: E402  (re-exported: the names Phase 0 callers import)
    SECRET_ENV_PREFIX, KeychainError, KeychainUnavailable, SecretsStore, secret_env_name)


class SecretUnavailable(Exception):
    """A secret the provider could not read or write. `reason`, when the
    controller said why (common/secret_errors.py REASONS), else None."""

    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason


class ControllerSecretsProvider:
    """Secrets of a run the controller started (--screen-plan-server-attached).

    This host's own secrets first: the keychain in the namespace the
    controller passes (SCREENPLAN_SECRETS_NAMESPACE: ``screenplan``, or
    ``screenplan:<installation id>`` for an extra environment), then
    SCREENPLAN_SECRET_<NAME> and $SCREENPLAN_SECRETS_DIR, the routes of a host
    with no keychain. Then the account's, through the controller. A local
    secret wins over an account secret of the same name (the workspace plan,
    "Signing in later, and signing out"), so a secret can stay on one host.
    """

    name = 'controller'

    def __init__(self, api_client=None, local_store=None, environ=None):
        if api_client is None:
            from ScriptEngine.clients.screenplan_api import ScreenPlanAPI
            api_client = ScreenPlanAPI()
        self.api_client = api_client
        self.environ = os.environ if environ is None else environ
        self._local_store = local_store
        # Where the last secret came from: 'host' or 'account', for the run log.
        self.last_source = None

    @property
    def local_store(self):
        if self._local_store is None:
            try:
                self._local_store = SecretsStore(environ=self.environ)
            except ValueError:
                self._local_store = False
        return self._local_store or None

    def _local_value(self, secret_name):
        store = self.local_store
        if store is None:
            return None
        try:
            value, _where = store.lookup(secret_name)
        except Exception:
            return None
        return value

    def get_secret(self, secret_name):
        value = self._local_value(secret_name)
        if value is not None:
            self.last_source = 'host'
            return value
        from ScriptEngine.clients.screenplan_api import ScreenPlanAPIRequest
        response = self.api_client.send_request(ScreenPlanAPIRequest(
            method='GET', path=f'getUserSecret/{secret_name}', payload={}))
        if response is None:
            # The controller's typed reason (its getUserSecret), when it gave one.
            body = getattr(self.api_client, 'last_error_body', None)
            reason = body.get('reason') if isinstance(body, dict) and isinstance(body.get('reason'), str) else None
            raise SecretUnavailable('the controller could not read secret {}{}'.format(
                secret_name, ' ({})'.format(reason) if reason else ''), reason=reason)
        self.last_source = 'account'
        return response.get('secret')

    def update_secret(self, secret_name, value):
        # A secret this host keeps in its keychain is updated there; any other
        # goes to the account, as before.
        store = self.local_store
        if store is not None:
            try:
                held = store.backend.get(store.namespace.name, secret_name)
            except Exception:
                held = None
            if held is not None:
                try:
                    store.set(secret_name, value)
                    return
                except (KeychainUnavailable, KeychainError, ValueError, TypeError) as e:
                    raise SecretUnavailable('could not update secret {} in this host\'s keychain: {}'.format(
                        secret_name, e)) from e
        from ScriptEngine.clients.screenplan_api import ScreenPlanAPIRequest
        response = self.api_client.send_request(ScreenPlanAPIRequest(
            method='POST', path='updateUserSecret', payload={'secretName': secret_name, 'secretValue': value}))
        if response is None:
            raise SecretUnavailable('the controller did not update secret {}'.format(secret_name))


class LocalSecretsProvider:
    """Secrets with no controller: the keychain (this installation's
    namespace), then SCREENPLAN_SECRET_<NAME>, then $SCREENPLAN_SECRETS_DIR."""

    name = 'local'

    def __init__(self, environ=None, store=None):
        self.environ = os.environ if environ is None else environ
        self._store = store
        # Where the last secret came from: keychain, environment or directory.
        self.last_source = None

    @property
    def store(self):
        if self._store is None:
            self._store = SecretsStore(environ=self.environ)
        return self._store

    def get_secret(self, secret_name):
        value, where = self.store.lookup(secret_name)
        if value is not None:
            self.last_source = where
            return value
        raise SecretUnavailable('secret {} was not found: {}'.format(secret_name, '; '.join(where)))

    def update_secret(self, secret_name, value):
        try:
            self.store.set(secret_name, value)
        except KeychainUnavailable as e:
            raise SecretUnavailable('updating secret {} needs a keychain: {}'.format(secret_name, e)) from e
        except (KeychainError, ValueError, TypeError) as e:
            raise SecretUnavailable('could not store secret {} in the keychain: {}'.format(secret_name, e)) from e


def stdin_is_interactive():
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if sys.platform == 'win32':
        # isatty() is also True for NUL, a character device with no console
        # behind it (a scheduled task, CI, stdin=DEVNULL): ask for a console.
        try:
            import ctypes
            import msvcrt
            handle = msvcrt.get_osfhandle(sys.stdin.fileno())
            mode = ctypes.c_uint32()
            return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
        except Exception:
            return False
    return True


def secrets_provider(screen_plan_server_attached):
    return ControllerSecretsProvider() if screen_plan_server_attached else LocalSecretsProvider()


def prompt_helper(screen_plan_server_attached):
    if screen_plan_server_attached:
        from ScriptEngine.helpers.user_prompt_helper import UserPromptHelper
        return UserPromptHelper()
    from ScriptEngine.helpers.user_prompt_helper import TerminalPromptHelper
    return TerminalPromptHelper()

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

  - Secrets: the OS keychain through ``keyring`` (service ``screenplan``),
    then the environment variable ``SCREENPLAN_SECRET_<NAME>``, where
    <NAME> is the secret's name upper-cased with every character that is not
    a letter or a digit turned into ``_`` (``api-key`` → SCREENPLAN_SECRET_API_KEY).
  - Prompts: asked on the terminal when stdin is one; otherwise the run stops
    with NEEDS_USER (common/run_stops.py), exit code 4.

Messages, calendar actions and cancellation keep their controller-only
behaviour for now (A3's later items).
"""
import os
import re
import sys

SECRET_ENV_PREFIX = 'SCREENPLAN_SECRET_'
KEYRING_SERVICE = 'screenplan'


class SecretUnavailable(Exception):
    """A secret the provider could not read or write."""


def secret_env_name(name):
    return SECRET_ENV_PREFIX + re.sub(r'[^A-Za-z0-9]', '_', str(name)).upper()


class ControllerSecretsProvider:
    """Secrets from the controller (--screen-plan-server-attached)."""

    name = 'controller'

    def __init__(self, api_client=None):
        if api_client is None:
            from ScriptEngine.clients.screenplan_api import ScreenPlanAPI
            api_client = ScreenPlanAPI()
        self.api_client = api_client

    def get_secret(self, secret_name):
        from ScriptEngine.clients.screenplan_api import ScreenPlanAPIRequest
        response = self.api_client.send_request(ScreenPlanAPIRequest(
            method='GET', path=f'getUserSecret/{secret_name}', payload={}))
        if response is None:
            raise SecretUnavailable('the controller did not answer for secret {}'.format(secret_name))
        return response.get('secret')

    def update_secret(self, secret_name, value):
        from ScriptEngine.clients.screenplan_api import ScreenPlanAPIRequest
        response = self.api_client.send_request(ScreenPlanAPIRequest(
            method='POST', path='updateUserSecret', payload={'secretName': secret_name, 'secretValue': value}))
        if response is None:
            raise SecretUnavailable('the controller did not update secret {}'.format(secret_name))


class LocalSecretsProvider:
    """Secrets with no controller: keyring first, then SCREENPLAN_SECRET_<NAME>."""

    name = 'local'

    def __init__(self, environ=None, keyring_module=None):
        self.environ = os.environ if environ is None else environ
        self._keyring = keyring_module

    def _keyring_module(self):
        if self._keyring is None:
            try:
                import keyring
            except ImportError:
                return None
            self._keyring = keyring
        return self._keyring

    def get_secret(self, secret_name):
        keyring = self._keyring_module()
        if keyring is not None:
            try:
                value = keyring.get_password(KEYRING_SERVICE, secret_name)
            except Exception:
                # No usable backend (a headless Linux box, a CI runner): fall
                # through to the environment.
                value = None
            if value is not None:
                return value
        env_name = secret_env_name(secret_name)
        if env_name in self.environ:
            return self.environ[env_name]
        raise SecretUnavailable(
            'secret {} is in neither the keychain (keyring service {!r}) nor ${}'.format(
                secret_name, KEYRING_SERVICE, env_name))

    def update_secret(self, secret_name, value):
        keyring = self._keyring_module()
        if keyring is None:
            raise SecretUnavailable('updating secret {} needs keyring'.format(secret_name))
        try:
            keyring.set_password(KEYRING_SERVICE, secret_name, value)
        except Exception as e:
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

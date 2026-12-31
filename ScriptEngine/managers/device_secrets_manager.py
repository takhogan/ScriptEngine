# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Device passwords (a PiKVM's), through the secrets store (secrets_store.py).

Kept in the keychain in the installation's devices namespace,
``{namespace}:devices`` (``screenplan:devices`` for the controller), one item
per password under the passwordName the controller gave it. A run reads
them in-process (DeviceController); the lookup also reads
``SCREENPLAN_SECRET_<NAME>`` and ``$SCREENPLAN_SECRETS_DIR``, for a host with
no keychain.

Before E2 they were keyring items of the service "ScriptEngine". The
controller copies them (``screenplan secrets migrate``) and keeps them, so a
rollback to a controller from before E2 still finds them; until the copy,
get_secret falls back to the old item. While an old item is there, storing or
deleting its password updates or deletes it too.

As a program, this is the bundle's ``device_secrets_manager``, the program
that created those old items. On macOS the keychain asks before any other
program reads them, so the move has this one read and delete them:

    device_secrets_manager legacy-get NAME      {"success", "value"}
    device_secrets_manager legacy-delete NAME   {"success"}
    device_secrets_manager legacy-set NAME      {"success"}, the value on stdin
    device_secrets_manager legacy-list          {"success", "names"}

``set``, ``get`` and ``delete`` stay for older callers. The controller now
stores device passwords through ``script_manager secrets`` instead, so the
program that reads them in a run is the one that wrote them. In the macOS
bundle every other program (``device_controller``, which reads a PiKVM's
password when it connects) asks its sibling ``script_manager secrets get``
for one, so a single program creates and reads every item and the keychain
never asks.
"""
import json
import os
import sys
from typing import Any, Dict, Optional

from ScriptEngine import secrets_store


class DeviceSecretsManager:
    """Device passwords in the devices namespace, with Phase 0's items as a read-only fallback."""

    SERVICE_NAME = secrets_store.LEGACY_SERVICE

    def __init__(self, environ=None, backend=None, namespace=None):
        self.environ = os.environ if environ is None else environ
        self._backend = backend
        self._namespace = namespace
        self._store = None

    @property
    def store(self):
        if self._store is None:
            base = self._namespace or secrets_store.resolve_namespace(self.environ)
            namespace = secrets_store.Namespace(secrets_store.devices_namespace(base.name), base.comment, base.source)
            self._store = secrets_store.SecretsStore(namespace, self._backend, self.environ)
        return self._store

    def set_secret(self, key: str, value: str) -> bool:
        try:
            self.store.set(key, value)
            secrets_store.mirror_legacy(self.store.backend, key, value)
            return True
        except Exception as e:
            print('device_secrets_manager: could not store {}: {}'.format(key, e), file=sys.stderr)
            return False

    def get_secret(self, key: str) -> Optional[str]:
        sibling = keychain_program()
        if sibling is not None:
            value = self._sibling_get(sibling, key)
            return value if value is not None else self.legacy_get(key)
        try:
            value, _where = self.store.lookup(key)
        except Exception as e:
            print('device_secrets_manager: lookup of {} failed: {}'.format(key, type(e).__name__), file=sys.stderr)
            value = None
        if value is not None:
            return value
        return self.legacy_get(key)

    def delete_secret(self, key: str) -> bool:
        deleted = False
        try:
            deleted = self.store.delete(key)
        except Exception as e:
            print('device_secrets_manager: could not delete {}: {}'.format(key, e), file=sys.stderr)
        return self.legacy_delete(key) or deleted

    def _sibling_get(self, sibling, key):
        import subprocess
        environ = dict(self.environ)
        environ[secrets_store.NAMESPACE_ENV] = self.store.namespace.name
        try:
            completed = subprocess.run([sibling, 'secrets', 'get', key], capture_output=True, text=True,
                                       env=environ, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            print('device_secrets_manager: script_manager did not answer for {}: {}'.format(key, type(e).__name__),
                  file=sys.stderr)
            return None
        if completed.returncode != 0:
            return None
        value = completed.stdout
        return value[:-1] if value.endswith('\n') else value

    # Phase 0's items, in this process.
    def legacy_get(self, key: str) -> Optional[str]:
        try:
            return self.store.backend.legacy_get(key)
        except Exception:
            return None

    def legacy_delete(self, key: str) -> bool:
        try:
            return bool(self.store.backend.legacy_delete(key))
        except Exception:
            return False

    def legacy_names(self):
        return self.store.backend.legacy_names()

    def legacy_set(self, key: str, value: str) -> bool:
        try:
            return bool(self.store.backend.legacy_set(key, value))
        except Exception:
            return False

    def parse_command(self, command: str, *args) -> Dict[str, Any]:
        if command == "set" and len(args) == 2:
            return {"success": self.set_secret(args[0], args[1]), "command": "set", "key": args[0]}
        if command == "get" and len(args) == 1:
            value = self.get_secret(args[0])
            return {"success": value is not None, "command": "get", "key": args[0], "value": value}
        if command == "delete" and len(args) == 1:
            return {"success": self.delete_secret(args[0]), "command": "delete", "key": args[0]}
        if command == "legacy-get" and len(args) == 1:
            value = self.legacy_get(args[0])
            return {"success": value is not None, "command": command, "key": args[0], "value": value}
        if command == "legacy-delete" and len(args) == 1:
            return {"success": self.legacy_delete(args[0]), "command": command, "key": args[0]}
        if command == "legacy-set" and len(args) == 1:
            value = sys.stdin.read() if sys.stdin is not None else ''
            if not value:
                return {"success": False, "command": command, "key": args[0], "error": "no value on stdin"}
            return {"success": self.legacy_set(args[0], value), "command": command, "key": args[0]}
        if command == "legacy-list" and not args:
            try:
                return {"success": True, "command": command, "names": self.legacy_names()}
            except Exception as e:
                return {"success": False, "command": command, "error": str(e)}
        return {"success": False, "error": "Invalid command or missing arguments", "command": command}


def keychain_program(frozen=None, platform=None, executable=None):
    """The sibling script_manager in the macOS bundle when this program is
    another one (device_controller...), else None: read in this process."""
    frozen = getattr(sys, 'frozen', False) if frozen is None else frozen
    platform = sys.platform if platform is None else platform
    executable = sys.executable if executable is None else executable
    if not frozen or platform != 'darwin':
        return None
    sibling = os.path.join(os.path.dirname(os.path.abspath(executable)), 'script_manager')
    if not os.path.isfile(sibling) or os.path.realpath(sibling) == os.path.realpath(executable):
        return None
    return sibling


if __name__ == "__main__":
    secrets_manager = DeviceSecretsManager()
    result = secrets_manager.parse_command(*sys.argv[1:])
    print(json.dumps(result))

# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The local secrets store (E2's engine half): namespaces, the secrets
directory, export to a controller, `screenplan secrets`, and the real
keychains where this machine has one."""
import datetime
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from ScriptEngine import secrets_store
from ScriptEngine.secrets_store import (MemoryKeychain, Namespace, NoKeychain, SecretsStore, check_namespace,
                                        read_secret_file, resolve_namespace, venv_id)

ENGINE_ROOT = Path(__file__).resolve().parents[1]
VENV = Namespace('screenplan:venv:0000000000000000', '/venvs/a', 'venv')


def test_a_pip_installation_gets_a_namespace_of_its_venv(tmp_path):
    namespace = resolve_namespace({}, prefix=str(tmp_path), frozen=False)
    assert namespace.name == 'screenplan:venv:' + venv_id(str(tmp_path))
    assert len(venv_id(str(tmp_path))) == 16
    assert namespace.comment == os.path.realpath(str(tmp_path)) and namespace.source == 'venv'
    other = resolve_namespace({}, prefix=str(tmp_path / 'other'), frozen=False)
    assert other.name != namespace.name


def test_a_profile_is_shared_on_purpose_and_a_given_namespace_wins():
    assert resolve_namespace({'SCREENPLAN_SECRETS_PROFILE': 'team'}, prefix='/a', frozen=False).name == \
        resolve_namespace({'SCREENPLAN_SECRETS_PROFILE': 'team'}, prefix='/b', frozen=False).name == \
        'screenplan:profile:team'
    given = resolve_namespace({'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:abc', 'SCREENPLAN_SECRETS_PROFILE': 'team'},
                              prefix='/a', frozen=False)
    assert given == Namespace('screenplan:abc', None, 'given')
    assert resolve_namespace({}, prefix='/a', frozen=True).name == 'screenplan'
    for bad in ({'SCREENPLAN_SECRETS_PROFILE': '../x'}, {'SCREENPLAN_SECRETS_NAMESPACE': 'other'},
                {'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan/x'}):
        with pytest.raises(ValueError):
            resolve_namespace(bad, prefix='/a', frozen=False)
    assert check_namespace('screenplan') == 'screenplan'


def test_lookup_order_keychain_environment_directory(tmp_path):
    (tmp_path / 'api-key').write_text('from-file\n')
    (tmp_path / 'only-file').write_bytes(b'line\r\n')
    keychain = MemoryKeychain()
    environ = {'SCREENPLAN_SECRET_API_KEY': 'from-env', 'SCREENPLAN_SECRETS_DIR': str(tmp_path)}
    store = SecretsStore(VENV, keychain, environ)
    assert store.lookup('api-key') == ('from-env', 'environment')
    keychain.set(VENV.name, 'api-key', 'from-keychain')
    assert store.lookup('api-key') == ('from-keychain', 'keychain')
    assert store.lookup('only-file') == ('line', 'directory')
    value, reasons = store.lookup('missing')
    assert value is None and any('SCREENPLAN_SECRET_MISSING' in r for r in reasons)
    # A keychain that is not there is passed over.
    assert SecretsStore(VENV, NoKeychain('a container'), environ).lookup('only-file') == ('line', 'directory')


def test_systemd_credentials_and_unsafe_names(tmp_path):
    (tmp_path / 'token').write_text('from-systemd')
    store = SecretsStore(VENV, NoKeychain('none'), {'CREDENTIALS_DIRECTORY': str(tmp_path)})
    assert store.lookup('token') == ('from-systemd', 'directory')
    (tmp_path.parent / 'outside').write_text('no')
    for name in ('../outside', 'a/b', 'a\\b', '..', '.'):
        assert read_secret_file(str(tmp_path), name) is None


def test_set_writes_the_venv_path_as_the_comment_and_lists_without_values():
    keychain = MemoryKeychain()
    store = SecretsStore(VENV, keychain, {})
    store.set('api-key', 'v1')
    store.set('other', 'v2')
    SecretsStore(Namespace('screenplan:profile:x', None, 'profile'), keychain, {}).set('third', 'v3')
    entries = store.entries()
    assert [e.name for e in entries] == ['api-key', 'other']
    assert entries[0].comment == '/venvs/a' and isinstance(entries[0].modified, datetime.datetime)
    assert 'v1' not in json.dumps([e.to_dict() for e in entries])
    assert {e.namespace for e in store.entries(all_namespaces=True)} == {VENV.name, 'screenplan:profile:x'}
    assert store.delete('api-key') and not store.delete('api-key')
    for bad in ('', ' x', 'a\nb'):
        with pytest.raises(ValueError):
            store.set(bad, 'v')


def test_no_keychain_refuses_to_store():
    with pytest.raises(secrets_store.KeychainUnavailable, match='a container'):
        SecretsStore(VENV, NoKeychain('a container'), {}).set('x', 'v')
    assert isinstance(secrets_store.keychain_backend({'SCREENPLAN_KEYCHAIN': 'none'}), NoKeychain)
    assert secrets_store.keychain_backend({}, platform='darwin').name == 'macos-keychain'
    assert secrets_store.keychain_backend({}, platform='win32').name == 'windows-credentials'
    assert secrets_store.keychain_backend({}, platform='linux').name == 'secret-service'


def test_export_to_the_controller_copies_and_skips_what_it_has():
    keychain = MemoryKeychain()
    store = SecretsStore(VENV, keychain, {})
    store.set('a', '1')
    store.set('b', '2')
    keychain.set('screenplan', 'b', 'controller-own')
    assert store.export_to('screenplan', dry_run=True) == {'copied': ['a'], 'skipped': ['b']}
    assert keychain.get('screenplan', 'a') is None
    assert store.export_to('screenplan') == {'copied': ['a'], 'skipped': ['b']}
    assert keychain.get('screenplan', 'a') == '1' and keychain.get('screenplan', 'b') == 'controller-own'
    assert keychain.items[('screenplan', 'a')]['comment'] == 'copied from /venvs/a'
    assert store.export_to('screenplan', overwrite=True)['copied'] == ['a', 'b']
    assert keychain.get('screenplan', 'b') == '2'
    with pytest.raises(ValueError):
        store.export_to(VENV.name)


def cli(*args, env=None, stdin_text=None):
    environ = dict(os.environ, PYTHONPATH=str(ENGINE_ROOT), PYTHONUTF8='1')
    environ.update(env or {})
    return subprocess.run([sys.executable, '-m', 'ScriptEngine.cli', 'secrets', *args], env=environ,
                          input=stdin_text, capture_output=True, text=True, timeout=120)


def test_the_cli_refuses_to_set_with_no_keychain_and_says_what_to_use():
    completed = cli('set', 'api-key', env={'SCREENPLAN_KEYCHAIN': 'none'}, stdin_text='v\n')
    assert completed.returncode == 3
    assert 'no keychain' in completed.stderr and 'SCREENPLAN_SECRET_<NAME>' in completed.stderr
    assert 'SCREENPLAN_SECRETS_DIR' in completed.stderr
    shown = cli('namespace', env={'SCREENPLAN_SECRETS_PROFILE': 'team'})
    assert shown.returncode == 0 and shown.stdout.strip() == 'screenplan:profile:team'


# --- the real keychains ----------------------------------------------------

def secret_service_session():
    """A command prefix that runs under a private D-Bus with an unlocked GNOME
    Keyring, or None when this machine cannot make one."""
    if not sys.platform.startswith('linux'):
        return None
    if not (shutil.which('dbus-run-session') and shutil.which('gnome-keyring-daemon')):
        return None
    return ['dbus-run-session', '--', 'sh', '-c',
            'echo -n test | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1; exec "$@"', 'sh']


REAL_KEYCHAIN_SCRIPT = r'''
import json, sys
from ScriptEngine.secrets_store import KeychainUnavailable, Namespace, SecretsStore, keychain_backend
ns = Namespace(sys.argv[1], '/venvs/test', 'venv')
target = sys.argv[1] + '-controller'
store = SecretsStore(ns, keychain_backend({}), {})
try:
    try:
        store.set('api-key', 'value one')
    except KeychainUnavailable as e:
        print('UNAVAILABLE', e)
        sys.exit(77)
    store.set('api-key', 'value two')
    store.set('second', 'x' * 100)
    entries = store.entries()
    listed_all = [e.namespace for e in store.entries(all_namespaces=True)]
    outcome = store.export_to(target)
    copied = store.backend.get(target, 'api-key')
    print(json.dumps({
        'get': store.backend.get(ns.name, 'api-key'), 'missing': store.backend.get(ns.name, 'nope'),
        'names': [e.name for e in entries], 'comments': [e.comment for e in entries],
        'dated': all(e.modified is not None for e in entries), 'in_all': ns.name in listed_all,
        'export': outcome, 'copied': copied, 'deleted': store.delete('api-key'), 'again': store.delete('api-key'),
    }))
finally:
    for name in ('api-key', 'second'):
        for namespace in (ns.name, target):
            try:
                store.backend.delete(namespace, name)
            except Exception:
                pass
'''


def real_keychain_prefix():
    if sys.platform.startswith('linux'):
        return secret_service_session()
    # The login keychain or the Credential Manager: on CI runners, or when asked.
    if sys.platform in ('darwin', 'win32') and (os.environ.get('CI') or os.environ.get('SCREENPLAN_TEST_KEYCHAIN')):
        return []
    return None


def test_the_real_keychain_stores_lists_exports_and_deletes(tmp_path):
    prefix = real_keychain_prefix()
    if prefix is None:
        pytest.skip('no keychain to test here (Linux: needs dbus-run-session and gnome-keyring-daemon; '
                    'macOS and Windows: CI or SCREENPLAN_TEST_KEYCHAIN=1)')
    script = tmp_path / 'real_keychain.py'
    script.write_text(REAL_KEYCHAIN_SCRIPT)
    namespace = 'screenplan:test:' + uuid.uuid4().hex[:12]
    env = dict(os.environ, PYTHONPATH=str(ENGINE_ROOT), HOME=str(tmp_path) if sys.platform.startswith('linux')
               else os.environ.get('HOME', ''))
    env.pop('SCREENPLAN_KEYCHAIN', None)
    completed = subprocess.run(prefix + [sys.executable, str(script), namespace], env=env, capture_output=True,
                               text=True, timeout=120)
    if completed.returncode == 77:
        pytest.skip('this machine has no usable keychain: ' + completed.stdout.strip())
    assert completed.returncode == 0, completed.stderr[-3000:]
    outcome = json.loads(completed.stdout.strip().splitlines()[-1])
    assert outcome == {
        'get': 'value two', 'missing': None, 'names': ['api-key', 'second'],
        'comments': ['/venvs/test', '/venvs/test'], 'dated': True, 'in_all': True,
        'export': {'copied': ['api-key', 'second'], 'skipped': []}, 'copied': 'value two',
        'deleted': True, 'again': False,
    }

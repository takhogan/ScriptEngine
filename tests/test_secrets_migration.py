# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""E2's controller half in the engine: each OS's listing behind a fake, Phase
0's "ScriptEngine" items and their move, device passwords, the controller's
provider (local first), and `secrets get | migrate` through script_manager."""
import datetime
import json
import os
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

from ScriptEngine import secrets_store
from ScriptEngine.managers.device_secrets_manager import DeviceSecretsManager
from ScriptEngine.providers import ControllerSecretsProvider, SecretUnavailable
from ScriptEngine.secrets_store import (LEGACY_SERVICE, MacKeychain, MemoryKeychain, Namespace, NoKeychain,
                                        SecretServiceKeychain, SecretsStore, SiblingLegacyReader, WindowsCredentials,
                                        devices_namespace, legacy_reader, migrate_legacy)

WHEN = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.timezone.utc)
CONTROLLER = Namespace('screenplan', None, 'given')


# --- macOS: the attributes SecItemCopyMatching answers ----------------------

class FakeMac(MacKeychain):
    """MacKeychain with the Security.framework calls replaced by a dict."""

    def __init__(self, rows=None):
        super().__init__()
        self.store = {}
        for row in rows or []:
            self.store[(row['service'], row['account'])] = dict(row)

    def _copy_attributes(self, service=None):
        return [{k: v for k, v in row.items() if k != 'value'} for (s, _a), row in sorted(self.store.items())
                if service is None or s == service]

    def get(self, namespace, name):
        row = self.store.get((namespace, name))
        return None if row is None else row['value']

    def set(self, namespace, name, value, comment=None):
        self.store[(namespace, name)] = {'service': namespace, 'account': name, 'comment': comment,
                                         'modified': WHEN, 'value': value}

    def delete(self, namespace, name):
        return self.store.pop((namespace, name), None) is not None


def mac_row(service, account, comment=None, value='v'):
    return {'service': service, 'account': account, 'comment': comment, 'modified': WHEN, 'value': value}


def test_macos_listing_keeps_screenplan_namespaces_and_reads_no_value():
    rows = [mac_row('screenplan', 'b'), mac_row('screenplan', 'a'), mac_row('screenplan:venv:1', 'x', '/v'),
            mac_row('ScriptEngine', 'pikvm:1_password'), mac_row('other-app', 'token'),
            {'service': 'screenplan', 'account': None, 'comment': None, 'modified': None}]
    entries = MacKeychain.entries_from_attributes(rows)
    assert [(e.namespace, e.name) for e in entries] == [('screenplan', 'a'), ('screenplan', 'b'),
                                                       ('screenplan:venv:1', 'x')]
    assert entries[2].comment == '/v' and entries[0].modified == WHEN
    assert [e.name for e in MacKeychain.entries_from_attributes(rows, 'screenplan:venv:1')] == ['x']
    # A prefix is not a namespace: screenplan's listing leaves screenplan:venv:1 out.
    assert [e.name for e in MacKeychain.entries_from_attributes(rows, 'screenplan')] == ['a', 'b']
    fake = FakeMac(rows[:5])
    assert fake.legacy_names() == ['pikvm:1_password']
    assert fake.legacy_get('pikvm:1_password') == 'v' and fake.legacy_delete('pikvm:1_password')
    assert fake.legacy_names() == []
    assert all('value' not in e.to_dict() for e in fake.entries())


# --- Windows: CredEnumerate's credentials --------------------------------------

def as_keyring(value):
    """The blob keyring's WinVaultKeyring writes: UTF-16, little endian, no BOM."""
    return value.encode('utf-16-le')


def keyring_reads(blob):
    """What keyring's DecodingCredential makes of a blob."""
    try:
        return blob.decode('utf-16')
    except UnicodeDecodeError:
        return blob.decode('utf-8')


class FakeWindows(WindowsCredentials):
    """WindowsCredentials with the advapi32 calls replaced by a dict of blobs."""

    def __init__(self):
        super().__init__()
        self.credentials = {}  # target -> (username, blob, comment)
        self.written = []      # (target, username, persist)

    def _enumerate(self, pattern):
        rows = []
        for target, (username, _blob, comment) in sorted(self.credentials.items()):
            # CredEnumerate: a prefix and "*", matched without regard to case.
            if pattern is None or target.lower().startswith(pattern[:-1].lower()):
                rows.append({'target': target, 'username': username, 'comment': comment, 'modified': WHEN})
        return rows

    def _read_blob(self, target):
        found = self.credentials.get(target)
        return None if found is None else (found[0], found[1])

    def _delete_target(self, target):
        return self.credentials.pop(target, None) is not None

    def _load(self):
        pass

    def _write(self, target, username, raw, comment, persist):
        self.written.append((target, username, persist))
        self.credentials[target] = (username, raw, comment)


def test_windows_listing_parses_targets_and_keyrings_two_shapes():
    fake = FakeWindows()
    fake.set('screenplan', 'api-key', 'one')
    fake.set('screenplan:venv:1', 'api-key', 'two', '/v')
    fake.credentials['SCREENPLAN-UPPER/x'] = ('x', b'y', None)  # the filter's case; not a namespace of ours
    fake.credentials['screenplan'] = ('nobody', b'z', None)     # no "/": not one of ours
    fake.credentials['ScriptEngine'] = ('pikvm:1_password', as_keyring('first'), 'Stored using python-keyring')
    fake.credentials['pikvm:2_password@ScriptEngine'] = ('pikvm:2_password', as_keyring('second'), None)
    fake.credentials['@ScriptEngine'] = ('', b'bad', None)
    assert [(e.namespace, e.name) for e in fake.entries()] == [('screenplan', 'api-key'),
                                                              ('screenplan:venv:1', 'api-key')]
    assert [e.comment for e in fake.entries('screenplan:venv:1')] == ['/v']
    assert [e.name for e in fake.entries('screenplan')] == ['api-key']
    assert fake.get('screenplan', 'api-key') == 'one' and fake.get('screenplan', 'nope') is None
    assert fake.legacy_names() == ['pikvm:1_password', 'pikvm:2_password']
    assert fake.legacy_get('pikvm:1_password') == 'first'
    assert fake.legacy_get('pikvm:2_password') == 'second'
    # "ScriptEngine" holds another name's password: not this one's.
    assert fake.legacy_get('pikvm:3_password') is None
    assert fake.legacy_delete('pikvm:2_password') and not fake.legacy_delete('pikvm:2_password')
    assert fake.legacy_names() == ['pikvm:1_password']
    assert fake.delete('screenplan', 'api-key') and not fake.delete('screenplan', 'api-key')


# An odd and an even number of characters, and what is not ASCII: one whose
# UTF-16 is no UTF-8 at all, and ones outside Latin-1 and the BMP.
PASSWORDS = ['secret7', 'secret88', 'x', 'p\u00e4ssw\u00f6rd', '\u30d1\u30b9\u30ef\u30fc\u30c9', 'key \U0001f511!']
OLD_TARGETS = ['ScriptEngine', 'pikvm:1_password@ScriptEngine']


@pytest.mark.parametrize('target', OLD_TARGETS)
@pytest.mark.parametrize('password', PASSWORDS)
def test_windows_old_items_are_read_and_written_as_keyring_does(password, target):
    name = 'pikvm:1_password'
    fake = FakeWindows()
    fake.credentials[target] = (name, as_keyring(password), 'Stored using python-keyring')
    assert fake.legacy_get(name) == password
    outcome = migrate_legacy(fake, 'screenplan:devices')
    assert outcome['moved'] == [name] and outcome['failed'] == []
    assert fake.get('screenplan:devices', name) == password
    # The engine's own items stay UTF-8, and the old one is untouched.
    assert fake.credentials['screenplan:devices/' + name][1] == password.encode('utf-8')
    assert fake.credentials[target][1] == as_keyring(password)
    # A rolled-back controller reads what was saved since, through keyring.
    for changed in PASSWORDS:
        assert fake.legacy_set(name, changed)
        assert keyring_reads(fake.credentials[target][1]) == changed and fake.legacy_get(name) == changed
    assert fake.legacy_delete(name) and fake.legacy_names() == []


def test_windows_reads_an_old_item_that_holds_utf_8_when_it_is_no_utf_16():
    fake = FakeWindows()
    fake.credentials['ScriptEngine'] = ('a_password', b'secret7', None)
    assert fake.legacy_get('a_password') == 'secret7' == keyring_reads(b'secret7')


def test_windows_repairs_the_copy_that_kept_the_old_items_utf_16_and_no_other():
    target, new = 'screenplan:devices', 'screenplan:devices/a_password'
    old = as_keyring('secret88')

    def start(blob, old_blob=old):
        fake = FakeWindows()
        fake.credentials['ScriptEngine'] = ('a_password', old_blob, None)
        fake.credentials[new] = ('a_password', blob, 'moved from ScriptEngine')
        return fake

    # The old item's bytes, copied as they were: a NUL after each character.
    fake = start(old)
    outcome = migrate_legacy(fake, target)
    assert outcome['moved'] == ['a_password'] and outcome['kept'] == [] and outcome['failed'] == []
    assert fake.get(target, 'a_password') == 'secret88' and fake.legacy_get('a_password') == 'secret88'
    assert migrate_legacy(fake, target)['kept'] == ['a_password']
    # Saved again since, or changed in the old item only: the new item wins.
    for blob in (b'saved-again', as_keyring('other'), b'secret88'):
        fake = start(blob)
        assert migrate_legacy(fake, target)['kept'] == ['a_password'] and fake.credentials[new][1] == blob
    # Saved by the build that wrote UTF-8 to both: the same bytes, and right.
    fake = start(b'secret88', old_blob=b'secret88')
    assert migrate_legacy(fake, target)['kept'] == ['a_password']
    assert fake.get(target, 'a_password') == 'secret88'


# --- the Secret Service: SearchItems ------------------------------------------

class FakeItem:
    def __init__(self, collection, label, attributes, secret):
        self.collection, self.label, self.attributes, self.secret = collection, label, dict(attributes), secret

    def get_attributes(self):
        return dict(self.attributes)

    def get_modified(self):
        return WHEN.timestamp()

    def is_locked(self):
        return self.collection.locked

    def get_secret(self):
        self.collection.secrets_read += 1
        return self.secret

    def delete(self):
        self.collection.items.remove(self)


class FakeCollection:
    def __init__(self):
        self.items, self.locked, self.secrets_read = [], False, 0

    def is_locked(self):
        return self.locked

    def unlock(self):
        self.locked = False
        return False

    def search_items(self, attributes):
        return [i for i in list(self.items) if all(i.attributes.get(k) == v for k, v in attributes.items())]

    def create_item(self, label, attributes, secret, replace=True, content_type=None):
        self.items.append(FakeItem(self, label, attributes, secret))


def secret_service(collection):
    backend = SecretServiceKeychain()
    backend._collection_object = collection
    return backend


def test_secret_service_listing_searches_by_attribute_and_reads_no_secret():
    collection = FakeCollection()
    backend = secret_service(collection)
    backend.set('screenplan', 'b', 'one')
    backend.set('screenplan:venv:1', 'a', 'two', '/v')
    collection.create_item('keyring', {'service': LEGACY_SERVICE, 'username': 'pikvm:1_password',
                                       'application': 'Python keyring library'}, b'old')
    collection.create_item('another app', {'service': 'screenplan', 'username': 'x'}, b'theirs')
    collection.secrets_read = 0
    assert [(e.namespace, e.name, e.comment) for e in backend.entries()] == [('screenplan', 'b', None),
                                                                            ('screenplan:venv:1', 'a', '/v')]
    assert [e.name for e in backend.entries('screenplan')] == ['b']
    assert backend.legacy_names() == ['pikvm:1_password']
    assert collection.secrets_read == 0
    assert backend.legacy_get('pikvm:1_password') == 'old'
    collection.locked = True
    assert backend.legacy_get('pikvm:1_password') is None and backend.get('screenplan', 'b') is None
    assert backend.legacy_delete('pikvm:1_password') and backend.legacy_names() == []


# --- namespaces and device passwords --------------------------------------------

def test_device_passwords_have_a_namespace_beside_the_installations():
    assert devices_namespace('screenplan') == 'screenplan:devices'
    assert devices_namespace('screenplan:0123456789abcdef') == 'screenplan:0123456789abcdef:devices'
    assert devices_namespace('screenplan:devices') == 'screenplan:devices'
    with pytest.raises(ValueError):
        devices_namespace('ScriptEngine')


def test_device_passwords_are_stored_apart_and_fall_back_to_the_old_item(tmp_path):
    keychain = MemoryKeychain()
    keychain.set(LEGACY_SERVICE, 'pikvm:old_password', 'from-phase-0')
    manager = DeviceSecretsManager(environ={'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan'}, backend=keychain)
    assert manager.get_secret('pikvm:old_password') == 'from-phase-0'
    assert manager.set_secret('pikvm:new_password', 'pw')
    assert keychain.get('screenplan:devices', 'pikvm:new_password') == 'pw'
    assert keychain.get('screenplan', 'pikvm:new_password') is None
    assert manager.get_secret('pikvm:new_password') == 'pw'
    # The new item wins over the old one.
    keychain.set('screenplan:devices', 'pikvm:old_password', 'saved-again')
    assert manager.get_secret('pikvm:old_password') == 'saved-again'
    assert manager.delete_secret('pikvm:old_password')
    assert manager.get_secret('pikvm:old_password') is None
    assert manager.parse_command('legacy-list') == {'success': True, 'command': 'legacy-list', 'names': []}


def test_device_passwords_with_no_keychain_come_from_the_directory(tmp_path):
    (tmp_path / 'pikvm:1_password').write_text('from-a-mount\n')
    environ = {'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan', 'SCREENPLAN_SECRETS_DIR': str(tmp_path)}
    manager = DeviceSecretsManager(environ=environ, backend=NoKeychain('a container'))
    assert manager.get_secret('pikvm:1_password') == 'from-a-mount'
    assert manager.get_secret('pikvm:2_password') is None
    assert manager.set_secret('pikvm:2_password', 'x') is False


# --- the move from Phase 0's items ------------------------------------------------

def test_the_move_copies_reads_back_and_keeps_the_old_items():
    keychain = MemoryKeychain()
    for name, value in (('a_password', 'one'), ('b_password', 'two'), ('c_password', 'three')):
        keychain.set(LEGACY_SERVICE, name, value)
    keychain.set('screenplan:devices', 'c_password', 'saved-again')

    extra = migrate_legacy(keychain, 'screenplan:0123456789abcdef:devices')
    assert extra['moved'] == ['a_password', 'b_password', 'c_password'] and extra['deletedOld'] == []

    main = migrate_legacy(keychain, 'screenplan:devices')
    assert main == {'namespace': 'screenplan:devices', 'moved': ['a_password', 'b_password'],
                    'kept': ['c_password'], 'failed': [], 'deletedOld': []}
    assert keychain.get('screenplan:devices', 'a_password') == 'one'
    assert keychain.get('screenplan:devices', 'c_password') == 'saved-again'
    assert keychain.items[('screenplan:devices', 'a_password')]['comment'] == 'moved from ScriptEngine'
    # Kept for a rollback to a controller from before E2.
    assert keychain.legacy_names() == ['a_password', 'b_password', 'c_password']
    assert 'one' not in json.dumps(main) and 'two' not in json.dumps(main)
    # Every start-up runs it again: nothing new to copy.
    assert migrate_legacy(keychain, 'screenplan:devices')['moved'] == []


def test_deleting_the_old_items_is_a_later_step_for_the_main_controller_only():
    keychain = MemoryKeychain()
    keychain.set(LEGACY_SERVICE, 'a_password', 'one')
    extra = migrate_legacy(keychain, 'screenplan:0123456789abcdef:devices', delete_old=True)
    assert extra['deletedOld'] == [] and keychain.legacy_names() == ['a_password']
    main = migrate_legacy(keychain, 'screenplan:devices', delete_old=True)
    assert main['moved'] == ['a_password'] and main['deletedOld'] == ['a_password']
    assert keychain.legacy_names() == [] and keychain.get('screenplan:devices', 'a_password') == 'one'


def test_a_password_changed_or_deleted_after_the_move_keeps_the_old_item_current():
    keychain = MemoryKeychain()
    keychain.set(LEGACY_SERVICE, 'a_password', 'one')
    keychain.set(LEGACY_SERVICE, 'b_password', 'two')
    migrate_legacy(keychain, 'screenplan:devices')
    manager = DeviceSecretsManager(environ={'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan'}, backend=keychain)
    assert manager.set_secret('a_password', 'changed')
    assert keychain.get('screenplan:devices', 'a_password') == 'changed'
    assert keychain.legacy_get('a_password') == 'changed'
    assert manager.delete_secret('b_password')
    assert keychain.legacy_names() == ['a_password'] and keychain.get('screenplan:devices', 'b_password') is None
    # A device added after E2 gets no old item.
    assert manager.set_secret('new_password', 'x') and keychain.legacy_names() == ['a_password']
    assert secrets_store.mirror_legacy(keychain, 'new_password', 'y') is False
    assert secrets_store.mirror_legacy(NoKeychain('none'), 'a_password', 'z') is False


def test_each_os_updates_an_old_item_in_keyrings_own_layout():
    mac = FakeMac([mac_row('ScriptEngine', 'a_password', value='one')])
    assert mac.legacy_set('a_password', 'two') and mac.legacy_get('a_password') == 'two'
    assert mac.legacy_set('missing', 'x') is False and ('ScriptEngine', 'missing') not in mac.store

    win = FakeWindows()
    win.credentials['ScriptEngine'] = ('a_password', as_keyring('one'), None)
    win.credentials['b_password@ScriptEngine'] = ('b_password', as_keyring('two'), None)
    assert win.legacy_set('a_password', 'A') and win.legacy_set('b_password', 'B')
    assert not win.legacy_set('c_password', 'C')
    assert win.written == [('ScriptEngine', 'a_password', WindowsCredentials.CRED_PERSIST_ENTERPRISE),
                           ('b_password@ScriptEngine', 'b_password', WindowsCredentials.CRED_PERSIST_ENTERPRISE)]
    assert win.legacy_get('a_password') == 'A' and win.legacy_get('b_password') == 'B'

    collection = FakeCollection()
    collection.create_item('keyring', {'service': LEGACY_SERVICE, 'username': 'a_password'}, b'one')

    def set_secret(self, value):
        self.secret = value

    FakeItem.set_secret = set_secret
    backend = secret_service(collection)
    assert backend.legacy_set('a_password', 'two') and backend.legacy_get('a_password') == 'two'
    assert backend.legacy_set('b_password', 'x') is False


class ForgetfulKeychain(MemoryKeychain):
    """Stores nothing it is given under one namespace: a write that does not read back."""

    def set(self, namespace, name, value, comment=None):
        if namespace == 'screenplan:devices':
            return
        super().set(namespace, name, value, comment)


def test_the_old_item_is_kept_when_the_new_one_does_not_read_back_or_the_old_cannot_be_read():
    keychain = ForgetfulKeychain()
    keychain.set(LEGACY_SERVICE, 'a_password', 'one')
    outcome = migrate_legacy(keychain, 'screenplan:devices')
    assert outcome['moved'] == [] and outcome['deletedOld'] == []
    assert outcome['failed'] == [{'name': 'a_password',
                                  'reason': 'the new item did not read back the same; the old one is kept'}]
    assert keychain.legacy_names() == ['a_password']

    class Denied:
        def legacy_get(self, name):
            return None

        def legacy_delete(self, name):
            raise AssertionError('never deleted')

    memory = MemoryKeychain()
    memory.set(LEGACY_SERVICE, 'a_password', 'one')
    outcome = migrate_legacy(memory, 'screenplan:devices', reader=Denied())
    assert [f['name'] for f in outcome['failed']] == ['a_password'] and memory.legacy_names() == ['a_password']
    with pytest.raises(secrets_store.KeychainUnavailable):
        migrate_legacy(NoKeychain('none here'), 'screenplan:devices')


def test_macos_bundle_reads_the_old_items_through_the_program_that_made_them(tmp_path):
    bundle = tmp_path / 'ScriptEngine'
    bundle.mkdir()
    (bundle / 'script_manager').write_text('')
    (bundle / 'device_secrets_manager').write_text('')
    backend = MemoryKeychain()
    reader = legacy_reader(backend, frozen=True, platform='darwin', executable=str(bundle / 'script_manager'))
    assert isinstance(reader, SiblingLegacyReader)
    assert reader.executable == str(bundle / 'device_secrets_manager')
    for frozen, platform in ((False, 'darwin'), (True, 'win32'), (True, 'linux')):
        assert legacy_reader(backend, frozen=frozen, platform=platform,
                             executable=str(bundle / 'script_manager')) is backend

    calls = []

    def run(argv, input=None, **kwargs):
        calls.append((argv[1:], input))
        answers = {'legacy-get': {'success': True, 'value': 'one'}, 'legacy-delete': {'success': True},
                   'legacy-set': {'success': True}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(answers[argv[1]]) + '\n', stderr='')

    backend.set(LEGACY_SERVICE, 'a_password', 'unused: read through the sibling')
    sibling = SiblingLegacyReader('/b/dsm', run=run)
    outcome = migrate_legacy(backend, 'screenplan:devices', reader=sibling)
    assert outcome['moved'] == ['a_password'] and outcome['deletedOld'] == []
    assert calls == [(['legacy-get', 'a_password'], None)]
    assert backend.get('screenplan:devices', 'a_password') == 'one'
    # While the old item is kept, its creator updates and deletes it; the value goes on stdin.
    assert secrets_store.mirror_legacy(backend, 'a_password', 'changed', reader=sibling)
    assert calls[-1] == (['legacy-set', 'a_password'], 'changed')
    assert secrets_store.mirror_legacy(backend, 'a_password', delete=True, reader=sibling)
    assert calls[-1] == (['legacy-delete', 'a_password'], None)
    calls.clear()
    migrate_legacy(backend, 'screenplan:devices', reader=sibling, delete_old=True)
    assert calls[-1] == (['legacy-delete', 'a_password'], None)


# --- the controller's provider: this host first, then the account -----------------

class FakeAPI:
    def __init__(self):
        self.requests = []

    def send_request(self, request):
        self.requests.append((request.method, request.path, request.payload))
        return {'secret': 'from-account'} if request.method == 'GET' else 'ok'


def test_a_local_secret_wins_over_the_accounts_and_is_updated_where_it_is():
    keychain = MemoryKeychain()
    api = FakeAPI()
    provider = ControllerSecretsProvider(api_client=api, local_store=SecretsStore(CONTROLLER, keychain, {}))
    assert provider.get_secret('api-key') == 'from-account' and provider.last_source == 'account'
    keychain.set('screenplan', 'api-key', 'from-host')
    assert provider.get_secret('api-key') == 'from-host' and provider.last_source == 'host'
    provider.update_secret('api-key', 'changed')
    assert keychain.get('screenplan', 'api-key') == 'changed'
    provider.update_secret('account-only', 'v')
    assert api.requests[-1] == ('POST', 'updateUserSecret', {'secretName': 'account-only', 'secretValue': 'v'})
    assert len([r for r in api.requests if r[0] == 'GET']) == 1


def test_a_controller_run_with_no_keychain_reads_the_environment_then_the_account():
    api = FakeAPI()
    environ = {'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan', 'SCREENPLAN_KEYCHAIN': 'none',
               'SCREENPLAN_SECRET_API_KEY': 'from-env'}
    provider = ControllerSecretsProvider(api_client=api, environ=environ)
    assert provider.get_secret('api-key') == 'from-env'
    assert provider.get_secret('other') == 'from-account'

    class Silent(FakeAPI):
        def send_request(self, request):
            return None

    with pytest.raises(SecretUnavailable):
        ControllerSecretsProvider(api_client=Silent(), environ=environ).get_secret('other')


# --- through the programs ------------------------------------------------------------

def run_module(module, *argv, env=None, stdin_text=None):
    environ = dict(os.environ)
    environ.update(env or {})
    return subprocess.run([sys.executable, '-m', module] + list(argv), capture_output=True, text=True,
                          input=stdin_text, env=environ, timeout=120)


def test_script_manager_answers_secrets_before_loading_the_engine(tmp_path):
    (tmp_path / 'api-key').write_text('from-dir\n')
    env = {'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:' + uuid.uuid4().hex[:16], 'SCREENPLAN_KEYCHAIN': 'none',
           'SCREENPLAN_SECRETS_DIR': str(tmp_path)}
    shown = run_module('ScriptEngine.script_manager', 'secrets', 'namespace', env=env)
    assert shown.returncode == 0, shown.stderr
    assert shown.stdout.strip() == env['SCREENPLAN_SECRETS_NAMESPACE']
    got = run_module('ScriptEngine.script_manager', 'secrets', 'get', 'api-key', env=env)
    assert got.returncode == 0 and got.stdout == 'from-dir\n'
    missing = run_module('ScriptEngine.script_manager', 'secrets', 'get', 'nope', env=env)
    assert missing.returncode == 1 and missing.stdout == '' and 'SCREENPLAN_SECRET_NOPE' in missing.stderr
    refused = run_module('ScriptEngine.script_manager', 'secrets', 'migrate', env=env)
    assert refused.returncode == 3 and 'no keychain' in refused.stderr
    listed = run_module('ScriptEngine.script_manager', 'secrets', 'set', 'x', '--stdin', env=env, stdin_text='v')
    assert listed.returncode == 3


def test_device_secrets_manager_legacy_commands_answer_json():
    env = {'SCREENPLAN_KEYCHAIN': 'none'}
    got = run_module('ScriptEngine.managers.device_secrets_manager', 'legacy-get', 'pikvm:1_password', env=env)
    assert json.loads(got.stdout) == {'success': False, 'command': 'legacy-get', 'key': 'pikvm:1_password',
                                      'value': None}
    listed = run_module('ScriptEngine.managers.device_secrets_manager', 'legacy-list', env=env)
    assert json.loads(listed.stdout)['success'] is False


# --- the real keychain ------------------------------------------------------------------

REAL_MIGRATION_SCRIPT = r'''
import json, sys
import keyring
from ScriptEngine import secrets_store
from ScriptEngine.secrets_store import (KeychainUnavailable, keychain_backend, legacy_reader, migrate_legacy,
                                        mirror_legacy)
# A service of this test's own: on Windows, keyring moves the item that holds
# the service's name, so "ScriptEngine" would touch this machine's passwords.
LEGACY_SERVICE = 'ScriptEngine-test-' + sys.argv[1]
secrets_store.LEGACY_SERVICE = LEGACY_SERVICE
secrets_store.WindowsCredentials.LEGACY_SUFFIX = '@' + LEGACY_SERVICE
names = ['e2-test-%s-%d_password' % (sys.argv[1], i) for i in range(2)]
target = 'screenplan:test:%s:devices' % sys.argv[1]
backend = keychain_backend({})
try:
    try:
        backend.entries(target)
    except KeychainUnavailable as e:
        print('UNAVAILABLE', e)
        sys.exit(77)
    # Phase 0's device_secrets_manager: keyring, service "ScriptEngine".
    for i, name in enumerate(names):
        keyring.set_password(LEGACY_SERVICE, name, 'value %d' % i)
    listed = [n for n in backend.legacy_names() if n in names]
    outcome = migrate_legacy(backend, target, legacy_reader(backend), names=names)
    kept = [keyring.get_password(LEGACY_SERVICE, n) for n in names]
    changed, rolled_back = [], []
    for value in ('changed', 'changed2', 'ge\u00e4ndert'):
        changed.append(mirror_legacy(backend, names[0], value, reader=legacy_reader(backend)))
        rolled_back.append(keyring.get_password(LEGACY_SERVICE, names[0]) == value)
    deleted = mirror_legacy(backend, names[1], delete=True, reader=legacy_reader(backend))
    print(json.dumps({
        'listed': listed, 'moved': outcome['moved'], 'deleted': outcome['deletedOld'], 'failed': outcome['failed'],
        'new': [backend.get(target, n) for n in names], 'kept': kept, 'mirrored': changed + [deleted],
        'rolled_back': rolled_back, 'gone': keyring.get_password(LEGACY_SERVICE, names[1]) is None,
    }))
finally:
    for name in names:
        for call in (lambda: backend.delete(target, name), lambda: keyring.delete_password(LEGACY_SERVICE, name)):
            try:
                call()
            except Exception:
                pass
'''


def test_the_real_keychain_copies_phase_0_items_and_keeps_them_current(tmp_path):
    from test_secrets_store import real_keychain_prefix
    prefix = real_keychain_prefix()
    if prefix is None:
        pytest.skip('no keychain to test here')
    script = tmp_path / 'real_migration.py'
    script.write_text(REAL_MIGRATION_SCRIPT, encoding='utf-8')
    env = dict(os.environ, HOME=str(tmp_path) if sys.platform.startswith('linux') else os.environ.get('HOME', ''))
    env.pop('SCREENPLAN_KEYCHAIN', None)
    if sys.platform.startswith('linux'):
        env['PYTHON_KEYRING_BACKEND'] = 'keyring.backends.SecretService.Keyring'
    tag = uuid.uuid4().hex[:10]
    completed = subprocess.run(prefix + [sys.executable, str(script), tag], env=env, capture_output=True, text=True,
                               timeout=120, cwd=str(tmp_path))
    if completed.returncode == 77:
        pytest.skip('this machine has no usable keychain: ' + completed.stdout.strip())
    assert completed.returncode == 0, completed.stderr[-3000:]
    outcome = json.loads(completed.stdout.strip().splitlines()[-1])
    names = ['e2-test-%s-%d_password' % (tag, i) for i in range(2)]
    assert outcome == {'listed': names, 'moved': names, 'deleted': [], 'failed': [],
                       'new': ['value 0', 'value 1'], 'kept': ['value 0', 'value 1'], 'mirrored': [True] * 4,
                       'rolled_back': [True] * 3, 'gone': True}


def test_other_bundle_programs_on_macos_read_device_passwords_through_script_manager(tmp_path, monkeypatch):
    from ScriptEngine.managers import device_secrets_manager as module
    bundle = tmp_path / 'ScriptEngine'
    bundle.mkdir()
    for name in ('script_manager', 'device_controller'):
        (bundle / name).write_text('')
    sibling = module.keychain_program(frozen=True, platform='darwin', executable=str(bundle / 'device_controller'))
    assert sibling == str(bundle / 'script_manager')
    assert module.keychain_program(frozen=True, platform='darwin', executable=str(bundle / 'script_manager')) is None
    assert module.keychain_program(frozen=True, platform='win32', executable=str(bundle / 'device_controller')) is None
    assert module.keychain_program(frozen=False, platform='darwin', executable=str(bundle / 'device_controller')) is None

    calls = []

    def run(argv, env=None, **kwargs):
        calls.append((argv, env[secrets_store.NAMESPACE_ENV]))
        found = argv[-1] == 'pikvm:1_password'
        return SimpleNamespace(returncode=0 if found else 1, stdout='pw\n' if found else '', stderr='')

    monkeypatch.setattr(module, 'keychain_program', lambda: sibling)
    monkeypatch.setattr(subprocess, 'run', run)
    keychain = MemoryKeychain()
    keychain.set(LEGACY_SERVICE, 'pikvm:2_password', 'old')
    manager = DeviceSecretsManager(environ={'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan'}, backend=keychain)
    assert manager.get_secret('pikvm:1_password') == 'pw'
    assert manager.get_secret('pikvm:2_password') == 'old'
    assert calls[0] == ([sibling, 'secrets', 'get', 'pikvm:1_password'], 'screenplan:devices')


def test_export_answers_json_for_the_controller():
    env = {'SCREENPLAN_SECRETS_NAMESPACE': 'screenplan:venv:' + '0' * 16, 'SCREENPLAN_KEYCHAIN': 'none'}
    refused = run_module('ScriptEngine.script_manager', 'secrets', 'export', '--to-controller', '--json', env=env)
    assert refused.returncode == 3 and refused.stdout == ''


def test_the_cli_keeps_the_old_items_and_offers_delete_old_for_later():
    help_text = run_module('ScriptEngine.cli', 'secrets', 'migrate', '--help').stdout
    assert '--delete-old' in help_text and 'later release' in help_text
    refused = run_module('ScriptEngine.cli', 'secrets', 'migrate', '--delete-old', env={'SCREENPLAN_KEYCHAIN': 'none'})
    assert refused.returncode == 3

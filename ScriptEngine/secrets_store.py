# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The local secrets store: E2's engine half (workspace plan, "Local secrets (E2)").

One item per secret in the OS keychain: service the namespace, account the
secret's name. Listing reads the keychain itself (no index file), and reads
names and last-changed times only, never values:

* macOS: the login keychain through Security.framework (``SecItemAdd``,
  ``SecItemCopyMatching``...), generic passwords;
* Windows: the Credential Manager (``CredWriteW``, ``CredEnumerateW`` with a
  ``screenplan*`` filter...), generic credentials named ``{namespace}/{name}``;
* Linux and the BSDs: the Secret Service on the session D-Bus (GNOME Keyring,
  KWallet...), through ``secretstorage``, items with the attributes
  ``application=screenplan``, ``service`` and ``username`` (the ones keyring
  uses, so keyring finds them too).

The namespace (resolve_namespace):

* ``$SCREENPLAN_SECRETS_NAMESPACE``, as given: what a controller passes to the
  runs it starts (``screenplan``, or ``screenplan:<installation id>``);
* ``$SCREENPLAN_SECRETS_PROFILE=<name>``: ``screenplan:profile:<name>``, for
  venvs that share secrets on purpose;
* the controller's bundled engine (a frozen build): ``screenplan``;
* otherwise, a pip installation: ``screenplan:venv:<id>``, the id a hash of
  the environment's path (``sys.prefix``), the path itself in each item's
  comment so the venv can be found again.

With no keychain (a container, a headless Linux host with no Secret Service)
``set`` refuses and says why; ScreenPlan keeps no secrets file of its own.
Lookups also read ``SCREENPLAN_SECRET_<NAME>`` and a directory of one file per
secret, ``$SCREENPLAN_SECRETS_DIR`` (Docker's /run/secrets, a Kubernetes
secret mount), else systemd's ``$CREDENTIALS_DIRECTORY``.
"""
import datetime
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional

NAMESPACE_PREFIX = 'screenplan'
CONTROLLER_NAMESPACE = 'screenplan'
NAMESPACE_ENV = 'SCREENPLAN_SECRETS_NAMESPACE'
PROFILE_ENV = 'SCREENPLAN_SECRETS_PROFILE'
SECRETS_DIR_ENV = 'SCREENPLAN_SECRETS_DIR'
CREDENTIALS_DIRECTORY_ENV = 'CREDENTIALS_DIRECTORY'
# SCREENPLAN_KEYCHAIN=none turns the keychain off: lookups go to the
# environment and the secrets directory only, and set refuses.
KEYCHAIN_ENV = 'SCREENPLAN_KEYCHAIN'
SECRET_ENV_PREFIX = 'SCREENPLAN_SECRET_'
APPLICATION_ATTRIBUTE = 'screenplan'

_PROFILE_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


class KeychainUnavailable(Exception):
    """There is no keychain to use here; the message says why."""


class KeychainError(Exception):
    """The keychain is there but refused an operation."""


def secret_env_name(name):
    """SCREENPLAN_SECRET_<NAME>: upper-cased, every character that is not a letter or digit as _."""
    return SECRET_ENV_PREFIX + re.sub(r'[^A-Za-z0-9]', '_', str(name)).upper()


def check_secret_name(name):
    if not isinstance(name, str) or not name or name != name.strip():
        raise ValueError('a secret name is a non-empty string with no surrounding spaces: {!r}'.format(name))
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError('a secret name has no control characters: {!r}'.format(name))
    return name


# ---------------------------------------------------------------------------
# namespaces

@dataclass(frozen=True)
class Namespace:
    """Where this process keeps its secrets."""
    name: str
    # Written to each item's comment: the venv's path for a pip installation.
    comment: Optional[str]
    # Why: 'given' ($SCREENPLAN_SECRETS_NAMESPACE), 'profile', 'bundle' or 'venv'.
    source: str


def venv_id(path):
    """A stable id for an environment's path: 16 hex digits of its SHA-256."""
    normalized = os.path.normcase(os.path.realpath(path))
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]


def check_namespace(name):
    if not isinstance(name, str) or not name.startswith(NAMESPACE_PREFIX):
        raise ValueError('a secrets namespace starts with "screenplan" (so it can be listed): {!r}'.format(name))
    if '/' in name or any(ord(c) < 32 for c in name):
        raise ValueError('a secrets namespace holds no "/" and no control characters: {!r}'.format(name))
    return name


def resolve_namespace(environ: Optional[Mapping[str, str]] = None, prefix: Optional[str] = None,
                      frozen: Optional[bool] = None) -> Namespace:
    environ = os.environ if environ is None else environ
    given = (environ.get(NAMESPACE_ENV) or '').strip()
    if given:
        return Namespace(check_namespace(given), None, 'given')
    profile = (environ.get(PROFILE_ENV) or '').strip()
    if profile:
        if not _PROFILE_PATTERN.match(profile):
            raise ValueError('{} is letters, digits, ".", "_" and "-" (at most 64): {!r}'.format(PROFILE_ENV, profile))
        return Namespace('{}:profile:{}'.format(NAMESPACE_PREFIX, profile), 'profile ' + profile, 'profile')
    frozen = getattr(sys, 'frozen', False) if frozen is None else frozen
    if frozen:
        return Namespace(CONTROLLER_NAMESPACE, None, 'bundle')
    prefix = sys.prefix if prefix is None else prefix
    return Namespace('{}:venv:{}'.format(NAMESPACE_PREFIX, venv_id(prefix)), os.path.realpath(prefix), 'venv')


@dataclass(frozen=True)
class SecretEntry:
    """One stored secret, without its value."""
    namespace: str
    name: str
    modified: Optional[datetime.datetime]
    comment: Optional[str] = None

    def to_dict(self):
        return {'namespace': self.namespace, 'name': self.name, 'comment': self.comment,
                'modified': None if self.modified is None else
                self.modified.astimezone(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')}


# ---------------------------------------------------------------------------
# keychain backends: get, set, delete, entries(namespace or None for every
# screenplan namespace), each raising KeychainUnavailable when there is none.

class NoKeychain:
    name = 'none'

    def __init__(self, reason):
        self.reason = reason

    def _refuse(self, *args, **kwargs):
        raise KeychainUnavailable(self.reason)

    get = set = delete = entries = _refuse


class MemoryKeychain:
    """A keychain in a dict, for tests."""
    name = 'memory'

    def __init__(self):
        self.items: Dict[tuple, dict] = {}

    def get(self, namespace, name):
        item = self.items.get((namespace, name))
        return None if item is None else item['value']

    def set(self, namespace, name, value, comment=None):
        self.items[(namespace, name)] = {'value': value, 'comment': comment,
                                         'modified': datetime.datetime.now(datetime.timezone.utc)}

    def delete(self, namespace, name):
        return self.items.pop((namespace, name), None) is not None

    def entries(self, namespace=None):
        return sorted((SecretEntry(ns, n, item['modified'], item['comment'])
                       for (ns, n), item in self.items.items()
                       if (ns == namespace if namespace else ns.startswith(NAMESPACE_PREFIX))),
                      key=lambda e: (e.namespace, e.name))


class SecretServiceKeychain:
    """The freedesktop Secret Service (GNOME Keyring, KWallet...), through secretstorage."""
    name = 'secret-service'

    def __init__(self):
        self._connection = None
        self._collection_object = None

    def _collection(self, unlock=False):
        if self._collection_object is None:
            try:
                import secretstorage
            except ImportError:
                raise KeychainUnavailable('the Secret Service needs the secretstorage package (pip install secretstorage)')
            try:
                self._connection = secretstorage.dbus_init()
                self._collection_object = secretstorage.get_default_collection(self._connection)
            except Exception as e:
                raise KeychainUnavailable(
                    'no Secret Service on the session D-Bus ({}: {}); a container or a headless host has none, '
                    'so use {}<NAME> or {} instead'.format(type(e).__name__, e, SECRET_ENV_PREFIX, SECRETS_DIR_ENV))
        collection = self._collection_object
        if unlock and collection.is_locked():
            # Asks the keyring's own prompt (a desktop session); True means dismissed.
            if collection.unlock():
                raise KeychainError('the keyring is locked and unlocking it was dismissed')
        return collection

    @staticmethod
    def _attributes(namespace, name=None):
        attributes = {'application': APPLICATION_ATTRIBUTE}
        if namespace is not None:
            attributes['service'] = namespace
        if name is not None:
            attributes['username'] = name
        return attributes

    def get(self, namespace, name):
        collection = self._collection()
        for item in collection.search_items(self._attributes(namespace, name)):
            if item.is_locked():
                # A run does not raise the desktop's unlock prompt: a locked
                # keyring reads as nothing, and the lookup goes on.
                return None
            return item.get_secret().decode('utf-8')
        return None

    def set(self, namespace, name, value, comment=None):
        collection = self._collection(unlock=True)
        for item in list(collection.search_items(self._attributes(namespace, name))):
            item.delete()
        attributes = self._attributes(namespace, name)
        if comment:
            attributes['comment'] = comment
        label = 'ScreenPlan secret {} ({})'.format(name, namespace)
        collection.create_item(label, attributes, value.encode('utf-8'), replace=True,
                               content_type='text/plain; charset=utf-8')

    def delete(self, namespace, name):
        collection = self._collection(unlock=True)
        found = False
        for item in list(collection.search_items(self._attributes(namespace, name))):
            item.delete()
            found = True
        return found

    def entries(self, namespace=None):
        collection = self._collection()
        out = []
        for item in collection.search_items(self._attributes(namespace)):
            attributes = item.get_attributes()
            service = attributes.get('service') or ''
            if not service.startswith(NAMESPACE_PREFIX) or 'username' not in attributes:
                continue
            try:
                modified = datetime.datetime.fromtimestamp(item.get_modified(), datetime.timezone.utc)
            except Exception:
                modified = None
            out.append(SecretEntry(service, attributes['username'], modified, attributes.get('comment')))
        return sorted(out, key=lambda e: (e.namespace, e.name))


class MacKeychain:
    """The macOS login keychain, generic passwords, through Security.framework (ctypes)."""
    name = 'macos-keychain'

    ERR_ITEM_NOT_FOUND = -25300
    ERR_DUPLICATE_ITEM = -25299
    ERR_INTERACTION_NOT_ALLOWED = -25308
    ERR_NO_KEYCHAIN = -25294
    # Seconds from 1970-01-01 to CFAbsoluteTime's epoch, 2001-01-01.
    CF_EPOCH = 978307200

    def __init__(self):
        self._cf = None

    def _load(self):
        if self._cf is not None:
            return
        import ctypes
        import ctypes.util
        try:
            security = ctypes.CDLL(ctypes.util.find_library('Security'))
            cf = ctypes.CDLL(ctypes.util.find_library('CoreFoundation'))
        except OSError as e:
            raise KeychainUnavailable('Security.framework did not load: {}'.format(e))
        c_void_p = ctypes.c_void_p
        cf.CFStringCreateWithCString.restype = c_void_p
        cf.CFStringCreateWithCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFDataCreate.restype = c_void_p
        cf.CFDataCreate.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_long]
        cf.CFDictionaryCreate.restype = c_void_p
        cf.CFDictionaryCreate.argtypes = [c_void_p, ctypes.POINTER(c_void_p), ctypes.POINTER(c_void_p), ctypes.c_long,
                                          c_void_p, c_void_p]
        cf.CFDictionaryGetValue.restype = c_void_p
        cf.CFDictionaryGetValue.argtypes = [c_void_p, c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [c_void_p]
        cf.CFArrayGetValueAtIndex.restype = c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [c_void_p, ctypes.c_long]
        cf.CFStringGetLength.restype = ctypes.c_long
        cf.CFStringGetLength.argtypes = [c_void_p]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFDataGetLength.restype = ctypes.c_long
        cf.CFDataGetLength.argtypes = [c_void_p]
        cf.CFDataGetBytePtr.restype = c_void_p
        cf.CFDataGetBytePtr.argtypes = [c_void_p]
        cf.CFDateGetAbsoluteTime.restype = ctypes.c_double
        cf.CFDateGetAbsoluteTime.argtypes = [c_void_p]
        cf.CFGetTypeID.restype = ctypes.c_ulong
        cf.CFGetTypeID.argtypes = [c_void_p]
        cf.CFStringGetTypeID.restype = ctypes.c_ulong
        cf.CFDateGetTypeID.restype = ctypes.c_ulong
        cf.CFRelease.argtypes = [c_void_p]
        for function in ('SecItemAdd', 'SecItemCopyMatching'):
            getattr(security, function).restype = ctypes.c_int32
            getattr(security, function).argtypes = [c_void_p, ctypes.POINTER(c_void_p)]
        security.SecItemUpdate.restype = ctypes.c_int32
        security.SecItemUpdate.argtypes = [c_void_p, c_void_p]
        security.SecItemDelete.restype = ctypes.c_int32
        security.SecItemDelete.argtypes = [c_void_p]

        def constant(library, symbol):
            return c_void_p.in_dll(library, symbol).value

        self._ctypes = ctypes
        self._security = security
        self.k = {name: constant(security, name) for name in (
            'kSecClass', 'kSecClassGenericPassword', 'kSecAttrService', 'kSecAttrAccount', 'kSecAttrComment',
            'kSecAttrModificationDate', 'kSecValueData', 'kSecReturnData', 'kSecReturnAttributes', 'kSecMatchLimit',
            'kSecMatchLimitOne', 'kSecMatchLimitAll')}
        self.k['kCFBooleanTrue'] = constant(cf, 'kCFBooleanTrue')
        self._key_callbacks = ctypes.addressof(ctypes.c_char.in_dll(cf, 'kCFTypeDictionaryKeyCallBacks'))
        self._value_callbacks = ctypes.addressof(ctypes.c_char.in_dll(cf, 'kCFTypeDictionaryValueCallBacks'))
        self._cf = cf

    # CoreFoundation helpers; every object made here is released by its caller.
    def _string(self, text):
        return self._cf.CFStringCreateWithCString(None, text.encode('utf-8'), 0x08000100)  # kCFStringEncodingUTF8

    def _data(self, raw):
        return self._cf.CFDataCreate(None, raw, len(raw))

    def _dictionary(self, pairs):
        ctypes = self._ctypes
        keys = (ctypes.c_void_p * len(pairs))(*[k for k, _ in pairs])
        values = (ctypes.c_void_p * len(pairs))(*[v for _, v in pairs])
        return self._cf.CFDictionaryCreate(None, keys, values, len(pairs), self._key_callbacks, self._value_callbacks)

    def _read_string(self, cf_string):
        if not cf_string or self._cf.CFGetTypeID(cf_string) != self._cf.CFStringGetTypeID():
            return None
        size = self._cf.CFStringGetLength(cf_string) * 4 + 1
        buffer = self._ctypes.create_string_buffer(size)
        if not self._cf.CFStringGetCString(cf_string, buffer, size, 0x08000100):
            return None
        return buffer.value.decode('utf-8')

    def _read_data(self, cf_data):
        length = self._cf.CFDataGetLength(cf_data)
        return self._ctypes.string_at(self._cf.CFDataGetBytePtr(cf_data), length)

    def _query(self, namespace, name, extra=()):
        made = []
        pairs = [(self.k['kSecClass'], self.k['kSecClassGenericPassword'])]
        if namespace is not None:
            made.append(self._string(namespace))
            pairs.append((self.k['kSecAttrService'], made[-1]))
        if name is not None:
            made.append(self._string(name))
            pairs.append((self.k['kSecAttrAccount'], made[-1]))
        pairs.extend(extra)
        return self._dictionary(pairs), made

    def _release(self, *objects):
        for item in objects:
            if item:
                self._cf.CFRelease(item)

    def _check(self, status, doing):
        if status in (self.ERR_INTERACTION_NOT_ALLOWED, self.ERR_NO_KEYCHAIN):
            raise KeychainUnavailable('the macOS keychain cannot be used here (OSStatus {} while {}): '
                                      'a locked or missing login keychain, as over SSH'.format(status, doing))
        if status != 0:
            raise KeychainError('the macOS keychain refused {} (OSStatus {})'.format(doing, status))

    def get(self, namespace, name):
        self._load()
        query, made = self._query(namespace, name, [(self.k['kSecReturnData'], self.k['kCFBooleanTrue']),
                                                    (self.k['kSecMatchLimit'], self.k['kSecMatchLimitOne'])])
        result = self._ctypes.c_void_p()
        try:
            status = self._security.SecItemCopyMatching(query, self._ctypes.byref(result))
            if status == self.ERR_ITEM_NOT_FOUND:
                return None
            self._check(status, 'reading {}'.format(name))
            return self._read_data(result.value).decode('utf-8')
        finally:
            self._release(query, result.value, *made)

    def set(self, namespace, name, value, comment=None):
        self._load()
        data = self._data(value.encode('utf-8'))
        comment_string = self._string(comment) if comment else None
        attributes = [(self.k['kSecValueData'], data)]
        if comment_string:
            attributes.append((self.k['kSecAttrComment'], comment_string))
        query, made = self._query(namespace, name, attributes)
        try:
            status = self._security.SecItemAdd(query, None)
            if status == self.ERR_DUPLICATE_ITEM:
                match, match_made = self._query(namespace, name)
                update = self._dictionary(attributes)
                try:
                    status = self._security.SecItemUpdate(match, update)
                finally:
                    self._release(match, update, *match_made)
            self._check(status, 'storing {}'.format(name))
        finally:
            self._release(query, data, comment_string, *made)

    def delete(self, namespace, name):
        self._load()
        query, made = self._query(namespace, name)
        try:
            status = self._security.SecItemDelete(query)
            if status == self.ERR_ITEM_NOT_FOUND:
                return False
            self._check(status, 'deleting {}'.format(name))
            return True
        finally:
            self._release(query, *made)

    def entries(self, namespace=None):
        self._load()
        # Attributes only (no kSecReturnData): reading them asks nothing and
        # reads no value.
        query, made = self._query(namespace, None, [(self.k['kSecReturnAttributes'], self.k['kCFBooleanTrue']),
                                                    (self.k['kSecMatchLimit'], self.k['kSecMatchLimitAll'])])
        result = self._ctypes.c_void_p()
        out = []
        try:
            status = self._security.SecItemCopyMatching(query, self._ctypes.byref(result))
            if status == self.ERR_ITEM_NOT_FOUND:
                return []
            self._check(status, 'listing secrets')
            for index in range(self._cf.CFArrayGetCount(result.value)):
                item = self._cf.CFArrayGetValueAtIndex(result.value, index)
                get = lambda key: self._cf.CFDictionaryGetValue(item, self.k[key])  # noqa: E731
                service = self._read_string(get('kSecAttrService')) or ''
                account = self._read_string(get('kSecAttrAccount'))
                if not service.startswith(NAMESPACE_PREFIX) or account is None:
                    continue
                date = get('kSecAttrModificationDate')
                modified = None
                if date and self._cf.CFGetTypeID(date) == self._cf.CFDateGetTypeID():
                    modified = datetime.datetime.fromtimestamp(
                        self._cf.CFDateGetAbsoluteTime(date) + self.CF_EPOCH, datetime.timezone.utc)
                out.append(SecretEntry(service, account, modified, self._read_string(get('kSecAttrComment'))))
        finally:
            self._release(query, result.value, *made)
        return sorted(out, key=lambda e: (e.namespace, e.name))


class WindowsCredentials:
    """The Windows Credential Manager, generic credentials named {namespace}/{name} (ctypes)."""
    name = 'windows-credentials'

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168
    ERROR_NO_SUCH_LOGON_SESSION = 1312
    MAX_BLOB = 5 * 512

    def __init__(self):
        self._advapi = None

    def _load(self):
        if self._advapi is not None:
            return
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [('dwLowDateTime', wintypes.DWORD), ('dwHighDateTime', wintypes.DWORD)]

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD), ('TargetName', wintypes.LPWSTR),
                        ('Comment', wintypes.LPWSTR), ('LastWritten', FILETIME),
                        ('CredentialBlobSize', wintypes.DWORD), ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)),
                        ('Persist', wintypes.DWORD), ('AttributeCount', wintypes.DWORD),
                        ('Attributes', ctypes.c_void_p), ('TargetAlias', wintypes.LPWSTR),
                        ('UserName', wintypes.LPWSTR)]

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        pcred = ctypes.POINTER(CREDENTIAL)
        advapi.CredWriteW.argtypes = [pcred, wintypes.DWORD]
        advapi.CredWriteW.restype = wintypes.BOOL
        advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(pcred)]
        advapi.CredReadW.restype = wintypes.BOOL
        advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        advapi.CredDeleteW.restype = wintypes.BOOL
        advapi.CredEnumerateW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                          ctypes.POINTER(ctypes.POINTER(pcred))]
        advapi.CredEnumerateW.restype = wintypes.BOOL
        advapi.CredFree.argtypes = [ctypes.c_void_p]
        advapi.CredFree.restype = None
        self._ctypes, self._CREDENTIAL, self._pcred = ctypes, CREDENTIAL, pcred
        self._advapi = advapi

    @staticmethod
    def target(namespace, name):
        return '{}/{}'.format(namespace, name)

    def _fail(self, doing):
        error = self._ctypes.get_last_error()
        if error == self.ERROR_NO_SUCH_LOGON_SESSION:
            raise KeychainUnavailable('the Credential Manager needs a logon session (error 1312 while {}): '
                                      'a service account or a network logon has none'.format(doing))
        raise KeychainError('the Credential Manager refused {} (error {})'.format(doing, error))

    def get(self, namespace, name):
        self._load()
        credential = self._pcred()
        if not self._advapi.CredReadW(self.target(namespace, name), self.CRED_TYPE_GENERIC, 0,
                                      self._ctypes.byref(credential)):
            if self._ctypes.get_last_error() == self.ERROR_NOT_FOUND:
                return None
            self._fail('reading {}'.format(name))
        try:
            c = credential.contents
            return self._ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode('utf-8')
        finally:
            self._advapi.CredFree(credential)

    def set(self, namespace, name, value, comment=None):
        self._load()
        raw = value.encode('utf-8')
        if len(raw) > self.MAX_BLOB:
            raise KeychainError('the Credential Manager holds at most {} bytes a secret; {} is {}'.format(
                self.MAX_BLOB, name, len(raw)))
        ctypes = self._ctypes
        blob = (ctypes.c_ubyte * max(len(raw), 1)).from_buffer_copy(raw or b'\0')
        credential = self._CREDENTIAL()
        credential.Type = self.CRED_TYPE_GENERIC
        credential.TargetName = self.target(namespace, name)
        credential.Comment = comment
        credential.CredentialBlobSize = len(raw)
        credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
        credential.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        credential.UserName = name
        if not self._advapi.CredWriteW(ctypes.byref(credential), 0):
            self._fail('storing {}'.format(name))

    def delete(self, namespace, name):
        self._load()
        if not self._advapi.CredDeleteW(self.target(namespace, name), self.CRED_TYPE_GENERIC, 0):
            if self._ctypes.get_last_error() == self.ERROR_NOT_FOUND:
                return False
            self._fail('deleting {}'.format(name))
        return True

    def entries(self, namespace=None):
        self._load()
        ctypes = self._ctypes
        from ctypes import wintypes
        count = wintypes.DWORD()
        credentials = ctypes.POINTER(self._pcred)()
        pattern = (namespace + '/*') if namespace else (NAMESPACE_PREFIX + '*')
        if not self._advapi.CredEnumerateW(pattern, 0, ctypes.byref(count), ctypes.byref(credentials)):
            if ctypes.get_last_error() == self.ERROR_NOT_FOUND:
                return []
            self._fail('listing secrets')
        out = []
        try:
            for index in range(count.value):
                c = credentials[index].contents
                if c.Type != self.CRED_TYPE_GENERIC or not c.TargetName:
                    continue
                service, slash, rest = c.TargetName.partition('/')
                if not slash or not service.startswith(NAMESPACE_PREFIX):
                    continue
                ticks = (c.LastWritten.dwHighDateTime << 32) | c.LastWritten.dwLowDateTime
                # FILETIME: 100 ns ticks since 1601-01-01.
                modified = datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc) + \
                    datetime.timedelta(microseconds=ticks // 10)
                out.append(SecretEntry(service, c.UserName or rest, modified, c.Comment))
        finally:
            self._advapi.CredFree(credentials)
        return sorted(out, key=lambda e: (e.namespace, e.name))


def keychain_backend(environ: Optional[Mapping[str, str]] = None, platform: Optional[str] = None):
    """This machine's keychain backend (it may still raise KeychainUnavailable when used)."""
    environ = os.environ if environ is None else environ
    if (environ.get(KEYCHAIN_ENV) or '').strip().lower() in ('none', 'off', '0'):
        return NoKeychain('the keychain is turned off ({}={})'.format(KEYCHAIN_ENV, environ.get(KEYCHAIN_ENV)))
    platform = sys.platform if platform is None else platform
    if platform == 'darwin':
        return MacKeychain()
    if platform == 'win32':
        return WindowsCredentials()
    return SecretServiceKeychain()


# ---------------------------------------------------------------------------
# lookups outside the keychain

def secrets_directory(environ: Optional[Mapping[str, str]] = None):
    """$SCREENPLAN_SECRETS_DIR, else systemd's $CREDENTIALS_DIRECTORY, else None."""
    environ = os.environ if environ is None else environ
    return environ.get(SECRETS_DIR_ENV) or environ.get(CREDENTIALS_DIRECTORY_ENV) or None


def read_secret_file(directory, name):
    """The secret `name` from a directory of one file per secret, or None.

    The file is the secret's name exactly; a name that is not a plain file
    name (a separator, "..") is never looked up. One trailing newline is
    dropped (a file written with echo)."""
    if not directory or not name or name in ('.', '..') or '/' in name or '\\' in name or '\0' in name:
        return None
    path = os.path.join(directory, name)
    try:
        with open(path, 'rb') as secret_file:
            raw = secret_file.read()
    except OSError:
        return None
    text = raw.decode('utf-8')
    if text.endswith('\r\n'):
        return text[:-2]
    if text.endswith('\n'):
        return text[:-1]
    return text


class SecretsStore:
    """The keychain in this process's namespace, plus the environment and the secrets directory."""

    def __init__(self, namespace: Optional[Namespace] = None, backend=None, environ: Optional[Mapping[str, str]] = None):
        self.environ = os.environ if environ is None else environ
        self.namespace = namespace if namespace is not None else resolve_namespace(self.environ)
        self.backend = backend if backend is not None else keychain_backend(self.environ)

    # A secret's value: the keychain, then SCREENPLAN_SECRET_<NAME>, then the
    # secrets directory. Answers (value, where) or (None, reasons).
    def lookup(self, name):
        reasons = []
        try:
            value = self.backend.get(self.namespace.name, name)
            if value is not None:
                return value, 'keychain'
            reasons.append('not in the keychain (namespace {})'.format(self.namespace.name))
        except (KeychainUnavailable, KeychainError) as e:
            reasons.append('no keychain: {}'.format(e))
        except Exception as e:  # a backend that fails in a way of its own
            reasons.append('the keychain failed: {}: {}'.format(type(e).__name__, e))
        env_name = secret_env_name(name)
        if env_name in self.environ:
            return self.environ[env_name], 'environment'
        reasons.append('${} is not set'.format(env_name))
        directory = secrets_directory(self.environ)
        if directory:
            value = read_secret_file(directory, name)
            if value is not None:
                return value, 'directory'
            reasons.append('no file {!r} in {}'.format(name, directory))
        else:
            reasons.append('${} is not set'.format(SECRETS_DIR_ENV))
        return None, reasons

    def set(self, name, value):
        check_secret_name(name)
        if not isinstance(value, str):
            raise TypeError('a secret value is a string')
        self.backend.set(self.namespace.name, name, value, self.namespace.comment)

    def delete(self, name):
        check_secret_name(name)
        return self.backend.delete(self.namespace.name, name)

    def entries(self, all_namespaces=False) -> List[SecretEntry]:
        return self.backend.entries(None if all_namespaces else self.namespace.name)

    def export_to(self, target_namespace, overwrite=False, dry_run=False):
        """Copy every secret of this namespace into target_namespace (the
        controller's): answers {'copied': [...], 'skipped': [...]}, names only."""
        check_namespace(target_namespace)
        if target_namespace == self.namespace.name:
            raise ValueError('the target namespace is this one ({})'.format(target_namespace))
        existing = {e.name for e in self.backend.entries(target_namespace)}
        copied, skipped = [], []
        for entry in self.backend.entries(self.namespace.name):
            if entry.name in existing and not overwrite:
                skipped.append(entry.name)
                continue
            if not dry_run:
                value = self.backend.get(self.namespace.name, entry.name)
                if value is None:
                    skipped.append(entry.name)
                    continue
                comment = 'copied from {}'.format(self.namespace.comment or self.namespace.name)
                self.backend.set(target_namespace, entry.name, value, comment)
            copied.append(entry.name)
        return {'copied': copied, 'skipped': skipped}

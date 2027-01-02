# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""u2.apk pushed whole on a fresh phone (the combined test's fault 4).

The fake phone below speaks adb's sync protocol, and its socket cuts any
write over SHORT_WRITE bytes short, as a send under a time limit can: it
writes part and says how much. adbutils 2.12's push (send, never the rest)
then loses bytes and the phone refuses the file; the plugin's own push
(sendall) gets every byte there, and the phone's copy is checked by size and
MD5 before uiautomator2 connects."""
import hashlib
import struct
import types
from collections import namedtuple

import pytest

from screenplan_accessibility import AccessibilityLocate, android

SHORT_WRITE = 1000
APK = bytes(range(256)) * 700  # 179,200 bytes, many DATA frames
PATH = '/data/local/tmp/u2.apk'

FileInfo = namedtuple('FileInfo', 'mode size mtime path')


class FakePhone:
    """adbd's files and the shell commands the push uses."""

    def __init__(self, md5sum=True):
        self.files = {}
        self.md5sum = md5sum
        self.pushes = 0
        self.shell_calls = []

    # adbutils.AdbDevice's surface
    def open_transport(self, command=None, timeout=None):
        return FakeConnection(self)

    @property
    def sync(self):
        phone = self

        class _Sync:
            def stat(self, path):
                if path not in phone.files:
                    return FileInfo(0, 0, None, path)
                return FileInfo(0o100644, len(phone.files[path]), 1, path)

        return _Sync()

    def shell(self, args, timeout=None):
        self.shell_calls.append(list(args))
        if args[0] == 'md5sum':
            if not self.md5sum:
                return '/system/bin/sh: md5sum: not found'
            return '{}  {}'.format(hashlib.md5(self.files[args[1]]).hexdigest(), args[1])
        if args[:2] == ['rm', '-rf']:
            self.files.pop(args[2], None)
        return ''


class FakeSocket:
    def __init__(self, connection):
        self.connection = connection

    def send(self, data):
        written = bytes(data[:SHORT_WRITE])
        self.connection.receive(written)
        return len(written)

    def sendall(self, data):
        view = memoryview(bytes(data))
        while view:
            view = view[self.send(view):]

    def recv(self, n):
        out, self.connection.outbox = self.connection.outbox[:n], self.connection.outbox[n:]
        return out


class FakeConnection:
    """One adb connection: the host's `sync:` and then the sync frames."""

    def __init__(self, phone):
        self.phone = phone
        self.conn = FakeSocket(self)
        self.inbox = b''
        self.outbox = b''
        self.state = 'host'
        self.target = None
        self.data = b''

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    # adbutils.AdbConnection's helpers, as adbutils writes them (send, not sendall)
    def send_command(self, cmd):
        raw = cmd.encode('utf-8')
        self.conn.send('{:04x}'.format(len(raw)).encode('utf-8') + raw)

    def read(self, n):
        return self.conn.recv(n)

    def read_string(self, n):
        return self.read(n).decode('utf-8', errors='replace')

    def check_okay(self):
        assert self.read(4) == b'OKAY'

    def fail(self, message):
        raw = message.encode('utf-8')
        self.outbox += b'FAIL' + struct.pack('<I', len(raw)) + raw
        self.state = 'failed'

    def receive(self, data):
        self.inbox += data
        while self.state != 'failed':
            if self.state == 'host':
                if len(self.inbox) < 4 or len(self.inbox) < 4 + int(self.inbox[:4], 16):
                    return
                length = int(self.inbox[:4], 16)
                command, self.inbox = self.inbox[4:4 + length], self.inbox[4 + length:]
                assert command == b'sync:'
                self.outbox += b'OKAY'
                self.state = 'sync'
            elif len(self.inbox) < 8:
                return
            else:
                frame_id, length = self.inbox[:4], struct.unpack('<I', self.inbox[4:8])[0]
                if self.state == 'sync' and frame_id == b'SEND':
                    if len(self.inbox) < 8 + length:
                        return
                    self.target = self.inbox[8:8 + length].decode('utf-8').rsplit(',', 1)[0]
                    self.inbox = self.inbox[8 + length:]
                    self.state = 'send'
                elif self.state == 'send' and frame_id == b'DATA':
                    if length > 64 * 1024:
                        return self.fail('DATA frame of {} bytes'.format(length))
                    if len(self.inbox) < 8 + length:
                        return
                    self.data += self.inbox[8:8 + length]
                    self.inbox = self.inbox[8 + length:]
                elif self.state == 'send' and frame_id == b'DONE':
                    self.inbox = self.inbox[8:]
                    self.phone.files[self.target] = self.data
                    self.phone.pushes += 1
                    self.outbox += b'OKAY' + struct.pack('<I', 0)
                    self.state = 'sync'
                else:
                    return self.fail('unexpected frame {!r}'.format(frame_id))


def test_the_fake_phone_cuts_adbutils_push_short():
    """The fault itself: adbutils' push, which writes with send, loses bytes on this socket."""
    sync_module = pytest.importorskip('adbutils.sync')
    phone = FakePhone()
    with pytest.raises(Exception):
        sync_module.Sync(phone)._push_file(APK, PATH, check=True)
    assert phone.files.get(PATH) != APK


def test_a_fresh_phone_gets_the_whole_file_and_it_is_checked():
    phone = FakePhone()
    assert android.push_server_apk(phone, APK, PATH) == 'pushed'
    assert phone.files[PATH] == APK
    assert ['md5sum', PATH] in phone.shell_calls
    # Once there, it is not pushed again.
    assert android.push_server_apk(phone, APK, PATH) == 'present'
    assert phone.pushes == 1


def test_a_corrupt_copy_of_the_same_size_is_replaced():
    phone = FakePhone()
    phone.files[PATH] = b'\0' * len(APK)
    assert android.push_server_apk(phone, APK, PATH) == 'pushed'
    assert phone.files[PATH] == APK
    assert ['rm', '-rf', PATH] in phone.shell_calls


def test_a_cut_short_copy_is_replaced_and_a_phone_without_md5sum_is_checked_by_size():
    phone = FakePhone(md5sum=False)
    phone.files[PATH] = APK[:5000]
    assert android.push_server_apk(phone, APK, PATH) == 'pushed'
    assert phone.files[PATH] == APK


def test_a_push_the_phone_refuses_is_an_error_naming_the_path():
    class Refusing(FakePhone):
        def open_transport(self, command=None, timeout=None):
            connection = FakeConnection(self)
            original = connection.receive

            def receive(data):
                original(data)
                if connection.state == 'send':
                    connection.fail('Permission denied')
            connection.receive = receive
            return connection

    with pytest.raises(android.AndroidUnavailable, match=r'pushing u2\.apk to /data/local/tmp/u2\.apk failed: Permission denied'):
        android.push_server_apk(Refusing(), APK, PATH)


def test_connect_pushes_the_apk_before_uiautomator2_connects(monkeypatch):
    order = []
    monkeypatch.setattr(android, 'ensure_server_apk', lambda serial, log=None: order.append(('push', serial)))

    class FakeU2:
        @staticmethod
        def connect(serial):
            order.append(('connect', serial))
            return object()

    monkeypatch.setattr(android, '_u2', lambda: FakeU2)
    android.forget()
    try:
        android.connect('emulator-5554')
        android.connect('emulator-5554')
    finally:
        android.forget()
    assert order == [('push', 'emulator-5554'), ('connect', 'emulator-5554')]


def test_ensure_server_apk_pushes_uiautomator2s_own_apk(monkeypatch):
    pytest.importorskip('uiautomator2')
    phone = FakePhone()
    monkeypatch.setattr(android, '_adb_device', lambda serial: phone)
    monkeypatch.delenv('U2_APK_PATH', raising=False)
    shipped = android._server_apk_bytes()
    assert shipped and shipped[:2] == b'PK'
    assert android.ensure_server_apk('emulator-5554') == 'pushed'
    assert phone.files[PATH] == shipped


def test_the_run_log_says_whether_the_apk_was_pushed_and_its_size(monkeypatch):
    """Through the action itself, which finds no element here."""
    phone, lines = FakePhone(), []
    u2 = types.SimpleNamespace(connect=lambda serial: types.SimpleNamespace(
        dump_hierarchy=lambda compressed: '<hierarchy rotation="0" />'))
    monkeypatch.setattr(android, '_u2', lambda: u2)
    monkeypatch.setattr(android, '_adb_device', lambda serial: phone)
    monkeypatch.setattr(android, '_server_apk_bytes', lambda: APK)
    monkeypatch.setattr(android, '_apk_path_on_phone', lambda: PATH)
    device = types.SimpleNamespace(kind='adb', serial='emulator-5554')
    context = types.SimpleNamespace(device=lambda: device, log=lines.append, timeout_seconds=None)
    for _ in range(2):
        android.forget()
        try:
            AccessibilityLocate().run({'text': 'Login'}, context)
            AccessibilityLocate().run({'text': 'Login'}, context)  # the same connection: nothing to say
        finally:
            android.forget()
    assert [line for line in lines if 'u2.apk' in line] == [
        'pushed u2.apk to the phone at /data/local/tmp/u2.apk (179200 bytes)',
        'u2.apk is already on the phone at /data/local/tmp/u2.apk (179200 bytes), not pushed',
    ]

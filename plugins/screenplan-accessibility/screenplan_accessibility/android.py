# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Android's accessibility tree through uiautomator2 (the [android] extra, MIT).

uiautomator2 runs a small server on the phone and answers the window
hierarchy as uiautomator XML, over the same adb the engine uses (it finds the
phone by its adb serial through the adb server on 127.0.0.1:5037). The first
connection to a phone installs that server's APK, which takes a few seconds.

The APK (u2.apk) is pushed here, before uiautomator2 connects, rather than
by uiautomator2. uiautomator2 3.17 pushes it through adbutils' sync push
(adbutils 2.12, the newest), which writes each chunk with `socket.send`, and
uiautomator2 puts a time limit on that socket. A send under a time limit can
write part of a chunk and say so, and adbutils does not write the rest, so
the adb stream loses bytes: on a fresh phone the push failed ("failed to push
u2.apk ... set U2_APK_PATH") or left a corrupt file. `push_server_apk` writes
the same sync protocol with `sendall`, checks the file on the phone by size
and MD5, and only then lets uiautomator2 connect: uiautomator2 skips its own
push when the phone's file has the APK's size. Nothing in either library is
patched.
"""
import hashlib
import io
import os
import posixpath
import stat
import struct
import threading
import time

from . import tree

# The phone's copy of u2.apk, where uiautomator2 looks for it (its core.DEFAULT_APK_PATH and U2_APK_PATH).
DEFAULT_APK_PATH = '/data/local/tmp/u2.apk'
PUSH_TIMEOUT_SECONDS = 60
CHUNK = 64 * 1024 - 8  # a sync DATA frame holds at most 64 KiB

_connections = {}
_lock = threading.Lock()


class AndroidUnavailable(Exception):
    pass


def _u2():
    try:
        import uiautomator2
    except ImportError as e:
        raise AndroidUnavailable(
            'uiautomator2 is not installed: pip install "screenplan-accessibility[android]"') from e
    return uiautomator2


def _apk_path_on_phone():
    try:
        from uiautomator2.core import get_apk_path
        return get_apk_path()
    except ImportError:  # an older uiautomator2
        return os.environ.get('U2_APK_PATH') or DEFAULT_APK_PATH


def _server_apk_bytes():
    """The u2.apk uiautomator2 ships (uiautomator2/assets/u2.apk), or None for a uiautomator2 without one."""
    try:
        from uiautomator2.utils import with_package_resource
    except ImportError:
        return None
    try:
        with with_package_resource('assets/u2.apk') as apk_path:
            with open(str(apk_path), 'rb') as apk:
                return apk.read()
    except (FileNotFoundError, OSError):
        return None


def _read_exact(connection, n):
    data = connection.read(n)
    if len(data) < n:
        raise AndroidUnavailable('the adb server closed the connection during the push')
    return data


def _okay(connection, what):
    status = _read_exact(connection, 4)
    if status == b'OKAY':
        return
    if status == b'FAIL':
        try:
            message = connection.read(int(_read_exact(connection, 4).decode('ascii'), 16)).decode('utf-8', 'replace')
        except ValueError:
            message = ''
        raise AndroidUnavailable('{} failed: {}'.format(what, message or 'FAIL'))
    raise AndroidUnavailable('{}: the adb server answered {!r}'.format(what, status))


def _sync_push(device, data, remote_path, mode=0o644):
    """`data` to `remote_path` on the phone through adb's sync protocol, every
    byte written (`sendall`). `device` is adbutils' AdbDevice:
    open_transport() gives a connection to the phone's adbd."""
    with device.open_transport(timeout=PUSH_TIMEOUT_SECONDS) as connection:
        sock = connection.conn
        command = b'sync:'
        sock.sendall('{:04x}'.format(len(command)).encode('ascii') + command)
        _okay(connection, 'adb sync')
        header = '{},{}'.format(remote_path, stat.S_IFREG | mode).encode('utf-8')
        sock.sendall(b'SEND' + struct.pack('<I', len(header)) + header)
        source = io.BytesIO(data)
        while True:
            chunk = source.read(CHUNK)
            if not chunk:
                break
            sock.sendall(b'DATA' + struct.pack('<I', len(chunk)) + chunk)
        sock.sendall(b'DONE' + struct.pack('<I', int(time.time())))
        status = _read_exact(connection, 4)
        if status != b'OKAY':
            length = struct.unpack('<I', _read_exact(connection, 4))[0] if status == b'FAIL' else 0
            message = connection.read(length).decode('utf-8', 'replace') if length else ''
            raise AndroidUnavailable('pushing u2.apk to {} failed: {}'.format(remote_path, message or status))


def _phone_file(device, remote_path):
    """(size, md5) of the phone's file, (None, None) when there is none. md5 is
    None when the phone has no md5sum (then the size is the check)."""
    info = device.sync.stat(remote_path)
    if info.mtime is None and not info.size:
        return None, None
    if info.mode & stat.S_IFDIR:
        return 'dir', None
    out = device.shell(['md5sum', remote_path], timeout=PUSH_TIMEOUT_SECONDS)
    digest = str(out or '').strip().split(' ')[0].lower()
    return info.size, digest if len(digest) == 32 and all(c in '0123456789abcdef' for c in digest) else None


def push_server_apk(device, data, remote_path, log=None):
    """Makes the phone's `remote_path` hold `data` (u2.apk), pushing it whole
    only when it does not already; checks it after, and says which to `log`.
    Answers 'present' or 'pushed', or raises AndroidUnavailable."""
    log = log or (lambda *parts, **_: None)
    want = hashlib.md5(data).hexdigest()
    size, digest = _phone_file(device, remote_path)
    if size == len(data) and digest in (want, None):
        log('u2.apk is already on the phone at {} ({} bytes), not pushed'.format(remote_path, size))
        return 'present'
    if size is not None:
        # A half-pushed file (or a directory) at the path: the phone refuses a SEND over some of them.
        device.shell(['rm', '-rf', remote_path], timeout=PUSH_TIMEOUT_SECONDS)
    parent = posixpath.dirname(remote_path)
    if parent:
        device.shell(['mkdir', '-p', parent], timeout=PUSH_TIMEOUT_SECONDS)
    _sync_push(device, data, remote_path)
    size, digest = _phone_file(device, remote_path)
    if size != len(data) or digest not in (want, None):
        raise AndroidUnavailable('u2.apk on the phone at {} is not the file pushed ({} bytes, md5 {}; expected {} bytes, md5 {})'.format(
            remote_path, size, digest, len(data), want))
    log('pushed u2.apk to the phone at {} ({} bytes)'.format(remote_path, size))
    return 'pushed'


def _adb_device(serial):
    import adbutils
    return adbutils.adb.device(serial)


def ensure_server_apk(serial, log=None):
    """u2.apk on the phone, whole, before uiautomator2 connects (see the module's docstring)."""
    data = _server_apk_bytes()
    if data is None:
        return None  # an older uiautomator2 that installs its server another way
    return push_server_apk(_adb_device(serial), data, _apk_path_on_phone(), log)


def connect(serial, log=None):
    """uiautomator2's device for an adb serial, kept for the process. `log` is a
    plugin context's log."""
    if not serial:
        raise AndroidUnavailable('the device has no adb serial')
    with _lock:
        device = _connections.get(serial)
        if device is None:
            u2 = _u2()
            ensure_server_apk(serial, log)
            device = _connections[serial] = u2.connect(serial)
        return device


def dump(serial, log=None):
    """The phone's current window hierarchy, as uiautomator XML."""
    device = connect(serial, log)
    try:
        return device.dump_hierarchy(compressed=False)
    except TypeError:  # an older uiautomator2 without the keyword
        return device.dump_hierarchy()


def load(serial, log=None):
    return tree.from_uiautomator_xml(dump(serial, log))


def forget(serial=None):
    with _lock:
        if serial is None:
            _connections.clear()
        else:
            _connections.pop(serial, None)

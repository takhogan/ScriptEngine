# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A saved adb address whose port has no device: which other ports are tried."""

import pytest

from ScriptEngine.managers.adb_device_manager import ADBDeviceManager


def manager(ip, port, live):
    adb = ADBDeviceManager.__new__(ADBDeviceManager)
    adb.adb_serial, adb.auto_detect_adb_port, adb.emulator_type = None, True, 'adb'
    adb.adb_ip, adb.adb_port, adb.device_name = ip, port, None
    adb.tried = []

    def test_port(device_ip, tried):
        adb.tried.append(str(tried))
        return str(tried) if str(tried) == live else None
    adb._test_adb_port = test_port
    adb._find_mdns_ports = lambda device_ip: []
    adb._scan_open_ports = lambda *args: []
    return adb


@pytest.mark.parametrize('ip', ['127.0.0.1', 'localhost', '::1'])
def test_a_port_of_this_machine_is_never_another_ports_device(ip):
    adb = manager(ip, '5999', live='5555')
    with pytest.raises(Exception, match='no device on .*:5999'):
        adb.detect_adb_port()
    assert adb.tried == ['5999']


@pytest.mark.parametrize('ip, port', [('192.168.1.20', '37001'), ('127.0.0.1', 'auto')])
def test_a_phones_changed_port_and_auto_are_still_searched(ip, port):
    adb = manager(ip, port, live='5555')
    adb.detect_adb_port()
    assert adb.full_ip == ip + ':5555'

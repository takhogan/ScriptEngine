# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Errors that mean the run's device is not there to use."""


class DeviceUnavailableError(Exception):
    """A slot the run did not bind, a device the host does not know, or one
    that is not attached. run-result.json reports it as DEVICE_UNAVAILABLE."""


# Device types whose driver is an optional extra, and the GPL licence it
# carries (NOTICE): installing the extra is the user's choice.
DEVICE_EXTRAS = {
    'ios': ('pymobiledevice3', 'iOS needs pip install screenplan[ios] (GPL-3.0)'),
    'pikvm': ('pikvm_lib', 'PiKVM needs pip install screenplan[pikvm] (GPL-3.0)'),
    'kvm': ('pikvm_lib', 'PiKVM needs pip install screenplan[pikvm] (GPL-3.0)'),
}


class MissingDeviceExtraError(DeviceUnavailableError):
    """A device whose driver is an extra that is not installed."""


def require_device_extra(device_type_or_value):
    """Raises MissingDeviceExtraError when the driver for a device type (ios,
    kvm) or a device value (ios:UDID, pikvm:NAME) is not installed."""
    import importlib.util
    kind = str(device_type_or_value).split(':', 1)[0]
    if kind not in DEVICE_EXTRAS:
        return
    module, message = DEVICE_EXTRAS[kind]
    if module == 'pikvm_lib':
        # The manager imports pikvm_lib if it is there (and tests put a fake
        # in its place), so ask the manager rather than the import system.
        from ScriptEngine.managers import pikvm_device_manager
        if pikvm_device_manager.PiKVM is None:
            raise MissingDeviceExtraError(message)
        return
    if importlib.util.find_spec(module) is None:
        raise MissingDeviceExtraError(message)

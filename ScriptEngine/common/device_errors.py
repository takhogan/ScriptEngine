# SPDX-License-Identifier: Apache-2.0
"""Errors that mean the run's device is not there to use."""


class DeviceUnavailableError(Exception):
    """A slot the run did not bind, a device the host does not know, or one
    that is not attached. run-result.json reports it as DEVICE_UNAVAILABLE."""

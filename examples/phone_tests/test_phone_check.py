# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The real-phone check through pytest-screenplan:

    pytest examples/phone_tests --screenplan-device phone0=adb:SERIAL
"""


def test_the_phone_answers(screenplan_device):
    width, height = screenplan_device.size
    assert width > 0 and height > 0
    assert screenplan_device.screenshot().shape[:2] == (height, width)


def test_phone_check_passes(run_script):
    result = run_script('../PhoneCheck')
    assert result.passed, result.summary()
    assert result.outputs == {'checked': True}

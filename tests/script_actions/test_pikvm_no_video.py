# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A PiKVM whose target sends no video answers its no-video frame within a
second or two, as a screen a script can detect and branch on, instead of
waiting 30 s and failing the detect.

A PC at a BitLocker pre-boot PIN prompt sends no HDMI signal and powers itself
off within about a minute; three 30 s waits left no time to type the PIN.
Nothing here talks to a PiKVM: fake_pikvm stands in for pikvm_lib and kvmd.
"""

import pytest

import ScriptEngine.managers.pikvm_device_manager as pikvm_mod
from ScriptEngine.managers.pikvm_device_manager import (
    STREAMER_WARMUP_SECONDS,
    PiKVMDeviceManager,
)

from fake_pikvm import LIVE_FILL, NO_VIDEO_SIZE, FakeClock, install, is_no_video_frame


@pytest.fixture(autouse=True, scope='module')
def logger_writes_somewhere(tmp_path_factory):
    from ScriptEngine.common.logging.script_logger import ScriptLogger

    logger = ScriptLogger()
    logger.set_log_file_path(str(tmp_path_factory.mktemp('pikvm-logs') / 'test.txt'))
    return logger


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def kvmd(monkeypatch, clock):
    return install(monkeypatch, pikvm_mod, clock)


@pytest.fixture
def manager(kvmd):
    return PiKVMDeviceManager('10.0.0.2', 'admin', 'unused')


def timed_screenshot(manager, clock):
    started = clock()
    frame = manager.screenshot()
    return frame, clock() - started


def test_no_video_answers_the_no_video_frame_after_the_warmup(manager, kvmd, clock):
    frame, took = timed_screenshot(manager, clock)

    assert is_no_video_frame(frame)
    assert manager.video_online is False
    # The streamer had just started: its "offline" counts once it has warmed up.
    assert took == pytest.approx(STREAMER_WARMUP_SECONDS, abs=0.5)
    assert kvmd.pikvm_lib_snapshots == 0


def test_no_video_answers_at_once_once_the_streamer_runs(manager, kvmd, clock):
    manager.screenshot()

    frame, took = timed_screenshot(manager, clock)

    assert is_no_video_frame(frame)
    assert took < 1
    assert kvmd.snapshots[-1] is True


def test_live_video_answers_the_target_screen(manager, kvmd, clock):
    kvmd.video = True

    frame, took = timed_screenshot(manager, clock)

    assert (frame.shape[1], frame.shape[0]) == kvmd.live_size
    assert abs(float(frame.mean()) - LIVE_FILL) < 5
    assert manager.video_online is True
    # Not the warmup: "online" counts as soon as kvmd says so.
    assert took < STREAMER_WARMUP_SECONDS
    # A live snapshot is asked without allow_offline, so it can never be the
    # no-video frame.
    assert kvmd.snapshots == [False]


def test_a_streamer_that_comes_up_slowly_is_not_taken_for_no_video(manager, kvmd, clock):
    """A starting streamer reports its source offline for a moment."""
    kvmd.video = True
    kvmd.source_online_after_s = STREAMER_WARMUP_SECONDS - 0.5

    frame = manager.screenshot()

    assert not is_no_video_frame(frame)
    assert manager.video_online is True


def test_size_follows_the_live_frames_not_the_no_video_frame(manager, kvmd, clock):
    manager.ensure_device_initialized()
    # Clicks need a size even with no video; until a live frame, it is the
    # no-video frame's.
    assert (manager.width, manager.height) == NO_VIDEO_SIZE

    kvmd.video = True
    manager.screenshot()
    assert (manager.width, manager.height) == kvmd.live_size
    assert (manager.instance.width, manager.instance.height) == kvmd.live_size

    # Video drops again: the size stays the target's.
    kvmd.video = False
    manager.screenshot()
    assert manager.video_online is False
    assert (manager.width, manager.height) == kvmd.live_size

    # The target comes back at another resolution (firmware, then Windows).
    kvmd.video = True
    kvmd.live_size = (1920, 1080)
    manager.screenshot()
    assert (manager.width, manager.height) == (1920, 1080)
    assert (manager.instance.width, manager.instance.height) == (1920, 1080)


def test_clicks_after_the_video_returns_are_placed_on_the_live_screen(manager, kvmd, clock):
    manager.ensure_device_initialized()
    kvmd.video = True
    manager.screenshot()

    manager.click(640, 360)

    # pikvm_lib scales the move by the size it holds: the live one.
    assert manager.instance.moves[-1] == (640, 360, 1280, 720)


def test_video_that_drops_between_state_and_snapshot_answers_the_no_video_frame(manager, kvmd, clock):
    kvmd.video = True
    manager.screenshot()
    kvmd.drop_video_before_snapshot = True

    frame = manager.screenshot()

    assert is_no_video_frame(frame)
    assert manager.video_online is False


def test_a_kvmd_that_never_reports_its_source_falls_back_to_pikvm_lib(manager, kvmd, clock):
    kvmd.reports_source = False
    kvmd.video = True

    frame = manager.screenshot()

    assert kvmd.pikvm_lib_snapshots == 1
    assert manager.video_online is True
    assert (frame.shape[1], frame.shape[0]) == kvmd.live_size


def test_one_streamer_websocket_is_kept(manager, kvmd, clock):
    manager.screenshot()
    ws_client = manager.instance.ws_client

    manager.screenshot()
    manager.screenshot()

    assert manager.instance.ws_client is ws_client
    assert ws_client.streamer_active


def test_an_unreachable_pikvm_still_raises(manager, kvmd):
    kvmd.reachable = False

    with pytest.raises(ConnectionError):
        manager.screenshot()


def test_keyboard_does_not_wait_for_video(manager, kvmd, clock):
    manager.key_press('enter')

    assert manager.instance.pressed == ['enter']
    assert kvmd.state_requests == 0

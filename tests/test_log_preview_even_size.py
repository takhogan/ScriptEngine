# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""The log video always has an even width and height, which H.264's usual 4:2:0
colour needs. A screen with an odd size gets one pixel of padding, unscaled."""
import cv2
import numpy as np
import pytest

from ScriptEngine.script_log_preview_generator import ScriptLogPreviewGenerator as G

SIZES = [
    pytest.param((641, 480), (642, 480), id='odd-width'),
    pytest.param((640, 481), (640, 482), id='odd-height'),
    pytest.param((641, 481), (642, 482), id='both-odd'),
    pytest.param((640, 480), (640, 480), id='already-even'),
]
MODES = [pytest.param(True, id='realtime'), pytest.param(False, id='fixed-rate')]


def noise(size):
    """A picture that any rescaling would change."""
    width, height = size
    return np.random.default_rng(0).integers(0, 256, (height, width, 3), dtype=np.uint8)


def frames_of(tmp_path, *images):
    frames = []
    for i, image in enumerate(images):
        path = str(tmp_path / f'{i}.png')
        assert cv2.imwrite(path, image)
        frames.append({'script_name': 's', 'action_name': 'a', 'post_file': path,
                       'start_time': f'2026-01-01 00:00:0{i}.000000'})
    return frames


class RecordingWriter:
    def __init__(self, path, fourcc, fps, size):
        self.size, self.frames = size, []
        RecordingWriter.last = self

    def isOpened(self):
        return True

    def write(self, frame):
        self.frames.append(frame.copy())

    def release(self):
        pass


@pytest.mark.parametrize('realtime', MODES)
@pytest.mark.parametrize('size, expected', SIZES)
def test_frames_are_padded_to_an_even_size_and_not_rescaled(tmp_path, monkeypatch, size, expected, realtime):
    monkeypatch.setattr(cv2, 'VideoWriter', RecordingWriter)
    monkeypatch.setattr(G, 'overlay_text', lambda *args, **kwargs: None)
    image = noise(size)
    G.images_to_video(frames_of(tmp_path, image, image), str(tmp_path / 'out.mp4'), fps=2, realtime=realtime)

    writer = RecordingWriter.last
    assert writer.size == expected
    assert writer.frames
    width, height = size
    for frame in writer.frames:
        assert frame.shape == (expected[1], expected[0], 3)
        assert np.array_equal(frame[:height, :width], image)
        # The padding repeats the edge, so no dark line shows there.
        assert np.array_equal(frame[-1, :width], image[-1])
        assert np.array_equal(frame[:height, -1], image[:, -1])


def test_a_frame_of_another_size_is_still_scaled_to_the_video():
    out = G.resize_with_padding(np.full((240, 320, 3), 200, np.uint8), 642, 482)
    assert out.shape == (482, 642, 3)
    assert (out[:481, :640] == 200).all()


@pytest.mark.parametrize('realtime', MODES)
@pytest.mark.parametrize('size, expected', SIZES)
def test_the_written_video_decodes_to_an_even_size_and_is_not_black(tmp_path, size, expected, realtime):
    probe = cv2.VideoWriter(str(tmp_path / 'probe.mp4'), cv2.VideoWriter_fourcc(*'avc1'), 2, (640, 480))
    opened = probe.isOpened()
    probe.release()
    if not opened:
        pytest.skip('no H.264 encoder here')

    image = np.full((size[1], size[0], 3), (60, 120, 200), np.uint8)
    out = str(tmp_path / 'out.mp4')
    G.images_to_video(frames_of(tmp_path, image, image), out, fps=2, realtime=realtime)

    # ffmpeg is the decoder that showed a black picture for an odd height.
    video = cv2.VideoCapture(out, cv2.CAP_FFMPEG)
    decoded = []
    while True:
        ok, frame = video.read()
        if not ok:
            break
        decoded.append(frame)
    video.release()
    assert decoded
    for frame in decoded:
        assert frame.shape == (expected[1], expected[0], 3)
        # Below the text, out to the last row and column of the screen.
        assert np.abs(frame[300:].astype(int) - (60, 120, 200)).max() < 40

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import os
import sys
import types

import cv2
import numpy as np
import pytest

import ScriptEngine.helpers.image_to_text_action_helper as helper_mod
from ScriptEngine.helpers.image_to_text_action_helper import ImageToTextActionHelper, PADDLE_MODELS

SETUP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'setup')


def action(engine='paddleOCR', whitelist='', **extra):
    return {'actionData': {'conversionEngine': engine, 'characterWhiteList': whitelist, **extra}}


class FakePaddleOCR:
    """Stands in for paddleocr.PaddleOCR: records how it was built, answers fixed boxes."""
    built = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        FakePaddleOCR.built.append(kwargs)
        self.texts, self.scores, self.boxes = [], [], []

    def predict(self, image):
        assert image.ndim == 3 and image.shape[2] == 3, 'Paddle needs a 3-channel image'
        self.last_image = image
        return [{'rec_texts': self.texts, 'rec_scores': self.scores, 'rec_boxes': np.array(self.boxes)}]


@pytest.fixture
def fake_paddle(monkeypatch):
    FakePaddleOCR.built = []
    monkeypatch.setitem(sys.modules, 'paddleocr', types.SimpleNamespace(PaddleOCR=FakePaddleOCR))
    monkeypatch.setattr(helper_mod, '_paddle_ocrs', {})
    return FakePaddleOCR


def gray(height=20, width=40):
    return np.zeros((height, width), np.uint8)


def test_sizes_map_to_models():
    assert PADDLE_MODELS == {
        'small': ('PP-OCRv6_small_det', 'PP-OCRv6_small_rec'),
        'medium': ('PP-OCRv6_medium_det', 'PP-OCRv6_medium_rec'),
        'high': ('PP-OCRv5_server_det', 'PP-OCRv5_server_rec'),
    }


def test_setup_fetches_every_model_the_engine_names():
    sys.path.insert(0, SETUP_DIR)
    try:
        import setup_paddle_models
    finally:
        sys.path.remove(SETUP_DIR)
    assert setup_paddle_models.PADDLE_DETECTION_MODELS == [det for det, _ in PADDLE_MODELS.values()]
    assert setup_paddle_models.PADDLE_RECOGNITION_MODELS == [rec for _, rec in PADDLE_MODELS.values()]


@pytest.mark.parametrize('data, size', [
    ({}, 'small'), ({'modelSize': ''}, 'small'), ({'modelSize': None}, 'small'),
    ({'modelSize': 'small'}, 'small'), ({'modelSize': 'medium'}, 'medium'), ({'modelSize': 'high'}, 'high'),
])
def test_model_size_defaults_to_small(data, size):
    assert ImageToTextActionHelper.paddle_model_size(action(**data)) == size


def test_easyocr_runs_paddle_small_whatever_its_data_says():
    assert ImageToTextActionHelper.paddle_model_size(action('easyOCR', modelSize='high')) == 'small'


def test_unknown_model_size_fails():
    with pytest.raises(Exception, match='Unsupported PaddleOCR modelSize large'):
        ImageToTextActionHelper.paddle_model_size(action(modelSize='large'))


def test_boxes_join_into_lines_left_to_right_top_to_bottom():
    texts = ['World', 'Hello', 'line', 'Second']
    boxes = [[60, 2, 110, 20], [0, 0, 50, 22], [70, 41, 100, 60], [0, 40, 60, 60]]
    assert ImageToTextActionHelper.join_paddle_lines(texts, boxes) == 'Hello World Second line'


def test_no_boxes_is_empty_text():
    assert ImageToTextActionHelper.join_paddle_lines([], []) == ''


def test_every_box_is_kept_and_the_whitelist_filters_afterwards(fake_paddle):
    paddle_ocr = ImageToTextActionHelper.get_paddle_ocr('small')
    paddle_ocr.texts, paddle_ocr.scores = ['Lv.', '12', 'x3'], [0.99, 0.05, 0.4]
    paddle_ocr.boxes = [[0, 0, 20, 10], [22, 0, 40, 10], [42, 0, 60, 10]]
    outputs, inputs_log, _, size = ImageToTextActionHelper.run_paddle_ocr(action(whitelist='0123456789'), gray())
    assert outputs == ['123']
    assert size == 'small'
    assert inputs_log == ('Running PaddleOCR small (PP-OCRv6_small_det + PP-OCRv6_small_rec) '
                          'with characterWhiteList 0123456789 and output was 123\n')
    outputs, _, _, _ = ImageToTextActionHelper.run_paddle_ocr(action(), gray())
    assert outputs == ['Lv. 12 x3']


def test_one_instance_per_size_and_process(fake_paddle):
    for size in ('small', 'medium', 'small', 'high', 'medium'):
        ImageToTextActionHelper.run_paddle_ocr(action(modelSize=size), gray())
    assert [built['text_recognition_model_name'] for built in fake_paddle.built] == [
        'PP-OCRv6_small_rec', 'PP-OCRv6_medium_rec', 'PP-OCRv5_server_rec']
    assert all(not built['use_doc_orientation_classify'] and not built['use_doc_unwarping']
               and not built['use_textline_orientation'] and built['device'] == 'cpu'
               for built in fake_paddle.built)
    # paddlepaddle 3.3.1's oneDNN executor fails every read on x86.
    assert all(built['enable_mkldnn'] is False for built in fake_paddle.built)


def test_models_load_from_the_model_folder(fake_paddle, monkeypatch, tmp_path):
    monkeypatch.setenv('SCREENPLAN_PADDLE_MODEL_DIR', str(tmp_path))
    ImageToTextActionHelper.get_paddle_ocr('medium')
    built = fake_paddle.built[0]
    assert built['text_detection_model_dir'] == str(tmp_path / 'official_models' / 'PP-OCRv6_medium_det')
    assert built['text_recognition_model_dir'] == str(tmp_path / 'official_models' / 'PP-OCRv6_medium_rec')
    assert os.environ['PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK'] == 'True'


def test_handle_image_to_text_records_paddle_and_size(fake_paddle, monkeypatch):
    results = []
    log = types.SimpleNamespace(update_result=results.append, set_summary=lambda _: None)
    monkeypatch.setattr(helper_mod.script_logger, 'get_action_log', lambda: log)
    monkeypatch.setattr(helper_mod.script_logger, 'should_log', lambda _: False)
    paddle_ocr = ImageToTextActionHelper.get_paddle_ocr('small')
    paddle_ocr.texts, paddle_ocr.scores, paddle_ocr.boxes = ['42'], [0.9], [[0, 0, 10, 10]]
    for engine in ('paddleOCR', 'easyOCR'):
        state = {}
        test_action = action(engine, outputVarName='out', increaseContrast=False, invertColors=False)
        ImageToTextActionHelper.handle_image_to_text(
            test_action, {'screencap_im_bgr': np.zeros((60, 60, 3), np.uint8)}, state, None)
        assert state['out'] == '42'
        assert results[-1]['engine'] == 'paddleOCR' and results[-1]['modelSize'] == 'small'


def text_image(text):
    image = np.full((60, 26 * len(text) + 40), 255, np.uint8)
    cv2.putText(image, text, (20, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2)
    return image


@pytest.mark.parametrize('size', ['small', 'medium', 'high'])
def test_each_size_reads_real_text(size):
    """The real models: needs paddleocr and paddle_models/ (setup/setup_paddle_models.py)."""
    pytest.importorskip('paddleocr')
    if ImageToTextActionHelper.paddle_model_dir() is None and not os.environ.get('SCREENPLAN_PADDLE_REAL_DOWNLOAD'):
        pytest.fail('No PaddleOCR models: run setup/setup_paddle_models.py with the venv python')
    outputs, _, _, _ = ImageToTextActionHelper.run_paddle_ocr(action(modelSize=size), text_image('Deep Lode 6500'))
    assert outputs[0].replace(' ', '') == 'DeepLode6500'


def test_paddle_reads_the_input_as_captured_whatever_the_preprocessing_settings(fake_paddle, monkeypatch):
    log = types.SimpleNamespace(update_result=lambda result: results.append(result), set_summary=lambda _: None)
    results = []
    monkeypatch.setattr(helper_mod.script_logger, 'get_action_log', lambda: log)
    monkeypatch.setattr(helper_mod.script_logger, 'should_log', lambda _: False)
    captured = np.random.randint(0, 255, (24, 80, 3), dtype=np.uint8)
    test_action = action(outputVarName='out', increaseContrast=True, invertColors=True,
                         binarize='regular', blur='medianBlur', makeBorder=True)
    ImageToTextActionHelper.handle_image_to_text(test_action, {'screencap_im_bgr': captured}, {}, None)
    assert np.array_equal(ImageToTextActionHelper.get_paddle_ocr('small').last_image, captured)
    assert results[-1]['preprocessing'] == []


def test_a_four_channel_capture_is_read_as_bgr(fake_paddle):
    ImageToTextActionHelper.run_paddle_ocr(action(), np.zeros((10, 10, 4), np.uint8))
    assert ImageToTextActionHelper.get_paddle_ocr('small').last_image.shape == (10, 10, 3)


def test_a_frozen_build_points_paddle_at_its_bundled_mkl(fake_paddle, monkeypatch, tmp_path):
    (tmp_path / 'paddle' / 'libs').mkdir(parents=True)
    monkeypatch.delitem(sys.modules, 'paddle', raising=False)
    monkeypatch.delenv('FLAGS_mklml_dir', raising=False)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    ImageToTextActionHelper.get_paddle_ocr('small')
    assert os.environ['FLAGS_mklml_dir'] == str(tmp_path / 'paddle' / 'libs')


def test_a_frozen_build_sets_the_flag_on_a_paddle_already_imported(fake_paddle, monkeypatch, tmp_path):
    (tmp_path / 'paddle' / 'libs').mkdir(parents=True)
    flags = []
    monkeypatch.setitem(sys.modules, 'paddle', types.SimpleNamespace(set_flags=flags.append))
    monkeypatch.delenv('FLAGS_mklml_dir', raising=False)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    ImageToTextActionHelper.get_paddle_ocr('small')
    assert flags == [{'FLAGS_mklml_dir': str(tmp_path / 'paddle' / 'libs')}]


def test_outside_a_frozen_build_paddle_finds_its_libraries_itself(fake_paddle, monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    monkeypatch.delenv('FLAGS_mklml_dir', raising=False)
    ImageToTextActionHelper.get_paddle_ocr('small')
    assert 'FLAGS_mklml_dir' not in os.environ

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import logging
import os
import subprocess
import sys
import types
import warnings

import cv2
import numpy as np
import pytest
from _pytest.logging import LogCaptureHandler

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


def test_the_read_is_in_the_debug_log(fake_paddle, monkeypatch):
    """As each Tesseract pass is: the models, the whitelist and the text read."""
    lines = []
    monkeypatch.setattr(helper_mod.script_logger, 'log', lambda *parts, level='info': lines.append((parts, level)))
    paddle_ocr = ImageToTextActionHelper.get_paddle_ocr('small')
    paddle_ocr.texts, paddle_ocr.scores, paddle_ocr.boxes = ['42'], [0.9], [[0, 0, 10, 10]]
    ImageToTextActionHelper.run_paddle_ocr(action(), gray())
    assert (('Running PaddleOCR small (PP-OCRv6_small_det + PP-OCRv6_small_rec) '
             'with characterWhiteList none and output was 42',), 'debug') in lines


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


# The controller marks a run ERROR when the engine writes anything to stderr, so a
# passing read must write nothing there, and a failing one must.

@pytest.fixture
def paddlex_logger():
    """The logger as it is in a new process: no handler yet, and its messages reach
    the root logger. An earlier test that imported paddlex leaves it not propagating,
    and pytest (from 9.1 on) adds its own capture handler to every such logger at
    the start of each phase, after this fixture's setup: route_paddlex_log then finds
    a handler and adds none."""
    logger = logging.getLogger('paddlex')
    saved = [h for h in logger.handlers if not isinstance(h, LogCaptureHandler)], logger.level, logger.propagate
    logger.handlers[:], logger.propagate = [], True
    logger.setLevel(logging.NOTSET)
    yield logger
    logger.handlers[:], logger.propagate = saved[0], saved[2]
    logger.setLevel(saved[1])


@pytest.fixture
def run_log(monkeypatch):
    """The run log's lines, as (message, level)."""
    lines = []
    logger = types.SimpleNamespace(log=lambda message, level='info': lines.append((message, level)))
    monkeypatch.setattr(helper_mod.ScriptLogger, 'get_logger', staticmethod(lambda: logger))
    return lines


def set_up_logger_like_paddlex(logger):
    """What paddlex.utils.logging does on import."""
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.hasHandlers():
        logger.addHandler(logging.StreamHandler(sys.stderr))


def test_what_paddle_prints_while_a_model_loads_stays_off_stderr(fake_paddle, paddlex_logger, run_log, capfd, monkeypatch):
    class TalkingPaddleOCR(FakePaddleOCR):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            set_up_logger_like_paddlex(paddlex_logger)
            paddlex_logger.info('Creating model: %s', ('det', None))
            # paddle.utils.cpp_extension's find_ccache_home, with a command that prints
            # to stderr as Windows' `where` does.
            try:
                subprocess.check_output(['where' if os.name == 'nt' else 'which', 'ccache'])
            except Exception:
                pass
            warnings.warn('No ccache found. Please be aware that recompiling all source files may be required. ')

    real_check_output = subprocess.check_output

    def noisy_where(command, **kwargs):
        script = 'import sys; sys.stderr.write("INFO: Could not find files"); sys.exit(1)'
        return real_check_output([sys.executable, '-c', script], **kwargs)

    monkeypatch.setattr(subprocess, 'check_output', noisy_where)
    monkeypatch.setitem(sys.modules, 'paddleocr', types.SimpleNamespace(PaddleOCR=TalkingPaddleOCR))
    with warnings.catch_warnings():
        warnings.simplefilter('always')
        # pytest records warnings; a run prints them.
        warnings.showwarning = lambda message, *_, **__: print(message, file=sys.stderr)
        ImageToTextActionHelper.get_paddle_ocr('small')

    assert capfd.readouterr().err == ''
    assert ("paddlex INFO: Creating model: ('det', None)", 'debug') in run_log
    assert subprocess.check_output is noisy_where


def test_paddlex_warnings_go_to_the_run_log_and_errors_to_stderr(paddlex_logger, run_log, capfd):
    helper_mod.route_paddlex_log()
    set_up_logger_like_paddlex(paddlex_logger)
    paddlex_logger.warning('Resized image size (5120x2880) exceeds max_side_limit of 4000.')
    assert capfd.readouterr().err == ''
    assert run_log == [('paddlex WARNING: Resized image size (5120x2880) exceeds max_side_limit of 4000.', 'error')]

    try:
        raise ValueError('bad weights')
    except ValueError:
        paddlex_logger.exception('model failed')
    err = capfd.readouterr().err
    assert 'paddlex ERROR: model failed' in err and 'ValueError: bad weights' in err


def test_a_host_programs_own_paddlex_logging_is_kept(paddlex_logger):
    own = logging.NullHandler()
    paddlex_logger.addHandler(own)
    helper_mod.route_paddlex_log()
    assert paddlex_logger.handlers == [own]


def test_only_the_ccache_lookup_is_quiet(capfd):
    failing = [sys.executable, '-c', 'import sys; sys.stderr.write("real error"); sys.exit(1)']
    with helper_mod.quiet_ccache_lookup():
        with pytest.raises(subprocess.CalledProcessError):
            subprocess.check_output(failing)
        with pytest.warns(UserWarning, match='something else'):
            warnings.warn('something else')
    assert 'real error' in capfd.readouterr().err


def test_a_paddle_failure_is_raised_and_undoes_the_patch(fake_paddle, paddlex_logger, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError('cannot load inference.pdiparams')

    monkeypatch.setitem(sys.modules, 'paddleocr', types.SimpleNamespace(PaddleOCR=broken))
    before = subprocess.check_output
    with pytest.raises(RuntimeError, match='cannot load'):
        ImageToTextActionHelper.get_paddle_ocr('small')
    assert subprocess.check_output is before
    assert helper_mod._paddle_ocrs == {}


REAL_READ = '''
import sys
import cv2, numpy as np
from ScriptEngine.helpers.image_to_text_action_helper import ImageToTextActionHelper
engine, size = sys.argv[1:]
image = np.full((60, 420, 3), 255, np.uint8)
cv2.putText(image, 'Deep Lode 6500', (20, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
action = {'actionData': {'conversionEngine': engine, 'characterWhiteList': '', 'modelSize': size}}
print('READ', ImageToTextActionHelper.run_paddle_ocr(action, image)[0][0])
if size == 'small':
    # Over PaddleX's 4000 px limit: it warns.
    ImageToTextActionHelper.run_paddle_ocr(action, np.full((64, 4200, 3), 255, np.uint8))
'''


@pytest.mark.parametrize('engine, size', [
    ('paddleOCR', 'small'), ('paddleOCR', 'medium'), ('paddleOCR', 'high'), ('easyOCR', ''),
])
def test_a_cold_real_read_writes_nothing_to_stderr(engine, size, tmp_path):
    """A new process for each, since Paddle and its models print as they load."""
    pytest.importorskip('paddleocr')
    if ImageToTextActionHelper.paddle_model_dir() is None and not os.environ.get('SCREENPLAN_PADDLE_REAL_DOWNLOAD'):
        pytest.fail('No PaddleOCR models: run setup/setup_paddle_models.py with the venv python')
    env = dict(os.environ, PYTHONUTF8='1')
    env['PYTHONPATH'] = os.pathsep.join([os.path.dirname(SETUP_DIR), env.get('PYTHONPATH', '')])
    if os.name != 'nt':
        # A `which` that prints on a miss, as Windows' `where` and some Linux ones do.
        which = tmp_path / 'which'
        which.write_text('#!/bin/sh\necho "INFO: Could not find files for the given pattern(s)." >&2\nexit 1\n')
        which.chmod(0o755)
        env['PATH'] = str(tmp_path) + os.pathsep + env['PATH']
    run = subprocess.run([sys.executable, '-c', REAL_READ, engine, size], env=env, capture_output=True,
                         encoding='utf-8', timeout=300)
    assert run.returncode == 0, run.stderr
    assert 'READ Deep Lode 6500' in run.stdout.replace('DeepLode', 'Deep Lode')
    assert run.stderr == ''

# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import contextlib
import logging
import os
import subprocess
import sys
import threading
import warnings

import numpy as np
import cv2

from ScriptEngine.common.logging.script_logger import ScriptLogger, thread_local_storage
from ScriptEngine.common.logging.log_overlay import log_image_file
script_logger = ScriptLogger()

# One Tesseract instance per process and language-data folder, kept for the run.
# Building one reads the whole language model from disk (eng.traineddata is about
# 23 MB in the Windows build), which was most of every OCR action, and on a host
# whose disk was busy it was what stalled: single actions took 20-99 s on
# DESKTOP-OJMDROM (2026-10-31) while a run-log upload was reading the same disk.
_tesseract_apis = {}
_tesseract_lock = threading.Lock()

# PaddleOCR's detection and recognition models for each modelSize of a paddleOCR
# action. The action names a size, not a model, so this mapping can change in an
# engine release without a script migration. PP-OCRv6 has nothing above medium,
# so high is the previous generation's server pair. Measured on a Mac, CPU, 4
# threads (2026-12-09): small ~110 ms a read and ~1 GB per process, medium ~340 ms
# and ~1 GB, high ~490 ms and ~2.5 GB.
PADDLE_MODELS = {
    'small': ('PP-OCRv6_small_det', 'PP-OCRv6_small_rec'),
    'medium': ('PP-OCRv6_medium_det', 'PP-OCRv6_medium_rec'),
    'high': ('PP-OCRv5_server_det', 'PP-OCRv5_server_rec'),
}
# One PaddleOCR per process and model size, kept for the run: building one loads
# Paddle and its models (2-3.5 s cold).
_paddle_ocrs = {}
_paddle_lock = threading.Lock()


class PaddleLogHandler(logging.Handler):
    """PaddleX's log messages, sorted by level: errors go to stderr, which makes the
    controller mark the run ERROR, and the rest to the run's log. PaddleX's own
    handler prints every level to stderr, so each passing run was marked ERROR for
    "Creating model: ..." (INFO), and would be for a capture over 4000 px wide or
    high, which PaddleX shrinks with a WARNING."""

    def emit(self, record):
        try:
            message = '{} {}: {}'.format(record.name, record.levelname, self.format(record))
            if record.levelno >= logging.ERROR:
                print(message, file=sys.stderr, flush=True)
            else:
                # A warning is kept at every log level, like an error.
                ScriptLogger.get_logger().log(
                    message, level='error' if record.levelno >= logging.WARNING else 'debug'
                )
        except Exception:
            self.handleError(record)


def route_paddlex_log():
    """Gives PaddleX's logger our handler. Call it before paddlex is imported: paddlex
    adds its stderr handler only to a logger that has none. A program that uses the
    engine as a library and set up this logger itself keeps its own setup."""
    paddlex_logger = logging.getLogger('paddlex')
    if not paddlex_logger.handlers:
        paddlex_logger.addHandler(PaddleLogHandler())


@contextlib.contextmanager
def quiet_ccache_lookup():
    """Keeps paddle's search for ccache off stderr while paddle is imported.

    paddle looks for ccache, a compiler cache it only uses to build C++ extensions,
    each time it is imported. Without one it warns "No ccache found", and the command
    it searches with prints too, straight to our stderr: Windows' `where` says "INFO:
    Could not find files for the given pattern(s)." Only that warning and that one
    command are silenced; any other check_output call passes through unchanged."""
    warnings.filterwarnings('ignore', message='No ccache found', category=UserWarning)
    check_output = subprocess.check_output

    def check_output_quiet_for_ccache(*args, **kwargs):
        if args and args[0] in (['where', 'ccache'], ['which', 'ccache']):
            kwargs.setdefault('stderr', subprocess.DEVNULL)
        return check_output(*args, **kwargs)

    subprocess.check_output = check_output_quiet_for_ccache
    try:
        yield
    finally:
        subprocess.check_output = check_output


class ImageToTextActionHelper:
    def __init__(self):
        pass

    @staticmethod
    def preprocess_image(action, search_im):
        pre_log = 'Image Transformations:\n'

        image_to_text_input = cv2.cvtColor(search_im.copy(), cv2.COLOR_BGR2GRAY)
        conversion_log = 'converted to grayscale'
        script_logger.log(conversion_log, level='debug')
        pre_log += conversion_log + '\n'

        if action["actionData"]["increaseContrast"]:
            image_to_text_input = cv2.equalizeHist(image_to_text_input)
            conversion_log = 'increased contrast'
            script_logger.log(conversion_log, level='debug')
            pre_log += conversion_log + '\n'

        if action["actionData"]["invertColors"]:
            image_to_text_input = cv2.bitwise_not(image_to_text_input)
            conversion_log = 'inverted colors'
            script_logger.log(conversion_log, level='debug')
            pre_log += conversion_log + '\n'

        im_height = image_to_text_input.shape[0]
        if im_height < 50:
            image_to_text_input = cv2.resize(image_to_text_input, None, fx=int(100 / im_height), fy=int(100 / im_height), interpolation=cv2.INTER_CUBIC)
            conversion_log = 'input too small, boosted size by factor of {}'.format(int(100 / im_height))
            script_logger.log(conversion_log, level='debug')
            pre_log += conversion_log + '\n'
        if 'blur' in action['actionData']:
            if action["actionData"]["blur"] == 'bilateralFilter':
                image_to_text_input = cv2.bilateralFilter(image_to_text_input, 5, 75, 75)
                conversion_log = 'applied bilateral filter'
                script_logger.log(conversion_log, level='debug')
                pre_log += conversion_log + '\n'
            elif action["actionData"]["blur"] == 'medianBlur':
                image_to_text_input = cv2.medianBlur(image_to_text_input, 3)
                conversion_log = 'applied median blur'
                script_logger.log(conversion_log, level='debug')
                pre_log += conversion_log + '\n'
            elif action["actionData"]["blur"] == 'gaussianBlur':
                image_to_text_input = cv2.GaussianBlur(image_to_text_input, (5, 5), 0)
                conversion_log = 'applied gaussian blur'
                script_logger.log(conversion_log, level='debug')
                pre_log += conversion_log + '\n'
        if 'binarize' in action['actionData']:
            if action["actionData"]["binarize"] == 'regular':
                image_to_text_input = cv2.threshold(
                    image_to_text_input,
                    0,
                    255,
                    cv2.THRESH_BINARY + cv2.THRESH_OTSU
                )[1]
                conversion_log = 'applied regular binarization'
                script_logger.log(conversion_log, level='debug')
                pre_log += conversion_log + '\n'
            elif action["actionData"]["binarize"] == 'adaptive':
                image_to_text_input = cv2.adaptiveThreshold(
                    image_to_text_input,
                    255,
                    cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                    cv2.THRESH_BINARY,
                    31,
                    2
                )
                conversion_log = 'applied adaptive binarization'
                script_logger.log(conversion_log, level='debug')
                pre_log += conversion_log + '\n'
        if 'makeBorder' in action['actionData'] and (
                action['actionData']['makeBorder'] == True or
                action['actionData']['makeBorder'] == 'true'
            ):
            if len(image_to_text_input.shape) == 2:
                border_color = int(image_to_text_input[0, 0])
            else:
                border_color = list(map(int, image_to_text_input[0,0][::-1]))
            # Add a 2-pixel border to the image
            image_to_text_input = cv2.copyMakeBorder(
                image_to_text_input, 2, 2, 2, 2,
                cv2.BORDER_CONSTANT, value=border_color
            )
            conversion_log = 'added border'
            script_logger.log(conversion_log, level='debug')
            pre_log += conversion_log + '\n'

        return image_to_text_input, pre_log

    @staticmethod
    def get_tessdata_path():
        # TESSDATA_PREFIX wins; otherwise use <repo>/tessdata populated by setup/setup_tesseract.py,
        # falling back to tesserocr's compiled-in default (e.g. homebrew's tessdata on mac)
        if os.environ.get('TESSDATA_PREFIX'):
            return None
        repo_tessdata = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'tessdata'
        )
        return repo_tessdata if os.path.isdir(repo_tessdata) else None

    @staticmethod
    def get_tesseract_api(tessdata_path):
        """The process's Tesseract instance for this language data, built on first use.
        Callers hold _tesseract_lock: an instance is not safe to share between threads."""
        key = (tessdata_path, os.environ.get('TESSDATA_PREFIX'))
        api = _tesseract_apis.get(key)
        if api is None:
            import tesserocr
            api = tesserocr.PyTessBaseAPI(**({'path': tessdata_path} if tessdata_path else {}))
            _tesseract_apis[key] = api
        return api

    @staticmethod
    def run_tesseract_ocr(action, image_to_text_input, is_image_to_text_debug_mode):
        TARGET_TYPE_TO_PSM = {
            'word': '8',
            'sentence': '7',
            'page': '3',
            'character': '10',
            'rawLine': '13'
        }
        PSM_TO_TARGET_TYPE = {
            value: key for key, value in TARGET_TYPE_TO_PSM.items()
        }

        tesseract_params = [
            [
                TARGET_TYPE_TO_PSM[action['actionData']['targetType']],
                str(action["actionData"]["characterWhiteList"])
            ]
        ]
        if is_image_to_text_debug_mode:
            psm_values = list(TARGET_TYPE_TO_PSM.values())
            psm_values.remove(TARGET_TYPE_TO_PSM[action['actionData']['targetType']])
            tesseract_params = tesseract_params + [
                [
                    psm_val,
                    str(action["actionData"]["characterWhiteList"])
                ] for psm_val in psm_values
            ]

        outputs = []
        inputs_log = ''
        from PIL import Image
        tessdata_path = ImageToTextActionHelper.get_tessdata_path()
        for [psm_value, character_white_list] in tesseract_params:
            with _tesseract_lock:
                api = ImageToTextActionHelper.get_tesseract_api(tessdata_path)
                api.SetImage(Image.fromarray(image_to_text_input))
                api.SetPageSegMode(int(psm_value))
                # Set on every call, empty included: the instance keeps the last
                # action's whitelist, and an empty one allows every character.
                api.SetVariable("tessedit_char_whitelist", character_white_list)
                # may want to consider bgr to rgb conversion
                output_text = api.GetUTF8Text().strip()
                api.Clear()
            outputs.append(output_text)
            input_result_log = 'Running with psm {} ({}) characterWhiteList {}'.format(
                psm_value,
                PSM_TO_TARGET_TYPE[psm_value],
                character_white_list if len(character_white_list) > 0 else 'none'
            ) + ' and output was: {}'.format(output_text)
            script_logger.log(input_result_log, level='debug')
            inputs_log += input_result_log +'\n'

        post_log = ''

        if is_image_to_text_debug_mode:
            for output_index, debug_output in enumerate(outputs[1:]):
                post_log += '\n' + 'final debug output for psm {} was:{}'.format(
                    tesseract_params[output_index + 1][0],
                    debug_output
                )
        return outputs, inputs_log, post_log

    @staticmethod
    def paddle_model_dir():
        """The folder whose official_models/<model name>/ holds the Paddle models, or
        None to let Paddle use its own cache (~/.paddlex), downloading on first use.
        SCREENPLAN_PADDLE_MODEL_DIR wins; then paddle_models/ in a frozen build; then
        <engine checkout>/paddle_models, which setup/setup_paddle_models.py fills."""
        if os.environ.get('SCREENPLAN_PADDLE_MODEL_DIR'):
            return os.environ['SCREENPLAN_PADDLE_MODEL_DIR']
        if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
            candidates = [os.path.join(sys._MEIPASS, 'paddle_models')]
        else:
            candidates = [os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'paddle_models'
            )]
        for candidate in candidates:
            if os.path.isdir(os.path.join(candidate, 'official_models')):
                return candidate
        return None

    @staticmethod
    def set_frozen_paddle_lib_path():
        """In a frozen build, tells paddle where its MKL library is.

        paddle loads libmklml_intel.so (mklml.dll on Windows) only when it first
        computes, from FLAGS_mklml_dir, else from <site-packages>/paddle/libs. A
        PyInstaller bundle has no site-packages, so every read failed with "The
        third-party dynamic library (libmklml_intel.so) that Paddle depends on is
        not configured correctly". The bundle keeps the library in paddle/libs.
        paddle reads the flag from the environment when it is imported."""
        if not (getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS')):
            return
        lib_dir = os.path.join(sys._MEIPASS, 'paddle', 'libs')
        if not os.path.isdir(lib_dir):
            return
        os.environ.setdefault('FLAGS_mklml_dir', lib_dir)
        if 'paddle' in sys.modules:
            sys.modules['paddle'].set_flags({'FLAGS_mklml_dir': os.environ['FLAGS_mklml_dir']})

    @staticmethod
    def get_paddle_ocr(model_size):
        """The process's PaddleOCR for this model size, built on first use.
        Callers hold _paddle_lock: an instance is not safe to share between threads."""
        paddle_ocr = _paddle_ocrs.get(model_size)
        if paddle_ocr is not None:
            return paddle_ocr
        det_model, rec_model = PADDLE_MODELS[model_size]
        # Paddle checks the model hosts on import unless told not to; hosts read
        # their models from disk and must not wait on the network for that.
        os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK', 'True')
        model_dir = ImageToTextActionHelper.paddle_model_dir()
        model_dirs = {}
        if model_dir is not None:
            model_dirs = {
                'text_detection_model_dir': os.path.join(model_dir, 'official_models', det_model),
                'text_recognition_model_dir': os.path.join(model_dir, 'official_models', rec_model),
            }
        script_logger.log('initializing PaddleOCR {} ({} + {}) from {}'.format(
            model_size, det_model, rec_model, model_dir or "Paddle's own cache"
        ), level='debug')
        ImageToTextActionHelper.set_frozen_paddle_lib_path()
        route_paddlex_log()
        # paddle itself is imported while the first model is created.
        with quiet_ccache_lookup():
            from paddleocr import PaddleOCR
            paddle_ocr = PaddleOCR(
                text_detection_model_name=det_model,
                text_recognition_model_name=rec_model,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                device='cpu',
                # oneDNN off: on x86 (Linux, and so Windows hosts) paddlepaddle 3.3.1's oneDNN
                # executor fails every read with "ConvertPirAttribute2RuntimeAttribute not
                # support [pir::ArrayAttribute<pir::DoubleAttribute>]". Without it each size
                # reads at about the Mac's speed (x86 Linux, 4 threads, 2026-12-31: small
                # 0.12 s, medium 0.27 s, high 0.53 s a line). Arm Macs never used oneDNN.
                enable_mkldnn=False,
                cpu_threads=max(1, min(4, os.cpu_count() or 1)),
                **model_dirs
            )
        _paddle_ocrs[model_size] = paddle_ocr
        script_logger.log('PaddleOCR {} initialized'.format(model_size), level='debug')
        return paddle_ocr

    @staticmethod
    def join_paddle_lines(texts, boxes):
        """Paddle's text boxes as one string: grouped into lines by vertical overlap
        (a box whose top is above the middle of the current line joins it), each line
        left to right, lines top to bottom."""
        items = sorted(
            ((float(box[1]), float(box[3]), float(box[0]), text) for text, box in zip(texts, boxes)),
            key=lambda item: (item[0], item[2])
        )
        lines = []
        for item in items:
            if lines and item[0] < (lines[-1][0][0] + lines[-1][0][1]) / 2:
                lines[-1].append(item)
            else:
                lines.append([item])
        return ' '.join(
            ' '.join(item[3] for item in sorted(line, key=lambda item: item[2])) for line in lines
        )

    @staticmethod
    def paddle_model_size(action):
        """The action's modelSize: small when missing or blank, or when the action
        still says easyOCR, which runs Paddle small since easyOCR left the engine."""
        if action['actionData']['conversionEngine'] == 'easyOCR':
            return 'small'
        model_size = action['actionData'].get('modelSize') or 'small'
        if model_size not in PADDLE_MODELS:
            raise Exception('Unsupported PaddleOCR modelSize {}: use one of {}'.format(
                model_size, ', '.join(PADDLE_MODELS)
            ))
        return model_size

    @staticmethod
    def run_paddle_ocr(action, image_to_text_input):
        model_size = ImageToTextActionHelper.paddle_model_size(action)
        det_model, rec_model = PADDLE_MODELS[model_size]
        if action['actionData']['conversionEngine'] == 'easyOCR':
            script_logger.log('easyOCR is no longer in the engine: running PaddleOCR small instead', level='info')

        # Paddle reads 3-channel BGR images.
        if len(image_to_text_input.shape) == 2:
            paddle_input = cv2.cvtColor(image_to_text_input, cv2.COLOR_GRAY2BGR)
        elif image_to_text_input.shape[2] == 4:
            paddle_input = cv2.cvtColor(image_to_text_input, cv2.COLOR_BGRA2BGR)
        else:
            paddle_input = image_to_text_input

        script_logger.log('parsing text from image...', level='debug')
        with _paddle_lock:
            paddle_ocr = ImageToTextActionHelper.get_paddle_ocr(model_size)
            results = paddle_ocr.predict(paddle_input)
        result = results[0] if results else {}
        texts = list(result['rec_texts']) if 'rec_texts' in result else []
        scores = list(result['rec_scores']) if 'rec_scores' in result else []
        boxes = [list(box) for box in result['rec_boxes']] if 'rec_boxes' in result else []

        # Every box is kept, whatever its score, as with easyOCR before it: a cut drops
        # whole words without a trace.
        for text, score, box in zip(texts, scores, boxes):
            script_logger.log('Detected text: {} score: {:.3f} box: {}'.format(
                text, float(score), [int(v) for v in box]
            ), level='debug')

        output = ImageToTextActionHelper.join_paddle_lines(texts, boxes)

        character_white_list = str(action["actionData"]["characterWhiteList"])
        if len(character_white_list) > 0:
            original_output = output
            output = ''.join(char for char in output if char in character_white_list)
            script_logger.log(f"Applied character whitelist '{character_white_list}' to output: '{original_output}' -> '{output}'", level='debug')

        inputs_log = 'Running PaddleOCR {} ({} + {}) with characterWhiteList {} and output was '.format(
            model_size, det_model, rec_model,
            character_white_list if len(character_white_list) > 0 else 'none'
        ) + output
        script_logger.log(inputs_log, level='debug')
        return [output], inputs_log + '\n', '', model_size

    @staticmethod
    def ocr_runs(inputs_log):
        """The OCR passes in `inputs_log`, one line per pass: '<settings> and output was[:] <text>'."""
        runs = []
        for line in inputs_log.split('\n'):
            settings, separator, output = line.partition(' and output was')
            if separator:
                runs.append({'settings': settings, 'output': output.removeprefix(':').removeprefix(' ')})
        return runs

    @staticmethod
    def handle_image_to_text(action, input_obj, state, io_executor):
        search_im = input_obj['screencap_im_bgr']
        # raw input (pre) image, kept at info+ so the action can be replayed.
        # When the input is an earlier action's logged output, this is that file.
        if script_logger.should_log('info'):
            log_image_file(script_logger, search_im, 'imageToTextAction-raw-input.png', 'pre')

        if action["actionData"]["conversionEngine"] in ("paddleOCR", "easyOCR"):
            # PaddleOCR reads the input as captured, in color. The preprocessing
            # (grayscale, the small-image upscale, contrast, invert, blur, binarize,
            # border) is tuned for Tesseract and made every Paddle size read worse on
            # the 2026-12-09 benchmark set, the high model most: 4 of 27 address bars
            # exact with it, 13 without. So those settings apply to tesseractOCR only.
            image_to_text_input, pre_log = search_im, 'Image Transformations:\n'
        else:
            image_to_text_input, pre_log = ImageToTextActionHelper.preprocess_image(
                action, search_im
            )

        is_image_to_text_debug_mode = "runMode" in action["actionData"] and action["actionData"][
            "runMode"] == "debug"

        conversion_engine = action["actionData"]["conversionEngine"]
        result = {}
        if conversion_engine == "tesseractOCR":
            outputs, inputs_log, post_log = ImageToTextActionHelper.run_tesseract_ocr(
                action, image_to_text_input, is_image_to_text_debug_mode
            )
            result['engine'] = 'tesseractOCR'
        elif conversion_engine in ("paddleOCR", "easyOCR"):
            # easyOCR left the engine: an action that still names it runs PaddleOCR small.
            outputs, inputs_log, post_log, model_size = ImageToTextActionHelper.run_paddle_ocr(
                action, image_to_text_input
            )
            result['engine'] = 'paddleOCR'
            result['modelSize'] = model_size
        else:
            raise Exception('Unsupported OCR engine ' + str(conversion_engine))
        post_log += '\n final primary output was:{}'.format(
            outputs[0]
        )

        script_logger.log(post_log)
        extracted_text = outputs[0].strip()
        script_logger.get_action_log().update_result({
            **result,
            'preprocessing': [step for step in pre_log.split('\n')[1:] if step],
            'runs': ImageToTextActionHelper.ocr_runs(inputs_log),
            'text': extracted_text,
        })
        state[action["actionData"]["outputVarName"]] = extracted_text
        # Create summary: truncate text if too long
        if len(extracted_text) > 50:
            summary_text = extracted_text[:47] + '...'
        else:
            summary_text = extracted_text
        script_logger.get_action_log().set_summary("extracted text: '{}'".format(summary_text))

        # parsed-input post image feeds the log video (info+); skipped at error.
        if script_logger.should_log('info'):
            parsed_input_relative_path = 'imageToTextAction-parsed-input.png'
            parsed_input_script_logger = script_logger.copy()
            io_executor.submit(
                ImageToTextActionHelper.create_parsed_input_post_image,
                parsed_input_script_logger,
                image_to_text_input.copy(),
                extracted_text,
                parsed_input_relative_path
            )

    @staticmethod
    def create_parsed_input_post_image(
        thread_script_logger, parsed_input_image, extracted_text, parsed_input_relative_path
    ):
        thread_local_storage.script_logger = thread_script_logger
        thread_logger = ScriptLogger.get_logger()
        try:
            if len(parsed_input_image.shape) == 2:
                overlay_im = cv2.cvtColor(parsed_input_image, cv2.COLOR_GRAY2BGR)
            else:
                overlay_im = parsed_input_image.copy()

            height, width = overlay_im.shape[:2]
            font = cv2.FONT_HERSHEY_SIMPLEX
            font_scale = max(0.4, min(1.0, width / 600))
            thickness = 1
            line_height = int(30 * font_scale) + 10
            display_text = 'result: ' + (extracted_text if len(extracted_text) > 0 else '<no text detected>')

            # Wrap the OCR'd text to fit the image width
            lines = []
            current_line = ''
            for word in display_text.split(' '):
                candidate = word if current_line == '' else current_line + ' ' + word
                (candidate_width, _), _ = cv2.getTextSize(candidate, font, font_scale, thickness)
                if candidate_width > width - 20 and current_line != '':
                    lines.append(current_line)
                    current_line = word
                else:
                    current_line = candidate
            if current_line != '':
                lines.append(current_line)

            banner_height = line_height * len(lines) + 10
            banner = np.full((banner_height, width, 3), 255, dtype=np.uint8)
            text_y = line_height
            for line in lines:
                cv2.putText(banner, line, (10, text_y), font, font_scale, (0, 0, 0), thickness, cv2.LINE_AA)
                text_y += line_height

            overlay_im = np.vstack([overlay_im, banner])

            cv2.imwrite(thread_logger.get_log_path_prefix() + parsed_input_relative_path, overlay_im)
            thread_logger.get_action_log().set_post_file('image', parsed_input_relative_path)
        except Exception as e:
            thread_logger.log('Error creating imageToTextAction parsed input image: ' + str(e), level='error')

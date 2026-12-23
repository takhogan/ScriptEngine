# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import os
import threading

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
    def run_easy_ocr(action, image_to_text_input, easy_ocr_reader):
        post_log = ''
        inputs_log = ''

        if easy_ocr_reader is None:
            import easyocr  # the [ocr] extra
            script_logger.log('initializing easyOCR model...', level='debug')
            easy_ocr_reader = easyocr.Reader(['en'], verbose=False)
            script_logger.log('easyOCR model initialized', level='debug')

        script_logger.log('parsing text from image...', level='debug')
        results = easy_ocr_reader.readtext(image_to_text_input)

        # Get character whitelist from action data
        character_white_list = str(action["actionData"]["characterWhiteList"])

        outputs = [[]]

        # Every fragment is kept, whatever its confidence. A cut (this was 0.75) dropped whole words without a trace:
        # on 368 test crops it dropped 137 of 800 correct fragments, raised the character error rate from 11% to 46%,
        # and removed no junk, because easyOCR's detector returned nothing on crops with no text at all.
        for bbox, text, confidence in results:
            script_logger.log(f"Detected word: {text}", level='debug')
            script_logger.log(f"Bounding box: {bbox}", level='debug')
            script_logger.log(f"Confidence: {confidence}\n", level='debug')
            outputs[0].append(text)

        # Join all detected text first
        outputs[0] = ' '.join(outputs[0])

        # Apply character whitelist filter to the final output if specified
        if len(character_white_list) > 0:
            original_output = outputs[0]
            outputs[0] = ''.join(char for char in outputs[0] if char in character_white_list)
            script_logger.log(f"Applied character whitelist '{character_white_list}' to output: '{original_output}' -> '{outputs[0]}'", level='debug')

        input_results_log = 'Running easyOCR model with characterWhiteList {} and output was '.format(
            character_white_list if len(character_white_list) > 0 else 'none'
        ) + outputs[0]
        inputs_log += input_results_log + '\n'

        return outputs, inputs_log, post_log, easy_ocr_reader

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
    def handle_image_to_text(action, input_obj, state, io_executor, easy_ocr_reader):
        search_im = input_obj['screencap_im_bgr']
        # raw input (pre) image, kept at info+ so the action can be replayed.
        # When the input is an earlier action's logged output, this is that file.
        if script_logger.should_log('info'):
            log_image_file(script_logger, search_im, 'imageToTextAction-raw-input.png', 'pre')

        image_to_text_input, pre_log = ImageToTextActionHelper.preprocess_image(
            action, search_im
        )

        is_image_to_text_debug_mode = "runMode" in action["actionData"] and action["actionData"][
            "runMode"] == "debug"

        if action["actionData"]["conversionEngine"] == "tesseractOCR":
            outputs, inputs_log, post_log = ImageToTextActionHelper.run_tesseract_ocr(
                action, image_to_text_input, is_image_to_text_debug_mode
            )
        elif action["actionData"]["conversionEngine"] == "easyOCR":
            outputs, inputs_log, post_log, easy_ocr_reader = ImageToTextActionHelper.run_easy_ocr(
                action, image_to_text_input, easy_ocr_reader
            )
        else:
            raise Exception('Unsupported OCR engine' + action["actionData"]["conversionEngine"])
        post_log += '\n final primary output was:{}'.format(
            outputs[0]
        )

        script_logger.log(post_log)
        extracted_text = outputs[0].strip()
        script_logger.get_action_log().update_result({
            'engine': action["actionData"]["conversionEngine"],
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

        return easy_ocr_reader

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

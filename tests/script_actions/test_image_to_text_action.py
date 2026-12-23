# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import importlib
import os
from pathlib import Path

import numpy as np
import pytest
from ScriptEngine.common.enums import ScriptExecutionState
import ScriptEngine.system_script_action_executor as ssae_mod


def _image_to_text_action(conversion_engine):
    return {
        "actionName": "imageToTextAction",
        "actionData": {
            "targetSystem": "none",
            "conversionEngine": conversion_engine,
            "characterWhiteList": "",
            "increaseContrast": False,
            "invertColors": False,
            "targetType": "word",
            "outputVarName": "ocr_out",
        },
    }


def _require_module(module_name):
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if not os.environ.get('SCREENPLAN_REQUIRE_OCR'):
            # OCR is the [ocr] / [tesseract] extra. Set SCREENPLAN_REQUIRE_OCR=1
            # where it is installed, so a missing engine fails instead.
            pytest.skip('needs the [ocr] or [tesseract] extra: {}'.format(exc))
        pytest.fail(
            "Missing required OCR dependency '{}'. Install it in the test environment; "
            "these tests intentionally fail instead of skipping when OCR engines are absent. "
            "Original error: {}".format(module_name, exc)
        )


def test_image_to_text_action_easyocr(system_executor, base_context, run_queue, monkeypatch):
    _require_module("easyocr")
    executor, _, _ = system_executor
    screenshot = np.random.randint(0, 255, (30, 60, 3), dtype=np.uint8)
    monkeypatch.setattr(
        ssae_mod.DetectObjectHelper,
        "get_detect_area",
        lambda *_: {"screencap_im_bgr": screenshot},
    )
    action = _image_to_text_action("easyOCR")
    _, status, state, _, _, _ = executor.handle_action(action, {}, base_context, run_queue)
    assert status == ScriptExecutionState.SUCCESS
    assert isinstance(state["ocr_out"], str)


def test_easyocr_keeps_low_confidence_fragments():
    """No confidence cut: a fragment easyOCR is unsure of stays in the output instead of vanishing."""
    from ScriptEngine.helpers.image_to_text_action_helper import ImageToTextActionHelper

    class _Reader:
        def readtext(self, _image):
            box = [[0, 0], [10, 0], [10, 10], [0, 10]]
            return [(box, "Deep", 0.98), (box, "Lode", 0.31), (box, "x10", 0.04)]

    action = _image_to_text_action("easyOCR")
    outputs, inputs_log, _, _ = ImageToTextActionHelper.run_easy_ocr(action, np.zeros((10, 10), np.uint8), _Reader())
    assert outputs[0] == "Deep Lode x10"
    assert inputs_log.endswith("output was Deep Lode x10\n")


def test_image_to_text_action_tesseract(system_executor, base_context, run_queue, monkeypatch):
    _require_module("PIL")
    _require_module("tesserocr")
    tessdata_dir = Path("/opt/homebrew/share/tessdata")
    if not tessdata_dir.exists():
        pytest.fail(
            "tesserocr is installed but tessdata was not found at '{}'. "
            "Install Tesseract language data and set TESSDATA_PREFIX.".format(tessdata_dir)
        )
    monkeypatch.setenv("TESSDATA_PREFIX", str(tessdata_dir))
    _require_module("tesserocr")
    executor, _, _ = system_executor
    screenshot = np.random.randint(0, 255, (30, 60, 3), dtype=np.uint8)
    monkeypatch.setattr(
        ssae_mod.DetectObjectHelper,
        "get_detect_area",
        lambda *_: {"screencap_im_bgr": screenshot},
    )
    action = _image_to_text_action("tesseractOCR")
    try:
        _, status, state, _, _, _ = executor.handle_action(action, {}, base_context, run_queue)
    except RuntimeError as exc:
        pytest.fail(
            "Real tesserocr API failed to initialize. Ensure tesserocr is built/installed against the "
            "current local Tesseract installation and tessdata path. Original error: {}".format(exc)
        )
    assert status == ScriptExecutionState.SUCCESS
    assert isinstance(state["ocr_out"], str)

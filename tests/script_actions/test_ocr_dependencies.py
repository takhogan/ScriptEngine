# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import importlib
import os

import pytest


def test_required_ocr_modules_available():
    required_modules = ["paddleocr", "tesserocr", "PIL"]
    missing = []
    for module_name in required_modules:
        try:
            importlib.import_module(module_name)
        except ModuleNotFoundError:
            missing.append(module_name)

    if missing and not os.environ.get('SCREENPLAN_REQUIRE_OCR'):
        # The [ocr] and [tesseract] extras; SCREENPLAN_REQUIRE_OCR=1 makes a gap fail.
        pytest.skip('OCR extras not installed: {}'.format(', '.join(missing)))
    if missing:
        pytest.fail(
            "Missing OCR dependencies: {}. Install these packages in the test environment. "
            "This test intentionally fails so dependency gaps are addressed.".format(", ".join(missing))
        )

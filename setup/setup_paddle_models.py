# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""Downloads the PaddleOCR models of every modelSize into <engine checkout>/paddle_models.

imageToTextAction's paddleOCR engine reads its models from there
(ImageToTextActionHelper.paddle_model_dir), and script_engine.spec bundles the
folder, so a host never downloads a model in the middle of a run. Paddle keeps
them as paddle_models/official_models/<model name>/. Models already there are
not downloaded again.

    python setup/setup_paddle_models.py          # with the engine venv's python
"""
import os
import subprocess
import sys

# Every model ImageToTextActionHelper.PADDLE_MODELS names (tests/test_paddle_ocr.py
# keeps the two lists equal).
PADDLE_DETECTION_MODELS = ['PP-OCRv6_small_det', 'PP-OCRv6_medium_det', 'PP-OCRv5_server_det']
PADDLE_RECOGNITION_MODELS = ['PP-OCRv6_small_rec', 'PP-OCRv6_medium_rec', 'PP-OCRv5_server_rec']

base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.path.join(base_dir, 'paddle_models')

# The first Python without a wheel of the paddlepaddle venv_requirements.txt pins,
# which leaves PaddleOCR out from there on.
PADDLE_UNSUPPORTED_PYTHON = (3, 14)

_DOWNLOAD = '''
import sys
from paddleocr import TextDetection, TextRecognition
detection, recognition = sys.argv[1].split(","), sys.argv[2].split(",")
for name in detection:
    TextDetection(model_name=name, device="cpu")
    print("  " + name)
for name in recognition:
    TextRecognition(model_name=name, device="cpu")
    print("  " + name)
'''


def setup_paddle_models(env_python):
    """Fetches the models with the venv's paddleocr, in a child interpreter so this
    script runs from any python. Raises when the download fails."""
    version = tuple(int(part) for part in subprocess.check_output(
        [env_python, '-c', 'import sys; print(*sys.version_info[:2])']).split())
    if version >= PADDLE_UNSUPPORTED_PYTHON:
        raise RuntimeError(
            'the pinned paddlepaddle has no wheel for Python {}.{}, so this venv has no PaddleOCR. '
            'Make it with Python 3.10 to 3.13 for imageToTextAction\'s paddleOCR and for the '
            'controller\'s build.'.format(*version))
    print('Fetching PaddleOCR models into ' + MODEL_DIR)
    env = dict(os.environ, PADDLE_PDX_CACHE_HOME=MODEL_DIR)
    subprocess.run(
        [env_python, '-c', _DOWNLOAD, ','.join(PADDLE_DETECTION_MODELS), ','.join(PADDLE_RECOGNITION_MODELS)],
        env=env, check=True,
    )
    missing = [
        name for name in PADDLE_DETECTION_MODELS + PADDLE_RECOGNITION_MODELS
        if not os.path.isdir(os.path.join(MODEL_DIR, 'official_models', name))
    ]
    if missing:
        raise RuntimeError('PaddleOCR models missing after the download: ' + ', '.join(missing))


if __name__ == '__main__':
    setup_paddle_models(sys.executable)

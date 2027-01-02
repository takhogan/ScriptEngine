# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""The engine's bin/, where a developer can put the log video's H.264 encoder on
Windows (Cisco's openh264-1.8.0-win64.dll, which this repository doesn't carry), is
on the PATH whatever folder the preview generator is started in."""
import os
import subprocess
import sys

import ScriptEngine


def test_the_engines_bin_folder_is_on_the_path_from_another_working_folder(tmp_path):
    engine_dir = os.path.dirname(os.path.dirname(os.path.abspath(ScriptEngine.__file__)))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([engine_dir, os.environ.get('PYTHONPATH', '')]))
    path = subprocess.check_output(
        [sys.executable, '-c',
         'import os, ScriptEngine.script_log_preview_generator; print(os.environ["PATH"])'],
        cwd=tmp_path, env=env, encoding='utf-8')
    assert os.path.join(engine_dir, 'bin') in path.strip().split(os.pathsep)

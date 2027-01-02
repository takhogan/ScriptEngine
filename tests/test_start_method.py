# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""The engine starts on a Python whose freeze_support() sets the start method."""
import os
import subprocess
import sys

import ScriptEngine

MAIN = '''
import multiprocessing
# What 3.14.2's freeze_support does outside Windows as well.
multiprocessing.freeze_support = multiprocessing.get_start_method
from ScriptEngine import script_manager
script_manager.main()
'''


def test_the_engine_starts_when_freeze_support_has_set_the_start_method():
    """Every run on Python 3.14.2 ended in "context has already been set"."""
    engine_dir = os.path.dirname(os.path.dirname(os.path.abspath(ScriptEngine.__file__)))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([engine_dir, os.environ.get('PYTHONPATH', '')]))
    run = subprocess.run([sys.executable, '-c', MAIN], env=env, capture_output=True, encoding='utf-8')
    assert 'context has already been set' not in run.stderr
    assert '--script-name' in run.stderr, run.stderr  # argparse, asking for its arguments

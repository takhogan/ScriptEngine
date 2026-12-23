# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""A dropped copy of the ScriptLogger must not stop the run's log writer.

The engine hands threads a copy of the logger (`script_logger.copy()`): the
io-executor threads that draw a detect's, click's or drag's log images, and
others. A thread keeps its copy in `thread_local_storage` until its next task
replaces it, and then the old copy is freed. Copies used to inherit the
singleton's `__del__`, which queued the writer's stop sentinel on the
class-wide queue, so the first copy freed ended the one writer thread of the
process. Every later line of that process was queued and never written, to
stdout or to the run's stdout.txt. On 2026-12-03 a PiKVM run lost its main
process's lines 22 s in, when its second detect's log-image thread replaced
the first one's copy.
"""
import gc
import time

import pytest

from ScriptEngine.common.logging.script_logger import ScriptLogger, thread_local_storage


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.fixture
def logger(tmp_path):
    script_logger = ScriptLogger()
    saved = (script_logger.log_file_path, script_logger.log_to_stdout,
             script_logger.log_level, script_logger.log_header)
    log_path = tmp_path / 'stdout.txt'
    script_logger.set_log_file_path(str(log_path))
    script_logger.set_log_to_stdout(False)
    script_logger.set_log_level('info')
    script_logger.set_log_header('test')
    yield script_logger, log_path
    (script_logger.log_file_path, script_logger.log_to_stdout,
     script_logger.log_level, script_logger.log_header) = saved
    if hasattr(thread_local_storage, 'script_logger'):
        del thread_local_storage.script_logger


def _logged(log_path, text):
    return log_path.exists() and text in log_path.read_text(encoding='utf-8')


def test_freed_copy_does_not_stop_the_writer(logger):
    script_logger, log_path = logger
    script_logger.log('before the copy')
    assert _wait_for(lambda: _logged(log_path, 'before the copy'))

    copy = script_logger.copy()
    copy.log('from the copy')
    del copy
    gc.collect()

    script_logger.log('after the copy was freed')
    assert _wait_for(lambda: _logged(log_path, 'after the copy was freed')), \
        'the writer thread stopped when a copy of the logger was freed'


def test_replaced_thread_local_copy_does_not_stop_the_writer(logger):
    # The run's sequence: an io-executor thread keeps one detect's copy in
    # thread_local_storage until the next detect's task replaces it.
    script_logger, log_path = logger
    from concurrent.futures import ThreadPoolExecutor

    def draw_log_images(thread_script_logger, label):
        thread_local_storage.script_logger = thread_script_logger
        ScriptLogger.get_logger().log('log images for', label)

    with ThreadPoolExecutor(max_workers=1) as io_executor:
        io_executor.submit(draw_log_images, script_logger.copy(), 'detectObject-42').result()
        io_executor.submit(draw_log_images, script_logger.copy(), 'detectObject-44').result()
    gc.collect()

    script_logger.log('main process line after both detects')
    assert _wait_for(lambda: _logged(log_path, 'main process line after both detects')), \
        'the writer thread stopped when a thread-local copy of the logger was replaced'
    assert _logged(log_path, 'log images for detectObject-42')
    assert _logged(log_path, 'log images for detectObject-44')


def test_writer_survives_a_failing_write(logger, tmp_path):
    # A log file that cannot be opened for one line must not end the writer
    # for the rest of the run.
    script_logger, log_path = logger
    script_logger.set_log_file_path(str(tmp_path / 'missing-dir' / 'stdout.txt'))
    script_logger.log('lost line')
    time.sleep(0.3)
    script_logger.set_log_file_path(str(log_path))
    script_logger.log('line after the failed write')
    assert _wait_for(lambda: _logged(log_path, 'line after the failed write')), \
        'the writer thread stopped after one failed write'

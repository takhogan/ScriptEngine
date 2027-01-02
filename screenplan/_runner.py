# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""screenplan.run: run a script folder and answer its RunResult."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from typing import Iterable, Mapping, Optional, Sequence, Union

from screenplan.result import RunResult, ScreenplanError

PathLike = Union[str, 'os.PathLike[str]']
# How long past its own timeout a run gets to write its result before it is killed.
KILL_GRACE_SECONDS = 120
_STDERR_TAIL_BYTES = 64 * 1024


def device_arguments(devices) -> list:
    """--device values from {slot: uri or Device}, or from "slot=uri" strings."""
    if devices is None:
        return []
    if isinstance(devices, str):
        devices = [devices]
    if isinstance(devices, Mapping):
        values = []
        for slot, device in devices.items():
            uri = getattr(device, 'uri', device)
            if not isinstance(uri, str) or not uri:
                raise TypeError('devices[{!r}] is a device URI or a screenplan Device, not {!r}'.format(slot, device))
            values.append('{}={}'.format(slot, uri))
        return values
    values = []
    for value in devices:
        if not isinstance(value, str) or '=' not in value.split(':', 1)[0]:
            raise TypeError('a device binding is "slot=uri" (phone0=adb:SERIAL), not {!r}'.format(value))
        values.append(value)
    return values


class _StderrTee(threading.Thread):
    """Copies the run's log (its stderr) to ours as it comes, keeping the end for errors."""

    def __init__(self, stream, echo):
        super().__init__(daemon=True)
        self.stream, self.echo, self.tail = stream, echo, bytearray()

    def run(self):
        for line in iter(self.stream.readline, b''):
            self.tail += line
            del self.tail[:-_STDERR_TAIL_BYTES]
            if self.echo:
                try:
                    sys.stderr.write(line.decode('utf-8', 'replace'))
                    sys.stderr.flush()
                except Exception:
                    pass

    def text(self):
        return self.tail.decode('utf-8', 'replace')


def run(path: PathLike,
        devices: Union[Mapping[str, object], Sequence[str], None] = None,
        inputs: Union[Mapping[str, object], PathLike, None] = None,
        *,
        timeout: float = 1800,
        data_root: Optional[PathLike] = None,
        workspace: str = 'Default',
        approved_secrets: Optional[Iterable[str]] = None,
        allow_plugins: Optional[Iterable[str]] = None,
        log_level: str = 'info',
        started_by: str = 'library',
        env: Optional[Mapping[str, str]] = None,
        python: Optional[PathLike] = None,
        echo_log: bool = True) -> RunResult:
    """Run the script folder at ``path`` and answer its RunResult.

    ``devices`` binds slots: ``{"phone0": "adb:SERIAL"}`` (a URI, or a Device
    from screenplan.devices.connect), or ``["phone0=adb:SERIAL"]``; a ``sim:``
    device answers every slot. ``inputs`` is ``{name: value}`` (literals, never
    evaluated) or the path of such a JSON file. ``allow_plugins`` names the
    plugin actions the run may use (``["httpRequest"]``, ``["*"]`` for all);
    given, it replaces $SCREENPLAN_ALLOWED_PLUGINS for the run.

    The run is ``screenplan run`` in a child Python (``python``, default this
    one): the engine keeps process-wide state (its data root, its logger, a
    spawn start method, worker pools), so a run of its own keeps runs apart and
    leaves this process as it was. Its log goes to this process's stderr as it
    comes (``echo_log=False`` keeps it quiet).

    A run that fails is a RunResult with ``passed`` False, not an exception
    (``result.raise_for_status()`` raises). ScreenplanError means there is no
    result: the script folder is not one, an argument is wrong, the run was
    killed.

    Running a script runs its Python: its expressions and shellScript actions
    run with this user's access to this machine. Run only scripts you trust.
    """
    folder = os.path.abspath(os.fspath(path))
    if not os.path.isdir(folder):
        raise FileNotFoundError('no script folder at {}'.format(folder))
    argv = [os.fspath(python) if python else sys.executable, '-m', 'ScriptEngine.cli', 'run', folder, '--json',
            '--timeout', str(timeout), '--workspace', workspace, '--log-level', log_level,
            '--started-by', started_by]
    for value in device_arguments(devices):
        argv += ['--device', value]
    if data_root is not None:
        argv += ['--data-root', os.path.abspath(os.fspath(data_root))]
    if approved_secrets is not None:
        argv += ['--approved-secrets'] + [str(name) for name in approved_secrets]
    for name in ([allow_plugins] if isinstance(allow_plugins, str) else allow_plugins or []):
        argv += ['--allow-plugin', str(name)]

    temporary = None
    try:
        if isinstance(inputs, Mapping):
            temporary = tempfile.NamedTemporaryFile('w', suffix='.json', prefix='screenplan-inputs-', delete=False,
                                                    encoding='utf-8')
            with temporary:
                json.dump(dict(inputs), temporary)
            argv += ['--inputs', temporary.name]
        elif inputs is not None:
            argv += ['--inputs', os.path.abspath(os.fspath(inputs))]
        child_env = dict(os.environ)
        child_env.update(env or {})
        child_env.setdefault('PYTHONUTF8', '1')
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=child_env)
        tee = _StderrTee(process.stderr, echo_log)
        tee.start()
        killed = threading.Event()

        def kill():
            killed.set()
            process.kill()

        timer = threading.Timer(timeout + KILL_GRACE_SECONDS, kill)
        timer.daemon = True
        timer.start()
        try:
            stdout = process.stdout.read()
            process.wait()
        finally:
            timer.cancel()
            process.stdout.close()
        tee.join(5)
        if killed.is_set():
            raise ScreenplanError('the run did not end within {} s of its timeout and was killed; log:\n{}'.format(
                KILL_GRACE_SECONDS, tee.text()[-4000:]))
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary.name)
            except OSError:
                pass
    try:
        document = json.loads(stdout.decode('utf-8'))
    except ValueError:
        raise ScreenplanError('screenplan run exited {} with no run-result.json: {}'.format(
            process.returncode, tee.text()[-4000:].strip() or '(no output)'))
    return RunResult.from_dict(document)

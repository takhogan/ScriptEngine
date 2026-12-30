# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""RunResult: a run's run-result.json, typed (the run contract, A4)."""
from __future__ import annotations

import datetime
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

PASSED = 'passed'
FAILED = 'failed'
TIMED_OUT = 'timed_out'
CANCELLED = 'cancelled'
NEEDS_APPROVAL = 'needs_approval'
NEEDS_USER = 'needs_user'
ERROR = 'error'
STATUSES = (PASSED, FAILED, TIMED_OUT, CANCELLED, NEEDS_APPROVAL, NEEDS_USER, ERROR)


class ScreenplanError(Exception):
    """A run that could not start or did not answer with a run-result.json."""


class ScriptRunFailed(ScreenplanError):
    """RunResult.raise_for_status() on a run that did not pass."""

    def __init__(self, result: 'RunResult'):
        super().__init__(result.summary())
        self.result = result


def _parse_time(value: Optional[str]) -> Optional[datetime.datetime]:
    if not value:
        return None
    return datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))


@dataclass(frozen=True)
class RunError:
    """Why a run did not pass: one of run-result.json's error codes, a message,
    and the failing action as "{actionName}-{actionGroup}" when known."""
    code: str
    message: str
    action: Optional[str] = None


@dataclass(frozen=True)
class ScriptInfo:
    name: Optional[str]
    id: Optional[str]
    commit: Optional[str]
    path: Optional[str]


@dataclass(frozen=True)
class RunResult:
    """One run's answer. ``raw`` is run-result.json as written; the fields
    below are its typed view (version 1)."""
    status: str
    exit_code: int
    script: ScriptInfo
    run_id: Optional[str]
    devices: Dict[str, str]
    started_at: Optional[datetime.datetime]
    ended_at: Optional[datetime.datetime]
    # {name: value}: each output's value (run-result.json's outputs[name].value).
    outputs: Dict[str, Any]
    error: Optional[RunError]
    needs_approval: Optional[Dict[str, Any]]
    needs_user: Optional[Dict[str, Any]]
    started_by: Optional[str]
    run_folder: Optional[Path]
    engine: Dict[str, Any]
    raw: Dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, document: Mapping[str, Any]) -> 'RunResult':
        if document.get('version') != 1:
            raise ScreenplanError('run-result.json version {!r}: this library reads version 1'.format(
                document.get('version')))
        error = document.get('error')
        script = document.get('script') or {}
        return cls(
            status=document['status'],
            exit_code=int(document['exitCode']),
            script=ScriptInfo(script.get('name'), script.get('id'), script.get('commit'), script.get('path')),
            run_id=document.get('runId'),
            devices=dict(document.get('devices') or {}),
            started_at=_parse_time(document.get('startedAt')),
            ended_at=_parse_time(document.get('endedAt')),
            outputs={name: (output or {}).get('value') for name, output in (document.get('outputs') or {}).items()},
            error=None if not error else RunError(error.get('code'), error.get('message'), error.get('action')),
            needs_approval=document.get('needsApproval'),
            needs_user=document.get('needsUser'),
            started_by=document.get('startedBy'),
            run_folder=Path(document['runFolder']) if document.get('runFolder') else None,
            engine=dict(document.get('engine') or {}),
            raw=dict(document),
        )

    @classmethod
    def from_file(cls, path: Union[str, os.PathLike]) -> 'RunResult':
        """A run-result.json, or the run folder holding one."""
        path = Path(path)
        if path.is_dir():
            path = path / 'run-result.json'
        with open(path, encoding='utf-8') as result_file:
            return cls.from_dict(json.load(result_file))

    @property
    def passed(self) -> bool:
        return self.status == PASSED

    @property
    def failing_action(self) -> Optional[str]:
        return self.error.action if self.error else None

    def raise_for_status(self) -> 'RunResult':
        """Raises ScriptRunFailed unless the run passed; answers itself."""
        if not self.passed:
            raise ScriptRunFailed(self)
        return self

    def failing_screenshots(self) -> List[Path]:
        """The screenshots the failing action worked on, latest last: its
        ``*-{action}-capture.png`` files anywhere in the run folder. Empty when
        no action failed, or it took none."""
        action = self.failing_action
        if not action or self.run_folder is None or not self.run_folder.is_dir():
            return []
        pattern = re.compile(r'^(\d+)-' + re.escape(action) + r'-capture\.png$')
        found = []
        for folder, _, files in os.walk(self.run_folder):
            for name in files:
                match = pattern.match(name)
                if match:
                    path = Path(folder) / name
                    found.append((path.stat().st_mtime, int(match.group(1)), path))
        return [path for _, _, path in sorted(found)]

    @property
    def failing_screenshot(self) -> Optional[Path]:
        """The last screenshot of the failing action, or None."""
        shots = self.failing_screenshots()
        return shots[-1] if shots else None

    def summary(self) -> str:
        """One readable paragraph: status, error, failing action, its
        screenshot, the run folder."""
        name = self.script.name or '(script)'
        if self.passed:
            return '{} passed (run folder {})'.format(name, self.run_folder)
        parts = ['{} {}'.format(name, self.status)]
        if self.error:
            parts.append('{}: {}'.format(self.error.code, self.error.message))
            if self.error.action:
                parts.append('failing action {}'.format(self.error.action))
        screenshot = self.failing_screenshot
        if screenshot:
            parts.append('screenshot {}'.format(screenshot))
        parts.append('run folder {}'.format(self.run_folder))
        return '; '.join(parts)

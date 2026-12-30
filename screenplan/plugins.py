# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""screenplan.plugins: the interface a plugin action implements (H1).

A plugin is a Python distribution that declares an entry point in the group
``screenplan.actions``. The entry point names an ``ActionPlugin`` (a class or an
instance)::

    # the plugin's pyproject.toml
    [project.entry-points."screenplan.actions"]
    httpRequest = "screenplan_http:HttpRequest"

    # screenplan_http/__init__.py
    from screenplan.plugins import ActionPlugin, ActionResult

    class HttpRequest(ActionPlugin):
        name = 'httpRequest'
        title = 'HTTP request'
        schema = {'type': 'object', 'properties': {'url': {'type': 'string'}}, 'required': ['url']}
        targets = ('none',)

        def run(self, action_data, context):
            ...
            return ActionResult(output={'status': 200})

A script uses it through the one generic action type ``pluginAction``, whose
``actionData`` is::

    {"plugin": "httpRequest",       the plugin's name
     "targetSystem": "none",        or a device slot, for a plugin that acts on a device
     "outputVarName": "response",   the variable ActionResult.output goes to ('' for none)
     "params": {...},               the plugin's own actionData, checked against its schema
     "pluginSchema": {...},         the schema the editor built the form from (a copy, for
                                    editing with no host; the engine uses the installed one)
     "pluginVersion": "0.1.0"}      the version the editor saw (informational)

``run(action_data, context)`` receives ``params`` with its expressions
evaluated (``x-screenplan-input``, below), defaults filled in, and its values
coerced to the schema's types, and answers an ``ActionResult`` whose fields
are those a ``-result.json`` records: its ``status``, its ``summary``, the
``fields`` written into the action's result file, and the ``output`` and
``variables`` that go to the script's state.

Schema keywords of ours, all optional, on a property:

* ``x-screenplan-input``: ``"expression"`` (a Python expression evaluated
  against the script's variables, as conditions are), ``"template"`` (text in
  which ``{expression}`` is replaced by the expression's value; ``{{`` and
  ``}}`` are literal braces), or ``"literal"`` (the default).
* ``x-screenplan-secret``: true for a property that names a secret (its
  value is a secret's name, never the secret). The editor says so; the
  plugin reads the value through ``context.get_secret``.
* ``x-screenplan-widget``: ``"textarea"`` for a long text field.

Nothing a plugin does is sandboxed: a plugin is code, which is why a host
runs only the plugins its allowlist names (docs/plugins.md).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Sequence

ENTRY_POINT_GROUP = 'screenplan.actions'
PLUGIN_ACTION = 'pluginAction'

SUCCESS = 'success'
FAILURE = 'failure'
STATUSES = (SUCCESS, FAILURE)

# What a plugin's targets can hold: 'none' for a plugin that needs no device,
# 'device' for one that acts on the device its action's targetSystem names.
TARGET_NONE = 'none'
TARGET_DEVICE = 'device'


@dataclass
class ActionResult:
    """What one run of a plugin action did.

    ``status``: ``success`` or ``failure``. A failure is the same as a detect
    that found nothing: the action's firstMatch siblings are tried next, and
    an out-of-attempts handler runs once its attempts are spent. A plugin that
    cannot run at all (a bug, a missing dependency) raises instead, which
    ends the run as an error.
    ``output``: what the action's ``outputVarName`` receives (nothing when the
    action has none, or when the output is None).
    ``variables``: more script variables to set, {name: value}.
    ``fields``: JSON-safe details for the action's ``-result.json``
    (``fields.result``); never put a secret here.
    ``summary``: one line for the action log.
    """

    status: str = SUCCESS
    output: Any = None
    variables: Dict[str, Any] = field(default_factory=dict)
    fields: Dict[str, Any] = field(default_factory=dict)
    summary: Optional[str] = None

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError('ActionResult.status is {}, not {!r}'.format(' or '.join(STATUSES), self.status))

    @property
    def succeeded(self) -> bool:
        return self.status == SUCCESS

    @classmethod
    def failure(cls, summary: str, **kwargs) -> 'ActionResult':
        return cls(status=FAILURE, summary=summary, **kwargs)


class ActionPlugin:
    """Base class for a plugin action. Subclasses set ``name`` and ``schema``
    and implement ``run``; the rest is optional."""

    #: The name scripts use (pluginAction's actionData.plugin), and the name the
    #: allowlist and the entry point use. Letters, digits and underscores.
    name: str = ''
    #: JSON Schema (draft 2020-12) for the action's params: an object schema.
    schema: Dict[str, Any] = {'type': 'object', 'properties': {}}
    #: A short title for the editor's form.
    title: str = ''
    #: A paragraph for the editor and for agents.
    description: str = ''
    #: 'none', 'device' or both (see TARGET_NONE, TARGET_DEVICE).
    targets: Sequence[str] = (TARGET_NONE,)

    def run(self, action_data: Dict[str, Any], context: 'PluginContext') -> ActionResult:  # pragma: no cover
        raise NotImplementedError


class PluginContext:
    """What the engine gives a plugin's ``run``. The engine's own implementation
    is ScriptEngine.plugins.EnginePluginContext; tests can build one with
    ``ScriptEngine.plugins.EnginePluginContext.for_test``.

    * ``target``: the action's targetSystem ('none' or a slot).
    * ``device(target=None)``: the device the target names, a PluginDevice:
      ``kind`` (adb, python for this machine's screen, kvm, ios, sim, file),
      ``device_id``, ``slot``, ``serial`` (an adb serial, else None),
      ``width``, ``height``, ``screenshot()`` (BGR numpy array) and
      ``manager`` (the engine's device manager, for what the rest lacks).
    * ``get_secret(name)``: a secret's value, through the run's secret lookup
      (the controller's store when attached to one, else the keychain,
      SCREENPLAN_SECRET_<NAME>, SCREENPLAN_SECRETS_DIR) and its secret gate
      (--approved-secrets). The value is remembered, and ``redact`` and every
      log line, summary and result field the engine writes for the action
      replace it with ``***``.
    * ``redact(value)``: ``value`` (a str, or a dict/list of them) with every
      secret read so far replaced.
    * ``mark_secret(value)``: treats ``value``, something made from a secret
      (a base64 token, the secret as it appears in a URL), as a secret too.
    * ``log(*parts, level='info')``: a line in the run's log, redacted.
    * ``add_file(name, text)``: a text file among the action's log files, redacted.
    * ``variables``: the script's variables (read them; set them through ActionResult).
    * ``eval(expression)``: a Python expression against the script's variables.
    * ``render(text)``: text with each ``{expression}`` replaced by its value, as
      a template param is (for templates inside an object param).
    * ``run_folder``, ``script_name``, ``script_folder``, ``timeout_seconds``
      (until the run's end time, or None).
    """


def match_from_box(screenshot, x, y, width, height, score=1.0, n_matches=1):
    """A match in the shape detectObject answers (a ScreenPlanImage, input type
    ``shape``), for the box (x, y, width, height) in ``screenshot`` (a BGR numpy
    array the size of the device's screen). A mouse action given it as its
    input expression clicks inside the box, as on a detect's match, and a
    later detect can search inside it."""
    import numpy as np
    from ScriptEngine.common.types import ScreenPlanImage
    height_px, width_px = screenshot.shape[0:2]
    x0 = max(0, min(int(round(x)), width_px - 1))
    y0 = max(0, min(int(round(y)), height_px - 1))
    x1 = max(x0 + 1, min(int(round(x + width)), width_px))
    y1 = max(y0 + 1, min(int(round(y + height)), height_px))
    matched_area = screenshot[y0:y1, x0:x1].copy()
    output_mask = np.full(matched_area.shape[0:2], 255, dtype=np.uint8)
    return ScreenPlanImage(
        input_type='shape',
        point=(x0, y0),
        output_mask=output_mask,
        matched_area=matched_area,
        height=y1 - y0,
        width=x1 - x0,
        original_image=screenshot,
        original_image_blurred=None,
        original_height=height_px,
        original_width=width_px,
        score=float(score),
        n_matches=n_matches,
        detect_object_result=True,
    )


__all__ = ['ENTRY_POINT_GROUP', 'PLUGIN_ACTION', 'SUCCESS', 'FAILURE', 'TARGET_NONE', 'TARGET_DEVICE',
           'ActionResult', 'ActionPlugin', 'PluginContext', 'match_from_box']

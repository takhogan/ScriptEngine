# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Plugin actions in the engine (H1): finding them, the allowlist, the load
check, and running a pluginAction.

The interface plugins implement is screenplan.plugins; docs/plugins.md is the
guide. In short:

* **Finding plugins.** Every entry point in the group ``screenplan.actions``
  that this Python can see is a plugin, named by the entry point's name. A
  folder in ``SCREENPLAN_PLUGIN_PATH`` (os.pathsep-separated) and
  ``{data root}/plugins`` are added to the search: that is where a bundled
  engine (the controller's PyInstaller build) finds plugins installed after it
  was built, with ``pip install --target``.
* **The allowlist.** A plugin is code, so none runs unless the run's
  allowlist names it: ``SCREENPLAN_ALLOWED_PLUGINS``, names separated by
  commas or spaces, ``*`` for every installed plugin. Unset or empty, nothing
  is allowed. ``screenplan run --allow-plugin NAME`` sets it; the controller
  sets it from ``allowedPlugins`` in its server_config.json. A plugin that is
  not allowed is never imported, not even to list it.
* **The load check.** A script holding a pluginAction whose plugin is not
  installed, or not allowed, fails to load (PluginUnavailableError, run-result
  error code PLUGIN_UNAVAILABLE), naming the plugin, before any action runs.
* **Running.** ``run_plugin_action`` evaluates the action's params against the
  script's variables as the plugin's schema says, checks them against it,
  calls the plugin's ``run`` and puts its ActionResult into the state and the
  action's ``-result.json``.
"""
import json
import os
import sys
import threading

from screenplan.plugins import (ENTRY_POINT_GROUP, PLUGIN_ACTION, SUCCESS, TARGET_DEVICE, TARGET_NONE, ActionPlugin,
                                ActionResult, PluginContext)

ALLOWED_ENV = 'SCREENPLAN_ALLOWED_PLUGINS'
PLUGIN_PATH_ENV = 'SCREENPLAN_PLUGIN_PATH'
ALLOW_ALL = '*'
LIST_VERSION = 1
# How long a string in a recorded param or field may be before it is cut.
_MAX_RECORDED_TEXT = 2000
REDACTED = '***'


class PluginUnavailableError(Exception):
    """A pluginAction's plugin cannot run here: not installed, not allowed, or broken."""

    NOT_INSTALLED = 'not-installed'
    NOT_ALLOWED = 'not-allowed'
    CONFLICT = 'conflict'
    BROKEN = 'broken'

    def __init__(self, plugin, reason, detail='', script=None, action=None):
        self.plugin = plugin
        self.reason = reason
        self.detail = detail
        self.script = script
        self.action = action
        super().__init__(self.describe())

    def describe(self):
        where = ''
        if self.script:
            where = ' (script {}{})'.format(self.script, ', action ' + self.action if self.action else '')
        if self.reason == self.NOT_INSTALLED:
            text = 'plugin {!r} is not installed on this host{}: install the package that provides it'.format(
                self.plugin, where)
        elif self.reason == self.NOT_ALLOWED:
            text = ('plugin {!r} is installed but not allowed on this host{}: add it to the allowlist '
                    '({}; allowedPlugins in the controller\'s server_config.json, or screenplan run '
                    '--allow-plugin {})').format(self.plugin, where, ALLOWED_ENV, self.plugin)
        elif self.reason == self.CONFLICT:
            text = 'plugin {!r} is provided by more than one installed package{}'.format(self.plugin, where)
        else:
            text = 'plugin {!r} could not be loaded{}'.format(self.plugin, where)
        return text + (': ' + self.detail if self.detail else '')


class PluginActionError(Exception):
    """A pluginAction that cannot be run as written: params its plugin's schema
    rejects, a target the plugin does not act on, a result that is not one."""


# ---------------------------------------------------------------- allowlist


def allowlist(environ=None):
    """The run's allowlist: ALLOW_ALL, or a frozenset of names (empty: nothing)."""
    environ = os.environ if environ is None else environ
    value = (environ.get(ALLOWED_ENV) or '').replace(',', ' ').split()
    if ALLOW_ALL in value:
        return ALLOW_ALL
    return frozenset(value)


def is_allowed(name, allowed=None):
    allowed = allowlist() if allowed is None else allowed
    return allowed == ALLOW_ALL or name in allowed


def allowlist_value(names):
    """The SCREENPLAN_ALLOWED_PLUGINS value for a list of names."""
    names = [str(name).strip() for name in (names or []) if str(name).strip()]
    return ALLOW_ALL if ALLOW_ALL in names else ','.join(sorted(set(names)))


# ---------------------------------------------------------------- discovery


def plugin_path(environ=None):
    """The extra folders plugins are found in, in order."""
    environ = os.environ if environ is None else environ
    folders = [folder for folder in (environ.get(PLUGIN_PATH_ENV) or '').split(os.pathsep) if folder]
    data_root = environ.get('SCREENPLAN_DATA_ROOT')
    if not data_root:
        try:
            from ScriptEngine.common.constants.script_engine_constants import DATA_ROOT as data_root
        except Exception:
            data_root = None
    if data_root:
        folders.append(os.path.join(data_root, 'plugins'))
    return [os.path.abspath(folder) for folder in folders if os.path.isdir(folder)]


class PluginInfo:
    """One installed plugin, from its entry point: nothing of it is imported."""

    def __init__(self, entry_point, folder=None):
        self.entry_point = entry_point
        self.name = entry_point.name
        self.value = entry_point.value
        dist = getattr(entry_point, 'dist', None)
        self.distribution = getattr(dist, 'name', None) if dist is not None else None
        if dist is not None and not self.distribution:
            self.distribution = dist.metadata.get('Name')
        self.version = getattr(dist, 'version', None) if dist is not None else None
        self.license = None
        if dist is not None:
            try:
                self.license = dist.metadata.get('License-Expression') or dist.metadata.get('License')
            except Exception:
                self.license = None
        self.folder = folder
        self.conflicts = []

    def describe(self):
        return '{} {}'.format(self.distribution or self.value, self.version or '')


_lock = threading.RLock()
_discovered = None
_loaded = {}
# The plugin path folders discover() put on sys.path.
_added_folders = []


def _entry_points():
    from importlib import metadata
    try:
        return list(metadata.entry_points(group=ENTRY_POINT_GROUP))
    except TypeError:  # Python before 3.10's selectable entry points
        return list(metadata.entry_points().get(ENTRY_POINT_GROUP, []))


def discover(refresh=False, environ=None):
    """{name: PluginInfo} for every installed plugin. A name two packages claim
    is kept with its `conflicts`, and refused when loaded."""
    global _discovered
    with _lock:
        if _discovered is not None and not refresh:
            return _discovered
        folders = plugin_path(environ)
        # A folder an earlier discovery added and the plugin path no longer names goes.
        for folder in list(_added_folders):
            if folder not in folders:
                _added_folders.remove(folder)
                if folder in sys.path:
                    sys.path.remove(folder)
        for folder in folders:
            if folder not in sys.path:
                sys.path.append(folder)
                _added_folders.append(folder)
        found = {}
        seen = set()
        for entry_point in _entry_points():
            info = PluginInfo(entry_point)
            key = (info.name, info.value, info.distribution)
            if key in seen:  # the same package seen twice on sys.path
                continue
            seen.add(key)
            if info.name in found:
                found[info.name].conflicts.append(info.describe())
            else:
                found[info.name] = info
        _discovered = found
        if refresh:
            _loaded.clear()
        return found


def reset():
    """Forget what was found and loaded (tests, and a new plugin path)."""
    global _discovered
    with _lock:
        _discovered = None
        _loaded.clear()


def _check_plugin_object(name, plugin):
    if isinstance(plugin, type):
        plugin = plugin()
    if not callable(getattr(plugin, 'run', None)):
        raise PluginUnavailableError(name, PluginUnavailableError.BROKEN, 'its entry point has no run(action_data, context)')
    declared = getattr(plugin, 'name', None) or name
    if declared != name:
        raise PluginUnavailableError(name, PluginUnavailableError.BROKEN,
                                     'its entry point is named {!r} but the plugin calls itself {!r}'.format(
                                         name, declared))
    schema = getattr(plugin, 'schema', None)
    if not isinstance(schema, dict) or schema.get('type', 'object') != 'object':
        raise PluginUnavailableError(name, PluginUnavailableError.BROKEN, 'its schema is not an object schema')
    targets = tuple(getattr(plugin, 'targets', None) or (TARGET_NONE,))
    if not targets or any(target not in (TARGET_NONE, TARGET_DEVICE) for target in targets):
        raise PluginUnavailableError(name, PluginUnavailableError.BROKEN,
                                     'its targets are {!r}; each is {!r} or {!r}'.format(targets, TARGET_NONE,
                                                                                         TARGET_DEVICE))
    return plugin


def check_available(name, allowed=None, environ=None):
    """The PluginInfo for `name`, or PluginUnavailableError. Imports nothing."""
    plugins = discover(environ=environ)
    info = plugins.get(name)
    if info is None:
        raise PluginUnavailableError(name, PluginUnavailableError.NOT_INSTALLED)
    if not is_allowed(name, allowlist(environ) if allowed is None else allowed):
        raise PluginUnavailableError(name, PluginUnavailableError.NOT_ALLOWED)
    if info.conflicts:
        raise PluginUnavailableError(name, PluginUnavailableError.CONFLICT,
                                     ', '.join([info.describe()] + info.conflicts))
    return info


def load_plugin(name, allowed=None, environ=None):
    """The plugin object named `name`, imported only once it is allowed."""
    info = check_available(name, allowed=allowed, environ=environ)
    with _lock:
        if name in _loaded:
            return _loaded[name]
        try:
            plugin = info.entry_point.load()
        except Exception as e:
            raise PluginUnavailableError(name, PluginUnavailableError.BROKEN,
                                         '{}: {}'.format(type(e).__name__, e)) from e
        plugin = _check_plugin_object(name, plugin)
        plugin._screenplan_info = info
        _loaded[name] = plugin
        return plugin


# ---------------------------------------------------------------- the load check


def plugin_actions(action_rows):
    for row in action_rows or []:
        for action in row.get('actions', []):
            if action.get('actionName') == PLUGIN_ACTION:
                yield action


def check_script_plugins(script_name, action_rows, allowed=None, environ=None):
    """Raises PluginUnavailableError for the first pluginAction in the script
    whose plugin is not installed or not allowed here. Imports nothing."""
    for action in plugin_actions(action_rows):
        name = (action.get('actionData') or {}).get('plugin') or ''
        label = '{}-{}'.format(action.get('actionName'), action.get('actionGroup'))
        if not name:
            raise PluginActionError('{} in script {} names no plugin (actionData.plugin is empty)'.format(
                label, script_name))
        try:
            check_available(name, allowed=allowed, environ=environ)
        except PluginUnavailableError as e:
            e.script, e.action = script_name, label
            e.args = (e.describe(),)
            raise


# ---------------------------------------------------------------- listing


def describe_plugins(allowed=None, environ=None, refresh=True):
    """What this host has: every installed plugin with whether it is allowed,
    and, for an allowed one, its schema (only an allowed plugin is imported)."""
    allowed = allowlist(environ) if allowed is None else allowed
    entries = []
    for name, info in sorted(discover(refresh=refresh, environ=environ).items()):
        entry = {
            'name': name,
            'distribution': info.distribution,
            'version': info.version,
            'license': info.license,
            'entryPoint': info.value,
            'allowed': is_allowed(name, allowed),
            'title': None,
            'description': None,
            'targets': None,
            'schema': None,
            'error': None,
        }
        if info.conflicts:
            entry['error'] = 'also provided by ' + ', '.join(info.conflicts)
        elif entry['allowed']:
            try:
                plugin = load_plugin(name, allowed=allowed, environ=environ)
                entry.update({
                    'title': getattr(plugin, 'title', '') or name,
                    'description': getattr(plugin, 'description', '') or '',
                    'targets': list(getattr(plugin, 'targets', None) or (TARGET_NONE,)),
                    'schema': plugin.schema,
                })
            except PluginUnavailableError as e:
                entry['error'] = e.detail or str(e)
        entries.append(entry)
    return {
        'version': LIST_VERSION,
        'allowlist': ALLOW_ALL if allowed == ALLOW_ALL else sorted(allowed),
        'pluginPath': plugin_path(environ),
        'plugins': entries,
    }


def list_plugins_tool(request):
    """agent_tools list-plugins: the request may hold `allowed` (a list, or
    '*'), else the environment's allowlist is used."""
    allowed = request.get('allowed') if isinstance(request, dict) else None
    if allowed is not None:
        allowed = ALLOW_ALL if allowed == ALLOW_ALL or ALLOW_ALL in list(allowed) else frozenset(allowed)
    return describe_plugins(allowed=allowed)


# ---------------------------------------------------------------- params


def _json_type_ok(kind, value):
    return {
        'string': isinstance(value, str),
        'integer': isinstance(value, int) and not isinstance(value, bool),
        'number': isinstance(value, (int, float)) and not isinstance(value, bool),
        'boolean': isinstance(value, bool),
        'object': isinstance(value, dict),
        'array': isinstance(value, list),
        'null': value is None,
    }.get(kind, True)


def _coerce(schema, value):
    """An editor value (text from a form) as the type the schema asks for."""
    kinds = schema.get('type')
    kinds = [kinds] if isinstance(kinds, str) else list(kinds or [])
    if not kinds or any(_json_type_ok(kind, value) for kind in kinds):
        return value
    if isinstance(value, str):
        text = value.strip()
        for kind in kinds:
            try:
                if kind == 'integer':
                    return int(text)
                if kind == 'number':
                    return float(text)
                if kind == 'boolean' and text.lower() in ('true', 'false'):
                    return text.lower() == 'true'
                if kind in ('object', 'array'):
                    if text == '':
                        return {} if kind == 'object' else []
                    parsed = json.loads(text)
                    if _json_type_ok(kind, parsed):
                        return parsed
                if kind == 'null' and text == '':
                    return None
            except (ValueError, TypeError):
                continue
    if 'integer' in kinds and isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def render_template(text, evaluate):
    """`text` with each {expression} replaced by str(evaluate(expression));
    {{ and }} are literal braces."""
    out = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == '{':
            if text.startswith('{{', i):
                out.append('{')
                i += 2
                continue
            depth, j = 1, i + 1
            while j < len(text) and depth:
                if text[j] == '{':
                    depth += 1
                elif text[j] == '}':
                    depth -= 1
                j += 1
            if depth:
                raise PluginActionError('unclosed {{ in template {!r}'.format(text))
            out.append(str(evaluate(text[i + 1:j - 1])))
            i = j
            continue
        if char == '}' and text.startswith('}}', i):
            out.append('}')
            i += 2
            continue
        out.append(char)
        i += 1
    return ''.join(out)


def _accepts_text(schema):
    kinds = schema.get('type')
    kinds = [kinds] if isinstance(kinds, str) else list(kinds or [])
    if any(isinstance(option, str) for option in schema.get('enum') or []):
        return True
    return not kinds or 'string' in kinds


def _input_mode(schema):
    return schema.get('x-screenplan-input') or 'literal'


def prepare_params(schema, params, evaluate, unwrap):
    """The params a plugin's run gets: defaults filled in, expressions and
    templates evaluated (`evaluate(expression)`), values coerced to the
    schema's types. `unwrap(value)` turns a secret from the state into its
    value (and remembers it for redaction)."""
    params = dict(params or {})
    properties = schema.get('properties') or {}
    prepared = {}
    for name, value in params.items():
        prop = properties.get(name)
        if not isinstance(prop, dict):
            prepared[name] = value
            continue
        mode = _input_mode(prop)
        if mode == 'expression' and isinstance(value, str):
            value = unwrap(evaluate(value)) if value.strip() != '' else None
            if value is None and name not in (schema.get('required') or []):
                continue
        elif mode == 'template' and isinstance(value, str):
            value = render_template(value, lambda expression: unwrap(evaluate(expression)))
        elif mode == 'literal' and value == '' and not _accepts_text(prop) and name not in (schema.get('required') or []):
            # An optional number, flag, object or list the editor's form left
            # empty: unset, so the schema's default applies.
            continue
        prepared[name] = _coerce(prop, value)
    for name, prop in properties.items():
        if name not in prepared and isinstance(prop, dict) and 'default' in prop:
            prepared[name] = json.loads(json.dumps(prop['default']))
    return prepared


SECRET_KEYWORD = 'x-screenplan-secret'


def secret_names(schema, params):
    """The secret names `params` holds in the fields `schema` marks
    x-screenplan-secret, at any depth (httpRequest's secretName,
    browserSteps' steps[].secret), in order, once each."""
    found = []

    def walk(prop, value, depth):
        if not isinstance(prop, dict) or depth > 8:
            return
        if prop.get(SECRET_KEYWORD) is True:
            if isinstance(value, str) and value.strip() and value.strip() not in found:
                found.append(value.strip())
            return
        if isinstance(value, dict):
            properties = prop.get('properties') or {}
            extra = prop.get('additionalProperties')
            for key, inner in value.items():
                walk(properties.get(key, extra if isinstance(extra, dict) else None), inner, depth + 1)
        elif isinstance(value, list):
            items = prop.get('items')
            for index, inner in enumerate(value):
                walk(items[index] if isinstance(items, list) and index < len(items) else items, inner, depth + 1)

    walk(schema, params, 0)
    return found


def validate_params(schema, params, plugin_name):
    try:
        import jsonschema
    except ImportError:  # the contracts bring jsonschema; without it, no check
        return
    validator_class = jsonschema.validators.validator_for(schema, default=jsonschema.Draft202012Validator)
    errors = sorted(validator_class(schema).iter_errors(params), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        where = '/'.join(str(part) for part in first.absolute_path) or '(params)'
        raise PluginActionError('params for plugin {} do not fit its schema: {}: {}{}'.format(
            plugin_name, where, first.message, ' (and {} more)'.format(len(errors) - 1) if len(errors) > 1 else ''))


# ---------------------------------------------------------------- redaction


class Redactor:
    def __init__(self):
        self.secrets = set()

    def add(self, value):
        if isinstance(value, str) and value:
            self.secrets.add(value)
        return value

    def __call__(self, value):
        if not self.secrets:
            return value
        if isinstance(value, str):
            for secret in sorted(self.secrets, key=len, reverse=True):
                value = value.replace(secret, REDACTED)
            return value
        if isinstance(value, dict):
            return {self(key) if isinstance(key, str) else key: self(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self(item) for item in value]
        return value


def _recordable(value, depth=0):
    """A JSON-safe, size-limited copy of `value` for a result file."""
    from ScriptEngine.common.logging.action_result import jsonable
    if depth > 6:
        return '...'
    if isinstance(value, dict):
        return {str(key): _recordable(item, depth + 1) for key, item in list(value.items())[:200]}
    if isinstance(value, (list, tuple)):
        return [_recordable(item, depth + 1) for item in list(value)[:200]]
    if isinstance(value, str):
        return value if len(value) <= _MAX_RECORDED_TEXT else value[:_MAX_RECORDED_TEXT] + '...'
    if value is None or isinstance(value, (bool, int, float)):
        return jsonable(value)
    try:
        import numpy as np
        if isinstance(value, (np.generic,)):
            return jsonable(value)
        if isinstance(value, np.ndarray):
            return '<array {}>'.format('x'.join(str(n) for n in value.shape))
    except ImportError:
        pass
    return '<{}>'.format(type(value).__name__)


# ---------------------------------------------------------------- the context


class PluginDevice:
    """The device an action's target names, for a plugin."""

    def __init__(self, device_controller, target):
        self._controller = device_controller
        self.target = target
        resolved = device_controller.resolve(target)
        self.slot = resolved.slot
        self.device_id = resolved.device_id
        kind = resolved.device_type
        if resolved.device_id == 'file' or str(resolved.device_id).startswith('file:'):
            kind = 'file'
        elif getattr(device_controller, 'simulated', False):
            kind = 'sim'
        self.kind = kind
        self.params = resolved.params

    @property
    def manager(self):
        return self._controller.initialize_device(self.target)

    def ensure_initialized(self):
        self._controller.ensure_device_initialized(self.target)

    @property
    def width(self):
        self.ensure_initialized()
        return self._controller.get_device_attribute(self.target, 'width')

    @property
    def height(self):
        self.ensure_initialized()
        return self._controller.get_device_attribute(self.target, 'height')

    @property
    def serial(self):
        """The adb serial (an ip:port, emulator-5554, a USB serial), or None."""
        if self.kind != 'adb':
            return None
        manager = self.manager
        self.ensure_initialized()
        serial = getattr(manager, 'full_ip', None) or getattr(manager, 'adb_serial', None)
        if not serial and str(self.device_id).startswith('adb:'):
            serial = str(self.device_id)[len('adb:'):]
        return serial

    def screenshot(self):
        return self._controller.get_device_action(self.target, 'screenshot')()

    def __repr__(self):
        return '<PluginDevice {} {} ({})>'.format(self.slot, self.device_id, self.kind)


class EnginePluginContext(PluginContext):
    def __init__(self, plugin_name, target, state, device_controller=None, props=None,
                 screen_plan_server_attached=False, secrets_provider=None, action_label=None, timeout=None,
                 logger=None, redactor=None):
        self.plugin_name = plugin_name
        self.target = target
        self._state = state
        self._device_controller = device_controller
        self._props = props or {}
        self._attached = screen_plan_server_attached
        self._secrets_provider = secrets_provider
        self.action_label = action_label or '{}-?'.format(PLUGIN_ACTION)
        self._timeout = timeout
        self._logger = logger
        self.redact = redactor or Redactor()

    @classmethod
    def for_test(cls, plugin_name='test', target=TARGET_NONE, state=None, secrets=None, device_controller=None,
                 **kwargs):
        """A context with no run: `secrets` is {name: value}."""
        provider = None
        if secrets is not None:
            class _Secrets:
                def get_secret(self, name):
                    from ScriptEngine.providers import SecretUnavailable
                    if name not in secrets:
                        raise SecretUnavailable('secret {} was not found'.format(name))
                    return secrets[name]
            provider = _Secrets()
        return cls(plugin_name, target, {} if state is None else state, device_controller=device_controller,
                   secrets_provider=provider, **kwargs)

    # The script's variables.
    @property
    def variables(self):
        return self._state

    def eval(self, expression):
        from ScriptEngine.common.script_engine_utils import state_eval
        return state_eval(expression, {}, self._state)

    def mark_secret(self, value):
        """Treats `value`, something made from a secret (an encoded token), as a secret: it is redacted too."""
        if value:
            self.redact.add(str(value))
        return value

    def render(self, text):
        """`text` with each {expression} replaced by its value, as a template param is."""
        return render_template(str(text), lambda expression: self.unwrap(self.eval(expression)))

    def unwrap(self, value):
        """A SecureSecret from the state as its value, remembered for redaction."""
        get_value = getattr(value, 'get_value', None)
        if callable(get_value) and type(value).__name__ == 'SecureSecret':
            return self.redact.add(get_value())
        return value

    # Secrets.
    def get_secret(self, name):
        from ScriptEngine.common import secret_gate
        secret_gate.check_secret(name, self.action_label, plugin=self.plugin_name)
        provider = self._secrets_provider
        if provider is None:
            from ScriptEngine import providers
            provider = self._secrets_provider = providers.secrets_provider(self._attached)
        from ScriptEngine.providers import SecretUnavailable
        try:
            value = provider.get_secret(name)
        except SecretUnavailable as e:
            raise PluginActionError('plugin {}: {}'.format(self.plugin_name, e)) from e
        if value is None:
            raise PluginActionError('plugin {}: secret {} was not found'.format(self.plugin_name, name))
        self.redact.add(value)
        return value

    # Devices.
    def device(self, target=None):
        target = self.target if target is None else target
        if target in (None, '', TARGET_NONE):
            raise PluginActionError('plugin {} asked for a device, and its action\'s target is none'.format(
                self.plugin_name))
        if self._device_controller is None:
            raise PluginActionError('plugin {} asked for a device, and this run has none'.format(self.plugin_name))
        return PluginDevice(self._device_controller, target)

    # Logs.
    def log(self, *parts, level='info'):
        text = self.redact(' '.join(str(part) for part in parts))
        if self._logger is not None:
            self._logger.log('{} {}: {}'.format(PLUGIN_ACTION, self.plugin_name, text), level=level)

    def add_file(self, name, text):
        if self._logger is None:
            return
        safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in str(name))
        self._logger.get_action_log().add_post_file('text', '{}-{}'.format(self.plugin_name, safe), self.redact(str(text)))

    @property
    def run_folder(self):
        if self._logger is None:
            return None
        return self._logger.get_log_folder()

    @property
    def script_name(self):
        return self._props.get('script_name')

    @property
    def script_folder(self):
        return self._props.get('dir_path')

    @property
    def timeout_seconds(self):
        if self._timeout is None:
            return None
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)
        timeout = self._timeout if self._timeout.tzinfo else self._timeout.replace(tzinfo=datetime.timezone.utc)
        return max(0.0, (timeout - now).total_seconds())


# ---------------------------------------------------------------- running


def _as_result(name, result):
    if isinstance(result, ActionResult):
        return result
    if isinstance(result, dict):
        try:
            return ActionResult(**result)
        except TypeError as e:
            raise PluginActionError('plugin {} answered a dict that is not an ActionResult: {}'.format(name, e))
    raise PluginActionError('plugin {} answered {!r}, not an ActionResult'.format(name, type(result).__name__))


def _script_timeout():
    try:
        from ScriptEngine.common.script_engine_utils import StateEvaluator
        return getattr(getattr(StateEvaluator, '_script_context', None), 'timeout', None)
    except Exception:
        return None


def run_plugin_action(action, state, context, run_queue, device_controller=None, props=None,
                      screen_plan_server_attached=False, secrets_provider=None):
    """Runs a pluginAction: the executor's handler for it."""
    from ScriptEngine.common.enums import ScriptExecutionState
    from ScriptEngine.common.logging.script_logger import ScriptLogger
    script_logger = ScriptLogger()
    action_data = action['actionData']
    name = action_data.get('plugin') or ''
    label = '{}-{}'.format(action['actionName'], action['actionGroup'])
    if not name:
        raise PluginActionError('{} names no plugin (actionData.plugin is empty)'.format(label))
    plugin = load_plugin(name)
    info = getattr(plugin, '_screenplan_info', None)
    target = action_data.get('targetSystem') or TARGET_NONE
    targets = tuple(getattr(plugin, 'targets', None) or (TARGET_NONE,))
    if target == TARGET_NONE and TARGET_NONE not in targets:
        raise PluginActionError('plugin {} acts on a device: set {}\'s target to a device slot'.format(name, label))
    if target != TARGET_NONE and TARGET_DEVICE not in targets:
        raise PluginActionError('plugin {} acts on no device: set {}\'s target to none'.format(name, label))

    plugin_context = EnginePluginContext(
        name, target, state, device_controller=device_controller, props=props,
        screen_plan_server_attached=screen_plan_server_attached, secrets_provider=secrets_provider,
        action_label=label, timeout=_script_timeout(), logger=script_logger)
    redact = plugin_context.redact
    params = prepare_params(plugin.schema, action_data.get('params') or {}, plugin_context.eval, plugin_context.unwrap)
    validate_params(plugin.schema, params, name)
    from ScriptEngine.common import secret_gate
    try:
        # Before the plugin does anything (a browser opening a page): every
        # secret its schema says the params name must be approved. The
        # plugin's own get_secret checks again, for a name it finds elsewhere.
        for secret_name in secret_names(plugin.schema, params):
            secret_gate.check_secret(secret_name, label, plugin=name)
        script_logger.log('{}: running plugin {} ({})'.format(label, name, info.describe() if info else ''), level='info')
        result = _as_result(name, plugin.run(params, plugin_context))
    except secret_gate.SecretApprovalRequired as stop:
        script_logger.log('{}: plugin {}: secret {} is not approved for this run; stopping the run for approval'.format(
            label, name, stop.secret), level='error')
        script_logger.get_action_log().set_summary('needs approval: secret {} (plugin {})'.format(stop.secret, name))
        script_logger.get_action_log().set_status(secret_gate.NEEDS_APPROVAL)
        raise

    # A secret the plugin read never reaches the script's variables (and so no
    # log of them): an API that echoes its key back gets *** in its place.
    output_var = (action_data.get('outputVarName') or '').strip()
    if output_var and result.output is not None:
        state[output_var] = redact(result.output)
    for variable, value in (result.variables or {}).items():
        state[variable] = redact(value)
    status = ScriptExecutionState.SUCCESS if result.status == SUCCESS else ScriptExecutionState.FAILURE
    summary = redact(result.summary or 'plugin {} {}'.format(name, 'succeeded' if result.succeeded else 'failed'))
    script_logger.get_action_log().set_summary(summary)
    script_logger.log('{}: plugin {}: {}'.format(label, name, summary), level='info')
    script_logger.get_action_log().update_result({
        'plugin': name,
        'distribution': info.distribution if info else None,
        'plugin_version': info.version if info else None,
        'status': result.status,
        'output_var': output_var or None,
        'variables': sorted(result.variables or {}),
        'params': redact(_recordable(params)),
        'result': redact(_recordable(result.fields or {})),
    })
    return action, status, state, context, run_queue, []

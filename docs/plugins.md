# Plugin actions

A plugin action is a step that a separate Python package supplies, rather than
the engine. Phase 3's plan calls this H1, and plugins/ holds the first plugins
(H2). A script uses every plugin through one action type, `pluginAction`. The
editor builds its form from the plugin's JSON Schema, so a new plugin does not
need an editor release.

## Writing a plugin

A plugin is a distribution that declares an entry point in the group
`screenplan.actions`. The entry point's name is the plugin's name:

```toml
# pyproject.toml
[project]
name = "screenplan-hello"
dependencies = ["screenplan"]

[project.entry-points."screenplan.actions"]
hello = "screenplan_hello:Hello"
```

```python
from screenplan.plugins import ActionPlugin, ActionResult

class Hello(ActionPlugin):
    name = 'hello'                      # must equal the entry point's name
    title = 'Say hello'
    schema = {
        'type': 'object',
        'properties': {
            'who': {'type': 'string', 'x-screenplan-input': 'template', 'default': 'world'},
        },
    }
    targets = ('none',)                 # 'none', 'device', or both

    def run(self, action_data, context):
        text = 'hello ' + action_data['who']
        context.log(text)
        return ActionResult(output=text, fields={'length': len(text)}, summary=text)
```

`run(action_data, context)` receives the action's `params` after three steps.
Their expressions are evaluated, missing values take the schema's defaults,
and values are converted to the schema's types. The params are then checked
against the schema (JSON Schema draft 2020-12).

`run` answers with an `ActionResult`:

| field | where it goes |
|---|---|
| `status` | `success` or `failure`. A failure behaves like a detect that found nothing: the next firstMatch sibling is tried. To end the run as an error, raise instead. |
| `output` | the variable named in the action's `outputVarName` |
| `variables` | more script variables, `{name: value}` |
| `fields` | the action's `-result.json`, under `fields.result` (JSON-safe values; never a secret) |
| `summary` | one line in the action log |

The context (`screenplan.plugins.PluginContext`) offers:

- `variables`, which can be read;
- `eval(expression)`, and `render(text)` for a template inside an object param;
- `get_secret(name)`, and `mark_secret(value)` for something made from a secret (an encoded token);
- `device(target)` returns a `PluginDevice`, with `kind`, `serial`, `width`, `height`, `screenshot()` and `manager`;
- `log(...)`;
- `add_file(name, text)`, which writes a file into the run folder;
- `run_folder`, `script_name`, `script_folder` and `timeout_seconds`.

`screenplan.plugins.match_from_box(screenshot, x, y, w, h)` builds a match in
the same shape that detectObject gives. Output it, and a later
`mouseInteractionAction` can click on it the way it clicks a detect's match.

Our schema keywords, which are optional and go on a property:

- `x-screenplan-input`: one of
  - `expression`: a Python expression evaluated against the script's variables, as conditions are;
  - `template`: text in which `{expr}` is replaced by the expression's value, and `{{` or `}}` is a literal brace;
  - `literal`: the value as typed. This is the default.
- `x-screenplan-secret: true`: the value is a secret's *name*. The editor marks the field. The plugin reads the secret itself with `context.get_secret(name)`. Mark every field that names a secret, at any depth (inside an array's `items` or an object's `properties` too, as browserSteps' `steps[].secret` is): the controller reads the marks to ask the user before an agent's run, and the engine checks them against the secret gate before the plugin runs. Keep the name literal: one built from an expression cannot be approved ahead, and the controller refuses an agent's run of it.
- `x-screenplan-widget: "textarea"`: shows a multi-line text field.

The editor maps the schema to inputs this way:

| schema | editor input |
|---|---|
| `enum` | dropdown |
| `string` | text field |
| `integer` | integer field |
| `number` | number field |
| `boolean` | checkbox |
| `object` or `array` | JSON text, which the engine parses |

Tests can build a context with
`ScriptEngine.plugins.EnginePluginContext.for_test(secrets={...})`.

## The script action

```json
{"actionName": "pluginAction",
 "actionData": {"plugin": "hello", "targetSystem": "none", "outputVarName": "greeting",
                "params": {"who": "{name}"},
                "pluginSchema": {"...": "a copy, for editing on a machine without the plugin"},
                "pluginVersion": "0.1.0"}}
```

The engine always uses the schema of the plugin that is installed. The
`pluginSchema` copy only lets the editor open the action where the plugin is
missing.

The action's `-result.json` records `fields` as a `PluginActionFields`, which
screenplan-contracts' script-action-result.schema.json defines. It holds:

- `plugin`, `distribution` and `plugin_version`;
- `status`;
- `output_var`;
- the names of the `variables` the plugin set;
- `params` (redacted);
- `result`, the plugin's `fields` (redacted).

## Which plugins run: the allowlist

A plugin is code, and nothing sandboxes it. So **a host runs only the plugins
its allowlist names, and the default allows none.** A plugin outside the list
is never imported, not even to list its schema.

- The engine reads `SCREENPLAN_ALLOWED_PLUGINS`: names separated by commas or spaces, or `*` for every installed plugin. When it is unset or empty, nothing is allowed.
- `screenplan run --allow-plugin hello` (repeatable) sets it for one run. So does `screenplan.run(..., allow_plugins=['hello'])` and pytest-screenplan.
- The controller reads `allowedPlugins` in its `server_config.json`. The default is `[]`. The list is a JSON array of names, or `["*"]`. The controller passes it to every engine it starts (script runs and agent tools) as `SCREENPLAN_ALLOWED_PLUGINS`. The engine does not read server_config.json itself.

A script that uses a plugin that is not installed, or not allowed, **fails to
load**. Nothing runs. The run result's error code is `PLUGIN_UNAVAILABLE` and
the exit code is 2. The message names the plugin and says how to allow it.

## Listing what a host has

- `screenplan plugins list [--json] [--allow-plugin NAME]` lists the plugins.
- The agent tool `list-plugins` (`screenplan-agent-tools list-plugins --request R.json --output O.json`) answers screenplan-contracts' plugin-list.schema.json. The request may hold `{"allowed": [...]}` or `{"allowed": "*"}`; with no `allowed`, the environment's allowlist is used.
- The controller serves the same list at `GET /api/plugins`. The studio's editor reads it to fill the plugin dropdown and the forms.

Every installed plugin is listed. For the ones not allowed, the list gives
only the name, distribution, version and licence.

## Where plugins are found

- **pip-installed screenplan:** install the plugin into the same environment, for example `pip install screenplan-http` or `pip install "screenplan[http]"`. Its entry point is found through `importlib.metadata`.
- **Extra folders:** the engine also searches `SCREENPLAN_PLUGIN_PATH` (folders separated by `os.pathsep`) and `{data root}/plugins`. The data root is `SCREENPLAN_DATA_ROOT`, or else the engine's data folder. Fill such a folder with `pip install --target "<folder>" screenplan-http`.
- **The controller's bundled engine (PyInstaller, `script_engine.spec`):** the bundle has no pip. The spec bundles every plugin installed in the build venv: their modules, and the dist-info that holds the entry points. Set `SCREENPLAN_BUILD_PLUGINS=0` to bundle none. A plugin added after the build goes in `{data root}/plugins` with `pip install --target`, using a Python of the same version as the bundle's. Pure-Python plugins (screenplan-http) then work. A plugin with compiled dependencies must match the bundle's platform. A dependency the bundle already has, such as numpy, is used from the bundle. The spec collects each plugin's own package, not its dependencies' data files. So a plugin whose dependency carries data, such as screenplan-playwright (playwright's Node driver is 161 MB), goes in `{data root}/plugins` and is not built in: `pip install --target "<data root>/plugins" screenplan-playwright`, then `python -m playwright install chromium` with `PYTHONPATH` set to that folder, or set the action's channel to chrome. Keep it out of the build venv, or build with `SCREENPLAN_BUILD_PLUGINS=0`. screenplan-accessibility's uiautomator2 and pywinauto are plain Python packages with compiled dependencies (lxml, pywin32), and it bundles like any other plugin.

## Secrets

`context.get_secret(name)` is the engine's existing secret lookup, the same one
the getSecret action uses:

1. If the controller asked for secret approval, the name must be approved (`secret_gate`). Otherwise it raises `SecretApprovalRequired`, and the run stops as NEEDS_APPROVAL. The error, and `needs_approval.json`, name the secret, the action and the plugin (`secret 'demo-token' needs the user's approval for this run (pluginAction-4, plugin httpRequest)`). The controller passes `--approved-secrets` on every run an agent starts, an empty list when nothing was approved, so a missing approval never means no gate there. Before `run` is called, the engine checks every name in a field the schema marks `x-screenplan-secret`, so a run stops before the plugin does anything (a browser opening a page).
2. The value is read through `providers.secrets_provider(attached).get_secret(name)`. That is the controller when the engine runs attached to it, and otherwise the local store or the `SCREENPLAN_SECRET_*` variables. If the value is not found, it raises `providers.SecretUnavailable`.

Every secret value a plugin reads is replaced by `***` in the action log, the
summary, the result fields, the files the plugin adds, and the output and
variables it hands the script. So an API that echoes its key back gives the
script `***`. That covers a value a script passes in from getSecret as well.
A plugin should still never log a secret or return one.

## The plugins

| plugin | distribution | what |
|---|---|---|
| `httpRequest` | `plugins/screenplan-http` (`screenplan[http]`) | an HTTP API call: plugins/screenplan-http/README.md |
| `accessibilityLocate` | `plugins/screenplan-accessibility` (`screenplan[accessibility]`) | an element of the accessibility tree (uiautomator2 on Android, UI Automation on Windows) as a detectObject match: plugins/screenplan-accessibility/README.md |
| `browserSteps` | `plugins/screenplan-playwright` (`screenplan[playwright]`) | Playwright steps on a web page: go to, click, fill (from a secret too), wait, expect, extract to variables: plugins/screenplan-playwright/README.md |

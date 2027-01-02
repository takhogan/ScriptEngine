# ScriptEngine

ScriptEngine is a powerful automation framework and backend engine for ScreenPlan Scripts (https://screenplan.io). It provides cross-platform device automation capabilities with support for desktop computers, Android devices and PiKVM systems.

> **Scripts are code.** Running a script runs its Python: its expressions,
> conditions and `shellScript` actions run with your access to the machine,
> whether you start it with `screenplan run`, `screenplan.run()`, the pytest
> plugin or the GitHub Action. Run only scripts you trust.

## Features

### 🎯 Multi-Platform Device Support
- **Desktop Automation**: Windows and macOS support via PyAutoGUI
- **Android Devices**: ADB-based automation for Android phones, tablets, and emulators (BlueStacks, AVD)
- **PiKVM**: Remote device control via PiKVM systems

### 🤖 Advanced Computer Vision
- **Object Detection**: Template matching and feature-based object detection
- **Image Processing**: OpenCV-powered image analysis and manipulation
- **OCR Support**: Text extraction using Tesseract and PaddleOCR

### 🔧 Rich Action Library
- **Mouse Actions**: Click, drag, scroll, and smooth movement
- **Keyboard Actions**: Key press, hotkeys, and text input
- **Device Control**: Screenshot, device initialization, and status monitoring
- **Shell Scripts**: Execute system commands and scripts
- **File Operations**: JSON file handling and data persistence
- **User Secrets**: Secure credential management
- **Conditional Logic**: Branching and control flow
- **Variable Management**: Dynamic state and variable assignment

### 📊 Comprehensive Logging
- **Action Logging**: Detailed execution logs for each action
- **Screenshot Capture**: Automatic screenshot logging
- **Error Handling**: Robust error reporting and recovery

## Installation

Python 3.10 or later; PaddleOCR (the `[ocr]` extra) and the controller's build need
3.10 to 3.13, because paddlepaddle 3.3 has no wheel for 3.14. The `screenplan` package is the engine, installable on
Linux, macOS and Windows; the base install runs headless (no display) on
simulated, still-image, ADB and PiKVM devices:

```bash
pip install screenplan                 # the engine and the `screenplan` command
pip install 'screenplan[desktop]'      # input and screenshots on this machine's own screen (pyautogui, mss)
pip install 'screenplan[pikvm]'        # PiKVM devices (pikvm-lib, GPL-3.0: see "License")
pip install 'screenplan[ios]'          # iOS devices (pymobiledevice3, GPL-3.0-or-later: see "License")
pip install 'screenplan[ocr]'          # imageToTextAction with PaddleOCR (paddlepaddle, paddleocr; Python 3.10-3.13)
pip install 'screenplan[tesseract]'    # imageToTextAction with Tesseract (tesserocr; needs Tesseract itself, below)
pip install 'screenplan[controller]'   # --screen-plan-server-attached: run under the ScreenPlan controller
```

The package is not on PyPI yet: build it from this repository with
`python -m build` and install the wheel, or install the checkout itself with
`pip install -e '.[desktop,pikvm]'`. ADB devices need `adb` on the PATH
(https://developer.android.com/tools/releases/platform-tools).

### PaddleOCR models

imageToTextAction's `paddleOCR` engine (the default; `easyOCR` actions run it too)
reads its models from `paddle_models/`, one detector and one recognizer per
`modelSize` (`small`, `medium`, `high`; see `PADDLE_MODELS` in
`ScriptEngine/helpers/image_to_text_action_helper.py`). `setup/setup.py` fetches
them; to fetch them into an existing venv:

```bash
venv/bin/python setup/setup_paddle_models.py
```

`SCREENPLAN_PADDLE_MODEL_DIR` points the engine at another folder of the same
layout. Without either, Paddle downloads a model into `~/.paddlex` on its first use.

### Tesseract (only for imageToTextAction with the Tesseract parser)

#### Windows
```bash
# Install Tesseract OCR: https://github.com/UB-Mannheim/tesseract/wiki
pip install tesserocr-2.7.1-cp311-cp311-win_amd64.whl
```

#### macOS
```bash
brew install tesseract
# Settings flags may be necessary:
CFLAGS="-I/opt/homebrew/include -I/opt/homebrew/Cellar/leptonica/1.83.1/include" \
LDFLAGS="-L/opt/homebrew/lib -L/opt/homebrew/Cellar/leptonica/1.83.1/lib" \
pip install --no-cache-dir tesserocr==2.6.0
```

#### Linux
```bash
sudo apt-get install tesseract-ocr libtesseract-dev libleptonica-dev
pip install tesserocr
```

### The controller's build

The ScreenPlan controller runs a PyInstaller bundle of this engine
(`script_engine.spec`, `./runBuild.sh`), built from a venv made with
`python setup/setup.py`, which installs `setup/venv_requirements.txt`
(every extra, GPL ones included: the controller is GPL-3.0).

## Usage

### Run a script folder: `screenplan run`

```bash
screenplan run ./Example --device phone0=sim:./Example/sim --inputs inputs.json --json
```

Runs the script in the folder, with no controller and no account, and prints
its `run-result.json` (below). `examples/Example` is a script with a recorded
sim pack, so the line above works on any machine, with no display and no
device. Options:

- `--device SLOT=URI`, repeatable: `phone0=adb:SERIAL`, `desktop0=pikvm:NAME`,
  `desktop0=host` (this machine's screen, needs `[desktop]`),
  `phone0=file:screen.png` (a still image), or `SLOT=sim:PACK_FOLDER` (a
  simulated device; it answers every slot, so give it once). `adb:` and
  `pikvm:` devices are looked up in `{data root}/assets/host_devices_config.json`.
- `--inputs FILE`: a JSON object of input values, taken as they are (never
  evaluated as Python).
- `--json`: print `run-result.json` to stdout; every log line goes to stderr.
- `--timeout SECONDS` (default 1800), `--log-level`, `--data-root DIR` (where
  run folders go, under `logs/`; default `$SCREENPLAN_DATA_ROOT`, then the
  per-user app data folder), `--approved-secrets NAME...`, `--started-by WHO`
  (run-result.json's `startedBy`).

An `adb:SERIAL` that `host_devices_config.json` does not hold is used as it
is when `adb devices` lists it as ready, so a phone on this machine's USB
needs no controller and no config file.

A `scriptReference` finds a script among the folder's siblings first, then in
the library (`{data root}/scripts/scriptLibrary/{workspace}/`), so a repository
of scripts runs as it is, in CI for one.

**Scripts are code.** A script's expressions, conditions and `shellScript`
actions are Python and shell run with your access to the machine. Run only
scripts you trust.

#### Secrets and prompts without a controller

- A `getSecret` looks in three places, in order:
  1. the OS keychain (macOS Keychain, Windows Credential Manager, the Secret
     Service on Linux), in this installation's namespace (below);
  2. the environment variable `SCREENPLAN_SECRET_<NAME>`: the name upper-cased,
     every character that is not a letter or digit turned into `_` (`api-key` →
     `SCREENPLAN_SECRET_API_KEY`);
  3. a file named after the secret in `SCREENPLAN_SECRETS_DIR` (else systemd's
     `$CREDENTIALS_DIRECTORY`): Docker secrets (`/run/secrets`), a Kubernetes
     secret mount, systemd `LoadCredentialEncrypted=`. One trailing newline is
     dropped.

  `updateSecret` writes the keychain.
- A `userPromptAction` asks on the terminal when stdin is one. Otherwise the
  run stops with status `needs_user` (exit code 4) and `needs_user.json` in the
  run folder, instead of guessing an answer.
- Under the controller (`--screen-plan-server-attached`) both go to the
  controller, as before. Messages and calendar actions need the controller.

#### `screenplan secrets`

```bash
screenplan secrets set api-key            # asks for the value without echo
printf '%s' "$TOKEN" | screenplan secrets set api-key   # or reads it from stdin
screenplan secrets list                   # names and when each last changed; never values
screenplan secrets list --all --json      # every screenplan namespace on this machine
screenplan secrets delete api-key
screenplan secrets export --to-controller # copy this venv's secrets into a controller's
screenplan secrets namespace              # which namespace, and why
screenplan secrets get api-key            # print one value (for programs), looked up as a run does
```

Each secret is one keychain item: service the namespace, account the secret's
name. The list is read from the keychain itself (there is no index file):
`SecItemCopyMatching` on macOS, `CredEnumerate` with a `screenplan*` filter on
Windows (items named `{namespace}/{name}`), the Secret Service's
`SearchItems` on Linux (attributes `application=screenplan`, `service`,
`username`).

The namespace:

| | Namespace |
|---|---|
| a pip installation | `screenplan:venv:<id>`, the id a hash of the venv's path; the path is in each item's comment |
| `SCREENPLAN_SECRETS_PROFILE=<name>` | `screenplan:profile:<name>`: venvs that share secrets on purpose |
| `SCREENPLAN_SECRETS_NAMESPACE=<ns>` | `<ns>` as given: what a controller passes to its runs (`screenplan`, or `screenplan:<installation id>`) |
| the controller's bundled engine | `screenplan` |

With no keychain (a container, a headless Linux host with no Secret Service)
`set` refuses and says why: ScreenPlan keeps no secrets file of its own; give
runs their secrets as `SCREENPLAN_SECRET_<NAME>` or files in
`SCREENPLAN_SECRETS_DIR`. `SCREENPLAN_KEYCHAIN=none` turns the keychain off for
a process (CI). On macOS, a secret copied between namespaces by
`export --to-controller` is read once by the copying program, which macOS may
ask to allow.

#### Under a controller

A run the controller starts reads this host's secrets first, in the namespace
the controller passes (`SCREENPLAN_SECRETS_NAMESPACE`: `screenplan`, or
`screenplan:<installation id>` for an extra environment), then
`SCREENPLAN_SECRET_<NAME>` and `SCREENPLAN_SECRETS_DIR`, and only then the
account's through the controller: a local secret wins over an account secret
of the same name. The run's log names the side (`from host`, `from account`),
never the value.

The controller stores, lists and deletes its secrets through the bundle's
`script_manager secrets ...`, the program that reads them in a run, so on
macOS one program creates and reads every item and the keychain never asks.

Device passwords (a PiKVM's) are kept beside them in `{namespace}:devices`
(`screenplan:devices`), out of a script's reach. Controllers before E2 kept
them as keyring items of the service `ScriptEngine`;
`script_manager secrets migrate` copies them (each read back before it
counts), and until then a run reads the old item. The old items are kept, so a
controller from before E2 still finds them after a rollback: a password set or
deleted afterwards is set or deleted in the old item too, while it exists.
`migrate --delete-old` deletes them after the read-back; it is for a later
release and nothing calls it yet. In the macOS bundle the old items are read,
updated and deleted through `device_secrets_manager`, the program that created
them, so none of this asks anything.

#### `run-result.json` and exit codes

Every run folder gets `run-result.json` beside `outputs.json`, however the run
ends. Its schema is `run-result.schema.json` in screenplan-contracts:

```json
{
  "version": 1, "status": "passed", "exitCode": 0,
  "script": {"name": "Example", "id": "…", "commit": "…", "path": "/…/Example"},
  "runId": "…", "devices": {"*": "sim:/…/Example/sim"},
  "startedAt": "2026-12-23T07:33:17.022Z", "endedAt": "2026-12-23T07:33:17.202Z",
  "outputs": {"found": {"type": "json", "value": true}},
  "error": null, "needsApproval": null, "needsUser": null,
  "startedBy": "cli", "runFolder": "/…/logs/00000-Example-…", "engine": {"name": "screenplan", "version": "…"}
}
```

`error` is `{code, message, action}`, where `action` names the failing
`{actionName}-{actionGroup}` when it is known. `screenplan run` exits with
`exitCode`:

| Exit code | status | error.code |
|---|---|---|
| 0 | `passed` | — |
| 1 | `failed`, `error` | `SCRIPT_FAILED`, `ENGINE_ERROR` |
| 2 | `error` | `INPUT_INVALID`, `SCRIPT_NOT_FOUND` (or bad arguments) |
| 3 | `needs_approval` | `NEEDS_APPROVAL` |
| 4 | `needs_user` | `NEEDS_USER` |
| 5 | `timed_out` | `TIMEOUT` |
| 6 | `error` | `DEVICE_UNAVAILABLE` |
| 7 | `cancelled` | `CANCELLED` |

`script-engine` (the controller's entry point) writes the same file but keeps
its own exit codes: 0 when the run ends, whatever the script's status (the
controller reads the status from the run's root action log), 1 on an error, 3
for `NEEDS_APPROVAL` and 4 for `NEEDS_USER`.

### From Python: `screenplan.run` and `screenplan.devices`

```python
import screenplan

result = screenplan.run("./scripts/Login", devices={"phone0": "adb:SERIAL"}, inputs={"user": "a"})
if not result.passed:
    print(result.error.code, result.failing_action, result.failing_screenshot, result.run_folder)
print(result.outputs)            # {name: value}
result.raise_for_status()        # ScriptRunFailed unless it passed

phone = screenplan.devices.connect("adb:SERIAL")
image = phone.screenshot()       # numpy, H x W x 3, BGR
phone.click(540, 1200)
phone.drag(540, 1500, 540, 500)
phone.key("enter")
phone.type_text("hello")
phone.scroll(0, 400)
phone.close()
```

- `screenplan.run(path, devices=, inputs=, *, timeout=, data_root=, approved_secrets=, ...)`
  runs `screenplan run` in a child Python and answers a typed `RunResult`
  (run-result.json). A run that fails is a result, not an exception; a run
  that cannot start (no script folder, a bad binding) raises
  `ScreenplanError`. The child process keeps the engine's process-wide state
  (its data root, logger, worker pools) out of yours.
- `screenplan.devices.connect(uri)` answers a `Device`: `screenshot()`,
  `click(x, y)`, `drag(x1, y1, x2, y2, duration_ms=None)`, `key(name)`
  (`"ctrl+a"` for a chord where the device has a keyboard), `type_text(text)`,
  `scroll(dx, dy, x=None, y=None)`, `size`, `close()`, the same calls on every
  kind of device (`adb:`, `pikvm:`, `host`, `ios:` read-only, `sim:`, `file:`).
  The package is typed (`py.typed`).

`ScriptEngine` stays the internal module (the controller and the PyInstaller
build use it); `screenplan` is the public face.

### In pytest: `pytest-screenplan`

[`pytest-screenplan/`](pytest-screenplan/README.md), a package of its own:

```python
def test_login(run_script, screenplan_device):
    result = run_script("scripts/Login", inputs={"user": "a"})
    assert result.passed, result.summary()
```

```bash
pytest --screenplan-device phone0=adb:SERIAL
```

A failing test gets the failing action, its screenshot and the run folder in
its report, its JUnit properties and attachments.

### In GitHub Actions

[`actions/run`](actions/run/README.md): `uses: takhogan/ScriptEngine/actions/run@<ref>`
on a self-hosted runner with the device attached. It installs the package,
runs the script, uploads `run-result.json` and the zipped run, and fails the
job on a failed run.

### The engine's own command line

`script-engine` (or `python -m ScriptEngine.script_manager`) runs a script
from the library under the data root, by name; the controller starts it so:

```bash
script-engine --script-name my_script
```

### Command Line Options

```bash
script-engine [OPTIONS]

Options:
  --script-name TEXT     Name of the script to execute
  --script-id TEXT       Unique identifier for the script execution
  --timeout INTEGER      Script timeout in seconds
  --device TEXT          A device binding, slot=device; repeatable (see "Device slots")
  --constants TEXT       Script constants JSON
  --inputs-file PATH     A UTF-8 JSON object of {input name: value}: literal values,
                         never evaluated; a name also in --constants takes the file's value
  --approved-secrets [NAME ...]
                         Turn on the secret gate: a getSecret for a secret not named
                         stops the run with NEEDS_APPROVAL (no names: none may be read)
  --start-time TEXT      Script start time
  --system-script        Run as system script
  --screen-plan-server-attached
                         Secrets, prompts, messages and calendar actions go to this
                         machine's controller (needs the [controller] extra)
  --json                 Print run-result.json to stdout; logs go to stderr
  --no-log-stdout        Log only to the run folder, not to stdout
```

`python -m ScriptEngine.script_manager --help` lists every option.

### Run Inputs and Outputs

`--constants name:value` takes a Python expression per input (the controller
and ScriptScheduler pass `repr()`s). `--inputs-file` takes values instead: the
file is a JSON object, its values are assigned to the run's inputs as they are,
so a default input (`isDefault` in inputs.json) takes them like a caller's
value, and nothing in them is ever run as Python. A file that is not a JSON
object fails the run at start (exit code 1, the reason on stderr).

Each script's log folder gets `outputs.txt` (for people) and `outputs.json`
beside it, and the run's top-level folder (the one holding
`00001-scriptReference-0-action-log.json`) gets an `outputs.json` with the
outputs of the script that was run, however the run ended:

```json
{"version": 1, "outputs": {
  "path": {"type": "json", "value": "C:\\Users\\x\\a.txt"},
  "window": {"type": "repr", "value": "<Window 0x1a2b>"}
}}
```

A value is `json` when `json.dumps` takes it as it is, else its `repr`. A user
secret is never written as its value: it, and any list or dict holding one, is
a `repr`, which redacts it. The top-level file leaves out names with no value
(a run that stopped before its script returned has only what the top level
held).

### The Secret Gate

Without `--approved-secrets` every `getSecret` reads its secret. With it, a
`userSecretManagementAction` `getSecret` for a secret not on the list sends no
request and stops the run: the action's node and the root
`00001-scriptReference-0` node get status `NEEDS_APPROVAL`, the run folder gets
`needs_approval.json`:

```json
{"status": "NEEDS_APPROVAL", "secret": "vdi_password", "script": "VDI_SignIn", "action": "userSecretManagementAction-12"}
```

and the engine exits with code 3, writing no `errors.txt` and nothing to
stderr. Device passwords (a PiKVM's login) are not user secrets and are not
gated.

### Plugin actions

A plugin action is a step that a separate package supplies, such as an HTTP
request. The base install stays the same size, because each plugin is its own
package. A script calls every plugin through one action type, `pluginAction`.
A plugin is code, so none runs unless the run allows it:

```bash
pip install screenplan-http                       # a plugin
screenplan plugins list                           # what this Python has
screenplan run ./MyScript --allow-plugin httpRequest
```

The controller allows plugins with `allowedPlugins` in its server_config.json.
The default is none. A script that needs a plugin that is missing or not
allowed fails to load, naming the plugin: the error code is
`PLUGIN_UNAVAILABLE` and the exit code is 2. [docs/plugins.md](docs/plugins.md)
covers writing a plugin, the schema keywords the editor reads, where plugins
are found (including the controller's bundled engine), and secrets.

A script in a newer format (`interfaceVersion.txt`) than the engine runs also
fails to load, before any action: `VERSION_TOO_NEW`, exit code 2.

### Script Structure

Scripts are organized in the `scripts/` directory with the following structure:

```
scripts/
└── scriptLibrary/          # User-created scripts
    └── MyScript/
        ├── actionRows.json # Action definitions (interfaceVersion >= 21)
        ├── assets/         # Flat asset folder; files named
        │                   # {md5}-{actionName}-{actionGroup}-{specificFileName}.{ext}
        ├── include/        # Included sub-scripts
        └── tmp/            # Runtime jsonFileAction read/write target
                            # (formerly named scriptAssets/ — see legacy note)
```

Each `ScriptAction` carries an `actionAssets` array that registers the assets
it owns. Each entry has `path`, `attributePath` (where to place the loaded
value on the action), `assetType` (`image` | `json` | `pointList` | `text`),
and the file's `md5` so the writer can skip rehashing on subsequent saves.

Legacy scripts saved before `interfaceVersion` 21 use the old nested
`actions/N-row/M-{actionName}/assets/...` layout and the `scriptAssets/`
folder name. Both readers fall back to the old layout when `actionAssets` is
absent or `interfaceVersion < 21`.

### Script data: scriptAssets

Separate from the library folder, each script gets a data folder of its own in
the controller's data root: `scriptAssets/{workspace}/{scriptName}/`. The
engine creates it the first time a `dataPersistenceAction` (formerly
`fileIOAction`, a name that still runs) of that script resolves a relative
`filePath`: every relative path resolves under it, so a script finds the files
it wrote on its next run wherever the engine was started. The folder belongs
to the script that holds the action, not the one that called it, and an agent
branch workspace (`.Workspace1.branch1`) gets its own, apart from its base
workspace's. Absolute paths are used as given.

`dataPersistenceAction` reads and writes `image`, `text`, `json` and `sqlite`
files. For `sqlite`, `inputExpression` evaluates to the SQL to run (plain SQL
that is not a Python expression is used as written), or to
`{"query": ..., "params": ...}`; a write may also give
`{"table": ..., "values": {...} | [{...}, ...]}`, which inserts the rows and
creates the table, or adds a column it lacks, from their keys. A read stores
its rows, a list of dicts, in `outputVarName`; a write stores
`{"rowcount", "lastrowid"}`.

```json
{
  "actionName": "dataPersistenceAction",
  "actionData": {
    "targetSystem": "none",
    "fileType": "sqlite",
    "fileActionType": "w",
    "filePath": "'scores.db'",
    "inputExpression": "{'table': 'scores', 'values': {'name': player, 'score': score}}",
    "outputVarName": "scoreWrite"
  }
}
```

### databaseCRUD (MongoDB)

The `databaseCRUD` action (the `[database]` extra) reads its MongoDB user,
password and cluster host from the `mongoDB` entry of the data root's
`assets/service_credentials.json` (`username`, `password`, `host`); the host
may come from `SCREENPLAN_MONGODB_HOST` instead. No host is built in.

### Device slots

From interface version 23 an action's `targetSystem` names a **device slot**:
`device0`, `desktop0`, `phone0`, `tablet1`… (a kind and a number), `host`
(always this machine's own screen) or `none` (no device). Blank means
`device0`. A run binds slots to devices:

```bash
python -m ScriptEngine.script_manager -s my_script --device phone0=avd:Pixel_7 --device desktop0=pikvm:office-pc
python -m ScriptEngine.script_manager -s my_script --device 'phone0=avd:Pixel_7,desktop0=host'
```

- Every device names its slot. The bare values are the whole-run devices,
  which stand in for every slot:
  - `--device file:<png>`, a still image;
  - `--device "sim:{pack folder}?seed=N&start=HOST/folder"`, or the `sim:`
    id of a `host_devices_config.json` entry of type `sim`: a simulated
    device that replays recorded runs on a virtual clock
    (`ScriptEngine/managers/simulated_device_manager.py`). It drives every
    slot, the host included, so nothing on a sim run touches a real screen,
    and it is given alone: `phone0=sim:…`, or a sim beside another
    `--device`, is an error.

  Any other bare value (`--device avd:Pixel_7`) is an error that names the
  slot to write, its type's default: `phone0=` for `avd:`, `bluestacks:`,
  `adb:` and `ios:` devices, `desktop0=` for `pikvm:` and `host`, else
  `device0=`.
- `device0` and `desktop0` left unbound are the host's own desktop. Every
  other slot the script (or a child it names statically) lists in
  `props.devices` must be bound, or the run fails at start naming each one.
- A `scriptReference`'s `deviceMap` (`{"device0": "tablet0"}`) runs the
  child's slots on the parent's.
- A script still at interface version 22 has its driver types mapped at load
  time (`python`/`kvm` → `desktop0`, `adb`/`ios` → `phone0`), as
  `@screenplan/script-vcs`'s `migrateV22ToV23` does
  (`ScriptEngine/common/device_slots.py`).
- Each action log records `device_slot` and `device_id`; the run folder's
  `device_bindings.json` holds the bindings.

### Example Script Actions

#### Mouse Actions
```json
{
  "actionName": "clickAction",
  "actionData": {
    "targetSystem": "desktop0",
    "inputExpression": "detectObject_0_output",
    "pointList": [],
    "clickCount": 1,
    "mouseButton": "left"
  }
}
```

#### Object Detection
```json
{
  "actionName": "detectObject",
  "actionData": {
    "targetSystem": "phone0",
    "detectActionType": "floatingObject",
    "matchMode": "bestMatch",
    "threshold": "0.3",
    "inputExpression": "",
    "outputVarName": "detectObject_0_output",
    "positiveExamples": [
      {
        "type": "templateMatchImage",
        "floatingObject": {
          "detectType": "floatingObject",
          "pairIndex": 0,
          "img": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-floatingObject-img.png",
          "mask": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-floatingObject-mask.png",
          "containedAreaMask": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-floatingObject-containedAreaMask.png",
          "icon": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-floatingObject-icon.png",
          "centerPoint": [10.5, 10.5],
          "sourceScreenWidth": 1512,
          "sourceScreenHeight": 944
        },
        "fixedObject": {
          "detectType": "fixedObject",
          "pairIndex": 1,
          "img": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-fixedObject-img.png",
          "mask": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-fixedObject-mask.png",
          "containedAreaMask": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-fixedObject-containedAreaMask.png",
          "icon": "actions/0-row/0-detectObject/assets/detectTypeObject/positiveExamples/0-fixedObject-icon.png",
          "centerPoint": [10.5, 10.5],
          "sourceScreenWidth": 1512,
          "sourceScreenHeight": 944
        }
      }
    ],
    "negativeExamples": []
  }
}
```

#### Keyboard Input
```json
{
  "actionName": "keyboardAction",
  "actionData": {
    "targetSystem": "python",
    "keyboardActionType": "keyPress",
    "keyboardExpression": "Hello World"
  }
}
```

On a PiKVM, text is typed exactly or not at all: it may hold printable ASCII,
tab and line breaks (`\r\n`, `\n` and a lone `\r` are each one Enter). A
character the keyboard has no key for, such as `é`, fails the action before any
key is sent, with the character and its position in the action's log.

## Development

### Building from Source

1. **Install build dependencies**:
   ```bash
   pip install pyinstaller
   ```

2. **Run build command**:
   ```bash
   ./runBuild.sh # ./runBuild.cmd on windows
   ```

### Run the tests

In a development venv, never the one a release is built from:

```bash
venv/bin/python -m pip install -r setup/test_requirements.txt
venv/bin/python -m pytest
```

On Windows it is `venv\Scripts\python`. Tests whose optional package is not
installed are skipped. Don't install `.[test]` over a venv made from
`setup/venv_requirements.txt`: it adds a second OpenCV
(`opencv-python-headless`) beside the pinned one.

### Project Structure

```
ScriptEngine/
└── ScriptEngine/              # Core engine modules
    ├── managers/              # Device managers
    ├── helpers/               # Action helpers
    ├── common/                # Shared utilities
    └── clients/               # API clients
```

## API Reference

### Core Classes

- **`ScriptExecutor`**: Main script execution engine
  
- **`DeviceController`**: Device abstraction layer
- **`ScriptActionExecutor`**: Action execution handler
- **`ParallelizedScriptExecutor`**: Parallel execution manager

### Device Managers

- **`DesktopDeviceManager`**: Desktop automation
- **`ADBDeviceManager`**: Android device control
- **`PiKVMDeviceManager`**: PiKVM remote control

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add tests for new functionality
5. Submit a pull request

## License

Apache License 2.0: see [LICENSE](LICENSE) and [NOTICE](NOTICE). Each source
file carries `SPDX-License-Identifier: Apache-2.0`.

Releases of ScriptEngine before this change were published under the GNU
General Public License v3.0 (GPL-3.0); they remain available under it.

The package requires no GPL library. Two optional extras install GPL-licensed
packages, which carry their own licences: `[ios]` (pymobiledevice3,
GPL-3.0-or-later) and `[pikvm]` (pikvm-lib, GPL-3.0). Whoever installs one runs
GPL code in the same Python process. The ScreenPlan controller's bundle
includes both; the controller is GPL-3.0.

## Support

- **Documentation**: https://screenplan.io/help
- **Issues**: https://github.com/takhogan/ScriptEngine/issues

## Changelog

### Version 1.0.0
- Initial release
- Multi-platform device support
- Advanced computer vision capabilities
- Parallel execution engine
- Comprehensive logging system
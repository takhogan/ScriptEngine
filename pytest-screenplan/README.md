<!--
SPDX-FileCopyrightText: Tak Hogan
SPDX-License-Identifier: Apache-2.0
-->
# pytest-screenplan

pytest fixtures for [ScreenPlan](https://screenplan.io) scripts: run a script
on a phone, a PiKVM or a simulated device from a test, and get the failing
action's screenshot and the run folder in the test report.

```python
def test_login(run_script):
    result = run_script("scripts/Login", inputs={"user": "qa@example.com"})
    assert result.passed, result.summary()
    assert result.outputs["signed_in"] is True


def test_home_screen(screenplan_device):
    screen = screenplan_device.screenshot()      # numpy, H x W x 3, BGR
    assert screen.shape[0] > screen.shape[1]     # portrait
    screenplan_device.click(540, 1200)
```

```bash
pytest --screenplan-device phone0=adb:SERIAL
pytest --screenplan-device phone0=sim:scripts/Login/sim     # no device needed
```

Running a script runs its Python: its expressions and `shellScript` actions
run with your access to this machine. Run only scripts you trust.

## Install

Nothing is on PyPI yet. Build the wheels (`python -m build` here and in the
repository root, plus the screenplan-contracts packages) and install them:

```bash
pip install --find-links dist pytest-screenplan
```

## Options

| Option | |
|---|---|
| `--screenplan-device SLOT=URI` | Bind a device, repeatable. Also the `screenplan_devices` ini option, one per line. |
| `--screenplan-data-root DIR` | The runs' data root (run folders; `host_devices_config.json` for `pikvm:`). |
| `--screenplan-timeout SECONDS` | Each run's timeout (default 1800). |
| `--screenplan-host URL` | Run on a ScreenPlan host with `$SCREENPLAN_API_KEY`. **Not available yet**: it needs the host's run API, so the test stops with `HostRunsUnavailable` (`pytest_screenplan/remote.py`). |

## Fixtures

- `run_script(path, inputs=None, devices=None, **options)` → `screenplan.RunResult`.
  `path` is relative to the test file's folder, then the working directory.
  `devices` defaults to the bound ones; `options` go to `screenplan.run`
  (`timeout`, `data_root`, `approved_secrets`, `env`...). The run is
  recorded as started by `pytest`.
- `screenplan_device`: the `screenplan.Device` bound first, connected once a
  session. A test that uses it is skipped when no device was given.
- `screenplan_devices`: `{slot: Device}` for every binding.
- `screenplan_bindings`: `{slot: URI}`.

## When a test fails

For each run the test made (those that did not pass, or all of them when the
test failed on its own assertion), the report gets:

- a "Captured stdout screenplan" section: the status, the error, the failing
  action, its screenshot and the run folder;
- `user_properties` `screenplan_run_folder`, `screenplan_failing_action` and
  `screenplan_screenshot`, which `--junitxml` writes as properties;
- `[[ATTACHMENT|path]]` lines (the screenshot and run-result.json) in the
  JUnit XML's `system-out` with `-o junit_logging=system-out`, for CI servers
  that read attachments from there;
- with pytest-html, the screenshot as an image and a link to the run folder.

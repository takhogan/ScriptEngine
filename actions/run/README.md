<!--
SPDX-FileCopyrightText: Tak Hogan
SPDX-License-Identifier: Apache-2.0
-->
# `takhogan/ScriptEngine/actions/run`

A composite GitHub Action that runs a ScreenPlan script on a device attached
to a **self-hosted runner** (an Android phone on its USB, a PiKVM on its
network) and reports the run:

1. installs the `screenplan` package into a fresh venv on the runner, from a
   wheel you give or from this repository at the action's ref (nothing is on
   PyPI yet);
2. runs `screenplan run <script> --json --started-by github-action`;
3. uploads `run-result.json` and `run.zip` (the whole run folder: logs,
   screenshots, each action's result) as an artifact, and writes a job
   summary;
4. fails the job when the run did not pass (exit code not 0).

On a **hosted runner** (or any runner without the device), give `trigger`
instead of `script`: the action fires a ScreenPlan job trigger, whose host
runs its script on its devices, waits for the run and uploads its
`run-result.json`. See [On a hosted runner](#on-a-hosted-runner-a-job-trigger).

Running a script runs its Python: its expressions and `shellScript` actions
run on the runner with the runner's access. Run only scripts you trust, and
keep self-hosted runners off public repositories' pull requests.

## Example

```yaml
name: phone check
on: [push, workflow_dispatch]

jobs:
  run:
    runs-on: [self-hosted, android]   # the labels you gave the runner
    steps:
      - uses: actions/checkout@v4
      - uses: takhogan/ScriptEngine/actions/run@master
        env:
          # Each secret a script reads with getSecret, as SCREENPLAN_SECRET_<NAME>.
          SCREENPLAN_SECRET_API_KEY: ${{ secrets.API_KEY }}
        with:
          script: scripts/Login
          devices: phone0=adb:${{ vars.PHONE_SERIAL }}
          inputs-json: '{"user": "qa@example.com"}'
```

Pin `@<ref>` to a tag or commit of this repository. Until the contracts
packages' Phase 0 branch is merged, installing from the repository needs
`contracts-ref: claude/phase0-screenplan-package`, or wheels (below).

### From wheels

```yaml
      - uses: takhogan/ScriptEngine/actions/run@master
        with:
          script: scripts/Login
          devices: phone0=adb:${{ vars.PHONE_SERIAL }}
          wheel: wheels/screenplan-*.whl       # its folder also holds the contracts wheels
```

## On a hosted runner: a job trigger

A job trigger runs one published script (or toolkit tool) on one ScreenPlan
host, with one device mapping. Make it in the studio (Manage → Triggers);
its secret is shown once there. Keep the secret as a GitHub secret.

```yaml
name: nightly report
on:
  schedule: [{ cron: '17 3 * * *' }]
  workflow_dispatch:

jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: takhogan/ScriptEngine/actions/run@master
        with:
          trigger: ${{ vars.SCREENPLAN_TRIGGER }}           # trg_...
          trigger-secret: ${{ secrets.SCREENPLAN_TRIGGER_SECRET }}
          inputs-json: '{"month": "2026-12"}'             # only the inputs the trigger allows
          timeout: '1800'
```

1. It POSTs to `{trigger-url}/api/triggers/{trigger}` with
   `client: "GitHub Action"`, so the run shows in the studio as "started by:
   GitHub Action". The trigger answers a run id (the `run-id` output).
2. It polls the run every 5 seconds until it ends, at most `timeout` seconds
   plus two minutes.
3. It writes `run-result.json`, uploads it as the artifact, fills the
   `status`, `exit-code`, `run-result` and `outputs` outputs and the job
   summary, and fails the job when the run did not pass. The run folder
   (logs, screenshots) stays on the host, where the studio shows it.

`trigger-url` is ScreenPlan's own door by default, and works from anywhere.
A self-hosted runner on the host's network can use the host's local door
instead: through a reverse proxy in front of it, with the proxy's CA in
`trigger-ca` (the controller's docs/triggers-and-webhooks.md has a sample
nginx config); or `https://127.0.0.1:3849` on the host itself. The local door
works without the internet. `inputs` and `inputs-json` are JSON values, sent
as they are: the run gets each as that value, and the host never evaluates
it. Nothing is installed: this path needs only the runner's `python3`.

A trigger refuses a run when it was revoked, when its host has not checked its
triggers with ScreenPlan for a day, at its runs-per-hour or runs-at-once
limit, or when the account's Agent Permissions set its row to never. The step
then fails with the reason, and exit code 2.

## Inputs

| Input | Default | |
|---|---|---|
| `script` | | The script folder, relative to the workspace. Its sibling folders are searched first for `scriptReference`s. Required unless `trigger` is given. |
| `trigger` | | A job trigger's id: fire it instead of running `script` here (above). |
| `trigger-secret` | | The trigger's secret, from a GitHub secret. |
| `trigger-url` | `https://screenplan.io` | The door to fire it through: ScreenPlan, or a host's local door or a proxy in front of it. |
| `trigger-ca` | | A CA certificate file for `trigger-url`, for a private CA. |
| `devices` | | `SLOT=URI` bindings, one per line or space-separated: `phone0=adb:SERIAL`, `desktop0=pikvm:NAME`, `phone0=sim:PACK`. |
| `inputs` / `inputs-json` | | A JSON file, or inline JSON, of `{input name: value}` (literals, never evaluated). |
| `timeout` | `1800` | Seconds. |
| `wheel` | | A screenplan wheel (path or glob). Empty: install from this repository. |
| `find-links` | | More folders of wheels (the contracts, `screenplan-pikvm-lib` for `[pikvm]`). |
| `contracts-ref` | `main` | Installing from the repository with no `find-links`: the git ref of the contracts repositories. |
| `extras` | | `pikvm`, `ios`, `ocr`, `tesseract`, comma-separated. |
| `python` | `python3` | The Python (3.10+) that makes the venv; `python` on a Windows runner. |
| `venv` | `runner.temp/screenplan-venv` | Remade each run. |
| `data-root` | `runner.temp/screenplan-data` | Run folders go under it; `pikvm:` devices are read from its `assets/host_devices_config.json` (point it at a controller's data folder to use its devices). |
| `keychain` | `false` | `true` lets the run read this machine's keychain too. |
| `approved-secrets` | | Secret names the run may read; any other `getSecret` stops it with `needs_approval`. |
| `artifact-name` | `screenplan-run` | Give each a name of its own when a job runs the action twice. |
| `fail-on-failure` | `true` | `false` reports and goes on; read the `status` output. |

Outputs: `status`, `exit-code`, `run-result` (path), `run-folder`, `outputs`
(the script's outputs as a JSON object), and with `trigger`, `run-id`.

## Devices on the runner

- **Android over USB:** `adb:SERIAL`, the serial `adb devices` lists. No
  controller and no config file: a device that `adb devices` lists as
  `device` is used as it is. `adb` must be on the runner's `PATH`, or under
  `$ANDROID_HOME/platform-tools`. Unlock the phone, keep it awake
  (Developer options, "Stay awake") and accept its USB debugging prompt for
  the runner's user once.
- **PiKVM:** `pikvm:NAME`, from `host_devices_config.json` in the data root,
  with its password in a secret, and `extras: pikvm`.
- **Simulated:** `sim:PACK_FOLDER`, for a check of the workflow itself on
  any runner, hosted ones included.

## Secrets

A script's `getSecret` looks in the keychain (off here by default), then
`SCREENPLAN_SECRET_<NAME>`, then a file named after the secret in
`SCREENPLAN_SECRETS_DIR`. `<NAME>` is the secret's name upper-cased, each
character that is not a letter or digit as `_`: `api-key` is
`SCREENPLAN_SECRET_API_KEY`. Feed them from GitHub secrets in the step's
`env:` as in the example; GitHub masks their values in the log. Add
`approved-secrets` to limit a script to the ones it should read.

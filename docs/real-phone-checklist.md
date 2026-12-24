<!--
SPDX-FileCopyrightText: Tak Hogan
SPDX-License-Identifier: Apache-2.0
-->
# Phase 1 check on a real phone

What only a machine with a phone can do: run `examples/PhoneCheck` (a
screenshot, a Home key press, an output) on an Android phone attached to a
self-hosted runner, through the action and through pytest. About 20 minutes.

## 1. The machine and the phone

1. A Linux or macOS machine you control (Windows works with Git Bash), with
   Python 3.10+ (`python3 --version`) and git.
2. `adb` on the `PATH` (Android platform-tools), or `ANDROID_HOME` set.
3. On the phone: Developer options, USB debugging on, "Stay awake" on. Plug
   it in, unlock it, accept "Allow USB debugging" for this machine (tick
   "Always allow").
4. `adb devices` lists it as `SERIAL<TAB>device` (not `unauthorized`).
   Note the serial.
5. Optional, before any runner: on that machine, from a checkout of branch
   `claude/phase1-library-pytest-action`,

   ```bash
   python3 -m venv /tmp/sp && /tmp/sp/bin/pip install \
     "screenplan-contracts-schemas @ git+https://github.com/takhogan/screenplan-contracts@claude/phase0-screenplan-package" \
     "screenplan-contracts @ git+https://github.com/takhogan/screenplan-contracts-py@claude/phase0-screenplan-package" \
     . ./pytest-screenplan
   SCREENPLAN_KEYCHAIN=none /tmp/sp/bin/screenplan run examples/PhoneCheck --device phone0=adb:SERIAL --json
   ```

   prints a run-result.json with `"status": "passed"`, and the phone went to
   its home screen.

## 2. The runner

1. GitHub, takhogan/ScriptEngine, Settings, Actions, Runners, "New
   self-hosted runner": follow its download and `./config.sh` lines on that
   machine. When it asks for labels, add `screenplan-phone`.
2. Start it as the user who accepted the phone's USB debugging prompt
   (`./run.sh`, or `./svc.sh install && ./svc.sh start` with that user): adb's
   key is per user.
3. Settings, Secrets and variables, Actions, Variables: a repository variable
   `PHONE_SERIAL` with the serial.
4. Leave the repository's default "Require approval for all outside
   collaborators" on; the workflow below runs only by hand.

## 3. The workflow

1. Move the proposal into place on the branch:

   ```bash
   git mv ci-proposals/phone-check.yml .github/workflows/phone-check.yml
   git commit -m "Phone check workflow" && git push
   ```

2. Actions, "phone check", "Run workflow", branch
   `claude/phase1-library-pytest-action`.

## 4. What to look for

- Job **action**: the step "Run the script" prints
  `screenplan run examples/PhoneCheck ... --started-by github-action` and a
  summary table with `passed`; the job is green; the phone went home.
- The run's **Summary** page has the "ScreenPlan run: PhoneCheck `passed`"
  table, and the artifact `phone-check-action` holds `run-result.json`
  (`"status": "passed"`, `"startedBy": "github-action"`, `"devices":
  {"phone0": "adb:SERIAL"}`, `"outputs": {"checked": {"type": "json", "value":
  true}}`) and `run.zip`, whose `...-logImage.png` is the phone's screen.
- Job **pytest**: `2 passed`; the artifact `phone-check-pytest` holds
  `junit.xml` and the run folders.
- To see a failure: unplug the phone and run again. The action
  job fails with `DEVICE_UNAVAILABLE` (exit code 6) and still uploads its
  artifact; the pytest job's report carries the run folder.

Not covered yet: "started by: GitHub Action" in the studio needs the
controller's run API (C1-C3); the run here never reaches a controller.

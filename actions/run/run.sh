#!/usr/bin/env bash
# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
#
# The Action's run step: `screenplan run --json`, then report.py writes the
# step's outputs, the job summary and run.zip. Never fails by itself: the
# action's last step fails the job on the exit code.
set -uo pipefail

if [ -z "${SP_SCRIPT:-}" ]; then
  echo "::error title=ScreenPlan run::give script (a script folder), or trigger and trigger-secret for a run on a ScreenPlan host"
  echo "exit-code=2" >> "${GITHUB_OUTPUT:-/dev/null}"
  exit 0
fi

temp="${SP_RUNNER_TEMP:-${TMPDIR:-/tmp}}"
out="$(mktemp -d "$temp/screenplan-out-XXXXXX")"
echo "out-dir=$out" >> "${GITHUB_OUTPUT:-/dev/null}"
data_root="${SP_DATA_ROOT:-$temp/screenplan-data}"

args=(run "$SP_SCRIPT" --json --timeout "${SP_TIMEOUT:-1800}" --started-by github-action --data-root "$data_root")
for binding in ${SP_DEVICES:-}; do args+=(--device "$binding"); done
if [ -n "${SP_INPUTS:-}" ]; then
  args+=(--inputs "$SP_INPUTS")
elif [ -n "${SP_INPUTS_JSON:-}" ]; then
  printf '%s' "$SP_INPUTS_JSON" > "$out/inputs.json"
  args+=(--inputs "$out/inputs.json")
fi
if [ -n "${SP_APPROVED_SECRETS:-}" ]; then
  # shellcheck disable=SC2206  # names, split on purpose
  args+=(--approved-secrets $SP_APPROVED_SECRETS)
fi
if [ "${SP_KEYCHAIN:-false}" != "true" ]; then
  export SCREENPLAN_KEYCHAIN=none
fi

echo "screenplan ${args[*]}"
"$SP_BIN/screenplan" "${args[@]}" > "$out/run-result.json"
code=$?
echo "exit-code=$code" >> "${GITHUB_OUTPUT:-/dev/null}"
"$SP_BIN/python" "$SP_ACTION_PATH/report.py" "$out" "$code"
exit 0

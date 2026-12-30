#!/usr/bin/env bash
# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
#
# The Action's install step: a fresh venv with the screenplan package, from
# a wheel (SP_WHEEL) or from this repository. Writes `bin=` to $GITHUB_OUTPUT.
set -euo pipefail

venv="${SP_VENV:-${SP_RUNNER_TEMP:-${TMPDIR:-/tmp}}/screenplan-venv}"
if [ -e "$venv" ]; then
  # Only ever a venv: never a folder someone pointed `venv` at by mistake.
  if [ ! -f "$venv/pyvenv.cfg" ]; then
    echo "::error title=ScreenPlan install::$venv exists and is not a venv; give \`venv\` a new folder" >&2
    exit 1
  fi
  rm -rf "$venv"
fi
"${SP_PYTHON:-python3}" -m venv "$venv"
if [ -x "$venv/Scripts/python.exe" ]; then bin="$venv/Scripts"; else bin="$venv/bin"; fi
"$bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip

pip_args=(--disable-pip-version-check)
for links in ${SP_FIND_LINKS:-}; do pip_args+=(--find-links "$links"); done
extras=""
[ -n "${SP_EXTRAS:-}" ] && extras="[${SP_EXTRAS// /}]"

if [ -n "${SP_WHEEL:-}" ]; then
  # shellcheck disable=SC2206  # a glob on purpose
  wheels=($SP_WHEEL)
  if [ ! -f "${wheels[0]}" ]; then
    echo "::error title=ScreenPlan install::no wheel at $SP_WHEEL" >&2
    exit 1
  fi
  wheel_dir="$(cd "$(dirname "${wheels[0]}")" && pwd)"
  "$bin/python" -m pip install "${pip_args[@]}" --find-links "$wheel_dir" "${wheels[0]}$extras"
else
  repo="$(cd "$SP_ACTION_PATH/../.." && pwd)"
  requirements=()
  if [ -z "${SP_FIND_LINKS:-}" ]; then
    # The contracts are not on PyPI yet: from git, at contracts-ref.
    ref="${SP_CONTRACTS_REF:-main}"
    requirements+=("screenplan-contracts-schemas @ git+https://github.com/takhogan/screenplan-contracts@$ref"
                   "screenplan-contracts @ git+https://github.com/takhogan/screenplan-contracts-py@$ref")
  fi
  # ${a[@]+"${a[@]}"}: an empty array under set -u, on macOS's bash 3.2 too.
  "$bin/python" -m pip install "${pip_args[@]}" ${requirements[@]+"${requirements[@]}"} "$repo$extras"
fi
"$bin/screenplan" --help >/dev/null
echo "bin=$bin" >> "${GITHUB_OUTPUT:-/dev/null}"
echo "installed screenplan $("$bin/python" -c 'import screenplan; print(screenplan.__version__)') into $venv"

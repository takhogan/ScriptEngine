# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""Running a host's script with an API key: a stub until the host's run API exists.

The plan (workspace docs/specs/runtime-and-control-room.md, G2 and C1-C3) has
``run_script`` start a script on a ScreenPlan host (a controller) with an API
key, wait for its run, and answer the same RunResult from the run's
run-result.json. That needs the controller's run API (C1), which is on a
branch of its own and not here yet. Until then ``--screenplan-host`` stops
the test with this error, and scripts run in this process's engine.
"""
API_KEY_ENV = 'SCREENPLAN_API_KEY'


class HostRunsUnavailable(NotImplementedError):
    pass


def run_on_host(host, api_key, script, inputs, devices):
    raise HostRunsUnavailable(
        'running scripts on a ScreenPlan host ({}) needs the host run API, which this version does not have yet; '
        'leave out --screenplan-host to run the script with this machine\'s engine'.format(host))

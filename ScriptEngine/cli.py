# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""`screenplan`: run a script folder, with no controller and no account.

    screenplan run ./MyScript --device phone0=adb:SERIAL --inputs inputs.json --json

Runs the engine in this process (script_manager), with the run's providers
set to the local ones (providers.py), and exits with run-result.json's
exitCode. A scriptReference finds the script folder's siblings first, then the
library under the data root.

Running a script runs its Python: its expressions and shellScript actions
have this user's access to this machine. Run only scripts you trust.

This module must not import the rest of ScriptEngine at the top: the engine
reads --data-root from sys.argv when its constants are first imported, so the
command line it sees is set up first.
"""
import argparse
import datetime
import os
import subprocess
import sys

EXIT_CODES_HELP = '''exit codes:
  0  passed
  1  failed: the script failed (SCRIPT_FAILED), or the engine stopped (ENGINE_ERROR)
  2  invalid invocation: bad arguments, inputs or bindings (INPUT_INVALID), no script there (SCRIPT_NOT_FOUND)
  3  needs approval: a secret the run is not approved to read (NEEDS_APPROVAL)
  4  needs the user: a prompt with no terminal to ask on (NEEDS_USER)
  5  timed out: the run reached --timeout (TIMEOUT)
  6  a device is unavailable (DEVICE_UNAVAILABLE)
  7  cancelled (CANCELLED)

Running a script runs its Python (expressions, shellScript actions) with your
access to this machine. Run only scripts you trust.'''

SCRIPT_FILES = ('actionRows.json', 'props.json', 'inputs.json', 'outputs.json')


def build_parser():
    parser = argparse.ArgumentParser(
        prog='screenplan',
        description='Run ScreenPlan scripts headless, with no controller and no account.')
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser(
        'run', help='run a script folder', description='Run a script folder on the devices you bind.',
        epilog=EXIT_CODES_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    run.add_argument('script', help='the script folder (holding actionRows.json, props.json, inputs.json, outputs.json)')
    run.add_argument('--device', '-d', action='append', default=[], metavar='SLOT=URI',
                     help='bind a device to a slot, repeatable: phone0=adb:SERIAL, desktop0=pikvm:NAME, '
                          'desktop0=host, phone0=file:screen.png, or SLOT=sim:PACK_FOLDER[?seed=N&start=RUN] '
                          '(a simulated device answers every slot, so give it once). adb: and pikvm: '
                          'devices are read from the data root\'s assets/host_devices_config.json.')
    run.add_argument('--inputs', metavar='FILE',
                     help='a UTF-8 JSON object of {input name: value}; values are literals, never evaluated')
    run.add_argument('--json', action='store_true',
                     help='print run-result.json to stdout, and send every log line to stderr')
    run.add_argument('--timeout', type=float, default=1800, metavar='SECONDS',
                     help='end the run after this long (default 1800)')
    run.add_argument('--log-level', default='info', choices=['debug', 'info', 'error'])
    run.add_argument('--data-root', metavar='DIR',
                     help='where run folders (logs/) and the script library are; default $SCREENPLAN_DATA_ROOT, '
                          'then the per-user app data folder')
    run.add_argument('--workspace', default='Default', help='the library workspace scriptReferences fall back to')
    run.add_argument('--approved-secrets', nargs='*', metavar='NAME',
                     help='turn on the secret gate: only these secrets may be read (NEEDS_APPROVAL otherwise)')
    run.add_argument('--no-high-compatibility', action='store_true',
                     help='match templates only at their stored size')
    return parser


def git_commit(folder):
    """The git commit holding folder, or None (not a repo, no git)."""
    try:
        completed = subprocess.run(['git', '-C', folder, 'rev-parse', 'HEAD'], capture_output=True, text=True,
                                   timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() or None if completed.returncode == 0 else None


class UsageError(Exception):
    pass


def device_arguments(values):
    """The --device values script_manager takes. A sim: bound to a slot is
    given as the bare sim: (every slot), its pack folder made absolute."""
    sims = []
    others = []
    for value in values:
        for entry in value.split(','):
            entry = entry.strip()
            if not entry:
                continue
            # slot=device, split at the first '=' when it comes before the
            # device's scheme (a sim: query holds '=' of its own).
            device = entry.partition('=')[2] if '=' in entry.split(':', 1)[0] else entry
            if device.startswith('sim:'):
                sims.append(device)
            else:
                others.append(entry)
    if len(sims) > 1:
        raise UsageError('a simulated device answers every slot: bind one sim:, not {}'.format(len(sims)))
    if sims and others:
        raise UsageError('a simulated device answers every slot: it cannot run beside {}'.format(', '.join(others)))
    if sims:
        pack, sep, query = sims[0][len('sim:'):].partition('?')
        if pack and not os.path.isabs(pack) and os.path.isdir(pack):
            pack = os.path.abspath(pack)
        return ['sim:' + pack + sep + query]
    return others


def engine_argv(args, script_name):
    end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=args.timeout)
    argv = ['screenplan', '--script-name', script_name, '--workspace', args.workspace,
            '--log-level', args.log_level, '--end-time', end.strftime('%Y-%m-%d %H:%M:%S'),
            '--started-by', 'cli']
    for device in device_arguments(args.device):
        argv += ['--device', device]
    if args.inputs is not None:
        argv += ['--inputs-file', os.path.abspath(args.inputs)]
    if args.json:
        argv.append('--json')
    if args.data_root:
        argv += ['--data-root', os.path.abspath(args.data_root)]
    if args.approved_secrets is not None:
        argv += ['--approved-secrets'] + list(args.approved_secrets)
    if args.no_high_compatibility:
        argv.append('--no-high-compatibility')
    return argv


def run_command(args):
    folder = os.path.abspath(args.script)
    missing = [name for name in SCRIPT_FILES if not os.path.isfile(os.path.join(folder, name))]
    if missing:
        raise UsageError('{} is not a script folder: {} missing'.format(args.script, ', '.join(missing)))
    script_name = os.path.basename(folder.rstrip(os.sep))
    argv = engine_argv(args, script_name)

    # Before the engine is imported: its constants read --data-root from
    # sys.argv, and the detect and parallel workers it spawns read the
    # environment.
    if args.data_root:
        os.environ['SCREENPLAN_DATA_ROOT'] = os.path.abspath(args.data_root)
    search = [os.path.dirname(folder)] + [p for p in (os.environ.get('SCREENPLAN_SCRIPT_PATH') or '').split(os.pathsep) if p]
    os.environ['SCREENPLAN_SCRIPT_PATH'] = os.pathsep.join(search)
    os.environ['SCREENPLAN_SCRIPT_FOLDER'] = folder
    commit = git_commit(folder)
    if commit:
        os.environ['SCREENPLAN_SCRIPT_COMMIT'] = commit
    else:
        os.environ.pop('SCREENPLAN_SCRIPT_COMMIT', None)
    sys.argv = argv

    from ScriptEngine import script_manager
    try:
        script_manager.main()
        code = None
    except SystemExit as e:
        code = e.code
    result = script_manager.LAST_RUN_RESULT
    if result is not None:
        return result['exitCode']
    return code if isinstance(code, int) else 1


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == 'run':
            return run_command(args)
    except UsageError as e:
        parser.exit(2, 'screenplan: error: {}\n'.format(e))
    return 2


def entry_point():
    sys.exit(main())


if __name__ == '__main__':
    entry_point()

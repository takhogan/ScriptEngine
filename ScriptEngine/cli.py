# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
"""`screenplan`: run a script folder, with no controller and no account.

    screenplan run ./MyScript --device phone0=adb:SERIAL --inputs inputs.json --json
    screenplan secrets set|delete|list|get|migrate|export --to-controller
    screenplan plugins list [--json]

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
  2  also: a plugin action the script needs is not installed or not allowed (PLUGIN_UNAVAILABLE),
     or a script is in a newer format than this engine runs (VERSION_TOO_NEW)

Running a script runs its Python (expressions, shellScript actions) with your
access to this machine. Run only scripts you trust.'''

SCRIPT_FILES = ('actionRows.json', 'props.json', 'inputs.json', 'outputs.json')


def build_parser():
    parser = argparse.ArgumentParser(
        prog='screenplan',
        description='Run ScreenPlan scripts headless, with no controller and no account.')
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser(
        'run', help='run a script folder (running a script runs its Python)',
        description='Run a script folder on the devices you bind. Running a script runs its Python: its '
                    'expressions, conditions and shellScript actions run with your access to this machine, '
                    'so run only scripts you trust.',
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
    run.add_argument('--started-by', default='cli', metavar='WHO',
                     help='recorded as run-result.json\'s startedBy (default cli; the library, the pytest '
                          'plugin and the GitHub Action set their own)')
    run.add_argument('--allow-plugin', action='append', default=None, metavar='NAME',
                     help='let the script run this plugin action, repeatable; \'*\' allows every installed '
                          'plugin. A plugin is code: none runs unless allowed here or in '
                          '$SCREENPLAN_ALLOWED_PLUGINS (this flag replaces that variable for the run)')
    add_secrets_parser(commands)
    add_plugins_parser(commands)
    return parser


PLUGINS_HELP = '''Plugin actions are Python packages with an entry point in the group
screenplan.actions; a script runs one through its pluginAction type. A plugin is
code, so none runs unless the run's allowlist names it: screenplan run
--allow-plugin NAME, or SCREENPLAN_ALLOWED_PLUGINS (comma-separated, * for all).
A plugin that is not allowed is listed but never imported, so its schema is
shown only once it is allowed. Extra folders to find plugins in:
SCREENPLAN_PLUGIN_PATH, and {data root}/plugins.'''


def add_plugins_parser(commands):
    plugins = commands.add_parser('plugins', help='list the plugin actions installed here',
                                  description=PLUGINS_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = plugins.add_subparsers(dest='plugins_command', required=True)
    list_parser = verbs.add_parser('list', help='list installed plugins and whether each is allowed')
    list_parser.add_argument('--json', action='store_true', help='print JSON, with the allowed plugins\' schemas')
    list_parser.add_argument('--allow-plugin', action='append', default=None, metavar='NAME',
                             help='list as if this allowlist were set (repeatable; \'*\' for all)')


def plugins_command(args):
    import json
    from ScriptEngine import plugins
    allowed = None
    if args.allow_plugin is not None:
        allowed = plugins.allowlist({plugins.ALLOWED_ENV: plugins.allowlist_value(args.allow_plugin)})
    listing = plugins.describe_plugins(allowed=allowed)
    if args.json:
        json.dump(listing, sys.stdout, indent=2)
        sys.stdout.write('\n')
        return 0
    allowlist = listing['allowlist']
    print('allowlist: {}'.format('* (every installed plugin)' if allowlist == '*' else ', '.join(allowlist) or
                                 '(empty: no plugin runs)'), file=sys.stderr)
    if not listing['plugins']:
        print('no plugin actions are installed', file=sys.stderr)
    for entry in listing['plugins']:
        state = 'allowed' if entry['allowed'] else 'not allowed'
        if entry['error']:
            state += ', broken: ' + entry['error']
        print('{}\t{} {}\t{}'.format(entry['name'], entry['distribution'] or '?', entry['version'] or '', state))
    return 0


SECRETS_HELP = '''Secrets are kept in the OS keychain (macOS Keychain, Windows Credential Manager,
the Secret Service on Linux), one item per secret, in this installation's
namespace: screenplan:venv:<id> for a pip installation (the venv's path is in
each item's comment), screenplan:profile:<name> with SCREENPLAN_SECRETS_PROFILE,
or SCREENPLAN_SECRETS_NAMESPACE as given. A run also reads
SCREENPLAN_SECRET_<NAME> and a file named after the secret in
SCREENPLAN_SECRETS_DIR (Docker /run/secrets, a Kubernetes secret mount,
systemd's $CREDENTIALS_DIRECTORY). With no keychain, `set` refuses: use those.'''


def add_secrets_parser(commands):
    secrets = commands.add_parser(
        'secrets', help='store, list and delete secrets in the OS keychain', description=SECRETS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = secrets.add_subparsers(dest='secrets_command', required=True)
    set_parser = verbs.add_parser('set', help='store a secret: asked without echo, or read from stdin')
    set_parser.add_argument('name', help='the secret\'s name, as scripts read it')
    set_parser.add_argument('--stdin', action='store_true',
                            help='read the value from stdin (the default when stdin is not a terminal); '
                                 'one trailing newline is dropped')
    delete_parser = verbs.add_parser('delete', help='delete a secret')
    delete_parser.add_argument('name')
    list_parser = verbs.add_parser('list', help='list secret names and when each last changed (never values)')
    list_parser.add_argument('--all', action='store_true', help='every screenplan namespace, not only this one')
    list_parser.add_argument('--json', action='store_true', help='print JSON')
    export_parser = verbs.add_parser(
        'export', help='copy this namespace\'s secrets into the controller\'s',
        description='Copy every secret of this installation\'s namespace into a controller\'s, so a '
                    'controller added to this machine runs these scripts with the same secrets. '
                    'Values are read and written here; nothing is printed.')
    export_parser.add_argument('--to-controller', action='store_true', required=True,
                               help='the target is a controller\'s namespace')
    export_parser.add_argument('--controller-namespace', default='screenplan', metavar='NAMESPACE',
                               help='the controller\'s namespace: screenplan (the default), or '
                                    'screenplan:<installation id> for an extra environment')
    export_parser.add_argument('--overwrite', action='store_true',
                               help='replace secrets the controller already has (default: skip them)')
    export_parser.add_argument('--dry-run', action='store_true', help='say what would be copied, copy nothing')
    export_parser.add_argument('--json', action='store_true', help='print {"copied", "skipped"} (names) as JSON')
    verbs.add_parser('namespace', help='print this installation\'s namespace and why')
    get_parser = verbs.add_parser(
        'get', help='print one secret\'s value (for programs: the controller\'s webhooks)',
        description='Print the value of one secret, looked up as a run looks it up: the keychain, '
                    'then SCREENPLAN_SECRET_<NAME>, then SCREENPLAN_SECRETS_DIR. Exit 1 when there is none.')
    get_parser.add_argument('name')
    migrate_parser = verbs.add_parser(
        'migrate', help='copy device passwords from the old "ScriptEngine" keyring items (prints JSON)',
        description='Copy the device passwords that controllers before E2 kept as keyring items of the '
                    'service "ScriptEngine" into this installation\'s devices namespace '
                    '({namespace}:devices), each read back. The old items are kept, so a controller from '
                    'before E2 still finds them; while they are there, `set` and `delete` in a devices '
                    'namespace update or delete them too. Prints names, never values.')
    migrate_parser.add_argument(
        '--delete-old', action='store_true',
        help='for a later release, not used yet: also delete each old item once its copy reads back the '
             'same (the main controller\'s screenplan:devices only)')


def read_secret_value(name, from_stdin):
    if from_stdin or sys.stdin is None or not sys.stdin.isatty():
        value = sys.stdin.read() if sys.stdin is not None else ''
        if value.endswith('\r\n'):
            value = value[:-2]
        elif value.endswith('\n'):
            value = value[:-1]
        return value
    import getpass
    value = getpass.getpass('Value for {}: '.format(name))
    if getpass.getpass('Again: ') != value:
        raise UsageError('the two values differ; nothing was stored')
    return value


def secrets_command(args):
    import json
    from ScriptEngine import secrets_store
    try:
        store = secrets_store.SecretsStore()
    except ValueError as e:
        raise UsageError(str(e))
    namespace = store.namespace
    try:
        if args.secrets_command == 'namespace':
            print(namespace.name)
            print({'given': 'from ' + secrets_store.NAMESPACE_ENV,
                   'profile': 'from ' + secrets_store.PROFILE_ENV,
                   'bundle': "the controller's engine",
                   'venv': 'this installation: ' + str(namespace.comment)}[namespace.source], file=sys.stderr)
            return 0
        if args.secrets_command == 'set':
            secrets_store.check_secret_name(args.name)
            # Before asking for a value: say there is nowhere to put it.
            store.backend.entries(namespace.name)
            value = read_secret_value(args.name, args.stdin)
            if not value:
                raise UsageError('an empty value; nothing was stored')
            store.set(args.name, value)
            print('stored {} in {} ({})'.format(args.name, namespace.name, store.backend.name), file=sys.stderr)
            if namespace.name.endswith(secrets_store.DEVICES_SUFFIX) and secrets_store.mirror_legacy(
                    store.backend, args.name, value, reader=secrets_store.legacy_reader(store.backend)):
                print('updated the old {} item of {} too'.format(secrets_store.LEGACY_SERVICE, args.name),
                      file=sys.stderr)
            return 0
        if args.secrets_command == 'delete':
            mirrored = namespace.name.endswith(secrets_store.DEVICES_SUFFIX) and secrets_store.mirror_legacy(
                store.backend, args.name, delete=True, reader=secrets_store.legacy_reader(store.backend))
            if mirrored:
                print('deleted the old {} item of {} too'.format(secrets_store.LEGACY_SERVICE, args.name),
                      file=sys.stderr)
            if store.delete(args.name) or mirrored:
                print('deleted {} from {}'.format(args.name, namespace.name), file=sys.stderr)
                return 0
            print('screenplan: {} is not in {}'.format(args.name, namespace.name), file=sys.stderr)
            return 1
        if args.secrets_command == 'list':
            entries = store.entries(all_namespaces=args.all)
            if args.json:
                json.dump({'namespace': namespace.name, 'secrets': [e.to_dict() for e in entries]}, sys.stdout,
                          indent=2)
                sys.stdout.write('\n')
                return 0
            if not args.all:
                print('namespace {}'.format(namespace.name), file=sys.stderr)
            for entry in entries:
                changed = entry.to_dict()['modified'] or '-'
                print('{}\t{}'.format(changed, entry.name) if not args.all else
                      '{}\t{}\t{}'.format(changed, entry.namespace, entry.name))
            return 0
        if args.secrets_command == 'get':
            value, where = store.lookup(args.name)
            if value is None:
                print('screenplan: {} was not found: {}'.format(args.name, '; '.join(where)), file=sys.stderr)
                return 1
            sys.stdout.write(value + '\n')
            return 0
        if args.secrets_command == 'migrate':
            target = secrets_store.devices_namespace(namespace.name)
            outcome = secrets_store.migrate_legacy(store.backend, target, secrets_store.legacy_reader(store.backend),
                                                   delete_old=args.delete_old)
            json.dump(outcome, sys.stdout, indent=2)
            sys.stdout.write('\n')
            return 0 if not outcome['failed'] else 1
        if args.secrets_command == 'export':
            outcome = store.export_to(args.controller_namespace, overwrite=args.overwrite, dry_run=args.dry_run)
            if args.json:
                json.dump(outcome, sys.stdout)
                sys.stdout.write('\n')
            verb = 'would copy' if args.dry_run else 'copied'
            print('{} {} secret(s) from {} to {}{}'.format(
                verb, len(outcome['copied']), namespace.name, args.controller_namespace,
                ': ' + ', '.join(outcome['copied']) if outcome['copied'] else ''), file=sys.stderr)
            if outcome['skipped']:
                print('skipped (already there; --overwrite replaces them): ' + ', '.join(outcome['skipped']),
                      file=sys.stderr)
            return 0
    except secrets_store.KeychainUnavailable as e:
        print('screenplan: no keychain to store secrets in: {}'.format(e), file=sys.stderr)
        print('ScreenPlan keeps no secrets file of its own. Give a run its secrets as '
              'SCREENPLAN_SECRET_<NAME> environment variables, or as files in SCREENPLAN_SECRETS_DIR.',
              file=sys.stderr)
        return 3
    except (secrets_store.KeychainError, ValueError) as e:
        print('screenplan: {}'.format(e), file=sys.stderr)
        return 1
    return 2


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
            '--started-by', args.started_by or 'cli']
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
    if args.allow_plugin is not None:
        from ScriptEngine.plugins import ALLOWED_ENV, allowlist_value
        os.environ[ALLOWED_ENV] = allowlist_value(args.allow_plugin)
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
    except Exception:
        # A run that stopped before it started (a script that does not load):
        # run-result.json says why, and its exitCode is ours.
        import traceback
        traceback.print_exc()
        code = 1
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
        if args.command == 'secrets':
            return secrets_command(args)
        if args.command == 'plugins':
            return plugins_command(args)
    except UsageError as e:
        parser.exit(2, 'screenplan: error: {}\n'.format(e))
    return 2


def entry_point():
    sys.exit(main())


if __name__ == '__main__':
    entry_point()

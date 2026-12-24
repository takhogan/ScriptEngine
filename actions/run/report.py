# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""The Action's report: step outputs, the job summary, and run.zip (the run folder).

    python report.py OUT_DIR EXIT_CODE
"""
import json
import os
import sys
import uuid
import zipfile


def write_output(name, value):
    path = os.environ.get('GITHUB_OUTPUT')
    if not path:
        print('{}={}'.format(name, value))
        return
    delimiter = 'EOF_' + uuid.uuid4().hex
    with open(path, 'a', encoding='utf-8') as output:
        output.write('{}<<{}\n{}\n{}\n'.format(name, delimiter, value, delimiter))


def pack(run_folder, zip_path):
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for folder, _, files in os.walk(run_folder):
            for name in files:
                path = os.path.join(folder, name)
                archive.write(path, os.path.join(os.path.basename(run_folder.rstrip('/\\')),
                                                 os.path.relpath(path, run_folder)))


def main(out_dir, exit_code):
    result_path = os.path.join(out_dir, 'run-result.json')
    try:
        with open(result_path, encoding='utf-8') as result_file:
            result = json.load(result_file)
    except (OSError, ValueError):
        result = None
    if result is None:
        os.remove(result_path) if os.path.exists(result_path) else None
        write_output('status', '')
        summary = '### ScreenPlan run did not start\n\n`screenplan run` exited {} with no run-result.json; ' \
                  'its message is in the step log.\n'.format(exit_code)
    else:
        run_folder = result.get('runFolder') or ''
        write_output('status', result.get('status', ''))
        write_output('run-result', result_path)
        write_output('run-folder', run_folder)
        write_output('outputs', json.dumps({k: (v or {}).get('value') for k, v in (result.get('outputs') or {}).items()}))
        if run_folder and os.path.isdir(run_folder):
            pack(run_folder, os.path.join(out_dir, 'run.zip'))
        error = result.get('error') or {}
        lines = ['### ScreenPlan run: {} `{}`'.format((result.get('script') or {}).get('name'), result.get('status')), '',
                 '| | |', '|---|---|',
                 '| exit code | {} |'.format(result.get('exitCode')),
                 '| devices | {} |'.format(', '.join('{}={}'.format(k, v) for k, v in (result.get('devices') or {}).items())),
                 '| run id | {} |'.format(result.get('runId'))]
        if error:
            lines.append('| error | {}: {} |'.format(error.get('code'), str(error.get('message')).replace('|', '\\|')))
            if error.get('action'):
                lines.append('| failing action | {} |'.format(error.get('action')))
        lines += ['', 'run-result.json and run.zip (the run folder) are in the run\'s artifact.', '']
        summary = '\n'.join(lines)
    print(summary)
    summary_path = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary_path:
        with open(summary_path, 'a', encoding='utf-8') as summary_file:
            summary_file.write(summary + '\n')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])

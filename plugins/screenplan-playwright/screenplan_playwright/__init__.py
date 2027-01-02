# SPDX-FileCopyrightText: Tak Hogan
# SPDX-License-Identifier: Apache-2.0
"""browserSteps: the part of a task that is a web page, as Playwright steps
(Phase 3, H2.3).

One action opens a browser page, runs its steps in order, and closes the
browser. A step's kind is its `do`:

    goto         url                       open a page (relative to the last one)
    click        selector                  also dblclick: true, button
    fill         selector, value | secret  replace an input's text; a secret is looked up, never inline
    type         selector, value | secret  press each key, for inputs that listen to keys
    press        key, selector?            Enter, Tab, Control+A…
    select       selector, value           an <option> by value or label
    check, uncheck, hover   selector
    waitFor      selector, state?          visible (default), hidden, attached, detached
    waitForUrl   url                       a glob (**/done) or, as /…/, a regex
    expectText   selector, text            the element's text contains it, or the step fails
    extract      selector, name, attribute?   the element's text (or attribute, or "value") to a variable
    extractAll   selector, name, attribute?   the same for every match, as a list
    evaluate     script, name?             JavaScript in the page; its value to a variable
    screenshot   name?, selector?, fullPage?  a PNG in the action's run folder
    wait         ms

Selectors are Playwright's: CSS, text=…, role=button[name="Save"], xpath=….
url, selector, value, text, key and script are templates ({variable}).

A step that times out, an expectText that does not hold, or a page error is
a failure (a detect that found nothing): the action's firstMatch sibling runs.
A step that is wrong (an unknown `do`, a missing selector) and a browser that
will not start end the run.

`session`: a name that carries cookies, local storage and the last URL to the
next browserSteps action with the same name, in the same engine process. It
is kept in memory, never written to the run folder (cookies are credentials).
"""
import os
import re
import threading
import time
import urllib.parse

from screenplan.plugins import ActionPlugin, ActionResult

__version__ = '0.1.0'

EXECUTABLE_ENV = 'SCREENPLAN_PLAYWRIGHT_EXECUTABLE'
BROWSERS = ('chromium', 'firefox', 'webkit')
STEP_KINDS = ('goto', 'click', 'fill', 'type', 'press', 'select', 'check', 'uncheck', 'hover', 'waitFor', 'waitForUrl',
              'expectText', 'extract', 'extractAll', 'evaluate', 'screenshot', 'wait')
NEEDS_SELECTOR = ('click', 'fill', 'type', 'select', 'check', 'uncheck', 'hover', 'waitFor', 'expectText', 'extract',
                  'extractAll')
TEMPLATED = ('url', 'selector', 'value', 'text', 'key', 'script')

_sessions = {}
_sessions_lock = threading.Lock()


class BrowserStepsError(Exception):
    """A step list that cannot run, or a browser that will not start."""


class StepFailed(Exception):
    """A step that did not hold on this page: the action fails, a sibling may run."""


SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['steps'],
    'properties': {
        'url': {'type': 'string', 'title': 'Start at', 'x-screenplan-input': 'template',
                'description': 'The page to open first. Blank: the session\'s last page, or about:blank.'},
        'steps': {'type': 'array', 'title': 'Steps', 'default': [],
                  'description': 'The steps, in order, as JSON: [{"do": "fill", "selector": "#user", "value": "{name}"}, '
                                 '{"do": "click", "selector": "text=Sign in"}, {"do": "extract", "selector": "h1", '
                                 '"name": "greeting"}]. Kinds: ' + ', '.join(STEP_KINDS) + '.',
                  'items': {'type': 'object', 'required': ['do'],
                            'properties': {'do': {'type': 'string', 'enum': list(STEP_KINDS)},
                                           # A secret's name (fill, type): marked, so the controller
                                           # asks for it and the engine's gate checks it first.
                                           'secret': {'type': 'string', 'x-screenplan-secret': True}}}},
        'session': {'type': 'string', 'title': 'Session',
                    'description': 'A name: the next action with it starts with these cookies and this page.'},
        'browser': {'type': 'string', 'enum': list(BROWSERS), 'default': 'chromium', 'title': 'Browser'},
        'channel': {'type': 'string', 'title': 'Installed browser',
                    'description': 'chrome or msedge: use the installed Chrome or Edge, so no `playwright install`.'},
        'headless': {'type': 'boolean', 'default': True, 'title': 'Headless'},
        'viewportWidth': {'type': 'integer', 'default': 1280, 'minimum': 100, 'title': 'Width'},
        'viewportHeight': {'type': 'integer', 'default': 800, 'minimum': 100, 'title': 'Height'},
        'stepTimeoutSeconds': {'type': 'number', 'default': 15, 'minimum': 0.1, 'title': 'Step timeout (s)'},
        'screenshot': {'type': 'string', 'enum': ['onFailure', 'always', 'never'], 'default': 'onFailure',
                       'title': 'Screenshot of the end',
                       'description': 'A PNG of the page when the action ends, in its run folder.'},
        'ignoreHttpsErrors': {'type': 'boolean', 'default': False, 'title': 'Ignore TLS errors'},
    },
}


def _session(name):
    with _sessions_lock:
        return dict(_sessions.get(name) or {})


def _save_session(name, storage_state, url):
    with _sessions_lock:
        _sessions[name] = {'storage_state': storage_state, 'url': url}


def forget_sessions():
    with _sessions_lock:
        _sessions.clear()


def check_steps(steps):
    """A step list that will run, or BrowserStepsError naming the first wrong step."""
    if not isinstance(steps, list):
        raise BrowserStepsError('steps must be a list of steps')
    for number, step in enumerate(steps, 1):
        if not isinstance(step, dict) or step.get('do') not in STEP_KINDS:
            raise BrowserStepsError('step {}: "do" must be one of {}'.format(number, ', '.join(STEP_KINDS)))
        kind = step['do']
        if kind in NEEDS_SELECTOR and not step.get('selector'):
            raise BrowserStepsError('step {} ({}) needs a selector'.format(number, kind))
        if kind in ('fill', 'type') and ('value' in step) == ('secret' in step):
            raise BrowserStepsError('step {} ({}) needs one of value and secret'.format(number, kind))
        if kind in ('select',) and 'value' not in step:
            raise BrowserStepsError('step {} (select) needs a value'.format(number))
        if kind in ('goto', 'waitForUrl') and not step.get('url'):
            raise BrowserStepsError('step {} ({}) needs a url'.format(number, kind))
        if kind == 'press' and not step.get('key'):
            raise BrowserStepsError('step {} (press) needs a key'.format(number))
        if kind == 'expectText' and 'text' not in step:
            raise BrowserStepsError('step {} (expectText) needs a text'.format(number))
        if kind in ('extract', 'extractAll') and not step.get('name'):
            raise BrowserStepsError('step {} ({}) needs a name for its variable'.format(number, kind))
        if kind == 'evaluate' and not step.get('script'):
            raise BrowserStepsError('step {} (evaluate) needs a script'.format(number))
        if kind == 'wait' and not isinstance(step.get('ms'), (int, float)):
            raise BrowserStepsError('step {} (wait) needs ms, a number'.format(number))
    return steps


def _url_matcher(text):
    if len(text) > 2 and text.startswith('/') and text.endswith('/'):
        return re.compile(text[1:-1])
    return text


def _describe(step, secret_shown='***'):
    parts = [step['do']]
    for key in ('url', 'selector', 'key', 'name', 'text'):
        if step.get(key) not in (None, ''):
            parts.append('{}={!r}'.format(key, step[key]))
    if 'secret' in step:
        parts.append('value={} (secret {})'.format(secret_shown, step['secret']))
    elif 'value' in step:
        parts.append('value={!r}'.format(step['value']))
    return ' '.join(parts)


class BrowserSteps(ActionPlugin):
    name = 'browserSteps'
    title = 'Web page steps (Playwright)'
    description = ('Opens a web page in a browser and runs steps on it: go to, click, fill (from a secret too), '
                   'press, select, wait for, expect text, extract text to variables, run JavaScript, screenshot. '
                   'A step that times out or does not hold is a failure, as for a detect.')
    targets = ('none',)
    schema = SCHEMA

    def run(self, action_data, context):
        steps = check_steps(action_data.get('steps') or [])
        # Playwright's sync API wants a thread with no asyncio loop: give it its own.
        outcome = {}
        worker = threading.Thread(target=self._run_in_thread, args=(action_data, steps, context, outcome),
                                  name='browserSteps', daemon=True)
        worker.start()
        worker.join()
        if 'error' in outcome:
            raise outcome['error']
        return outcome['result']

    def _run_in_thread(self, action_data, steps, context, outcome):
        try:
            outcome['result'] = self._run(action_data, steps, context)
        except BaseException as e:  # handed back to the engine's thread
            outcome['error'] = e

    def _launch(self, playwright, action_data):
        browser_name = action_data.get('browser') or 'chromium'
        options = {'headless': bool(action_data.get('headless', True))}
        channel = (action_data.get('channel') or '').strip()
        executable = os.environ.get(EXECUTABLE_ENV)
        if channel:
            options['channel'] = channel
        elif executable and browser_name == 'chromium':
            options['executable_path'] = executable
        try:
            return getattr(playwright, browser_name).launch(**options)
        except Exception as e:
            raise BrowserStepsError(
                'could not start {}{}: {}. Install its browser with `python -m playwright install {}`, set channel '
                'to chrome or msedge to use an installed one, or set {} to a Chromium executable'.format(
                    browser_name, ' (channel {})'.format(channel) if channel else '', str(e).splitlines()[0],
                    browser_name, EXECUTABLE_ENV)) from e

    def _run(self, action_data, steps, context):
        try:
            from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, sync_playwright
        except ImportError as e:
            raise BrowserStepsError('playwright is not installed: pip install screenplan-playwright, then '
                                    '`python -m playwright install chromium`') from e

        session_name = (action_data.get('session') or '').strip()
        saved = _session(session_name) if session_name else {}
        timeout_ms = float(action_data.get('stepTimeoutSeconds') or 15) * 1000
        remaining = context.timeout_seconds
        start_url = context.render(action_data.get('url') or '').strip() or saved.get('url') or ''
        values, done, log_lines = {}, [], []
        failure = None
        screenshot_mode = action_data.get('screenshot') or 'onFailure'
        started = time.monotonic()
        final_url, title, page_errors = start_url, '', []

        with sync_playwright() as playwright:
            browser = self._launch(playwright, action_data)
            try:
                page_context = browser.new_context(
                    viewport={'width': int(action_data.get('viewportWidth') or 1280),
                              'height': int(action_data.get('viewportHeight') or 800)},
                    storage_state=saved.get('storage_state'),
                    ignore_https_errors=bool(action_data.get('ignoreHttpsErrors')))
                page = page_context.new_page()
                page.on('pageerror', lambda error: page_errors.append(str(error)))
                if remaining is not None:
                    timeout_ms = max(100.0, min(timeout_ms, remaining * 1000))
                page.set_default_timeout(timeout_ms)
                current = [0, 'goto']
                try:
                    if start_url:
                        log_lines.append(self._step(page, {'do': 'goto', 'url': start_url}, 0, context, values,
                                                    timeout_ms))
                    for number, step in enumerate(steps, 1):
                        current[:] = [number, step['do']]
                        line = self._step(page, step, number, context, values, timeout_ms)
                        log_lines.append(line)
                        done.append(number)
                except StepFailed as e:
                    failure = str(e)
                except PlaywrightTimeout as e:
                    failure = 'step {} ({}) timed out: {}'.format(current[0], current[1], _first_line(e))
                except PlaywrightError as e:
                    failure = 'step {} ({}) failed: {}'.format(current[0], current[1], _first_line(e))
                final_url = page.url
                title = _safe(page.title)
                if screenshot_mode == 'always' or (screenshot_mode == 'onFailure' and failure):
                    self._screenshot(page, context, 'end', full_page=False)
                if session_name:
                    _save_session(session_name, page_context.storage_state(), final_url)
                page_context.close()
            finally:
                browser.close()

        for line in log_lines:
            context.log(line)
        fields = {'steps': len(steps), 'completed': len(done), 'url': _shown_url(final_url), 'title': title,
                  'extracted': sorted(values), 'elapsed_ms': int((time.monotonic() - started) * 1000),
                  'browser': action_data.get('browser') or 'chromium'}
        if page_errors:
            fields['page_errors'] = page_errors[:10]
        context.add_file('steps.txt', '\n'.join(log_lines + ([('FAILED: ' + failure)] if failure else [])))
        output = {'url': final_url, 'title': title, 'values': values, 'completed': len(done)}
        if failure:
            failure = context.redact(failure)
            fields['failure'] = failure
            context.log(failure)
            return ActionResult.failure(failure, fields=fields)
        return ActionResult(output=output, variables=dict(values), fields=fields,
                            summary='ran {} steps on {}'.format(len(steps), _shown_url(final_url)))

    def _step(self, page, step, number, context, values, timeout_ms):
        step = dict(step)
        for key in TEMPLATED:
            if isinstance(step.get(key), str):
                step[key] = context.render(step[key])
        kind = step['do']
        line = '{:>2}. {}'.format(number, _describe(step))
        step_timeout = float(step['timeoutSeconds']) * 1000 if step.get('timeoutSeconds') else timeout_ms
        selector = step.get('selector')

        if kind == 'goto':
            url = urllib.parse.urljoin(page.url, step['url']) if page.url.startswith('http') else step['url']
            response = page.goto(url, timeout=step_timeout, wait_until=step.get('waitUntil') or 'load')
            if response is not None and response.status >= 400 and not step.get('allowErrorStatus'):
                raise StepFailed('step {} (goto) answered HTTP {}'.format(number, response.status))
        elif kind == 'click':
            locator = page.locator(selector).first
            options = {'timeout': step_timeout, 'button': step.get('button') or 'left'}
            locator.dblclick(**options) if step.get('dblclick') else locator.click(**options)
        elif kind in ('fill', 'type'):
            value = context.get_secret(step['secret']) if 'secret' in step else str(step['value'])
            locator = page.locator(selector).first
            if kind == 'fill':
                locator.fill(value, timeout=step_timeout)
            else:
                locator.press_sequentially(value, timeout=step_timeout)
        elif kind == 'press':
            if selector:
                page.locator(selector).first.press(step['key'], timeout=step_timeout)
            else:
                page.keyboard.press(step['key'])
        elif kind == 'select':
            locator = page.locator(selector).first
            value = step['value']
            try:
                locator.select_option(value=str(value), timeout=step_timeout)
            except Exception:
                locator.select_option(label=str(value), timeout=step_timeout)
        elif kind == 'check':
            page.locator(selector).first.check(timeout=step_timeout)
        elif kind == 'uncheck':
            page.locator(selector).first.uncheck(timeout=step_timeout)
        elif kind == 'hover':
            page.locator(selector).first.hover(timeout=step_timeout)
        elif kind == 'waitFor':
            page.locator(selector).first.wait_for(state=step.get('state') or 'visible', timeout=step_timeout)
        elif kind == 'waitForUrl':
            page.wait_for_url(_url_matcher(step['url']), timeout=step_timeout)
        elif kind == 'expectText':
            wanted = str(step['text'])
            locator = page.locator(selector).first
            deadline = time.monotonic() + step_timeout / 1000
            text = ''
            while True:
                try:
                    text = locator.inner_text(timeout=max(100, int((deadline - time.monotonic()) * 1000)))
                except Exception:
                    text = None
                if text is not None and wanted.lower() in text.lower():
                    break
                if time.monotonic() >= deadline:
                    raise StepFailed('step {} (expectText): {!r} does not contain {!r}'.format(
                        number, (text or '')[:200], wanted) if text is not None else
                        'step {} (expectText): no element {!r}'.format(number, selector))
                time.sleep(0.1)
        elif kind == 'extract':
            locator = page.locator(selector).first
            locator.wait_for(state='attached', timeout=step_timeout)
            values[step['name']] = _read(locator, step.get('attribute'))
            line += ' -> {!r}'.format(values[step['name']])
        elif kind == 'extractAll':
            locator = page.locator(selector)
            if step.get('wait', True):
                locator.first.wait_for(state='attached', timeout=step_timeout)
            values[step['name']] = [_read(locator.nth(index), step.get('attribute')) for index in range(locator.count())]
            line += ' -> {} items'.format(len(values[step['name']]))
        elif kind == 'evaluate':
            value = page.evaluate(step['script'])
            if step.get('name'):
                values[step['name']] = value
                line += ' -> {!r}'.format(value)
        elif kind == 'screenshot':
            self._screenshot(page, context, step.get('name') or 'step{}'.format(number), full_page=bool(step.get('fullPage')),
                             selector=selector)
        elif kind == 'wait':
            page.wait_for_timeout(float(step['ms']))
        return line

    def _screenshot(self, page, context, name, full_page=False, selector=None):
        folder = context.run_folder
        if not folder:
            return None
        safe = ''.join(c if c.isalnum() or c in '-_' else '_' for c in str(name))
        path = os.path.join(folder, '{}-browserSteps-{}.png'.format(_label(context), safe))
        try:
            if selector:
                page.locator(selector).first.screenshot(path=path)
            else:
                page.screenshot(path=path, full_page=full_page)
        except Exception as e:  # a screenshot is a record, never the reason a run fails
            context.log('screenshot {} not taken: {}'.format(name, _first_line(e)), level='debug')
            return None
        return path


def _label(context):
    return str(getattr(context, 'action_label', '') or 'pluginAction').replace(os.sep, '_')


def _read(locator, attribute):
    if attribute in (None, '', 'text'):
        return locator.inner_text()
    if attribute == 'value':
        return locator.input_value()
    if attribute == 'html':
        return locator.inner_html()
    return locator.get_attribute(attribute)


def _safe(call):
    try:
        return call()
    except Exception:
        return ''


def _first_line(error):
    lines = [line for line in str(error).splitlines() if line.strip()]
    return lines[0] if lines else type(error).__name__


def _shown_url(url):
    """The URL without its query and fragment: a token in a query stays out of the result."""
    parts = urllib.parse.urlsplit(url or '')
    if not parts.scheme:
        return url or ''
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))

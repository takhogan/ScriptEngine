# screenplan-playwright

A ScreenPlan plugin action, `browserSteps`. It handles the part of a task
that is a web page, as Playwright steps: go to, click, fill (from a secret
too), wait, expect, and extract text into script variables. ScriptEngine's
`docs/plugins.md` explains plugin actions.

```bash
pip install ./plugins/screenplan-playwright      # not published yet
python -m playwright install chromium            # or set channel: chrome to use an installed Chrome
screenplan run <script> --allow-plugin browserSteps
```

On a controller, add `"browserSteps"` to `allowedPlugins`. For the bundled
engine, see `docs/plugins.md`: this plugin is installed into
`{data root}/plugins` rather than built into the bundle.

## The action

Each action starts a browser, opens `url`, runs `steps` in order, and closes
the browser. In the editor, `steps` is JSON:

```json
[
  {"do": "fill", "selector": "#user", "value": "{user}"},
  {"do": "fill", "selector": "#password", "secret": "SHOP_PASSWORD"},
  {"do": "click", "selector": "role=button[name=\"Sign in\"]"},
  {"do": "waitForUrl", "url": "**/orders"},
  {"do": "extractAll", "selector": "li.order", "name": "orders"}
]
```

| `do` | keys | |
|---|---|---|
| `goto` | `url`, `waitUntil`, `allowErrorStatus` | A URL relative to the current page works. An HTTP status of 400 or more is a failure, unless allowed. |
| `click` | `selector`, `button`, `dblclick` | |
| `fill`, `type` | `selector`, `value` or `secret` | `fill` replaces the text. `type` presses each key. |
| `press` | `key`, `selector`? | `Enter`, `Tab`, `Control+A`… |
| `select` | `selector`, `value` | An option's value or its label. |
| `check`, `uncheck`, `hover` | `selector` | |
| `waitFor` | `selector`, `state` | `visible` (the default), `hidden`, `attached`, `detached`. |
| `waitForUrl` | `url` | A glob, or `/regex/`. |
| `expectText` | `selector`, `text` | The element's text contains `text`, case ignored, or the action fails. |
| `extract` | `selector`, `name`, `attribute` | The element's text into the variable `name`. `attribute` reads an attribute instead, `value` reads an input, and `html` reads the markup. |
| `extractAll` | `selector`, `name`, `attribute`, `wait` | The same for every match, as a list. |
| `evaluate` | `script`, `name` | JavaScript run in the page. Its value goes into `name`. |
| `screenshot` | `name`, `selector`, `fullPage` | A PNG in the action's run folder. |
| `wait` | `ms` | |

- **Selectors** are Playwright's: CSS, `text=…`, `role=button[name="…"]`, `xpath=…`. The first match is used.
- **Templates:** `url`, `selector`, `value`, `text`, `key` and `script` take `{expression}`.
- **Timeouts:** each step waits up to `stepTimeoutSeconds` (15), or its own `timeoutSeconds`.

**Results:**

- The output variable gets `{url, title, values, completed}`.
- Each extracted `name` also becomes a script variable.
- The run folder has `…-browserSteps-steps.txt`, the steps as they ran.
- It also gets a screenshot of the page at the end: on a failure by default, or always, or never.
- The result file records the URL without its query, the title, the steps completed, the names extracted, and the page's script errors.

**Failure:** a step that times out, an `expectText` that does not hold, or an
error page all make the action fail, like a detect that found nothing. Its
firstMatch sibling then runs. A wrong step list, or a browser that will not
start, ends the run with the reason.

**Secrets:** `{"secret": "NAME"}` is looked up with the engine's secret lookup,
the same one as httpRequest's `secretName`. It is never written inline, and
the engine redacts it from logs, the result, and the variables. Screenshots of
a password field show dots, but a secret typed into a plain text field shows
in a screenshot. Set `screenshot: never` for such a page.

**`session`:** a name. The next browserSteps action with the same name starts
with this one's cookies, local storage and last page, so one action can sign
in and the next can work. Sessions live in the engine process's memory and
are never written to the run folder, because cookies are credentials. A child
script run in another process starts fresh.

**Other settings:**

- `browser`: chromium, firefox or webkit.
- `channel`: `chrome` or `msedge`, to use the installed browser.
- `headless` (true by default), plus the viewport and `ignoreHttpsErrors`.
- `SCREENPLAN_PLAYWRIGHT_EXECUTABLE`: a Chromium executable to use, for a machine whose Playwright browsers are another build.

## Example

`examples/SignIn` signs in to the small shop in `examples/site.py`, then, in
a second action on the same session, reads the orders page:

```bash
python plugins/screenplan-playwright/examples/site.py &
SCREENPLAN_SECRET_DEMO_PASSWORD=demo-password \
  screenplan run plugins/screenplan-playwright/examples/SignIn --allow-plugin browserSteps
```

A pass is `status: passed`, with `orders` set to the three orders and
`orderCount: 3`. The second action's run folder has a screenshot of the
orders page. With the wrong password, the first action fails on its
`waitForUrl` and the run fails.

## Licence

Apache-2.0. Its dependencies:

- playwright: Apache-2.0. Its bundled Node.js driver is MIT, and its third-party notices ship in the wheel.
- greenlet: MIT and PSF-2.0.

The browsers are downloaded separately by `playwright install` and are not
distributed with this package: Chromium (BSD-3-Clause), Firefox (MPL-2.0),
WebKit (LGPL-2.1 and BSD).

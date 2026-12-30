# screenplan-http

A ScreenPlan plugin action, `httpRequest`. It makes an HTTP API call as a
script step, with no `shellScript` needed. ScriptEngine's `docs/plugins.md`
explains plugin actions.

```bash
pip install ./plugins/screenplan-http        # not published yet
screenplan run ./MyScript --allow-plugin httpRequest
```

On a controller, add `"httpRequest"` to `allowedPlugins` in
`server_config.json`. It uses only the standard library (urllib), so it works
in the controller's bundled engine too: install it with
`pip install --target "{data root}/plugins" ./plugins/screenplan-http`.

## What it does

The answer goes to the action's output variable:

```python
{"status": 200, "ok": True, "headers": {...}, "body": {...}, "url": "...", "elapsed_ms": 12}
```

`body` is the parsed JSON when the answer is JSON, and the text otherwise.
`extract` copies parts of the body into variables of their own, by JSON
pointer: `{"orderId": "/data/id"}` sets `orderId`. A pointer that finds
nothing sets None.

A status other than `expectStatus` is a failure. The default is `2xx`; other
forms are `200`, `200-299`, `200,404` and `any`. On a failure, the action's
firstMatch siblings are tried next, as after a detect that found nothing. So
does a call that never got an answer: a timeout, a refused connection or a
TLS error. Its output then has `status: null` and an `error`. A request that
cannot be made as written fails the run with an error. Examples: a URL that
is not http or https, auth with no secret, or an answer over
`maxResponseBytes`.

| param | |
|---|---|
| `method` | GET, POST, PUT, PATCH, DELETE, HEAD or OPTIONS |
| `url` | a template: `https://api.example.com/items/{item_id}` |
| `query`, `headers` | JSON objects. Each value is a template. |
| `json` | a Python expression sent as the JSON body, for example `{"name": name}` |
| `body` | a text body, as a template, used when `json` is empty |
| `auth`, `secretName`, `username`, `authName` | see below |
| `expectStatus`, `responseType` (auto, json or text), `extract` | |
| `timeoutSeconds` (30), `followRedirects` (true), `verifyTls` (true), `maxResponseBytes` (10 MB) | |

The timeout never runs past the run's own end time. Proxies come from the
usual `HTTPS_PROXY` and `NO_PROXY` variables. CA certificates come from
certifi when it is installed (the engine depends on it), and from the system
otherwise.

## Secrets

Never type a secret into the action. `secretName` names one, and `auth` says
how to send it:

| `auth` | sends |
|---|---|
| `bearer` | `Authorization: Bearer <secret>` |
| `basic` | `Authorization: Basic base64(<username>:<secret>)` |
| `header` | `<authName>: <secret>`. `authName` defaults to `X-Api-Key`. |
| `query` | `?<authName>=<secret>`. `authName` defaults to `api_key`. |

The plugin reads the value with `context.get_secret(secretName)`, which is
the engine's existing lookup:

1. The secret gate (`secret_gate.approved_secrets()`) is checked first. When the controller asked for approval and the name is not approved, the run stops and asks.
2. Then `providers.secrets_provider(attached).get_secret(name)` reads it. When the engine runs attached to the controller, that is the controller's store. Otherwise it is the local keychain, then `SCREENPLAN_SECRET_<NAME>`, then `SCREENPLAN_SECRETS_DIR`. A missing secret is `providers.SecretUnavailable`, and the action fails with an error that names it.

The engine replaces the value with `***` in every log line, summary, result
field and file of the action. It does the same for the base64 token and the
URL-encoded form, which the plugin registers with `context.mark_secret`. The
same goes for the output and variables, so an API that echoes the key back
gives the script `***`. A query secret shows as `***` in the recorded URL.
A secret the script already holds from a getSecret action can go in a
header template (`{"X-Key": "{my_secret}"}`), and it is redacted too. `auth`
is still the simpler way.

## Licence

Apache-2.0. It has no dependencies beyond the standard library and
`screenplan` (Apache-2.0).

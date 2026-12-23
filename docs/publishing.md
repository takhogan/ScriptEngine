# Publishing screenplan (not done yet)

Nothing has been published. The three packages below are built and checked
locally only. Publishing waits on the employer and IP check in the marketing
plan (§2), which the maintainer signs off.

| Package (PyPI name) | Repo | Version | Licence |
|---|---|---|---|
| `screenplan-contracts-schemas` | screenplan-contracts | 0.2.0 | Apache-2.0 |
| `screenplan-contracts` | screenplan-contracts-py | 0.2.0 | Apache-2.0 |
| `screenplan` | ScriptEngine | 0.1.0 | Apache-2.0 |

`@screenplan/contracts` (npm, from screenplan-contracts) is at 0.2.0 too.

## Before the first upload

1. **The IP check (§2).** It comes first, and only the maintainer can do it.
2. **Names.** Reserve `screenplan`, `screenplan-contracts` and
   `screenplan-contracts-schemas` on PyPI (and `@screenplan` on npm) under
   the project's own account. None of them was on PyPI when this was
   written. Nothing has been reserved.
3. **pikvm-lib.** The `[pikvm]` extra names the fork by URL
   (`pikvm_lib @ https://github.com/.../archive/<commit>.zip`). PyPI rejects
   any upload whose metadata has a direct URL. PyPI's own `pikvm-lib` 0.5.0
   lacks the `http_timeout` and `ws_timeout` the engine passes. So either:
   - publish the fork under a name of its own (it is GPL-3.0, like
     upstream) and depend on that; or
   - drop the extra from the published metadata until A10, and document
     `pip install screenplan "pikvm_lib @ <fork zip>"`.
4. **screenplan-client-local-interface** (ISC) is not on PyPI. The
   `[controller]` extra names it by version (`>=0.3,<0.4`), so it has to be
   published before that extra installs from PyPI. The controller's
   build venv still installs it from git (`setup/venv_requirements.txt`).
5. **Order.** Publish `screenplan-contracts-schemas`, then
   `screenplan-contracts`, then `screenplan`: each depends on the one before
   it by semver range.

## Build and check

```sh
python -m pip install build twine
for project in screenplan-contracts screenplan-contracts-py ScriptEngine; do
  python -m build --outdir dist "$project"
done
python -m twine check dist/*
```

Test-install from the local files only, in a clean venv with no display:

```sh
python -m venv /tmp/sp && /tmp/sp/bin/pip install --find-links dist screenplan
/tmp/sp/bin/screenplan run ./examples/Example \
  --device phone0=sim:./examples/Example/sim --json
```

It must print a run-result.json with `"status": "passed"`.

## Upload (once the above is settled)

Use a PyPI API token scoped to each project, or trusted publishing from
CI. Try TestPyPI first:

```sh
python -m twine upload --repository testpypi dist/*
```

The CI workflow (`.github/workflows/ci.yml`, once added) builds and checks
the wheels. It does not upload them.

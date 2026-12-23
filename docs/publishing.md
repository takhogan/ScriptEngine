# Publishing screenplan (not done yet)

Nothing has been published. The packages below are built and checked
locally only.

| Package (PyPI name) | Repo | Version | Licence |
|---|---|---|---|
| `screenplan-contracts-schemas` | screenplan-contracts | 0.2.0 | Apache-2.0 |
| `screenplan-contracts` | screenplan-contracts-py | 0.2.0 | Apache-2.0 |
| `screenplan` | ScriptEngine | 0.1.0 | Apache-2.0 |
| `screenplan-pikvm-lib` | pikvm-lib (fork) | 0.5.1 | GPL-3.0-only |

`@screenplan/contracts` (npm, from screenplan-contracts) is at 0.2.0 too.

## Before the first upload

1. **The common-sense check (§2 of the marketing plan).** Nothing that
   isn't public knowledge goes out: no employer or client names, internal
   hosts or addresses, credentials, or work scripts and data. Done for
   these packages on 2026-12-23; repeat it on anything new before it goes up.
2. **Names.** Reserve `screenplan`, `screenplan-contracts` and
   `screenplan-contracts-schemas` on PyPI (and `@screenplan` on npm) under
   the project's own account. None of them was on PyPI when this was
   written. Nothing has been reserved.
3. **screenplan-pikvm-lib.** PyPI refuses a direct URL in a dependency, and
   PyPI's own `pikvm-lib` 0.5.0 lacks the `http_timeout` and `ws_timeout`
   the engine passes. So `[pikvm]` depends on `screenplan-pikvm-lib>=0.5.1,<0.6`:
   the fork's `screenplan` branch (pikvm-lib repo, branch
   `claude/screenplan-pikvm-lib`) under a name of its own, GPL-3.0 and the
   same `pikvm_lib` module. Publish it before `screenplan`. A10 later
   replaces it with an Apache-2.0 client in the base install. Don't use the
   fork's own `publish.yml` for this: it uploads as `pikvm-lib`.
4. **screenplan-client-local-interface** (ISC) is not on PyPI. The
   `[controller]` extra names it by version (`>=0.3,<0.4`), so it has to be
   published before that extra installs from PyPI. The controller's
   build venv still installs it from git (`setup/venv_requirements.txt`).
5. **Order.** Publish `screenplan-contracts-schemas`, then
   `screenplan-contracts` and `screenplan-pikvm-lib`, then `screenplan`: each depends on the one before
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

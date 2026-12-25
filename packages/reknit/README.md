# REKNIT

Check whether a Python dependency upgrade breaks your code and find version changes that fit your project.

[Open REKNIT](https://reknit.amplify.app/) · [Open the workspace](https://reknit.amplify.app/workspace)

## Quick start

Install with Node.js 20 or later.

```sh
npm i reknit
```

From your Python project folder, open its dependency inventory in the browser.

```sh
npx reknit
```

Use `npx reknit --print` to print the link instead. Keep it private because the URL fragment contains package names and version constraints.

## Choose a check

| Goal | Command |
| --- | --- |
| Check whether uv, Docker, and web dashboard config are ready | `npx reknit check` |
| Open a saved REKNIT JSON report in the browser | `npx reknit open report.json` |
| Review a dependency PR change and open in the browser | `npx reknit review-change --base HEAD~1 --head HEAD --open` |
| Index or query Python code intelligence (`reknit` v1.3.1) | `npx reknit index`, `npx reknit retrieve QUERY`, `npx reknit impact TARGET` |
| Inspect Python calls against an installed environment | `npx reknit scan . --venv .venv --open` |
| Compare two environments | `npx reknit scan . --venv .venv-old --compare-venv .venv-new --open` |
| Search for a one- or two-package repair | `npx reknit discover . --venv .venv --max-changes 2 --open` |
| Run the same operation before and after an upgrade | `npx reknit replay app.py --before before.txt --after after.txt --open` |

The npm package bundles the Python `reknit` v1.3.1 wheel (including `snippetcompat`). Install [uv](https://docs.astral.sh/uv/) for Python analysis and replay commands; `npx reknit` (inventory) and `npx reknit open <report.json>` work in Node.js without Python. Set `REKNIT_WEB_URL` or pass `--web-url` to open reports in a self-hosted dashboard (reports travel in the URL `#report=` fragment and are redacted before encoding). Add `--format json` to CLI commands for scripts and coding agents.

## Example — catch an upgrade that installs but crashes

Click 8.1.8 accepts the following call. Click 8.2.0 raises a `TypeError` on line 2. To reproduce it, save this as `app.py`.

```python
from click.testing import CliRunner
CliRunner(mix_stderr=False)
```

Create `before.txt` containing `click==8.1.8` and `after.txt` containing `click==8.2.0`. Start Docker with Linux containers and run the comparison.

```sh
npx reknit replay app.py --before before.txt --after after.txt
```

Replay reports the version change, exception and traceback. Exit code **0** means both runs passed, **1** means a new runtime exception, and **2** means the result is inconclusive or the inputs are invalid.

## Scope and safety

- **Inventory** reads root-level PEP 621 dependencies in `pyproject.toml`, plus `requirements.txt`, `requirements-dev.txt` and `constraints.txt`. It skips includes, direct URLs and unsupported declarations. It never runs project code.
- **Scan** checks supported calls and imports. Review coverage and unknown results before accepting a change.
- **Replay** runs a trusted standalone script or pytest file. Pin every dependency with `name==version`, including pytest when needed. Installation uses the network. The operation runs offline with read-only inputs. It covers only the behavior the example exercises.

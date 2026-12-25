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
| Check whether uv and Docker are available | `npx reknit check` |
| Inspect Python calls against an installed environment | `npx reknit scan . --venv .venv` |
| Compare two environments | `npx reknit scan . --venv .venv-old --compare-venv .venv-new` |
| Search for a one- or two-package repair | `npx reknit discover . --venv .venv --max-changes 2` |
| Run the same operation before and after an upgrade | `npx reknit replay app.py --before before.txt --after after.txt` |

The npm package bundles the Python analysis code. Install [uv](https://docs.astral.sh/uv/) for scan, discover and replay. The first run may download Python and dependencies. Add `--format json` to these commands for scripts and coding agents.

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

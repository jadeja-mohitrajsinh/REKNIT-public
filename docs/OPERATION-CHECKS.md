# Reproduce a version repair

Use Python 3.12, Git and Docker with Linux containers. From the source root install the CLI in a disposable virtual environment with `python -m pip install .`. The Docker engine needs network access for wheel builds. Checkout operations run offline in a read-only container with a writable temporary copy. Run only checks you trust.

## Forward repair on an actual PR

Run `python tools/verify_forward.py` to download the ten immutable snapshots and reproduce the five selected PR checks on Linux containers. Pass a PR number such as `python tools/verify_forward.py 3` to replay one case. The two parallel workers use live PyPI metadata. The repository names, revision pairs and operations are benchmark inputs. The engine discovers the repair packages and versions. The SIMOC operation uses an explicit database profile. Inspect the excluded requirements in the JSON before interpreting that result.

For a local repository with base and head fetched, run

```sh
reknit review --repo . --base BASE_SHA --head HEAD_SHA --forward --check "python -m pytest -q" --patch repair.patch --json-out review.json
```

Use a merge base as BASE_SHA. The requirements path expects one exact upgrade in root requirements.txt, unchanged Python sources, no additional locks or constraints, and Python 3.11 by default. Use --graphics for checks requiring Linux OpenGL and GLib. A checked-in pyproject.toml takes precedence in the CLI. The dashboard has a separate forward repair option for requirements.txt. Pinned pytest runs the project suite. Otherwise the hosted check imports the first common root main.py, app.py or server.py. An import is a startup check only.

The forward search maps traceback modules to installed wheel records, protects the upgraded package and tries newer stable non-yanked wheels for other pinned callers. Candidate resolution must preserve all other installed versions and the interpreter. The check must pass on the base, fail on the PR and pass again with the edited manifest. The result is bounded by the trial budget and available wheels. REKNIT does not rewrite your checkout.

## Earlier controlled downgrade operations

Run `python tools/verify_families.py` from the repository root. It downloads exact commits, uses focused dependency profiles on Python 3.11, writes individual logs to release/ and regenerates public/family-results.json. Run `python tools/verify_families.py encode/starlette` for one case. Release order comes from live PyPI, so new releases can change the result. The recorded JSON preserves the original candidates and installed pins.

## Your own controlled upgrade

Create a trusted check file in your checkout that exercises the operation and asserts the expected behavior. For example, in a Starlette checkout at 7533b61a34f8b0dcb5fc35c717d458439f0baf18, save the first record's command[2] from public/family-results.json as health_check.py. Then run

```sh
reknit boundary . --requirement "httpx>=0.22" --before 0.27.0 --head 0.28.0 --dependency "anyio==4.6.2.post1" --check health_check.py --nearest
```

The example explicitly opts into older releases with --nearest. Without it, boundary tries only newer versions of the variable dependency. This operation uses the explicit profile only. Include all relevant constraints and repeat --dependency for each supporting dependency. The baseline must pass. The upgrade must fail with a traceable exception. All other installed versions and the interpreter must stay fixed. Stable non-yanked wheels are ordered by distance from the failing release, with newer versions first for ties. The default budget is six candidate attempts. Keep a package fixed with --keep. Exit 0 means the upgrade passed the check, 1 means the upgrade broke and a repair passed, and 2 means inconclusive. No checkout or lockfile is edited.

For actual pull requests use `reknit review --base BASE --head HEAD --check "python -m pytest -q" --forward --keep PACKAGE` in the Git repository. This uses the project's dependency declarations and replay logic. On the public dashboard, CLI help and pytest expose nearby downgrades as an opt-in. Forward search is the default. Inspect any proposed downgrade for security, support and product implications before merging.

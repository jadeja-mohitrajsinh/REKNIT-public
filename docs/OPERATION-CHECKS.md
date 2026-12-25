# Reproduce a version repair

Use Python 3.12, Git and Docker with Linux containers. From the source root install the CLI in a disposable virtual environment with `python -m pip install .`. The Docker engine needs network access for wheel builds. Checkout operations run offline in a read-only container with a writable temporary copy. Run only checks you trust.

## Five upstream operations

Run `python tools/verify_families.py` from the repository root. It downloads exact commits, uses focused dependency profiles on Python 3.11, writes individual logs to release/ and regenerates public/family-results.json. Run `python tools/verify_families.py encode/starlette` for one case. Release order comes from live PyPI, so new releases can change the result. The recorded JSON preserves the original candidates and installed pins.

## Your own controlled upgrade

Create a trusted check file in your checkout that exercises the operation and asserts the expected behavior. For example, in a Starlette checkout at 7533b61a34f8b0dcb5fc35c717d458439f0baf18, save the first record's command[2] from public/family-results.json as health_check.py. Then run

```sh
reknit boundary . --requirement "httpx>=0.22" --before 0.27.0 --head 0.28.0 --dependency "anyio==4.6.2.post1" --check health_check.py
```

This operation uses the explicit profile only. Include all relevant constraints and repeat --dependency for each supporting dependency. The baseline must pass. The upgrade must fail with a traceable exception. All other installed versions and the interpreter must stay fixed. Stable non-yanked wheels are ordered by distance from the failing release, with newer versions first for ties. The default budget is six candidate attempts. Keep a package fixed with --keep. Exit 0 means the upgrade passed the check, 1 means the upgrade broke and a repair passed, and 2 means inconclusive. No checkout or lockfile is edited.

For actual pull requests use `reknit review --base BASE --head HEAD --check "python -m pytest -q" --nearest --keep PACKAGE` in the Git repository. This uses the project's dependency declarations and replay logic. On the public dashboard, CLI help and pytest expose nearby downgrades as an opt-in. The default forward search preserves its previous behavior. Inspect any proposed downgrade for security, support and product implications before merging.

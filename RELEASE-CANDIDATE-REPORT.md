# REKNIT v1.3.1 Release Candidate Report

Status: **hosted CI-verified release candidate; public publication pending**

## Scope

This milestone hardens packaging, public imports, CLI distribution, JSON schema
resources, clean installation, and CI. It does not add detection heuristics or
change the historical benchmark inputs/results.

## Architecture decisions

- `reknit` is the canonical Python import namespace and console command.
- The historical `snippetcompat` namespace and console command remain in the
  distribution for compatibility with the original analyzer and evidence.
- The optional dashboard consumes JSON evidence; it is not a local-library
  dependency.
- Docker remains explicit and isolated. No host fallback was added.

## Validation record

This report records the checks executed against the current checkout. Any
criterion not executed on the current machine is marked as pending or
CI-configured, not passed.

| Area | Status | Evidence |
| --- | --- | --- |
| Wheel | PASS | Hosted artifact `reknit-1.3.1-py3-none-any.whl` |
| Source distribution | PASS | Hosted artifact `reknit-1.3.1.tar.gz` |
| Clean wheel install | PASS | Fresh virtual environment; import, CLI, index, retrieve, review, review-change, report |
| Clean sdist install | PASS | Fresh virtual environment; build isolation and the same installed checks |
| Windows validation | PASS | `python -m unittest discover -s tests`: 38 passed; Docker integration included |
| Linux container validation | PASS | Python 3.12 Linux container: 38 passed, 1 Docker-socket skip |
| Linux hosted CI | PASS | Run [51807499750](https://github.com/jadeja-mohitrajsinh/REKNIT/actions/runs/51807499750) |
| Legacy dependency workflow | MIGRATED | `.github/workflows/reknit.yml` now uses the current CLI and trusted-base install |
| Docker backend | PASS | Executed successfully on the Windows Docker host; not run inside the Linux container without a Docker socket |
| JSON schemas | PASS | Four bundled `reknit.*.v1.json` schemas load in release tests |
| Historical benchmark | PRESERVED | `release/v1.3-original-benchmark/case-report.json` remains unchanged |
| Artifact checksums | PASS | Downloaded hosted artifact `17857655292` matched `docs/REKNIT-v1.3.1-SHA256SUMS.txt` |
| Build provenance | DOCUMENTED | `docs/REKNIT-v1.3.1-PROVENANCE.json` records run and artifact IDs |

## Commands executed

```text
python -m build --wheel --sdist --outdir dist       # hosted package job
python tools/check_release_candidate.py dist/reknit-1.3.1-py3-none-any.whl
python tools/check_release_candidate.py dist/reknit-1.3.1.tar.gz
python -m unittest discover -s tests -v
python test_score.py -v                 # from tools/indirect
docker run ... python:3.12-slim         # Linux artifact validation container
```

The isolated artifact checks reported `installed_version: 1.3.1` and passed
all of `help`, `overview`, `index`, `retrieval`, `review`, `review_change`,
and `report` for both distributions.

The Linux container repeated the installed wheel and sdist checks, verified
both SHA-256 values, ran the CLI outside the repository, and completed 38
tests. One Docker integration test was skipped because the disposable
container had no Docker socket. This is local Linux evidence, not a hosted
GitHub Actions result.

The checksums identify the exact artifacts downloaded from successful hosted
CI run `51807499750`. The provenance file is release metadata, not a signed
attestation. Local and hosted package contents matched; local archive hashes
were not used as the release artifact hashes because archive metadata differs
between build environments.

## Known limitations

- The newer runtime orchestrator has not been run through the original locked
  benchmark adapter.
- Automatic repair generation currently covers exact dependency-constraint
  rollback candidates only.
- Detection-performance claims remain exactly those in the v1.3 evidence report.
- Byte-identical hashes across independently built Windows and Linux archives
  are not claimed; the hosted CI artifacts are the frozen distribution files.

## Release recommendation

The Python distribution is suitable as a **hosted-CI-verified internal release
candidate**. The legacy dependency workflow is migrated, all release-candidate
jobs passed, and the hosted artifacts match the frozen checksums. Public
publication still requires separate approval. This release hardening does not
change the v1.3 detection results: the original locked benchmark remains the
source of truth for those claims.

# ![REKNIT](images/wordmark.png) Project structure

![Review flow](images/review-flow.svg)

The [production PR dashboard](https://reknit.amplify.app/) polls the review API for live job stages. The diagram above illustrates the architecture.

The [PRD](../REKNIT-PRD.md) describes the Python repair planner. This note maps it to the current code and records the GitHub repository scan fix. See [compatibility coverage](COMPATIBILITY-COVERAGE.md) for supported and proposed cases.

| Path | Responsibility |
| --- | --- |
| [web/pull-review.jsx](../web/pull-review.jsx) | Public PR submission, progress graph, source links, version comparison and downloads. |
| [cloud/broker.py](../cloud/broker.py) | Resolve both GitHub commit IDs, enforce public quotas and start the CodeBuild job. |
| [cloud/worker.py](../cloud/worker.py) | Validate both archives, choose a bounded command and store the report in S3. |
| [REKNIT Python reviewer](../snippetcompat/pr.py) and [pr_env.py](../snippetcompat/pr_env.py) | Replay the two environments, locate failures and retest candidate changes. |
| [web/](../web/) | React/Vite screens for public case reports and the signed-in repository workspace. |
| [REKNIT Python core](../snippetcompat/) | Python case analyzer, `uv` repair CLI, Lambda routes, and indexed evidence. |
| [Standalone Python package](../src/reknit/) | Public package foundation and the Phase 2 Python AST/SQLite index service. |
| [packages/reknit/](../packages/reknit/) | npm CLI that reads local Python declarations and opens them in the workspace. |
| [template.yaml](../template.yaml) and [amplify.jsonc](../amplify.jsonc) | SAM defines API Gateway, Lambda, and DynamoDB. Amplify builds the frontend and serves deep links. |
| [tools/](../tools/) and [evidence/](../evidence/) | Evidence generation, regression checks, and recorded results. |
| [REKNIT documentation index](REKNIT-DOCS-INDEX.md) | Precedence and navigation for current implementation documents and the target standalone Python product. |
| [REKNIT Python system specification](REKNIT-PYTHON-SYSTEM-SPEC.md) | Authoritative target behavior, requirements, contracts, safety model, and acceptance boundaries for the installable Python tool and library. |

## Repository scan fix

The workspace previously checked only root Python manifests, so JavaScript repos returned zero declarations even when they had a `package.json`. [GitHub manifest discovery](../web/workspace.jsx) now scans the tree at the selected default-branch commit. It reads up to 24 matching manifests and [labels npm and Python declarations](../web/repository-manifests.js) with their source paths.

Verified against the default-branch manifests for `Rexillar/rexillar_hq` (42 npm declarations) and `Rexillar/sentinel` (17). The [workspace browser check](../tools/check_workspace.py) covers root npm and nested Python manifests with a GitHub fixture.

## Product boundaries

- [Local scan](LOCAL-SCAN.md) uses [scan.py](../snippetcompat/scan.py) for project files and [installed_api.py](../snippetcompat/installed_api.py) for installed Python definitions. It works independently of the hosted incident catalog.

- Repository scans show declared dependencies. The curated Python planner supplies call evidence, resolver results, and runtime status independently.
- Public case reports are account-free. GitHub sign-in is for the repository workspace, and private manifest data stays out of the public report store.
- REKNIT ships a Python repair CLI and an npm workspace launcher. Run `reknit doctor` or `reknit repair` from the target Python environment. Use the `npx` command in the [README](../README.md) for the npm launcher.

# REKNIT

[Live dashboard](https://reknit.amplify.app/) · [Walkthrough](https://reknit.amplify.app/walkthrough.mp4) · [Five application checks](https://reknit.amplify.app/repairs.html) · [Report](public/project-report.md)

A Python maintainer reviewing a dependency PR needs to know which call failed, what changed and whether a smaller patch restores the operation. REKNIT compares the merge base with the PR head, traces the exception, searches a bounded set of candidates and reruns the same operation. Each verdict applies only to the named check.

![REKNIT MAP](docs/images/impact.png)

## Keep the requested upgrade

[See five public PR repairs](https://reknit.amplify.app/forward.html) | [Download the evidence](https://reknit.amplify.app/forward-results.json) | [Run the checks](docs/OPERATION-CHECKS.md)

On video-image-extractor #3, upgrading NumPy to 2.0.0 broke the OpenCV import at main.py line 3. REKNIT identified the installed package behind cv2. OpenCV 4.10.0.82 still failed. Version 4.10.0.84 preserved NumPy 2.0.0 and passed a local JPEG extraction and decode check.

Run `python tools/verify_forward.py` with Docker and Git to reproduce the five selected public PRs. The repository checks are supplied. Search chooses the candidate versions. Each patch must pass the same operation without downgrading a package. SIMOC uses a focused database dependency profile. Hosted requirements reviews use pytest or a narrower module startup check.

## Try without an account

Open [exchange-changelog #104](https://reknit.amplify.app/?example=104). Follow the traceback from the CLI into Typer, switch from PR head to verified repair and inspect the patch. Open MAP, search for typer and follow a caller. Static connections suggest tests. They do not establish that a test passed.

To run a fresh public review select CLI help and load the example PR. Keep Click protected and choose Run on AWS. Check only repositories you trust. The review runs third-party code in temporary offline containers. It uses limited AWS compute and produces a short-lived report. Try a saved example if the queue is busy.

## Run locally

Use Node 24, Python 3.12 and Docker with Linux containers. From the repository root, in a new Python virtual environment, run

```sh
python -m pip install .
python -m unittest discover -s tests -v
python tools/indirect/test_score.py -v
python tools/check_boundary.py
python tools/check_pr.py
npm ci
npm run build
npm run preview
```

Open the printed URL and append `/?example=104`. Saved examples, the impact graph and the recorded upgrade experiments work without credentials. Live AWS jobs and GitHub sign-in require a separately provisioned backend, an allowed origin and deployment-specific settings. The public site provides the hosted integration. Never embed a client secret in the frontend.

For an independent Docker replay run `python tools/verify_families.py`. See [operation inputs and interpretation](docs/OPERATION-CHECKS.md). This downloads five public commits and builds temporary environments. Results depend on wheel availability. Protected dependencies stay fixed. Older versions may carry security or maintenance risks.

## Architecture

- [REKNIT v1.3.1 Python package](src/reknit) and [tests](tests) provide standalone indexing, retrieval, dependency review, runtime orchestration and release-candidate verification.
- [REKNIT compatibility core](snippetcompat) powers PR comparison, traceback location, dependency search and application checks.
- [REKNIT MAP](packages/reknit-map) provides source indexing, MCP and editor tools. Run `npm --prefix packages/reknit-map ci` and `npm --prefix packages/reknit-map test` to compile and test it.
- [Web dashboard](web) runs on AWS Amplify. [API broker and CodeBuild worker](cloud) handle temporary reviews. GitHub source is pinned by commit. The index and test operations run without network access. Dependency resolution uses the network.
- [Amplify workflow evidence](evidence/amplify-skill.md), [release candidate report](RELEASE-CANDIDATE-REPORT.md), [project structure](docs/PROJECT-STRUCTURE.md) and [study protocol](docs/MAINTAINER-PILOT.md).

## License

Released under the [MIT License](LICENSE).

This is a source-only release with its own Git history. Credentials, developer environments, generated npm archives and account-specific infrastructure provisioning are excluded.

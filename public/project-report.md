# REKNIT project report

**25 December 2026** · [Production dashboard](https://reknit.amplify.app/) · [Interactive failure graph](https://reknit.amplify.app/?example=104) · [20 public PRs](https://reknit.amplify.app/benchmark.html)

## Forward repairs on five public dependency PRs

[Browse the failed calls and patches](https://reknit.amplify.app/forward.html) or [download the replay evidence](https://reknit.amplify.app/forward-results.json). The first four comparisons use the root requirements file and pinned upstream merge base and head. The fifth uses the checked-in uv lock. REKNIT found a newer caller version in every case without lowering the PR upgrade. Each named operation passed on the base, failed on the head, then passed after one installed version changed relative to the head.

| PR and caller | Upgrade kept | Automatic repair | What passed |
|---|---|---|---|
| [BetterTwitFix #158](https://github.com/dylanpdx/BetterTwitFix/pull/158) twitfix.py L2 | Werkzeug 3.0.0 | Flask 2.2.3 to 2.2.4 | Flask imported and registered routes in serverless mode. External requests were not tested. |
| [video-image-extractor #3](https://github.com/Lxcasx/video-image-extractor/pull/3) main.py L3 | NumPy 2.0.0 | opencv-python 4.9.0.80 to 4.10.0.84 | Extracted and decoded one generated JPEG. Dimensions and mean intensity matched. Version 4.10.0.82 still failed. |
| [SIMOC #280](https://github.com/overthesun/simoc/pull/280) simoc_server/__init__.py L67 | SQLAlchemy 2.0.0 | Flask-SQLAlchemy 2.5.1 to 3.0.0 | Initialized the MySQL dialect without connecting. A focused profile covered seven declared pins and excluded 15. Full server compatibility remains unknown. |
| [groq-chatbot #139](https://github.com/mmuyakwa/groq-chatbot/pull/139) app.py L22 | HTTPX 0.28.0 | Groq 0.12.0 to 0.13.0 | The app constructed its chat client with an offline placeholder. No API request was made. |
| [exchange-changelog #104](https://github.com/narumiruna/exchange-changelog/pull/104) src/exchange_changelog/cli.py L25 | Click 8.2.1 | Typer 0.15.3 to 0.16.0 | CLI help returned zero. Version 0.15.4 conflicted with Click. Changelog generation was not checked. |

These are selected examples, including the previously known CLI regression. They are not a random sample or an estimate of general success. The Python checks were supplied for each repository. The search was not given the winning package or release. Only the observed operations are verified. No PR was modified. The dashboard runs a separate check based on pinned pytest or root module startup for requirements PRs.

[Open the recorded AWS review](https://reknit.amplify.app/?example=3). The live worker independently reproduced the NumPy import failure, rejected OpenCV 4.10.0.82 and imported main.py with 4.10.0.84. The review phase took 26.44 seconds, excluding worker provisioning and mapping. The local JPEG test exercises additional behavior.

All five patches passed git apply --check against the corresponding PR heads. The recorded local runs took 75.16 to 181.38 seconds, with a median of 133.88 seconds. These are machine timings with concurrent Docker work and cache reuse, not developer time saved.

The SIMOC upgrade added typing-extensions transitively. An initial check rejected the additional package at the upgrade stage. Replay now records new dependencies introduced by the PR while keeping the repair itself restricted to one installed version change. The excluded pins and recorded inputs are included in the JSON.

## Earlier controlled downgrade experiments

[Inspect the five recorded runs](https://reknit.amplify.app/repairs.html) or [download commands, pins and outputs](https://reknit.amplify.app/family-results.json).

These are five selected upstream checkouts with controlled upgrades, not five historical PRs or a population success rate. The application source stayed fixed. A focused dependency profile and an operation were supplied for each checkout. REKNIT resolved wheels, held the other installed versions fixed, located the exception and searched stable non-yanked wheels in both directions. Each row passed initially, failed on the upgrade, failed on the next newer release and passed on the nearest older wheel. No winning version was supplied. These are one-package downgrades within the tested profiles. They do not preserve the requested upgrade.

| Checkout and caller | Baseline | Failing upgrade | Newer failed | Verified pin | Operation | Seconds |
|---|---|---|---|---|---|---|
| Starlette testclient.py L456 | HTTPX 0.27.0 | 0.28.0 | 0.28.1 | 0.27.2 | GET /health and JSON | 34.80 |
| Flask app.py L30 | Werkzeug 2.3.6 | 3.0.0 | 3.0.1 | 2.3.8 | GET /health and JSON | 39.78 |
| requests-toolbelt _compat.py L50 | urllib3 1.26.16 | 2.0.2 | 2.0.3 | 1.26.20 | Encode multipart field | 34.45 |
| Flask-SQLAlchemy __init__.py L112 | SQLAlchemy 1.4.46 | 2.0.0 | 2.0.1 | 1.4.54 | SQLite query returns 42 | 49.17 |
| Typer rich_utils.py L373 | Click 8.1.7 | 8.2.0 | 8.2.1 | 8.1.8 | CLI help and invocation | 58.20 |

Local elapsed times include Docker environment preparation, checks and cleanup, excluding archive retrieval. Two cases ran concurrently with caching available. The median was 39.78 seconds. These timings measure machine work only. The checks exercise specific behavior and do not establish full project compatibility or security. The earlier Starlette and Flask supplied repairs below are separate experiments.

On the dashboard, select CLI help or pytest and opt into nearby downgrades to search older versions on eligible PRs. An explicit protected package stays fixed. PR review uses the checked-in project constraints and enforces one installed package change per version step. The local boundary command uses user-supplied operation requirements and has a separate search budget.

## Explore the impact of a change

[Open the exchange-changelog map](https://reknit.amplify.app/?example=104#impact) or select Repository, analyze a public URL and choose Map repository. The same static index runs on public PR heads. Select an import such as typer to see linked files, follow a caller, filter by definition and open the precise source line. Potential tests come from reverse links, including indirect consumers. A missing edge does not rule out a runtime dependency.

The AWS worker reads a pinned checkout offline. The map accepts Python and JS/TS without installing the project. The web view retains at most 500 files, 1,800 links and 1,200 definitions and may trim further for size. It reports indexing warnings and partial results. Four older saved examples have companion maps generated separately from their exact head commits. Private checkouts are excluded from hosted mapping.

### Live AWS acceptance results

Both CLI help runs returned exit codes 0 at the base, 1 at the PR head and 0 with the selected one-package repair. Timings cover the review phase only. They exclude queueing, worker provisioning and indexing.

| Public PR | Failure | Verified for CLI help | Review time | Indexed files / links |
|---|---|---|---|---|
| [exchange-changelog #104](https://github.com/narumiruna/exchange-changelog/pull/104) | cli.py L25, missing ctx | Typer 0.15.3 to 0.16.0 with Click 8.2.1 protected | 25.35 s | 12 / 119 |
| [uvg #25](https://github.com/Noai-oss/uvg/pull/25) | __main__.py L6, missing click | Added Click 8.4.1 with Typer protected | 9.15 s | 21 / 174 |

[Download AWS run summaries](https://reknit.amplify.app/live-impact-results.json). In a separate signed-out mobile session the map-only action indexed [Express](https://github.com/expressjs/express/tree/43fca52d28a422c8be48fd489cbd4f2d6152bab6) with 137 files, 156 definitions, 867 links and 3,028 indexing warnings. The warnings limit coverage. This run exercised navigation and JSON export without executing application tests.

## Two additional application checks

These local Docker checks use pinned upstream source and controlled dependency upgrades. Each creates an application, requests /health and asserts HTTP 200 and matching JSON. These are targeted checks written for this evaluation. Neither counts as a newly discovered repair or an additional PR in the 20-PR benchmark.

| Source | Before | Upgrade | Repair and replay |
|---|---|---|---|
| [Starlette testclient.py L456](https://github.com/encode/starlette/blob/7533b61a34f8b0dcb5fc35c717d458439f0baf18/starlette/testclient.py#L456) | HTTPX 0.27.2 passed | 0.28.0 rejected app | [Upstream #2526](https://github.com/encode/starlette/pull/2526) removed the keyword. 0.28.0 passed. |
| [Flask app.py L30](https://github.com/pallets/flask/blob/a1c478bc93d3dc018a6e7a1ba3cf5409553c9df3/src/flask/app.py#L30) | Werkzeug 2.3.8 passed | 3.0.0 could not import url_quote | Rolling back to 2.3.8 passed. No forward fix verified. |

[Download exact inputs, checks and results](https://reknit.amplify.app/application-replays.json). Run python tools/check_public_apps.py with Docker for a fresh replay.

## Application verification

Automatic API repair now withholds a verified patch unless project pytest passes at the merge base, reproduces the relevant failure at the head and passes after the edit with matching test identities and edited-site coverage. Unsupported environments or unrelated passing tests leave a proposal. CLI checks exercise the actual project entry point and cover only the selected command.

| Local Docker replay | Outcome |
|---|---|
| exchange-changelog #104 | CLI help failed at cli.py line 25. Typer 0.16.0 restored help with Click 8.2.1 held. |
| uvg #25 | Import failed at __main__.py line 6. Adding Click 8.4.1 restored CLI help. |
| IoT data integrity #2 | 56 passed on both revisions. No patch. |
| daily-summary #51 | 7 passed on both revisions. No patch. |
| Dionysus #630 | Proposal only. The isolated Pillow probe passed after editing. The project build failed on the coveralls dependency on docopt. |

[Download the five pinned review results](https://reknit.amplify.app/application-audit.json). Passing controls cover these test suites only. In separate synthetic controls a Pillow regression was verified by an actual failing test, while an unrelated passing test earned no verified patch.

## Release status

Paste a public GitHub PR URL. Automatic API repair checks one changed exact pin and looks for removed enum aliases or unused fixture parameters. It compares installed APIs at the common ancestor and head, then retests candidate edits with the upgrade held fixed. Choose CLI help or pytest for broader checks and optional package protection.

In the [saved AWS review of Dionysus #630](https://reknit.amplify.app/?example=630), the original Pillow reference passed at the base and failed at the head. Replacing `Image.ANTIALIAS` with `Image.Resampling.LANCZOS` at `create_chart_UI.py:92` restored enum identity and value. The full application and its dependency resolution remain unverified.

The [Docker rerun](https://reknit.amplify.app/api-merge-base.json) of the original 20 API holdouts recorded 5 passing dependency probes, up from 3. Three target SHAs differed from the merge base. RRMUSIC #3 and XproMusic #5 share both commits and the same patch. Counting unique pairs gives 4 of 19. All successes involved Pillow. Five environments failed to build, three comparisons lacked a single exact upgrade and seven lacked usable sites or supported edits. No healthy control group was included, so the false alarm rate is unknown. This cohort is separate from the CLI and pytest benchmark below.

## Five AWS follow-ups

[Inspect the reruns](https://reknit.amplify.app/benchmark.html#followups) · [Download the commands, logs and patches](https://reknit.amplify.app/followups.json)

All five PR heads match the original benchmark. Two comparisons use a different base and one uses a narrower check. These follow-ups leave the frozen local results intact. Times are reviewer seconds including environment preparation, excluding the AWS queue and worker provisioning.

| Public PR | Check on base and head | Reviewer time |
|---|---|---:|
| [IoT #2](https://github.com/jayluxferro/iot-data-integrity-protocol/pull/2) | 56 pytest passes each at merge base ee1314b and head. The later target 6ea2c3a still lacks p2p_icn_protocol. | 8.08 s |
| [ics2dav #10](https://github.com/argovaerts/ics2dav/pull/10) | The download helper saved identical fixture bytes via loopback HTTP. The base required a temporary resolution. CLI help, remote calendar upload and credentials remain unverified. | 10.47 s |
| [Checkpointer #2](https://github.com/Reddan/checkpointer/pull/2) | 21 pytest passes each at merge base f8f14b7 and head. Native ARM64 selected CPU wheels from the lock. | 46.01 s |
| [Carlog #431](https://github.com/dgrant/carlog/pull/431) | 78 pytest passes each with Chromium installed. Previously 65 passed and 13 browser tests errored on each commit. | 137.97 s |
| [Bitwarden client #27](https://github.com/KalleDK/py-bitwarden-rest-client/pull/27) | CLI help passed twice with the declared cli extra. Typer changed from 0.21.1 to 0.24.2. | 9.95 s |

## Three public source repairs

[Inspect the source and download the diffs](https://reknit.amplify.app/benchmark.html#repairs). These are manually designed, offline Docker experiments outside the 20. The base passed, the PR failed and the edited PR passed in each case. The head environment stayed unchanged. Minimality refers to subsets of the tested edits. The dashboard reviewer did not discover these edits automatically.

| PR | Failure and smallest passing edit | What passed |
|---|---|---|
| [crate-operator #752](https://github.com/crate/crate-operator/pull/752) | tests/conftest.py line 168 requested the removed event_loop fixture. Delete the unused parameter. The head manifest pins pytest-asyncio 1.1.0 despite the title saying 1.0.0. | Extracted cleanup fixture setup and teardown with pytest 8.4.1 |
| [casper_QR #37](https://github.com/Pfed-prog/casper_QR/pull/37) | Pillow 10 removed Image.ANTIALIAS. Replace it with Image.Resampling.LANCZOS at application.py lines 47 and 63. Each single edit failed. | The original function and logo produced a 400 × 400 RGB image. Decoding was outside the check. |
| [PorscheClassifierLambda #15](https://github.com/Flippchen/PorscheClassifierLambda/pull/15) | The same Pillow removal broke utilities/prepare_images.py line 73. One replacement passed. | Extracted resize helper preserved dimensions, center color and transparent padding. Model inference and the complete environment remain untested. |

Four exploratory full-suite checks also ran. egauge-async #30 passed 148 with 34 skips on each side. pm #21 failed two tests on both sides. requirements-cli #23 failed four on both sides. logsmith #564 could not provision its exact Python interpreter. None qualified as a newly demonstrated regression.

## A repair verified on AWS

[Watch the 65-second captioned walkthrough](https://reknit.amplify.app/walkthrough.mp4). It demonstrates the saved AWS run. Run on AWS starts a new review.

[exchange-changelog #104](https://github.com/narumiruna/exchange-changelog/pull/104) broke CLI help. The [caller at line 25](https://github.com/narumiruna/exchange-changelog/blob/a04d2792cc1504e02d724bc1e092db99ce98eb22/src/exchange_changelog/cli.py#L25) entered Typer. Its help renderer called Click without the required context argument.

| CLI help | Click | Typer | Result |
|---|---|---|---|
| Base | 8.1.8 | 0.15.4 | Passed |
| Head | 8.2.1 | 0.15.3 | TypeError |
| First candidate | 8.2.1 | 0.15.4 | Rejected by resolver |
| Verified candidate | 8.2.1 | 0.16.0 | Passed |

One lock record changed. The local reviewer, [GitHub Actions](https://github.com/jadeja-mohitrajsinh/reknit-exchange-changelog/actions/runs/51547028687) and CodeBuild returned the same patch. The recorded walkthrough used an earlier 26.37-second reviewer run. The latest saved review took 28.1 seconds within a 73.24-second CodeBuild job. Neither duration measures maintainer time saved. Only CLI help was tested. No changelog was generated.

## Two additional regressions verified locally and on AWS

Typer 0.25.1 installed Click transitively. With Typer 0.26.1 the two environments lost Click. Both projects still executed `import click`, so CLI help failed with `ModuleNotFoundError`. REKNIT used the missing import and installed package delta to promote the previous Click version to a direct requirement, regenerated the lock in a temporary copy and repeated the same command.

| Saved AWS review | Failing source | Smallest verified change | Base → PR → patch | AWS reviewer time |
|---|---|---|---|---:|
| [uvg #25](https://reknit.amplify.app/?example=25) | [src/uvg/__main__.py line 6](https://github.com/Noai-oss/uvg/blob/00f0b042a5e854ac197e0ff28bfd93544a4dc9fb/src/uvg/__main__.py#L6) | Add click==8.4.1 | 0 → 1 → 0 | 10.70 s |
| [EvidenceForge #271](https://reknit.amplify.app/?example=271) | [src/evidenceforge/cli/commands.py line 35](https://github.com/Cisco-Talos/EvidenceForge/blob/610b83f36b102eb042da2779ce21cb21632d0085/src/evidenceforge/cli/commands.py#L35) | Add click==8.3.1 | 0 → 1 → 0 | 23.85 s |

The package count is minimal for these checks. Zero changes failed and one addition passed. Both kept Typer at 0.26.1. Local and AWS patch bytes matched, and Git accepted both diffs against the original head files in a dry run. The timings exclude CodeBuild provisioning and installation. These are two selected examples of the same mechanism, outside the benchmark. CLI help does not cover application behavior.

A repeat uvg review on the final worker produced the same patch. CodeBuild recorded 91 seconds queued, 6 provisioning, 11 installing and 13 building. The review itself took 10.06 seconds within that build. A single run cannot predict the next visitor's wait.

## Paired benchmark on 20 public PRs

The local Docker benchmark ran the same 20 pinned pairs three times, starting from reviewer 7e9f1c9. The second worker e69504b honors project Python versions and includes declared pytest groups and extras. Each batch used four workers with shared caches. The [downloadable evidence](https://reknit.amplify.app/pr20.json) preserves the results.

| Recorded outcome | Baseline | Updated | Latest |
|---|---:|---:| ---: |
| Command passed on both revisions | 4 | 9 | 13 |
| Failing head with passing repair | 1 | 1 | 1 |
| Failing head without verified repair | 0 | 1 | 1 |
| Inconclusive baseline | 4 | 2 | 4 |
| Setup failure | 9 | 5 | 0 |
| Timeout | 2 | 2 | 1 |
| Total elapsed including environment builds | 452.78 s | 538.48 s | 626.78 s |

The latest run eliminated all five setup failures. One check hit its timeout. Three projects used offline builds of hash-checked archives. Secure Delivery passed one test on each commit locally and on AWS. Leaguepedia passed CLI help. Carlog reported 65 passes and 13 errors on each side. Two stale locks needed temporary resolution. The Pydantic upgrade passed four tests per side, while ics2dav failed with an unset URL on both sides.

Two profiles changed. MiMo launched a server instead of returning help. A loopback request to /openapi.json returned HTTP 200 on both revisions. Checkpointer used the same lock and pytest command on Linux ARM64 to avoid downloading CUDA packages. It exceeded the 80-second check budget under concurrent load. The separate retry with a 180-second check budget passed 21 tests on each revision. It took 665.0 seconds including both environment builds. The table retains the concurrent timeout. That result does not establish that the production AMD64 worker can finish Checkpointer within its time budget.

One pair had no installed version change. The only verified repair inside the frozen 20 was the known exchange-changelog control. These results measure replay coverage. They cannot estimate accuracy, maintainer time saved or general repair success.

### Why the comparison commit matters

For [hermes-plugin-native-extract #1](https://github.com/StreamOfRon/hermes-plugin-native-extract/pull/1), the target branch passed 41 tests while the PR head failed four. A follow-up at the original parent showed the same four failures as the head. AWS confirmed that the comparison was inconclusive. The live reviewer now uses GitHub's merge base to avoid attributing target-branch drift to a PR. The table retains the original head failure.

The current release passed 13 broker, 10 PR reviewer and 24 scanner tests. Desktop and mobile browser checks covered graph selection, the saved report, result filtering and opening a live report in a new session. The following sections document the earlier repository scanner and saved AWS cases. These are separate from the 20-PR review benchmark.

## Decision the product supports

A dependency can install successfully and still reject a keyword or import at runtime. REKNIT helps a Python maintainer decide whether to accept a proposed version change. It links each supported failure to a specific commit, compares candidate environments and distinguishes a test-backed fix from an untested suggestion.

## What was built

- A React and Vite dashboard on Amplify Hosting. Paste a public GitHub repository or full commit URL without signing in. Use the GitHub App for private repositories. Inter is hosted with the app and Lucide icons supplement text labels.
- A GitHub App repository picker, nested manifest inventory and commit-pinned source links. A local npm command can also open an inventory. npm manifests are inventory only.
- A shared Python analysis core for the CLI, local review server and cloud worker. It checks supported imports, calls and some indirect forwarding paths. Unresolved calls remain unknown.
- A bounded version search with uv and wheel-only dependencies. It checks constraints and ranks successful candidates by number of package changes, release distance and downgrades. Users can protect a package.
- An opt-in unittest runner and a downloadable JSON review containing the revision, coverage, findings, trials and test outcomes. Treat the file as private because it can contain source lines.

## How a live run works

1. The browser reads the GitHub tree and manifests at a specific commit. Choose a folder, then pick static analysis, focused dependency imports or a trusted unittest suite.
2. API Gateway sends the request to Lambda. Anonymous requests fetch the public commit archive directly from GitHub without credentials. Signed-in requests check access and default-branch HEAD. Lambda stages the archive in private S3 storage and starts CodeBuild. The GitHub credential does not enter the build.
3. The worker resolves a baseline on Python 3.12, scans the code and evaluates repairs on temporary copies. Tests run in non-root Docker containers with networking disabled. Wheel downloads require network access.
4. The browser polls the API about every 4.5 seconds. Worker stages and partial results drive the display. Elapsed time is measured in the browser. No repository or lockfile is modified.
5. A verified repair requires a reproduced failure and a passing rerun alongside dependency and code checks. A focused import probe runs dependency imports without loading the repository. It can verify an import while other identical unknowns remain visible. It does not verify application behavior.

## Validation evidence

### Speaches startup and independent checks

The local **Try Speaches #678** view opens a saved Docker run. On [the pinned checkout](https://github.com/speaches-ai/speaches/blob/24f209c90218187747a9205f0b84bc06b42ce775/src/speaches/ui/tabs/audio_chat.py#L274), UI startup with Gradio 6.34.0 rejected the type keyword. Removing only line 274 restored HTTP 200 from /health. Both sides used onnx-asr 0.7.0 from the checkout lockfile because the initial resolution with 0.13.0 failed earlier. The paired run took 17.47 seconds excluding the image build. The API-key helper, inference and chat were not tested. The AWS rerun path still needs live verification.

After freezing the scanner, two independent source checks reproduced public regressions in offline containers. Flask-Login 0.5.0 failed at utils.py line 13 with Werkzeug 2.1.0 and the import passed with 2.0.3. REKNIT also flagged the use at line 63. It missed Jinja2 2.11.3 failing with MarkupSafe 2.1.0. The rendering probe passed with 2.0.1. Neither passing pair raised a finding. The versions were selected manually. These probes cover individual operations, not complete upstream suites.

The [standalone locked-HTTPX example](/locked-httpx-example.zip) held HTTPX 0.28.0 fixed. All four environments passed pip check. The baseline passed 0/2, each single change passed 1/2, and upgrading both clients passed 2/2.

### Earlier AWS reviews

Two independent public repositories were checked from fresh browser sessions against production, without mock requests or sign-in.

- [MarkUs client, line 1](https://github.com/MarkUsProject/markus-autotesting/blob/72de98bd5b2c7a8e2dd2178fe695be6e8d68a07f/client/autotest_client/__init__.py#L1) imports Flask 2.2.2. At line 30 of `flask/app.py`, Flask imports `url_quote` from `werkzeug.urls`. The resolved Werkzeug 3.1.9 lacked that export. The scan checked 34 of 87 dependency calls across five files. Across 12 trials, three plans passed the focused import probe. Only one changed a single package. Werkzeug 2.3.8 restored the import and passed the dependency check with 15 other versions unchanged.
- **Original AWS verdict** — Search incomplete. The comparison left 23 checks inconclusive. This count refers to the affected comparison, while the initial scan had 53 unknown calls.
- **Local replay** — The same 23 checks had identical unknown evidence in both environments. The revised logic selected Werkzeug 2.3.8 for this import alone. The UI showed the warning at 1366 and 390 pixels. No MarkUs repository tests ran. The full application remains unverified.
- [Flask](https://github.com/pallets/flask/tree/49943b5a94413a530761350f04e896f76e8d620e) returned insufficient evidence. The scanner inspected 83 Python files and checked 103 of 345 dependency calls. It left 225 unknown and 17 outside scope.

The private regression project had two failures across five checked dependency calls. An Anthropic client passed proxies to HTTPX 0.28.0 and Starlette TestClient passed app. The baseline passed zero of two tests.

| AWS run | Result | Test evidence |
| --- | --- | --- |
| Unrestricted | HTTPX 0.28.0 to 0.27.2 | 2 of 2 passed |
| HTTPX held at 0.28.0 | Anthropic 0.39.0 to 0.40.0 and Starlette 0.36.3 to 0.37.2 | Six single changes failed. Both tests passed together. |

The two private runs used commit `abfc3ac1c717`. The operator used an authenticated archive download and real AWS jobs. Private browser checks substituted OAuth and submission. Personal OAuth authorization remains a separate manual check. The public runs used the live browser path. These results do not measure accuracy across arbitrary projects.

The local build passed along with 20 discovery tests and ten broker tests. These checks cover software behavior and are separate from repository test outcomes.

## Boundaries and operations

Supported review roots have requirements.txt or static PEP 621 dependencies. The picker reads up to 24 matching manifests. The worker accepts up to 20 MiB compressed and 100 MiB expanded with 6,000 entries. Search covers up to 12 candidates and two package changes within six minutes. The build timeout is 12 minutes. The best result is bounded by those limits.

CodeBuild runs incur charges. Only run trusted tests. Keep the tab open. The review handle expires after one hour and temporary objects have a one-day lifecycle. The worker removes the source archive on completion. Existing shared incident reports remain read-only.

The production dashboard runs at https://reknit.amplify.app on AWS Amplify Hosting. The release script uploads only the frontend and its build inputs. The separate CloudFormation stack manages the review API, job storage and worker. See docs/LIVE-REVIEWS.md in the repository for deployment commands and verification steps.

## Next decisions

1. Evaluate additional previously unseen regressions with independent expected outcomes and measure incorrect alarms as well as verified repairs.
2. Verify private OAuth in a fresh session. Check the published npm package against the new production domain before recommending it to teams.
3. Pilot advisory GitHub Checks on pull requests. Measure correct decision time, missed breaks, false alarms and AWS cost per review. No team productivity improvement has been measured yet.
4. Evaluate Bedrock explanations against a deterministic summary. Keep the Python analyzer and test runner responsible for verdicts. Bedrock, Step Functions orchestration and company knowledge retrieval are proposals. See `docs/TEAM-ROLLOUT.md`.

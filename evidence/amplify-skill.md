# AWS Amplify skill evidence

## Forward companion release

The authenticated Gen 3 app list confirmed reknit in us-east-1. Production deployment ur7hkom3lw succeeded after local Vite and desktop/mobile checks. The AWS worker found the NumPy 2.0.0 and OpenCV import failure at main.py line 3 on video-image-extractor PR #3 and repaired it with opencv-python 4.10.0.84. See [the saved run](https://reknit.amplify.app/?example=3) and [five local PR comparisons](https://reknit.amplify.app/forward.html). Startup and JPEG extraction were verified separately.

## Nearby version search and five application replays

The authenticated existing Gen 3 production app reknit was updated with deployment jtbukbqj8a. The local production build and saved example checks passed at 1360 and 390 pixels. Post-deployment browser checks confirmed the five tabs, the signed-out AWS review with --nearest, and a fresh mobile session. The report, evidence JSON and 90-second video matched local bytes. The review phase for exchange-changelog #104 took 28.57 seconds. Typer 0.15.4 and 0.15.2 did not yield a passing repair. Typer 0.16.0 restored CLI help with Click 8.2.1 protected. The patch SHA-256 was 57ab0c58a9ef09a337318f19c5a3750bd8d8791d74c8276adc1f61f9db4b32bd.

## Production verification · 24 December 2026

The Gen 3 workflow was executed again after the earlier session expired. The authenticated app list returned `reknit`. The local Vite production build passed. The hosting script staged only its web inputs and saved evidence, and production deployment [3btat3uz8o](https://us-east-1.console.aws.amazon.com/amplifygen3/apps/reknit/deployments/production/3btat3uz8o) succeeded. The public [dashboard](https://reknit.amplify.app/), [benchmark](https://reknit.amplify.app/benchmark.html), [JSON](https://reknit.amplify.app/pr20.json), [video](https://reknit.amplify.app/walkthrough.mp4) and [report](https://reknit.amplify.app/project-report.md) returned HTTP 200. Desktop and mobile browser checks passed. See [release script](../cloud/publish-hosting.ps1), [graph checks](../cloud/check_graph.py) and [live review test](../cloud/check_pull.py).

## Earlier setup and deployment history

The installed AWS Agent Toolkit metadata on 24 December 2026 reported `{"version": "v3"}`. The SHA-256 of the installed `aws-amplify/SKILL.md` was `14ff3d0279a0b3cd783ef6f13881cd97fbfe05a9ff7fe2bf0679a6974cfff551`. I used the Gen 3 guidance to identify the hosting configuration, check AWS authentication with `aws amplifygen3 app list`, validate the frontend build and include the saved evidence in the scoped hosting upload. The expired session prevented a new release. The signed-out production build previously deployed as `u30j96cb7y` at [REKNIT](https://reknit.amplify.app/). The earlier SnippetCompat preview below has been retired.

The workspace originally contained the PRD and logo. It had no Amplify configuration or Git checkout. I loaded the locally installed official `aws-amplify` skill (version 3) and its deployment, getting-started, routing, environment-variable and Git references. [AWS skill installation and workflow](https://docs.aws.amazon.com/amplify/latest/userguide/deploy-with-ai-agents.html)

| Skill instruction applied | Project evidence |
| --- | --- |
| Default to Gen 3 for a new site | [amplify.jsonc](../amplify.jsonc) configures the Vite build and publish directory |
| Build the site locally before deploying | `npm run build` completed and emitted the static bundle |
| Use SPA fallback for deep links | `spa_fallback` serves `/reports/<id>` through the Vite entry point |
| Supply public variables at build time | `VITE_API_URL` is a public endpoint URL set on the preview environment |
| Verify cloud access first | `aws amplifygen3 app list` returned invalid command choice. `aws sts get-caller-identity` returned NoCredentials. `aws configure list-profiles` returned no profiles |
| Use the preview environment and take the actual URL from the CLI | The signed Amazon AWS CLI 2.44.5 installer supplied the Gen 3 CLI. Brave authorized the profile, and preview deployment 3pjp3wrdil returned the public Visit URL |

The PRD specifies API Gateway, Python Lambda and DynamoDB. The SAM template provisions those resources independently of the Gen 3 frontend and uses the public API URL as the frontend's build-time variable. The skill's Gen 3 Postgres/sign-in backend is unnecessary for this architecture.

Public preview deployment 3pjp3wrdil succeeded. The first API stack rolled back after Lambda rejected a function concurrency reservation in this AWS account. The successful retry used account-level Lambda concurrency and kept API Gateway throttling. [Preview](https://preview-cmgf--snippetcompat.amplify.app/) · [Browser-verified report](https://preview-cmgf--snippetcompat.amplify.app/reports/3574f74478cae7297caeb47dc0248cbd)

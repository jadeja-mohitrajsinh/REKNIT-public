# Maintainer timing study

Status — no participants measured. Recruit five consenting Python developers who have not seen the solutions. Use two comparable, independently confirmed dependency regressions with working base commits. Keep the answer key hidden. Give everyone an identical prebuilt machine, a known test command and a 15-minute cap per task.

Alternate task order and tool order across participants. Use normal Git, uv, traceback and project test tooling for one task and REKNIT plus the same tools for the other. Give both groups the same setup instructions. Count queueing, builds and retries. Record the time from opening the PR until the participant identifies the exact caller, explains the incompatible version and demonstrates the same passing check on the repaired checkout with protected pins unchanged.

Record anonymous participant ID, task, order, method, elapsed seconds, correct diagnosis, protected versions preserved, failing and passing evidence, and unsupported outcomes. Mark a timeout as censored and retain it. Publish individual times, completed pairs, median paired difference and failures. Report the time limit and task imbalance. Five participants give directional evidence only. Do not substitute machine runtime for human time saved or publish participant information without consent.

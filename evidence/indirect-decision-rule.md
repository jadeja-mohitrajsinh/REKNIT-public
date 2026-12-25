# REKNIT indirect upgrade decision rule

Recorded before case execution. Continue only if REKNIT catches at least three breaks that every baseline misses, with at most one false alarm. Otherwise stop.

Freeze eight expected breaks and eight expected safe upgrades across at least six chains before executing any case. Do not replace failures after locking. Require the same offline operation to pass before and fail for the reported reason after a break, or pass on both ends of a safe upgrade. Invalid pairs and setup failures earn no credit.

Compare REKNIT, mypy, deptime, pyupcheck and import only. A catch requires a new relevant diagnostic at the affected application call or import, or a new failure of the import-only probe. An explicit unsupported or inconclusive result is unknown. A tool or environment failure is a setup failure. Neither counts as a miss for the unique-catch threshold. A successful completed comparison with no relevant warning on a broken pair is a miss. A new incorrect warning on a confirmed safe pair is a false alarm. Report incomplete evidence separately and do not claim the gate passed on an incomplete benchmark.

Measure wall time from the first Docker readiness or image setup step through the final comparison. Include environment builds, index work and tool runs. Report shared setup once and separate per-tool elapsed times. Exclude case research and report writing.

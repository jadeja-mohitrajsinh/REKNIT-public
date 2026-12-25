from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VerificationPlan:
    status: str
    mode: str
    command: str | None
    timeout_seconds: int
    network: bool
    executed: bool
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "mode": self.mode,
            "command": self.command,
            "timeout_seconds": self.timeout_seconds,
            "network": self.network,
            "executed": self.executed,
            "reason": self.reason,
        }


def plan_verification(
    command: str | None,
    *,
    sandbox: bool = False,
    allow_unsafe_host: bool = False,
    timeout: int = 60,
    network: bool = False,
    execute: bool = False,
) -> VerificationPlan:
    if timeout < 1 or timeout > 3600:
        raise ValueError("Verification timeout must be between 1 and 3600 seconds.")
    if sandbox and allow_unsafe_host:
        raise ValueError("Sandbox and unsafe host execution are mutually exclusive.")
    if not command:
        return VerificationPlan("not_run", "static", None, timeout, False, False, "No check command was requested.")
    if sandbox:
        if execute:
            return VerificationPlan("ready", "isolated-copy", command, timeout, network, False, "The command is authorized for a disposable-copy runner.")
        return VerificationPlan("proposed", "isolated-copy", command, timeout, network, False, "Isolated execution was requested but --execute was not supplied.")
    if allow_unsafe_host:
        if execute:
            return VerificationPlan("ready", "host", command, timeout, network, False, "The command is authorized for explicit unsafe host execution.")
        return VerificationPlan("proposed", "host", command, timeout, network, False, "Unsafe host execution was requested but --execute was not supplied.")
    return VerificationPlan("blocked", "none", command, timeout, False, False, "Execution requires explicit --sandbox or --allow-unsafe-host.")

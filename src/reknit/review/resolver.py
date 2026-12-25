from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ResolverResult:
    status: str
    tool: str | None
    command: tuple[str, ...]
    timeout_seconds: int
    network: bool
    resolved_lines: tuple[str, ...] = ()
    stdout: str = ""
    stderr: str = ""
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "tool": self.tool,
            "command": list(self.command),
            "timeout_seconds": self.timeout_seconds,
            "network": self.network,
            "resolved_lines": list(self.resolved_lines),
            "stdout": self.stdout,
            "stderr": self.stderr,
            "reason": self.reason,
        }


def _safe_environment() -> dict[str, str]:
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE"}
    return {key: value for key, value in os.environ.items() if key in allowed}


def resolve_requirements(requirements: list[str], *, timeout: int = 60, allow_network: bool = False) -> ResolverResult:
    if timeout < 1 or timeout > 3600:
        raise ValueError("Resolver timeout must be between 1 and 3600 seconds.")
    if not requirements:
        return ResolverResult("no_input", None, (), timeout, allow_network, reason="No static dependency requirements were available.")
    if not allow_network:
        return ResolverResult("blocked", None, (), timeout, False, reason="Resolver network access requires explicit --allow-network.")
    uv = shutil.which("uv")
    if not uv:
        return ResolverResult("unavailable", None, (), timeout, True, reason="The uv resolver was not found on PATH.")
    with tempfile.TemporaryDirectory(prefix="reknit-resolve-") as directory:
        root = Path(directory)
        source = root / "requirements.in"
        output = root / "requirements.txt"
        source.write_text("\n".join(sorted(set(requirements))) + "\n", encoding="utf-8")
        command = (uv, "pip", "compile", str(source), "--no-config", "--no-progress", "--only-binary", ":all:", "--no-python-downloads", "--output-file", str(output))
        try:
            completed = subprocess.run(command, cwd=root, env=_safe_environment(), capture_output=True, text=True, timeout=timeout, shell=False, check=False)
        except subprocess.TimeoutExpired as exc:
            return ResolverResult("timeout", uv, command, timeout, True, stdout=str(exc.stdout or "")[:20_000], stderr=str(exc.stderr or "")[:20_000], reason="Resolver timed out.")
        stdout = completed.stdout[:20_000]
        stderr = completed.stderr[:20_000]
        if completed.returncode != 0:
            return ResolverResult("resolver_failed", uv, command, timeout, True, stdout=stdout, stderr=stderr, reason="uv could not resolve the supplied requirements.")
        lines = tuple(line.strip() for line in output.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip() and not line.startswith("#")) if output.is_file() else ()
        return ResolverResult("resolved", uv, command, timeout, True, lines, stdout, stderr)

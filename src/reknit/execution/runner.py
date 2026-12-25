from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    command: str
    mode: str
    returncode: int | None
    stdout: str
    stderr: str
    timeout_seconds: int
    warning: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "command": self.command,
            "mode": self.mode,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timeout_seconds": self.timeout_seconds,
            "warning": self.warning,
        }


def _safe_environment() -> dict[str, str]:
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE"}
    return {key: value for key, value in os.environ.items() if key in allowed}


def _redact(value: str) -> str:
    lines = []
    for line in value.splitlines():
        lower = line.lower()
        if any(marker in lower for marker in ("password=", "token=", "secret=", "api_key=", "authorization:")):
            lines.append("[REDACTED SENSITIVE OUTPUT]")
        else:
            lines.append(line)
    return "\n".join(lines)[:20_000]


def _command_args(command: str) -> list[str]:
    if not command.strip():
        raise ValueError("Execution command cannot be empty.")
    if any(operator in command for operator in ("&&", "||", ";", ">", "<", "|")):
        raise ValueError("Shell operators are not allowed; provide an argument-style command.")
    return shlex.split(command, posix=os.name != "nt")


def _copy_repository(root: Path, destination: Path) -> None:
    excluded = shutil.ignore_patterns(".git", ".reknit", "node_modules", "dist", "build", "coverage", "__pycache__", ".venv", "venv")

    def ignore(path: str, names: list[str]) -> set[str]:
        ignored = set(excluded(path, names))
        ignored.update(name for name in names if (Path(path) / name).is_symlink())
        return ignored

    for item in root.iterdir():
        if item.name in {".git", ".reknit", "node_modules", "dist", "build", "coverage", "__pycache__", ".venv", "venv"} or item.is_symlink():
            continue
        target = destination / item.name
        if item.is_dir():
            shutil.copytree(item, target, ignore=ignore, symlinks=False)
        elif item.is_file():
            shutil.copy2(item, target)


def run_verification(root: Path, command: str, *, mode: str, timeout: int, network: bool = False) -> ExecutionResult:
    args = _command_args(command)
    if timeout < 1 or timeout > 3600:
        raise ValueError("Verification timeout must be between 1 and 3600 seconds.")
    warning = None
    if mode == "isolated-copy":
        temporary = tempfile.TemporaryDirectory(prefix="reknit-verify-")
        try:
            worktree = Path(temporary.name)
            _copy_repository(root, worktree)
            environment = _safe_environment()
            environment["REKNIT_VERIFICATION_MODE"] = "disposable-copy"
            if network:
                warning = "Network access was requested but is not blocked by disposable-copy mode."
            else:
                environment["REKNIT_NETWORK"] = "disabled-by-policy"
            try:
                completed = subprocess.run(args, cwd=worktree, env=environment, capture_output=True, text=True, timeout=timeout, shell=False, check=False)
            except subprocess.TimeoutExpired as exc:
                return ExecutionResult("timeout", command, mode, None, _redact(exc.stdout or ""), _redact(exc.stderr or ""), timeout, warning)
            status = "check_passed" if completed.returncode == 0 else "check_failed"
            return ExecutionResult(status, command, mode, completed.returncode, _redact(completed.stdout), _redact(completed.stderr), timeout, warning)
        finally:
            temporary.cleanup()
    if mode == "host":
        environment = _safe_environment()
        environment["REKNIT_VERIFICATION_MODE"] = "unsafe-host"
        warning = "Unsafe host execution was explicitly enabled; repository code ran on the host."
        try:
            completed = subprocess.run(args, cwd=root, env=environment, capture_output=True, text=True, timeout=timeout, shell=False, check=False)
        except subprocess.TimeoutExpired as exc:
            return ExecutionResult("timeout", command, mode, None, _redact(exc.stdout or ""), _redact(exc.stderr or ""), timeout, warning)
        status = "check_passed" if completed.returncode == 0 else "check_failed"
        return ExecutionResult(status, command, mode, completed.returncode, _redact(completed.stdout), _redact(completed.stderr), timeout, warning)
    raise ValueError(f"Unsupported verification mode: {mode}")

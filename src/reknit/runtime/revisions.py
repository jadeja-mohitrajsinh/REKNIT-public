from __future__ import annotations

import io
import subprocess
import tarfile
from pathlib import Path


def materialize_revision(repository: str | Path, revision: str, destination: str | Path) -> Path:
    """Materialize a Git revision without checking out or executing its files."""

    root = Path(repository).resolve()
    target = Path(destination).resolve()
    target.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", revision],
        capture_output=True, check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip() or "git archive failed"
        raise ValueError(detail)
    with tarfile.open(fileobj=io.BytesIO(completed.stdout), mode="r:") as archive:
        target_root = target.resolve()
        for member in archive.getmembers():
            destination_path = (target / member.name).resolve()
            if destination_path != target_root and target_root not in destination_path.parents:
                raise ValueError(f"Unsafe archive path: {member.name}")
            if member.issym() or member.islnk():
                raise ValueError(f"Symbolic links are not supported in revision archives: {member.name}")
        archive.extractall(target)
    return target

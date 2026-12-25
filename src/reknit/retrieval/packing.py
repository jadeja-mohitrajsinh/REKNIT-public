from __future__ import annotations

from dataclasses import dataclass


def token_count(value: str) -> int:
    """Stable dependency-free token estimate used by the MVP packer."""
    return len(value.split())


@dataclass(frozen=True)
class PackedSource:
    content: str
    start_line: int
    end_line: int
    truncated: bool
    tokens: int


def pack_source(source: str, start_line: int, end_line: int, budget: int) -> PackedSource | None:
    if budget <= 0:
        return None
    lines = source.splitlines()
    start = max(1, start_line)
    end = min(len(lines), max(start, end_line))
    selected: list[str] = []
    for number in range(start, end + 1):
        candidate = "\n".join(selected + [lines[number - 1]])
        if token_count(candidate) > budget:
            break
        selected.append(lines[number - 1])
    if not selected:
        return None
    actual_end = start + len(selected) - 1
    return PackedSource(
        content="\n".join(selected),
        start_line=start,
        end_line=actual_end,
        truncated=actual_end < end,
        tokens=token_count("\n".join(selected)),
    )

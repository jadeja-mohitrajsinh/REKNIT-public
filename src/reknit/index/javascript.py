from __future__ import annotations

import re
from pathlib import Path

from .python_ast import ParsedFile, ParsedReference, ParsedSymbol, _local_id

KEYWORDS = {"if", "for", "while", "switch", "catch", "with", "function", "return", "class", "new", "typeof"}


def _block_end(lines: list[str], start: int) -> int:
    balance = 0
    saw_brace = False
    for index in range(start, len(lines)):
        balance += lines[index].count("{") - lines[index].count("}")
        saw_brace = saw_brace or "{" in lines[index]
        if saw_brace and balance <= 0:
            return index + 1
    return start + 1


def parse_javascript(path: Path, source: str) -> ParsedFile:
    lines = source.splitlines()
    symbols: list[ParsedSymbol] = []
    declarations: dict[int, set[str]] = {}
    parser = "javascript.regex"
    warnings: list[tuple[int | None, str, str]] = []
    brace_balance = source.count("{") - source.count("}")
    if brace_balance != 0:
        warnings.append((None, "JAVASCRIPT_UNBALANCED_BRACES", "Fallback parser found unbalanced braces; relationships may be incomplete."))

    for index, line in enumerate(lines):
        line_number = index + 1
        match = re.search(r"\b(?:export\s+)?class\s+([A-Za-z_$][\w$]*)(?:\s+extends\s+([A-Za-z_$][\w$]*))?", line)
        if match:
            name = match.group(1)
            symbols.append(ParsedSymbol(_local_id(path, name, "class", line_number), name, name, "class", None, line_number, _block_end(lines, index), match.start(1), not name.startswith("_")))
            declarations.setdefault(line_number, set()).add(name)
        match = re.search(r"\b(?:export\s+default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", line)
        if match:
            name = match.group(1)
            symbols.append(ParsedSymbol(_local_id(path, name, "function", line_number), name, name, "function", None, line_number, _block_end(lines, index), match.start(1), not name.startswith("_")))
            declarations.setdefault(line_number, set()).add(name)
        match = re.search(r"\b(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][\w$]*)", line)
        if match:
            name = match.group(1)
            kind = "interface" if "interface" in line[:match.start(1)] else "type"
            symbols.append(ParsedSymbol(_local_id(path, name, kind, line_number), name, name, kind, None, line_number, _block_end(lines, index), match.start(1), not name.startswith("_")))
            declarations.setdefault(line_number, set()).add(name)
        match = re.search(r"\b(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=", line)
        if match:
            name = match.group(1)
            symbols.append(ParsedSymbol(_local_id(path, name, "variable", line_number), name, name, "variable", None, line_number, line_number, match.start(1), not name.startswith("_")))
            declarations.setdefault(line_number, set()).add(name)

    class_symbols = [item for item in symbols if item.kind == "class"]
    for index, line in enumerate(lines):
        line_number = index + 1
        owner = next((item for item in reversed(class_symbols) if item.start_line < line_number <= item.end_line), None)
        if owner is None:
            continue
        match = re.search(r"^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{", line)
        if not match or match.group(1) in KEYWORDS:
            continue
        name = match.group(1)
        qualified = f"{owner.qualified_name}.{name}"
        symbols.append(ParsedSymbol(_local_id(path, qualified, "method", line_number), name, qualified, "method", owner.local_id, line_number, _block_end(lines, index), match.start(1), not name.startswith("_")))
        declarations.setdefault(line_number, set()).add(name)

    def source_symbol(line_number: int) -> str | None:
        candidates = [item for item in symbols if item.start_line <= line_number <= item.end_line and item.kind in {"function", "class", "method"}]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.start_line).local_id

    references: list[ParsedReference] = []
    for index, line in enumerate(lines):
        line_number = index + 1
        owner = source_symbol(line_number)
        import_match = re.search(r"\bimport\s+(.+?)\s+from\s+[\"']([^\"']+)[\"']", line)
        if import_match:
            names = re.findall(r"[A-Za-z_$][\w$]*", import_match.group(1))
            for name in names:
                if name not in {"as", "type"}:
                    references.append(ParsedReference(name, "imports", line_number, import_match.start(1), owner, parser))
        side_effect_import = re.search(r"\bimport\s+[\"']([^\"']+)[\"']", line)
        if side_effect_import:
            references.append(ParsedReference(side_effect_import.group(1), "imports", line_number, side_effect_import.start(1), owner, parser))
        require_match = re.search(r"\brequire\(\s*[\"']([^\"']+)[\"']\s*\)", line)
        if require_match:
            references.append(ParsedReference(require_match.group(1), "imports", line_number, require_match.start(1), owner, parser))
        class_match = re.search(r"\bclass\s+[A-Za-z_$][\w$]*\s+extends\s+([A-Za-z_$][\w$]*)", line)
        if class_match:
            references.append(ParsedReference(class_match.group(1), "inherits", line_number, class_match.start(1), owner, parser))
        for call in re.finditer(r"\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?)\s*\(", line):
            name = call.group(1)
            if name not in KEYWORDS and name not in declarations.get(line_number, set()):
                references.append(ParsedReference(name, "calls", line_number, call.start(1), owner, parser))
    return ParsedFile(symbols=tuple(symbols), references=tuple(references), warnings=tuple(warnings), parser=parser, status="partial" if warnings else "complete")

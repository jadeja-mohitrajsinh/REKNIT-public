from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ParsedSymbol:
    local_id: str
    name: str
    qualified_name: str
    kind: str
    parent_local_id: str | None
    start_line: int
    end_line: int
    start_column: int
    exported: bool


@dataclass(frozen=True)
class ParsedReference:
    name: str
    relation: str
    line: int
    column: int
    source_symbol_local_id: str | None = None
    evidence: str = "python.ast"


@dataclass(frozen=True)
class ParsedFile:
    symbols: tuple[ParsedSymbol, ...] = field(default_factory=tuple)
    references: tuple[ParsedReference, ...] = field(default_factory=tuple)
    warnings: tuple[tuple[int | None, str, str], ...] = field(default_factory=tuple)
    status: str = "complete"
    parser: str = "python.ast"


def _local_id(path: Path, qualified_name: str, kind: str, line: int) -> str:
    raw = f"{path.as_posix()}|{qualified_name}|{kind}|{line}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _attribute_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _attribute_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return None


def parse_python(path: Path, source: str) -> ParsedFile:
    try:
        tree = ast.parse(source, filename=str(path), type_comments=True)
    except (SyntaxError, ValueError, TypeError) as exc:
        line = getattr(exc, "lineno", None)
        return ParsedFile(
            warnings=((line, "PYTHON_PARSE_ERROR", str(exc)),),
            status="failed",
        )

    symbols: list[ParsedSymbol] = []
    references: list[ParsedReference] = []
    stack: list[ParsedSymbol] = []

    def qualified(name: str) -> str:
        return ".".join([item.name for item in stack] + [name])

    def add_symbol(node: ast.AST, name: str, kind: str, *, exported: bool = True) -> ParsedSymbol:
        start_line = getattr(node, "lineno", 1)
        end_line = getattr(node, "end_lineno", start_line)
        parent = stack[-1] if stack else None
        item = ParsedSymbol(
            local_id=_local_id(path, qualified(name), kind, start_line),
            name=name,
            qualified_name=qualified(name),
            kind=kind,
            parent_local_id=parent.local_id if parent else None,
            start_line=start_line,
            end_line=end_line,
            start_column=getattr(node, "col_offset", 0),
            exported=exported,
        )
        symbols.append(item)
        return item

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = "method" if stack and stack[-1].kind == "class" else "function"
            item = add_symbol(node, node.name, kind, exported=not node.name.startswith("_"))
            for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                add_symbol(argument, argument.arg, "parameter", exported=False)
            if node.args.vararg:
                argument = node.args.vararg
                add_symbol(argument, argument.arg, "parameter", exported=False)
            if node.args.kwarg:
                argument = node.args.kwarg
                add_symbol(argument, argument.arg, "parameter", exported=False)
            stack.append(item)
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()
            return
        if isinstance(node, ast.ClassDef):
            item = add_symbol(node, node.name, "class", exported=not node.name.startswith("_"))
            for base in node.bases:
                name = _attribute_name(base)
                if name:
                    references.append(ParsedReference(name, "inherits", base.lineno, base.col_offset, item.local_id))
            stack.append(item)
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = node.names
            for alias in names:
                imported = alias.name if alias.name else alias.asname
                if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    imported = f"{node.module}.{imported}"
                references.append(ParsedReference(imported, "imports", node.lineno, node.col_offset, stack[-1].local_id if stack else None))
        if isinstance(node, ast.Call):
            name = _attribute_name(node.func)
            if name:
                references.append(ParsedReference(name, "calls", node.lineno, node.col_offset, stack[-1].local_id if stack else None))
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and not stack:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    add_symbol(target, target.id, "variable", exported=not target.id.startswith("_"))
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return ParsedFile(symbols=tuple(symbols), references=tuple(references))

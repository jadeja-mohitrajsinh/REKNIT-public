import { createHash } from "node:crypto";
export const hash = (s: string) => createHash("sha256").update(s).digest("hex");
export type Kind =
  | "function"
  | "method"
  | "class"
  | "variable"
  | "interface"
  | "type"
  | "parameter";
export type Relation =
  | "imports"
  | "calls"
  | "inherits"
  | "reads"
  | "flows"
  | "controls"
  | "tests"
  | "consumes";
export interface SymbolInfo {
  id: string;
  name: string;
  file: string;
  line: number;
  end: number;
  column: number;
  kind: Kind;
  parent: string;
  exported: boolean;
  fingerprint?: string;
}
export interface Reference {
  from: string;
  name: string;
  line: number;
  column: number;
  kind: Relation;
  scope: string;
  keywords?: string[];
}
export interface Binding {
  module: string;
  local: string;
  imported: string;
  line: number;
  scope: string;
}
export interface Unit {
  file: string;
  hash: string;
  lines: number;
  symbols: SymbolInfo[];
  refs: Reference[];
  imports: Binding[];
  warnings: string[];
  hints: { line: number; message: string }[];
}
export interface Edge extends Omit<Reference, "scope"> {
  to: string;
  file: string;
  confidence: "syntax" | "resolved" | "inferred" | "unknown";
}
export interface Finding {
  rule: string;
  file: string;
  line: number;
  message: string;
  confidence: Edge["confidence"];
}
export interface Graph {
  version: 1;
  revision: string;
  files: string[];
  symbols: SymbolInfo[];
  edges: Edge[];
  findings: Finding[];
}
export function unit(file: string, text: string): Unit {
  return {
    file,
    hash: hash(text),
    lines: text.split("\n").length,
    symbols: [],
    refs: [],
    imports: [],
    warnings: [],
    hints: [],
  };
}
export function define(
  u: Unit,
  name: string,
  kind: Kind,
  parent: string,
  line: number,
  column: number,
  end: number,
  exported: boolean,
  body = "",
) {
  const id = u.file + "#" + name + "@" + line + ":" + column;
  const fingerprint =
    body.length >= 90
      ? hash(body.replace(/\s+/g, " ")).slice(0, 20)
      : undefined;
  u.symbols.push({
    id,
    name,
    kind,
    parent,
    line,
    column,
    end,
    exported,
    file: u.file,
    fingerprint,
  });
  return id;
}
export const testFile = (p: string) =>
  /(^|\/)(__tests__|tests?|spec)\/|(^|\/)test_|(_test|\.test|\.spec)\./i.test(
    p,
  );

import type { Snapshot } from "./store.js";
import type { Kind } from "./model.js";
export type Navigation =
  | { kind: "workspace"; query: string }
  | { kind: "document"; file: string }
  | {
      kind: "definition" | "references";
      file: string;
      line: number;
      column: number;
      includeDeclaration?: boolean;
    };
export interface Hit {
  file: string;
  line: number;
  column: number;
  name: string;
  kind: Kind;
}

export function navigate(s: Snapshot, request: Navigation): Hit[] {
  const { symbols, edges } = s.graph;
  if (request.kind === "workspace")
    return symbols
      .filter(
        (v) =>
          v.kind !== "parameter" &&
          v.name.toLowerCase().includes(request.query.toLowerCase()),
      )
      .slice(0, 200);
  if (request.kind === "document")
    return symbols.filter(
      (v) => v.file === request.file && v.kind !== "parameter",
    );
  const { file, line, column } = request;
  const covers = (x: {
    file: string;
    line: number;
    column: number;
    name: string;
  }) =>
    x.file === file &&
    x.line === line &&
    x.column <= column &&
    column < x.column + x.name.length;
  const refs = edges.filter((e) => e.kind === "calls" || e.kind === "reads");
  const target = refs.find((e) => covers(e) && e.confidence !== "unknown")?.to;
  const symbol = symbols.find((v) => v.id === target) ?? symbols.find(covers);
  if (!symbol) return [];
  if (request.kind === "definition") return [symbol];
  const hits: Hit[] = request.includeDeclaration ? [symbol] : [];
  const seen = new Set<string>();
  for (const r of refs)
    if (r.to === symbol.id) {
      const key = JSON.stringify([r.file, r.line, r.column]);
      if (!seen.has(key))
        hits.push({
          file: r.file,
          line: r.line,
          column: r.column,
          name: r.name,
          kind: symbol.kind,
        });
      seen.add(key);
    }
  return hits;
}

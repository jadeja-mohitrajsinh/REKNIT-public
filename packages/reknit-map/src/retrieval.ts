import { createRequire } from "node:module";
import { hash, testFile, type Edge, type SymbolInfo } from "./model.js";
import { impact } from "./analysis.js";
import type { Snapshot } from "./store.js";

const require = createRequire(import.meta.url);
let tokenizer: typeof import("gpt-tokenizer") | undefined;
function tokens(value: string) {
  return (tokenizer ??= require("gpt-tokenizer") as typeof import("gpt-tokenizer")).encode(value).length;
}

const stop = new Set([
  "a", "an", "and", "are", "as", "at", "be", "by", "code", "for", "from",
  "how", "in", "into", "is", "of", "on", "or", "the", "to", "what", "who",
  "with", "this", "that", "which", "where", "why",
]);
const words = (value: string) =>
  value
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9_./:-]+/)
    .map((word) => word.replace(/^\.+|\.+$/g, ""))
    .filter((word) => word.length > 1 && !stop.has(word));

export type RetrievalEvidence = "ast" | "resolved" | "inferred" | "lexical";
export interface RetrievalSnippet {
  path: string;
  symbol?: string;
  start_line: number;
  end_line: number;
  kind: string;
  score: number;
  evidence: RetrievalEvidence;
  content: string;
  content_hash: string;
  index_commit: string;
  truncated?: boolean;
}
export interface RetrievalEdge {
  from: string;
  to: string;
  kind: Edge["kind"];
  path: string;
  line: number;
  confidence: Edge["confidence"];
  evidence: RetrievalEvidence;
}
export interface RetrievalResponse {
  query: string;
  index_commit?: string;
  repository?: string;
  budget_tokens: number;
  used_tokens: number;
  snippets: RetrievalSnippet[];
  edges: RetrievalEdge[];
  tests: string[];
  omitted: string[];
  warnings: string[];
  cache: "hit" | "miss";
  stale: boolean;
  confidence: "high" | "medium" | "low" | "insufficient";
  latency_ms: number;
  indexes: string[];
}

interface Candidate {
  file: string;
  start: number;
  end: number;
  kind: string;
  score: number;
  symbol?: SymbolInfo;
  evidence: RetrievalEvidence;
  truncated?: boolean;
}

function identifierTerms(query: string) {
  const found = new Set<string>();
  for (const match of query.matchAll(/(?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$][\w$]*/g)) {
    const value = match[0];
    if (value.length > 1 && !stop.has(value.toLowerCase())) found.add(value);
  }
  return [...found];
}

function displaySymbol(symbol: SymbolInfo) {
  if (!symbol.parent || symbol.parent === symbol.file) return symbol.name;
  return symbol.parent.split("#").at(-1)?.split("@")[0] + "." + symbol.name;
}

function evidenceFor(edge: Edge): RetrievalEvidence {
  if (edge.confidence === "resolved") return "resolved";
  if (edge.confidence === "inferred") return "inferred";
  return "ast";
}

function lineCount(text: string) {
  return text.split(/\r?\n/).length;
}

export function retrieve(s: Snapshot, query: string, budget = 4000, depth = 1, fullFile = false, queryCommit?: string): RetrievalResponse {
  const started = performance.now();
  if (!query.trim()) throw Error("Query is required.");
  if (!Number.isInteger(budget) || budget < 192 || budget > 32000)
    throw Error("Budget must be 192..32000");
  if (!Number.isInteger(depth) || depth < 0 || depth > 2)
    throw Error("Depth must be 0..2");

  const g = s.graph;
  const indexCommit = s.vcs.commit ?? g.revision;
  const stale = !!queryCommit && queryCommit !== indexCommit;
  const queryWords = new Set(words(query));
  const identifiers = identifierTerms(query);
  const candidates: Candidate[] = [];
  const byId = new Map<string, SymbolInfo>(g.symbols.map((symbol): [string, SymbolInfo] => [symbol.id, symbol]));
  const byFile = new Map<string, string>();
  const sourceLines = new Map<string, string[]>();
  for (const [file, text] of s.sources) {
    sourceLines.set(file, text.split(/\r?\n/));
    byFile.set(file, text);
  }
  const add = (candidate: Candidate) => {
    const lines = sourceLines.get(candidate.file);
    if (!lines) return;
    candidate.start = Math.max(1, Math.min(candidate.start, lines.length));
    candidate.end = Math.max(candidate.start, Math.min(candidate.end, lines.length));
    const existing = candidates.find(
      (item) => item.file === candidate.file && item.start === candidate.start && item.end === candidate.end,
    );
    if (existing) {
      existing.score = Math.max(existing.score, candidate.score);
      if (candidate.evidence !== "lexical") existing.evidence = candidate.evidence;
      return;
    }
    candidates.push(candidate);
  };

  const exact = new Set<string>();
  let exactMatches = 0;
  for (const symbol of g.symbols) {
    const lower = symbol.name.toLowerCase();
    const qualified = displaySymbol(symbol).toLowerCase();
    const exactHit = identifiers.some((identifier) => {
      const value = identifier.toLowerCase();
      return value === lower || value === qualified || value.endsWith("." + lower);
    });
    const overlap = words(symbol.name).filter((word) => queryWords.has(word)).length;
    const pathOverlap = words(symbol.file).filter((word) => queryWords.has(word)).length;
    if (exactHit || overlap || pathOverlap) {
      if (exactHit) exactMatches++;
      exact.add(symbol.id);
      add({
        file: symbol.file,
        start: fullFile ? 1 : symbol.line,
        end: fullFile ? lineCount(byFile.get(symbol.file) ?? "") : symbol.end,
        kind: fullFile ? "file" : "definition",
        score: exactHit ? 1000 : overlap * 35 + pathOverlap * 8 + (symbol.exported ? 3 : 0),
        symbol,
        evidence: "ast",
      });
    }
  }

  const matchedFiles = new Set<string>([...exact].map((id) => byId.get(id)!.file));
  const structuralEdges = g.edges.filter((edge) => {
    const from = exact.has(edge.from) || (edge.kind === "imports" && matchedFiles.has(edge.file));
    const to = exact.has(edge.to);
    return from || to;
  });
  const tests = new Set<string>();
  for (const id of exact) {
    for (const test of impact(g, id).tests) tests.add(test);
    const symbol = byId.get(id);
    if (symbol) for (const test of impact(g, symbol.file).tests) tests.add(test);
  }
  for (const edge of structuralEdges) {
    if (edge.kind === "tests" && testFile(edge.file)) tests.add(edge.file);
    if (edge.kind === "imports" || edge.kind === "calls" || edge.kind === "inherits" || edge.kind === "tests") {
      const symbol = byId.get(edge.to) ?? byId.get(edge.from);
      if (symbol && !fullFile) {
        add({
          file: symbol.file,
          start: symbol.line,
          end: symbol.end,
          kind: edge.kind === "tests" ? "test" : "related",
          score: 650 - Math.min(400, Math.max(0, edge.line - symbol.line)),
          symbol,
          evidence: evidenceFor(edge),
        });
      }
      if (depth > 1 && symbol) {
        for (const next of g.edges.filter((item) => item.from === symbol.id || item.to === symbol.id)) {
          const nextSymbol = byId.get(next.from) ?? byId.get(next.to);
          if (nextSymbol && nextSymbol.id !== symbol.id)
            add({
              file: nextSymbol.file,
              start: nextSymbol.line,
              end: nextSymbol.end,
              kind: "expanded",
              score: 360,
              symbol: nextSymbol,
              evidence: evidenceFor(next),
            });
        }
      }
    }
  }

  // Include a small import header for exact definitions so the snippet can be understood alone.
  for (const file of matchedFiles) {
    const lines = sourceLines.get(file) ?? [];
    const importLines = lines
      .map((line, i) => ({ line, number: i + 1 }))
      .filter(({ line, number }) => number <= 40 && /^(\s*(import|from)\b|\s*(const|let|var)\s+\w+\s*=\s*require\()/.test(line));
    if (importLines.length) {
      add({
        file,
        start: importLines[0].number,
        end: importLines.at(-1)!.number,
        kind: "imports",
        score: 590,
        evidence: "ast",
      });
    }
  }

  // Lexical fallback covers aliases, error messages, strings and unresolved/dynamic code.
  const lexicalTerms = [...new Set([...queryWords, ...identifiers.flatMap(words)])].filter((word) => word.length > 1);
  for (const [file, lines] of sourceLines) {
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].toLowerCase();
      const hits = lexicalTerms.filter((term) => line.includes(term.toLowerCase()));
      if (!hits.length) continue;
      const symbol = g.symbols
        .filter((item) => item.file === file && item.line <= i + 1 && item.end >= i + 1)
        .sort((a, b) => b.line - a.line)[0];
      if (symbol && exact.has(symbol.id)) continue;
      add({
        file,
        start: symbol?.line ?? Math.max(1, i + 1 - 2),
        end: symbol?.end ?? Math.min(lines.length, i + 3),
        kind: symbol ? "lexical-related" : "lexical-match",
        score: 120 + hits.length * 12 + (testFile(file) ? 5 : 0),
        symbol,
        evidence: "lexical",
      });
    }
  }

  candidates.sort((a, b) => b.score - a.score || a.file.localeCompare(b.file) || a.start - b.start);
  const selected: RetrievalSnippet[] = [];
  const omitted: string[] = [];
  const selectedIds = new Set<string>();
  const graphEdges = new Map<string, RetrievalEdge>();
  const sourceHash = new Map<string, string>();
  for (const [file, text] of byFile) sourceHash.set(file, hash(text));

  function edgeRecord(edge: Edge) {
    return {
      from: edge.from,
      to: edge.to,
      kind: edge.kind,
      path: edge.file,
      line: edge.line,
      confidence: edge.confidence,
      evidence: evidenceFor(edge),
    } satisfies RetrievalEdge;
  }

  function packet() {
    const result: RetrievalResponse = {
      query,
      index_commit: indexCommit,
      budget_tokens: budget,
      used_tokens: 0,
      snippets: selected,
      edges: [...graphEdges.values()]
        .sort((a, b) => a.path.localeCompare(b.path) || a.line - b.line || a.kind.localeCompare(b.kind))
        .slice(0, 24),
      tests: [...tests].sort(),
      omitted,
      warnings: [...s.warnings.slice(0, 12)],
      cache: "miss",
      stale,
      confidence: selected.length && exactMatches ? "high" : selected.length ? "medium" : "insufficient",
      indexes: ["symbol", "graph", "lexical"],
      latency_ms: 0,
    };
    result.used_tokens = tokens(JSON.stringify({ version: 1, result }));
    return result;
  }

  for (const candidate of candidates) {
    const beforeEdges = new Map(graphEdges);
    const beforeIds = new Set(selectedIds);
    const beforeTests = new Set(tests);
    const lines = sourceLines.get(candidate.file)!;
    const snippetEnd = !fullFile && candidate.end - candidate.start > 12
      ? candidate.start + 11
      : candidate.end;
    const truncated = snippetEnd < candidate.end;
    const content = lines.slice(candidate.start - 1, snippetEnd).join("\n");
    const snippet: RetrievalSnippet = {
      path: candidate.file,
      ...(candidate.symbol ? { symbol: displaySymbol(candidate.symbol) } : {}),
      start_line: candidate.start,
      end_line: snippetEnd,
      kind: candidate.kind,
      score: Number((candidate.score / 1000).toFixed(4)),
      evidence: candidate.evidence,
      content,
      content_hash: sourceHash.get(candidate.file)!,
      index_commit: indexCommit,
      ...(truncated ? { truncated: true } : {}),
    };
    selected.push(snippet);
    const relatedEdges = g.edges.filter((edge) => selectedIds.has(edge.from) || selectedIds.has(edge.to));
    for (const edge of relatedEdges) graphEdges.set(JSON.stringify([edge.from, edge.to, edge.kind, edge.line]), edgeRecord(edge));
    if (candidate.symbol) selectedIds.add(candidate.symbol.id);
    const affected = candidate.symbol ? impact(g, candidate.symbol.id) : undefined;
    for (const test of affected?.tests ?? []) tests.add(test);
    const current = packet();
    if (current.used_tokens > budget) {
      selected.pop();
      graphEdges.clear();
      for (const [key, edge] of beforeEdges) graphEdges.set(key, edge);
      selectedIds.clear();
      for (const id of beforeIds) selectedIds.add(id);
      tests.clear();
      for (const test of beforeTests) tests.add(test);
      omitted.push(candidate.symbol ? displaySymbol(candidate.symbol) : candidate.file + ":" + candidate.start);
      if (selected.length >= 24) break;
    }
    if (selected.length >= 24) break;
  }

  if (!exactMatches) warningsForFallback(s, lexicalTerms, omitted);
  let result = packet();
  while (result.used_tokens > budget && omitted.length) {
    omitted.pop();
    result = packet();
  }
  result.latency_ms = Math.round((performance.now() - started) * 100) / 100;
  if (stale) result.warnings.unshift("Requested commit differs from the indexed commit; source results are labeled stale.");
  if (!exactMatches && selected.length) result.warnings.unshift("No unique structural symbol matched; lexical fallback was used.");
  return result;
}

function warningsForFallback(s: Snapshot, termsToSearch: string[], omitted: string[]) {
  if (!termsToSearch.length && !s.warnings.length) omitted.push("No symbol or lexical term extracted from query");
}

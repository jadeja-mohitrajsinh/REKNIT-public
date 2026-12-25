import { createTwoFilesPatch } from "diff";
import { createRequire } from "node:module";
const lazyRequire = createRequire(import.meta.url);
let tokenizer: typeof import("gpt-tokenizer") | undefined;
function encode(text: string) {
  return (tokenizer ??= lazyRequire(
    "gpt-tokenizer",
  ) as typeof import("gpt-tokenizer")).encode(text);
}
import { testFile, type Graph, type Edge, type Finding } from "./model.js";
import { readDoc, type Snapshot } from "./store.js";

export function impact(g: Graph, target: string) {
  const byId = new Map(g.symbols.map((s) => [s.id, s.file]));
  const incoming = new Map<string, Set<string>>();
  for (const e of g.edges) {
    const to = byId.get(e.to) ?? e.to;
    if (!incoming.has(to)) incoming.set(to, new Set());
    incoming.get(to)!.add(e.file);
  }
  const queue = g.files.includes(target)
    ? [target]
    : byId.has(target)
      ? [byId.get(target)!]
      : [...incoming.keys()].filter(
          (k) =>
            k === "external:" + target ||
            k.startsWith("external:" + target + "."),
        );
  const visited = new Set(queue);
  for (const key of visited)
    for (const caller of incoming.get(key) ?? []) visited.add(caller);
  const files = [...visited].filter((f) => !f.startsWith("external:"));
  return {
    target,
    confidence: "inferred",
    status: files.length ? "potential" : "unknown",
    files,
    tests: files.filter(testFile),
  };
}
const stages: Record<string, string> = {
  read_csv: "source",
  read_parquet: "source",
  read_json: "source",
  load_dataset: "source",
  loadtxt: "source",
  merge: "transformation",
  join: "transformation",
  groupby: "transformation",
  dropna: "transformation",
  astype: "dtype",
  reshape: "shape",
  transform: "preprocess",
  fit_transform: "preprocess",
  train_test_split: "split",
  fit: "training",
  train: "training",
  predict: "inference",
  predict_proba: "inference",
  forward: "inference",
};
export function pipeline(g: Graph) {
  return g.edges
    .filter(
      (e) =>
        e.kind === "calls" && Object.hasOwn(stages, e.name.split(".").at(-1)!),
    )
    .map((e) => ({
      ...e,
      stage: stages[e.name.split(".").at(-1)!],
      confidence: "inferred",
    }));
}
export function trace(g: Graph, id: string) {
  const edges = g.edges.filter((e) => e.kind === "flows"),
    ids = new Set([id]),
    out = new Set<Edge>();
  for (const key of ids) {
    for (const e of edges)
      if (e.to === key || e.from === key) {
        out.add(e);
        if (!/^(external|unknown):/.test(e.to)) ids.add(e.to);
        ids.add(e.from);
      }
    if (ids.size > 250) break;
  }
  return {
    direction: "result depends on input",
    edges: [...out],
    truncated: ids.size > 250,
  };
}
export function documentation(root: string, g: Graph) {
  const marker = "<!-- reknit-map:start -->",
    end = "<!-- reknit-map:end -->";
  const safe = (s: string) => s.replace(/[^a-zA-Z0-9_ .$/:@-]/g, "_");
  const modules = g.files
    .map((file) => {
      const api = g.symbols
        .filter((s) => s.file === file && s.exported)
        .map((s) => safe(s.name) + " L" + s.line);
      const deps = [
        ...new Set(
          g.edges
            .filter((e) => e.file === file && e.kind === "imports")
            .map((e) => safe(e.name)),
        ),
      ];
      return (
        "### " +
        safe(file) +
        "\n\n" +
        (testFile(file) ? "Test module" : "Source module") +
        "\n\nPublic candidates: " +
        (api.join(", ") || "none detected") +
        "\n\nImports: " +
        (deps.join(", ") || "none detected")
      );
    })
    .join("\n\n");
  const files = ["ARCHITECTURE.md", "AGENTS.md"] as const;
  return files.map((file) => {
    const existing = readDoc(root, file);
    const generated =
      file === "AGENTS.md"
        ? '## Repository navigation\n\nStart with get_edit_context on a relative path and line or run reknit-map brief FILE:LINE. For broad tasks use reknit-map context --task "...". Check reknit-map impact PATH before editing. Verify inferred edges, read missing source and run affected tests. See ARCHITECTURE.md.'
        : "## Module map\n\n" + modules;
    const block = marker + "\n" + generated + "\n" + end;
    const a = existing.indexOf(marker),
      b = existing.indexOf(end);
    if (
      a < 0 !== b < 0 ||
      b < a ||
      a !== existing.lastIndexOf(marker) ||
      b !== existing.lastIndexOf(end)
    )
      return { file, status: "ambiguous markers", patch: null };
    const next =
      a < 0
        ? existing + (existing ? "\n\n" : "") + block + "\n"
        : existing.slice(0, a) + block + existing.slice(b + end.length);
    return {
      file,
      status: existing === next ? "current" : a < 0 ? "missing" : "drift",
      patch:
        existing === next
          ? ""
          : createTwoFilesPatch(
              "a/" + file,
              "b/" + file,
              existing,
              next,
              "",
              "",
              { context: 0 },
            ),
    };
  });
}
const terms = (s: string) =>
  s
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(
      (w) =>
        w.length > 1 &&
        !["the", "fix", "and", "with", "from", "for"].includes(w),
    );
export function context(
  s: Snapshot,
  task: string,
  budget = 1200,
  cursor?: { file: string; line: number },
) {
  if (!Number.isInteger(budget) || budget < 64 || budget > 32000)
    throw Error("Budget must be 64..32000");
  const g = s.graph,
    words = new Set(terms(task)),
    weights = new Map<string, number>();
  const score = (name: string) =>
    terms(name).reduce((n, w) => n + (words.has(w) ? 1 : 0), 0);
  for (const sym of g.symbols) {
    const rank =
      sym.id === task
        ? 1000
        : sym.name.toLowerCase() === task.toLowerCase()
          ? 100
          : score(sym.name) * 9 + score(sym.file);
    if (rank)
      weights.set(
        sym.id,
        rank + Number(sym.kind !== "variable") + Number(sym.exported),
      );
  }
  for (const e of g.edges)
    if (e.kind === "calls" || e.kind === "imports") {
      const n = score(e.name) * 5;
      if (n) weights.set(e.from, Math.max(n, weights.get(e.from) ?? 0));
    }
  const seeds = new Map(weights);
  for (const e of g.edges)
    if (["calls", "imports", "tests", "inherits"].includes(e.kind)) {
      for (const [a, b] of [
        [e.from, e.to],
        [e.to, e.from],
      ]) {
        const n = seeds.get(a);
        if (n) weights.set(b, Math.max(n * 0.65, weights.get(b) ?? 0));
      }
    }
  const ranked = g.symbols
    .filter(
      (x) => weights.has(x.id) && (x.kind !== "parameter" || x.id === task),
    )
    .sort((a, b) => weights.get(b.id)! - weights.get(a.id)!);
  const primary = ranked[0];
  const targets = new Set(
    ranked
      .filter(
        (x) =>
          x.name === primary?.name &&
          (x.kind === primary.kind || x.id === primary.id),
      )
      .map((x) => x.id),
  );
  const exact =
    primary &&
    (primary.name.toLowerCase() === task.toLowerCase() || primary.id === task);
  const spans: { file: string; line: number; end: number }[] = [],
    chunks: string[] = [];
  const affectedTests =
    primary || cursor
      ? impact(g, cursor?.file ?? primary.id).tests.slice(0, 10)
      : [];
  const candidates: {
    file: string;
    line: number;
    end: number;
    role: string;
  }[] = [];
  function addDefinition(sym: typeof primary) {
    candidates.push({
      file: sym.file,
      line: sym.line,
      end: Math.min(sym.end, sym.line + 10),
      role: sym.kind,
    });
  }
  if (cursor)
    candidates.push({
      ...cursor,
      end: Math.min(
        cursor.line + 3,
        s.sources.get(cursor.file)!.split("\n").length,
      ),
      role: "cursor",
    });
  if (primary) addDefinition(primary);
  if (!primary && words.size) {
    const dependencyTask = /dependenc|incompatib|upgrade/i.test(task);
    for (const e of g.edges)
      if (
        (e.kind === "calls" && score(e.name) > 0) ||
        (dependencyTask && e.kind === "consumes")
      ) {
        candidates.push({
          file: e.file,
          line: e.line,
          end: e.line,
          role: "call site",
        });
      }
  }
  if (primary && targets.size > 1)
    for (const sym of ranked
      .filter((x) => targets.has(x.id) && x.id !== primary.id)
      .slice(0, 3))
      addDefinition(sym);
  for (const e of g.edges) {
    if (e.kind === "calls" && targets.has(e.to))
      candidates.push({
        file: e.file,
        line: e.line,
        end: e.line,
        role: "caller",
      });
  }
  if (!exact) for (const sym of ranked.slice(1, 15)) addDefinition(sym);
  if (primary)
    for (const e of g.edges)
      if (e.kind === "calls" && e.from === primary.id) {
        const dep = g.symbols.find((s) => s.id === e.to);
        if (dep) addDefinition(dep);
      }
  const packet = () => {
    const content = chunks.join("\n\n");
    return {
      content,
      tokens: encode(content).length,
      budget,
      spans,
      affectedTests,
      status: !spans.length
        ? "insufficient"
        : s.warnings.length || candidates.length > spans.length
          ? "partial"
          : "matched",
    };
  };
  const fits = () =>
    encode(
      JSON.stringify({
        version: 1,
        revision: g.revision,
        warningCount: s.warnings.length,
        result: packet(),
      }),
    ).length <= budget;
  while (
    affectedTests.length &&
    encode(JSON.stringify(affectedTests)).length > budget / 6
  )
    affectedTests.pop();
  for (const { file, line, end, role } of candidates.slice(0, 40)) {
    if (spans.some((s) => s.file === file && s.line <= line && s.end >= line))
      continue;
    const lines = s.sources.get(file)!.split(/\r?\n/);
    for (
      let last = end;
      last >= line;
      last = line + Math.floor((last - line) / 2) - 1
    ) {
      const part =
        role +
        " " +
        file +
        ":" +
        line +
        "\n" +
        lines.slice(line - 1, last).join("\n");
      if (part.length > budget * 12) continue;
      chunks.push(part);
      spans.push({ file, line, end: last });
      if (fits()) break;
      spans.pop();
      chunks.pop();
    }
    if (chunks.length >= 15) break;
  }
  if (!fits())
    throw Error("Budget too small for JSON metadata. Use at least 192 tokens.");
  return packet();
}
export interface RepairEvidence {
  checks?: {
    file: string;
    line: number;
    symbol: string;
    candidate?: { reason?: string; detail?: string; status?: string };
    baseline?: { reason?: string; detail?: string; status?: string };
  }[];
  location?: { file: string; line: number; detail: string };
}
export function repairFindings(g: Graph, report: RepairEvidence): Finding[] {
  const out: Finding[] = [];
  for (const row of report.checks ?? []) {
    const c = row.candidate ?? row.baseline;
    if (
      !c?.reason ||
      !(
        c.status === "Signature rejects" ||
        c.status === "Import missing" ||
        c.reason === "unexpected_keyword"
      )
    )
      continue;
    const match = g.edges.some(
      (e) =>
        e.file === row.file &&
        e.line === row.line &&
        ["calls", "imports"].includes(e.kind) &&
        (e.name.split(".").at(-1) === row.symbol.split(".").at(-1) ||
          e.to === "external:" + row.symbol),
    );
    if (match)
      out.push({
        file: row.file,
        line: row.line,
        rule: "reknit-" + c.reason,
        confidence: "inferred",
        message:
          row.symbol +
          " " +
          (c.detail ?? c.reason) +
          " (confirm environment and revision)",
      });
  }
  if (report.location && g.files.includes(report.location.file))
    out.push({
      ...report.location,
      rule: "reknit-trace",
      confidence: "inferred",
      message: report.location.detail,
    });
  return out;
}

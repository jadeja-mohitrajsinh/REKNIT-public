import fs from "node:fs";
import { navigate, type Navigation } from "./navigate.js";
import {
  checkFresh,
  unchanged,
  refresh,
  storage,
  previous,
  type Snapshot,
} from "./store.js";
import {
  impact,
  trace,
  pipeline,
  context,
  documentation,
  repairFindings,
  type RepairEvidence,
} from "./analysis.js";
import { retrieve, type RetrievalResponse } from "./retrieval.js";
export * from "./model.js";
export { repairFindings, impact, trace, pipeline };
export { retrieve };
export type { RepairEvidence, RetrievalResponse };
export const tools = [
  "get_codebase_overview",
  "find_symbol",
  "get_symbol_context",
  "get_dependencies",
  "get_callers",
  "trace_data_flow",
  "analyze_change_impact",
  "find_affected_tests",
  "detect_architecture_violations",
  "generate_documentation",
  "get_token_optimized_context",
  "get_edit_context",
  "retrieve_context",
] as const;
export type Tool = (typeof tools)[number];
export interface Query {
  target?: string;
  task?: string;
  budget?: number;
  query?: string;
  depth?: number;
  fullFile?: boolean;
  commit?: string;
}
export class CodeMap {
  /** Serialize requests per workspace and never reuse results across revisions. */
  static session(dir = ".") {
    const root = fs.realpathSync.native(dir);
    let current: CodeMap | undefined;
    let queue = Promise.resolve();
    const cache = new Map<string, ReturnType<CodeMap["query"]>>();
    const ready = async (force: boolean) => {
      if (force || !current || !unchanged(root, current.state)) {
        cache.clear();
        current = await CodeMap.open(root);
        if (!unchanged(root, current.state)) {
          current = undefined;
          throw Error("Workspace changed while indexing. Retry.");
        }
      }
      return current;
    };
    const run = async (tool: Tool, q: Query, force: boolean) => {
      const current = await ready(force);
      const key = JSON.stringify([
        tool,
        q.target,
        q.task,
        q.query,
        q.budget,
        q.depth,
        q.fullFile,
        q.commit,
      ]);
      const cached = cache.get(key);
      if (cached) {
        const value = structuredClone(cached);
        if (tool === "retrieve_context" && value.result && typeof value.result === "object")
          (value.result as RetrievalResponse).cache = "hit";
        return value;
      }
      const value = current.lookup(tool, q);
      if (
        tool !== "generate_documentation" &&
        tool !== "get_codebase_overview" &&
        JSON.stringify(value).length <= 64000
      ) {
        if (cache.size >= 64) cache.delete(cache.keys().next().value!);
        cache.set(key, value);
      }
      return structuredClone(value);
    };
    function serial<T>(fn: () => Promise<T>) {
      const pending = queue.then(fn);
      queue = pending.then(
        () => {},
        () => {},
      );
      return pending;
    }
    return {
      query(tool: Tool, q: Query = {}, force = false) {
        return serial(() => run(tool, q, force));
      },
      navigate(request: Navigation) {
        return serial(async () =>
          navigate((await ready(false)).state, request),
        );
      },
    };
  }
  private constructor(
    readonly root: string,
    private state: Snapshot,
  ) {}
  static async open(dir = ".") {
    const root = fs.realpathSync.native(dir),
      db = storage(root);
    try {
      return new CodeMap(root, await refresh(root, db));
    } finally {
      db.close();
    }
  }
  get graph() {
    checkFresh(this.root, this.state.graph.revision);
    return this.state.graph;
  }
  impactDiff(diff: string) {
    const current = this.graph,
      prior = previous(this.root, current.revision);
    const paths = new Set(
      [...diff.matchAll(/^(?:---|\+\+\+) (?:a|b)\/([^\t\r\n]+)/gm)].map(
        (m) => m[1],
      ),
    );
    const changes = [...paths].map((file) => {
      const now = impact(current, file);
      return {
        file,
        current: now,
        previous: prior?.files.includes(file) ? impact(prior, file) : undefined,
      };
    });
    return {
      version: 1,
      revision: current.revision,
      previous: prior?.revision,
      changes,
      note: "Potential module impact from paths only. Previous snapshot may differ from the Git base.",
    };
  }
  async refresh() {
    const db = storage(this.root);
    try {
      this.state = await refresh(this.root, db);
      return this.overview();
    } finally {
      db.close();
    }
  }
  overview() {
    checkFresh(this.root, this.state.graph.revision);
    return this.describe();
  }
  private describe() {
    const { graph: g, parsed, warnings, changes, vcs, ms } = this.state;
    return {
      version: 1,
      revision: g.revision,
      files: g.files.length,
      symbols: g.symbols.length,
      edges: g.edges.length,
      parsed,
      ms,
      changes,
      vcs,
      warnings: warnings.slice(0, 15),
      warningCount: warnings.length,
      unresolvedCalls: g.edges.filter(
        (e) => e.kind === "calls" && e.confidence === "unknown",
      ).length,
    };
  }
  query(tool: Tool, q: Query = {}) {
    checkFresh(this.root, this.state.graph.revision);
    return this.lookup(tool, q);
  }
  private lookup(tool: Tool, q: Query) {
    const g = this.state.graph,
      t = q.target ?? "",
      found = g.symbols.filter((s) => s.id === t || s.name === t);
    const key = found.length === 1 ? found[0].id : t;
    const lookup = () => {
      if (found.length > 1 && tool !== "find_symbol")
        return {
          status: "ambiguous",
          message: "Choose an exact ID with find_symbol.",
        };
      switch (tool) {
        case "get_codebase_overview":
          return this.describe();
        case "get_edit_context": {
          const match = /^(.+):([1-9]\d*)$/.exec(t);
          if (!match)
            return found.length
              ? context(this.state, key, q.budget)
              : { status: "insufficient" };
          const file = match[1].replaceAll("\\", "/").replace(/^\.\//, ""),
            line = Number(match[2]);
          const text = this.state.sources.get(file);
          if (!text || line > text.split("\n").length)
            return { status: "insufficient" };
          const sym = g.symbols
            .filter(
              (s) =>
                s.file === file &&
                s.line <= line &&
                s.end >= line &&
                ["method", "function", "class", "interface"].includes(s.kind),
            )
            .sort((a, b) => a.end - a.line - (b.end - b.line))[0];
          return context(this.state, sym?.id ?? "", q.budget, { file, line });
        }
        case "find_symbol":
          return (
            found.length
              ? found
              : g.symbols.filter((x) =>
                  x.name.toLowerCase().includes(t.toLowerCase()),
                )
          ).slice(0, 100);
        case "get_symbol_context":
          return found.length
            ? context(this.state, key, q.budget)
            : { status: "insufficient" };
        case "get_token_optimized_context":
          return context(this.state, q.task ?? t, q.budget);
        case "retrieve_context":
          return retrieve(
            this.state,
            q.query ?? q.task ?? t,
            q.budget ?? 4000,
            q.depth ?? 1,
            q.fullFile ?? false,
            q.commit,
          );
        case "get_dependencies":
          return g.edges
            .filter(
              (e) => e.from === key || (e.file === key && e.kind === "imports"),
            )
            .slice(0, 250);
        case "get_callers":
          return g.edges
            .filter((e) => e.kind === "calls" && e.to === key)
            .slice(0, 250);
        case "trace_data_flow":
          return trace(g, key);
        case "analyze_change_impact":
        case "find_affected_tests":
          return impact(g, key);
        case "detect_architecture_violations":
          return { findings: g.findings, pipeline: pipeline(g) };
        case "generate_documentation":
          return documentation(this.root, g);
        default:
          throw Error("Unknown tool");
      }
    };
    return {
      version: 1,
      revision: g.revision,
      warningCount: this.state.warnings.length,
      result: lookup(),
    };
  }
}
export const openMap = CodeMap.open;
export const createSession = CodeMap.session;

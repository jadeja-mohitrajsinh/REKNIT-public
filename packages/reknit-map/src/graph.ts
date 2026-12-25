import { posix as path } from "node:path";
import {
  testFile,
  type Graph,
  type Unit,
  type Edge,
  type SymbolInfo,
  type Binding,
} from "./model.js";

function modules(file: string, spec: string, files: Set<string>) {
  const py = file.endsWith(".py");
  const dots = spec.match(/^\.+/)?.[0].length ?? 0;
  const dir = path.dirname(file);
  const stem = py ? spec.slice(dots).replaceAll(".", "/") : spec;
  const roots = py
    ? dots
      ? [path.join(dir, "../".repeat(dots - 1), stem)]
      : [stem, "src/" + stem, path.join(dir, stem)]
    : spec.startsWith(".")
      ? [path.join(dir, stem)]
      : [];
  for (const root of roots) {
    const variants = py
      ? [root + ".py", root + "/__init__.py"]
      : [
          root,
          ...[
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".mts",
            ".mjs",
            ".cjs",
            ".cts",
          ].flatMap((ext) => [
            root.replace(/\.[cm]?jsx?$/, "") + ext,
            root + "/index" + ext,
          ]),
        ];
    for (const key of variants) if (files.has(key)) return key;
  }
  return (dots ? "unresolved:" : "external:") + spec;
}
function group<T>(items: T[], key: (v: T) => string) {
  const m = new Map<string, T[]>();
  for (const x of items) {
    const k = key(x);
    if (!m.has(k)) m.set(k, []);
    m.get(k)!.push(x);
  }
  return m;
}
export function link(units: Unit[], revision: string): Graph {
  const files = new Set(units.map((u) => u.file)),
    symbols = units.flatMap((u) => u.symbols);
  const g: Graph = {
    version: 1,
    revision,
    files: [...files],
    symbols,
    edges: [],
    findings: [],
  };
  const byID = new Map(symbols.map((s) => [s.id, s])),
    byName = group(symbols, (s) => s.parent + "\0" + s.name);
  const children = group(symbols, (s) => s.parent);
  for (const u of units) {
    const file = u.file,
      bindings = group(u.imports, (i) => i.scope + "\0" + i.local);
    const targets = new Map<Binding, string>();
    for (const i of u.imports) {
      let to = modules(file, i.module, files);
      if (
        file.endsWith(".py") &&
        i.imported !== "*" &&
        (!files.has(to) || to.endsWith("/__init__.py"))
      ) {
        const sub = modules(
          file,
          i.module + (i.module.endsWith(".") ? "" : ".") + i.imported,
          files,
        );
        if (files.has(sub)) to = sub;
      }
      targets.set(i, to);
      g.edges.push({
        file,
        from: file,
        to,
        kind: "imports",
        line: i.line,
        column: 1,
        name: i.module,
        confidence: files.has(to)
          ? "inferred"
          : to.startsWith("external:")
            ? "syntax"
            : "unknown",
      });
    }
    function resolve(
      scope: string,
      name: string,
    ): [string, Edge["confidence"]] {
      if (name.startsWith(file + ":")) return [name, "syntax"];
      const [first, ...rest] = name.split(".");
      let parent: string | undefined = scope;
      while (parent) {
        const key = parent + "\0" + first,
          defs = byName.get(key),
          imports = bindings.get(key);
        if (
          imports?.length === 1 &&
          !defs?.some((s) => s.kind === "parameter")
        ) {
          const i = imports[0],
            dest = targets.get(i)!;
          const member = i.imported === "*" ? rest[0] : i.imported;
          if (!files.has(dest))
            return [
              dest + (member ? "." + member : ""),
              dest.startsWith("external:") ? "inferred" : "unknown",
            ];
          const peers =
            member === "default"
              ? children.get(dest)?.filter((s) => s.exported)
              : byName.get(dest + "\0" + member);
          if (
            peers?.length === 1 &&
            rest.length <= (i.imported === "*" ? 1 : 0)
          )
            return [peers[0].id, "inferred"];
          return [dest, "unknown"];
        }
        if (rest.length === 1 && (first === "self" || first === "this")) {
          const cls = byID.get(scope)?.parent;
          const method = byName.get(cls + "\0" + rest[0]);
          if (method?.length === 1) return [method[0].id, "inferred"];
        }
        if (defs || imports) {
          if (defs?.length === 1 && !rest.length && !imports)
            return [defs[0].id, "resolved"];
          break;
        }
        parent = byID.get(parent)?.parent;
      }
      return ["unknown:" + name, "unknown"];
    }
    for (const { scope, ...r } of u.refs) {
      const [to, confidence] = resolve(scope, r.name);
      const edge = { ...r, file, to, confidence };
      if (confidence === "unknown" && r.kind === "reads") continue;
      if (r.from === to && r.kind === "reads") continue;
      g.edges.push(edge);
      if (r.kind === "calls" && to.startsWith("external:"))
        g.edges.push({ ...edge, kind: "consumes" });
      if (
        r.kind === "calls" &&
        testFile(file) &&
        byID.has(to) &&
        byID.get(to)?.file !== file
      )
        g.edges.push({ ...edge, kind: "tests", confidence: "inferred" });
    }
    for (const h of u.hints)
      g.findings.push({
        ...h,
        file,
        rule: h.message.includes("column")
          ? "pipeline-schema"
          : h.message.includes("dtype")
            ? "pipeline-dtype"
            : "pipeline-shape",
        confidence: "inferred",
      });
  }
  const imports = g.edges.filter(
    (e) => e.kind === "imports" && files.has(e.to),
  );
  const adj = group(imports, (e) => e.file),
    back = group(imports, (e) => e.to);
  const used = new Set(g.edges.map((e) => e.to)),
    prints = new Map<string, SymbolInfo>();
  for (const s of symbols) {
    if (
      !used.has(s.id) &&
      !s.exported &&
      ["variable", "function", "class"].includes(s.kind) &&
      !testFile(s.file)
    )
      g.findings.push({
        file: s.file,
        line: s.line,
        rule: "possibly-unused",
        message: s.name + " has no resolved use. Check dynamic references.",
        confidence: "inferred",
      });
    if (s.fingerprint) {
      const d = prints.get(s.fingerprint);
      if (d)
        g.findings.push({
          file: s.file,
          line: s.line,
          rule: "duplicate",
          message:
            "Same normalized body as " +
            d.file +
            ":" +
            d.line +
            ". Consider sharing.",
          confidence: "inferred",
        });
      else prints.set(s.fingerprint, s);
    }
  }
  const visiting = new Set<string>(),
    done = new Set<string>();
  function visit(f: string) {
    if (done.has(f)) return;
    visiting.add(f);
    for (const e of adj.get(f) ?? []) {
      if (visiting.has(e.to))
        g.findings.push({
          file: f,
          line: e.line,
          rule: "cycle",
          message:
            "Back edge to " +
            e.to +
            ". Consider extracting shared definitions.",
          confidence: "inferred",
        });
      else visit(e.to);
      if (!testFile(f) && testFile(e.to))
        g.findings.push({
          file: f,
          line: e.line,
          rule: "test-boundary",
          message: "Production imports " + e.to,
          confidence: "inferred",
        });
    }
    visiting.delete(f);
    done.add(f);
  }
  for (const f of files) {
    visit(f);
    const fanIn = new Set(back.get(f)?.map((e) => e.file)).size,
      fanOut = new Set(adj.get(f)?.map((e) => e.to)).size;
    if (fanIn >= 6 || fanOut >= 10)
      g.findings.push({
        file: f,
        line: 1,
        rule: "coupling",
        message:
          fanIn +
          " importing modules, " +
          fanOut +
          " dependencies. Review boundaries.",
        confidence: "inferred",
      });
  }
  return g;
}

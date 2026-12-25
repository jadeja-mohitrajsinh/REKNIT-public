import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { encode } from "gpt-tokenizer";
import { openMap, impact } from "../dist/index.js";
import { applyPatch } from "diff";
const cases = JSON.parse(
  fs.readFileSync(new URL("./cases.json", import.meta.url), "utf8"),
);
const base = process.argv[2];
if (!base) throw Error("Supply a directory created by benchmark/fetch.py");
const output = [];
for (const { repo, sha, tasks, test } of cases) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "map-bench-"));
  try {
    fs.cpSync(path.join(base, repo.split("/")[1]), dir, {
      recursive: true,
      filter: (p) => !fs.lstatSync(p).isSymbolicLink(),
    });
    let start = performance.now();
    const map = await openMap(dir);
    const coldMs = Math.round(performance.now() - start);
    const g = map.graph,
      read = (f) => fs.readFileSync(path.join(dir, f), "utf8");
    const result = { repo, sha, files: g.files.length, coldMs, tasks: [] };
    for (const [name, file, line, caller, at] of tasks) {
      const truth = [
        [file, line],
        [caller, at],
      ];
      for (const [p, n] of truth)
        if (!read(p).split("\n")[n - 1]?.includes(name))
          throw Error("Invalid reference " + p + ":" + n);
      const matches = g.files.filter((f) => read(f).includes(name));
      const baselineTokens = encode(
        matches.map((f) => f + "\n" + read(f)).join("\n\n"),
      ).length;
      const grep = [];
      for (const f of matches) {
        const lines = read(f).split(/\r?\n/);
        for (const [i, l] of lines.entries())
          if (l.includes(name)) {
            const line = Math.max(1, i - 1),
              end = Math.min(lines.length, i + 3);
            grep.push({
              file: f,
              line,
              end,
              content: lines.slice(line - 1, end).join("\n"),
            });
          }
      }
      start = performance.now();
      const response = map.query("get_token_optimized_context", {
        task: name,
        budget: 800,
      });
      const ms = Math.round(performance.now() - start);
      const ctx = response.result;
      const measure = (spans) => {
        const hit = (p, n, s) => s.file === p && s.line <= n && s.end >= n;
        const recall =
          truth.filter(([p, n]) => spans.some((s) => hit(p, n, s))).length / 2;
        return {
          precision:
            spans.filter((s) => truth.some(([p, n]) => hit(p, n, s))).length /
            (spans.length || 1),
          recall,
          both: recall === 1,
        };
      };
      result.tasks.push({
        name,
        ms,
        baselineTokens,
        grepTokens: encode(JSON.stringify(grep)).length,
        grep: measure(grep),
        responseTokens: encode(JSON.stringify(response)).length,
        sourceTokens: ctx.tokens,
        baseline: measure(
          matches.map((file) => ({ file, line: 1, end: Infinity })),
        ),
        map: measure(ctx.spans),
        importHit: g.edges.some(
          (e) => e.kind === "imports" && e.file === caller && e.to === file,
        ),
        callerHit: g.edges.some(
          (e) =>
            e.kind === "calls" &&
            e.file === caller &&
            e.line === at &&
            g.symbols.some(
              (s) => s.file === file && s.line === line && s.id === e.to,
            ),
        ),
        impactHit: impact(g, file).tests.includes(test),
      });
    }
    for (const d of map.query("generate_documentation").result) {
      if (d.status !== "missing") throw Error("Expected source-only fixtures");
      fs.writeFileSync(path.join(dir, d.file), applyPatch("", d.patch));
    }
    result.docsConsistent = map
      .query("generate_documentation")
      .result.every((d) => d.status === "current");
    fs.appendFileSync(
      path.join(dir, tasks[0][1]),
      tasks[0][1].endsWith(".py")
        ? "\ndef extra_case(): pass\n"
        : "\nexport function extra_case() {}\n",
    );
    start = performance.now();
    const change = await map.refresh();
    result.incrementalMs = Math.round(performance.now() - start);
    result.reparsed = change.parsed;
    result.driftDetected =
      map.query("generate_documentation").result[0].status === "drift";
    result.processPeakKiB = process.resourceUsage().maxRSS;
    output.push(result);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
console.log(
  JSON.stringify(
    { node: process.version, platform: process.platform, output },
    null,
    2,
  ),
);

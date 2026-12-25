import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { openMap, createSession, impact, tools, repairFindings } from "../dist/index.js";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { applyPatch } from "diff";
import { encode } from "gpt-tokenizer";
function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "reknit-fixture-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  function put(file, code) {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), code);
  }
  put(
    "core.py",
    "class Parent: pass\nclass Child(Parent):\n def scale(self, value): return value\n\ndef transform(x):\n if x: return abs(x)\n return 0\n",
  );
  put(
    "pipeline.py",
    'from core import transform as apply\nimport numpy as np\nimport pandas as pd\nimport client\nvalues = np.zeros((2,3))\nbad = values.reshape(5)\nrows = pd.read_csv("input")\nresult = apply(rows)\nclient.send(result, old=True)\n',
  );
  put(
    "tests/test_pipeline.py",
    "from pipeline import result\nfrom core import transform\ndef test_normal(): assert transform(1)==1\n",
  );
  put(
    "main.ts",
    'import {helper as run} from "./utils.js";\nexport function work(x:string){return run(x)}',
  );
  put(
    "utils.ts",
    "export interface Input {x:string}\nexport type Count = number\nexport const helper=(s:string)=>s.length",
  );
  put("lib.js", "exports.inc=function(x){return x+1}");
  put("index.js", 'const inc=require("./lib").inc;\ninc(1)');
  return { root, put };
}
test("scoped symbols, references, flow, tests and inferred pipeline", async (t) => {
  const { root } = fixture(t),
    m = await openMap(root),
    g = m.graph;
  for (const kind of [
    "method",
    "type",
    "variable",
    "interface",
    "function",
    "class",
  ])
    assert.ok(
      g.symbols.some((s) => s.kind === kind),
      kind,
    );
  for (const kind of ["inherits", "controls", "reads", "tests", "consumes"])
    assert.ok(
      g.edges.some((e) => e.kind === kind),
      kind,
    );
  for (const [name, caller, line] of [
    ["transform", "pipeline.py", 8],
    ["helper", "main.ts", 2],
    ["inc", "index.js", 2],
  ]) {
    const target = g.symbols.find(
      (s) => s.name === name && s.kind === "function",
    ).id;
    assert.ok(
      m
        .query("get_callers", { target })
        .result.some((e) => e.file === caller && e.line === line),
      name,
    );
  }
  assert.ok(
    m
      .query("trace_data_flow", { target: "result" })
      .result.edges.some((e) => e.name === "rows"),
  );
  assert.deepEqual(impact(g, "core.py").tests, ["tests/test_pipeline.py"]);
  assert.ok(g.findings.some((f) => f.rule === "pipeline-shape"));
  assert.ok(
    m
      .query("detect_architecture_violations")
      .result.pipeline.some((s) => s.stage === "source"),
  );
  const checks = [
    {
      file: "pipeline.py",
      line: 9,
      symbol: "client.send",
      candidate: { reason: "unexpected_keyword", status: "Signature rejects" },
    },
  ];
  assert.equal(repairFindings(g, { checks })[0].line, 9);
  const response = m.query("get_symbol_context", {
    target: "transform",
    budget: 256,
  });
  const ctx = response.result;
  assert.match(ctx.content, /def transform/);
  assert.equal(encode(ctx.content).length, ctx.tokens);
  assert.ok(encode(JSON.stringify(response)).length <= 256);
  assert.equal(
    m.query("get_token_optimized_context", { task: "nonexistentzz" }).result
      .status,
    "insufficient",
  );
});
test("retrieval returns traceable structural context and lexical fallback under budget", async (t) => {
  const { root, put } = fixture(t);
  put("note.py", "raise ValueError('retrieval-only-marker')\n");
  const m = await openMap(root);
  const response = m.query("retrieve_context", {
    query: "who calls transform?",
    budget: 900,
  });
  const result = response.result;
  assert.equal(result.cache, "miss");
  assert.ok(result.snippets.some((snippet) => snippet.symbol === "transform"));
  assert.ok(result.edges.some((edge) => edge.kind === "calls"));
  assert.ok(result.tests.includes("tests/test_pipeline.py"));
  assert.ok(result.snippets.every((snippet) =>
    snippet.path && snippet.start_line >= 1 && snippet.end_line >= snippet.start_line &&
    snippet.content_hash.length === 64 && snippet.index_commit,
  ));
  assert.ok(result.used_tokens <= 900);
  const lexical = m.query("retrieve_context", {
    query: "unknownzz retrieval-only-marker",
    budget: 900,
  }).result;
  assert.ok(["high", "medium"].includes(lexical.confidence));
  assert.ok(lexical.warnings.some((warning) => /lexical fallback/i.test(warning)));
  const session = createSession(root);
  const first = await session.query("retrieve_context", { query: "transform", budget: 900 });
  const second = await session.query("retrieve_context", { query: "transform", budget: 900 });
  assert.equal(first.result.cache, "miss");
  assert.equal(second.result.cache, "hit");
  const different = await session.query("retrieve_context", { query: "retrieval-only-marker", budget: 900 });
  assert.equal(different.result.cache, "miss");
});
test("incremental changes, stale refusal, rename, git metadata and deletion", async (t) => {
  const { root, put } = fixture(t);
  put(".git/HEAD", "ref: refs/heads/main\n");
  put(".git/refs/heads/main", "a".repeat(40));
  const m = await openMap(root);
  assert.equal(m.overview().vcs.branch, "main");
  assert.equal((await openMap(root)).overview().parsed, 0);
  put("core.py", "def renamed(): pass\n");
  assert.throws(() => m.query("find_symbol", { target: "transform" }), /stale/);
  assert.equal((await m.refresh()).parsed, 1);
  assert.equal(
    m.query("find_symbol", { target: "transform" }).result.length,
    0,
  );
  fs.renameSync(path.join(root, "core.py"), path.join(root, "new.py"));
  fs.unlinkSync(path.join(root, "index.js"));
  const changes = (await m.refresh()).changes;
  assert.deepEqual(changes.renamed, [{ from: "core.py", to: "new.py" }]);
  assert.deepEqual(changes.deleted, ["index.js"]);
  assert.ok(
    m.graph.edges.some((e) => e.name === "core" && e.to === "external:core"),
  );
  const diff = m.impactDiff("--- a/core.py\n+++ b/new.py\n");
  assert.deepEqual(diff.changes[0].previous.tests, ["tests/test_pipeline.py"]);
  assert.equal(diff.changes[1].current.files[0], "new.py");
});
test("schema and dtype hints are evidence, never runtime verdicts", async (t) => {
  const { root, put } = fixture(t);
  put(
    "frame.py",
    'import pandas as pd\ndf = pd.DataFrame({"a":[1]})\nv = df["b"]\nw = df.astype("int17")\n',
  );
  const m = await openMap(root);
  const hints = m.graph.findings.filter(
    (f) => f.file === "frame.py" && f.rule.startsWith("pipeline"),
  );
  assert.deepEqual(
    hints.map((h) => h.line),
    [3, 4],
  );
  assert.ok(hints.every((h) => h.confidence === "inferred"));
});
test("ignored, secret and executable source; cycle and review-only docs", async (t) => {
  const { root, put } = fixture(t);
  put(".gitignore", "private/\n");
  put("private/run.py", "pass");
  put("nested/.gitignore", "*.js");
  put("nested/skip.js", "bad()");
  put("credentials.ts", "const key=123");
  put("a.py", "import b");
  put("b.py", "import a");
  put("no.js", 'throw new Error("MUST NOT RUN")');
  put("AGENTS.md", "Human content\n");
  const m = await openMap(root);
  assert.ok(m.graph.findings.some((f) => f.rule === "cycle"));
  assert.ok(!m.graph.files.some((f) => /private|credentials|skip/.test(f)));
  const proposed = m.query("generate_documentation").result[1];
  assert.equal(
    fs.readFileSync(path.join(root, "AGENTS.md"), "utf8"),
    "Human content\n",
  );
  put("AGENTS.md", applyPatch("Human content\n", proposed.patch));
  assert.equal(m.query("generate_documentation").result[1].status, "current");
});
test("real MCP client enumerates and invokes every tool", async (t) => {
  const { root } = fixture(t);
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [
      fileURLToPath(new URL("../dist/cli.js", import.meta.url)),
      "mcp",
      "--root",
      root,
    ],
  });
  const client = new Client({ name: "test", version: "1.0" });
  await client.connect(transport);
  try {
    assert.deepEqual(
      (await client.listTools()).tools.map((t) => t.name).sort(),
      [...tools].sort(),
    );
    for (const name of tools) {
      const response = await client.callTool({
        name,
        arguments: { target: "transform", task: "transform" },
      });
      assert.ok(!response.isError, JSON.stringify(response));
      assert.equal(JSON.parse(response.content[0].text).version, 1);
    }
  } finally {
    await client.close();
  }
});
test("cache falls back when the configured map home is not writable", async (t) => {
  const { root } = fixture(t);
  const blocked = path.join(root, "cache-file");
  fs.writeFileSync(blocked, "not a directory");
  const previous = process.env.REKNIT_MAP_HOME;
  process.env.REKNIT_MAP_HOME = blocked;
  t.after(() => {
    if (previous === undefined) delete process.env.REKNIT_MAP_HOME;
    else process.env.REKNIT_MAP_HOME = previous;
  });
  const map = await openMap(root);
  assert.equal(map.query("get_codebase_overview").version, 1);
});

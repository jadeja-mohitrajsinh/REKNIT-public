import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import {
  createMessageConnection,
  StreamMessageReader,
  StreamMessageWriter,
} from "vscode-languageserver/node.js";
import { createSession } from "../dist/index.js";
import { fileURLToPath, pathToFileURL } from "node:url";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
const cli = fileURLToPath(new URL("../dist/cli.js", import.meta.url));
function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "test agent "));
  const put = (f, s) => fs.writeFileSync(path.join(root, f), s);
  put("service.py", "def scale(x):\n return x * 2\n");
  put("test_service.py", "from service import scale\nassert scale(2) == 4\n");
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return { root, put };
}
test("session refreshes on edits, additions, moves, deletion and changed exclusions", async (t) => {
  const { root, put } = fixture(t),
    session = createSession(root);
  const brief = () =>
    session.query("get_edit_context", { target: "service.py:2", budget: 500 });
  const [a, b] = await Promise.all([brief(), brief()]);
  assert.deepEqual(a, b);
  assert.match(a.result.content, /return x \* 2/);
  assert.match(a.result.content, /assert scale/);
  assert.deepEqual(a.result.affectedTests, ["test_service.py"]);
  a.result.content = "mutated";
  assert.deepEqual(await brief(), b);
  put("service.py", "def scale(x):\n return x * 3\n");
  assert.match((await brief()).result.content, /return x \* 3/);
  put("new.py", "def added(): pass");
  const added = async () =>
    (await session.query("find_symbol", { target: "added" })).result;
  assert.equal((await added())[0].file, "new.py");
  fs.renameSync(path.join(root, "new.py"), path.join(root, "renamed.py"));
  assert.equal((await added())[0].file, "renamed.py");
  fs.unlinkSync(path.join(root, "renamed.py"));
  assert.deepEqual(await added(), []);
  put(".gitignore", "service.py\n");
  assert.equal((await brief()).result.status, "insufficient");
  put(".gitignore", "");
  assert.equal((await brief()).result.affectedTests.length, 1);
  put("AGENTS.md", "<!-- reknit-map:start -->");
  const docs = await session.query("generate_documentation");
  assert.equal(docs.result[1].status, "ambiguous markers");
});
test("line-based agent transport isolates malformed input and emits valid JSON", (t) => {
  const { root } = fixture(t);
  const launch = JSON.parse(
    execFileSync(process.execPath, [cli, "connect", "--root", root]),
  ).mcpServers["reknit-map"];
  assert.equal(launch.args[1], "mcp");
  const data = [
    "bad",
    JSON.stringify({
      id: 42,
      tool: "get_edit_context",
      arguments: { target: "service.py:2" },
    }),
  ].join("\n");
  const rows = execFileSync(launch.command, [cli, "serve", "--root", root], {
    input: data,
    encoding: "utf8",
  })
    .trim()
    .split("\n")
    .map((x) => JSON.parse(x));
  assert.ok(rows[0].error);
  assert.equal(rows[1].id, 42);
  assert.match(rows[1].result.content, /scale/);
});
test("CLI retrieval returns a verified, traceable use-case packet", (t) => {
  const { root } = fixture(t);
  const response = JSON.parse(
    execFileSync(
      process.execPath,
      [
        cli,
        "retrieve",
        "--query",
        "who calls scale?",
        "--tokens",
        "1200",
        "--root",
        root,
      ],
      { encoding: "utf8" },
    ),
  );
  const result = response.result;
  assert.equal(response.version, 1);
  assert.ok(response.revision);
  assert.equal(result.query, "who calls scale?");
  assert.ok(result.snippets.some((snippet) => snippet.symbol === "scale"));
  assert.ok(result.edges.some((edge) => edge.kind === "calls"));
  assert.ok(result.tests.includes("test_service.py"));
  assert.ok(result.snippets.every((snippet) =>
    snippet.path && snippet.start_line >= 1 && snippet.end_line >= snippet.start_line &&
    snippet.content_hash.length === 64 && snippet.index_commit,
  ));
  assert.ok(result.used_tokens <= 1200);
  assert.ok(result.latency_ms >= 0);
});
test(
  "LSP connects via generated config, navigates and defers unsaved files",
  { timeout: 18000 },
  async (t) => {
    const { root } = fixture(t);
    const config = JSON.parse(
      execFileSync(process.execPath, [
        cli,
        "connect",
        "--format",
        "lsp",
        "--root",
        root,
      ]),
    );
    const child = spawn(config.command, config.args, {
      stdio: ["pipe", "pipe", "inherit"],
    });
    const rpc = createMessageConnection(
      new StreamMessageReader(child.stdout),
      new StreamMessageWriter(child.stdin),
    );
    rpc.listen();
    try {
      const init = await rpc.sendRequest("initialize", {
        processId: null,
        rootUri: pathToFileURL(root).href,
        capabilities: {},
      });
      assert.ok(init.capabilities.definitionProvider);
      await rpc.sendNotification("initialized", {});
      const uri = pathToFileURL(path.join(root, "test_service.py")).href;
      const p = { textDocument: { uri }, position: { line: 1, character: 8 } };
      const find = () => rpc.sendRequest("textDocument/definition", p);
      const [def] = await find();
      assert.equal(path.relative(root, fileURLToPath(def.uri)), "service.py");
      assert.deepEqual(def.range.start, { line: 0, character: 4 });
      assert.ok(
        (
          await rpc.sendRequest("textDocument/references", {
            ...p,
            context: { includeDeclaration: false },
          })
        ).some((x) => x.range.start.line === 1),
      );
      assert.ok(
        (await rpc.sendRequest("workspace/symbol", { query: "scale" })).length,
      );
      await rpc.sendNotification("textDocument/didChange", {
        textDocument: { uri, version: 2 },
        contentChanges: [{ text: "" }],
      });
      assert.deepEqual(await find(), []);
      await rpc.sendNotification("textDocument/didSave", {
        textDocument: { uri },
      });
      assert.equal((await find()).length, 1);
      await rpc.sendRequest("shutdown");
      await rpc.sendNotification("exit");
    } finally {
      rpc.dispose();
      child.kill();
    }
  },
);

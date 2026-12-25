#!/usr/bin/env node
import fs from "node:fs";
import { fileURLToPath } from "node:url";
import { createSession } from "./index.js";
import { openMap, tools, repairFindings, type Tool } from "./index.js";
const args = process.argv.slice(2),
  cmd = args.shift() ?? "help";
const option = (k: string) => {
  const i = args.indexOf("--" + k);
  return i < 0 ? undefined : args[i + 1];
};
const root = option("root") ?? ".";
const print = (obj: unknown) => console.log(JSON.stringify(obj, null, 2));
async function main() {
  if (["help", "--help", "-h"].includes(cmd)) {
    console.log(
      "reknit-map index [--watch] | graph | visualize | analyze [--report FILE] | context --query TEXT [--budget N] | retrieve --query TEXT [--budget N] | brief FILE:LINE | impact PATH | impact --diff FILE | docs | connect [--format json|servers|toml|lsp] | mcp | lsp | serve | TOOL [TARGET]  [--root PATH]\n" +
        tools.join(", "),
    );
    return;
  }
  if (cmd === "mcp")
    return (await import("./mcp.js")).serveMcp(fs.realpathSync.native(root));
  if (cmd === "lsp")
    return (await import("./lsp.js")).listen(fs.realpathSync.native(root));
  if (cmd === "connect") {
    const format = option("format") ?? "json";
    const config = {
      command: process.execPath,
      args: [
        fileURLToPath(import.meta.url),
        format === "lsp" ? "lsp" : "mcp",
        "--root",
        fs.realpathSync.native(root),
      ],
    };
    if (format === "toml")
      return console.log(
        "[mcp_servers.reknit-map]\ncommand = " +
          JSON.stringify(config.command) +
          "\nargs = " +
          JSON.stringify(config.args),
      );
    if (format === "lsp") return print(config);
    if (!["json", "servers"].includes(format))
      throw Error("Unknown configuration format");
    return print({
      [format === "servers" ? "servers" : "mcpServers"]: {
        "reknit-map": config,
      },
    });
  }
  if (cmd === "serve") {
    const session = createSession(root);
    const { createInterface } = await import("node:readline");
    for await (const line of createInterface({
      input: process.stdin,
      crlfDelay: Infinity,
    })) {
      let id = null;
      try {
        const request = JSON.parse(line);
        id = request.id ?? null;
        if (!tools.includes(request.tool)) throw Error("Unknown tool");
        const response = await session.query(
          request.tool,
          request.arguments ?? {},
          request.refresh === true,
        );
        console.log(JSON.stringify({ id, ...response }));
      } catch (error) {
        console.log(
          JSON.stringify({ id, version: 1, error: (error as Error).message }),
        );
      }
    }
    return;
  }
  if (cmd === "brief" || cmd === "context" || cmd === "retrieve" || tools.includes(cmd as Tool)) {
    const tool =
      cmd === "brief"
        ? "get_edit_context"
        : cmd === "context"
          ? "get_token_optimized_context"
          : cmd === "retrieve"
            ? "retrieve_context"
          : (cmd as Tool);
    const session = createSession(root);
    const value = await session.query(tool, {
      task: option("task"),
      query: option("query"),
      target: args[0]?.startsWith("--") ? undefined : args[0],
      budget: Number(option("budget") ?? option("tokens") ?? (tool === "retrieve_context" ? 4000 : 1200)),
      depth: Number(option("depth") ?? 1),
      fullFile: args.includes("--full-file"),
      commit: option("commit"),
    });
    console.log(JSON.stringify(value));
    return;
  }
  const map = await openMap(root);
  if (cmd === "index") {
    print(map.overview());
    if (args.includes("--watch")) {
      let timer: NodeJS.Timeout,
        queue = Promise.resolve();
      fs.watch(map.root, { recursive: true }, () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          queue = queue
            .then(async () => print(await map.refresh()))
            .catch((e) => console.error(e.message));
        }, 250);
      });
    }
    return;
  }
  if (cmd === "visualize")
    return (await import("./visual.js")).visualize(map.graph);
  if (cmd === "graph") return print(map.graph);
  if (cmd === "impact" && option("diff"))
    return print(map.impactDiff(fs.readFileSync(option("diff")!, "utf8")));
  const aliases: Record<string, Tool> = {
    analyze: "detect_architecture_violations",
    impact: "analyze_change_impact",
    docs: "generate_documentation",
  };
  const tool = aliases[cmd] ?? (cmd as Tool);
  if (!tools.includes(tool))
    throw Error("Unknown command. Run reknit-map --help.");
  const report = option("report");
  const query = map.query(tool, {
    task: option("task"),
    query: option("query"),
    target: args[0]?.startsWith("--") ? undefined : args[0],
    budget: Number(option("budget") ?? option("tokens") ?? (tool === "retrieve_context" ? 4000 : 1200)),
    depth: Number(option("depth") ?? 1),
    fullFile: args.includes("--full-file"),
    commit: option("commit"),
  });
  if (report) {
    const data = JSON.parse(fs.readFileSync(report, "utf8"));
    return print({
      ...query,
      repair: repairFindings(map.graph, data.report ?? data),
    });
  }
  if (
    tool === "get_token_optimized_context" ||
    tool === "get_symbol_context" ||
    tool === "get_edit_context"
  )
    console.log(JSON.stringify(query));
  else print(query);
}
main().catch((e) => {
  console.error(e.message);
  process.exitCode = 1;
});

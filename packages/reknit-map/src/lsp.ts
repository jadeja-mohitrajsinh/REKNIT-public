import {
  createConnection,
  StreamMessageReader,
  StreamMessageWriter,
  TextDocumentSyncKind,
  SymbolKind,
} from "vscode-languageserver/node.js";
import { URI } from "vscode-uri";
import path from "node:path";
import { createSession } from "./index.js";
import type { Hit, Navigation } from "./navigate.js";

export function listen(root: string) {
  const server = createConnection(
    new StreamMessageReader(process.stdin),
    new StreamMessageWriter(process.stdout),
  );
  const session = createSession(root);
  const dirty = new Set<string>();
  const relative = (uri: string) =>
    path.relative(root, URI.parse(uri).fsPath).split(path.sep).join("/");
  const location = (hit: Hit) => {
    const start = { line: hit.line - 1, character: hit.column - 1 };
    return {
      uri: URI.file(path.join(root, hit.file)).toString(),
      range: {
        start,
        end: { ...start, character: start.character + hit.name.length },
      },
    };
  };
  const kinds = {
    function: SymbolKind.Function,
    method: SymbolKind.Method,
    class: SymbolKind.Class,
    interface: SymbolKind.Interface,
    variable: SymbolKind.Variable,
    type: SymbolKind.TypeParameter,
    parameter: SymbolKind.Variable,
  };
  async function find(query: Navigation) {
    if ("file" in query && dirty.has(query.file)) return [];
    return (await session.navigate(query)).filter((v) => !dirty.has(v.file));
  }
  const describe = (h: Hit) => ({
    name: h.name,
    kind: kinds[h.kind],
    location: location(h),
  });
  server.onInitialize(() => ({
    capabilities: {
      definitionProvider: true,
      referencesProvider: true,
      workspaceSymbolProvider: true,
      documentSymbolProvider: true,
      textDocumentSync: {
        openClose: true,
        change: TextDocumentSyncKind.Full,
        save: true,
      },
    },
  }));
  server.onDidChangeTextDocument((p) =>
    dirty.add(relative(p.textDocument.uri)),
  );
  server.onDidSaveTextDocument((p) =>
    dirty.delete(relative(p.textDocument.uri)),
  );
  server.onDidCloseTextDocument((p) =>
    dirty.delete(relative(p.textDocument.uri)),
  );
  server.onWorkspaceSymbol(async (p) =>
    (await find({ kind: "workspace", query: p.query })).map(describe),
  );
  server.onDocumentSymbol(async (p) =>
    (await find({ kind: "document", file: relative(p.textDocument.uri) })).map(
      describe,
    ),
  );
  server.onDefinition(async (p) =>
    (
      await find({
        kind: "definition",
        file: relative(p.textDocument.uri),
        line: p.position.line + 1,
        column: p.position.character + 1,
      })
    ).map(location),
  );
  server.onReferences(async (p) =>
    (
      await find({
        kind: "references",
        file: relative(p.textDocument.uri),
        line: p.position.line + 1,
        column: p.position.character + 1,
        includeDeclaration: p.context.includeDeclaration,
      })
    ).map(location),
  );
  server.listen();
}

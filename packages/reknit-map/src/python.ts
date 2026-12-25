import { Parser, Language, type Node } from "web-tree-sitter";
import { fileURLToPath } from "node:url";
import { define, unit, type Relation } from "./model.js";
let parser: Promise<Parser> | undefined;
async function init() {
  await Parser.init();
  const lang = await Language.load(
    fileURLToPath(
      import.meta.resolve("tree-sitter-wasms/out/tree-sitter-python.wasm"),
    ),
  );
  const p = new Parser();
  p.setLanguage(lang);
  return p;
}
const line = (n: Node) => n.startPosition.row + 1;
const col = (n: Node) => n.startPosition.column + 1;
const kids = (n: Node) => n.namedChildren.filter((x): x is Node => !!x);
export async function python(file: string, text: string) {
  const p = await (parser ??= init()),
    tree = p.parse(text);
  if (!tree) throw Error("Parser unavailable");
  const u = unit(file, text),
    classes = new Set<string>(),
    arrays = new Map<string, number>();
  const columns = new Map<string, Set<string>>();
  if (tree.rootNode.hasError) u.warnings.push("Incomplete Python syntax");
  function walk(n: Node, scope: string, flow?: string, control?: string) {
    const at = line(n),
      tag = n.type,
      field = (k: string) => n.childForFieldName(k);
    function ref(
      kind: Relation,
      name: string,
      from = scope,
      keywords?: string[],
    ) {
      u.refs.push({
        kind,
        name,
        scope,
        from,
        line: at,
        column: col(n),
        keywords,
      });
    }
    if (tag === "import_statement" || tag === "import_from_statement") {
      const mod = field("module_name")?.text;
      for (const item of n.childrenForFieldName("name")) {
        if (!item) continue;
        const name = item.childForFieldName("name")?.text ?? item.text;
        const alias = item.childForFieldName("alias")?.text;
        u.imports.push({
          module: mod ?? name,
          local: alias ?? (mod ? name : name.split(".")[0]),
          imported: mod ? name : "*",
          scope,
          line: line(item),
        });
      }
      if (n.text.includes("*")) u.warnings.push("Wildcard import at " + at);
      return;
    }
    if (tag === "class_definition" || tag === "function_definition") {
      const name = field("name"),
        body = field("body");
      if (!name || !body) return;
      const cls = tag === "class_definition";
      const id = define(
        u,
        name.text,
        cls ? "class" : classes.has(scope) ? "method" : "function",
        scope,
        at,
        col(name),
        n.endPosition.row + 1,
        !name.text.startsWith("_") && scope === file,
        body.text,
      );
      if (cls) classes.add(id);
      const bases = field("superclasses");
      if (bases) for (const base of kids(bases)) ref("inherits", base.text, id);
      const params = field("parameters");
      if (params)
        for (const arg of kids(params)) {
          const a =
            arg.childForFieldName("name") ??
            (arg.type === "identifier" ? arg : kids(arg)[0]);
          if (a?.type === "identifier")
            define(u, a.text, "parameter", id, line(a), col(a), line(a), false);
          const val = arg.childForFieldName("value");
          if (val) walk(val, scope);
        }
      walk(body, id);
      return;
    }
    if (tag === "assignment" || tag === "named_expression") {
      const target = field("left") ?? field("name"),
        value = field("right") ?? field("value");
      if (target?.type === "identifier") {
        const id = define(
          u,
          target.text,
          "variable",
          scope,
          at,
          col(target),
          n.endPosition.row + 1,
          scope === file && !target.text.startsWith("_"),
        );
        if (value) {
          const shape = value.text.match(
            /^(?:np|numpy)\.(?:ones|zeros|empty)\(\(([\d,\s]+)\)/,
          );
          const key = scope + ":" + target.text;
          if (shape)
            arrays.set(
              key,
              shape[1]
                .split(",")
                .filter((x) => x.trim())
                .map(Number)
                .reduce((a, b) => a * b, 1),
            );
          else arrays.delete(key);
          columns.delete(key);
          if (
            value.type === "call" &&
            /^(pd|pandas)\.DataFrame$/.test(
              value.childForFieldName("function")?.text ?? "",
            )
          ) {
            const args = value.childForFieldName("arguments");
            const dict = args && kids(args)[0];
            if (dict?.type === "dictionary" && kids(args!).length === 1) {
              const keys = kids(dict).map(
                (pair) =>
                  pair
                    .childForFieldName("key")
                    ?.text.match(/^['"](\w+)['"]$/)?.[1],
              );
              if (keys.every((k) => !!k))
                columns.set(key, new Set(keys as string[]));
            }
          }
          walk(value, scope, id, control);
        }
        return;
      }
    }
    if (tag === "subscript") {
      const key = scope + ":" + field("value")?.text;
      const table = columns.get(key),
        label = field("subscript")?.text.match(/^['"](\w+)['"]$/)?.[1];
      if (table && label) {
        if (n.parent?.childForFieldName("left")?.id === n.id) table.add(label);
        else if (!table.has(label))
          u.hints.push({
            line: at,
            message: "Possible unknown DataFrame column " + label,
          });
      }
    }
    if (tag === "call") {
      const fn = field("function"),
        args = field("arguments");
      if (!fn || !args) return;
      const name = fn.text;
      if (/^[\p{L}_][\p{L}\d_.]*$/u.test(name)) {
        const kw = kids(args)
          .filter((a) => a.type === "keyword_argument")
          .map((a) => a.childForFieldName("name")?.text ?? "");
        ref("calls", name, scope, kw);
        if (
          name.endsWith(".astype") &&
          /^\(['"](?:int|float|uint)\d+['"]\)$/.test(args.text) &&
          !/(?:int|uint)(?:8|16|32|64)|float(?:16|32|64|128)/.test(args.text)
        )
          u.hints.push({
            line: at,
            message: "Check numeric dtype spelling for " + name,
          });
        if (flow) ref("flows", name, flow);
        if (name.includes(".")) {
          ref("reads", name.split(".")[0]);
          if (flow) ref("flows", name.split(".")[0], flow);
        }
        if (control) ref("controls", name, control);
        const shape = arrays.get(scope + ":" + name.split(".")[0]);
        if (
          shape !== undefined &&
          name.endsWith(".reshape") &&
          /^\(\d+(,\s*\d+)*\)$/.test(args.text)
        ) {
          const size = args.text
            .slice(1, -1)
            .split(",")
            .map(Number)
            .reduce((a, b) => a * b, 1);
          if (shape !== size)
            u.hints.push({
              line: at,
              message: "Possible reshape size mismatch for " + name,
            });
        }
      } else {
        u.warnings.push("Dynamic call at " + at);
        walk(fn, scope, flow);
      }
      walk(args, scope, flow, control);
      return;
    }
    if (tag === "identifier") {
      if (
        n.parent?.type === "attribute" &&
        n.parent.childForFieldName("attribute")?.id === n.id
      )
        return;
      if (
        n.parent?.type === "keyword_argument" &&
        n.parent.childForFieldName("name")?.id === n.id
      )
        return;
      ref("reads", n.text);
      if (flow) ref("flows", n.text, flow);
      return;
    }
    if (
      [
        "if_statement",
        "for_statement",
        "while_statement",
        "try_statement",
        "match_statement",
      ].includes(tag)
    ) {
      const branch = file + ":" + at + ":" + tag;
      ref("controls", branch);
      control = branch;
    }
    if (tag === "return_statement") flow = scope;
    for (const child of kids(n)) walk(child, scope, flow, control);
  }
  try {
    walk(tree.rootNode, file);
    return u;
  } finally {
    tree.delete();
  }
}

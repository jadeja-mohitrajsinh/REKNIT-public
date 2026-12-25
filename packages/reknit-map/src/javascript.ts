import ts from "typescript";
import { define, unit, type Kind, type Relation } from "./model.js";

export function javascript(file: string, text: string) {
  const src = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  const u = unit(file, text);
  if (
    (src as ts.SourceFile & { parseDiagnostics?: unknown[] }).parseDiagnostics
      ?.length
  )
    u.warnings.push("Incomplete TypeScript/JavaScript syntax");
  const pos = (n: ts.Node) =>
    src.getLineAndCharacterOfPosition(n.getStart(src));
  const exported = (n: ts.Node) =>
    ts.canHaveModifiers(n) &&
    ts.getModifiers(n)?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword);
  const publicNames = new Set<string>();
  function walk(n: ts.Node, scope: string, flow?: string, control?: string) {
    const line = pos(n).line + 1,
      column = pos(n).character + 1;
    const ref = (kind: Relation, name: string, from = scope) =>
      u.refs.push({ kind, name, scope, from, line, column });
    const bind = (module: string, local = "", imported = "*") =>
      u.imports.push({ module, local, imported, line, scope });
    if (ts.isImportDeclaration(n) && ts.isStringLiteral(n.moduleSpecifier)) {
      const m = n.moduleSpecifier.text,
        c = n.importClause;
      if (!c) bind(m);
      if (c?.name) bind(m, c.name.text, "default");
      const b = c?.namedBindings;
      if (b && ts.isNamespaceImport(b)) bind(m, b.name.text);
      if (b && ts.isNamedImports(b))
        for (const e of b.elements)
          bind(m, e.name.text, e.propertyName?.text ?? e.name.text);
      return;
    }
    if (ts.isExportDeclaration(n)) {
      if (n.moduleSpecifier && ts.isStringLiteral(n.moduleSpecifier))
        bind(n.moduleSpecifier.text);
      if (n.exportClause && ts.isNamedExports(n.exportClause))
        for (const e of n.exportClause.elements)
          publicNames.add(e.propertyName?.text ?? e.name.text);
      return;
    }
    if (ts.isExportAssignment(n)) publicNames.add(n.expression.getText(src));
    if (
      ts.isBinaryExpression(n) &&
      n.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      /^(module\.)?exports\b/.test(n.left.getText(src))
    ) {
      if (ts.isObjectLiteralExpression(n.right))
        for (const x of n.right.properties)
          if (x.name) publicNames.add(x.name.getText(src));
      if (
        ts.isPropertyAccessExpression(n.left) &&
        (ts.isFunctionExpression(n.right) || ts.isArrowFunction(n.right))
      ) {
        const id = define(
          u,
          n.left.name.text,
          "function",
          scope,
          line,
          pos(n.left.name).character + 1,
          src.getLineAndCharacterOfPosition(n.end).line + 1,
          true,
          n.right.body.getText(src),
        );
        walk(n.right, id);
        return;
      }
      if (ts.isIdentifier(n.right)) publicNames.add(n.right.text);
    }
    const name = (n as ts.NamedDeclaration).name;
    let kind: Kind | undefined;
    if (ts.isFunctionDeclaration(n)) kind = "function";
    if (ts.isMethodDeclaration(n) || ts.isMethodSignature(n)) kind = "method";
    if (ts.isInterfaceDeclaration(n)) kind = "interface";
    if (ts.isClassDeclaration(n)) kind = "class";
    if (ts.isTypeAliasDeclaration(n) || ts.isEnumDeclaration(n)) kind = "type";
    if (ts.isParameter(n)) kind = "parameter";
    if (ts.isPropertyDeclaration(n) || ts.isPropertySignature(n))
      kind = "variable";
    if (ts.isVariableDeclaration(n))
      kind =
        n.initializer &&
        (ts.isArrowFunction(n.initializer) ||
          ts.isFunctionExpression(n.initializer))
          ? "function"
          : "variable";
    if (kind && name) {
      const out = !!(
        exported(n) ||
        (ts.isVariableDeclaration(n) && exported(n.parent.parent))
      );
      const body =
        (n as ts.FunctionDeclaration).body ??
        (ts.isVariableDeclaration(n) ? n.initializer : undefined);
      const id = define(
        u,
        name.getText(src),
        kind,
        scope,
        line,
        pos(name).character + 1,
        src.getLineAndCharacterOfPosition(n.end).line + 1,
        out,
        body?.getText(src),
      );
      if (ts.isClassDeclaration(n) || ts.isInterfaceDeclaration(n))
        for (const h of n.heritageClauses ?? [])
          for (const t of h.types)
            ref("inherits", t.expression.getText(src), id);
      const childScope = ["function", "method", "class", "interface"].includes(
        kind,
      )
        ? id
        : scope;
      n.forEachChild((c) => {
        if (c !== name)
          walk(
            c,
            childScope,
            kind === "variable" ? id : undefined,
            childScope === scope ? control : undefined,
          );
      });
      return;
    }
    if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
      const target = n.expression.getText(src);
      if (
        ["require", "import"].includes(target) &&
        n.arguments?.[0] &&
        ts.isStringLiteral(n.arguments[0])
      ) {
        if (
          ts.isPropertyAccessExpression(n.parent) &&
          ts.isVariableDeclaration(n.parent.parent)
        ) {
          bind(
            n.arguments[0].text,
            n.parent.parent.name.getText(src),
            n.parent.name.text,
          );
          return;
        }
        const decl = ts.isVariableDeclaration(n.parent)
          ? n.parent.name
          : undefined;
        if (decl && ts.isObjectBindingPattern(decl))
          for (const e of decl.elements)
            bind(
              n.arguments[0].text,
              e.name.getText(src),
              e.propertyName?.getText(src) ?? e.name.getText(src),
            );
        else bind(n.arguments[0].text, decl?.getText(src));
        return;
      }
      if (/^[\w$.]+$/.test(target)) {
        ref("calls", target);
        if (flow) ref("flows", target, flow);
        if (control) ref("controls", target, control);
      } else u.warnings.push("Dynamic call at " + line);
    }
    if (
      ts.isIdentifier(n) &&
      !(ts.isPropertyAccessExpression(n.parent) && n.parent.name === n)
    ) {
      ref("reads", n.text);
      if (flow) ref("flows", n.text, flow);
    }
    if (ts.isReturnStatement(n)) flow = scope;
    if (
      ts.isIfStatement(n) ||
      ts.isWhileStatement(n) ||
      ts.isForStatement(n) ||
      ts.isSwitchStatement(n)
    ) {
      control = file + ":" + line + ":" + ts.SyntaxKind[n.kind];
      ref("controls", control);
    }
    n.forEachChild((c) => {
      walk(c, scope, flow, control);
    });
  }
  walk(src, file);
  for (const s of u.symbols)
    if (s.parent === file && publicNames.has(s.name)) s.exported = true;
  return u;
}

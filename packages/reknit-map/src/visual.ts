import http from "node:http";
import { randomBytes } from "node:crypto";
import type { Graph } from "./model.js";

function draw(g: Graph) {
  const $ = (id: string) => document.getElementById(id)!;
  const input = $("search") as HTMLInputElement,
    select = $("level") as HTMLSelectElement;
  const symbols = new Map(g.symbols.map((s) => [s.id, s]));
  const file = (id: string) => symbols.get(id)?.file ?? id;
  const short = (id: string) => symbols.get(id)?.name ?? id.split("/").at(-1)!;
  const imports = g.edges.filter((e) => e.kind === "imports");
  const calls = g.edges.filter((e) => e.kind === "calls");
  const incoming = new Map<string, Set<string>>();
  for (const e of imports) {
    if (!incoming.has(e.to)) incoming.set(e.to, new Set());
    incoming.get(e.to)!.add(e.file);
  }
  $("metrics").textContent = [
    g.files.length + " files",
    g.symbols.length + " symbols",
    calls.length + " call sites",
  ].join("    /    ");
  $("rev").textContent = "Snapshot " + g.revision.slice(0, 10);
  let selected = "";
  function render() {
    const mode = select.value;
    const ids =
      mode === "Files"
        ? g.files
        : mode === "Dependencies"
          ? [...new Set(imports.map((e) => e.to))]
          : g.symbols
              .filter((s) => s.kind === "method" || s.kind === "function")
              .map((s) => s.id);
    const filtered = ids.filter((id) =>
      id.toLowerCase().includes(input.value.toLowerCase()),
    );
    if (!filtered.includes(selected)) selected = filtered[0] ?? "";
    const root = selected,
      focus = file(root),
      affected = new Set([focus]);
    for (const f of affected)
      for (const parent of incoming.get(f) ?? []) affected.add(parent);
    const edges = mode === "Functions" ? calls : imports;
    const neighbors = edges.filter((e) => e.to === root || e.from === root);
    $("title").textContent = short(root) || "No match";
    $("path").textContent = root;
    $("count").textContent = filtered.length + " results";
    function button(id: string, sub: string) {
      const b = document.createElement("button"),
        s = document.createElement("small");
      b.textContent = short(id);
      b.title = id;
      s.textContent = sub;
      b.append(s);
      if (id === root) b.className = "active";
      else if (affected.has(file(id))) b.className = "affected";
      b.onclick = () => {
        input.value = "";
        select.value = symbols.has(id)
          ? "Functions"
          : g.files.includes(id)
            ? "Files"
            : "Dependencies";
        selected = id;
        render();
      };
      return b;
    }
    $("list").replaceChildren(
      ...filtered.slice(0, 250).map((id) => button(id, id)),
    );
    $("impact").textContent =
      Math.max(0, affected.size - 1) + " potentially affected files";
    $("affected").replaceChildren(
      ...[...affected].slice(1, 31).map((f) => button(f, f)),
    );
    for (const side of ["in", "out"]) {
      const box = $(side);
      box.replaceChildren();
      for (const e of neighbors.filter((e) =>
        side === "in" ? e.to === root : e.from === root,
      )) {
        const id = side === "in" ? e.from : e.to;
        const b = button(id, e.file + ":" + e.line + " / " + e.confidence);
        if (id.startsWith("unknown:")) b.disabled = true;
        box.append(b);
      }
      if (!box.childElementCount) box.textContent = "No indexed edges";
    }
    $("center").replaceChildren(
      button(root, mode === "Functions" ? "Symbol" : "Module"),
    );
    $("evidence").textContent =
      neighbors
        .slice(0, 60)
        .map(
          (e) =>
            e.file +
            ":" +
            e.line +
            ":" +
            e.column +
            "   " +
            e.kind +
            "   " +
            e.name +
            "   [" +
            e.confidence +
            "]",
        )
        .join("\n") || "No direct evidence. Dynamic calls may be missing.";
  }
  input.oninput = render;
  select.onchange = render;
  render();
}
export function visualize(graph: Graph) {
  const key = randomBytes(24).toString("hex");
  const server = http.createServer((req, res) => {
    if (
      req.method !== "GET" ||
      req.url !== "/" + key ||
      req.headers.host !== address
    ) {
      res.writeHead(404);
      res.end();
      return;
    }
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy":
        "default-src 'none'; script-src 'nonce-" +
        key +
        "'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    });
    res.end(
      '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>REKNIT MAP</title><style>' +
        "*{box-sizing:border-box}body{margin:0;font:14px system-ui;color:#1d2130;background:#f5f6fa}header{background:#14151b;color:white;display:flex;gap:22px;padding:22px 4%;align-items:center;flex-wrap:wrap}b{font-size:20px;letter-spacing:-1px}em{color:#ff4352;font-style:normal}header small{margin-left:auto}main{display:grid;grid-template-columns:260px minmax(0,1fr);gap:24px;margin:28px 4%}aside,article{background:white;border:1px solid #dedfe6;border-radius:16px;padding:20px;min-width:0}input,select,button{width:100%;padding:12px;border:1px solid #d9dbe4;border-radius:9px;background:white;text-align:left;font:inherit;margin-bottom:7px;overflow-wrap:anywhere;color:inherit}button{cursor:pointer;font-weight:600;transition:background .15s}button:hover,.affected{background:#fff2ef;border-color:#eea7a7}.active{background:#232531;color:white}small{display:block;white-space:nowrap;text-overflow:ellipsis;overflow:hidden;font:11px monospace;color:#81869b;margin-top:6px}.active small{color:#ccc}#in,#out{max-height:360px;overflow:auto}#list{max-height:69vh;overflow:auto}#links{display:grid;grid-template-columns:1fr auto 1fr auto 1fr;align-items:center;gap:12px;background:radial-gradient(#d6d8e3 1px,transparent 1px) 0 0/16px 16px;padding:24px 0;color:#565b70}section{min-width:0}h1,p,pre{overflow-wrap:anywhere}pre{background:#181922;color:#e5e8f2;padding:20px;white-space:pre-wrap;line-height:1.8;border-radius:12px;max-height:300px;overflow:auto}#affected{display:grid;grid-template-columns:repeat(auto-fit,minmax(184px,1fr));gap:8px}@media(max-width:740px){main,#links{display:block}#in,#out{max-height:360px;overflow:auto}#list{max-height:165px}article{margin-top:14px}}</style>" +
        '<header><b>RE<em>K</em>NIT &nbsp; MAP</b><span id="metrics"></span><small id="rev"></small></header><main><aside><select id="level" aria-label="View"><option>Files</option><option>Functions</option><option>Dependencies</option></select><input id="search" aria-label="Search" placeholder="Search paths or symbols"><p id="count"></p><div id="list"></div></aside><article><small>LOCAL SNAPSHOT / CHANGE IMPACT</small><h1 id="title"></h1><p id="path"></p><div id="links"><section><h4>Incoming</h4><div id="in"></div></section>→<section id="center"></section>→<section><h4>Outgoing</h4><div id="out"></div></section></div><h3 id="impact"></h3><div id="affected"></div><h3>Source evidence</h3><pre id="evidence"></pre></article></main><script nonce="' +
        key +
        '">(' +
        draw.toString() +
        ")(" +
        JSON.stringify(graph).replaceAll("<", "\\u003c") +
        ")</script>",
    );
  });
  let address = "";
  server.listen(0, "127.0.0.1", () => {
    const addr = server.address() as { port: number };
    address = "127.0.0.1:" + addr.port;
    console.log("http://" + address + "/" + key);
  });
  return server;
}

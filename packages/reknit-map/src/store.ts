import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { DatabaseSync } from "node:sqlite";
import ignore, { type Ignore } from "ignore";
import { hash, type Graph, type Unit } from "./model.js";
import { link } from "./graph.js";

const code = /\.(py|[cm]?[jt]sx?)$/i;
const exclude =
  /^(?:\.|node_modules$|dist$|build$|coverage$|target$|vendor$|venv$|__pycache__$)|(?:^|[._-])(?:secrets?|credentials?|private[-_]?key|passwords?|tokens?|id_rsa|auth[-_]?keys?)(?:[._-]|$)|\.min\.js$/i;
function inside(root: string, file: string) {
  const p = path.join(root, file);
  try {
    if (
      path.relative(root, p).startsWith("..") ||
      fs.realpathSync.native(p) !== p ||
      !fs.lstatSync(p).isFile()
    )
      return;
    const stat = fs.statSync(p);
    if (stat.nlink === 1 && stat.size <= 1048576)
      return fs.readFileSync(p, "utf8");
  } catch {}
}
function git(root: string) {
  const head = inside(root, ".git/HEAD")?.trim();
  const ref = head?.match(/^ref: (refs\/heads\/[\w./-]+)$/)?.[1];
  const commit = ref
    ? (inside(root, ".git/" + ref)?.trim() ??
      inside(root, ".git/packed-refs")
        ?.split("\n")
        .find((s) => s.endsWith(" " + ref))
        ?.split(" ")[0])
    : head;
  return {
    branch: ref?.slice(11),
    commit: commit && /^[a-f0-9]{40,64}$/.test(commit) ? commit : undefined,
  };
}
function stamp(p: string) {
  const st = fs.lstatSync(p, { bigint: true, throwIfNoEntry: false });
  return st
    ? [st.dev, st.ino, st.size, st.ctimeNs, st.mtimeNs, st.mode, st.nlink].join(
        ":",
      )
    : "";
}
export function unchanged(root: string, state: Snapshot) {
  if (JSON.stringify(git(root)) !== JSON.stringify(state.vcs)) return false;
  for (const [p, previous] of state.stamps)
    if (stamp(p) !== previous) return false;
  return true;
}
function inventory(root: string) {
  const stamps = new Map<string, string>();
  function observe(file: string) {
    const p = path.join(root, file);
    stamps.set(p, stamp(p));
  }
  const sources = new Map<string, string>(),
    warnings: string[] = [];
  function walk(folder: string, rules: [string, Ignore][]) {
    observe(folder);
    observe(folder + ".gitignore");
    const patterns = inside(root, folder + ".gitignore");
    if (patterns) rules = [...rules, [folder, ignore().add(patterns)]];
    for (const entry of fs
      .readdirSync(path.join(root, folder), { withFileTypes: true })
      .sort((a, b) => (a.name < b.name ? -1 : 1))) {
      const file = folder + entry.name;
      if (
        entry.isSymbolicLink() ||
        exclude.test(entry.name) ||
        /[\x00-\x1f\\]/.test(entry.name)
      )
        continue;
      let skip = false;
      for (const [base, matcher] of rules) {
        const result = matcher.test(
          file.slice(base.length) + (entry.isDirectory() ? "/" : ""),
        );
        if (result.ignored) skip = true;
        if (result.unignored) skip = false;
      }
      if (skip) continue;
      if (entry.isDirectory()) {
        walk(file + "/", rules);
        continue;
      }
      if (!code.test(file) || !entry.isFile()) continue;
      observe(file);
      const text = inside(root, file);
      if (
        text === undefined ||
        text.includes("\0") ||
        text.includes("\ufffd") ||
        /-----BEGIN [\w ]*PRIVATE KEY-----|(?:api[_-]?key|password|secret|token)\s*[:=]\s*['"][^'"]{8,}['"]/i.test(
          text,
        )
      ) {
        warnings.push(
          "Excluded oversized, sensitive or unreadable source: " + file,
        );
        continue;
      }
      sources.set(file, text);
    }
  }
  observe(".git/info/exclude");
  const extra = inside(root, ".git/info/exclude");
  walk("", extra ? [["", ignore().add(extra)]] : []);
  const hashes = Object.fromEntries([...sources].map(([f, s]) => [f, hash(s)]));
  const vcs = git(root);
  return {
    sources,
    stamps,
    hashes,
    warnings,
    vcs,
    revision: hash(JSON.stringify([1, hashes, vcs, warnings])),
  };
}
export function storage(root: string) {
  const preferred = process.env.REKNIT_MAP_HOME
    ? path.resolve(process.env.REKNIT_MAP_HOME)
    : path.join(os.homedir(), ".reknit-map");
  const fallback = path.join(os.tmpdir(), "reknit-map");
  const filename = "v1-" + hash(root) + ".sqlite";
  let lastError: unknown;
  for (const dir of [...new Set([preferred, fallback])]) {
    let db: DatabaseSync | undefined;
    try {
      fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
      db = new DatabaseSync(path.join(dir, filename));
      db.exec(
        "BEGIN IMMEDIATE;CREATE TABLE IF NOT EXISTS __reknit_write_probe(x INTEGER);DROP TABLE __reknit_write_probe;COMMIT",
      );
      db.exec(
        "PRAGMA busy_timeout=5000;CREATE TABLE IF NOT EXISTS units_v1(file TEXT PRIMARY KEY,digest TEXT,data TEXT); CREATE TABLE IF NOT EXISTS snapshot_v1(rev TEXT PRIMARY KEY,data TEXT)",
      );
      return db;
    } catch (error) {
      lastError = error;
      try {
        db?.close();
      } catch {}
    }
  }
  throw lastError instanceof Error
    ? lastError
    : Error("Unable to create the REKNIT MAP cache.");
}
export function previous(root: string, revision: string): Graph | undefined {
  const db = storage(root);
  try {
    const row = db
      .prepare(
        "SELECT data FROM snapshot_v1 WHERE rev<>? ORDER BY rowid DESC LIMIT 1",
      )
      .get(revision);
    return row ? JSON.parse(String(row.data)) : undefined;
  } finally {
    db.close();
  }
}
export type Snapshot = Awaited<ReturnType<typeof refresh>>;
export function checkFresh(root: string, revision: string) {
  if (inventory(root).revision !== revision)
    throw Error("Index is stale. Refresh before requesting context.");
}
export async function refresh(root: string, db: DatabaseSync) {
  const start = performance.now();
  const { sources, hashes, warnings, vcs, revision, stamps } = inventory(root);
  const prior = db
    .prepare("SELECT rev,data FROM snapshot_v1 ORDER BY rowid DESC LIMIT 1")
    .get();
  if (prior?.rev === revision) {
    const graph: Graph = JSON.parse(String(prior.data));
    for (const row of db
      .prepare(
        "SELECT file, json_extract(data,'$.warnings') AS messages FROM units_v1 WHERE instr(data,'\"warnings\":[]')=0 ORDER BY file",
      )
      .all()) {
      for (const msg of JSON.parse(String(row.messages)))
        warnings.push(row.file + ": " + msg);
    }
    return {
      graph,
      stamps,
      sources,
      warnings,
      vcs,
      parsed: 0,
      ms: Math.round(performance.now() - start),
      changes: {
        added: [] as string[],
        modified: [] as string[],
        deleted: [] as string[],
        renamed: [] as { from: string; to: string }[],
      },
    };
  }
  const old = new Map(
    db
      .prepare("SELECT file,digest FROM units_v1")
      .all()
      .map((r) => [String(r.file), String(r.digest)]),
  );
  const added: string[] = [],
    modified: string[] = [],
    renamed: { from: string; to: string }[] = [];
  const deleted = [...old.keys()].filter((f) => !sources.has(f));
  const units: Unit[] = [],
    changed: Unit[] = [];
  const load = db.prepare("SELECT data FROM units_v1 WHERE file=?");
  for (const [file, text] of sources) {
    let u: Unit;
    if (old.get(file) === hashes[file])
      u = JSON.parse(String(load.get(file)!.data));
    else {
      if (old.has(file)) modified.push(file);
      else {
        const idx = deleted.findIndex((f) => old.get(f) === hashes[file]);
        if (idx >= 0)
          renamed.push({ from: deleted.splice(idx, 1)[0], to: file });
        else added.push(file);
      }
      try {
        u = file.endsWith(".py")
          ? await (await import("./python.js")).python(file, text)
          : (await import("./javascript.js")).javascript(file, text);
      } catch {
        throw Error(
          "Unable to parse " + file + " safely. Index was not committed.",
        );
      }
      changed.push(u);
    }
    units.push(u);
    for (const w of u.warnings) warnings.push(file + ": " + w);
  }
  const changes = { added, modified, deleted, renamed };
  const graph = link(units, revision);
  {
    db.exec("BEGIN IMMEDIATE");
    try {
      if (
        db
          .prepare("SELECT rev FROM snapshot_v1 ORDER BY rowid DESC LIMIT 1")
          .get()?.rev !== prior?.rev
      )
        throw Error("Concurrent update. Retry indexing.");
      const remove = db.prepare("DELETE FROM units_v1 WHERE file=?");
      for (const f of old.keys()) if (!sources.has(f)) remove.run(f);
      const save = db.prepare("INSERT OR REPLACE INTO units_v1 VALUES(?,?,?)");
      for (const u of changed) save.run(u.file, u.hash, JSON.stringify(u));
      db.prepare("INSERT OR REPLACE INTO snapshot_v1 VALUES(?,?)").run(
        revision,
        JSON.stringify(graph),
      );
      db.exec(
        "DELETE FROM snapshot_v1 WHERE rowid NOT IN (SELECT rowid FROM snapshot_v1 ORDER BY rowid DESC LIMIT 2);COMMIT",
      );
    } catch (e) {
      db.exec("ROLLBACK");
      throw e;
    }
  }
  return {
    graph,
    stamps,
    sources,
    changes,
    warnings,
    vcs,
    parsed: changed.length,
    ms: Math.round(performance.now() - start),
  };
}
export function readDoc(root: string, name: "AGENTS.md" | "ARCHITECTURE.md") {
  const text = inside(root, name);
  if (text === undefined && fs.existsSync(path.join(root, name)))
    throw Error("Cannot safely read " + name);
  return text ?? "";
}

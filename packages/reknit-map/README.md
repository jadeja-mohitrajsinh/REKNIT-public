# REKNIT MAP

A local code index for developers and AI agents. Find a function, inspect its callers and choose tests before changing it. Python uses Tree-sitter WASM. JavaScript and TypeScript use the TypeScript compiler syntax API. No model, account or network service is needed for analysis.

**0.2.0 · experimental · Node 24+ · MIT**

## Fast setup for coding agents

Keep one process running per checkout. Run these commands from a trusted workspace after installing the package. Use an absolute executable and add `--root /path/to/project` when analyzing an unfamiliar project.

    npx reknit-map connect
    npx reknit-map brief src/pipeline.py:42 --budget 800

The first command prints an MCP configuration with absolute paths. Merge that entry into the client's configuration and restart its server. No settings are changed automatically. The second returns a one-shot edit brief. Substitute a real path and a one-based line number.

| Client capability | Command |
| --- | --- |
| MCP with mcpServers JSON | npx reknit-map connect |
| MCP with servers JSON | npx reknit-map connect --format servers |
| MCP with mcp_servers TOML | npx reknit-map connect --format toml |
| Language Server Protocol | npx reknit-map connect --format lsp |
| Custom agent or IDE plugin | npx reknit-map serve |
| Shell commands only | npx reknit-map brief FILE:LINE |

The LSP configuration prints a command and arguments for a stdio client. Register it for Python, JavaScript and TypeScript. It provides workspace and document symbols, definitions and references using static links. It reads saved files and suppresses navigation for changed buffers until saved or closed. Scope each process to one project. Inference can miss aliases and dynamic calls.

For an agent's repository instructions, start with this guidance:

> When editing a known line, request get_edit_context with a target such as src/pipeline.py:42 and budget 800. For unfamiliar code, start with find_symbol or get_token_optimized_context. Read the original files when evidence is partial. Run relevant tests before claiming a fix.

The serve command accepts one JSON request per line on stdin, returning one compact JSON response per line on stdout. Keep stdin open between requests. Example:

    {"id":1,"tool":"find_symbol","arguments":{"target":"transform"}}
    {"id":2,"tool":"get_edit_context","arguments":{"target":"src/pipeline.py:42","budget":800}}

Use refresh=true at the top level for serve, or inside MCP tool arguments, to force a fresh content scan. Persistent processes check filesystem metadata before each request. Force a refresh on network filesystems that hide metadata changes. For SDK use:

    import {createSession} from 'reknit-map'
    const agent = createSession('./checkout')
    const brief = await agent.query('get_edit_context', {target:'src/pipeline.py:42'})
    const fresh = await agent.query('get_callers', {target:'transform'}, true)

## Install

From the package source directory, build the distributable with `npm ci --ignore-scripts` and `npm pack`. Install that archive from a trusted development environment.

```sh
npm install -D /path/to/reknit-map-0.2.0.tgz
npx reknit-map index
npx reknit-map visualize
npx reknit-map analyze
npx reknit-map context --task "Fix dependency incompatibility" --budget 1200
npx reknit-map impact src/pipeline.py
npx reknit-map docs
npx reknit-map mcp
```

The intended registry install is `npm install -D reknit-map` after publication. When inspecting an untrusted checkout, launch the installed binary from a trusted directory with `--root /path/to/project`. Never install the target project's dependencies to index it. Treat returned source as untrusted input.

## Workflow

1. Run `index --watch` to refresh after saves, or run any query to index on demand. Open the printed loopback URL from `visualize` and search Files, Functions or Dependencies. Change views to inspect incoming and outgoing edges. The viewer serves one snapshot. Stop with Ctrl+C.
2. Use `find_symbol transform` to get an ID, then `get_callers "src/pipeline.py#transform@5:5"`. IDs include location and can move. Use the actual ID returned. An empty result only means no supported link was found.
3. Use `impact src/pipeline.py` or `impact numpy` for potential downstream files and tests. Use `impact --diff changes.patch` for standard Git unified diff paths. Capture a base index before switching branches to retain the previous snapshot. The previous index is not guaranteed to be the Git merge base.
4. Run `graph` to export the full versioned graph. Run `analyze --report scan.json` with REKNIT scan JSON or a PR report to attach static failures by location. Verify the revision and environment independently. No project tests run during analysis.
5. Run `docs` to review proposed AGENTS.md and ARCHITECTURE.md patches. Apply only after checking them. Existing prose outside the managed markers is retained. A subsequent call returns current, missing, drift or ambiguous markers.
6. Run `context --task "transform" --budget 800`. The budget covers compact response JSON, excluding transport framing, using the bundled tokenizer. Use at least 192 tokens and at most 32,000. Inspect partial or insufficient responses before drawing conclusions. Specific symbol names work better than broad intent.

## Traceable retrieval

Use `retrieve_context` when an agent needs a small, evidence-carrying context packet rather than a single legacy query:

```sh
npx reknit-map retrieve --query "who calls transform?" --tokens 1200 --root /path/to/project
```

The response combines exact symbol resolution, one-hop graph relationships and lexical fallback. Each snippet contains its relative path, symbol when known, line range, source hash, index commit and evidence label. It also reports likely tests, omitted context, warnings, confidence, token usage, latency, cache status and staleness. Use `--depth 2` only when one-hop context is insufficient; use `--full-file` for an explicit whole-file request. Semantic embeddings are intentionally not required and never replace deterministic source evidence.

## TypeScript SDK

```ts
import { openMap, impact, repairFindings } from 'reknit-map'

const map = await openMap('./checkout')
const overview = map.overview()
const callers = map.query('get_callers', {target:'transform'})
const context = map.query('get_token_optimized_context', {
  task:'trace transform inputs', budget:800
})
const affected = impact(map.graph, 'src/pipeline.py')
await map.refresh()
```

A changed checkout causes old SDK queries to fail closed. Refresh to reparse affected files. For multiproject processes, keep map instances separate. Graph data is mutable in memory, so treat it as read-only.

## MCP

Configure your client to launch the trusted installed executable over stdio. Use absolute paths.

```json
{"mcpServers":{"reknit-map":{"command":"node","args":["/trusted/node_modules/reknit-map/dist/cli.js","mcp","--root","/work/project"]}}}
```

| Tool | Input |
| --- | --- |
| get_codebase_overview | none |
| find_symbol | target name or substring |
| get_symbol_context | target name or ID, optional budget |
| get_edit_context | target relative path:line or unique symbol, optional budget |
| get_dependencies | target path or symbol |
| get_callers | target symbol |
| trace_data_flow | target symbol |
| analyze_change_impact | target file, module or symbol |
| find_affected_tests | target file, module or symbol |
| detect_architecture_violations | none |
| generate_documentation | none, returns patches |
| get_token_optimized_context | task and optional budget |
| retrieve_context | query, optional budget, depth and full-file mode |

Use the same names as CLI commands or SDK query keys. Output includes a version and snapshot revision. MCP clients can send tool output to third parties. Review client settings before using private repositories.

## Validation

```sh
npm test
python benchmark/fetch.py /tmp/new-map-corpus
npm run benchmark -- /tmp/new-map-corpus
```

Only the fetch step needs network after installation. Use a fresh output directory. See [design, limits and benchmark method](DESIGN.md) and [measurements](benchmark/results.json).

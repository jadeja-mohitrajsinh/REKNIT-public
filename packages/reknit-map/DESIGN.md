# Architecture and evaluation

## Agent session timings for 0.2.0

The old MCP handler opened SQLite, loaded file facts and checked source contents again for each tool. MCP, JSON Lines, LSP and createSession now share the same session implementation. Each process owns a workspace snapshot, serializes requests and checks source, directory, ignore and Git metadata before serving a response. A change invalidates the response cache. Documentation and overview answers are recomputed. Other requests reuse up to 64 answers of at most 64,000 serialized characters each, returned as isolated copies. This is a metadata heuristic. If external tools preserve timestamps and inode data, force refresh. Full SDK openMap queries still check file content. Saved-file navigation does not update unsaved buffers.

One run on Windows, Node 24.22.3, using the pinned source corpus and populated disk caches. Each server answered six repetitions of find_symbol, get_callers, get_token_optimized_context, analyze_change_impact and get_dependencies for a single symbol. Warm median excludes the first five calls. Total elapsed includes connection and 30 calls. The SHA-256 digests of the five serialized response bodies matched across versions and repetitions for every project.

| Project | Warm 0.1.0 | Warm 0.2.0 | Total 0.1.0 | Total 0.2.0 |
| --- | ---: | ---: | ---: | ---: |
| Flask | 95.41 ms | 2.51 ms | 3854 ms | 917 ms |
| Express | 117.52 ms | 2.83 ms | 4989 ms | 826 ms |
| Ky | 31.95 ms | 1.48 ms | 2006 ms | 709 ms |

See [raw session measurements](benchmark/session-results.json). Reproduce with node benchmark/session.js ROOT SYMBOL OLD_CLI_JS NEW_CLI_JS. Results characterize repeated cached requests. They do not measure cold indexing, novel prompts, agent editing speed or latency after large changes.

## Storage and execution

The CLI, TypeScript API, viewer and MCP server share one parser and graph implementation. A versioned SQLite database under ~/.reknit-map is keyed by the real root path. It stores the current per-file facts and two linked graph snapshots. No raw source bodies are stored intentionally, but filenames, identifiers, imports, hashes and relationships are sensitive metadata. The database is local and unencrypted. Close running clients and remove the corresponding cache file to purge it. MCP arguments cannot select the root. Visualization uses a random loopback path, no remote assets and a nonce-restricted script.

Each refresh hashes admitted UTF-8 source, reads Git HEAD and loose or packed branch refs where present, reuses unchanged parser results and rebuilds links on changed snapshots. Byte-identical moves are paired by hash. Edited moves appear as deletion and addition. Parsing is incremental. Discovery, stale checks and relinking can still be linear in the repository size. A transaction protects the persistent index. No project compiler configuration, hooks, imports or tests execute. The viewer is a snapshot, not a live monitor.

The walker applies nested .gitignore files and root .git/info/exclude, skips hidden paths, symlinks, multiply linked files, common generated directories, sensitive filenames, some credential patterns, invalid text and files over 1 MiB. It does not consult global Git excludes or follow linked-worktree .git pointers. Ignore rules are conservative even for tracked files. Detection is heuristic. Do not point an agent at a checkout containing secrets. Do not use concurrently changing untrusted filesystems as a security boundary.

## Evidence model

- Units hold source-relative paths, SHA-256 digests, one-based lines and parser columns. Graph IDs are snapshot-local. The SQLite cache and JSON formats are versioned independently.
- Syntax means a construct was directly observed. Resolved denotes an unambiguous local syntactic binding. Inferred edges use module paths, imports, method or naming conventions. Unknown means lookup failed. No label proves runtime dispatch.
- Flows point from a result to a potential input. Control edges summarize guarded calls and branches. These are partial static relationships, not SSA or path-complete control flow. Whole-program types, decorators, reflection, aliases, namespace packages, dynamic access, default exports, re-exports, complex destructuring and interprocedural data flow can be incomplete. TS path mappings and bundler plugins are not loaded.
- File impact follows reverse import and reference edges. Affected tests are candidates. Architecture checks use import back edges, test boundaries, exact whitespace-normalized bodies over 89 characters, possible unused definitions and fan-in/out thresholds of 6/10. They are review hints. The current docs describe module roles, exports and imports, not business intent.
- Python ML hints recognize selected call names, literal DataFrame column keys, simple numeric casts and literal NumPy reshapes. These cannot establish actual data schemas, training correctness or model accuracy. Repair evidence is imported, not generated by executing third-party code. An adapter match is provisional and does not verify the checkout hash.
- Ranking uses exact identifiers, split name and path terms, call relationships and one hop of neighbors. Budgeted answers include excerpts and test candidates. Find returns up to 100 symbols, caller/dependency queries up to 250 edges. Flow traversal is bounded. Use graph export for deeper inspection.

## Original 0.1.0 navigation experiment

The fixture manifest pins three public commits. Each task asks for one named definition and one specified call site. We verified the referenced lines in the sources. This is a development set used during ranking improvements. No held-out accuracy, time saved by humans or successful LLM patch rate is established.

One Windows run, Node 24.22.3. Token counts use gpt-tokenizer over full matching file text plus paths, compact JSON windows of two lines either side of every literal match, and the complete compact MAP response at an 800-token cap per query. Precision counts returned units touching a required line divided by returned units. A unit is a file, window or excerpt respectively, so larger units have an advantage. Recall is the fraction of the two required lines returned. These metrics measure deterministic evidence retrieval. Reading the evidence or solving a bug was not simulated.

| Six lookups | Tokens | Mean precision | Recall | Both required locations |
| --- | ---: | ---: | ---: | ---: |
| Whole matching files | 68,778 | 90.0% | 100% | 6/6 |
| Short search windows | 1,819 | 52.2% | 100% | 6/6 |
| MAP | 1,963 | 83.3% | 100% | 6/6 |

MAP used 97.1% fewer tokens than full matching files and 7.9% more than the search windows. Use search when you only need a literal match. MAP adds persistent call, dependency and test navigation.

| Project | Cold open | One-file refresh | Files reparsed |
| --- | ---: | ---: | ---: |
| Flask | 433 ms | 189 ms | 1 |
| Express | 452 ms | 239 ms | 1 |
| Ky | 142 ms | 61 ms | 1 |

The sequential process peaked at 301,736 KiB RSS including parsers, baselines and tokenization. Cold open uses an empty per-root database but the same Node process. Retrieval took 18–70 ms in that process. All six sampled import links and caller edges matched. All six expected test links were present, with three distinct module/test pairs. These are positive-only file reachability probes. No test suite was executed, so false-positive rates and true behavioral impact are unknown. Generated patches applied cleanly in the three temporary copies, and adding a public function triggered documentation drift in each.

To extend the benchmark, add pinned fixtures with independently reviewed definition and caller lines. Measure negative cases and agent task completion separately. The harness copies source-only snapshots to temporary folders, changes a single file there and deletes only that temporary copy.

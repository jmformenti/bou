# CLAUDE.md

`bou`: permanent plain-text memory of conversations with coding agents. Usage is in
`README.md`.

## Conventions

- Everything in this repository is in English: code, messages and docs.
- Python ≥ 3.12 with uv; standard library only, except for the `mcp` SDK and the
  optional `semantic` extra, which only `semantic.py` imports.
- One module per agent in `src/bou/agents/`: it reads `raw/` and returns `Conversation`.
- `text/` depends only on `raw/`: `bou build --all` must produce the same files.
- Never modify or delete anything in `raw/`, nor the agents' originals.
- Tests use synthetic data, never real transcripts: they may contain secrets. This is a
  public repository.
- Before calling a change done: `uv run pytest`.

## Architecture

`raw/` (originals) → `text/` (Markdown) → `index.db` (SQLite FTS5). `wiki/` holds optional summaries
written by agents (searchable, in git, backed up). `notes/` is the other
source of truth. The CLI and the MCP server share the same search (`index.py`).
`src/bou/skills/bou/` (installed with `bou skill`) is for agents without MCP: keep it in step with `INSTRUCTIONS` in `mcp_server.py` and the CLI.

- **Sources**: `raw/<agent>/<origin>/.source` notes which folder it is a copy of. `bou` writes it, and it
  decides where that folder is copied next time, whatever the order in `[sources.<agent>] folders`.
  `<origin>` starts with the machine's name (`config.machine_name`): never the network's host name, which changes on
  macOS with each network and would copy everything again.
- **Claude Code**: one JSONL per session, one record per content block. What the person
  wrote is mixed with system notices: see `agents/claude.py:clean_user`.
- **Codex**: the user's text follows `## My request for Codex:`; titles are in
  `session_index.jsonl`.
- **Copilot**: `session-state/<id>/events.jsonl`. The SDK writes there too, so automated runs mix
  with real conversations: that is what `[sources] skip` is for. It applies in `build.py`, never to `raw/`.
- **OpenCode**: one SQLite database for everything. Each session is exported, rows untouched, to
  `raw/opencode/<origin>/export/`. Read `session_message` first and `message`/`part` only if it is
  empty: after the migration only the new tables grow. Not imported from containers.
- **Antigravity, `.db`**: protobuf without a schema; read `brain/<id>/.system_generated/logs/
  transcript_full.jsonl` instead. Titles, folders and parents are in `conversation_summaries.db`.
- **Antigravity, `.pb`**: the files look encrypted, but the app's own language server opens
  them in `--standalone` mode. We run it with `bwrap`, offline and on a copy, and store the
  result in `raw/antigravity/<origin>/export/` (like OpenCode's `export/`, not verbatim). Each response carries only one slice: page with `stepOffset` and check against
  `numTotalSteps` (`startIndex` is silently ignored).
- **Containers**: `docker diff` and the mounts tell where to look; `docker cp` reads the
  files without starting the container.
- **Backup** (`backup.py`): restic repository committed to git as plain files. Never run
  `prune`: rewriting packs would make the git history grow for nothing.
- **Wiki** (`wiki.py`): the agent gets a temporary copy and never touches the data folder; `bou`
  checks the result and commits it. `state.json` remembers the turns processed per conversation.
- **File names** come from the session's *first* title, so they survive title changes.
- **Ranking**: best chunk per conversation, scaled by how many query words it has. Words of
  8+ letters lose the last 3, to match across languages. Adding up several chunks was
  measured and ranked worse.
- **Settings** (`config.py`): a mistake turns off only what it affects, kept in `Config.errors`; nothing but a data
  folder that cannot be found may stop the import. Features are off by default, sources on.
- **`bou run`** (`run.py`): cron starts it every ten minutes; each task is due after its period minus that tick
  (`config.TICK`), retried within the hour after a failure, and skipped quietly while not ready. One lock for
  everything: a run that finds another one going exits without a word. `health.py` gathers what is wrong.
- **Search by meaning** (`semantic.py`): `[semantic] enabled` is the switch; vectors.db holds the data. Vectors are keyed by
  a hash of the model and the text, so they survive an index rebuild. Its results are merged with the ones by
  words by rank, not by score. The q4 ONNX model is deliberate: the int8 one is faster but strays
  from the original and ranked clearly worse. Searches ask a shared process
  for the query's vector (a Unix socket in `$XDG_RUNTIME_DIR`, or in a private folder of the temporary one when the path would be too long
  for a socket, as on macOS; started on demand, stops when idle) and
  load their own model only if it fails: several agent sessions would otherwise hold one copy each.

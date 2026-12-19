# CLAUDE.md

`bou`: permanent plain-text memory of conversations with coding agents and of the user's documents. Usage is in
`README.md`.

## Conventions

- Everything in this repository is in English: code, messages and docs.
- Python ≥ 3.12 with uv; standard library only, except for the `mcp` SDK and the
  optional `semantic` extra, which only `semantic.py` imports.
- One module per agent in `src/bou/agents/`: it reads `raw/` and returns `Conversation`.
- `text/` depends only on `raw/` and on the folder sources: `bou build --all` must produce the same files from them.
  Folder sources are read in place, never copied, so their documents follow the originals (deleted included).
- Never modify or delete anything in `raw/`, nor the agents' originals.
- Tests use synthetic data, never real transcripts: they may contain secrets. This is a
  public repository.
- Before calling a change done: `uv run pytest`.

## Releases

A change is not delivered until it is released: merging to `main` publishes nothing. To release:

1. A commit of its own, `chore: release X.Y.Z`, that only raises `version` in `pyproject.toml` and runs `uv lock`
   (breaking changes raise the minor version while below 1.0).
2. `git tag vX.Y.Z && git push origin main vX.Y.Z`. The `publish` workflow builds and tests it, then waits for the
   person to approve the `pypi` environment on GitHub: never approve it yourself.
3. Once approved, check that the version is on PyPI and that the GitHub release `vX.Y.Z` exists with its notes.

## Architecture

`raw/` (copies of the agents' folders) and the folder sources → `text/` (Markdown) → `index.db` (SQLite FTS5). `wiki/` holds optional summaries
written by agents (searchable, in git, backed up). `notes/` is the other
source of truth. The CLI and the MCP server share the same search (`index.py`).
`src/bou/skills/bou/` (installed with `bou skill`) is for agents without MCP: keep it in step with `INSTRUCTIONS` in `mcp_server.py` and the CLI.

- **Sources** (`[sources.<name>]`, with `type` and one `path`): nothing is implicit; `bou init` writes the first ones.
  An agent's folder is copied to `raw/<agent>/<machine>/<absolute path>/` (`copies.py`); the `.source` file there
  marks where a copy starts and which folder it is. Copies from before that layout (`raw/<agent>/<name>/`, some
  without `.source`) are found as they are. The machine is `config.machine_name`: never the network's host name,
  which changes on macOS with each network and would copy everything again. The index keeps the folder (`source`);
  the source's name is looked up in the settings when showing or filtering, so renaming one needs no rebuild.
- **Folder sources** (`folders.py`): `.md`, `.markdown` and `.txt`, rendered to `text/folder/<source>/…` with
  `redact()`, so that every reader (search, show, wiki) still reads only `text/`. A missing folder keeps its text.
- **Projects** (`[projects.<name>] paths`): path patterns, matched by whole folder names (`config.matches`). A
  conversation belongs by the folder where it was opened, a document by its file, a note by its `project` or by
  naming it. Worked out when searching, never stored. `-p` and `-s` take only names from the settings.
- **Claude Code**: one JSONL per session, one record per content block. What the person
  wrote is mixed with system notices: see `agents/claude.py:clean_user`.
- **Codex**: the user's text follows `## My request for Codex:`; titles are in
  `session_index.jsonl`.
- **Copilot**: `session-state/<id>/events.jsonl`. The SDK writes there too, so automated runs mix
  with real conversations: that is what a source's `ignore` is for. It applies in `build.py`, never to `raw/`.
- **OpenCode**: one SQLite database for everything. Each session is exported, rows untouched, to
  `export/` in its copy. Read `session_message` first and `message`/`part` only if it is
  empty: after the migration only the new tables grow.
- **Antigravity, `.db`**: protobuf without a schema; read `brain/<id>/.system_generated/logs/
  transcript_full.jsonl` instead. Titles, folders and parents are in `conversation_summaries.db`.
- **Antigravity, `.pb`**: the files look encrypted, but the app's own language server opens
  them in `--standalone` mode. We run it with `bwrap`, offline and on a copy, and store the
  result in `export/` in its copy (like OpenCode's, not verbatim). Each response carries only one slice: page with `stepOffset` and check against
  `numTotalSteps` (`startIndex` is silently ignored).
- **Containers** are not read: the agent's folder must be mounted on the host and added as a source. Old copies
  (`raw/<agent>/docker-<name>/`) are still converted.
- **Backup** (`backup.py`): restic repository committed to git as plain files. Never run
  `prune`: rewriting packs would make the git history grow for nothing.
- **Wiki** (`wiki.py`): for projects with `wiki = true`. The agent gets a temporary copy of the pages and the new
  conversations, notes and documents, never the code, and never touches the data folder; `bou` checks the result and
  commits it. `state.json` remembers the turns processed per conversation, and a hash of each note and document.
- **File names** come from the session's *first* title, so they survive title changes.
- **Ranking**: best chunk per conversation, scaled by how many query words it has. Words of
  8+ letters lose the last 3, to match across languages. Adding up several chunks was
  measured and ranked worse.
- **Settings** (`config.py`): a mistake turns off only what it affects, kept in `Config.errors`; nothing but a data
  folder that cannot be found may stop the import. Features are off by default; there are no default sources.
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

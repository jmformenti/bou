# CLAUDE.md

`bou`: permanent plain-text memory of conversations with coding agents. Usage is in
`README.md`.

## Conventions

- Everything in this repository is in English: code, messages and docs.
- Python ≥ 3.12 with uv; standard library only, except for the `mcp` SDK.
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

- **Claude Code**: one JSONL per session, one record per content block. What the person
  wrote is mixed with system notices: see `agents/claude.py:clean_user`.
- **Codex**: the user's text follows `## My request for Codex:`; titles are in
  `session_index.jsonl`.
- **Antigravity**: the `.pb` files look encrypted, but the app's own language server opens
  them in `--standalone` mode. We run it with `bwrap`, offline and on a copy, and store the
  result in `raw/antigravity/<origin>/export/`, the only part of `raw/` that is not
  verbatim. Each response carries only one slice: page with `stepOffset` and check against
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

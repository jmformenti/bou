# bou

Permanent, local, plain-text memory of your conversations with coding agents.

Agents forget, and some delete their own history: Claude Code removes transcripts
after 30 days by default. `bou` copies the originals, converts them to Markdown and
makes them searchable, from the terminal and from the agents themselves over MCP.

- **Sources:** Claude Code, Codex and Antigravity, on the host and inside Docker
  containers (even stopped ones).
- **Nothing leaves your machine:** no server, no embeddings, no external service.
- **Plain files:** Markdown you can open with any editor. The index is disposable.

## Requirements

- Linux, Python 3.12+ and [uv](https://docs.astral.sh/uv/).
- Docker, only to import from containers.
- `bwrap` (bubblewrap) and the Antigravity app, only to convert its conversations.

## Install

```bash
git clone https://github.com/jmformenti/bou && cd bou
uv tool install --editable .
mkdir ~/bou && bou init ~/bou                               # where the data will live
bou sync                                                    # first copy
claude mcp add --scope user bou -- ~/.local/bin/bou mcp     # register it in Claude Code
```

For other agents, add a stdio MCP server with command `~/.local/bin/bou` and argument `mcp`.

Keep it up to date with cron:

```
39 * * * * $HOME/.local/bin/bou sync >> $HOME/bou/sync.log 2>&1
```

Set `"cleanupPeriodDays": 365` in `~/.claude/settings.json` so that Claude Code keeps
its transcripts for longer.

## Usage

| Command | What it does |
|---|---|
| `bou search duplicate detection -p my-app` | search (`"in quotes"` = exact phrase; also `-a`, `--since`, `-n`, `--json`) |
| `bou show 4059f0e5` | show a conversation (`--start`, `--lines`) |
| `bou add "text" -t "title"` | save a note to `notes/inbox/` |
| `bou status` | counts, last import and errors |
| `bou sync` | `import` + `build` + commit the notes |
| `bou build --all` | rebuild all of `text/` from `raw/` |

The id is the last 8 characters of the agent's session id. `-p` matches any part of the
folder where the session was opened.

Search matches words, not meaning. It ignores accents and word endings; if nothing comes
up, try a synonym or another language.

Over MCP, agents get `search`, `show` and `remember` (save a note).

## Data

```
~/bou/
  raw/       originals, read-only; nothing is ever deleted
  text/      Markdown generated from raw/ (do not edit it: it gets regenerated)
  notes/     your own notes, in a local git repository
  index.db   search index (safe to delete; `bou build` recreates it)
```

What gets into `text/`: your messages, the agent's replies, one line per tool call and
the output of failed calls (up to 1,500 characters). Reasoning, other tool output, system
notices and subagent transcripts stay in `raw/` only. When Claude Code has already deleted
a transcript, the prompts left in its `history.jsonl` are kept and marked `partial: true`.

Settings live in `~/.config/bou/config.toml`:

```toml
home = "~/bou"

[folders]   # optional: replaces an agent's default folders
claude-code = ["~/.claude", "~/.claude-work"]
```

## Privacy

- **`raw/` contains any credential that appeared in a conversation**, unencrypted. Keep the
  data folder private and never publish it.
- In `text/`, credentials are replaced with `[SECRET:type]`. The filter knows common token
  formats and assignments (`password=…`); it cannot spot a password written without context.
- Every agent that has the MCP server can search all projects.
- `bou` is not a backup: it keeps a single copy on your disk.

## Forgetting a conversation

There is no command for this, on purpose. By hand, with the session id that
`bou show <id>` prints:

1. Delete the original (e.g. `~/.claude/projects/*/<id>.jsonl` and the `<id>/` folder);
   otherwise the next import brings it back.
2. Delete it from `raw/`, including `raw/.versions/`: `find ~/bou/raw -path '*<id>*'`.
   For Antigravity, that covers the export and the `brain/` folder too.
3. For Claude Code, also remove its lines from both `history.jsonl` files (the original
   and the one in `raw/`); otherwise the prompts remain.
4. Run `bou build`.

## Development

```bash
uv run pytest
```

## License

[MIT](LICENSE)

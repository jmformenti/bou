# bou

Permanent, local, plain-text memory of your conversations with coding agents.

Agents forget, and some delete their own history after a few weeks. `bou` copies the originals, converts them to Markdown and
makes them searchable, from the terminal and from the agents themselves over MCP.

- **Sources:** Claude Code, Codex, Antigravity, GitHub Copilot (CLI and SDK) and OpenCode, on the host
  and inside Docker containers (even stopped ones; not OpenCode).
- **Nothing leaves your machine:** no server and no external service.
- **Any agent can use it:** through a standard MCP server or the command line.
- **Plain files:** Markdown you can open with any editor. The index is disposable.

## Requirements

- Linux or macOS, Python 3.12+ and [uv](https://docs.astral.sh/uv/).
- Docker, only to import from containers.
- [restic](https://restic.net) 0.14+, only for the optional encrypted backup.
- Claude Code, only for the optional wiki: `bou wiki` uses it to write the pages.
- Linux, `bwrap` (bubblewrap) and the Antigravity app, only to convert its old `.pb` conversations.

## Install

```bash
uv tool install bou-memory                                  # or 'bou-memory[semantic]', see below
bou run                                                     # first copy, into ~/.local/share/bou
```

The package is called `bou-memory`; the command it installs is `bou`. Upgrade with `uv tool upgrade bou-memory`.

To keep the data somewhere else, for example on another disk, run `bou init /that/folder` before.

Then register `bou` in each agent that should search the memory, as a stdio MCP server with
command `~/.local/bin/bou` and argument `mcp`. For example:

| Agent | How |
|---|---|
| Claude Code | `claude mcp add --scope user bou -- ~/.local/bin/bou mcp` |
| Codex | `codex mcp add bou -- ~/.local/bin/bou mcp` |
| Others | in their MCP settings: `{"mcpServers": {"bou": {"command": "/home/you/.local/bin/bou", "args": ["mcp"]}}}` |

If an agent does not have MCP, use the skill that comes with it instead: it teaches the agent to search
with the `bou` command, so it needs permission to run `bou search` and `bou show` in the terminal.
`bou skill` links it into the agent's skills folder:

| Agent | How |
|---|---|
| Antigravity | `bou skill ~/.gemini/config/skills` |
| Claude Code | `bou skill ~/.claude/skills` |
| Others | any agent that reads `SKILL.md` files: `bou skill` with its own skills folder (`bou skill` alone prints where the skill is) |

Use one or the other, not both: they do the same.

Keep it up to date with one line in cron. Every ten minutes, `bou run` does whatever is due according to
the settings (see below), and nothing else:

```
*/10 * * * * $HOME/.local/bin/bou run
```

It writes what it did to `bou.log` in the data folder, only when there was something to do.

`bou` can only copy what is still there, so check how long each agent keeps its conversations
(as of December 2026):

| Agent | Keeps them | What to do |
|---|---|---|
| Claude Code | 30 days by default (no limit for sessions from Claude Desktop, since 2.1.248) | set, for example, `"cleanupPeriodDays": 365` in `~/.claude/settings.json` |
| Codex | until you delete them | nothing |
| Antigravity | all of them since the app 2.35 and the CLI 1.5.15 (November 2026); before, the 500 most recent | keep `bou run` in cron; see the note below |

**Antigravity:** the CLI and the recent versions of the app save a plain transcript of each
conversation, which is what `bou` converts. Old `.pb` conversations need the app itself (tested
with 1.23, on Linux). `bou status` tells you if there are any that cannot be converted.

## Usage

| Command | What it does |
|---|---|
| `bou search -p my-app --since 2026-01-31` | no words: list the conversations active since that day |
| `bou search duplicate detection -p my-app` | search (`"in quotes"` = exact phrase; also `-a`, `-s`, `--since`, `-n`, `--json`) |
| `bou show 4059f0e5` | show a conversation (`--start`, `--lines`) |
| `bou add "text" -t "title"` | save a note to `notes/inbox/` |
| `bou status` | counts, last import and errors |
| `bou run` | whatever is due: import, build, backup, vectors and wiki, as the settings say (for cron) |
| `bou wiki update my-app` | update the wiki pages of a project (see below) |
| `bou wiki tidy my-app` | split, merge and trim its pages, without adding anything |
| `bou backup` | encrypted snapshot, pushed to git, now |
| `bou embed` | compute the missing vectors of the search by meaning, now |
| `bou build --all` | rebuild all of `text/` from `raw/` |

The id is the last 8 characters of the agent's session id. `-p` matches any part of the
folder where the session was opened.

`-s` (`--source`) keeps only what was copied from one of the agent's folders, the one shown in brackets in
the results: `-s ~/.claude`, `-s ~/.claude-work` or, from a container, `-s docker-web:~/.claude`.

Search matches words, not meaning, unless you turn on the search by meaning. It ignores accents
and word endings; if nothing comes up, try a synonym or another language.

Over MCP, agents get `search`, `show` and `remember` (save a note).

## Data

```
~/.local/share/bou/
  raw/       originals, read-only; nothing is ever deleted
  text/      Markdown generated from raw/ (do not edit it: it gets regenerated)
  notes/     your own notes, in a local git repository
  wiki/      optional: pages written by an agent that sum up conversations, in the same repository
  index.db   search index (safe to delete; `bou build` recreates it)
  vectors.db optional: search by meaning (safe to delete; `bou embed` recreates it)
  bou.log    what `bou run` did
```

What gets into `text/`: your messages, the agent's replies, one line per tool call and
the output of failed calls (up to 1,500 characters). Reasoning, other tool output, system
notices and subagent transcripts stay in `raw/` only. Antigravity's browser recordings and
screenshots are not copied at all. When a transcript was deleted before `bou` could copy it
but its prompts remain (in Claude Code's `history.jsonl`), they are kept and marked
`partial: true`.

## Settings

Everything `bou` does is in `~/.config/bou/config.toml`. Without the file it copies, converts and searches by words.
The features are off until you turn them on; the sources are on until you turn them off:

```toml
home = "~/.local/share/bou"           # the default
machine = "laptop"                    # the name of raw/<agent>/<machine>; by default this computer's

[sources]
every = "1h"                          # how often to import and convert; the default
containers = true                     # also look inside Docker containers; the default
skip = ["*/eval/*"]                   # sessions opened in these folders go to raw/, but are not searchable

[sources.codex]                       # replaces an agent's default folders
folders = ["~/.codex", "~/.codex-work"]   # also: claude-code, antigravity, copilot, opencode

[backup]                              # see Backup
enabled = true
repo = "/mnt/other-disk/bou-backup"

[wiki]                                # see Wiki
enabled = true
projects = ["my-app"]

[semantic]                            # see Search by meaning
enabled = true

[aliases]                             # projects whose folder has, or had, another name
my-app = ["old-name", "prototype"]
```

`machine` is only needed when the computer's name changes on its own, for example inside a container: each new
name would copy everything again. By default it is the name set in the system's settings (`LocalHostName` on
macOS, `/etc/hostname` on Linux), not the one the network gives it.

Times are minutes, hours or days: `"30m"`, `"1h"`, `"7d"`, never less than ten minutes. A change applies
the next time `bou` runs. `bou status` shows what is on, what is ready and when each part runs next.

A mistake in the file never stops the import: it turns off what it affects, and `bou status` and every
search say what is wrong. Only a data folder that cannot be found stops everything.

`bou` only knows the folder where each session was opened, and `-p` matches any part of it.
For the projects listed in `[aliases]`, `-p my-app` and the wiki match whole names instead:
a folder called `my-app`, `old-name` or `prototype`, or the word `my-app` in the title. It
applies when searching, so you can change it at any time without rebuilding anything.

## Search by meaning

Optional. It also finds conversations that say the same thing in other words or in another language. It runs on the
processor, without a GPU or a server. Install the extra and turn it on:

```bash
uv tool install --reinstall 'bou-memory[semantic]'         # from a clone: uv tool install --editable '.[semantic]'
```

```toml
[semantic]
enabled = true
```

The next `bou run` downloads a model (Qwen3-Embedding-0.6B, about 925 MB, into `~/.cache/bou`) and reads
every conversation: some 25 minutes for 260 conversations on a 12-core desktop. After that it only computes
what is new, right after each import. `bou embed` does the same at once.

While it is on, `bou search` and the MCP server merge the results by words and by meaning:

- Text in quotes is still searched literally, by words only.
- There are always results, even if none is really about what you asked.
- If the model or the libraries are missing, it searches by words and tells you.
- All searches share one copy of the model (about 1.3 GB of memory): the first one starts a process that keeps it
  loaded, which takes a couple of seconds, and the process stops by itself after ten minutes without searches. It
  needs no setup: it is `bou` itself, and only you can talk to it. If it cannot start, each search loads its own copy.

Restart your agents after turning it on or off. Turned off, `vectors.db` can be deleted.

## Wiki

`wiki/` is an optional layer on top of the conversations: short pages per topic, with the date and
the conversation behind each statement, for the projects you list:

```toml
[wiki]
enabled = true
projects = ["my-app"]
update = "7d"                 # take in new conversations; the default
tidy = "30d"                  # split, merge and trim the pages; the default
max_usd = 5                   # limit per run, in API prices; the default
[wiki.code]
my-app = "~/projects/my-app"  # optional: lets it check statements against the main branch
```

`bou run` starts the pages of a new project and keeps them up to date. `bou wiki update my-app` and
`bou wiki tidy my-app` do it at once.

**This is the one part that depends on Claude Code:** `bou` runs it without a screen to write the
pages, which uses your plan or API credit. The pages are plain Markdown, and every agent can
search and read them. Everything else in `bou` works without it.

Nothing runs if nothing is new. Each run takes up to 250 KB of sources, oldest first, and skips
conversations active in the last 24 hours. The agent works on a copy, with no terminal, network
or MCP, and the result is one commit that you can review with `git show` or undo with `git
revert`. Updates tend to add more than they remove, hence the tidy-up: a separate run that splits,
merges and trims pages, and adds nothing. It does nothing if no page has changed since the last one.

**Do review it:** it can take a proposal for a decision. The rules it follows are in
`wiki/AGENTS.md`, and you can edit them.

## Privacy

- **`raw/` contains any credential that appeared in a conversation**, unencrypted. Keep the
  data folder private and never publish it.
- In `text/`, credentials are replaced with `[SECRET:type]`. The filter knows common token
  formats and assignments (`password=…`); it cannot spot a password written without context.
- Every agent that has the MCP server can search all projects.
- Without the backup below, there is a single copy of everything on your disk.

## Backup

Optional. `raw/`, `notes/` and `wiki/` are saved, encrypted with restic, to a private git repository:

```toml
[backup]
enabled = true
repo = "/mnt/other-disk/bou-backup"             # required; never inside the data folder
every = "1d"                                    # the default; at least "1h"
password_file = "~/.config/bou/backup-password"  # the default
exclude = ["raw/antigravity"]                   # optional, restic patterns
```

```bash
(umask 077; openssl rand -hex 24 > ~/.config/bou/backup-password)
bou backup
git -C /mnt/other-disk/bou-backup remote add origin git@github.com:you/private-repo.git
bou backup
```

**Keep a copy of the password somewhere else:** without it the backup cannot be read.
Cron needs to be able to push without asking, e.g. with a deploy key for that repository.
Searches warn you if there has been no backup for three times its period (at least three days).
Old snapshots are never removed, so the repository only grows.

To turn it off, set `enabled = false`: `bou run` stops taking snapshots and searches stop warning about
them. What was already saved stays where it is.

To restore on a new machine:

```bash
git clone git@github.com:you/private-repo.git backup
mkdir ~/bou && restic -r backup restore latest --target ~/bou    # asks for the password
bou init ~/bou && bou build
```

## Forgetting a conversation

There is no command for this, on purpose. By hand, with the session id that
`bou show <id>` prints:

1. Delete the original from the agent's own folder (e.g. `~/.codex/sessions/**/*<id>.jsonl`, or
   `~/.claude/projects/*/<id>.jsonl` and the `<id>/` folder); otherwise the next import brings
   it back.
2. Delete it from `raw/`, including `raw/.versions/`: `find ~/.local/share/bou/raw -path '*<id>*'`.
   For Antigravity, that covers the export and the `brain/` folder too.
3. For Claude Code, also remove its lines from both `history.jsonl` files (the original
   and the one in `raw/`); otherwise the prompts remain.
4. Run `bou build`.

Backup snapshots still contain it: to remove it from there too, start a new backup
repository and delete the old one.

## Development

```bash
git clone https://github.com/jmformenti/bou && cd bou
uv tool install --editable .                                # the bou command runs this copy
uv run pytest
```

To publish a release: raise `version` in `pyproject.toml`, commit, then `git tag v0.1.0 && git push --tags`.
The `publish` workflow builds it, tests it, uploads it to PyPI once you approve it in the `pypi` environment,
and creates the GitHub release with the commits since the previous tag.

## License

[MIT](LICENSE)

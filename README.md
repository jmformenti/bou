# bou

Permanent, local, plain-text memory of your conversations with coding agents.

Agents forget, and some delete their own history after a few weeks. `bou` copies the originals, converts them to Markdown and
makes them searchable, from the terminal and from the agents themselves over MCP.

- **Sources:** the folders of Claude Code, Codex, Antigravity, GitHub Copilot (CLI and SDK) and OpenCode,
  and folders of your own Markdown or text documents.
- **Projects:** group conversations and documents from any source, to search them together and to write a wiki.
- **Nothing leaves your machine:** no server and no external service.
- **Any agent can use it:** through a standard MCP server or the command line.
- **Plain files:** Markdown you can open with any editor. The index is disposable.

## Requirements

- Linux or macOS, Python 3.12+ and [uv](https://docs.astral.sh/uv/).
- [restic](https://restic.net) 0.14+, only for the optional encrypted backup.
- Claude Code, only for the optional wiki: `bou wiki` uses it to write the pages.
- Linux, `bwrap` (bubblewrap) and the Antigravity app, only to convert its old `.pb` conversations.

## Install

```bash
uv tool install bou-memory                                  # or 'bou-memory[semantic]', see below
bou init                                                    # data in ~/.local/share/bou; settings with the agents found
bou run                                                     # first copy
```

The package is called `bou-memory`; the command it installs is `bou`. Upgrade with `uv tool upgrade bou-memory`.

`bou init` looks for the agents' folders where they usually are and writes them to the settings as sources; check
them and add what it could not guess (see [Settings](#settings)). To keep the data somewhere else, for example on
another disk, use `bou init /that/folder`. If the settings already exist, it leaves them alone and only shows the
agents' folders that are missing from them.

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
| `bou search -p my-app --since 2026-01-31` | no words: list what was active since that day |
| `bou search duplicate detection -p my-app` | search (`"in quotes"` = exact phrase; also `-a`, `-s`, `--since`, `-n`, `--json`) |
| `bou show 4059f0e5` | show a conversation or a document (`--start`, `--lines`) |
| `bou add "text" -t "title" -p my-app` | save a note to `notes/inbox/` (`-p`: the project it is about, optional) |
| `bou status` | sources, counts, last import and errors |
| `bou projects` | what each project holds, and the conversations in no project, with suggestions |
| `bou run` | whatever is due: import, build, backup, vectors and wiki, as the settings say (for cron) |
| `bou wiki update my-app` | update the wiki pages of a project (see below) |
| `bou wiki tidy my-app` | split, merge and trim its pages, without adding anything |
| `bou backup` | encrypted snapshot, pushed to git, now |
| `bou embed` | compute the missing vectors of the search by meaning, now |
| `bou build --all` | rebuild all of `text/` |

The id of a conversation is the last 8 characters of the agent's session id; the id of a document is the name of
its source and its path in the folder, e.g. `notes/2026/plan`.

`-p` (`--project`) and `-s` (`--source`) take the name of a project or a source in the settings, the one shown in
brackets in the results. A name that does not exist is an error that lists the ones that do.

Search matches words, not meaning, unless you turn on the search by meaning. It ignores accents
and word endings; if nothing comes up, try a synonym or another language.

Over MCP, agents get `search`, `show` and `remember` (save a note, optionally with its project).

## Data

```
~/.local/share/bou/
  raw/       copies of the agents' folders, read-only; nothing is ever deleted
  text/      Markdown generated from raw/ and from the folder sources (do not edit it: it gets regenerated)
  notes/     your own notes, in a local git repository
  wiki/      optional: pages written by an agent that sum up conversations, in the same repository
  index.db   search index (safe to delete; `bou build` recreates it)
  vectors.db optional: search by meaning (safe to delete; `bou embed` recreates it)
  bou.log    what `bou run` did
```

Each agent's folder is copied to `raw/<agent>/<machine>/<the folder's path>/`. Folder sources are not copied:
their documents are read where they are, so a document you delete or move also leaves the memory.

What gets into `text/` from a conversation: your messages, the agent's replies, one line per tool call and
the output of failed calls (up to 1,500 characters). Reasoning, other tool output, system
notices and subagent transcripts stay in `raw/` only. Antigravity's browser recordings and
screenshots are not copied at all. When a transcript was deleted before `bou` could copy it
but its prompts remain (in Claude Code's `history.jsonl`), they are kept and marked
`partial: true`.

## Settings

Everything `bou` does is in `~/.config/bou/config.toml`, and nothing is implicit: `bou` reads only the sources
listed there, and the features are off until you turn them on. `bou init` writes a first version.

```toml
home = "~/.local/share/bou"           # the default
machine = "laptop"                    # the name of raw/<agent>/<machine>; by default this computer's

[sources]
every = "1h"                          # how often to import and convert; the default

[sources.claude]                      # a name of your choice
type = "claude-code"                  # claude-code, codex, antigravity, copilot, opencode or folder
path = "~/.claude"

[sources.claude-work]
type = "claude-code"
path = "~/.claude-work"
ignore = ["~/projects/*/eval"]        # sessions opened there are copied, but not searchable

[sources.apunts]
type = "folder"                       # Markdown and text documents, read where they are
path = "~/Documents/apunts"
ignore = ["~/Documents/apunts/drafts"]

[projects.my-app]                     # a name of your choice
paths = ["~/projects/my-app", "~/projects/*/my-app", "/workspaces/my-app"]
wiki = true                           # optional: see Wiki

[backup]                              # see Backup
enabled = true
repo = "/mnt/other-disk/bou-backup"

[semantic]                            # see Search by meaning
enabled = true
```

**Sources** are where the memory comes from: one folder each, of an agent or of your documents. Two sources
cannot share a folder. A folder source takes `.md`, `.markdown` and `.txt` files up to 1 MB, and leaves out
hidden files and folders.

**Projects** are optional: they group what belongs together, from any source, for `-p` and for the wiki. A
conversation belongs to a project if it was opened in one of its `paths` or in a folder inside them, and a
document if it is in one of them. `*` stands for one folder level, or part of a name; a path matches whole folder
names, so `~/projects/shop` does not hold `~/projects/shopping`. A project can share paths with another, and what
is in no project can still be searched. Notes belong to the project they were saved with (`bou add -p`) or, without
one, to the project they mention by name. `bou projects` shows the folders of the conversations in no project,
with settings you can paste.

Conversations in containers are not read: mount the agent's folder of the container on the computer and add it as
a source. Their paths are the ones inside the container, such as `/workspaces/my-app`: add those to the project.

`machine` is only needed when the computer's name changes on its own, for example inside a container: each new
name would copy everything again. By default it is the name set in the system's settings (`LocalHostName` on
macOS, `/etc/hostname` on Linux), not the one the network gives it.

Times are minutes, hours or days: `"30m"`, `"1h"`, `"7d"`, never less than ten minutes. A change applies
the next time `bou` runs; projects and source names, at once. `bou status` shows what is on, what is ready and
when each part runs next.

A mistake in the file never stops the import: it turns off what it affects, and `bou status` and every
search say what is wrong. Only a data folder that cannot be found stops everything.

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

`wiki/` is an optional layer on top of the memory: short pages per topic, with the date and the conversation,
note or document behind each statement, for the projects with `wiki = true`:

```toml
[projects.my-app]
paths = ["~/projects/my-app"]
wiki = true

[wiki]                        # optional
update = "7d"                 # take in what is new; the default
tidy = "30d"                  # split, merge and trim the pages; the default
max_usd = 5                   # limit per run, in API prices; the default
```

`bou run` starts the pages of a new project and keeps them up to date. `bou wiki update my-app` and
`bou wiki tidy my-app` do it at once.

**This is the one part that depends on Claude Code:** `bou` runs it without a screen to write the
pages, which uses your plan or API credit. The pages are plain Markdown, and every agent can
search and read them. Everything else in `bou` works without it.

It takes in the project's conversations, notes and documents. Nothing runs if nothing is new. Each run takes up to
250 KB of sources, oldest first. `bou run` skips conversations and documents that changed in the last 24 hours, since
they may still be going on; `bou wiki update` run by hand takes them too. A document is taken in again when its
content changes; one you delete stays in the pages as it was. The agent works on a copy, with no terminal, network
or MCP, and the result is one commit that you can review with `git show` or undo with `git
revert`. Updates tend to add more than they remove, hence the tidy-up: a separate run that splits,
merges and trims pages, and adds nothing. It does nothing if no page has changed since the last one.

**Do review it:** it can take a proposal for a decision. The rules it follows are in
`wiki/AGENTS.md`, and you can edit them.

## Privacy

- **`raw/` contains any credential that appeared in a conversation**, unencrypted. Keep the
  data folder private and never publish it.
- In `text/`, credentials are replaced with `[SECRET:type]`, also in the documents of folder sources (the originals
  are not touched). The filter knows common token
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
bou init ~/bou && bou build     # then copy your settings, or edit the ones bou init writes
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

To publish a release: raise `version` in `pyproject.toml`, commit, then `git tag v0.2.0 && git push --tags`.
The `publish` workflow builds it, tests it, uploads it to PyPI once you approve it in the `pypi` environment,
and creates the GitHub release with the commits since the previous tag.

## License

[MIT](LICENSE)

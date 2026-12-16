"""The `bou` command."""
import argparse
import fcntl
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path

from . import backup, build, config, importer, index, notes, semantic, wiki
from .config import BouError

GITIGNORE = "/*\n!/.gitignore\n!/notes/\n!/wiki/\n"


@contextmanager
def lock(cfg, wait: float = 0, name: str = ".lock"):
    """Keep cron and manual runs from overlapping."""
    until = time.monotonic() + wait
    with open(cfg.home / name, "w") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise BouError("Another bou is already running. Try again in a moment.") from None
                time.sleep(1)
        yield


def cmd_init(args) -> int:
    home = Path(args.home).expanduser().resolve()
    if not home.is_dir():
        raise BouError(f"{home} does not exist. Create it first.")
    for d in ("raw", "text", "notes/inbox"):
        (home / d).mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    if not (home / ".git").exists():
        subprocess.run(["git", "init", "-q", str(home)], check=True)
    if not (home / ".gitignore").exists():
        (home / ".gitignore").write_text(GITIGNORE)
    cfg = config.config_file()
    if cfg.exists():
        print(f"{cfg} already exists; left untouched.")
    else:
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(f'home = "{home}"\n')
    print(f"Memory at {home}")
    return 0


def do_import(cfg, containers=True) -> int:
    results, errors = importer.run(cfg, containers)
    for name, c in sorted(results.items()):
        print(f"{name}: " + ", ".join(f"{n} {k}" for k, n in sorted(c.items())))
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_import(args) -> int:
    cfg = config.load()
    with lock(cfg):
        return do_import(cfg, not args.no_containers)


def do_build(cfg, rebuild=False) -> int:
    count, errors = build.run(cfg, rebuild)
    print("text: " + ", ".join(f"{n} {k}" for k, n in sorted(count.items())))
    print(f"index: {index.update(cfg)} documents updated")
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_build(args) -> int:
    cfg = config.load()
    with lock(cfg):
        return do_build(cfg, args.all)


def cmd_embed(args) -> int:
    cfg = config.load()
    with lock(cfg, name=".embed.lock"), closing(index.connect(cfg)) as db:  # its own lock: it can take long, and sync must go on
        print(f"vectors: {semantic.embed(cfg, db)} computed")
    return 0


def cmd_sync(args) -> int:
    cfg = config.load()
    with lock(cfg):
        print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S}", flush=True)
        failed = do_import(cfg) | do_build(cfg)
        notes.commit(cfg)
        if backup.due(cfg):
            try:
                print(f"backup: {backup.run(cfg)}")
            except BouError as e:  # retried on the next sync
                print(f"ERROR: {e}", file=sys.stderr)
                failed = 1
        return failed


def cmd_backup(args) -> int:
    cfg = config.load()
    with lock(cfg):
        print(f"backup: {backup.run(cfg)}")
    return 0


def cmd_search(args) -> int:
    cfg = config.load()
    query = " ".join(args.query)
    hits = index.search(cfg, query, args.project, args.agent, args.since, args.limit, args.source)
    print(index.as_json(cfg, hits) if args.json else index.format_hits(cfg, hits, 0 if query.strip() else args.limit))
    return 0 if hits else 1


def cmd_show(args) -> int:
    print(index.show(config.load(), args.id, args.start, args.lines))
    return 0


def cmd_add(args) -> int:
    cfg = config.load()
    text = sys.stdin.read() if args.text == ["-"] else " ".join(args.text)
    if not text.strip():
        raise BouError("The note is empty.")
    print(notes.add(cfg, text, args.title))
    return 0


def cmd_wiki(args) -> int:
    cfg = config.load()
    names = [args.project] if args.project else wiki.projects(cfg)
    if not names:
        raise BouError("The wiki has no projects yet. Start one with: bou wiki update <project>")
    failed = 0
    print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} wiki {args.action}", flush=True)
    for name in names:
        try:
            print(wiki.update(cfg, name, partial(lock, wait=1800), args.action == "tidy"))
        except BouError as e:  # one project must not stop the rest
            print(f"ERROR: {name}: {e}", file=sys.stderr)
            failed = 1
    return failed


def cmd_status(args) -> int:
    cfg = config.load()
    state = cfg.load_state()
    print(f"Data: {cfg.home}")
    print(f"Last successful import: {state.get('import_ok_at', 'never')}")
    if cfg.backup:
        print(f"Last successful backup: {state.get('backup_ok_at', 'never')}")
    for d in sorted(p for p in cfg.text.iterdir() if p.is_dir()):
        print(f"  {d.name}: {sum(1 for _ in d.glob('*.md'))} conversations")
    print(f"  notes: {sum(1 for _ in cfg.notes.rglob('*.md'))}")
    for name in wiki.projects(cfg):
        last = state.get("wiki", {}).get(name, {})
        done = f"updated {last['at']} (commit {last['commit']})" if last else "never updated by bou wiki"
        print(f"  wiki/{name}: {done}, {len(wiki.pending(cfg, name))} sources pending")
    if cfg.vectors.exists():
        with closing(index.connect(cfg)) as db:
            missing, total = semantic.pending(cfg, db)
        print(f"  search by meaning: {total - missing} of {total} chunks ready" + (" (run: bou embed)" if missing else ""))
    if w := index.stale_warning(cfg):
        print(w)
    for agent, n in build.unreadable(cfg.raw).items():
        print(f"  WARNING: {agent}: {n} conversations copied but not searchable: unknown format")
    for w in state.get("warnings", []):
        print(f"  WARNING: {w}")
    for part in ("import", "build"):
        for e in state.get(part, {}).get("errors", []):
            print(f"  ERROR ({part}): {e}")
    return 0


def cmd_mcp(args) -> int:
    from . import mcp_server  # the SDK is slow to load

    mcp_server.main()
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="bou", description="Memory of conversations with coding agents")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")
    p = sub.add_parser("init", help="prepare the data folder")
    p.add_argument("home")
    p.set_defaults(fn=cmd_init)
    p = sub.add_parser("import", help="copy the originals to raw/")
    p.add_argument("--no-containers", action="store_true", help="do not look inside containers")
    p.set_defaults(fn=cmd_import)
    p = sub.add_parser("build", help="convert raw/ to Markdown")
    p.add_argument("--all", action="store_true", help="rebuild everything from scratch")
    p.set_defaults(fn=cmd_build)
    p = sub.add_parser("embed", help="turn on the search by meaning: compute the missing vectors (needs the semantic extra)")
    p.set_defaults(fn=cmd_embed)
    p = sub.add_parser("sync", help="import + build + commit notes and wiki to git (for cron)")
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("backup", help="encrypted snapshot of raw/, notes/ and wiki/, pushed to git (sync does it daily)")
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("search", help="search conversations, notes and wiki")
    p.add_argument("query", nargs="*", help="words; none: list the conversations that pass the filters, latest first")
    p.add_argument("-p", "--project", default="", help="text contained in the project path, or a name from [projects]")
    p.add_argument("-a", "--agent", default="", help="claude-code, codex, antigravity, copilot, opencode, notes or wiki")
    p.add_argument("-s", "--source", default="", help="the agent's folder it was copied from, e.g. ~/.claude")
    p.add_argument("--since", default="", help="active on or after YYYY-MM-DD")
    p.add_argument("-n", "--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_search)
    p = sub.add_parser("show", help="show a conversation or note")
    p.add_argument("id")
    p.add_argument("--start", type=int, default=1, help="first line")
    p.add_argument("--lines", type=int, default=0, help="how many lines (0: all)")
    p.set_defaults(fn=cmd_show)
    p = sub.add_parser("add", help="save a note to notes/inbox/ (- reads stdin)")
    p.add_argument("text", nargs="+")
    p.add_argument("-t", "--title", default="")
    p.set_defaults(fn=cmd_add)
    p = sub.add_parser("wiki", help="update or tidy the wiki pages, with a headless Claude Code (uses your plan)")
    p.add_argument("action", choices=("update", "tidy"),
                   help="update: take in new conversations; tidy: split, merge and trim the pages, adding nothing")
    p.add_argument("project", nargs="?", default="", help="text contained in the project path, or a name from [projects] (default: every project in wiki/)")
    p.set_defaults(fn=cmd_wiki)
    sub.add_parser("status", help="memory status").set_defaults(fn=cmd_status)
    sub.add_parser("mcp", help="MCP server over stdio").set_defaults(fn=cmd_mcp)
    return ap


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.fn(args)
    except BouError as e:
        print(f"bou: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

"""The `bou` command."""
import argparse
import fcntl
import os
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path

from . import backup, build, config, health, importer, index, notes, run, semantic, wiki
from .config import BouError, show

GITIGNORE = "/*\n!/.gitignore\n!/notes/\n!/wiki/\n"
LOG_LIMIT = 1 << 20  # bou.log is cut down to half when it grows past this


class Busy(BouError):
    pass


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
                    raise Busy("Another bou is already running. Try again in a moment.") from None
                time.sleep(1)
        yield


def prepare(home: Path) -> None:
    """The folders of a new memory, private, with notes/ and wiki/ in git."""
    for d in ("raw", "text", "notes/inbox"):
        (home / d).mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    if not (home / ".git").exists():
        subprocess.run(["git", "init", "-q", str(home)], check=True)
    if not (home / ".gitignore").exists():
        (home / ".gitignore").write_text(GITIGNORE)


def cmd_init(args) -> int:
    home = Path(args.home).expanduser().resolve()
    if not home.is_dir():
        raise BouError(f"{home} does not exist. Create it first.")
    prepare(home)
    cfg = config.config_file()
    if cfg.exists():
        print(f"{cfg} already exists; left untouched.")
    else:
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(f'home = "{home}"\n')
    print(f"Memory at {home}")
    return 0


def _report(lines: list[str], errors: list[str]) -> int:
    print("\n".join(lines))
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_import(args) -> int:
    cfg = config.load()
    with lock(cfg):
        return _report(*run.import_all(cfg, not args.no_containers))


def cmd_build(args) -> int:
    cfg = config.load()
    with lock(cfg):
        return _report(*run.build_all(cfg, args.all))


def cmd_embed(args) -> int:
    cfg = config.load()
    with lock(cfg), closing(index.connect(cfg)) as db:
        print(f"vectors: {semantic.embed(cfg, db)} computed")
    return 0


def _log(cfg, lines: list[str], started: datetime | None = None) -> None:
    text = f"--- {started or datetime.now():%Y-%m-%d %H:%M:%S}\n" + "\n".join(lines) + "\n"
    if sys.stdout.isatty():
        print(text, end="")
    with cfg.log.open("a") as f:
        f.write(text)
    if cfg.log.stat().st_size > LOG_LIMIT:
        kept = cfg.log.read_bytes()[-LOG_LIMIT // 2 :]
        cfg.log.write_bytes(kept[kept.find(b"\n--- ") + 1 :])  # from the start of a run


def cmd_run(args) -> int:
    data = config.read()
    home = config.home_of(data)
    if home == config.default_home() and "BOU_HOME" not in os.environ and not (home / "raw").exists():
        home.mkdir(parents=True, exist_ok=True)
        prepare(home)
    cfg, started = config.load(data), datetime.now()
    try:
        with lock(cfg):
            lines, failed = run.run(cfg)
    except Busy:  # cron starts it every ten minutes: long tasks overlap
        return 0
    if lines:
        _log(cfg, lines, started)
    return 1 if failed else 0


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
    if not (settings := cfg.wiki_settings):
        raise BouError('The wiki is off. Turn it on in the settings: [wiki] enabled = true and projects = ["my-app"]')
    if args.project and args.project not in settings.projects:
        raise BouError(f'{args.project} is not in the settings. Add it: [wiki] projects = [..., "{args.project}"]')
    names = [args.project] if args.project else list(settings.projects)
    if not names:
        raise BouError('The wiki has no projects. Add them to the settings: [wiki] projects = ["my-app"]')
    failed = 0
    print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} wiki {args.action}", flush=True)
    for name in names:
        try:
            print(wiki.update(cfg, name, partial(lock, wait=1800), args.action == "tidy"))
        except BouError as e:  # one project must not stop the rest
            print(f"ERROR: {name}: {e}", file=sys.stderr)
            failed = 1
    return failed


def _when(task: run.Task, cfg) -> str:
    t = run.last(cfg, task.name)
    done = f"last {t['ok_at'].replace('T', ' ')[:16]}" if t.get("ok_at") else "never done"
    nxt = run.next_time(cfg, task)
    return f"every {show(task.every)}, {done}, next {'now' if nxt is None or nxt <= datetime.now() else f'{nxt:%Y-%m-%d %H:%M}'}"


def cmd_status(args) -> int:
    cfg = config.load()
    state = cfg.load_state()
    tasks = {t.name: t for t in run.tasks(cfg)}
    print(f"Data: {cfg.home}")
    print(f"Sources: {_when(tasks['sources'], cfg)}; containers {'on' if cfg.containers else 'off'}")
    for d in sorted(p for p in cfg.text.iterdir() if p.is_dir()):
        print(f"  {d.name}: {sum(1 for _ in d.glob('*.md'))} conversations")
    print(f"  notes: {sum(1 for _ in cfg.notes.rglob('*.md'))}")
    for agent, n in build.unreadable(cfg.raw).items():
        print(f"  WARNING: {agent}: {n} conversations copied but not searchable: unknown format")
    for w in state.get("warnings", []):
        print(f"  WARNING: {w}")
    for part in ("import", "build"):
        for e in state.get(part, {}).get("errors", []):
            print(f"  ERROR ({part}): {e}")

    def feature(name: str, task: str | None, on: bool, details=()):
        if not on:
            print(f"{name}: off")
            return
        problem = tasks[task].problem if task in tasks else ""
        print(f"{name}: " + (f"on, NOT READY: {problem}" if problem else _when(tasks[task], cfg) if task else "on"))
        for line in details:
            print(f"  {line}")

    feature("Backup", "backup", bool(cfg.backup), [f"to {cfg.backup.repo}"] if cfg.backup else [])
    if cfg.wiki_settings:
        details = [f"tidy: {_when(tasks['wiki tidy'], cfg)}"]
        if not tasks["wiki update"].problem:
            for name in cfg.wiki_settings.projects:
                last = state.get("wiki", {}).get(name, {})
                done = f"updated {last['at']} (commit {last['commit']})" if last else "no pages yet"
                details.append(f"{name}: {done}, {len(wiki.pending(cfg, name))} sources pending")
        if unlisted := sorted(set(wiki.with_pages(cfg)) - set(cfg.wiki_settings.projects)):
            details.append(f"WARNING: pages of projects not in the settings, no longer updated: {', '.join(unlisted)}")
        feature("Wiki", "wiki update", True, details)
    else:
        feature("Wiki", None, False)
    details = []
    if cfg.semantic and cfg.vectors.exists():
        with closing(index.connect(cfg)) as db:
            missing, total = semantic.pending(cfg, db)
        details.append(f"{total - missing} of {total} chunks ready")
    feature("Search by meaning", "semantic", cfg.semantic, details)
    if found := health.problems(cfg):
        print("Problems:")
        for _, message in found:
            print(f"  {message}")
    return 0


SKILL = Path(__file__).parent / "skills" / "bou"


def cmd_skill(args) -> int:
    if not args.dir:
        print(SKILL)
        return 0
    target = Path(args.dir).expanduser() / "bou"
    if target.is_symlink() and target.resolve() == SKILL.resolve():
        print(f"already there: {target}")
        return 0
    if target.exists() or target.is_symlink():
        raise BouError(f"{target} already exists; remove it first")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(SKILL, target_is_directory=True)
    print(f"{target} -> {SKILL}")
    return 0


def cmd_mcp(args) -> int:
    from . import mcp_server  # the SDK is slow to load

    mcp_server.main()
    return 0


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("bou-memory")
    except PackageNotFoundError:
        return "unknown"


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="bou", description="Memory of conversations with coding agents")
    ap.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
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
    p = sub.add_parser("embed", help="compute the missing vectors of the search by meaning now")
    p.set_defaults(fn=cmd_embed)
    p = sub.add_parser("run", help="do whatever is due, as the settings say (for cron, every ten minutes)")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("backup", help="encrypted snapshot of raw/, notes/ and wiki/, pushed to git, now")
    p.set_defaults(fn=cmd_backup)
    p = sub.add_parser("search", help="search conversations, notes and wiki")
    p.add_argument("query", nargs="*", help="words; none: list the conversations that pass the filters, latest first")
    p.add_argument("-p", "--project", default="", help="text contained in the project path, or a name from [aliases]")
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
    p.add_argument("project", nargs="?", default="", help="one of the projects in the settings (default: all of them)")
    p.set_defaults(fn=cmd_wiki)
    sub.add_parser("status", help="memory status").set_defaults(fn=cmd_status)
    sub.add_parser("mcp", help="MCP server over stdio").set_defaults(fn=cmd_mcp)
    p = sub.add_parser("skill", help="link the skill for agents without MCP into their skills folder")
    p.add_argument("dir", nargs="?", default="", help="the agent's skills folder, e.g. ~/.claude/skills (none: print where the skill is)")
    p.set_defaults(fn=cmd_skill)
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

"""`bou run`: what cron starts every ten minutes. It does whatever is due, according to the settings.

One task failing does not stop the others. A feature that is on but not ready (a program missing) is skipped
quietly: `bou status` and the searches say what is missing.
"""
from collections.abc import Callable
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import backup, build, importer, index, notes, semantic, wiki
from .config import TICK, BouError, Config

RETRY = timedelta(hours=1)  # at most, after a failure


@dataclass
class Task:
    name: str
    every: timedelta
    action: Callable[[], list[str]]
    problem: str = ""  # why it is not ready
    after_import: bool = False  # also whenever the sources were imported in the same run


def now() -> datetime:
    return datetime.now()


def import_all(cfg: Config, containers: bool) -> tuple[list[str], list[str]]:
    results, errors = importer.run(cfg, containers and cfg.containers)
    return [f"{name}: " + ", ".join(f"{n} {k}" for k, n in sorted(c.items())) for name, c in sorted(results.items())], errors


def build_all(cfg: Config, rebuild: bool = False) -> tuple[list[str], list[str]]:
    count, errors = build.run(cfg, rebuild)
    return ["text: " + ", ".join(f"{n} {k}" for k, n in sorted(count.items())), f"index: {index.update(cfg)} documents updated"], errors


def _sources(cfg: Config) -> list[str]:
    lines, errors = import_all(cfg, True)
    more, errors2 = build_all(cfg)
    notes.commit(cfg)
    if errors or errors2:
        raise BouError("; ".join(errors + errors2))
    return lines + more


def _embed(cfg: Config) -> list[str]:
    with closing(index.connect(cfg)) as db:
        return [f"vectors: {semantic.embed(cfg, db)} computed"]


def _wiki(cfg: Config, tidy: bool) -> list[str]:
    lines, failed = [], []
    for project in cfg.wiki_settings.projects:
        if tidy and not (cfg.wiki / project).is_dir():
            continue  # nothing to tidy yet
        try:
            lines.append(wiki.update(cfg, project, lambda c: nullcontext(), tidy))  # `bou run` already holds the lock
        except BouError as e:  # one project must not stop the rest
            failed.append(f"{project}: {e}")
    if failed:
        raise BouError("; ".join(failed))
    return lines


def tasks(cfg: Config) -> list[Task]:
    out = [Task("sources", cfg.every, lambda: _sources(cfg))]
    if cfg.backup:
        out.append(Task("backup", cfg.backup.every, lambda: [backup.run(cfg)], backup.ready(cfg)))
    if cfg.semantic:
        out.append(Task("semantic", cfg.every, lambda: _embed(cfg), semantic.ready(), after_import=True))
    if w := cfg.wiki_settings:
        out.append(Task("wiki update", w.update, lambda: _wiki(cfg, False), wiki.ready(cfg)))
        out.append(Task("wiki tidy", w.tidy, lambda: _wiki(cfg, True), wiki.ready(cfg)))
    return out


def last(cfg: Config, name: str) -> dict:
    return cfg.load_state().get("tasks", {}).get(name, {})


def next_time(cfg: Config, task: Task) -> datetime | None:
    """When it becomes due. None: now."""
    t = last(cfg, task.name)
    if t.get("error"):
        return datetime.fromisoformat(t["tried_at"]) + min(task.every, RETRY) - TICK
    return datetime.fromisoformat(t["ok_at"]) + task.every - TICK if t.get("ok_at") else None


def _save(cfg: Config, name: str, error: str = "") -> None:
    state = cfg.load_state()
    t = state.setdefault("tasks", {}).setdefault(name, {})
    t["tried_at"] = now().isoformat(timespec="seconds")
    if error:
        t["error"] = error
    else:
        t.pop("error", None)
        t["ok_at"] = t["tried_at"]
    cfg.save_state(state)


def run(cfg: Config) -> tuple[list[str], bool]:
    """(what was done, to log; whether something failed). Nothing to log if nothing was due."""
    out, failed, imported = [], False, False
    for task in tasks(cfg):
        when = next_time(cfg, task)
        if task.problem or not ((task.after_import and imported) or when is None or now() >= when):
            continue
        try:
            lines = task.action()
            _save(cfg, task.name)
        except Exception as e:  # whatever it is, the other tasks go on
            msg = str(e) if isinstance(e, BouError) else f"{type(e).__name__}: {e}"
            _save(cfg, task.name, msg)
            lines, failed = [f"ERROR: {msg}"], True
        imported |= task.name == "sources"
        out += [f"[{task.name}]"] + lines
    return out, failed

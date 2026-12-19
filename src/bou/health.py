"""What is wrong or missing: one line on every search, the detail in `bou status`."""
from datetime import datetime, timedelta

from . import backup, semantic, wiki
from .config import NO_SOURCES, Config

STALE = timedelta(hours=24)


def _since(when: str | None) -> timedelta:
    return datetime.now() - datetime.fromisoformat(when) if when else timedelta.max


def problems(cfg: Config) -> list[tuple[str, str]]:
    """(short name, what to do)."""
    state, out = cfg.load_state(), []
    out += [("settings", e) for e in cfg.errors]
    out += [("sources", f"Source {s.name}: {s.where} not found") for s in cfg.sources.values() if not s.path.is_dir()]
    ok = state.get("import_ok_at")
    if not cfg.sources:
        out.append(("sources", NO_SOURCES[0].upper() + NO_SOURCES[1:]))
    elif errors := state.get("import", {}).get("errors", []) + state.get("build", {}).get("errors", []):
        out.append(("import", f"The last import failed ({len(errors)} errors). Last successful import: {ok or 'never'}"))
    elif _since(ok) > STALE:
        out.append(("import", f"The memory has not been updated since {ok or 'never'}. Run: bou run"))
    if cfg.backup:
        saved = state.get("backup_ok_at")
        if problem := backup.ready(cfg):
            out.append(("backup", f"The backup is on but not ready: {problem}"))
        elif _since(saved) > max(3 * cfg.backup.every, timedelta(hours=72)):
            out.append(("backup", f"No backup since {saved or 'ever'}. Run: bou backup"))
    if cfg.wiki_settings and (problem := wiki.ready(cfg)):
        out.append(("wiki", f"The wiki is on but not ready: {problem}"))
    if w := semantic.warning(cfg):
        out.append(("search by meaning", w.removeprefix("⚠ ")))
    for name, t in state.get("tasks", {}).items():
        if t.get("error") and name != "sources":  # the import has its own errors, above
            out.append((name, f"{name} failed at {t['tried_at']}: {t['error']}"))
    return out


def warning(cfg: Config) -> str:
    """One line, or nothing."""
    found = problems(cfg)
    if len(found) == 1:
        return f"⚠ {found[0][1]}"
    if found:
        names = ", ".join(dict.fromkeys(name for name, _ in found))
        return f"⚠ {len(found)} problems: {names}. See: bou status"
    return ""

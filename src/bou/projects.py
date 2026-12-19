"""`bou projects`: what each project holds and, as a suggestion, the paths that no project holds.

Nothing here writes the settings: projects are explicit, and the person (or their agent) decides.
"""
import json
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import PurePosixPath

from . import index
from .config import FOLDER, Config, tilde


def _paths(cfg: Config) -> Counter:
    """Conversations by the folder where they were opened, and documents by their file."""
    found = Counter()
    with closing(index.connect(cfg)) as db:
        for r in db.execute("SELECT agent, project FROM docs WHERE agent NOT IN ('notes', 'wiki') AND project != ''"):
            found[r["agent"] == FOLDER, r["project"]] += 1
    return found


def _with_worktrees(paths: list[str]) -> dict[str, list[str]]:
    """Each path, with the ones inside it through a hidden folder (worktrees, such as .claude/worktrees/x).
    Other subfolders stay apart: a session opened in ~/projects would otherwise swallow every project."""
    tops: dict[str, list[str]] = {}
    for p in sorted(paths, key=lambda p: (p.count("/"), p)):
        top = next((t for t in tops if PurePosixPath(p).is_relative_to(t)
                    and PurePosixPath(p).relative_to(t).parts[0].startswith(".")), None)
        tops.setdefault(top or p, []).append(p)
    return tops


def report(cfg: Config) -> str:
    found = _paths(cfg)
    held: dict[str, Counter] = defaultdict(Counter)
    loose: Counter = Counter()
    for (document, path), n in found.items():
        names = [p.name for p in cfg.projects.values() if p.has(path)]
        for name in names:
            held[name]["documents" if document else "conversations"] += n
        if not names and not document:
            loose[path] += n
    out = ["Projects:" if cfg.projects else "No projects in the settings."]
    for p in cfg.projects.values():
        c = held[p.name]
        wiki = " · wiki" if p.wiki else ""
        out.append(f"  {p.name}: {c['conversations']} conversations, {c['documents']} documents{wiki}")
    if not loose:
        return "\n".join(out)
    tops = _with_worktrees(list(loose))
    groups: dict[str, list[str]] = defaultdict(list)
    for top in tops:
        groups[PurePosixPath(top).name].append(top)
    out += ["", "Conversations in no project, by folder name (a suggestion: add what fits to the settings):"]
    count = lambda name: sum(loose[p] for t in groups[name] for p in tops[t])
    for name in sorted(groups, key=lambda n: (-count(n), n)):
        paths = groups[name]
        out.append(f"  {name}: {len(paths)} {'path' if len(paths) == 1 else 'paths'}, {count(name)} conversations")
        out.append(f"    [projects.{name}]")
        out.append(f"    paths = {json.dumps([tilde(p) if p.startswith('/') else p for p in paths], ensure_ascii=False)}")
    return "\n".join(out)

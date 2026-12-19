"""Where each source is copied in raw/: raw/<agent>/<machine>/<the folder's absolute path>/.

The `.source` file at the root of a copy says which folder it is a copy of. It marks where a copy starts,
because its depth depends on the folder. Copies made before this layout sit at raw/<agent>/<name>/:
they are still found by their `.source`, and a folder that already has one keeps it. The oldest ones have no
`.source`: a folder of raw/<agent>/ with none inside is one of them, named after itself.
"""
import os
from pathlib import Path

from .config import tilde

SOURCE = ".source"
DEPTH = 16  # a copy is never deeper than this under raw/<agent>/


def roots(raw: Path, agent: str) -> list[Path]:
    """The copies of an agent's folders."""
    found, base = [], raw / agent
    for top in sorted(p for p in base.glob("*") if p.is_dir()):
        mine = []
        for d, dirs, files in os.walk(top):
            if SOURCE in files:
                mine.append(Path(d))
                dirs.clear()
            elif len(Path(d).relative_to(base).parts) >= DEPTH:
                dirs.clear()
            else:
                dirs.sort()
        found += mine or [top]
    return found


def source(root: Path) -> str:
    """The folder that the copy at `root` is a copy of; its name if it was made before we noted it."""
    f = root / SOURCE
    return f.read_text(encoding="utf-8").strip() if f.exists() else root.name


def target(raw: Path, agent: str, machine: str, folder: Path) -> Path:
    """Where to copy `folder`: its copy if it has one, otherwise raw/<agent>/<machine>/<absolute path>."""
    mine = [r for r in roots(raw, agent) if r.relative_to(raw / agent).parts[0].split("+")[0] == machine]
    for r in mine:
        if (r / SOURCE).exists() and source(r) == tilde(folder):
            return r
    new = raw / agent / machine / Path(os.path.abspath(folder)).relative_to("/")
    if inside := next((r for r in mine if new.is_relative_to(r)), None):
        raise OSError(f"{folder}: its copy would go inside the copy of {source(inside)} ({inside}); move that one first")
    return new


def note(root: Path, folder: str) -> None:
    if not (root / SOURCE).exists():
        root.mkdir(parents=True, exist_ok=True)
        (root / SOURCE).write_text(folder + "\n", encoding="utf-8")

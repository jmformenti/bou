"""Verbatim copy of the agents' folders into raw/: see copies.py for where each one goes.

Golden rule: raw/ never loses anything. A file that only grew is replaced; if it
was truncated or rewritten, the previous version goes to raw/.versions/.
"""
import os
import shutil
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from . import copies
from .agents import antigravity, opencode
from .config import AGENTS, Config

VERSIONS = ".versions"
# Formats that change entirely as they grow: the old file is never a prefix of the new one.
OPAQUE = {".pb", ".gz", ".db", ".db-wal", ".db-shm"}


def _is_prefix(old: Path, new: Path) -> bool:
    with old.open("rb") as a, new.open("rb") as b:
        while chunk := a.read(1 << 20):
            if b.read(len(chunk)) != chunk:
                return False
    return True


def _keep_version(raw: Path, dst: Path) -> None:
    stamp = datetime.fromtimestamp(dst.stat().st_mtime).strftime("%Y%m%dT%H%M%S")
    base = raw / VERSIONS / dst.relative_to(raw)
    base.parent.mkdir(parents=True, exist_ok=True)
    target, n = base.with_name(f"{base.name}.{stamp}"), 1
    while target.exists():
        n += 1
        target = base.with_name(f"{base.name}.{stamp}-{n}")
    os.link(dst, target)


def unchanged(dst: Path, size: int, mtime_ns: int) -> bool:
    try:
        st = dst.stat()
    except FileNotFoundError:
        return False
    return st.st_size == size and st.st_mtime_ns == mtime_ns


def store(raw: Path, dst: Path, src: BinaryIO, mtime_ns: int, keep_old: bool = False) -> str:
    """Store src at dst atomically. Returns 'new', 'updated' or 'versioned'."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dst.parent, prefix=".bou-")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
        os.chmod(tmp, 0o400)
        os.utime(tmp, ns=(mtime_ns, mtime_ns))
        result = "new"
        if dst.exists():
            grew = tmp.stat().st_size >= dst.stat().st_size
            if grew and not keep_old and (dst.suffix in OPAQUE or _is_prefix(dst, tmp)):
                result = "updated"
            else:
                _keep_version(raw, dst)
                result = "versioned"
        os.replace(tmp, dst)
        return result
    finally:
        tmp.unlink(missing_ok=True)


def import_folder(raw: Path, src: Path, dst: Path, paths: tuple[str, ...], skip: tuple[str, ...] = ()) -> tuple[Counter, list[str]]:
    count, errors = Counter(), []

    def one(f: Path) -> None:
        try:
            if f.suffix in skip or f.is_symlink() or not f.is_file():
                return
            st = f.stat()
            target = dst / f.relative_to(src)
            if unchanged(target, st.st_size, st.st_mtime_ns):
                count["unchanged"] += 1
                return
            with f.open("rb") as fh:
                count[store(raw, target, fh, st.st_mtime_ns)] += 1
        except FileNotFoundError:
            pass  # deleted while we were reading it
        except OSError as e:
            errors.append(f"{f}: {e}")

    for p in paths:
        root = src / p
        if root.is_file():
            one(root)
            continue
        for d, _, files in os.walk(root, onerror=lambda e: errors.append(str(e)) if not isinstance(e, FileNotFoundError) else None):
            for name in files:
                one(Path(d) / name)
    return count, errors


def run(cfg: Config) -> tuple[dict[str, Counter], list[str]]:
    """Copy the folders of the agents' sources. Folder sources are not copied: build.py reads them in place."""
    results: dict[str, Counter] = {}
    errors: list[str] = []
    state = cfg.load_state()
    warnings = []
    for s in cfg.sources.values():
        if s.type not in AGENTS:
            continue
        if not s.path.is_dir():
            warnings.append(f"source {s.name}: {s.where} not found")
            continue
        agent = AGENTS[s.type]
        try:
            target = copies.target(cfg.raw, agent.name, cfg.machine, s.path)
        except OSError as e:
            errors.append(str(e))
            continue
        copies.note(target, s.where)
        if agent.name == opencode.AGENT:
            try:
                c, e = opencode.export(cfg.raw, s.path, target / "export", store), []
            except (OSError, ValueError, sqlite3.Error) as x:
                c, e = Counter(), [f"{s.path / opencode.DB}: {x}"]
        else:
            c, e = import_folder(cfg.raw, s.path, target, agent.paths, agent.skip)
        results.setdefault(s.name, Counter()).update(c)
        errors += e
    exported, more = antigravity.export(cfg.raw, store)
    if exported:
        results["antigravity · export"] = Counter(new=exported)
    state["warnings"] = warnings + more
    state["import"] = {"at": datetime.now().isoformat(timespec="seconds"), "errors": errors}
    if not errors:
        state["import_ok_at"] = state["import"]["at"]
    cfg.save_state(state)
    return results, errors

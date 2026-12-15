"""Verbatim copy of the originals into raw/, from disk and from containers.

Golden rule: raw/ never loses anything. A file that only grew is replaced; if it
was truncated or rewritten, the previous version goes to raw/.versions/.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from .agents import antigravity, opencode
from .config import AGENTS, Config, tilde

VERSIONS = ".versions"
SOURCE = ".source"  # in raw/<agent>/<origin>/: the folder it is a copy of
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


def source(origin: Path) -> str:
    """The folder that raw/<agent>/<origin> is a copy of; the name of the copy if it was made before we noted it."""
    f = origin / SOURCE
    return f.read_text(encoding="utf-8").strip() if f.exists() else origin.name


def _note_source(origin: Path, text: str) -> None:
    if not (origin / SOURCE).exists():
        origin.mkdir(parents=True, exist_ok=True)
        (origin / SOURCE).write_text(text + "\n", encoding="utf-8")


def _origin(agent: Path, machine: str, src: Path, first: bool) -> Path:
    """Where to copy src: always the same place, even if the order of the folders changes in the settings."""
    ours = [d for d in sorted(agent.glob("*")) if d.name == machine or d.name.startswith(f"{machine}+")]
    for d in ours:
        if (d / SOURCE).exists() and source(d) == tilde(src):
            return d
    taken = {d.name for d in ours if (d / SOURCE).exists()}
    base = f"{machine}+{src.name.lstrip('.')}"
    names = [*([machine] if first else []), base, *(f"{base}-{n}" for n in range(2, len(taken) + 3))]
    return agent / next(n for n in names if n not in taken)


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


def import_tar(raw: Path, stream: BinaryIO, dst: Path, skip: tuple[str, ...] = ()) -> Counter:
    """Store the files of a streamed tar (the output of `docker cp`)."""
    count = Counter()
    with tarfile.open(fileobj=stream, mode="r|*") as tar:
        for m in tar:
            rel = PurePosixPath(m.name)
            if not m.isfile() or rel.suffix in skip or rel.is_absolute() or ".." in rel.parts:
                continue
            target, mtime_ns = dst / rel, int(m.mtime * 1e9)
            if unchanged(target, m.size, mtime_ns):
                count["unchanged"] += 1
                continue
            count[store(raw, target, tar.extractfile(m), mtime_ns)] += 1
    return count


# --- Containers -------------------------------------------------------------

_TOPS = sorted({d.split("/")[0] for a in AGENTS.values() if a.paths for d in a.dirs})
_HOME_RE = re.compile(r"^(/root|/home/[^/]+)/(" + "|".join(map(re.escape, _TOPS)) + r")(/|$)")


def _docker(*args: str) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise OSError(r.stderr.strip() or f"docker {args[0]} failed")
    return r.stdout


def container_homes(info: dict, diff: str, host_home: Path) -> list[str]:
    """Home folders in the container holding data from any agent."""
    homes = {m[1] for line in diff.splitlines() if (m := _HOME_RE.match(line[2:]))}
    for mount in info.get("Mounts", []):
        if mount.get("Type") == "bind" and Path(mount.get("Source", "/")).is_relative_to(host_home):
            continue  # already imported from disk
        dest = mount.get("Destination", "")
        if m := _HOME_RE.match(dest):
            homes.add(m[1])
        elif re.fullmatch(r"/root|/home/[^/]+", dest):
            homes.add(dest)
    return sorted(homes)


def _copy_out(raw: Path, container: str, path: str, dst: Path, skip: tuple[str, ...]) -> Counter:
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(["docker", "cp", f"{container}:{path}", "-"], stdout=subprocess.PIPE, stderr=err)
        failure = None
        try:
            count = import_tar(raw, proc.stdout, dst, skip)
        except tarfile.ReadError as e:
            count, failure = Counter(), e
        finally:
            proc.stdout.read()  # trailing padding, so docker does not die with SIGPIPE
            proc.stdout.close()
            code = proc.wait()
        err.seek(0)
        msg = err.read().decode(errors="replace").strip()
    if code and re.search(r"could not find|no such file|not found", msg, re.I):
        return Counter()
    if code or failure:
        raise OSError(f"{container}:{path}: {msg or failure}")
    return count


def import_containers(cfg: Config, state: dict) -> tuple[dict[str, Counter], list[str]]:
    results, errors = {}, []
    if not shutil.which("docker"):
        return results, errors
    try:
        ids = _docker("ps", "-aq", "--no-trunc").split()
    except (OSError, subprocess.TimeoutExpired) as e:
        return results, [f"docker: {e}"]
    seen = state.setdefault("containers", {})
    for cid in ids:
        name = cid[:12]
        try:
            info = json.loads(_docker("inspect", cid))[0]
            name = info["Name"].lstrip("/")
            running, finished = info["State"]["Running"], info["State"]["FinishedAt"]
            if not running and seen.get(cid) == finished:
                continue
            for home in container_homes(info, _docker("diff", cid), Path.home()):
                for agent in AGENTS.values():
                    for i, d in enumerate(agent.dirs):
                        origin = f"docker-{name}" + (f"+{Path(d).name}" if i else "")
                        for p in agent.paths:
                            c = _copy_out(cfg.raw, cid, f"{home}/{d}/{p}", cfg.raw / agent.name / origin, agent.skip)
                            if c:
                                _note_source(cfg.raw / agent.name / origin, f"docker-{name}:~/{d}")
                                results.setdefault(f"{agent.name} · {origin}", Counter()).update(c)
            if not running:
                seen[cid] = finished
        except (OSError, subprocess.TimeoutExpired, tarfile.TarError) as e:
            errors.append(f"container {name}: {e}")
    return results, errors


def run(cfg: Config, containers: bool = True) -> tuple[dict[str, Counter], list[str]]:
    results: dict[str, Counter] = {}
    errors: list[str] = []
    for agent in AGENTS.values():
        for i, src in enumerate(cfg.agent_dirs(agent.name)):
            if not src.is_dir():
                continue
            target = _origin(cfg.raw / agent.name, cfg.machine, src, first=not i)
            _note_source(target, tilde(src))
            if agent.name == opencode.AGENT:
                try:
                    c, e = opencode.export(cfg.raw, src, target / "export", store), []
                except (OSError, ValueError, sqlite3.Error) as x:
                    c, e = Counter(), [f"{src / opencode.DB}: {x}"]
            else:
                c, e = import_folder(cfg.raw, src, target, agent.paths, agent.skip)
            results.setdefault(f"{agent.name} · {tilde(src)}", Counter()).update(c)
            errors += e
    state = cfg.load_state()
    if containers:
        r, e = import_containers(cfg, state)
        results.update(r)
        errors += e
    exported, warnings = antigravity.export(cfg.raw, store)
    if exported:
        results["antigravity · export"] = Counter(new=exported)
    state["warnings"] = warnings
    state["import"] = {"at": datetime.now().isoformat(timespec="seconds"), "errors": errors}
    if not errors:
        state["import_ok_at"] = state["import"]["at"]
    cfg.save_state(state)
    return results, errors

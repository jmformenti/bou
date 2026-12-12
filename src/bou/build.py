"""raw/ → text/. Depends only on raw/: --all rebuilds everything with the same result."""
import hashlib
import json
import os
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from .agents import antigravity, claude, codex
from .config import Config
from .conversation import Conversation, render

Source = tuple[str, Path, str, Callable[[], Conversation]]  # key, file, signature, converter


def _code_version() -> str:
    here = Path(__file__).parent
    h = hashlib.sha256()
    for f in sorted([here / "conversation.py", here / "secrets.py", *(here / "agents").glob("*.py")]):
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def _sig(*files: Path) -> str:
    return ";".join(f"{s.st_size}:{s.st_mtime_ns}" for f in files if f.exists() for s in [f.stat()])


def _origins(raw: Path, agent: str) -> list[Path]:
    return sorted(p for p in (raw / agent).glob("*") if p.is_dir())


def sources(raw: Path) -> Iterator[Source]:
    for root in _origins(raw, claude.AGENT):
        for f in sorted(root.glob("projects/*/*.jsonl")):
            yield f"{claude.AGENT}/{f.stem}", f, _sig(f), lambda f=f: claude.parse(f)
    for root in _origins(raw, codex.AGENT):
        names = codex.titles(root)
        for f in sorted([*root.glob("sessions/**/rollout-*.jsonl"), *root.glob("archived_sessions/**/rollout-*.jsonl")]):
            yield f"{codex.AGENT}/{f.stem[-36:]}", f, _sig(f, root / "session_index.jsonl"), lambda f=f, n=names: codex.parse(f, n)
    for root in _origins(raw, antigravity.AGENT):
        for f in sorted(root.glob("export/*.json.gz")):
            yield f"{antigravity.AGENT}/{f.name.split('.')[0]}", f, _sig(f, *antigravity.documents(f)), lambda f=f: antigravity.parse(f)


def unreadable(raw: Path) -> Counter:
    """Conversations copied to raw/ in a format we cannot convert, by agent: they cannot be searched."""
    found = {
        antigravity.AGENT: {f for f in (raw / antigravity.AGENT).glob("*/conversations/*")
                            if f.suffix not in (".pb", ".db-wal", ".db-shm")},
        codex.AGENT: {f for f in (raw / codex.AGENT).glob("*/*sessions/**/rollout-*.jsonl.zst")
                      if not f.with_suffix("").exists()},
    }
    return Counter({agent: len(files) for agent, files in found.items() if files})


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".bou-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def run(cfg: Config, rebuild: bool = False) -> tuple[Counter, list[str]]:
    manifest_file, version = cfg.text / ".manifest.json", _code_version()
    old: dict = {}
    if rebuild:
        shutil.rmtree(cfg.text, ignore_errors=True)
    elif manifest_file.exists():
        data = json.loads(manifest_file.read_text())
        old = data["sessions"] if data["version"] == version else {}
    cfg.text.mkdir(exist_ok=True)

    # Same session twice (two accounts, host and container): keep the most complete
    best: dict[str, Source] = {}
    for s in sources(cfg.raw):
        if s[0] not in best or s[1].stat().st_size > best[s[0]][1].stat().st_size:
            best[s[0]] = s

    new, count, errors = {}, Counter(), []

    def emit(agent: str, conv: Conversation) -> str | None:
        doc = render(conv)
        if doc is None:
            return None
        target = cfg.text / agent / doc[0]
        if not target.exists() or target.read_text(encoding="utf-8") != doc[1]:
            _write(target, doc[1])
            count["written"] += 1
        return f"{agent}/{doc[0]}"

    for key, path, sig, parse in best.values():
        prev = old.get(key)
        if prev and prev["sig"] == sig and (prev["file"] is None or (cfg.text / prev["file"]).exists()):
            new[key] = prev
            continue
        try:
            new[key] = {"sig": sig, "file": emit(key.split("/")[0], parse())}
        except Exception as e:  # one odd file must not stop the rest
            errors.append(f"{path}: {type(e).__name__}: {e}")
            if prev:
                new[key] = {**prev, "sig": ""}

    known = {k.split("/")[1] for k in best if k.startswith(claude.AGENT)}
    for root in _origins(cfg.raw, claude.AGENT):
        if not (root / "history.jsonl").exists():
            continue
        for conv in claude.parse_history(root, known):
            try:
                new[f"history/{conv.session_id}"] = {"sig": "", "file": emit(claude.AGENT, conv)}
            except Exception as e:
                errors.append(f"history {conv.session_id}: {type(e).__name__}: {e}")

    keep = {v["file"] for v in new.values() if v["file"]}
    if not errors:
        for f in cfg.text.glob("*/*.md"):
            if str(f.relative_to(cfg.text)) not in keep:
                f.unlink()
                count["removed"] += 1
    count["total"] = len(keep)
    _write(manifest_file, json.dumps({"version": version, "sessions": new}, indent=0, ensure_ascii=False))
    state = cfg.load_state()
    state["build"] = {"at": datetime.now().isoformat(timespec="seconds"), "errors": errors}
    cfg.save_state(state)
    return count, errors

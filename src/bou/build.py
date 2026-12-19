"""raw/ → text/, and the folder sources → text/folder/. Conversations depend only on raw/: --all rebuilds them with
the same result. Documents depend on their folders, which change."""
import hashlib
import json
import os
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from . import copies, folders
from .agents import antigravity, claude, codex, copilot, opencode
from .config import FOLDER, Config
from .conversation import Conversation, render
from .copies import source

Source = tuple[str, Path, str, Callable[[], Conversation], str]  # key, file, signature, converter, source folder


def _version(cfg: Config) -> str:
    """Changes when every conversation has to be converted again."""
    here = Path(__file__).parent
    h = hashlib.sha256()
    for f in sorted([here / "conversation.py", here / "secrets.py", here / "folders.py", *(here / "agents").glob("*.py")]):
        h.update(f.read_bytes())
    if ignore := {s.name: s.ignore for s in cfg.sources.values() if s.ignore}:
        h.update(json.dumps(ignore, sort_keys=True).encode())
    return h.hexdigest()[:16]


def _sig(*files: Path) -> str:
    return ";".join(f"{s.st_size}:{s.st_mtime_ns}" for f in files if f.exists() for s in [f.stat()])


def _origins(raw: Path, agent: str) -> list[Path]:
    return copies.roots(raw, agent)


def sources(raw: Path) -> Iterator[Source]:
    for root in _origins(raw, claude.AGENT):
        for f in sorted(root.glob("projects/*/*.jsonl")):
            yield f"{claude.AGENT}/{f.stem}", f, _sig(f), lambda f=f: claude.parse(f), source(root)
    for root in _origins(raw, codex.AGENT):
        names = codex.titles(root)
        for f in sorted([*root.glob("sessions/**/rollout-*.jsonl"), *root.glob("archived_sessions/**/rollout-*.jsonl")]):
            yield f"{codex.AGENT}/{f.stem[-36:]}", f, _sig(f, root / "session_index.jsonl"), lambda f=f, n=names: codex.parse(f, n), source(root)
    for root in _origins(raw, antigravity.AGENT):
        newer = {cid for cid, _ in antigravity.transcripts(root)}
        for f in sorted(root.glob("export/*.json.gz")):
            if f.name.split(".")[0] in newer:
                continue
            yield f"{antigravity.AGENT}/{f.name.split('.')[0]}", f, _sig(f, *antigravity.documents(f)), lambda f=f: antigravity.parse(f), source(root)
        info = antigravity.summaries(root)
        for cid, f in antigravity.transcripts(root):
            s = info.get(cid, antigravity.Summary())
            yield (f"{antigravity.AGENT}/{cid}", f, f"{_sig(f, *antigravity.transcript_documents(f))};{s.title};{s.path};{s.parent}",
                   lambda f=f, s=s: antigravity.parse_transcript(f, s), source(root))
    for root in _origins(raw, copilot.AGENT):
        for f in sorted(root.glob("session-state/*/events.jsonl")):
            yield f"{copilot.AGENT}/{f.parent.name}", f, _sig(f, f.with_name("workspace.yaml")), lambda f=f: copilot.parse(f), source(root)
    for root in _origins(raw, opencode.AGENT):
        for f in sorted(root.glob("export/*.json.gz")):
            yield f"{opencode.AGENT}/{f.name.split('.')[0]}", f, _sig(f), lambda f=f: opencode.parse(f), source(root)


def unreadable(raw: Path) -> Counter:
    """Conversations copied to raw/ in a format we cannot convert, by agent: they cannot be searched."""
    antigravity_files = set()
    for root in _origins(raw, antigravity.AGENT):
        readable, info = {cid for cid, _ in antigravity.transcripts(root)}, antigravity.summaries(root)
        antigravity_files |= {f for f in root.glob("conversations/*")
                              if f.suffix not in (".pb", ".db-wal", ".db-shm") and f.stem not in readable
                              and _steps(f, info) != 0}  # 0: opened and never used

    found = {
        antigravity.AGENT: antigravity_files,
        codex.AGENT: {f for root in _origins(raw, codex.AGENT) for f in root.glob("*sessions/**/rollout-*.jsonl.zst")
                      if not f.with_suffix("").exists()},
    }
    return Counter({agent: len(files) for agent, files in found.items() if files})


def _steps(f: Path, info: dict) -> int:
    """The CLI leaves the conversations opened and never used out of the summaries: count their steps."""
    steps = info.get(f.stem, antigravity.Summary()).steps
    return antigravity.step_count(f) if steps == -1 and f.suffix == ".db" else steps


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".bou-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def run(cfg: Config, rebuild: bool = False) -> tuple[Counter, list[str]]:
    manifest_file, version = cfg.text / ".manifest.json", _version(cfg)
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

    ignored = {s.where: s for s in cfg.sources.values() if s.ignore}

    def emit(agent: str, conv: Conversation, src: str) -> str | None:
        conv.source = src
        if src in ignored and ignored[src].ignores(conv.path):
            count["excluded"] += 1
            return None
        doc = render(conv)
        if doc is None:
            return None
        target = cfg.text / agent / doc[0]
        if not target.exists() or target.read_text(encoding="utf-8") != doc[1]:
            _write(target, doc[1])
            count["written"] += 1
        return f"{agent}/{doc[0]}"

    for key, path, sig, parse, src in best.values():
        sig += f";{src}"
        prev = old.get(key)
        if prev and prev["sig"] == sig and (prev["file"] is None or (cfg.text / prev["file"]).exists()):
            new[key] = prev
            continue
        try:
            new[key] = {"sig": sig, "file": emit(key.split("/")[0], parse(), src)}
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
                new[f"history/{conv.session_id}"] = {"sig": "", "file": emit(claude.AGENT, conv, source(root))}
            except Exception as e:
                errors.append(f"history {conv.session_id}: {type(e).__name__}: {e}")

    missing = []  # folders not there (a disk not mounted): their text stays
    for src in cfg.of_type(FOLDER):
        if not src.path.is_dir():
            missing.append(cfg.text / FOLDER / src.name)
            new |= {k: v for k, v in old.items() if k.startswith(f"{FOLDER}/{src.name}/")}
            continue
        for f in folders.files(src):
            key, prev = folders.target(src, f), None
            try:
                st = f.stat()
                sig = f"{st.st_size}:{st.st_mtime_ns};{src.where}"
                prev = old.get(key)
                if prev and prev["sig"] == sig and (cfg.text / key).exists():
                    new[key] = prev
                    continue
                doc = folders.render(src, f)
                if not (cfg.text / key).exists() or (cfg.text / key).read_text(encoding="utf-8") != doc:
                    _write(cfg.text / key, doc)
                    count["written"] += 1
                new[key] = {"sig": sig, "file": key}
            except FileNotFoundError:
                pass  # deleted while we were reading it
            except OSError as e:
                errors.append(f"{f}: {e}")
                if prev:
                    new[key] = {**prev, "sig": ""}

    keep = {v["file"] for v in new.values() if v["file"]}
    if not errors:
        for f in [*cfg.text.glob("*/*.md"), *cfg.text.glob(f"{FOLDER}/**/*.md")]:
            if str(f.relative_to(cfg.text)) not in keep and not any(f.is_relative_to(m) for m in missing):
                f.unlink()
                count["removed"] += 1
        for d in sorted((cfg.text / FOLDER).glob("**/"), reverse=True):  # empty folders left behind
            if d != cfg.text / FOLDER and not any(d.iterdir()):
                d.rmdir()
    count["total"] = len(keep)
    _write(manifest_file, json.dumps({"version": version, "sessions": new}, indent=0, ensure_ascii=False))
    state = cfg.load_state()
    state["build"] = {"at": datetime.now().isoformat(timespec="seconds"), "errors": errors}
    cfg.save_state(state)
    return count, errors

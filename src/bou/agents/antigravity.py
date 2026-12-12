"""Antigravity: the original .pb files are encrypted and only its local server can open them.

We run it offline on a copy and store the result in
raw/antigravity/<origin>/export/<id>.json.gz. It is the only content of raw/ that is
not a verbatim copy: if the binary ever disappears, text/ can still be rebuilt.
"""
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..conversation import Conversation, one_line, parse_time, tool_error, tool_line

AGENT = "antigravity"
SERVER = Path("/usr/share/antigravity/resources/app/extensions/antigravity/bin/language_server_linux_x64")
_T = "CORTEX_STEP_TYPE_"


def _export_path(pb: Path) -> Path:
    return pb.parent.parent / "export" / f"{pb.stem}.json.gz"


def pending(raw: Path) -> list[Path]:
    def stale(pb: Path) -> bool:
        out = _export_path(pb)
        return not out.exists() or out.stat().st_mtime_ns != pb.stat().st_mtime_ns

    return sorted(pb for pb in (raw / AGENT).glob("*/conversations/*.pb") if stale(pb))


def _run_sandboxed(pbs: list[Path], tmp: Path) -> dict[str, str]:
    conv = tmp / "home/.gemini/antigravity/conversations"
    conv.mkdir(parents=True)
    (tmp / "out").mkdir()
    for pb in pbs:
        shutil.copyfile(pb, conv / pb.name)
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--bind", str(tmp), str(tmp),
           "--unshare-net", "--unshare-pid", "--die-with-parent", "--clearenv",
           "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", str(tmp / "home"), "--setenv", "TMPDIR", str(tmp),
           sys.executable, "-I", str(Path(__file__).with_name("antigravity_export.py")),
           str(SERVER), str(tmp / "home/.gemini"), str(tmp / "out")]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if r.returncode:
        raise OSError((r.stderr.strip().splitlines() or ["failed"])[-1])
    return json.loads((tmp / "out/errors.json").read_text())


def export(raw: Path, store) -> tuple[int, list[str]]:
    """Export new or changed conversations. Returns (count, warnings)."""
    todo = pending(raw)
    if not todo:
        return 0, []
    if not SERVER.exists() or not shutil.which("bwrap"):
        return 0, [f"{len(todo)} Antigravity conversations without text: missing {'bwrap' if SERVER.exists() else SERVER}"]
    # Two origins may share an id: one batch per origin
    groups: dict[Path, list[Path]] = defaultdict(list)
    for pb in todo:
        groups[pb.parent].append(pb)
    done, warnings = 0, []
    for pbs in groups.values():
        try:
            with tempfile.TemporaryDirectory(prefix="bou-ag-") as t:
                errors = _run_sandboxed(pbs, Path(t))
                for pb in pbs:
                    if pb.stem in errors:
                        warnings.append(f"Antigravity {pb.stem}: {errors[pb.stem]}")
                        continue
                    data = gzip.compress((Path(t) / "out" / f"{pb.stem}.json").read_bytes(), mtime=0)
                    store(raw, _export_path(pb), io.BytesIO(data), pb.stat().st_mtime_ns)
                    done += 1
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            warnings.append(f"Antigravity: {len(pbs)} conversations not exported: {e}")
    return done, warnings


def _error(step: dict) -> str:
    err = step.get("error") or {}
    return err.get("userErrorMessage") or err.get("shortError") or err.get("fullError") or ""


def _project(data: dict) -> str:
    """Old conversations lack it: infer it from the open document or the first command."""
    def uris():
        yield from data["metadata"].get("workspaceUris") or []
        for s in data["steps"]:
            state = (s.get("userInput") or {}).get("activeUserState") or {}
            for doc in [state.get("activeDocument") or {}, *(state.get("openDocuments") or [])]:
                yield doc.get("workspaceUri")
        for s in data["steps"]:
            yield (s.get("runCommand") or {}).get("cwd")

    return unquote(urlparse(next(filter(None, uris()), "")).path)


def _tool(step: dict) -> tuple[str, str]:
    call = (step.get("mcpTool") or {}).get("toolCall") or (step.get("metadata") or {}).get("toolCall") or {}
    name = call.get("name") or step["type"].removeprefix(_T).lower()
    if cmd := (step.get("runCommand") or {}).get("commandLine"):
        return name, cmd
    try:
        args = json.loads(call.get("argumentsJson") or "{}")
    except json.JSONDecodeError:
        args = {}
    for k in ("TargetFile", "AbsolutePath", "DirectoryPath", "Query", "query", "Pattern", "Url", "url", "Task", "SearchPath"):
        if args.get(k):
            return name, str(args[k])
    return name, next((v for v in args.values() if isinstance(v, str)), "")


def _comments(u: dict) -> str:
    texts = []
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "comment" and isinstance(v, str):
                    texts.append(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(u.get("artifactComments"))
    return "\n\n".join(texts)


_SKIP = {"EPHEMERAL_MESSAGE", "CONVERSATION_HISTORY", "KNOWLEDGE_ARTIFACTS", "CODE_ACKNOWLEDGEMENT",
         "TASK_BOUNDARY", "COMMAND_STATUS", "CHECKPOINT",
         "ERROR_MESSAGE"}  # quotas and malformed calls: provider noise


def documents(path: Path) -> list[Path]:
    """Plans, task lists and walkthroughs of an exported conversation."""
    return sorted((path.parent.parent / "brain" / path.name.split(".")[0]).glob("*.md"))


def parse(path: Path) -> Conversation:
    data = json.loads(gzip.decompress(path.read_bytes()))
    c = Conversation(AGENT, data["cascadeId"])
    c.path = _project(data)
    for s in data["steps"]:
        kind, when = s["type"].removeprefix(_T), parse_time((s.get("metadata") or {}).get("createdAt"))
        if kind == "CHECKPOINT" and not c.first_title:
            intent = ((s.get("checkpoint") or {}).get("userIntent") or "").strip().split("\n")[0]
            c.first_title = one_line(intent, 80)
        if kind in _SKIP:
            continue
        if kind == "USER_INPUT":
            u = s.get("userInput") or {}
            c.add("user", when, u.get("userResponse") or "".join(i.get("text", "") for i in u.get("items") or []))
            c.add("user", when, _comments(u))
        elif kind == "PLANNER_RESPONSE":
            p = s.get("plannerResponse") or {}
            c.add("assistant", when, p.get("modifiedResponse") or p.get("response"))
        elif kind == "NOTIFY_USER":
            c.add("assistant", when, (s.get("notifyUser") or {}).get("notificationContent"))
        else:
            c.add("assistant", when, tool_line(*_tool(s)))
            if kind == "BROWSER_SUBAGENT":
                c.add("assistant", when, (s.get("browserSubagent") or {}).get("result"))
            run = s.get("runCommand") or {}
            if run.get("exitCode"):
                c.add("assistant", when, tool_error((run.get("combinedOutput") or {}).get("full") or f"exit {run['exitCode']}"))
            elif msg := _error(s):
                c.add("assistant", when, tool_error(msg))
    c.documents = [(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in documents(path)]
    c.title = data.get("summary") or c.first_title
    c.first_title = c.first_title or c.title
    return c

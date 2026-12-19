"""Antigravity: the original .pb files are encrypted and only its local server can open them.

We run it offline on a copy and store the result in
raw/antigravity/<origin>/export/<id>.json.gz. It is the only content of raw/ that is
not a verbatim copy: if the binary ever disappears, text/ can still be rebuilt.

The CLI and the recent versions of the app store SQLite files with undocumented protobuf inside,
but they also leave a plain transcript in brain/<id>/, which is what we read. It has every
message; compared with the database, only some provider errors and tool results are missing.
"""
import gzip
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from .. import copies
from ..conversation import Conversation, one_line, parse_time, tool_error, tool_line
from . import read_jsonl

AGENT = "antigravity"
SERVER = Path("/usr/share/antigravity/resources/app/extensions/antigravity/bin/language_server_linux_x64")
_T = "CORTEX_STEP_TYPE_"


def _export_path(pb: Path) -> Path:
    return pb.parent.parent / "export" / f"{pb.stem}.json.gz"


def pending(raw: Path) -> list[Path]:
    def stale(pb: Path) -> bool:
        out = _export_path(pb)
        return not out.exists() or out.stat().st_mtime_ns != pb.stat().st_mtime_ns

    return sorted(pb for root in copies.roots(raw, AGENT) for pb in root.glob("conversations/*.pb") if stale(pb))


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
    return name, _main_arg(args)


def _main_arg(args: dict) -> str:
    for k in ("CommandLine", "TargetFile", "AbsolutePath", "Path", "DirectoryPath", "Query", "query", "Pattern", "Url", "url", "Task", "SearchPath"):
        if args.get(k):
            return str(args[k])
    return next((v for v in args.values() if isinstance(v, str)), "")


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
    return _documents(path.parent.parent, path.name.split(".")[0])


def _documents(root: Path, cid: str) -> list[Path]:
    return sorted((root / "brain" / cid).glob("*.md"))


def _read_documents(files: list[Path]) -> list[tuple[str, str]]:
    return [(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in files]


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
    c.documents = _read_documents(documents(path))
    c.title = data.get("summary") or c.first_title
    c.first_title = c.first_title or c.title
    return c


# --- Plain transcripts --------------------------------------------------------

SUMMARIES = "conversation_summaries.db"
_LOG = ".system_generated/logs/transcript_full.jsonl"
_REQUEST = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.S)
_STAMPS = re.compile(r"\A(?:(?:Created|Completed) At: .*\n?)+")
_EXIT = re.compile(r"^(?:Command exited with code|Exit code:) [1-9]", re.M)


@dataclass(frozen=True)
class Summary:
    title: str = ""
    path: str = ""
    parent: str = ""
    steps: int = -1  # unknown


def _query(path: Path, sql: str) -> list[tuple] | None:
    """Rows from a copy of a SQLite database, with its WAL; None if it cannot be read."""
    with tempfile.TemporaryDirectory(prefix="bou-ag-") as t:  # SQLite would write next to the original
        for name in (path.name, path.name + "-wal"):
            if (path.parent / name).exists():
                (Path(t) / name).write_bytes((path.parent / name).read_bytes())
        try:
            with closing(sqlite3.connect(Path(t) / path.name)) as db:
                return db.execute(sql).fetchall()
        except sqlite3.DatabaseError:
            return None


def step_count(conversation: Path) -> int:
    """Steps in a conversation's .db, for those missing from the summaries; -1 if it cannot be read."""
    rows = _query(conversation, "SELECT count(*) FROM steps")
    return rows[0][0] if rows else -1


def summaries(root: Path) -> dict[str, Summary]:
    """Title and folder of each conversation: the transcripts do not have them."""
    if not (root / SUMMARIES).exists():
        return {}
    rows = _query(root / SUMMARIES, "SELECT conversation_id, title, workspace_uris, parent_conversation_id, step_count"
                                    " FROM conversation_summaries")
    if rows is None:
        return {}  # copied while it was being written: the next import fixes it
    out = {}
    for cid, title, uris, parent, steps in rows:
        try:
            uri = next(iter(json.loads(uris or "[]") or []), "")
        except json.JSONDecodeError:
            uri = ""
        out[cid] = Summary(title or "", unquote(urlparse(uri).path), parent or "", steps or 0)
    return out


def transcripts(root: Path) -> list[tuple[str, Path]]:
    """(id, file) of the conversations to read from their transcript: those without a newer export."""
    found = ((f.parents[2].name, f) for f in sorted(root.glob(f"brain/*/{_LOG}")))
    return [(cid, f) for cid, f in found
            if (root / f"conversations/{cid}.db").exists() or not (root / f"export/{cid}.json.gz").exists()]


def transcript_documents(path: Path) -> list[Path]:
    return _documents(path.parents[4], path.parents[2].name)


def parse_transcript(path: Path, summary: Summary) -> Conversation:
    c = Conversation(AGENT, path.parents[2].name, path=summary.path, title=summary.title)
    steps = list(read_jsonl(path))
    if summary.parent or not any(s.get("type") == "USER_INPUT" for s in steps):
        return c  # subagent: stays in raw/ only
    for s in steps:
        kind, when, text = s.get("type"), parse_time(s.get("created_at")), s.get("content") or ""
        if kind == "USER_INPUT":
            m = _REQUEST.search(text)
            c.add("user", when, m[1] if m else text)
        elif kind == "PLANNER_RESPONSE":
            if s.get("model"):
                c.models.add(s["model"])
            c.add("assistant", when, text)
            for call in s.get("tool_calls") or []:
                c.add("assistant", when, tool_line(call.get("name") or "tool", _main_arg(call.get("args") or {})))
        elif kind in _SKIP or kind == "SYSTEM_MESSAGE":
            continue
        elif s.get("status") == "ERROR":
            c.add("assistant", when, tool_error(s.get("error") or _STAMPS.sub("", text)))
        elif s.get("exit_code") or _EXIT.search(text[:600]):
            c.add("assistant", when, tool_error(_STAMPS.sub("", text)))
    c.documents = _read_documents(transcript_documents(path))
    return c

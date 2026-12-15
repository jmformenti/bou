"""OpenCode: every session lives in one SQLite database, opencode.db.

Copying it whole on each sync would be too much, so each session goes to
raw/opencode/<origin>/export/<id>.json.gz, with its rows exactly as they are in the database.
Recent versions write to session_v2, session_message and session_part; older ones, to
session, message and part. After the migration both sets exist and only the first one grows.
"""
import gzip
import io
import json
import shutil
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from ..conversation import Conversation, parse_time, tool_error, tool_line
from . import tool_summary

AGENT = "opencode"
DB = "opencode.db"
_SESSIONS = ("session_v2", "session")
_ROWS = {"session_message": "session_id, seq", "session_part": "session_id, message_id, ordinal",
         "message": "session_id, time_created, id", "part": "session_id, message_id, id"}


def _read(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()))


def _ids(data: dict) -> set[str]:
    return {r["id"] for t in ("session_message", "message", "part") for r in data.get(t, ())}


def _export(db: sqlite3.Connection, out: Path, raw: Path, store) -> Counter:
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")  # one consistent snapshot, even if OpenCode is running
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    changed: dict[str, int] = defaultdict(int)
    for t in (*_SESSIONS, *_ROWS):
        if t in tables:
            key = "id" if t in _SESSIONS else "session_id"
            for sid, at in db.execute(f"SELECT {key}, max(time_updated) FROM {t} GROUP BY {key}"):
                changed[sid] = max(changed[sid], at or 0)
    count = Counter()
    for sid, at in changed.items():
        target, mtime_ns = out / f"{sid}.json.gz", at * 1_000_000
        if target.exists() and target.stat().st_mtime_ns == mtime_ns:
            count["unchanged"] += 1
            continue
        data = {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} WHERE id = ?", (sid,))] for t in _SESSIONS if t in tables}
        data |= {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} WHERE session_id = ? ORDER BY {order}", (sid,))]
                 for t, order in _ROWS.items() if t in tables}
        # Undoing a message deletes its rows: then the previous export is kept as a version
        lost = target.exists() and not _ids(_read(target)) <= _ids(data)
        packed = gzip.compress(json.dumps(data, ensure_ascii=False).encode(), mtime=0)
        count[store(raw, target, io.BytesIO(packed), mtime_ns, keep_old=lost)] += 1
    return count


def export(raw: Path, src: Path, out: Path, store) -> Counter:
    """Export the sessions that are new or have changed."""
    path = src / DB
    if not path.exists():
        return Counter()
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            return _export(db, out, raw, store)
    except sqlite3.OperationalError:
        # SQLite cannot open a WAL database read-only without its -shm file: use a copy
        with tempfile.TemporaryDirectory(prefix="bou-oc-") as t:
            for f in (path, path.with_name(DB + "-wal")):
                if f.exists():
                    shutil.copyfile(f, Path(t) / f.name)
            with closing(sqlite3.connect(Path(t) / DB)) as db:
                return _export(db, out, raw, store)


def _tool(c: Conversation, when, name: str, state: dict) -> None:
    c.add("assistant", when, tool_line(name, tool_summary(state.get("input"))))
    meta, error = state.get("metadata") or {}, state.get("error")
    output = state.get("output") or "\n".join(b.get("text") or "" for b in state.get("content") or [])
    if state.get("status") == "error":
        c.add("assistant", when, tool_error((error.get("message") if isinstance(error, dict) else error) or output))
    elif meta.get("exit"):
        c.add("assistant", when, tool_error(output or f"exit {meta['exit']}"))
    elif name == "question":  # the answers are written by the person
        c.add("user", when, output)


def _parse_new(c: Conversation, data: dict) -> None:
    parts = defaultdict(list)  # answers whose content was not folded into the message
    for p in data.get("session_part", ()):
        parts[p["message_id"]].append(json.loads(p["data"]))
    for row in data["session_message"]:
        d, when = json.loads(row["data"]), parse_time(row["time_created"])
        if row["type"] == "user":
            c.add("user", when, d.get("text"))
        elif row["type"] == "assistant":
            if model := (d.get("model") or {}).get("id"):
                c.models.add(model)
            for b in d.get("content") or parts[row["id"]]:
                if b.get("type") == "text":
                    c.add("assistant", when, b.get("text"))
                elif b.get("type") == "tool":
                    _tool(c, when, b.get("name") or "tool", b.get("state") or {})


def _parse_old(c: Conversation, data: dict) -> None:
    parts = defaultdict(list)
    for p in data.get("part", ()):
        parts[p["message_id"]].append(json.loads(p["data"]))
    for row in data.get("message", ()):
        d, when = json.loads(row["data"]), parse_time(row["time_created"])
        role = "user" if d.get("role") == "user" else "assistant"
        if role == "assistant" and d.get("modelID"):
            c.models.add(d["modelID"])
        for b in parts[row["id"]]:
            if b.get("type") == "text" and not b.get("synthetic"):
                c.add(role, when, b.get("text"))
            elif b.get("type") == "tool":
                _tool(c, when, b.get("tool") or "tool", b.get("state") or {})


def parse(path: Path) -> Conversation:
    data = _read(path)
    c = Conversation(AGENT, path.name.split(".")[0])
    session = next((data[t][0] for t in _SESSIONS if data.get(t)), {})
    if session.get("parent_id"):
        return c  # subagent: stays in raw/ only
    c.path = session.get("directory") or ""
    title = session.get("title") or ""
    c.title = "" if title.startswith("New session - ") else title
    (_parse_new if data.get("session_message") else _parse_old)(c, data)
    return c

"""Codex: sessions/YYYY/MM/DD/rollout-*.jsonl, with titles in session_index.jsonl."""
import json
import re
from pathlib import Path

from ..conversation import Conversation, parse_time, tool_error, tool_line
from . import read_jsonl

AGENT = "codex"
_REQUEST = "## My request for Codex:"
_FAILED = re.compile(r"(?:exited with code|exit code:?|\"exit_code\":)\s*([1-9]\d*)", re.I)


def titles(root: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    f = root / "session_index.jsonl"
    for d in read_jsonl(f) if f.exists() else ():
        if d.get("id") and d.get("thread_name"):
            out.setdefault(d["id"], []).append(d["thread_name"])
    return out


def _summary(p: dict) -> str:
    if p["type"] == "custom_tool_call":
        files = re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", p.get("input") or "", re.M)
        return ", ".join(files) or (p.get("input") or "")
    try:
        args = json.loads(p.get("arguments") or "{}")
    except json.JSONDecodeError:
        return p.get("arguments") or ""
    for k in ("cmd", "command", "url", "query", "explanation", "chars"):
        if args.get(k):
            return args[k] if isinstance(args[k], str) else " ".join(map(str, args[k]))
    return next((v for v in args.values() if isinstance(v, str)), "")


def _failure(output) -> str:
    text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    if not _FAILED.search(text[:600]):
        return ""
    body = text.split("Output:\n", 1)[-1] if "Output:\n" in text else text
    return tool_error(body)


def parse(path: Path, names: dict[str, list[str]]) -> Conversation:
    c = Conversation(AGENT, path.stem[-36:])
    for d in read_jsonl(path):
        p, when = d.get("payload") or {}, parse_time(d.get("timestamp"))
        kind, sub = d.get("type"), p.get("type")
        if kind == "session_meta":
            c.session_id, c.path = p.get("id") or c.session_id, p.get("cwd") or ""
        elif kind == "turn_context" and p.get("model"):
            c.models.add(p["model"])
        elif kind == "event_msg" and sub == "user_message":
            c.add("user", when, (p.get("message") or "").split(_REQUEST)[-1])
            if p.get("images") or p.get("local_images"):
                c.add("user", when, "📎 *image*")
        elif kind == "response_item" and sub == "message" and p.get("role") == "assistant":
            c.add("assistant", when, "\n\n".join(b.get("text", "") for b in p.get("content") or []))
        elif kind == "response_item" and sub in ("function_call", "custom_tool_call"):
            c.add("assistant", when, tool_line(p.get("name", "tool"), _summary(p)))
        elif kind == "response_item" and sub in ("function_call_output", "custom_tool_call_output"):
            c.add("assistant", when, _failure(p.get("output")))
    if c.session_id in names:
        c.first_title, c.title = names[c.session_id][0], names[c.session_id][-1]
    return c

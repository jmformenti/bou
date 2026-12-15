"""GitHub Copilot CLI and SDK: session-state/<id>/events.jsonl, with the title in workspace.yaml."""
import re
from pathlib import Path

from ..conversation import Conversation, parse_time, tool_error, tool_line
from . import read_jsonl, tool_summary

AGENT = "copilot"


def _title(path: Path) -> str:
    """Only names chosen by the person: the automatic one is the first prompt, cut."""
    f = path.with_name("workspace.yaml")
    text = f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
    if not re.search(r"^user_named: true\s*$", text, re.M):
        return ""
    m = re.search(r"^name: (?![|>])(.+)$", text, re.M)
    return m[1].strip().strip("\"'") if m else ""


def parse(path: Path) -> Conversation:
    c = Conversation(AGENT, path.parent.name, title=_title(path))
    tools: dict[str, str] = {}
    for d in read_jsonl(path):
        data, when, kind = d.get("data") or {}, parse_time(d.get("timestamp")), d.get("type")
        if kind in ("session.start", "session.resume"):
            c.path = c.path or (data.get("context") or {}).get("cwd") or ""
        if d.get("agentId") or data.get("parentToolCallId"):
            continue  # subagents
        if kind == "user.message":
            if data.get("source") in (None, "", "user"):  # otherwise written by an agent or a skill
                c.add("user", when, data.get("content"))
        elif kind == "assistant.message":
            if data.get("model"):
                c.models.add(data["model"])
            c.add("assistant", when, data.get("content"))
        elif kind == "tool.execution_start":
            name = tools[data.get("toolCallId")] = data.get("toolName") or "tool"
            c.add("assistant", when, tool_line(name, tool_summary(data.get("arguments"))))
        elif kind == "tool.execution_complete":
            if data.get("success") is False:
                c.add("assistant", when, tool_error((data.get("error") or {}).get("message") or ""))
            elif tools.get(data.get("toolCallId")) == "ask_user":  # the answer is written by the person
                c.add("user", when, (data.get("result") or {}).get("content"))
    return c

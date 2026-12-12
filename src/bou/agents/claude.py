"""Claude Code: projects/<path>/<session>.jsonl and history.jsonl."""
import re
from pathlib import Path

from ..conversation import Conversation, fence, parse_time, tool_error, tool_line
from . import read_jsonl

AGENT = "claude-code"
MAX_PASTE = 4000
_REMINDER = re.compile(r"<system-reminder\b.*?</system-reminder[^>]*>", re.S)
_PASTED = re.compile(r"</?pasted_content[^>]*>")
_NOISE = re.compile(
    r"<(task-notification|local-command-caveat|local-command-stdout|local-command-stderr|bash-stdout|bash-stderr)\b"
)


def _tag(text: str, name: str) -> str:
    m = re.search(rf"<{name}>(.*?)</{name}>", text, re.S)
    return m[1].strip() if m else ""


def clean_user(text: str) -> str:
    """Keep only what the person wrote."""
    text = _REMINDER.sub("", text).strip()
    if _NOISE.match(text) or text.startswith(("[Request interrupted", "<command-name>")):
        return ""  # system notices and local commands such as /model
    if text.startswith("<command-message>"):
        return f"{_tag(text, 'command-name')} {_tag(text, 'command-args')}".strip()
    if text.startswith("<bash-input>"):
        return f"`! {_tag(text, 'bash-input')}`"
    return _PASTED.sub("", text).strip()


def _summary(name: str, inp: dict) -> str:
    if name == "Bash":
        return " · ".join(str(inp[k]) for k in ("description", "command") if inp.get(k))
    for k in ("file_path", "notebook_path", "query", "url", "pattern", "skill", "description", "subject"):
        if inp.get(k):
            return " ".join(str(inp[x]) for x in (k, "args") if inp.get(x))
    return next((v for v in inp.values() if isinstance(v, str)), "")


def _blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def _result_text(b: dict) -> str:
    return "\n".join(x.get("text", "") for x in _blocks(b.get("content")))


def parse(path: Path) -> Conversation:
    c = Conversation(AGENT, path.stem)
    tools: dict[str, str] = {}
    custom = ""
    for d in read_jsonl(path):
        kind = d.get("type")
        if kind == "ai-title":
            c.title = d.get("aiTitle") or c.title
            c.first_title = c.first_title or c.title
        elif kind == "custom-title":
            custom = d.get("customTitle") or custom
        c.path = c.path or d.get("cwd") or ""
        if d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary") or d.get("isApiErrorMessage"):
            continue
        when = parse_time(d.get("timestamp"))
        if kind == "attachment":
            a = d.get("attachment") or {}
            origin = a.get("origin") if isinstance(a.get("origin"), dict) else {}
            if a.get("type") == "queued_command" and a.get("commandMode") == "prompt" and origin.get("kind", "human") == "human":
                c.add("user", when, "\n\n".join(clean_user(b.get("text", "")) for b in _blocks(a.get("prompt"))))
        elif kind == "user":
            for b in _blocks((d.get("message") or {}).get("content")):
                if b.get("type") == "text":
                    c.add("user", when, clean_user(b.get("text", "")))
                elif b.get("type") == "image":
                    c.add("user", when, "📎 *image*")
                elif b.get("type") == "tool_result":
                    name, text = tools.get(b.get("tool_use_id"), ""), _result_text(b)
                    if b.get("is_error"):
                        c.add("assistant", when, tool_error(text))
                    elif name == "AskUserQuestion":  # the answers are also written by the person
                        c.add("user", when, text)
                    elif name == "ExitPlanMode" and "## Approved Plan" in text:
                        c.add("assistant", when, "Approved plan:\n\n" + text.split("\n", text[: text.index("## Approved Plan")].count("\n") + 1)[-1])
        elif kind == "assistant":
            m = d.get("message") or {}
            if (model := m.get("model")) and not model.startswith("<"):
                c.models.add(model)
            for b in _blocks(m.get("content")):
                if b.get("type") == "text":
                    c.add("assistant", when, b.get("text"))
                elif b.get("type") == "tool_use":
                    tools[b.get("id")] = b.get("name", "")
                    c.add("assistant", when, tool_line(b.get("name", "tool"), _summary(b.get("name", ""), b.get("input") or {})))
    c.title = custom or c.title
    return c


def _paste(root: Path, p: dict) -> str:
    text = p.get("content")
    if text is None and p.get("contentHash"):
        f = root / "paste-cache" / f"{p['contentHash']}.txt"
        text = f.read_text(errors="replace") if f.exists() else None
    if not text:
        return ""
    return fence(text if len(text) <= MAX_PASTE else text[:MAX_PASTE] + "\n… [truncated]")


def parse_history(root: Path, known: set[str]) -> list[Conversation]:
    """Sessions without a transcript: only the prompts remain."""
    found: dict[str, Conversation] = {}
    for d in read_jsonl(root / "history.jsonl"):
        sid, text = d.get("sessionId"), (d.get("display") or "").strip()
        if not sid or sid in known or text in ("exit", "quit") or (text.startswith("/") and " " not in text):
            continue
        c = found.setdefault(sid, Conversation(AGENT, sid, path=d.get("project") or "", partial=True))
        pastes = [_paste(root, p) for p in (d.get("pastedContents") or {}).values() if isinstance(p, dict)]
        c.add("user", parse_time(d.get("timestamp")), "\n\n".join([text, *filter(None, pastes)]))
    return list(found.values())

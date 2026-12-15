"""Common conversation model and its Markdown."""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime

from .secrets import redact

MAX_ERROR = 1500
MAX_TOOL_LINE = 200
USER, ASSISTANT = "## 👤 User", "## 🤖 Assistant"


@dataclass
class Message:
    role: str  # user | assistant
    time: datetime | None
    parts: list[str]


@dataclass
class Conversation:
    agent: str
    session_id: str
    path: str = ""
    origin: str = ""  # folder in raw/: the machine or container, plus the agent folder if it has several
    title: str = ""
    first_title: str = ""  # names the file: stays fixed even if the title changes
    models: set[str] = field(default_factory=set)
    partial: bool = False
    messages: list[Message] = field(default_factory=list)
    documents: list[tuple[str, str]] = field(default_factory=list)  # (name, Markdown) written by the agent

    def add(self, role: str, time: datetime | None, part: str | None) -> None:
        part = (part or "").strip()
        if not part:
            return
        if self.messages and self.messages[-1].role == role == "assistant":
            last = self.messages[-1].parts
            # Consecutive tool lines form a single list
            if part.startswith("- 🔧") and last[-1].startswith("- 🔧"):
                last[-1] += "\n" + part
            else:
                last.append(part)
        else:
            self.messages.append(Message(role, time, [part]))

    @property
    def date(self) -> datetime | None:
        return next((m.time for m in self.messages if m.time), None)

    @property
    def updated(self) -> datetime | None:
        return max((m.time for m in self.messages if m.time), default=None)


def parse_time(value) -> datetime | None:
    """ISO 8601 or epoch (seconds or milliseconds) to local time."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 10**11 else value)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)


def slugify(text: str, maxlen: int = 50) -> str:
    text = re.sub(r"[^\w\s-]", "", text or "").strip().lower()
    return re.sub(r"[\s_-]+", "-", text)[:maxlen].strip("-") or "session"


def yaml_str(s) -> str:
    return json.dumps("" if s is None else str(s), ensure_ascii=False)


def fence(text: str, lang: str = "") -> str:
    ticks = "```"
    while ticks in text:
        ticks += "`"
    return f"{ticks}{lang}\n{text}\n{ticks}"


def one_line(text: str, limit: int = MAX_TOOL_LINE) -> str:
    # Redact before truncating: half a token would go unrecognised
    text = re.sub(r"\s+", " ", redact(text)).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def tool_line(name: str, summary: str = "") -> str:
    return f"- 🔧 {name}: {one_line(summary)}" if summary.strip() else f"- 🔧 {name}"


def tool_error(text: str) -> str:
    text = redact(re.sub(r"\x1b\[[0-9;]*m", "", text)).strip()
    if len(text) > MAX_ERROR:
        text = text[:MAX_ERROR] + f"\n… [{len(text) - MAX_ERROR} characters truncated]"
    return "❌ Error:\n\n" + fence(text) if text else ""


def first_line(text: str) -> str:
    return one_line(next((l for l in text.splitlines() if l.strip()), ""), 80)


def demote_headings(text: str) -> str:
    """Push headings two levels down, so a document does not look like messages."""
    out, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        out.append("##" + line if not fenced and re.match(r"#{1,4} ", line) else line)
    return "\n".join(out)


def render(c: Conversation) -> tuple[str, str] | None:
    """Return (file name, Markdown), or None if the conversation is empty."""
    if not c.messages or c.date is None:
        return None
    opening = next((m.parts[0] for m in c.messages if m.role == "user"), c.messages[0].parts[0])
    title = one_line(c.title or first_line(opening), 120)
    name = redact(c.first_title) or first_line(opening)
    head = [
        "---",
        f"title: {yaml_str(title)}",
        f"agent: {c.agent}",
        f"origin: {yaml_str(c.origin)}",
        f"session_id: {yaml_str(c.session_id)}",
        f"date: {c.date:%Y-%m-%dT%H:%M:%S}",
        f"updated: {c.updated:%Y-%m-%dT%H:%M:%S}",
        f"project: {yaml_str(c.path)}",
    ]
    if c.models:
        head.append(f"models: [{', '.join(yaml_str(m) for m in sorted(c.models))}]")
    if c.partial:
        head.append("partial: true")
    out = ["\n".join(head + ["---"]), f"# {title}"]
    if c.partial:
        out.append("> Only the prompts remain: the transcript was deleted before it could be archived.")
    day = c.date.date()
    for m in c.messages:
        h = USER if m.role == "user" else ASSISTANT
        if m.time:
            h += f" · {m.time:%H:%M}" if m.time.date() == day else f" · {m.time:%Y-%m-%d %H:%M}"
            day = m.time.date()
        out.append(h)
        out += m.parts
    for doc_name, text in c.documents:
        out += [f"## 📄 {doc_name}", demote_headings(text.strip())]
    return f"{c.date:%Y-%m-%d}-{slugify(name)}-{c.session_id[-8:]}.md", redact("\n\n".join(out) + "\n")

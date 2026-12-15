"""Converters: each module reads raw/ and yields Conversation objects."""
import json
from pathlib import Path
from typing import Iterator


def read_jsonl(path: Path) -> Iterator[dict]:
    """Skip incomplete lines: the session may be open while it is copied."""
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(d, dict):
                yield d


def tool_summary(args) -> str:
    """The argument that best tells what a tool call did."""
    if not isinstance(args, dict):
        return args if isinstance(args, str) else ""
    if args.get("command"):
        return " · ".join(str(args[k]) for k in ("description", "command") if args.get(k))
    for k in ("filePath", "file_path", "path", "pattern", "query", "sql", "url", "skill", "description"):
        if args.get(k):
            return str(args[k])
    return next((v for v in args.values() if isinstance(v, str)), "")

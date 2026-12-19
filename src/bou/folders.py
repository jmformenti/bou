"""Folder sources: Markdown and text read in place, never copied to raw/.

Each file becomes text/folder/<source>/<its path in the folder>.md, with the secrets hidden like in
conversations. When the original goes, so does its text; when the whole folder is missing (a disk not
mounted), its text stays until the folder is back.
"""
import os
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from .config import FOLDER, Source
from .conversation import yaml_str
from .secrets import redact

SUFFIXES = {".md", ".markdown", ".txt"}
MAX_SIZE = 1 << 20  # bigger files are left out: not notes


def files(source: Source) -> Iterator[Path]:
    """The documents of the folder: no hidden folders or files, nothing ignored, nothing too big."""
    for d, dirs, names in os.walk(source.path):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for name in sorted(names):
            f = Path(d) / name
            if name.startswith(".") or f.suffix.lower() not in SUFFIXES or f.is_symlink() or source.ignores(str(f)):
                continue
            try:
                if f.stat().st_size <= MAX_SIZE:
                    yield f
            except FileNotFoundError:
                pass  # deleted while we were looking


def target(source: Source, f: Path) -> str:
    """Its file in text/, relative to text/."""
    rel = f.relative_to(source.path).as_posix()
    return f"{FOLDER}/{source.name}/{rel if f.suffix == '.md' else rel + '.md'}"


def ref(source: Source, f: Path) -> str:
    """Its id: the source's name and the path in the folder, without the extension."""
    return f"{source.name}/{f.relative_to(source.path).with_suffix('').as_posix()}"


def _title(text: str, f: Path) -> str:
    if m := re.match(r"---\n(?:.*\n)*?title:\s*(.+)\n(?:.*\n)*?---\n", text):
        return m[1].strip().strip("\"'")
    if m := re.search(r"^# (.+)$", text, re.M):
        return m[1].strip()
    return f.stem


def render(source: Source, f: Path) -> str:
    text = f.read_text(encoding="utf-8", errors="replace")
    when = datetime.fromtimestamp(f.stat().st_mtime)
    head = [
        "---",
        f"title: {yaml_str(_title(text, f))}",
        f"agent: {FOLDER}",
        f"source: {yaml_str(source.where)}",
        f"ref: {yaml_str(ref(source, f))}",
        f"date: {when:%Y-%m-%dT%H:%M:%S}",
        f"updated: {when:%Y-%m-%dT%H:%M:%S}",
        f"project: {yaml_str(str(f))}",
        "---",
    ]
    return redact("\n".join(head) + "\n\n" + text.rstrip("\n") + "\n")

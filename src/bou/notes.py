"""The user's own notes: second source of truth, in a local git (shared with wiki/)."""
import os
import subprocess
from datetime import datetime
from pathlib import Path

from . import index
from .config import Config
from .conversation import first_line, slugify, yaml_str
from .secrets import redact


def add(cfg: Config, text: str, title: str = "", source: str = "user", project: str = "") -> Path:
    """Save a note to notes/inbox/ and make it searchable right away."""
    if project:
        cfg.project(project)  # an unknown name is an error: nothing is saved
    text = redact(text.strip())
    title = redact(title.strip()) or first_line(text).lstrip("# ")
    now = datetime.now()
    inbox = cfg.notes / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    head = f"---\ntitle: {yaml_str(title)}\ndate: {now:%Y-%m-%dT%H:%M:%S}\nsource: {yaml_str(source)}\n"
    head += (f"project: {yaml_str(project)}\n" if project else "") + "---\n\n"
    base, n = f"{now:%Y-%m-%d}-{slugify(title)}", 1
    while True:
        path = inbox / (f"{base}.md" if n == 1 else f"{base}-{n}.md")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(head + text + "\n")
    index.update(cfg)
    return path


def commit(cfg: Config, message: str = "") -> str:
    """Commit notes/ and wiki/ if they changed. Returns the latest commit."""
    git = ["git", "-C", str(cfg.home)]
    subprocess.run([*git, "add", "-A"], check=True)
    if subprocess.run([*git, "diff", "--cached", "--quiet"]).returncode:
        subprocess.run([*git, "commit", "-qm", message or f"Notes and wiki {datetime.now():%Y-%m-%d %H:%M}"], check=True)
    return subprocess.run([*git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()

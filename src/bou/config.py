"""Where the data lives and where each agent's conversations come from."""
import json
import os
import socket
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class BouError(Exception):
    """Error shown to the user without a traceback."""


@dataclass(frozen=True)
class AgentSpec:
    name: str
    dirs: tuple[str, ...]  # relative to the home folder
    paths: tuple[str, ...]  # what gets copied; everything else (credentials included) is ignored
    skip: tuple[str, ...] = ()  # file suffixes to leave out


_ANTIGRAVITY = ("conversations", "implicit", "brain", "annotations", "knowledge",
                "conversation_summaries.db", "conversation_summaries.db-wal")  # not browser_recordings: gigabytes of frames
AGENTS = {
    a.name: a
    for a in (
        AgentSpec("claude-code", (".claude",), ("projects", "history.jsonl", "plans", "paste-cache")),
        AgentSpec("codex", (".codex",), ("sessions", "archived_sessions", "session_index.jsonl")),
        AgentSpec(
            "antigravity",
            (".gemini/antigravity", ".gemini/antigravity-ide", ".gemini/antigravity-cli"),
            _ANTIGRAVITY,
            (".png", ".webp"),  # browser screenshots
        ),
        AgentSpec("copilot", (".copilot",), ("session-state",), (".lock",)),
        AgentSpec("opencode", (".local/share/opencode",), ()),  # a database: see agents/opencode.py
    )
}


def tilde(path: str | Path) -> str:
    """An absolute path, with the home folder as ~: how sources are saved, shown and searched."""
    path = Path(os.path.abspath(Path(path).expanduser()))
    return f"~/{path.relative_to(Path.home())}" if path.is_relative_to(Path.home()) else str(path)


def config_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "bou" / "config.toml"


@dataclass(frozen=True)
class Backup:
    repo: Path
    password_file: Path
    exclude: tuple[str, ...] = ()  # restic patterns


@dataclass
class Config:
    home: Path
    folders: dict[str, list[Path]] = field(default_factory=dict)  # overrides of the default folders
    machine: str = field(default_factory=socket.gethostname)
    backup: Backup | None = None
    exclude: dict[str, list[str]] = field(default_factory=dict)  # agent -> folders left out of text/
    projects: dict[str, list[str]] = field(default_factory=dict)  # name -> other folder names it goes by
    wiki_code: dict[str, Path] = field(default_factory=dict)  # project -> its git repository
    wiki_model: str = ""  # empty: Claude Code's default
    wiki_max_usd: float = 5  # per run

    raw = property(lambda s: s.home / "raw")
    text = property(lambda s: s.home / "text")
    notes = property(lambda s: s.home / "notes")
    wiki = property(lambda s: s.home / "wiki")
    db = property(lambda s: s.home / "index.db")
    vectors = property(lambda s: s.home / "vectors.db")
    state_file = property(lambda s: s.home / "state.json")

    def agent_dirs(self, agent: str) -> list[Path]:
        return self.folders.get(agent) or [Path.home() / d for d in AGENTS[agent].dirs]

    def load_state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except FileNotFoundError:
            return {}

    def save_state(self, state: dict) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
        os.replace(tmp, self.state_file)


def load() -> Config:
    data = {}
    if config_file().exists():
        data = tomllib.loads(config_file().read_text())
    home = os.environ.get("BOU_HOME") or data.get("home")
    if not home:
        raise BouError("Data folder not configured. Run: bou init /path/to/data")
    home = Path(home).expanduser()
    if not (home / "raw").is_dir():
        raise BouError(f"{home}/raw not found. Is the disk mounted? (if new: bou init {home})")
    folders = {a: [Path(p).expanduser() for p in ps] for a, ps in data.get("folders", {}).items()}
    if unknown := set(folders) - set(AGENTS):
        raise BouError(f"Unknown agents in {config_file()}: {', '.join(sorted(unknown))}")
    exclude = data.get("exclude", {})
    if unknown := set(exclude) - set(AGENTS):
        raise BouError(f"Unknown agents in [exclude], {config_file()}: {', '.join(sorted(unknown))}")
    if not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in exclude.values()):
        raise BouError(f'[exclude] needs lists in {config_file()}, e.g. copilot = ["*/eval/*"]')
    backup = None
    # BOU_HOME points to some other data: never mix it into the configured backup
    if (b := data.get("backup")) and "BOU_HOME" not in os.environ:
        if "repo" not in b:
            raise BouError(f"[backup] needs repo in {config_file()}")
        password = Path(b.get("password_file") or config_file().with_name("backup-password")).expanduser()
        backup = Backup(Path(b["repo"]).expanduser(), password, tuple(b.get("exclude", ())))
    projects = data.get("projects", {})
    if not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in projects.values()):
        raise BouError(f'[projects] needs lists in {config_file()}, e.g. my-app = ["old-name"]')
    projects = {name.lower(): [x.lower() for x in v] for name, v in projects.items()}
    wiki = data.get("wiki", {})
    code = {name: Path(p).expanduser() for name, p in wiki.get("code", {}).items()}
    return Config(home, folders, backup=backup, exclude=exclude, projects=projects, wiki_code=code, wiki_model=wiki.get("model", ""),
                  wiki_max_usd=wiki.get("max_usd", 5))

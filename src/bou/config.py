"""Where the data lives and where each agent's conversations come from."""
import json
import os
import re
import socket
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from functools import cache
from datetime import timedelta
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


def default_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "bou"


TICK = timedelta(minutes=10)  # how often cron starts `bou run`: nothing can be done more often
DURATION = re.compile(r"(\d+)([mhd])")
UNITS = {"m": "minutes", "h": "hours", "d": "days"}
PROJECT = re.compile(r"[\w.-]+")


@dataclass(frozen=True)
class Backup:
    repo: Path
    password_file: Path
    exclude: tuple[str, ...] = ()  # restic patterns
    every: timedelta = timedelta(days=1)


@dataclass(frozen=True)
class Wiki:
    projects: tuple[str, ...]
    code: dict[str, Path] = field(default_factory=dict)  # project -> its git repository
    update: timedelta = timedelta(days=7)
    tidy: timedelta = timedelta(days=30)
    max_usd: float = 5  # per run


HOSTNAME = Path("/etc/hostname")  # the static name on Linux


@cache
def machine_name() -> str:
    """This computer's name, for raw/<agent>/<machine>: it must not change, or everything gets copied again.
    macOS takes the host name from the network it is on (Mac.lan, a VPN's name…), so ask for the one set in its
    settings; on Linux the static name, in case the current one came from DHCP."""
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                return f"{r.stdout.strip()}.local"
        else:
            for line in HOSTNAME.read_text().splitlines():
                if (line := line.split("#")[0].strip()):
                    return line
    except (OSError, subprocess.SubprocessError):
        pass
    return socket.gethostname()


MACHINE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass
class Config:
    home: Path
    folders: dict[str, list[Path]] = field(default_factory=dict)  # overrides of the default folders
    machine: str = field(default_factory=machine_name)
    every: timedelta = timedelta(hours=1)  # import and convert
    containers: bool = True
    skip: list[str] = field(default_factory=list)  # sessions opened in these folders stay out of text/
    aliases: dict[str, list[str]] = field(default_factory=dict)  # project -> other folder names it goes by
    backup: Backup | None = None
    wiki_settings: Wiki | None = None  # `wiki` is the folder
    semantic: bool = False
    errors: list[str] = field(default_factory=list)  # in the settings: what was left out because of them

    raw = property(lambda s: s.home / "raw")
    text = property(lambda s: s.home / "text")
    notes = property(lambda s: s.home / "notes")
    wiki = property(lambda s: s.home / "wiki")
    db = property(lambda s: s.home / "index.db")
    vectors = property(lambda s: s.home / "vectors.db")
    state_file = property(lambda s: s.home / "state.json")
    log = property(lambda s: s.home / "bou.log")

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


class _Invalid(Exception):
    pass


def duration(text, least: timedelta = TICK) -> timedelta:
    m = DURATION.fullmatch(text) if isinstance(text, str) else None
    if not m:
        raise _Invalid(f'{text!r} is not a duration: use minutes, hours or days, e.g. "30m", "1h", "7d"')
    value = timedelta(**{UNITS[m[2]]: int(m[1])})
    if value < least:
        raise _Invalid(f"{text} is too often: at least {show(least)}")
    return value


def show(d: timedelta) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if d.total_seconds() % n == 0:
            return f"{int(d.total_seconds() // n)}{unit}"
    return str(d)


def _strings(value, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise _Invalid(f"{what} needs a list of texts, e.g. [\"a\", \"b\"]")
    return value


def _table(data: dict, name: str, keys: set[str], label: str = "") -> dict:
    value, label = data.get(name, {}), label or name
    if not isinstance(value, dict):
        raise _Invalid(f"{label} must be a section: [{label}]")
    if unknown := sorted(set(value) - keys):
        raise _Invalid(f"unknown {'key' if len(unknown) == 1 else 'keys'} in [{label}]: {', '.join(unknown)}")
    return value


def _flag(section: dict, name: str, key: str, default: bool) -> bool:
    value = section.get(key, default)
    if not isinstance(value, bool):
        raise _Invalid(f"[{name}] {key} must be true or false")
    return value


SECTIONS = {"home", "machine", "sources", "backup", "wiki", "semantic", "aliases"}


def read() -> dict:
    """The settings. If the file cannot be read, only its `home` line: the import goes on, with everything else off."""
    if not config_file().exists():
        return {}
    text = config_file().read_text()
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        data = {"error": f"{config_file()} cannot be read, so everything but the import is off: {e}"}
        if m := re.search(r'^home\s*=\s*"([^"]*)"', text, re.M):
            data["home"] = m[1]
        return data


def home_of(data: dict) -> Path:
    home = os.environ.get("BOU_HOME") or data.get("home") or default_home()
    if not isinstance(home, (str, Path)):
        raise BouError(f"home in {config_file()} must be a path")
    return Path(home).expanduser()


def load(data: dict | None = None) -> Config:
    """Read the settings. Only a data folder that cannot be found stops everything: any other mistake leaves out
    what it affects (a feature, or a setting of the sources) and is kept in `errors`."""
    data = read() if data is None else data
    home = home_of(data)
    if not (home / "raw").is_dir():
        if home == default_home() and "BOU_HOME" not in os.environ:
            raise BouError(f"There is no memory at {home} yet. Run: bou run")
        raise BouError(f"{home}/raw not found. Is the disk mounted? (if new: bou init {home})")
    cfg, errors = Config(home), []
    if "error" in data:
        cfg.errors = [f"settings: {data['error']}"]
        return cfg

    def part(fn):
        try:
            fn()
        except _Invalid as e:
            errors.append(str(e))

    def other():
        if unknown := sorted(set(data) - SECTIONS):
            raise _Invalid(f"unknown {'section' if len(unknown) == 1 else 'sections'}: {', '.join(unknown)}")

    def machine():
        if "machine" in data:
            if not isinstance(data["machine"], str) or not MACHINE.fullmatch(data["machine"]):
                raise _Invalid(f"machine: not a valid name for a folder: {data['machine']!r}")
            cfg.machine = data["machine"]

    def sources():
        sec = _table(data, "sources", {"every", "containers", "skip"} | set(AGENTS))
        if "every" in sec:
            cfg.every = duration(sec["every"])
        cfg.containers = _flag(sec, "sources", "containers", True)
        cfg.skip = _strings(sec.get("skip", []), "[sources] skip")
        for agent in AGENTS:
            if agent in sec:
                folders = _table(sec, agent, {"folders"}, f"sources.{agent}").get("folders", [])
                cfg.folders[agent] = [Path(p).expanduser() for p in _strings(folders, f"[sources.{agent}] folders")]

    def aliases():
        sec = data.get("aliases", {})
        if not isinstance(sec, dict):
            raise _Invalid("aliases must be a section: [aliases]")
        cfg.aliases = {n.lower(): [x.lower() for x in _strings(v, f"[aliases] {n}")] for n, v in sec.items()}

    def backup():
        sec = _table(data, "backup", {"enabled", "every", "repo", "password_file", "exclude"})
        # BOU_HOME points to some other data: never mix it into the configured backup
        if not _flag(sec, "backup", "enabled", False) or "BOU_HOME" in os.environ:
            return
        if not isinstance(sec.get("repo"), str):
            raise _Invalid('[backup] needs repo: where to keep the encrypted copy, e.g. repo = "/mnt/disk/bou-backup"')
        repo = Path(os.path.abspath(Path(sec["repo"]).expanduser()))
        if repo.is_relative_to(Path(os.path.abspath(home))):
            raise _Invalid(f"[backup] repo cannot be inside the data folder ({home}): it would copy itself")
        password = sec.get("password_file") or str(config_file().with_name("backup-password"))
        every = duration(sec.get("every", "1d"), timedelta(hours=1))
        cfg.backup = Backup(repo, Path(password).expanduser(), tuple(_strings(sec.get("exclude", []), "[backup] exclude")), every)

    def wiki():
        sec = _table(data, "wiki", {"enabled", "update", "tidy", "max_usd", "projects", "code"})
        if not _flag(sec, "wiki", "enabled", False):
            return
        projects = _strings(sec.get("projects", []), "[wiki] projects")
        if bad := [p for p in projects if not PROJECT.fullmatch(p) or p.startswith(".")]:
            raise _Invalid(f"[wiki] projects: not a valid project name: {', '.join(bad)}")
        code = _table(sec, "code", set(projects), "wiki.code") if "code" in sec else {}
        if not all(isinstance(v, str) for v in code.values()):
            raise _Invalid("[wiki.code] needs a folder for each project")
        max_usd = sec.get("max_usd", 5)
        if not isinstance(max_usd, (int, float)) or isinstance(max_usd, bool) or max_usd <= 0:
            raise _Invalid("[wiki] max_usd must be a number above 0")
        cfg.wiki_settings = Wiki(tuple(projects), {n: Path(p).expanduser() for n, p in code.items()},
                                 duration(sec.get("update", "7d")), duration(sec.get("tidy", "30d")), max_usd)

    def semantic():
        cfg.semantic = _flag(_table(data, "semantic", {"enabled"}), "semantic", "enabled", False)

    for fn in (other, machine, sources, aliases, backup, wiki, semantic):
        part(fn)
    cfg.errors = [f"settings: {e}" for e in errors]
    return cfg

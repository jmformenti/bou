"""Encrypted off-site copy: a local restic repository, pushed as files to a private git remote.

restic never rewrites its pack files, so git only ever has to add new ones. Only what cannot
be rebuilt is copied (raw/, notes/ and wiki/); old snapshots are never removed.
"""
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .config import BouError, Config

PATHS = ("raw", "notes", "wiki", ".git", ".gitignore", "state.json")


def _run(cmd: list[str], **kw) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, **kw)
    except subprocess.TimeoutExpired:
        raise BouError(f"backup: {' '.join(cmd[:2])} timed out") from None
    if r.returncode:
        last = (r.stderr.strip() or r.stdout.strip() or "failed").splitlines()[-1]
        raise BouError(f"backup: {Path(cmd[0]).name} {cmd[-1] if cmd[0] == 'git' else cmd[1]}: {last}")
    return r.stdout


def _binary() -> str:
    # cron does not have ~/.local/bin in its PATH
    return shutil.which("restic") or str(Path.home() / ".local/bin/restic")


def ready(cfg: Config) -> str:
    """What is missing, if anything."""
    if not os.access(_binary(), os.X_OK):
        return "restic is not installed"
    if not cfg.backup.password_file.exists():
        return (f"{cfg.backup.password_file} does not exist. Create it with: "
                f"(umask 077; openssl rand -hex 24 > {cfg.backup.password_file})")
    return ""


def _restic(cfg: Config, *args: str) -> str:
    if problem := ready(cfg):
        raise BouError(f"backup: {problem}")
    binary = _binary()
    env = {**os.environ, "RESTIC_REPOSITORY": str(cfg.backup.repo), "RESTIC_PASSWORD_FILE": str(cfg.backup.password_file)}
    return _run([binary, *args], cwd=cfg.home, env=env)


def run(cfg: Config) -> str:
    """Take a snapshot, check the repository and push it. Returns a one-line summary."""
    if cfg.backup is None:
        raise BouError("The backup is off. Turn it on in the settings: [backup] enabled = true")
    repo = cfg.backup.repo
    git = ["git", "-C", str(repo)]
    if not (repo / "config").exists():
        repo.mkdir(parents=True, exist_ok=True, mode=0o700)
        _restic(cfg, "init")
    if not (repo / ".git").exists():
        _run(["git", "init", "-q", "-b", "main", str(repo)])
        (repo / ".git/info/exclude").write_text("/locks/\n")
        _run([*git, "config", "core.compression", "0"])  # encrypted data does not compress
    _restic(cfg, "unlock")  # only removes stale locks
    excludes = [f"--exclude={e}" for e in cfg.backup.exclude]
    out = _restic(cfg, "backup", "--quiet", "--host", cfg.machine, *excludes, *(p for p in PATHS if (cfg.home / p).exists()))
    _restic(cfg, "check", "--quiet")  # never push a damaged repository
    _run([*git, "add", "-A"])
    if subprocess.run([*git, "diff", "--cached", "--quiet"]).returncode:
        _run([*git, "commit", "-qm", f"Snapshot {datetime.now():%Y-%m-%d %H:%M}"])
    pushed = bool(_run([*git, "remote"]).strip())
    if pushed:
        _run([*git, "push", "-q", "origin", "main"])
    state = cfg.load_state()
    state["backup_ok_at"] = datetime.now().isoformat(timespec="seconds")
    cfg.save_state(state)
    return f"snapshot saved{' and pushed' if pushed else ' (no git remote: local only)'}{': ' + out.strip() if out.strip() else ''}"

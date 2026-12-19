import shutil
import subprocess
from datetime import datetime, timedelta

import pytest

from bou import backup, index
from bou.config import Backup, BouError, Config, Source

pytestmark = pytest.mark.skipif(not shutil.which("restic"), reason="restic is not installed")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@example.com")
    home = tmp_path / "home"
    (home / "raw/skip").mkdir(parents=True)
    (home / "raw/a.jsonl").write_text("needle\n")
    (home / "raw/skip/b.png").write_text("image")
    (tmp_path / "pw").write_text("correct horse")
    return Config(home, {"docs": Source("docs", "folder", tmp_path)}, backup=Backup(tmp_path / "repo", tmp_path / "pw", ("raw/skip",)))


def test_restore_from_a_clone(cfg, tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
    assert "local only" in backup.run(cfg)
    subprocess.run(["git", "-C", cfg.backup.repo, "remote", "add", "origin", remote], check=True)
    (cfg.home / "raw/a.jsonl").write_text("needle\nmore\n")
    assert "pushed" in backup.run(cfg)

    subprocess.run(["git", "clone", "-q", remote, tmp_path / "clone"], check=True)
    assert not any(b"needle" in f.read_bytes() for f in (tmp_path / "clone/data").rglob("*") if f.is_file())
    subprocess.run(["restic", "-q", "-r", tmp_path / "clone", "--password-file", tmp_path / "pw",
                    "restore", "latest", "--target", tmp_path / "out"], check=True)
    assert (tmp_path / "out/raw/a.jsonl").read_text() == "needle\nmore\n"
    assert not (tmp_path / "out/raw/skip").exists()


def test_failure_is_reported_and_not_recorded(cfg):
    backup.run(cfg)
    before = cfg.load_state()["backup_ok_at"]
    subprocess.run(["git", "-C", cfg.backup.repo, "remote", "add", "origin", "/absent"], check=True)
    with pytest.raises(BouError):
        backup.run(cfg)
    assert cfg.load_state()["backup_ok_at"] == before


def test_warning(cfg):
    now = datetime.now()
    cfg.save_state({"import_ok_at": now.isoformat(), "backup_ok_at": now.isoformat()})
    assert index.stale_warning(cfg) == ""
    cfg.save_state({"import_ok_at": now.isoformat(), "backup_ok_at": (now - timedelta(hours=73)).isoformat()})
    assert "No backup" in index.stale_warning(cfg)
    cfg.backup = None
    assert index.stale_warning(cfg) == ""


def test_not_ready_without_password(cfg):
    cfg.save_state({"import_ok_at": datetime.now().isoformat()})
    cfg.backup.password_file.unlink()
    assert "does not exist" in backup.ready(cfg)
    assert "not ready" in index.stale_warning(cfg)

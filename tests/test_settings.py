"""The settings file and `bou run`, with a fake clock."""
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

from bou import cli, config, health, run
from bou.config import BouError


@pytest.fixture
def home(tmp_path, monkeypatch):
    (tmp_path / "data/raw").mkdir(parents=True)
    monkeypatch.setenv("BOU_HOME", str(tmp_path / "data"))
    return tmp_path / "data"


def settings(text):
    config.config_file().parent.mkdir(parents=True, exist_ok=True)
    config.config_file().write_text(text)
    return config.load()


def test_defaults(home):
    cfg = settings("")
    assert (cfg.every, cfg.containers, cfg.skip, cfg.errors) == (timedelta(hours=1), True, [], [])
    assert cfg.backup is None and cfg.wiki_settings is None and not cfg.semantic


def test_everything(home, monkeypatch, tmp_path):
    monkeypatch.delenv("BOU_HOME")
    cfg = settings(f'''
home = "{home}"
[sources]
every = "30m"
containers = false
skip = ["*/eval/*"]
[sources.codex]
folders = ["~/.codex", "~/.codex-work"]
[backup]
enabled = true
every = "12h"
repo = "{tmp_path / 'repo'}"
[wiki]
enabled = true
update = "3d"
projects = ["shop", "web"]
[wiki.code]
shop = "~/shop"
[semantic]
enabled = true
[aliases]
shop = ["Old-Shop"]
''')
    assert cfg.errors == []
    assert (cfg.every, cfg.containers, cfg.skip) == (timedelta(minutes=30), False, ["*/eval/*"])
    assert len(cfg.folders["codex"]) == 2 and cfg.backup.every == timedelta(hours=12)
    w = cfg.wiki_settings
    assert w.projects == ("shop", "web") and w.update == timedelta(days=3) and w.tidy == timedelta(days=30)
    assert "shop" in w.code and cfg.semantic and cfg.aliases == {"shop": ["old-shop"]}


@pytest.mark.parametrize("text, what", [
    ("[wiki]\nenabled = true\nupdat = \"7d\"\nprojects = [\"a\"]", "wiki_settings"),
    ("[wiki]\nenabled = true\nupdate = \"5\"\nprojects = [\"a\"]", "wiki_settings"),
    ("[wiki]\nenabled = true\nprojects = [\"a\"]\n[wiki.code]\nb = \"~/b\"", "wiki_settings"),
    ("[semantic]\nenable = true", "semantic"),
    ("[semantic]\nenabled = \"yes\"", "semantic"),
])
def test_a_mistake_turns_off_only_its_feature(home, text, what):
    cfg = settings("[sources]\nevery = \"2h\"\n" + text)
    assert len(cfg.errors) == 1 and not getattr(cfg, what)
    assert cfg.every == timedelta(hours=2)  # the sources still work


def test_old_or_unknown_sections_do_not_stop_the_import(home):
    cfg = settings('[projects]\nshop = ["x"]\n[folders]\ncodex = ["~/c"]')
    assert cfg.errors == ["settings: unknown sections: folders, projects"] and cfg.folders == {}


def test_unreadable_file_keeps_the_import(home, monkeypatch, tmp_path):
    monkeypatch.delenv("BOU_HOME")
    cfg = settings(f'home = "{home}"\n[semantic]\nenabled = true\n[semantic]\n')
    assert cfg.home == home and not cfg.semantic and "cannot be read" in cfg.errors[0]


def test_backup_needs_a_repo_outside_the_data(home, monkeypatch, tmp_path):
    monkeypatch.delenv("BOU_HOME")
    base = f'home = "{home}"\n[backup]\nenabled = true\n'
    assert "needs repo" in settings(base).errors[0]
    assert "inside the data" in settings(base + f'repo = "{home}/backup"').errors[0]
    assert "too often" in settings(base + f'repo = "{tmp_path}/r"\nevery = "30m"').errors[0]
    assert settings(base + f'repo = "{tmp_path}/r"').backup


def test_backup_is_off_for_other_data(home, tmp_path):
    assert settings(f'[backup]\nenabled = true\nrepo = "{tmp_path}/r"').backup is None  # BOU_HOME is set


def test_durations():
    assert config.duration("10m") == timedelta(minutes=10) and config.duration("7d") == timedelta(days=7)
    for bad in ("5m", "1w", "1.5h", 3):
        with pytest.raises(config._Invalid):
            config.duration(bad)


def test_default_home_is_prepared_by_run(monkeypatch, tmp_path):
    monkeypatch.delenv("BOU_HOME", raising=False)
    with pytest.raises(BouError, match="bou run"):
        config.load()
    monkeypatch.setattr(run, "tasks", lambda cfg: [])
    assert cli.main(["run"]) == 0
    assert (config.default_home() / "raw").is_dir() and (config.default_home() / ".git").is_dir()


def test_missing_disk_is_not_created(home, tmp_path, monkeypatch):
    monkeypatch.setenv("BOU_HOME", str(tmp_path / "unmounted"))
    assert cli.main(["run"]) == 2 and not (tmp_path / "unmounted").exists()


class Clock:
    def __init__(self, monkeypatch):
        self.t = datetime(2026, 1, 1, 10, 0)
        monkeypatch.setattr(run, "now", lambda: self.t)

    def __iadd__(self, d):
        self.t += d
        return self


@pytest.fixture
def jobs(home, monkeypatch):
    done, fail = [], set()
    clock = Clock(monkeypatch)

    def task(name, every, problem="", after_import=False):
        def action():
            done.append(name)
            if name in fail:
                raise BouError(f"{name} broke")
            return [f"{name} ok"]
        return run.Task(name, every, action, problem, after_import)

    plan = [task("sources", timedelta(hours=1)), task("backup", timedelta(days=1)),
            task("semantic", timedelta(hours=1), after_import=True), task("off", timedelta(hours=1), problem="missing")]
    monkeypatch.setattr(run, "tasks", lambda cfg: plan)
    return config.load(), clock, done, fail


def test_only_what_is_due(jobs):
    cfg, clock, done, _ = jobs
    assert run.run(cfg) == (["[sources]", "sources ok", "[backup]", "backup ok", "[semantic]", "semantic ok"], False)
    done.clear()
    clock += timedelta(minutes=10)
    assert run.run(cfg) == ([], False) and done == []
    clock += timedelta(minutes=40)  # an hour, minus a tick
    run.run(cfg)
    assert done == ["sources", "semantic"]


def test_failure_is_retried_within_the_hour_and_isolated(jobs):
    cfg, clock, done, fail = jobs
    fail.add("backup")
    out, failed = run.run(cfg)
    assert failed and "ERROR: backup broke" in out and done[-1] == "semantic"
    assert "backup failed" in " ".join(m for _, m in health.problems(cfg))
    done.clear()
    clock += timedelta(minutes=50)
    fail.clear()
    run.run(cfg)
    assert "backup" in done and run.last(cfg, "backup").get("error") is None


def test_run_logs_only_when_there_was_work(jobs, monkeypatch):
    cfg, clock, _, _ = jobs
    assert cli.main(["run"]) == 0 and "[sources]" in cfg.log.read_text()
    size = cfg.log.stat().st_size
    clock += timedelta(minutes=10)
    assert cli.main(["run"]) == 0 and cfg.log.stat().st_size == size


def test_log_is_cut(home, monkeypatch):
    cfg = config.load()
    monkeypatch.setattr(cli, "LOG_LIMIT", 1000)
    for i in range(50):
        cli._log(cfg, [f"line {i}"])
    text = cfg.log.read_text()
    assert len(text) <= 1000 and text.startswith("---") and "line 49" in text


def test_busy_is_quiet(jobs, monkeypatch):
    cfg, _, done, _ = jobs
    with cli.lock(cfg):
        assert cli.main(["run"]) == 0
    assert done == []


def test_one_line_for_several_problems(home):
    cfg = settings("[semantic]\nenable = true\n[nonsense]\n")
    assert health.warning(cfg).startswith("⚠ 3 problems: settings, import. See: bou status")


def test_status(home, capsys):
    settings("[wiki]\nenabled = true\n")
    (home / "text").mkdir()
    (home / "notes").mkdir()
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "Sources: every 1h, never done, next now" in out and "Backup: off" in out
    assert "Wiki: on, NOT READY: no projects" in out and "Search by meaning: off" in out


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """machine_name() with a fake system: returns a function that sets the platform and what it answers."""
    monkeypatch.setattr(config.socket, "gethostname", lambda: "Mac.lan")
    monkeypatch.setattr(config, "HOSTNAME", tmp_path / "hostname")

    def fake(platform, scutil="", hostname=None):
        config.machine_name.cache_clear()
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(config.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0 if scutil else 1, scutil + "\n", ""))
        if hostname is not None:
            config.HOSTNAME.write_text(hostname)
        return config.machine_name()

    yield fake
    config.machine_name.cache_clear()


def test_machine_name_does_not_follow_the_network(machine):
    assert machine("darwin", scutil="MacBook-Pro") == "MacBook-Pro.local"  # not Mac.lan
    assert machine("linux", hostname="# static\nworkstation\n") == "workstation"
    config.HOSTNAME.unlink()
    assert machine("darwin") == machine("linux") == "Mac.lan"  # nothing better: the current name


def test_machine_setting(home, machine):
    machine("linux", hostname="workstation")
    assert settings("").machine == "workstation"
    assert settings('machine = "laptop"').machine == "laptop"
    cfg = settings('machine = "a/b"')
    assert cfg.machine == "workstation" and "machine: not a valid name" in cfg.errors[0]

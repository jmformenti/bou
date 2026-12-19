import os
import stat
from pathlib import Path

import pytest

from bou import config, copies, importer


@pytest.fixture
def raw(tmp_path):
    (tmp_path / "raw").mkdir()
    return tmp_path / "raw"


@pytest.fixture
def src(tmp_path):
    (tmp_path / "src/projects/p").mkdir(parents=True)
    return tmp_path / "src"


def write(p: Path, text: str, t: int):
    p.write_text(text)
    os.utime(p, (t, t))


def run(raw, src):
    c, e = importer.import_folder(raw, src, raw / "a/o", ("projects", "absent"))
    assert e == []
    return dict(c)


def versions(raw):
    return [p.read_text() for p in (raw / ".versions").rglob("*") if p.is_file()]


def test_new_then_unchanged_and_read_only(raw, src):
    write(src / "projects/p/s.jsonl", "1\n", 100)
    assert run(raw, src) == {"new": 1}
    assert run(raw, src) == {"unchanged": 1}
    assert stat.S_IMODE((raw / "a/o/projects/p/s.jsonl").stat().st_mode) == 0o400


def test_growth_replaces_without_version(raw, src):
    f = src / "projects/p/s.jsonl"
    write(f, "1\n", 100); run(raw, src)
    write(f, "1\n2\n", 200)
    assert run(raw, src) == {"updated": 1}
    assert versions(raw) == []


@pytest.mark.parametrize("new", ["1\n", "x\n2\n3\n"])
def test_truncated_or_rewritten_keeps_old(raw, src, new):
    f = src / "projects/p/s.jsonl"
    write(f, "1\n2\n", 100); run(raw, src)
    write(f, new, 200)
    assert run(raw, src) == {"versioned": 1}
    assert versions(raw) == ["1\n2\n"]
    assert (raw / "a/o/projects/p/s.jsonl").read_text() == new


def test_deleted_source_stays_in_raw(raw, src):
    f = src / "projects/p/s.jsonl"
    write(f, "1\n", 100); run(raw, src)
    f.unlink(); run(raw, src)
    assert (raw / "a/o/projects/p/s.jsonl").exists()


def test_only_listed_paths_are_copied(raw, src):
    (src / ".credentials.json").write_text("secret")
    (src / "projects/p/link").symlink_to(src / ".credentials.json")
    run(raw, src)
    assert [p for p in raw.rglob("*") if p.is_file()] == []


def test_single_file_path(raw, src):
    write(src / "history.jsonl", "1\n", 100)
    c, e = importer.import_folder(raw, src, raw / "a/o", ("history.jsonl",))
    assert (dict(c), e) == ({"new": 1}, [])


def test_skipped_suffixes(raw, src):
    write(src / "projects/p/a.png", "x", 100)
    c, _ = importer.import_folder(raw, src, raw / "a/o", ("projects",), (".png",))
    assert not c


def test_unmounted_home_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("BOU_HOME", str(tmp_path / "absent"))
    with pytest.raises(config.BouError):
        config.load()


def test_each_folder_has_its_place(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    a, b, c = (tmp_path / d for d in ("home/.claude", "home/.claude-work", "elsewhere/.claude"))
    for d in (a, b, c):
        (d / "projects/p").mkdir(parents=True)
        (d / "projects/p/s.jsonl").write_text(str(d))

    def places(*folders):
        sources = {f"s{i}": config.Source(f"s{i}", "claude-code", f) for i, f in enumerate(folders)}
        cfg = config.Config(tmp_path, sources, machine="pc")
        assert importer.run(cfg)[1] == []
        return {str(r.relative_to(cfg.raw)): copies.source(r) for r in copies.roots(cfg.raw, "claude-code")}

    first = places(a, b)
    assert first == {"claude-code/pc" + str(a): "~/.claude", "claude-code/pc" + str(b): "~/.claude-work"}
    assert places(b, a) == first  # the order does not matter
    assert places(a, b, c)["claude-code/pc" + str(c)] == str(c)  # same name, another place: no clash


def test_copies_made_before_keep_their_place(tmp_path):
    raw = tmp_path / "raw"
    for name, noted in (("pc", "~/.claude"), ("pc+claude-work", "~/.claude-work"), ("docker-x", None)):
        (raw / "claude-code" / name / "projects").mkdir(parents=True)
        if noted:
            (raw / "claude-code" / name / ".source").write_text(noted + "\n")
    assert [copies.source(r) for r in copies.roots(raw, "claude-code")] == ["docker-x", "~/.claude", "~/.claude-work"]
    assert copies.target(raw, "claude-code", "pc", Path.home() / ".claude-work") == raw / "claude-code/pc+claude-work"
    with pytest.raises(OSError, match="inside the copy of ~/.claude"):
        copies.target(raw, "claude-code", "pc", Path("/new/.claude"))  # would land in raw/claude-code/pc/


def test_missing_folder_is_a_warning(tmp_path):
    cfg = config.Config(tmp_path, {"x": config.Source("x", "codex", tmp_path / "absent")}, machine="pc")
    (tmp_path / "raw").mkdir()
    assert importer.run(cfg)[1] == [] and "not found" in cfg.load_state()["warnings"][0]

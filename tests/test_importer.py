import io
import os
import stat
import tarfile
from pathlib import Path

import pytest

from bou import config, importer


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
    c += importer.import_tar(raw, make_tar({"projects/b.png": b"x"}), raw / "a/d", (".png",))
    assert not c


def make_tar(files):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w") as t:
        for name, data in files.items():
            m = tarfile.TarInfo(name); m.size = len(data); m.mtime = 100
            t.addfile(m, io.BytesIO(data))
    b.seek(0)
    return b


def test_container_tar(raw):
    files = {"projects/p/s.jsonl": b"1\n", "../evil": b"x"}
    assert dict(importer.import_tar(raw, make_tar(files), raw / "a/docker-x")) == {"new": 1}
    assert dict(importer.import_tar(raw, make_tar(files), raw / "a/docker-x")) == {"unchanged": 1}
    assert (raw / "a/docker-x/projects/p/s.jsonl").read_bytes() == b"1\n"
    assert not (raw / "a/evil").exists()


def test_container_homes():
    diff = "C /home\nA /home/vscode/.claude\nA /home/vscode/.claude/projects\nA /opt/.codex\n"
    info = {"Mounts": [
        {"Type": "volume", "Destination": "/home/node/.codex"},
        {"Type": "bind", "Source": "/home/me/.claude", "Destination": "/root/.claude"},
    ]}
    assert importer.container_homes(info, diff, Path("/home/me")) == ["/home/node", "/home/vscode"]


def test_unmounted_home_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("BOU_HOME", str(tmp_path / "absent"))
    with pytest.raises(config.BouError):
        config.load()

"""Search by meaning, with a fake model: each vector says which topics a text is about."""
import shutil
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime

import numpy as np
import pytest

from bou import cli, index, semantic
from bou.config import BouError, Config, Source

TOPICS = (("favourites", "star"), ("certificate", "padlock"), ("weather", "rain"))


class FakeModel:
    calls: list[str] = []

    def __call__(self, text):
        self.calls.append(text)
        v = np.array([0.01] + [any(w in text for w in t) for t in TOPICS], np.float32)
        return (v / np.linalg.norm(v)).tobytes()


@pytest.fixture
def short_tmp(monkeypatch):
    """A short temporary folder: pytest's own can be too long for a socket, as on macOS."""
    d = tempfile.mkdtemp(prefix="bou-test-", dir="/tmp")
    monkeypatch.setattr(tempfile, "tempdir", d)
    yield d
    shutil.rmtree(d)


@pytest.fixture
def cfg(tmp_path, monkeypatch, short_tmp):
    for d in ("raw", "text", "notes/inbox"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    c = Config(tmp_path, sources={"docs": Source("docs", "folder", tmp_path / "docs")}, semantic=True)
    c.save_state({"import_ok_at": datetime.now().isoformat()})
    note(c, "fav", "We added favourites to the gallery")
    note(c, "cert", "Renew the certificate of the home server")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("BOU_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    monkeypatch.setattr(semantic, "_start", lambda: None)  # no shared process unless a test starts one
    monkeypatch.setattr(semantic, "_started", -float("inf"))
    monkeypatch.setattr(semantic, "WAIT", 0.3)
    monkeypatch.setattr(semantic, "installed", lambda: True)
    monkeypatch.setattr(semantic, "download", fake_download)
    monkeypatch.setattr(semantic, "Model", FakeModel)
    monkeypatch.setattr(semantic, "_model", None)
    monkeypatch.setattr(semantic, "_failure", "")
    monkeypatch.setattr(FakeModel, "calls", [])
    index.update(c)
    yield c
    if semantic._timer:
        semantic._timer.cancel()


def fake_download():
    semantic.model_dir().mkdir(parents=True, exist_ok=True)
    for f in semantic.FILES:
        (semantic.model_dir() / f.split("/")[-1]).touch()


def note(cfg, name, body):
    (cfg.notes / f"{name}.md").write_text(f"# {name}\n\n{body}\n")


def embed(cfg):
    with closing(index.connect(cfg)) as db:
        return semantic.embed(cfg, db)


def ids(cfg, query, **k):
    return [h.id for h in index.search(cfg, query, **k)]


def test_off_without_vectors(cfg):
    assert ids(cfg, "star") == []
    assert not FakeModel.calls and not cfg.vectors.exists() and index.stale_warning(cfg) == ""


def test_off_in_the_settings(cfg):
    embed(cfg)
    cfg.semantic = False
    assert ids(cfg, "star") == [] and index.stale_warning(cfg) == ""
    with pytest.raises(BouError, match="off"):
        embed(cfg)


def test_nothing_to_do_does_not_load_the_model(cfg, monkeypatch):
    embed(cfg)
    monkeypatch.setattr(semantic, "Model", None)  # it would fail if called
    assert embed(cfg) == 0


def test_finds_by_meaning(cfg):
    assert embed(cfg) == 2
    hit = index.search(cfg, "star")[0]
    assert hit.id == "notes/fav" and "favourites" in hit.snippet
    assert ids(cfg, "expired padlock", limit=1) == ["notes/cert"]


def test_filters_apply(cfg):
    embed(cfg)
    assert ids(cfg, "star", agent="codex") == []
    assert ids(cfg, "star", since="2999-01-01") == []


def test_quotes_stay_literal(cfg):
    embed(cfg)
    assert ids(cfg, '"star"') == []
    assert ids(cfg, '"favourites to the"') == ["notes/fav"]


def test_embed_only_what_changed(cfg):
    embed(cfg)
    assert embed(cfg) == 0
    note(cfg, "cert", "It may rain tomorrow")
    index.update(cfg)
    with closing(index.connect(cfg)) as db:
        assert semantic.pending(cfg, db) == (1, 2)
    assert embed(cfg) == 1
    assert len(semantic._known(cfg)) == 2  # the old vector is gone


def test_embed_resumes(cfg, monkeypatch):
    class Interrupted(FakeModel):
        def __call__(self, text):
            if self.calls:
                raise KeyboardInterrupt
            return super().__call__(text)

    monkeypatch.setattr(semantic, "Model", Interrupted)
    with pytest.raises(KeyboardInterrupt):
        embed(cfg)
    monkeypatch.setattr(semantic, "Model", FakeModel)
    assert embed(cfg) == 1


def test_failure_falls_back_to_words(cfg, monkeypatch):
    embed(cfg)

    def broken(text):
        raise RuntimeError("broken model")

    with monkeypatch.context() as m:
        m.setattr(semantic, "_encode", broken)
        assert ids(cfg, "favourites") == ["notes/fav"]
        assert "broken model" in index.stale_warning(cfg)
    assert ids(cfg, "star")[0] == "notes/fav"  # it recovers by itself
    assert index.stale_warning(cfg) == ""


def test_missing_extra(cfg, monkeypatch):
    embed(cfg)
    monkeypatch.setattr(semantic, "installed", lambda: False)
    assert ids(cfg, "favourites") == ["notes/fav"]
    assert "not installed" in index.stale_warning(cfg)
    with pytest.raises(BouError, match="not installed"):
        embed(cfg)


def test_cli(cfg, capsys, monkeypatch, tmp_path):
    (tmp_path / "settings/bou").mkdir(parents=True)
    (tmp_path / "settings/bou/config.toml").write_text("[semantic]\nenabled = true\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    assert cli.main(["embed"]) == 0
    assert "2 computed" in capsys.readouterr().out
    assert cli.main(["status"]) == 0
    assert "2 of 2 chunks ready" in capsys.readouterr().out


def serve_in_thread(idle=5):
    model = FakeModel()
    t = threading.Thread(target=semantic.serve, args=(semantic.socket_path(), idle, model), daemon=True)
    t.start()
    for _ in range(50):
        if semantic.socket_path().exists():
            break
        time.sleep(0.02)
    return t, model


def test_searches_share_one_model(cfg, monkeypatch):
    embed(cfg)
    monkeypatch.setattr(semantic, "_start", serve_in_thread)
    FakeModel.calls.clear()
    assert ids(cfg, "star")[0] == "notes/fav"
    assert ids(cfg, "padlock")[0] == "notes/cert"
    assert semantic._model is None  # the searches did not load their own
    assert len(FakeModel.calls) == 2 and semantic.socket_path().stat().st_mode & 0o777 == 0o600


def test_only_one_model_process(cfg):
    first, _ = serve_in_thread()
    second = threading.Thread(target=semantic.serve, args=(semantic.socket_path(), 5, FakeModel()))
    second.start()
    second.join(2)
    assert not second.is_alive() and first.is_alive()


def test_model_process_stops_when_idle(cfg):
    t, _ = serve_in_thread(idle=0.2)
    t.join(2)
    assert not t.is_alive() and not semantic.socket_path().exists()


def test_own_model_if_the_process_does_not_start(cfg):
    embed(cfg)
    assert ids(cfg, "star")[0] == "notes/fav"
    assert semantic._model is not None


def test_long_socket_path_is_shortened(cfg, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / ("x" * 120)))
    path = semantic.socket_path()
    assert len(str(path)) < semantic.SUN_PATH and path.parent == semantic._short_dir()
    serve_in_thread()
    assert semantic._shared("star") == FakeModel()("star")
    assert path.parent.stat().st_mode & 0o777 == 0o700


def test_short_socket_folder_must_be_private(cfg, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / ("x" * 120)))
    semantic._short_dir().mkdir(mode=0o755)
    semantic._short_dir().chmod(0o755)
    with pytest.raises(OSError, match="not private"):
        semantic.serve(semantic.socket_path(), 5, FakeModel())
    assert semantic._shared("star") is None

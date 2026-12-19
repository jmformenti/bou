"""Copilot and OpenCode, with synthetic data."""
import json
import sqlite3
from contextlib import closing

import pytest

from bou import build, config, importer
from bou.agents import copilot, opencode
from bou.config import BouError, Config

T = "2026-03-01T10:00:00.000Z"
MS = 1772359200000


def event(kind, agent=None, **data):
    return {"type": kind, "timestamp": T, "data": data, **({"agentId": agent} if agent else {})}


def copilot_session(folder, cwd="/p/shop", yaml="name: Find duplicates\nuser_named: true\n"):
    folder.mkdir(parents=True)
    (folder / "workspace.yaml").write_text(yaml)
    (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        event("session.start", context={"cwd": cwd}),
        event("system.message", content="hidden system"),
        event("user.message", content="find the duplicates", transformedContent="hidden wrapper"),
        event("user.message", content="hidden agent message", source="agent-1"),
        event("assistant.message", model="gpt-x", content="On it.", reasoningText="hidden thought"),
        event("tool.execution_start", toolCallId="1", toolName="bash", arguments={"command": "make", "description": "Build"}),
        event("tool.execution_complete", toolCallId="1", success=False, error={"message": "make: no rule"}),
        event("tool.execution_start", toolCallId="2", toolName="view", arguments={"path": "/x"}),
        event("tool.execution_complete", toolCallId="2", success=True, result={"content": "hidden output"}),
        event("tool.execution_start", toolCallId="3", toolName="ask_user", arguments={"question": "Which?"}),
        event("tool.execution_complete", toolCallId="3", success=True, result={"content": "the second"}),
        event("assistant.message", agent="sub", content="hidden subagent"),
    ]) + '{"cut')


def test_copilot(tmp_path):
    copilot_session(tmp_path / "s-1")
    c = copilot.parse(tmp_path / "s-1/events.jsonl")
    assert (c.session_id, c.path, c.title, c.models) == ("s-1", "/p/shop", "Find duplicates", {"gpt-x"})
    assert [m.role for m in c.messages] == ["user", "assistant", "user"]
    shown = "\n".join(p for m in c.messages for p in m.parts)
    assert "hidden" not in shown and "the second" in shown
    assert "🔧 bash: Build · make" in shown and "no rule" in shown and "🔧 view: /x" in shown


def test_copilot_automatic_name_is_not_a_title(tmp_path):
    copilot_session(tmp_path / "s-1", yaml="name: |-\n  find the\nuser_named: false\n")
    assert copilot.parse(tmp_path / "s-1/events.jsonl").title == ""


def test_ignore(tmp_path):
    cfg = Config(tmp_path)
    for name, cwd in (("real", "/p/shop"), ("auto", "/p/shop/eval/1")):
        copilot_session(cfg.raw / "copilot/pc/session-state" / name, cwd)
    (cfg.raw / "copilot/pc/.source").write_text("~/.copilot\n")
    names = lambda: sorted(f.stem[-4:] for f in cfg.text.glob("copilot/*.md"))
    build.run(cfg)
    assert names() == ["auto", "real"]
    cfg.sources = {"copilot": config.Source("copilot", "copilot", config.Path.home() / ".copilot", (config.pattern("/p/*/eval"),))}
    build.run(cfg)  # a change of settings applies without --all
    assert names() == ["real"]
    cfg.sources = {"copilot": config.Source("copilot", "copilot", config.Path.home() / ".copilot")}
    build.run(cfg)
    assert names() == ["auto", "real"]


@pytest.mark.parametrize("text", ['[sources]\nskip = ["x"]', '[sources.x]\nfolders = ["~/.codex"]', '[sources.x]\ntype = "codex"',
                                  '[sources.x]\ntype = "nobody"\npath = "~/x"', '[sources.wiki]\ntype = "codex"\npath = "~/x"',
                                  '[sources.x]\ntype = "codex"\npath = "~/x"\nignore = ["relative"]'])
def test_sources_are_checked(tmp_path, monkeypatch, text):
    (tmp_path / "raw").mkdir()
    (tmp_path / "bou").mkdir()
    (tmp_path / "bou/config.toml").write_text(f'{text}\n[sources.ok]\ntype = "folder"\npath = "~/notes"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("BOU_HOME", str(tmp_path))
    cfg = config.load()
    assert list(cfg.sources) == ["ok"] and len(cfg.errors) == 1 and "sources" in cfg.errors[0]  # the others still work


SCHEMA = """
CREATE TABLE {s} (id TEXT, parent_id TEXT, directory TEXT, title TEXT, time_updated INTEGER);
"""
OLD = SCHEMA.format(s="session") + """
CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT);
CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT);
"""
NEW = SCHEMA.format(s="session_v2") + """
CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, data TEXT);
CREATE TABLE session_part (message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, time_updated INTEGER, data TEXT);
"""


def add(db, table, *values):
    db.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})",
               [json.dumps(v) if isinstance(v, dict) else v for v in values])


def old_rows(db):
    add(db, "session", "ses_old", None, "/p/shop", "Old one", MS)
    for mid, role, *parts in (
        ("m1", "user", {"type": "text", "text": "hello old"}, {"type": "text", "text": "hidden", "synthetic": True}),
        ("m2", "assistant", {"type": "reasoning", "text": "hidden"}, {"type": "text", "text": "hi"},
         {"type": "tool", "tool": "bash", "state": {"status": "completed", "input": {"command": "ls"}, "output": "hidden"}},
         {"type": "tool", "tool": "read", "state": {"status": "error", "input": {"filePath": "/x"}, "error": "not there"}}),
    ):
        add(db, "message", mid, "ses_old", MS, MS, {"role": role, "modelID": "m-x"})
        for i, p in enumerate(parts):
            add(db, "part", f"{mid}-{i}", mid, "ses_old", MS, MS, p)


def new_rows(db):
    add(db, "session_v2", "ses_new", None, "/p/shop", "New session - 2026", MS)
    add(db, "session_v2", "ses_sub", "ses_new", "/p/shop", "Subagent", MS)
    tool = {"type": "tool", "name": "bash", "state": {"status": "completed", "input": {"command": "make"},
            "content": [{"type": "text", "text": "it broke"}], "metadata": {"exit": 2}}}
    ask = {"type": "tool", "name": "question", "state": {"status": "completed", "input": {}, "content": [{"type": "text", "text": "option B"}]}}
    for n, (kind, data) in enumerate((
        ("user", {"text": "hello new"}), ("synthetic", {"text": "hidden"}),
        ("assistant", {"model": {"id": "m-y"}, "content": [{"type": "text", "text": "hi"}, tool, ask]}),
        ("assistant", {"content": []}),
    )):
        add(db, "session_message", f"n{n}", "ses_new", kind, n, MS, MS, data)
    add(db, "session_part", "n3", "ses_new", 0, "text", MS, {"type": "text", "text": "not folded yet"})
    add(db, "session_message", "s0", "ses_sub", "user", 0, MS, MS, {"text": "subagent prompt"})


@pytest.fixture
def oc(tmp_path):
    (tmp_path / "oc").mkdir()
    with closing(sqlite3.connect(tmp_path / "oc/opencode.db")) as db, db:
        db.executescript(OLD + NEW)
        old_rows(db), new_rows(db)
    return tmp_path


def export(oc):
    return dict(opencode.export(oc / "raw", oc / "oc", oc / "raw/opencode/pc/export", importer.store))


def shown(oc, sid):
    c = opencode.parse(oc / f"raw/opencode/pc/export/{sid}.json.gz")
    return c, "\n".join(p for m in c.messages for p in m.parts)


def test_opencode(oc):
    assert export(oc) == {"new": 3}
    assert export(oc) == {"unchanged": 3}
    c, text = shown(oc, "ses_old")
    assert (c.title, c.path, c.models) == ("Old one", "/p/shop", {"m-x"})
    assert "hello old" in text and "🔧 bash: ls" in text and "not there" in text and "hidden" not in text
    c, text = shown(oc, "ses_new")
    assert (c.title, c.models, [m.role for m in c.messages]) == ("", {"m-y"}, ["user", "assistant", "user", "assistant"])
    assert "it broke" in text and "option B" in text and "not folded yet" in text and "hidden" not in text
    assert shown(oc, "ses_sub")[0].messages == []


@pytest.mark.parametrize("schema, rows, sid", [(OLD, old_rows, "ses_old"), (NEW, new_rows, "ses_new")])
def test_opencode_with_one_set_of_tables(tmp_path, schema, rows, sid):
    (tmp_path / "oc").mkdir()
    with closing(sqlite3.connect(tmp_path / "oc/opencode.db")) as db, db:
        db.executescript(schema)
        rows(db)
    export(tmp_path)
    assert "hello" in shown(tmp_path, sid)[1]


def test_opencode_undone_messages_are_kept(oc):
    export(oc)
    with closing(sqlite3.connect(oc / "oc/opencode.db")) as db, db:
        db.execute("DELETE FROM session_message WHERE id = 'n0'")
        add(db, "session_message", "n9", "ses_new", "user", 9, MS, MS + 1, {"text": "".join(map(str, range(2000)))})
    assert export(oc) == {"versioned": 1, "unchanged": 2}
    (old,) = (oc / "raw/.versions").rglob("ses_new*")
    assert "hello new" in json.dumps(opencode._read(old))


def test_opencode_wal_without_shm(oc):
    """What a database looks like when it was copied, or OpenCode did not close well."""
    f = oc / "oc/opencode.db"
    with closing(sqlite3.connect(f)) as db:
        db.execute("PRAGMA journal_mode = WAL")
    f.parent.chmod(0o500)
    try:
        assert export(oc) == {"new": 3}
    finally:
        f.parent.chmod(0o700)


def test_run_imports_both(oc):
    copilot_session(oc / "cp/session-state/s-1")
    (oc / "cp/config.json").write_text("token")
    cfg = Config(oc, {"cp": config.Source("cp", "copilot", oc / "cp"), "oc": config.Source("oc", "opencode", oc / "oc")}, machine="pc")
    results, errors = importer.run(cfg)
    assert errors == [] and results["cp"] == {"new": 2} and results["oc"] == {"new": 3}
    assert not list(cfg.raw.rglob("config.json"))
    (oc / "oc/opencode.db").write_text("not a database, whatever it says")
    assert "opencode.db" in importer.run(cfg)[1][0]

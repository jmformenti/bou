"""Converters, secret filter, search and MCP, with synthetic data (in several languages on purpose)."""
import asyncio
import gzip
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from bou import build, index, notes
from bou.agents import antigravity, claude
from bou.config import BouError, Config, Project, Source, pattern
from bou.conversation import render, tool_error
from bou.secrets import redact

SID = "11111111-2222-3333-4444-5555aaaabbbb"
T = "2026-03-01T10:00:00.000Z"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk"


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"tallat')


def user(text, **k):
    return {"type": "user", "timestamp": T, "cwd": "/p/my-app", "message": {"content": text}, **k}


def bot(*blocks):
    return {"type": "assistant", "timestamp": T, "message": {"model": "claude-x", "content": list(blocks)}}


def text(t):
    return {"type": "text", "text": t}


def claude_rows():
    return [
        user("<local-command-caveat>soroll</local-command-caveat>"),
        user("meta", isMeta=True),
        user("Com detectem l'autenticació?<system-reminder>ocult</system-reminder>"),
        {"type": "ai-title", "aiTitle": "Primer títol"},
        bot({"type": "thinking", "thinking": "pensament"}, text("Ho miro.")),
        bot({"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": f"curl -H 'Authorization: Bearer {JWT}'"}}),
        user([{"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "Target page closed"}]),
        bot({"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/x"}}),
        user([{"type": "tool_result", "tool_use_id": "t2", "content": "sortida llarga"}]),
        {"type": "ai-title", "aiTitle": "Segon títol"},
    ]


@pytest.fixture
def cfg(tmp_path):
    for d in ("raw", "text", "notes/inbox"):
        (tmp_path / d).mkdir(parents=True)
    for d in (".claude", ".codex"):
        (tmp_path / d).mkdir()
    c = Config(tmp_path, sources={"claude": Source("claude", "claude-code", tmp_path / ".claude"),
                                  "codex": Source("codex", "codex", tmp_path / ".codex")},
               projects={"my-app": Project("my-app", ("/p/my-app", "/p/*/my-app")), "shop": Project("shop", ("/shop",))})
    c.save_state({"import_ok_at": datetime.now().isoformat()})
    jl(c.raw / f"claude-code/pc/projects/p/{SID}.jsonl", claude_rows())
    jl(c.raw / "claude-code/pc/history.jsonl", [
        {"sessionId": SID, "display": "ja hi és", "timestamp": 1772000000000},
        {"sessionId": "perduda-99999999", "display": "què és release-bot?", "timestamp": 1772000000000, "project": "/p/bot"},
    ])
    cid = "019cc194-0000-0000-0000-0000deadbeef"
    item = lambda **p: {"type": "response_item", "timestamp": T, "payload": p}
    jl(c.raw / f"codex/pc/sessions/2026/03/01/rollout-2026-03-01T10-00-00-{cid}.jsonl", [
        {"type": "session_meta", "timestamp": T, "payload": {"id": cid, "cwd": "/p/codex/my-app"}},
        {"type": "event_msg", "timestamp": T, "payload": {"type": "user_message", "message": "# Context IDE\n## My request for Codex:\nbusca duplicats"}},
        item(type="function_call", name="exec_command", arguments='{"cmd": "rg dup"}'),
        item(type="function_call_output", output="Process exited with code 2\nOutput:\nfitxer no trobat"),
        item(type="function_call_output", output="Process exited with code 0\nOutput:\ntot bé"),
        item(type="message", role="assistant", content=[{"type": "output_text", "text": "Fet."}]),
    ])
    jl(c.raw / "codex/pc/session_index.jsonl", [{"id": cid, "thread_name": "Duplicats"}])
    return c


def one(cfg, pattern):
    (f,) = cfg.text.glob(pattern)
    return f, f.read_text()


def test_claude(cfg):
    assert build.run(cfg)[1] == []
    f, md = one(cfg, "claude-code/*aaaabbbb.md")
    assert f.name == "2026-03-01-primer-títol-aaaabbbb.md"
    assert "# Segon títol" in md and "Com detectem l'autenticació?" in md
    assert "Target page closed" in md and "🔧 Read: /x" in md
    for hidden in ("soroll", "meta\n", "ocult", "pensament", "sortida llarga", JWT, "ja hi és"):
        assert hidden not in md


def test_history_is_partial(cfg):
    build.run(cfg)
    _, md = one(cfg, "claude-code/*99999999.md")
    assert "partial: true" in md and "release-bot" in md


def test_codex(cfg):
    build.run(cfg)
    _, md = one(cfg, "codex/*.md")
    assert "busca duplicats" in md and "Context IDE" not in md
    assert "fitxer no trobat" in md and "tot bé" not in md and "Fet." in md


def test_antigravity(tmp_path):
    step = lambda kind, **k: {"type": f"CORTEX_STEP_TYPE_{kind}", "metadata": {"createdAt": T}, **k}
    f = tmp_path / "export/c-1.json.gz"
    f.parent.mkdir()
    plan = tmp_path / "brain/c-1/implementation_plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# Pla\n```\n# comentari\n```\n")
    f.write_bytes(gzip.compress(json.dumps({
        "cascadeId": "c-1", "summary": "Títol", "metadata": {"workspaceUris": ["file:///p/a%20b"]},
        "steps": [
            step("USER_INPUT", userInput={"userResponse": "hola"}),
            step("EPHEMERAL_MESSAGE"),
            step("PLANNER_RESPONSE", plannerResponse={"thinking": "ocult", "response": "bones"}),
            step("RUN_COMMAND", runCommand={"commandLine": "make", "exitCode": 2, "combinedOutput": {"full": "ha petat"}}),
        ]}).encode()))
    c = antigravity.parse(f)
    assert (c.path, c.title) == ("/p/a b", "Títol")
    assert [m.role for m in c.messages] == ["user", "assistant"]
    name, md = render(c)
    assert name == "2026-03-01-títol-c-1.md"
    assert "## 📄 implementation_plan.md\n\n### Pla\n```\n# comentari" in md
    assert "bones" in c.messages[1].parts and "ha petat" in c.messages[1].parts[-1]


def antigravity_cli(root, cid, rows, title="", parent="", steps=5):
    log = root / f"brain/{cid}/.system_generated/logs/transcript_full.jsonl"
    jl(log, [{"created_at": T, "status": "DONE", **r} for r in rows])
    (root / "conversations").mkdir(exist_ok=True)
    (root / f"conversations/{cid}.db").touch()
    with closing(sqlite3.connect(root / "conversation_summaries.db")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS conversation_summaries"
                   " (conversation_id, title, workspace_uris, parent_conversation_id, step_count)")
        db.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)", (cid, title, '["file:///p/a%20b"]', parent, steps))


def test_antigravity_transcript(cfg):
    root = cfg.raw / "antigravity/pc+antigravity-cli"
    root.mkdir(parents=True)
    ask = {"type": "USER_INPUT", "content": "<USER_REQUEST>\nhola\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nocult\n</ADDITIONAL_METADATA>"}
    out = "Created At: x\nCompleted At: y\n"
    antigravity_cli(root, "cli-00000001", [
        ask, {"type": "SYSTEM_MESSAGE", "content": "ocult"}, {"type": "ERROR_MESSAGE", "status": "ERROR", "error": "ocult"},
        {"type": "PLANNER_RESPONSE", "model": "g-1", "thinking": "ocult", "content": "bones",
         "tool_calls": [{"name": "run_command", "args": {"CommandLine": "make", "Cwd": "/p"}}]},
        {"type": "GENERIC", "content": out + "Command exited with code 0.\nocult"},
        {"type": "GENERIC", "content": out + "Command exited with code 2.\nha petat"},
        {"type": "GENERIC", "status": "ERROR", "error": "sense permís"},
    ], title="Salutació")
    antigravity_cli(root, "cli-00000002", [ask], parent="cli-00000001")
    antigravity_cli(root, "cli-00000003", [{"type": "SYSTEM_MESSAGE", "content": "encàrrec"}])
    assert build.run(cfg)[1] == []
    _, md = one(cfg, "antigravity/*.md")  # the other two are subagents
    assert "# Salutació" in md and 'project: "/p/a b"' in md and "g-1" in md
    assert "hola" in md and "bones" in md and "🔧 run_command: make" in md
    assert "ha petat" in md and "sense permís" in md and "ocult" not in md and "Created At" not in md
    assert not list(root.glob("*-shm")) and build.unreadable(cfg.raw) == {}


def test_antigravity_transcript_or_export(cfg):
    root = cfg.raw / "antigravity/pc"
    (root / "export").mkdir(parents=True)
    antigravity_cli(root, "c-1", [{"type": "USER_INPUT", "content": "nou"}])
    (root / "export/c-1.json.gz").write_bytes(gzip.compress(json.dumps({"cascadeId": "c-1", "metadata": {}, "steps": [
        {"type": "CORTEX_STEP_TYPE_USER_INPUT", "metadata": {"createdAt": T}, "userInput": {"userResponse": "vell" * 999}}]}).encode()))
    build.run(cfg)
    assert "nou" in one(cfg, "antigravity/*.md")[1]  # it went on in the new format
    (root / "conversations/c-1.db").unlink()
    build.run(cfg)
    assert "vell" in one(cfg, "antigravity/*.md")[1]


def test_duplicate_session_keeps_most_complete(cfg):
    jl(cfg.raw / f"claude-code/docker-x/projects/p/{SID}.jsonl", claude_rows() + [bot(text("continuació"))])
    build.run(cfg)
    assert "continuació" in one(cfg, "claude-code/*aaaabbbb.md")[1]


def snapshot(cfg):
    return {str(f): f.read_text() for f in cfg.text.glob("*/*.md")}


def test_incremental_and_rebuild_agree(cfg):
    build.run(cfg)
    first = snapshot(cfg)
    assert "written" not in build.run(cfg)[0]
    build.run(cfg, rebuild=True)
    assert snapshot(cfg) == first


def test_error_is_cut():
    assert "500 characters truncated" in tool_error("x" * 2000)


# Fake values, split so no scanner mistakes them for real ones
@pytest.mark.parametrize("secret", [
    JWT, "ghp_" + "a1B2" * 9, "sk-ant-" + "api03-" + "x9" * 12, "AKIA" + "ABCDEFGH12345678",
    "postgres://app:" + "s3cretpw@db/x", 'password: "' + 'hunter2222"', "API_KEY=" + "abc123def456",
    "password: " + "horse7", "credencials: admin / " + "horse7", "user: bob / " + "horse7",
])
def test_secrets(secret):
    out = redact(f"abans {secret} després")
    assert "[SECRET:" in out and secret not in out and out.startswith("abans") and out.endswith("després")
    assert redact(out) == out


def test_known_secret_is_hidden_everywhere():
    assert "horse7" not in redact("credentials: bob / horse7\nthen I typed horse7 (`horse7`).")
    assert "horse7" not in redact("login with `admin`/`horse7`")


@pytest.mark.parametrize("code", ["token = request.headers", "password: string", 'password: "<la teva>"', "secret_key=settings.KEY",
                                  "user: api/v1beta2 routes", "usuari /home/user1/dir2/x", "la clau és fer-ho bé"])
def test_code_is_not_a_secret(code):
    assert redact(code) == code


def test_search(cfg):
    build.run(cfg)
    index.update(cfg)
    ids = lambda q, **k: [h.id for h in index.search(cfg, q, **k)]
    assert ids("autenticacio") == ids("AUTENTICACIÓ") == ids("autentic") == ["aaaabbbb"]
    assert ids("autenticación") == ["aaaabbbb"]  # other languages share the beginning of the word
    assert ids('"Target page closed"') == ["aaaabbbb"]
    assert ids("duplicat", project="my-app") == ["deadbeef"]
    assert ids("autenticacio", project="shop") == []
    assert ids("duplicat", agent="claude") == []
    assert ids("autenticacio", since="2027-01-01") == []
    assert ids('què fa? (AND "" * -') is not None  # FTS5 syntax does not leak through
    assert "fitxer no trobat" in index.show(cfg, "deadbeef")
    with pytest.raises(BouError):
        index.show(cfg, "../../etc/passwd")


def test_source(cfg):
    other = "22222222-2222-3333-4444-5555ccccdddd"
    jl(cfg.raw / f"claude-code/pc+claude-work/projects/p/{other}.jsonl", claude_rows())
    build.run(cfg)
    assert 'source: "pc+claude-work"' in one(cfg, "claude-code/*ccccdddd.md")[1]  # not noted yet
    (cfg.raw / "claude-code/pc/.source").write_text("~/.claude\n")
    (cfg.raw / "claude-code/pc+claude-work/.source").write_text("~/.claude-work\n")
    build.run(cfg)
    index.update(cfg)
    assert 'source: "~/.claude"' in one(cfg, "claude-code/*99999999.md")[1]  # from history.jsonl
    home = os.path.expanduser("~")
    cfg.sources = {"claude": Source("claude", "claude-code", Path(home, ".claude")),
                   "work": Source("work", "claude-code", Path(home, ".claude-work"))}
    for query in ("autenticacio", ""):
        ids = lambda s: {h.id for h in index.search(cfg, query, source=s)} - {"99999999"}
        assert ids("") >= {"aaaabbbb", "ccccdddd"}
        assert ids("claude") == {"aaaabbbb"} and ids("work") == {"ccccdddd"}
    with pytest.raises(BouError, match="Sources: claude, work"):
        index.search(cfg, "", source="~/.claude")  # names, not folders
    assert "claude-code (work) ·" in index.format_hits(cfg, index.search(cfg, "autenticacio", source="work"))
    del cfg.sources["work"]  # renamed or removed: shown by its folder
    assert "claude-code (~/.claude-work) ·" in index.format_hits(cfg, index.search(cfg, "autenticacio"))


def test_projects(cfg):
    for ref, path in (("aaaa1111", "/p/old-name"), ("bbbb2222", "/p/api/web"), ("cccc3333", "/q/api"),
                      ("dddd4444", "/p/api-v2"), ("eeee5555", "/p/old-name/.claude/worktrees/x"), ("ffff6666", "/workspaces/api")):
        (cfg.text / f"{ref}.md").write_text(f'---\ntitle: "{ref}"\nsession_id: "{ref}"\nproject: "{path}"\n---\n\nhello\n')
    cfg.projects = {"api": Project("api", tuple(map(pattern, ["/p/api", "/p/old-name", "/*/api", "/workspaces/api"]))),
                    "web": Project("web", (pattern("/p/api/web"),))}
    index.update(cfg)
    ids = lambda p: sorted(h.id for h in index.search(cfg, "hello", project=p))
    assert ids("api") == ["aaaa1111", "bbbb2222", "cccc3333", "eeee5555", "ffff6666"]  # not /p/api-v2: whole names
    assert ids("web") == ["bbbb2222"]  # projects may overlap
    with pytest.raises(BouError, match="Projects: api, web"):
        index.search(cfg, "hello", project="ap")  # a name, not a part of the path


@pytest.mark.parametrize("text, path, expected", [
    ("/p/x", "/p/x", True), ("/p/x", "/p/x/y/z", True), ("/p/x", "/p/xy", False), ("/p/x", "/p", False),
    ("/p/*/x", "/p/a/x/b", True), ("/p/*/x", "/p/a/b/x", False), ("/p/x*", "/p/xy", True), ("/p/x", "p/x", False),
])
def test_path_patterns(text, path, expected):
    from bou.config import matches
    assert matches(pattern(text), path) is expected


@pytest.mark.parametrize("bad", ["p/x", "/p/**/x"])
def test_bad_path_patterns(bad):
    from bou.config import _Invalid
    with pytest.raises(_Invalid):
        pattern(bad)


def test_list_without_query(cfg):
    for ref, first, last in (("aaaa1111", "01-01", "03-05"), ("bbbb2222", "02-01", "02-01")):
        (cfg.text / f"{ref}.md").write_text(
            f'---\nsession_id: "{ref}"\nagent: codex\ndate: 2026-{first}T10:00:00\nupdated: 2026-{last}T10:00:00\nproject: "/shop"\n---\n\n# x\n')
    cfg.wiki.mkdir()
    (cfg.wiki / "index.md").write_text("# Index\n")
    index.update(cfg)
    ids = lambda **k: [h.id for h in index.search(cfg, " ", **k)]
    assert ids() == ["aaaa1111", "bbbb2222"]  # latest activity first, no wiki pages
    assert ids(project="shop", since="2026-03-01") == ["aaaa1111"]  # started earlier, went on
    assert "there may be more" in index.format_hits(cfg, index.search(cfg, "", limit=1), 1)
    assert "2026-01-01 → 2026-03-05" in index.format_hits(cfg, index.search(cfg, "", limit=1), 1)


def test_wiki_is_searchable(cfg):
    page = cfg.wiki / "shop/payments.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Payments\n\nRefunds go through the ledger.\n")
    (cfg.wiki / "log.md").write_text("ledger\n")
    index.update(cfg)
    hits = index.search(cfg, "ledger", project="shop", agent="wiki")
    assert [h.id for h in hits] == ["wiki/shop/payments"]
    assert len(index.search(cfg, "ledger")) == 1
    assert "Refunds" in index.show(cfg, hits[0].id)
    assert index.show(cfg, "wiki/log") == "ledger"


def test_notes_are_searchable(cfg):
    build.run(cfg)
    p = notes.add(cfg, "El NAS és a 10.0.0.2", "NAS")
    assert notes.add(cfg, "una altra", "NAS") != p
    (hit, *_) = index.search(cfg, "10.0.0.2")
    assert "10.0.0.2" in index.show(cfg, hit.id)


def test_stale_warning(cfg):
    assert index.stale_warning(cfg) == ""
    cfg.save_state({"import_ok_at": (datetime.now() - timedelta(hours=25)).isoformat()})
    assert index.format_hits(cfg, []).startswith("⚠")
    cfg.save_state({"import_ok_at": datetime.now().isoformat(), "import": {"errors": ["x"]}})
    assert "failed" in index.stale_warning(cfg)


def test_mcp_stdio(cfg):
    from mcp import Client, StdioServerParameters

    build.run(cfg)
    index.update(cfg)
    params = StdioServerParameters(command=sys.executable, args=["-m", "bou.cli", "mcp"],
                                   env={**os.environ, "BOU_HOME": str(cfg.home)})

    async def go():
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            found = await c.call_tool("search", {"query": "duplicats"})
            await c.call_tool("remember", {"text": "prefereixo uv"})
            return names, found.content[0].text

    names, found = asyncio.run(go())
    assert names == {"search", "show", "remember"} and "[deadbeef]" in found
    assert index.search(cfg, "prefereixo")


def test_unreadable_conversations(cfg):
    ag, cx = cfg.raw / "antigravity/other/conversations", cfg.raw / "codex/other/sessions/2026"
    ag.mkdir(parents=True), cx.mkdir(parents=True)
    for f in (ag / "a.pb", ag / "b.db", ag / "b.db-wal", cx / "rollout-1.jsonl", cx / "rollout-1.jsonl.zst", cx / "rollout-2.jsonl.zst"):
        f.touch()
    assert build.unreadable(cfg.raw) == {"antigravity": 1, "codex": 1}


def steps_db(path, n, wal=False):
    """A CLI conversation's .db with n steps; with wal, the steps are still in its WAL."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode = WAL" if wal else "PRAGMA journal_mode = DELETE")
    db.execute("CREATE TABLE steps (idx integer PRIMARY KEY, step_payload blob)")
    if wal:
        db.commit()
        db.execute("PRAGMA wal_autocheckpoint = 0")
    db.executemany("INSERT INTO steps VALUES (?, x'00')", [(i,) for i in range(n)])
    db.commit()
    return db  # still open, or SQLite would fold the WAL into the file


def test_empty_conversations_missing_from_summaries_are_not_unreadable(cfg):
    ag = cfg.raw / "antigravity/other+antigravity-cli/conversations"
    ag.mkdir(parents=True)
    dbs = [steps_db(ag / "empty.db", 0), steps_db(ag / "used.db", 3), steps_db(ag / "in-wal.db", 2, wal=True)]
    assert (ag / "in-wal.db-wal").stat().st_size > 0
    assert antigravity.step_count(ag / "empty.db") == 0 and antigravity.step_count(ag / "in-wal.db") == 2
    assert build.unreadable(cfg.raw) == {"antigravity": 2}
    for db in dbs:
        db.close()


def test_folder_documents(cfg, tmp_path):
    docs = tmp_path / "docs"
    for name, body in (("a.md", f"---\ntitle: Títol A\n---\n\nla clau és token: {JWT}\n"), ("sub/b.txt", "plain text bravo\n"),
                       (".hidden/c.md", "bravo"), ("drafts/d.md", "bravo"), ("e.png", "bravo"), (".f.md", "bravo")):
        (docs / name).parent.mkdir(parents=True, exist_ok=True)
        (docs / name).write_text(body)
    (docs / "big.md").write_text("bravo " * 200_000)
    cfg.sources["docs"] = Source("docs", "folder", docs, (pattern(str(docs / "drafts")),))
    cfg.projects["shop"] = Project("shop", (pattern(str(docs / "sub")),))
    assert build.run(cfg)[1] == []
    assert sorted(str(f.relative_to(cfg.text)) for f in (cfg.text / "folder").rglob("*.md")) == ["folder/docs/a.md", "folder/docs/sub/b.txt.md"]
    assert JWT not in (cfg.text / "folder/docs/a.md").read_text()
    index.update(cfg)
    (hit,) = index.search(cfg, "bravo")
    assert (hit.id, hit.agent, hit.title) == ("docs/sub/b", "folder", "b")
    assert "plain text bravo" in index.show(cfg, "docs/sub/b") and index.search(cfg, "Títol")[0].id == "docs/a"
    assert [h.id for h in index.search(cfg, "", project="shop")] == ["docs/sub/b"]
    assert {h.id for h in index.search(cfg, "", source="docs")} == {"docs/a", "docs/sub/b"}
    assert "folder (docs) ·" in index.format_hits(cfg, [hit])

    (docs / "a.md").unlink()  # deleted: gone from the search
    build.run(cfg)
    assert not (cfg.text / "folder/docs/a.md").exists()
    docs.rename(tmp_path / "unmounted")  # the whole folder missing: kept
    build.run(cfg)
    assert (cfg.text / "folder/docs/sub/b.txt.md").exists()
    del cfg.sources["docs"]  # out of the settings: gone, folders too
    build.run(cfg)
    assert not (cfg.text / "folder/docs").exists()


def test_notes_and_projects(cfg):
    build.run(cfg)
    notes.add(cfg, "about payments", "Pay", project="shop")
    notes.add(cfg, "the shop needs a refund flow", "Refunds")
    notes.add(cfg, "nothing to do with it", "Other")
    with pytest.raises(BouError, match="Projects: my-app, shop"):
        notes.add(cfg, "lost?", "Typo", project="shp")
    assert len(list(cfg.notes.rglob("*.md"))) == 3  # nothing saved
    assert sorted(h.title for h in index.search(cfg, "", project="shop")) == ["Pay", "Refunds"]


def test_copies_in_the_new_layout(cfg):
    other = "33333333-2222-3333-4444-5555eeeeffff"
    root = cfg.raw / "claude-code/laptop/home/me/.claude-work"
    jl(root / f"projects/p/{other}.jsonl", claude_rows())
    (root / ".source").write_text("/home/me/.claude-work\n")
    build.run(cfg)
    assert 'source: "/home/me/.claude-work"' in one(cfg, "claude-code/*eeeeffff.md")[1]

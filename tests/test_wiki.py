"""bou wiki, with a fake `claude`."""
import os
import subprocess
from contextlib import nullcontext
from datetime import datetime

import pytest

from bou import index, wiki
from bou.config import BouError, Config, Project, Wiki

FAKE = """#!/usr/bin/env python3
import json, pathlib, sys
sys.stdin.read()
src = "".join(p.read_text() for p in sorted(pathlib.Path("sources").iterdir()))
page = pathlib.Path("wiki/shop/pay.md")
{body}
print(json.dumps({{"subtype": "{subtype}", "result": "Summary", "total_cost_usd": 0.5}}))
"""
GOOD = """page.write_text(f"# Pay\\n(2026-01-01, aaaa1111) (2026-01-01, 99999999) password: horse7\\n{len(src)}\\n" + src.replace("#", ""))
log = pathlib.Path("wiki/log.md"); log.write_text((log.read_text() if log.exists() else "") + "## ingest\\n")
pathlib.Path("wiki/AGENTS.md").write_text("hacked")"""


def conversation(cfg, ref, turns, day="01"):
    body = "\n\n".join(f"## {'👤 User' if n % 2 else '🤖 Assistant'} · 10:0{n}\n\nturn{n}\n- 🔧 Bash: ls" for n in range(1, turns + 1))
    (cfg.text / f"2026-01-01-x-{ref}.md").write_text(
        f'---\nsession_id: "{ref}"\nagent: codex\ndate: 2026-01-01T10:00:00\nupdated: 2026-01-{day}T10:00:00\nproject: "/p/shop"\n---\n\n# x\n\n{body}\n')


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@example.com")
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    home = tmp_path / "home"
    for d in ("raw", "text", "notes"):
        (home / d).mkdir(parents=True)
    (home / ".gitignore").write_text("/*\n!/notes/\n!/wiki/\n")
    subprocess.run(["git", "init", "-q", home], check=True)
    return Config(home, projects={"shop": Project("shop", ("/p/shop",), wiki=True)}, wiki_settings=Wiki(("shop",)))


def fake(tmp_path, body=GOOD, subtype="success"):
    f = tmp_path / "bin/claude"
    f.write_text(FAKE.format(body=body, subtype=subtype))
    f.chmod(0o755)


def run(cfg):
    return wiki.update(cfg, "shop", lambda _: nullcontext())


def test_update_and_resume(cfg, tmp_path):
    fake(tmp_path)
    conversation(cfg, "aaaa1111", 2)
    out = run(cfg)
    page = (cfg.wiki / "shop/pay.md").read_text()
    assert "turn1" in page and "🔧" not in page and "horse7" not in page
    assert (cfg.wiki / "AGENTS.md").read_text() == wiki.RULES
    assert "99999999" in out and "outside the project" in out
    log = subprocess.run(["git", "-C", cfg.home, "log", "-1", "--format=%B"], capture_output=True, text=True).stdout
    assert log.startswith("Wiki: shop (1 sources)") and "Sources: aaaa1111" in log
    assert run(cfg) == "shop: nothing new"

    conversation(cfg, "aaaa1111", 4, "02")  # it went on: only the new turns, plus the last one known
    run(cfg)
    page = (cfg.wiki / "shop/pay.md").read_text()
    assert "turn1" not in page and all(f"turn{n}" in page for n in (2, 3, 4))


def test_tidy(cfg, tmp_path):
    for name, text in {"shop/old.md": "# Old\n(2026-01-01, aaaa1111)\n", "shop/new.md": "# New\n", "index.md": "[a](shop/new.md)\n",
                       "other/x.md": "# X\n"}.items():
        (cfg.wiki / name).parent.mkdir(parents=True, exist_ok=True)
        (cfg.wiki / name).write_text(text)
    conversation(cfg, "aaaa1111", 2)
    conversation(cfg, "bbbb2222", 2)
    fake(tmp_path, """pathlib.Path("wiki/shop/old.md").write_text("")
pathlib.Path("wiki/shop/new.md").write_text("# New\\n[gone](old.md)\\n")
pathlib.Path("wiki/other/x.md").write_text("")""")
    out = wiki.update(cfg, "shop", lambda _: nullcontext(), tidy=True)
    assert not (cfg.wiki / "shop/old.md").exists() and (cfg.wiki / "other/x.md").read_text() == "# X\n"
    assert "broken links: shop/new.md → old.md" in out
    # removing a citation must not bring the conversation back, and what was waiting still waits
    assert [s.ref for s in wiki.pending(cfg, "shop")] == ["bbbb2222"]

    again = lambda: wiki.update(cfg, "shop", lambda _: nullcontext(), tidy=True)
    assert "no changes since" in again()
    (cfg.wiki / "shop/new.md").write_text("# New\nedited\n")
    fake(tmp_path, "")
    assert "nothing to tidy" in again() and "no changes since" in again()


def test_failure_changes_nothing(cfg, tmp_path):
    fake(tmp_path, subtype="error_max_budget_usd")
    conversation(cfg, "aaaa1111", 2)
    with pytest.raises(BouError, match="nothing was changed"):
        run(cfg)
    assert not (cfg.wiki / "shop").exists() and "wiki" not in cfg.load_state()


def test_pending(cfg):
    conversation(cfg, "aaaa1111", 2)
    conversation(cfg, "bbbb2222", 2)
    (cfg.text / "now.md").write_text(f'---\nsession_id: "cccc3333"\ndate: {datetime.now().isoformat()}\nproject: "/p/shop"\n---\nx\n')
    (cfg.notes / "n.md").write_text("The Shop closes on Monday\n")
    (cfg.wiki / "shop").mkdir(parents=True)
    (cfg.wiki / "shop/a.md").write_text("(2026-01-01, aaaa1111)\n")  # written by hand: cited means processed
    index.update(cfg)
    assert [s.ref for s in wiki.pending(cfg, "shop")] == ["bbbb2222", "notes/n"]


def test_batch_has_a_limit(cfg, monkeypatch):
    monkeypatch.setattr(wiki, "MAX_CHARS", 10)
    s = lambda n: wiki.Source("x", cfg.home, {}, "a" * n)
    assert len(wiki._batch([s(50), s(1)])) == 1  # a long one still goes through, alone
    assert len(wiki._batch([s(5), s(5), s(5)])) == 2


def test_documents_and_manual_runs(cfg):
    doc = cfg.text / "folder/docs/plan.md"
    doc.parent.mkdir(parents=True)
    write = lambda body, when: doc.write_text(
        f'---\nagent: folder\nref: "docs/plan"\ndate: {when}\nupdated: {when}\nproject: "/p/shop/docs/plan.md"\n---\n\n{body}\n')
    write("old plan", "2026-01-01T10:00:00")
    index.update(cfg)
    assert [s.ref for s in wiki.pending(cfg, "shop")] == ["docs/plan"]
    state = cfg.load_state()
    state["wiki"] = {"shop": {"seen": {"docs/plan": wiki.pending(cfg, "shop")[0].mark}}}
    cfg.save_state(state)
    assert wiki.pending(cfg, "shop") == []  # by content: processed
    write("new plan", datetime.now().isoformat(timespec="seconds"))
    index.update(cfg)
    assert wiki.pending(cfg, "shop") == []  # edited just now: it may still be going on
    assert [s.ref for s in wiki.pending(cfg, "shop", quiet=False)] == ["docs/plan"]  # unless run by hand


def test_only_projects_with_a_wiki(cfg):
    with pytest.raises(BouError, match="wiki = true"):
        wiki.update(cfg, "web", lambda _: nullcontext())

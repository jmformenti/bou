from bou import cli


def test_skill_is_in_the_package():
    assert (cli.SKILL / "SKILL.md").is_file()


def test_skill_links_into_folder(tmp_path, capsys):
    skills = tmp_path / "skills"
    assert cli.main(["skill", str(skills)]) == 0
    link = skills / "bou"
    assert link.is_symlink() and (link / "SKILL.md").is_file()
    assert cli.main(["skill", str(skills)]) == 0  # second time: nothing to do
    assert "already there" in capsys.readouterr().out


def test_skill_does_not_overwrite(tmp_path):
    (tmp_path / "bou").mkdir()
    assert cli.main(["skill", str(tmp_path)]) == 2


def test_init_writes_the_sources_found(tmp_path, monkeypatch, capsys):
    from bou import config

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for d in (".claude", ".gemini/antigravity-cli"):
        (tmp_path / "home" / d).mkdir(parents=True)
    assert cli.main(["init"]) == 0
    text = config.config_file().read_text()
    assert text == ('[sources.claude]\ntype = "claude-code"\npath = "~/.claude"\n\n'
                    '[sources.antigravity-cli]\ntype = "antigravity"\npath = "~/.gemini/antigravity-cli"\n')
    cfg = config.load()
    assert list(cfg.sources) == ["claude", "antigravity-cli"] and cfg.errors == [] and cfg.home == config.default_home()

    (tmp_path / "home/.codex").mkdir()
    capsys.readouterr()
    assert cli.main(["init"]) == 0  # never overwritten, but it says what is missing
    out = capsys.readouterr().out
    assert config.config_file().read_text() == text and "left untouched" in out
    assert '[sources.codex]\ntype = "codex"' in out and "[sources.claude]" not in out


def test_projects_report(tmp_path, monkeypatch, capsys):
    from bou import config, index

    home = tmp_path / "data"
    (home / "text/codex").mkdir(parents=True)
    (home / "raw").mkdir()
    for ref, path in (("aaaa1111", "/w/a/shop"), ("bbbb2222", "/w/b/shop"), ("cccc3333", "/w/b/shop/.claude/worktrees/x"),
                      ("dddd4444", "/w/web"), ("eeee5555", "/w/api"), ("ffff6666", "/w")):
        (home / f"text/codex/{ref}.md").write_text(f'---\nagent: codex\nsession_id: "{ref}"\nproject: "{path}"\n---\n\nx\n')
    config.config_file().parent.mkdir(parents=True)
    config.config_file().write_text(f'home = "{home}"\n[projects.api]\npaths = ["/w/api"]\nwiki = true\n')
    index.update(config.load())
    assert cli.main(["projects"]) == 0
    out = capsys.readouterr().out
    assert "  api: 1 conversations, 0 documents · wiki" in out
    assert '  shop: 2 paths, 3 conversations\n    [projects.shop]\n    paths = ["/w/a/shop", "/w/b/shop"]' in out
    assert out.index("shop:") < out.index("web:")  # most conversations first
    assert "  w: 1 path, 1 conversations" in out  # a session in a parent folder swallows nothing

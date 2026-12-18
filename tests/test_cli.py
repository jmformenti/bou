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

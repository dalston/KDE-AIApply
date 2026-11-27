"""Glob / list-file / group resolution, deterministic dedup."""
from ai_apply.target_resolver import (
    parse_list_file, resolve_list_file, resolve_targets)


def test_resolve_glob_and_dedup(tmp_path):
    (tmp_path / "a.log").write_text("x")
    (tmp_path / "b.log").write_text("y")
    (tmp_path / "c.txt").write_text("z")
    out = resolve_targets([str(tmp_path / "*.log"), str(tmp_path / "a.log")])
    assert [p.name for p in out] == ["a.log", "b.log"]


def test_resolve_missing_pattern_is_empty(tmp_path):
    assert resolve_targets([str(tmp_path / "nope*.log")]) == []


def test_list_file_groups(tmp_path):
    (tmp_path / "one.md").write_text("1")
    (tmp_path / "two.md").write_text("2")
    list_file = tmp_path / "targets.txt"
    list_file.write_text(f"[a]\n{tmp_path}/one.md\n[b]\n{tmp_path}/two.md\n")
    parsed = parse_list_file(list_file)
    assert parsed["a"] == [f"{tmp_path}/one.md"]
    assert [p.name for p in resolve_list_file(list_file, ["b"])] == ["two.md"]
    assert [p.name for p in resolve_list_file(list_file)] == ["one.md", "two.md"]


def test_list_file_comments_and_blanks(tmp_path):
    (tmp_path / "x.md").write_text("x")
    list_file = tmp_path / "t.txt"
    list_file.write_text(f"# hi\n\n{tmp_path}/x.md\n")
    assert [p.name for p in resolve_list_file(list_file)] == ["x.md"]

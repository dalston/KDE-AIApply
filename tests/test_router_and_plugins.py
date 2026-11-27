"""Router selection, stub backends, filesystem search/patch/trash."""
from ai_apply.config import Config
from ai_apply.llm.base import BackendNotConfigured
from ai_apply.llm.stubs import load_backend
from ai_apply.plugins.filesystem import FilesystemPlugin
from ai_apply.router import route


def test_router_local_for_routine():
    cfg = Config()
    r = route("list all log files", cfg)
    assert r.backend == "ollama_local"


def test_router_specialist_for_complex_when_configured():
    cfg = Config()
    cfg.specialist_backend = "openai"
    cfg.specialist_model = "gpt-x"
    r = route("design a system architecture for this codebase", cfg)
    assert r.backend == "openai"


def test_router_explicit_override_wins():
    cfg = Config()
    r = route("list files", cfg, model_override="llama3:8b")
    assert r.model == "llama3:8b"


def test_router_falls_back_when_no_specialist():
    cfg = Config()
    r = route("design a system architecture for this codebase", cfg)
    assert r.backend == "ollama_local"


def test_stub_backends_raise_not_configured():
    cfg = Config()
    for name in ("openai", "gemini", "grok", "ollama_remote"):
        backend = load_backend(name, cfg)
        try:
            backend.generate("hi")
        except BackendNotConfigured:
            pass
        else:
            raise AssertionError(f"{name} should raise BackendNotConfigured")


def test_filesystem_search_and_patch(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    target = tmp_path / "note.md"
    target.write_text("hello foo\nsecond foo\n")
    fs = FilesystemPlugin()
    hits = fs.search(cfg, "foo", [tmp_path])
    assert len(hits) == 2
    diff = fs.patch(cfg, target, "hello foo", "hello bar")
    assert "hello bar" in target.read_text()
    assert "hello bar" in diff
    assert fs.read_lines(cfg, target, 1, 1) == ["hello bar"]


def test_filesystem_search_single_file_target(tmp_path):
    # Regression: rg omits the filename for a single-file target.
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    target = tmp_path / "note.md"
    target.write_text("TODO a\nclean\nTODO b\n")
    hits = FilesystemPlugin().search(cfg, "TODO", [target])
    assert [(h["line"], h["text"]) for h in hits] == [
        (1, "TODO a"), (3, "TODO b")]
    assert all(h["path"] == str(target) for h in hits)


def test_filesystem_patch_missing_pattern(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    target = tmp_path / "n.md"
    target.write_text("abc")
    fs = FilesystemPlugin()
    try:
        fs.patch(cfg, target, "zzz", "yyy")
    except ValueError:
        pass
    else:
        raise AssertionError("patch should raise on missing pattern")

"""knowledge_notes + plasma_clipboard plugins (Slice 3, first half).

Clipboard tests inject a fake runner/which: no real clipboard is touched.
"""
import subprocess

import pytest

from ai_apply.config import Config
from ai_apply.plugins import default_registry
from ai_apply.plugins.knowledge_notes import KnowledgeNotesPlugin
from ai_apply.plugins.plasma_clipboard import ClipboardUnavailable, PlasmaClipboardPlugin


def _cfg(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    cfg.vaults = [tmp_path / "vault"]
    cfg.notes_dirs = [tmp_path]  # vault nested inside: must dedupe
    return cfg


def _vault(tmp_path):
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "hidden.md").write_text("secretword\n")
    (vault / "Ansible.md").write_text(
        "---\ntitle: Ansible Playbooks\ntags: [automation, linux]\n"
        "aliases:\n  - Playbooks\n---\n# Ansible\n"
        "Handlers and roles. #automation\nSee [[Home Lab]].\n")
    (vault / "Home Lab.md").write_text(
        "# Home Lab\nProxmox notes. Links [[Ansible|the playbooks]].\n")
    (tmp_path / "scratch.txt").write_text("ansible scratch thought\n")
    return vault


def test_notes_search_ranks_title_over_body_and_dedupes(tmp_path):
    _vault(tmp_path)
    hits = KnowledgeNotesPlugin().search(_cfg(tmp_path), "ansible")
    paths = [h["path"] for h in hits]
    assert len(paths) == len(set(paths)) == 3  # nested roots deduped
    assert hits[0]["title"] == "Ansible Playbooks"
    assert all("hidden" not in p for p in paths)  # .obsidian skipped


def test_notes_search_tag_term_and_all_terms_required(tmp_path):
    _vault(tmp_path)
    notes, cfg = KnowledgeNotesPlugin(), _cfg(tmp_path)
    assert [h["title"] for h in notes.search(cfg, "#automation")] == [
        "Ansible Playbooks"]
    assert notes.search(cfg, "ansible nonexistentterm") == []
    assert notes.tags(cfg)["automation"] == 1


def test_notes_backlinks_read_scope_and_context(tmp_path):
    vault = _vault(tmp_path)
    notes, cfg = KnowledgeNotesPlugin(), _cfg(tmp_path)
    assert [b["title"] for b in notes.backlinks(cfg, "Ansible")] == ["Home Lab"]
    assert notes.read(cfg, vault / "Ansible.md", start=7, count=1) == ["# Ansible"]
    with pytest.raises(PermissionError):
        notes.read(cfg, "/etc/passwd")
    block = notes.context(cfg, "ansible", max_chars=120)
    assert len(block) <= 122 and "[Ansible.md]" in block


def test_notes_permission_gate(tmp_path):
    _vault(tmp_path)
    cfg = _cfg(tmp_path)
    cfg.permissions["notes_read"] = False
    with pytest.raises(PermissionError):
        KnowledgeNotesPlugin().search(cfg, "ansible")


class _FakeClipboard:
    """Records calls; answers like wl-paste / fails like a dead backend."""

    def __init__(self, present, fail=()):
        self.present, self.fail, self.calls = set(present), set(fail), []

    def which(self, name):
        return f"/usr/bin/{name}" if name in self.present else None

    def run(self, cmd, input=None, capture_output=True, text=True, timeout=10):
        self.calls.append((list(cmd), input))
        prog = cmd[0].rsplit("/", 1)[-1]
        if prog in self.fail:
            return subprocess.CompletedProcess(cmd, 1, "", "no compositor")
        out = "clipped text" if prog in ("wl-paste", "xclip", "xsel",
                                         "qdbus6") else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")


def _clip(fake, environ=None):
    return PlasmaClipboardPlugin(runner=fake.run, which=fake.which,
                                 environ=environ or {"XDG_SESSION_TYPE": "wayland"})


def test_clipboard_wayland_first_and_text_via_stdin():
    fake = _FakeClipboard({"wl-paste", "wl-copy", "qdbus6", "xclip"})
    clip, cfg = _clip(fake), Config()
    assert clip.get_text(cfg) == "clipped text"
    assert fake.calls[0][0][0] == "wl-paste"
    assert clip.set_text(cfg, "hello") == "wl-clipboard (Wayland)"
    assert fake.calls[-1] == (["wl-copy"], "hello")  # stdin, never argv


def test_clipboard_falls_through_to_klipper_then_x11():
    fake = _FakeClipboard({"wl-paste", "qdbus6"}, fail={"wl-paste"})
    assert _clip(fake).get_text(Config()) == "clipped text"
    assert fake.calls[-1][0][1:] == [
        "org.kde.klipper", "/klipper",
        "org.kde.klipper.klipper", "getClipboardContents"]
    fake = _FakeClipboard({"xsel"}, fail=set())
    clip = _clip(fake, {"XDG_SESSION_TYPE": "x11"})
    assert clip.set_text(Config(), "hi") == "xsel (X11)"


def test_clipboard_unavailable_names_the_fix():
    clip = _clip(_FakeClipboard(set()))
    with pytest.raises(ClipboardUnavailable, match="wl-clipboard"):
        clip.get_text(Config())
    cfg = Config()
    cfg.permissions["clipboard_write"] = False
    with pytest.raises(PermissionError):
        _clip(_FakeClipboard({"wl-copy"})).set_text(cfg, "hi")


def test_registry_includes_both_plugins():
    assert default_registry().names() == [
        "doc_exporter", "filesystem", "getent", "knowledge_notes",
        "plasma_clipboard"]

"""getent + doc_exporter plugins (Slice 3 completion)."""
import subprocess

import pytest

from ai_apply.config import Config
from ai_apply.plugins.doc_exporter import DocExporterPlugin, markdown_to_html
from ai_apply.plugins.getent import GetentPlugin

_LINES = {
    "passwd": "david:x:1000:1000:David Alston:/home/david:/bin/bash\n",
    "group": "wheel:x:10:david,ashley\n",
    "hosts": "127.0.0.1 localhost\n::1 localhost ip6-localhost\n",
    "services": "ssh 22/tcp\nhttps 443/tcp www\n",
    "protocols": "tcp 6 TCP\n",
    "networks": "loopback 127.0.0.0\n",
}


def _fake_getent(cmd, capture_output=True, text=True, timeout=10):
    database = cmd[1]
    if len(cmd) > 2 and cmd[2] == "nosuchkey":
        return subprocess.CompletedProcess(cmd, 2, "", "")
    return subprocess.CompletedProcess(cmd, 0, _LINES[database], "")


def _getent():
    return GetentPlugin(runner=_fake_getent, which=lambda _: "/usr/bin/getent")


def test_getent_parses_each_database():
    cfg, plugin = Config(), _getent()
    assert plugin.user(cfg, "david") == {
        "name": "david", "uid": 1000, "gid": 1000, "gecos": "David Alston",
        "home": "/home/david", "shell": "/bin/bash"}
    assert plugin.group(cfg, "wheel")["members"] == ["david", "ashley"]
    assert plugin.lookup(cfg, "hosts", "localhost")[1]["names"] == [
        "localhost", "ip6-localhost"]
    assert plugin.lookup(cfg, "services", "ssh")[0] == {
        "name": "ssh", "port": 22, "protocol": "tcp", "aliases": []}
    assert plugin.lookup(cfg, "protocols")[0]["number"] == 6
    assert plugin.lookup(cfg, "networks")[0]["address"] == "127.0.0.0"
    assert plugin.lookup(cfg, "passwd", "nosuchkey") == []


def test_getent_refuses_shadow_and_bad_keys():
    cfg, plugin = Config(), _getent()
    with pytest.raises(PermissionError, match="never exposed"):
        plugin.lookup(cfg, "shadow", "david")
    with pytest.raises(ValueError):
        plugin.lookup(cfg, "passwd", "-s")
    with pytest.raises(ValueError):
        plugin.lookup(cfg, "sudoers")
    cfg.permissions["system_lookup"] = False
    with pytest.raises(PermissionError):
        plugin.lookup(cfg, "passwd", "david")


def _cfg(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    return cfg


_MD = ("# Report\n\nHello **world**, see [site](https://example.com).\n\n"
       "- one\n- two\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n"
       "```bash\necho <hi>\n```\n")


def test_export_html_txt_md_native(tmp_path):
    src = tmp_path / "report.md"
    src.write_text(_MD)
    exporter, cfg = DocExporterPlugin(which=lambda _: None), _cfg(tmp_path)
    result = exporter.export(cfg, src, tmp_path / "report.html")
    html = (tmp_path / "report.html").read_text()
    assert result["format"] == "html"
    assert "<h1>Report</h1>" in html and "<strong>world</strong>" in html
    assert "<li>one</li>" in html and "<th>A</th>" in html
    assert "echo &lt;hi&gt;" in html  # code escaped, not injected
    exporter.export(cfg, src, tmp_path / "report.txt")
    text = (tmp_path / "report.txt").read_text()
    assert "Report" in text and "**" not in text and "https://" not in text


def test_export_never_overwrites_silently_and_scope_checked(tmp_path):
    src = tmp_path / "a.md"
    src.write_text("# A\n")
    dst = tmp_path / "a.html"
    dst.write_text("old")
    exporter, cfg = DocExporterPlugin(which=lambda _: None), _cfg(tmp_path)
    with pytest.raises(FileExistsError):
        exporter.export(cfg, src, dst)
    exporter.export(cfg, src, dst, overwrite=True)
    assert "<h1>A</h1>" in dst.read_text()
    with pytest.raises(PermissionError):
        exporter.export(cfg, src, "/etc/a.html", overwrite=True)
    with pytest.raises(ValueError):
        exporter.export(cfg, src, tmp_path / "a.xyz")


def test_export_pandoc_formats_named_when_missing(tmp_path):
    src = tmp_path / "a.md"
    src.write_text("# A\n")
    exporter = DocExporterPlugin(which=lambda _: None)
    assert exporter.formats(_cfg(tmp_path))["pandoc"] == []
    with pytest.raises(RuntimeError, match="zypper install pandoc"):
        exporter.export(_cfg(tmp_path), src, tmp_path / "a.pdf")


def test_export_pandoc_invoked_when_present(tmp_path):
    src = tmp_path / "a.md"
    src.write_text("# A\n")
    calls = []

    def fake_pandoc(cmd, capture_output=True, text=True, timeout=120):
        calls.append(cmd)
        with open(cmd[cmd.index("-o") + 1], "wb") as fh:
            fh.write(b"%PDF-fake")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    exporter = DocExporterPlugin(runner=fake_pandoc,
                                 which=lambda _: "/usr/bin/pandoc")
    result = exporter.export(_cfg(tmp_path), src, tmp_path / "a.pdf")
    assert result["format"] == "pdf" and calls[0][0] == "/usr/bin/pandoc"


def test_markdown_html_escapes_raw_html():
    assert "<script>" not in markdown_to_html("hi <script>alert(1)</script>")

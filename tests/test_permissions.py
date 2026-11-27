"""Permission inheritance: plugin can only restrict global permissions."""
from ai_apply.config import Config
from ai_apply.plugins.base import Plugin, RiskLevel
from ai_apply.plugins.filesystem import FilesystemPlugin


def _plugin() -> Plugin:
    return Plugin(name="demo", version="0.1.0", risk_level=RiskLevel.READ,
                  permissions_required=["fs_read", "fs_write", "fs_delete"])


def test_effective_is_intersection():
    cfg = Config()
    cfg.permissions["fs_delete"] = False
    assert _plugin().effective_permissions(cfg) == {"fs_read", "fs_write"}


def test_explicit_override_wins():
    cfg = Config()
    cfg.plugin_overrides = {"demo": {"fs_read": True, "fs_delete": True}}
    assert _plugin().effective_permissions(cfg) == {"fs_read", "fs_delete"}


def test_check_permission_raises():
    cfg = Config()
    cfg.permissions["fs_write"] = False
    with __import__("pytest").raises(PermissionError):
        _plugin().check_permission(cfg, "fs_write")


def test_filesystem_scope_blocks(tmp_path):
    cfg = Config()
    cfg.allowed_roots = [tmp_path]
    cfg.excluded = []
    fs = FilesystemPlugin()
    with __import__("pytest").raises(PermissionError):
        fs.read_lines(cfg, "/etc/passwd")

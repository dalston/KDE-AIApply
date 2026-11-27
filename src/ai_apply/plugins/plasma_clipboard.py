"""plasma_clipboard plugin -- PLANNED (Slice 3). Not implemented in Slice 1+2.

Will integrate with the KDE Plasma 6 clipboard (Klipper): D-Bus
``org.kde.klipper /klipper`` first, with Wayland fallback (wl-paste /
wl-copy) and X11 fallback (xclip / xsel) last. Wayland is the primary
target; X11 is fallback only.
"""
from __future__ import annotations

from .base import Plugin, RiskLevel

PLANNED = ("Slice 3: plasma_clipboard plugin is planned, not built yet "
           "(see ROADMAP.md). Wayland first, X11 fallback only.")


class PlasmaClipboardPlugin(Plugin):
    def __init__(self) -> None:
        super().__init__(name="plasma_clipboard", version="0.1.0",
                         risk_level=RiskLevel.READ,
                         permissions_required=["clipboard_read",
                                               "clipboard_write"],
                         enabled_by_default=False)

    def execute(self, tool_name: str, args: dict, context: dict):
        raise NotImplementedError(PLANNED)

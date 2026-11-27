"""getent plugin -- PLANNED (Slice 3). Not implemented in Slice 1+2.

Will query Linux NSS databases via ``getent`` (passwd, group, hosts,
services, protocols, networks; shadow only if permitted) with structured
JSON parsing, for UID/GID and ownership validation before chown/chmod.
"""
from __future__ import annotations

from .base import Plugin, RiskLevel

PLANNED = "Slice 3: getent plugin is planned, not built yet (see ROADMAP.md)"


class GetentPlugin(Plugin):
    def __init__(self) -> None:
        super().__init__(name="getent", version="0.1.0",
                         risk_level=RiskLevel.READ,
                         permissions_required=["system_lookup"],
                         enabled_by_default=False)

    def execute(self, tool_name: str, args: dict, context: dict):
        raise NotImplementedError(PLANNED)

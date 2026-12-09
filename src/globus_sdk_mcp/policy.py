"""What this server instance is allowed to expose.

Policy is deliberately separate from the tool definitions in tools.yaml: those describe what the
SDK can do, while a Policy decides what this deployment permits. Today it has a single rule
(max_access); it is the place a config file (per-method allow lists, payload constraints such as
permitted collection IDs) would plug in later.
"""

from dataclasses import dataclass

from globus_sdk_mcp.catalog import CatalogEntry
from globus_sdk_mcp.spec import ACCESS_LEVELS, Access


@dataclass(frozen=True)
class Policy:
    max_access: Access = "destructive"

    def allows(self, entry: CatalogEntry) -> bool:
        return ACCESS_LEVELS.index(entry.spec.access) <= ACCESS_LEVELS.index(self.max_access)

    def apply(self, catalog: dict[str, CatalogEntry]) -> dict[str, CatalogEntry]:
        """The subset of the catalog this policy permits. Anything removed is never registered,
        so it can't be called, searched for, or described."""
        return {k: e for k, e in catalog.items() if self.allows(e)}

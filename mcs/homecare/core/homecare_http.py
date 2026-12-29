"""Transport metadata contributed by an occupation under its own home-care route prefix."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class HttpRoutes:
    """Local names only. These restrictions never register or enable an API route."""

    read_fields: dict[str, frozenset[str]] = field(default_factory=dict)
    preview_fields: dict[str, frozenset[str]] = field(default_factory=dict)
    refresh_import: frozenset[str] = frozenset()
    # Rooms in response.items, with the range arguments their cross-patient access record may name.
    record_item_rooms: dict[str, tuple[str, ...]] = field(default_factory=dict)
    pin_publication: frozenset[str] = frozenset()
    large_json: frozenset[str] = frozenset()

    def validate(self, api):
        """Reject declarations for unknown routes before serving any requests."""
        reads = self.read_fields.keys() | self.refresh_import | self.record_item_rooms.keys()
        writes = self.pin_publication | self.large_json
        if not reads.issubset(getattr(api, "READS", ())) or not writes.issubset(getattr(api, "WRITES", ())):
            raise ValueError("unknown module HTTP route")
        if not self.preview_fields.keys() <= self.read_fields.keys():
            raise ValueError("module preview without read fields")
        for fields in (*self.read_fields.values(), *self.preview_fields.values()):
            if not isinstance(fields, frozenset) or not fields or not all(isinstance(k, str) and k for k in fields):
                raise ValueError("invalid module read fields")

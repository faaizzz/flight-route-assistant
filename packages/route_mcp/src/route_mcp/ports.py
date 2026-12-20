"""route-mcp ports (typing.Protocol, no base classes)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from route_mcp.domain import Airline, Airport, Route


class RouteData(Protocol):
    def airports(self) -> Sequence[Airport]: ...

    def airport(self, code: str) -> Airport | None:
        """Look up by IATA (3 letters) or ICAO (4 letters), case-insensitive."""
        ...

    def airport_by_id(self, airport_id: int) -> Airport | None: ...

    def airline(self, airline_id: int) -> Airline | None: ...

    def routes_from(self, airport_id: int) -> Sequence[Route]: ...

    def routes_between(self, src: int, dst: int) -> Sequence[Route]: ...

    def route_count(self, airport_id: int) -> int:
        """Routes starting or ending at the airport."""
        ...

    def stats(self) -> dict[str, int]:
        """Load counts for get_dataset_info (airports, airlines, routes, routes_skipped, ...)."""
        ...

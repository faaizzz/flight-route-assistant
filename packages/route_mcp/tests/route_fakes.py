"""Test doubles for route-mcp: the committed OpenFlights data, and a tiny hand-made RouteData."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from functools import cache
from pathlib import Path

from route_mcp.adapters.openflights import InMemoryRouteData, dataset_version, load
from route_mcp.domain import Airline, Airport, Route
from route_mcp.use_cases import RouteDiscovery

DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "openflights"


@cache
def openflights_data() -> InMemoryRouteData:
    """The full committed dataset, loaded once per test process (about 0.3 s)."""
    return load(DATA_DIR)


@cache
def discovery() -> RouteDiscovery:
    return RouteDiscovery(openflights_data(), dataset_version(DATA_DIR))


class FakeRouteData:
    """Hand-made data where the test controls every route count exactly."""

    def __init__(self, airports: Sequence[Airport], routes: Sequence[Route] = ()) -> None:
        self._airports = list(airports)
        self._routes = list(routes)
        self._count = Counter[int]()
        for r in routes:
            self._count[r.src] += 1
            self._count[r.dst] += 1

    def airports(self) -> Sequence[Airport]:
        return self._airports

    def airport(self, code: str) -> Airport | None:
        return next((a for a in self._airports if code.upper() in (a.iata, a.icao)), None)

    def airport_by_id(self, airport_id: int) -> Airport | None:
        return next((a for a in self._airports if a.id == airport_id), None)

    def airline(self, airline_id: int) -> Airline | None:
        return None

    def routes_from(self, airport_id: int) -> Sequence[Route]:
        return [r for r in self._routes if r.src == airport_id]

    def routes_between(self, src: int, dst: int) -> Sequence[Route]:
        return [r for r in self._routes if r.src == src and r.dst == dst]

    def route_count(self, airport_id: int) -> int:
        return self._count[airport_id]

    def stats(self) -> dict[str, int]:
        return {"airports": len(self._airports), "routes": len(self._routes)}


def airport(i: int, iata: str, city: str, country: str, lat: float = 0.0, lon: float = 0.0):
    return Airport(i, f"{city} Airport", city, country, iata, None, lat, lon)


def routes_to(dst: int, sources: Sequence[int], times: int = 1) -> list[Route]:
    return [Route(1, "XX", s, dst, False, 0) for s in sources for _ in range(times)]

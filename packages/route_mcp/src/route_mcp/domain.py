"""route-mcp domain: entities and pure functions (stdlib only).

Phase 0 holds the entity types and errors; the resolver, one-stop search and distance
functions are added in phase 1.
"""

from __future__ import annotations

from dataclasses import dataclass


class InvalidQuery(ValueError):
    """The caller sent input that cannot be searched (empty, too long, no query or country)."""


@dataclass(frozen=True, slots=True)
class Airport:
    id: int
    name: str
    city: str  # "" when the source has none
    country: str
    iata: str | None
    icao: str | None
    lat: float
    lon: float


@dataclass(frozen=True, slots=True)
class Airline:
    id: int
    name: str
    iata: str | None
    icao: str | None
    country: str | None
    active: bool | None


@dataclass(frozen=True, slots=True)
class Route:
    """One route row. Endpoints are airport ids (the loader resolves id, then IATA, then ICAO)."""

    airline_id: int | None
    airline_code: str | None  # raw code from the file, the fallback when airline_id is unknown
    src: int
    dst: int
    codeshare: bool
    stops: int

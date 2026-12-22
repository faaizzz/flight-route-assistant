"""route-mcp domain: entities and pure functions (stdlib only).

Place resolution (normalise, aliases, ambiguity), great-circle distance and one-stop search.
"""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from route_mcp.aliases import ALIASES, COUNTRY_ALIASES

# An ambiguous name resolves on its own only when the best place has this many times the traffic
# of the runner-up (London: UK ≫ Canada). Portland (Oregon vs Maine) stays ambiguous.
DOMINANCE_RATIO = 20
# Airports of one country closer than this belong to the same metropolitan area.
METRO_RADIUS_KM = 100
MAX_CANDIDATES = 6
FUZZY_CUTOFF = 0.8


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

    @property
    def code(self) -> str:
        return self.iata or self.icao or str(self.id)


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


@dataclass(frozen=True, slots=True)
class Candidate:
    city: str
    country: str
    airports: tuple[str, ...]  # codes, busiest first
    route_count: int


@dataclass(frozen=True, slots=True)
class Resolution:
    status: Literal["ok", "not_found", "ambiguous"]
    airports: tuple[Airport, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    warnings: tuple[str, ...] = ()
    matched_by: str = ""


@dataclass(frozen=True, slots=True)
class Itinerary:
    origin: Airport
    via: Airport
    destination: Airport
    leg1: tuple[Route, ...]
    leg2: tuple[Route, ...]
    distance_km: int
    detour_ratio: float


# ---------------------------------------------------------------------------------------------
# Text normalisation and the alias table
# ---------------------------------------------------------------------------------------------

_CHAR_MAP = str.maketrans({"ß": "ss", "ø": "o", "æ": "ae", "œ": "oe", "ł": "l", "ð": "d", "ı": "i"})


def normalise(text: str) -> str:
    """Casefold, drop accents, map ß ø æ ł ð ı, punctuation to spaces, St. -> Saint."""
    t = unicodedata.normalize("NFKD", text.casefold().translate(_CHAR_MAP))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return re.sub(r"\bst\b", "saint", t)


# ---------------------------------------------------------------------------------------------
# Distances
# ---------------------------------------------------------------------------------------------


def great_circle_km(a: Airport, b: Airport) -> float:
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dphi, dlmb = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


# ---------------------------------------------------------------------------------------------
# Place index and resolution
# ---------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Cluster:
    city: str
    country: str
    airports: list[Airport]
    traffic: int = 0


class PlaceIndex:
    """Normalised lookup tables over the airports. Built once at startup (about 60 ms)."""

    def __init__(self, airports: Iterable[Airport], route_count: Callable[[int], int]) -> None:
        self.route_count = route_count
        self.airports = list(airports)
        self.by_iata = {a.iata: a for a in self.airports if a.iata}
        self.by_icao = {a.icao: a for a in self.airports if a.icao}
        self.by_city: dict[str, list[Airport]] = defaultdict(list)
        self.by_country: dict[str, list[Airport]] = defaultdict(list)
        self._names: list[tuple[str, Airport]] = []
        for a in self.airports:
            if a.city:
                self.by_city[normalise(a.city)].append(a)
            self.by_country[normalise(a.country)].append(a)
            self._names.append((f" {normalise(a.name)} {normalise(a.city)} ", a))
        self._routable_cities = [
            k for k, v in self.by_city.items() if any(self._busy(a) for a in v)
        ]

    def _busy(self, a: Airport) -> int:
        return self.route_count(a.id)

    # -- countries ---------------------------------------------------------------------------
    def country_key(self, country: str) -> str | None:
        """Normalised key of a country (aliases applied, close spellings tolerated) or None."""
        key = normalise(country)
        key = COUNTRY_ALIASES.get(key, key)
        if key in self.by_country:
            return key
        close = difflib.get_close_matches(key, list(self.by_country), n=1, cutoff=FUZZY_CUTOFF)
        return close[0] if close else None

    def _in_country(self, airports: Iterable[Airport], country: str | None) -> list[Airport]:
        if not country:
            return list(airports)
        key = self.country_key(country)
        return [a for a in airports if key is not None and normalise(a.country) == key]

    # -- matching tiers, shared by resolve() and search() ------------------------------------
    def _tiers(self, n: str) -> Iterator[tuple[str, list[Airport]]]:
        """Candidate airports for a normalised query, best match type first:
        IATA code, alias, ICAO code, city, airport name."""
        if len(n) == 3 and n.upper() in self.by_iata:
            yield "iata", [self.by_iata[n.upper()]]
        alias = ALIASES.get(n)
        if isinstance(alias, tuple):
            yield "alias", [self.by_iata[c] for c in alias if c in self.by_iata]
        elif alias is not None:
            n = normalise(alias)
            yield "alias", list(self.by_city.get(n, ()))
        if len(n) == 4 and n.upper() in self.by_icao and n not in self.by_city:
            yield "icao", [self.by_icao[n.upper()]]
        yield "city", list(self.by_city.get(n, ()))
        yield "name", [a for text, a in self._names if f" {n} " in text]

    def _fuzzy(self, n: str, country: str | None, count: int) -> list[Airport]:
        close = difflib.get_close_matches(n, self._routable_cities, n=count, cutoff=FUZZY_CUTOFF)
        pool = [a for c in close for a in self._in_country(self.by_city[c], country)]
        return [a for a in pool if self._busy(a)]

    # -- resolution (routes) -----------------------------------------------------------------
    def resolve(self, query: str, country: str | None = None) -> Resolution:
        """Turn a user string (code, alias, city, airport name, typo) into airports."""
        n = normalise(query)
        if not n:
            raise InvalidQuery("query is empty")
        for how, found in self._tiers(n):
            found = self._in_country(found, country)
            if found and how in ("iata", "icao"):
                return self._code_hit(found[0], how)
            if found:
                return self._decide(query, found, how)
        pool = self._fuzzy(n, country, 5)  # always candidates, never an automatic pick
        if pool:
            cands = tuple(self._candidate(c) for c in self._clusters(pool)[:MAX_CANDIDATES])
            note = f"No exact match for '{query}'. Did you mean one of these?"
            return Resolution("ambiguous", candidates=cands, warnings=(note,), matched_by="fuzzy")
        return Resolution("not_found", warnings=(f"No airport or city matches '{query}'.",))

    def _code_hit(self, a: Airport, how: str) -> Resolution:
        """An exact code. The airport table is newer than the routes, so a code can name an airport
        with no routes (the new IST): say so, and name the same city's airports that have some."""
        warnings: list[str] = []
        if not self._busy(a):
            near = [b for b in self.by_city.get(normalise(a.city), ()) if self._busy(b)]
            warnings.append(f"{a.code} has no routes in this dataset (the airport table is newer).")
            if near:
                warnings.append(
                    f"Airports in {a.city} that do: {', '.join(b.code for b in near)}. This lookup "
                    "did not cover them: search each one for direct routes before answering."
                )
        return Resolution("ok", (a,), warnings=tuple(warnings), matched_by=how)

    def _clusters(self, airports: Sequence[Airport]) -> list[_Cluster]:
        """Group airports by country and metro radius; busiest cluster first."""
        clusters: list[_Cluster] = []
        for a in sorted(airports, key=lambda x: -self._busy(x)):
            for c in clusters:
                if c.country == a.country and any(
                    great_circle_km(a, b) <= METRO_RADIUS_KM for b in c.airports
                ):
                    c.airports.append(a)
                    break
            else:
                clusters.append(_Cluster(a.city, a.country, [a]))
        for c in clusters:
            c.traffic = sum(self._busy(a) for a in c.airports)
            c.airports.sort(key=lambda x: -self._busy(x))
        return sorted(clusters, key=lambda c: -c.traffic)

    def _candidate(self, c: _Cluster) -> Candidate:
        return Candidate(c.city, c.country, tuple(a.code for a in c.airports), c.traffic)

    def _decide(self, query: str, found: Sequence[Airport], matched: str) -> Resolution:
        with_routes = [a for a in found if self._busy(a)]
        warnings: list[str] = []
        if not with_routes:
            warnings.append(f"No airport matching '{query}' has routes in this dataset.")
            with_routes = list(found)
        clusters = self._clusters(with_routes)
        # Only airports of the places offered: PRX (Paris, Texas) says nothing about Paris, France.
        left_out = [
            a.code for a in found if not self._busy(a) and a not in with_routes
            and any(great_circle_km(a, b) <= METRO_RADIUS_KM for c in clusters for b in c.airports)
        ]  # fmt: skip
        if left_out:
            warnings.append(
                f"Left out because they have no routes in this dataset: {', '.join(left_out)}."
            )
        if len(clusters) == 1:
            return Resolution("ok", tuple(clusters[0].airports), warnings=tuple(warnings),
                              matched_by=matched)  # fmt: skip
        top, runner_up = clusters[0], clusters[1]
        if top.traffic >= DOMINANCE_RATIO * max(runner_up.traffic, 1):
            others = "; ".join(
                f"{c.city}, {c.country} ({', '.join(a.code for a in c.airports)})"
                for c in clusters[1:MAX_CANDIDATES]
            )
            warnings.append(
                f"'{query}' also matches other places, much smaller: {others}. "
                f"Assumed {top.city}, {top.country}."
            )
            return Resolution("ok", tuple(top.airports), warnings=tuple(warnings),
                              matched_by=matched)  # fmt: skip
        cands = tuple(self._candidate(c) for c in clusters[:MAX_CANDIDATES])
        return Resolution("ambiguous", candidates=cands, warnings=tuple(warnings),
                          matched_by=matched)  # fmt: skip

    # -- find_airports -----------------------------------------------------------------------
    def search(
        self, query: str | None, country: str | None, limit: int
    ) -> tuple[list[tuple[Airport, str]], int, list[str]]:
        """Airports matching a query and/or a country: (ranked hits, total, warnings).
        Ranked by match type (see _tiers), then by route count."""
        if country and self.country_key(country) is None:
            return [], 0, [f"Unknown country '{country}'."]
        hits: dict[int, tuple[Airport, str]] = {}
        warnings: list[str] = []
        if query:
            n = normalise(query)
            if not n:
                raise InvalidQuery("query is empty")
            tiers = list(self._tiers(n))
            if not any(found for _, found in tiers):
                tiers = [("fuzzy", self._fuzzy(n, None, 3))]
                warnings += (
                    [f"No exact match for '{query}'; showing close spellings."]
                    if tiers[0][1]
                    else []
                )
            for how, found in tiers:
                for a in sorted(self._in_country(found, country), key=lambda x: -self._busy(x)):
                    hits.setdefault(a.id, (a, how))
        else:
            key = self.country_key(country or "")
            airports = sorted(self.by_country.get(key or "", ()), key=lambda x: -self._busy(x))
            hits = {a.id: (a, "country") for a in airports}
        ranked = list(hits.values())
        return ranked[:limit], len(ranked), warnings


# ---------------------------------------------------------------------------------------------
# One-stop alternatives
# ---------------------------------------------------------------------------------------------


def _airline_key(r: Route) -> object:
    return r.airline_id if r.airline_id is not None else r.airline_code


def find_one_stop(
    origin: Airport,
    destination: Airport,
    routes_from: Callable[[int], Sequence[Route]],
    airport_of: Callable[[int], Airport | None],
    routes_between: Callable[[int, int], Sequence[Route]],
    limit: int = 5,
) -> list[Itinerary]:
    """One-stop itineraries origin -> hub -> destination, best first.

    Ranked by detour ratio (via distance / direct distance, rounded to 0.1), then by the number of
    airlines on the two legs. Only non-stop (stops == 0) route rows count. The connection itself is
    NOT verified (no schedules), only that both legs existed in the data.
    """
    if origin.id == destination.id:
        return []
    direct = great_circle_km(origin, destination) or 1.0
    by_hub: dict[int, list[Route]] = defaultdict(list)
    for r in routes_from(origin.id):
        if r.stops == 0 and r.dst not in (origin.id, destination.id):
            by_hub[r.dst].append(r)
    found: list[Itinerary] = []
    for hub_id, leg1 in by_hub.items():
        leg2 = [r for r in routes_between(hub_id, destination.id) if r.stops == 0]
        hub = airport_of(hub_id)
        if not leg2 or hub is None:
            continue
        km = great_circle_km(origin, hub) + great_circle_km(hub, destination)
        found.append(Itinerary(origin, hub, destination, tuple(leg1), tuple(leg2), round(km),
                               round(km / direct, 2)))  # fmt: skip

    found.sort(key=itinerary_rank)
    return found[:limit]


def itinerary_rank(i: Itinerary) -> tuple[float, int, float, str]:
    """Sort key: small detour first (rounded to 0.1), then more airlines, then exact detour."""
    n = len({_airline_key(r) for r in i.leg1}) + len({_airline_key(r) for r in i.leg2})
    return (round(i.detour_ratio, 1), -n, i.detour_ratio, i.via.code)

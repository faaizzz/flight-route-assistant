"""route-mcp use cases: the four tools' logic and the one result envelope (stdlib only)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal, NotRequired, TypedDict

from route_mcp.domain import (
    AIRPORT_NOTES,
    Airport,
    Candidate,
    InvalidQuery,
    PlaceIndex,
    Resolution,
    Route,
    find_one_stop,
    great_circle_km,
    itinerary_rank,
    normalise,
)
from route_mcp.ports import RouteData

SNAPSHOT = {"routes": "about June 2014", "airports": "about 2017"}
DATA_NOTICE = (
    "Historical data: OpenFlights snapshot (routes about June 2014, airports about 2017). "
    "These are NOT live schedules: no times, prices or availability, and airlines, airports and "
    "routes may have changed or ceased since. Check current schedules before planning travel."
)
CONNECTION_NOTE = (
    "Connection not verified: the data has no schedules, layover or minimum connection times."
)
MAX_TEXT = 100
MAX_LIMIT = 50


# --- result shapes (TypedDicts: typed output schemas without any framework in the core) ---------
class AirportInfo(TypedDict):
    code: str
    iata: str | None
    icao: str | None
    name: str
    city: str
    country: str
    route_count: int
    note: NotRequired[str]


class AirlineInfo(TypedDict):
    iata: str | None
    name: str
    codeshare: bool
    active: bool | None


class DirectRoute(TypedDict):
    origin: AirportInfo
    destination: AirportInfo
    airlines: list[AirlineInfo]
    distance_km: int
    confidence_note: NotRequired[str]


class OneStop(TypedDict):
    origin: AirportInfo
    via: AirportInfo
    destination: AirportInfo
    first_leg_airlines: list[AirlineInfo]
    second_leg_airlines: list[AirlineInfo]
    distance_km: int
    detour_ratio: float
    note: str


class CandidateInfo(TypedDict):
    input: str | None
    city: str
    country: str
    airports: list[str]
    route_count: int


class DatasetInfo(TypedDict):
    source: str
    license: str
    version: str
    snapshot: dict[str, str]
    counts: dict[str, int]
    limitations: list[str]


class Envelope[T](TypedDict):
    status: Literal["ok", "not_found", "ambiguous"]
    results: list[T]
    result_count: int
    truncated: bool
    data_notice: str
    dataset_version: str
    snapshot: dict[str, str]
    warnings: list[str]
    candidates: NotRequired[list[CandidateInfo]]
    resolved: NotRequired[dict[str, list[str]]]


def envelope(
    status: str,
    results: list[Any],
    *,
    dataset_version: str,
    truncated: bool = False,
    warnings: list[str] | None = None,
    candidates: list[CandidateInfo] | None = None,
    resolved: dict[str, list[str]] | None = None,
) -> Envelope[Any]:
    out: Envelope[Any] = {
        "status": status,  # type: ignore[typeddict-item]
        "results": results,
        "result_count": len(results),
        "truncated": truncated,
        "data_notice": DATA_NOTICE,
        "dataset_version": dataset_version,
        "snapshot": dict(SNAPSHOT),
        "warnings": list(dict.fromkeys(warnings or [])),
    }
    if candidates:
        out["candidates"] = candidates
    if resolved:
        out["resolved"] = resolved
    return out


def _text(value: str | None, name: str) -> str:
    value = (value or "").strip()
    if not value:
        raise InvalidQuery(f"{name} must not be empty")
    if len(value) > MAX_TEXT:
        raise InvalidQuery(f"{name} is longer than {MAX_TEXT} characters")
    return value


def _limit(value: int, name: str = "limit") -> int:
    if not 1 <= value <= MAX_LIMIT:
        raise InvalidQuery(f"{name} must be between 1 and {MAX_LIMIT}")
    return value


class RouteDiscovery:
    def __init__(self, data: RouteData, dataset_version: str) -> None:
        self.data = data
        self.version = dataset_version
        self.places = PlaceIndex(data.airports(), data.route_count)

    # -- helpers -----------------------------------------------------------------------------
    def _env(self, status: str, results: list[Any], **kw: Any) -> Envelope[Any]:
        return envelope(status, results, dataset_version=self.version, **kw)

    def _info(self, a: Airport) -> AirportInfo:
        info: AirportInfo = {
            "code": a.code, "iata": a.iata, "icao": a.icao, "name": a.name, "city": a.city,
            "country": a.country, "route_count": self.data.route_count(a.id),
        }  # fmt: skip
        if a.iata in AIRPORT_NOTES:
            info["note"] = AIRPORT_NOTES[a.iata]
        return info

    def _airlines(self, routes: list[Route]) -> list[AirlineInfo]:
        rows: dict[object, list[Route]] = defaultdict(list)
        for r in routes:
            rows[r.airline_id if r.airline_id is not None else r.airline_code].append(r)
        out: list[AirlineInfo] = []
        for group in rows.values():
            first = group[0]
            airline = self.data.airline(first.airline_id) if first.airline_id is not None else None
            out.append({
                "iata": airline.iata if airline else first.airline_code,
                "name": airline.name if airline else f"Unknown airline ({first.airline_code})",
                "codeshare": all(r.codeshare for r in group),
                "active": airline.active if airline else None,
            })  # fmt: skip
        return sorted(out, key=lambda x: (x["codeshare"], x["name"]))

    def _candidates(self, field: str, res: Resolution) -> list[CandidateInfo]:
        return [self._cand(field, c) for c in res.candidates]

    @staticmethod
    def _cand(field: str | None, c: Candidate) -> CandidateInfo:
        return {"input": field, "city": c.city, "country": c.country,
                "airports": list(c.airports), "route_count": c.route_count}  # fmt: skip

    def _notes(self, airports: list[Airport]) -> list[str]:
        return [f"{a.code}: {AIRPORT_NOTES[a.iata]}" for a in airports if a.iata in AIRPORT_NOTES]

    def _resolve_pair(
        self, origin: str, destination: str, o_country: str | None, d_country: str | None
    ) -> tuple[Resolution, Resolution, Envelope[Any] | None]:
        """Resolve both places; the third item is a ready envelope when either one is not ok."""
        o = self.places.resolve(_text(origin, "origin"), o_country)
        d = self.places.resolve(_text(destination, "destination"), d_country)
        if "ok" == o.status == d.status:
            return o, d, None
        warnings = [f"origin: {w}" for w in o.warnings] + [f"destination: {w}" for w in d.warnings]
        cands = (self._candidates(origin, o) if o.status == "ambiguous" else []) + (
            self._candidates(destination, d) if d.status == "ambiguous" else []
        )
        status = "ambiguous" if cands else "not_found"
        if cands:
            warnings.append(
                "Ask the user which place they mean, or call again with an IATA code or the "
                "origin_country / destination_country argument."
            )
        return o, d, self._env(status, [], warnings=warnings, candidates=cands)

    # -- tools -------------------------------------------------------------------------------
    def find_airports(
        self, query: str | None = None, country: str | None = None, limit: int = 10
    ) -> Envelope[AirportInfo]:
        limit = _limit(limit)
        if not (query or "").strip() and not (country or "").strip():
            raise InvalidQuery("give a query, a country, or both")
        q = _text(query, "query") if (query or "").strip() else None
        c = _text(country, "country") if (country or "").strip() else None
        hits, total, warnings = self.places.search(q, c, limit)
        infos = [self._info(a) for a, _ in hits]
        if not infos and not warnings:
            warnings.append("No airport matches.")
        return self._env("ok" if infos else "not_found", infos, truncated=total > len(infos),
                         warnings=warnings + self._notes([a for a, _ in hits]))  # fmt: skip

    def find_direct_routes(
        self,
        origin: str,
        destination: str,
        airline: str | None = None,
        limit: int = 20,
        origin_country: str | None = None,
        destination_country: str | None = None,
    ) -> Envelope[DirectRoute]:
        limit = _limit(limit)
        o, d, early = self._resolve_pair(origin, destination, origin_country, destination_country)
        if early:
            return early
        wanted = normalise(airline) if airline and airline.strip() else None
        pairs: list[DirectRoute] = []
        for a in o.airports:
            for b in d.airports:
                if a.id == b.id:
                    continue
                routes = [r for r in self.data.routes_between(a.id, b.id) if r.stops == 0]
                if wanted:
                    routes = [r for r in routes if self._is_airline(r, wanted)]
                if not routes:
                    continue
                airlines = self._airlines(routes)
                pair: DirectRoute = {
                    "origin": self._info(a), "destination": self._info(b), "airlines": airlines,
                    "distance_km": round(great_circle_km(a, b)),
                }  # fmt: skip
                if all(x["codeshare"] for x in airlines):
                    pair["confidence_note"] = (
                        "Listed only as codeshare: the operating carrier may differ."
                    )
                elif all(x["active"] is False for x in airlines):
                    pair["confidence_note"] = (
                        "All listed airlines are flagged inactive in the data."
                    )
                pairs.append(pair)
        pairs.sort(key=lambda p: (-len(p["airlines"]), -p["origin"]["route_count"]))
        warnings = list(o.warnings) + list(d.warnings) + self._notes(list(o.airports + d.airports))
        if not pairs:
            warnings.append(
                f"No direct (non-stop) route from {origin} to {destination} in this dataset"
                + (f" for airline '{airline}'" if wanted else "")
                + ". suggest_alternative_routes can look for one-stop options."
            )
        resolved = {"origin": [a.code for a in o.airports],
                    "destination": [a.code for a in d.airports]}  # fmt: skip
        return self._env("ok", pairs[:limit], truncated=len(pairs) > limit, warnings=warnings,
                         resolved=resolved)  # fmt: skip

    def _is_airline(self, r: Route, wanted: str) -> bool:
        airline = self.data.airline(r.airline_id) if r.airline_id is not None else None
        codes = {normalise(c) for c in (r.airline_code, airline and airline.iata,
                                        airline and airline.icao) if c}  # fmt: skip
        return wanted in codes or bool(airline and wanted in normalise(airline.name))

    def suggest_alternatives(
        self,
        origin: str,
        destination: str,
        max_results: int = 5,
        origin_country: str | None = None,
        destination_country: str | None = None,
    ) -> Envelope[OneStop]:
        max_results = _limit(max_results, "max_results")
        o, d, early = self._resolve_pair(origin, destination, origin_country, destination_country)
        if early:
            return early
        found = []
        for a in o.airports:
            for b in d.airports:
                found += find_one_stop(a, b, self.data.routes_from, self.data.airport_by_id,
                                       self.data.routes_between, limit=max_results)  # fmt: skip
        found.sort(key=itinerary_rank)
        results: list[OneStop] = [
            {
                "origin": self._info(i.origin), "via": self._info(i.via),
                "destination": self._info(i.destination),
                "first_leg_airlines": self._airlines(list(i.leg1)),
                "second_leg_airlines": self._airlines(list(i.leg2)),
                "distance_km": i.distance_km, "detour_ratio": i.detour_ratio,
                "note": CONNECTION_NOTE,
            }
            for i in found[:max_results]
        ]  # fmt: skip
        warnings = list(o.warnings) + list(d.warnings)
        direct = [
            r for a in o.airports for b in d.airports
            for r in self.data.routes_between(a.id, b.id) if r.stops == 0
        ]  # fmt: skip
        if direct:
            warnings.append("A direct route exists in this dataset: see find_direct_routes.")
        if not results:
            warnings.append("No one-stop connection found in this dataset.")
        resolved = {"origin": [a.code for a in o.airports],
                    "destination": [a.code for a in d.airports]}  # fmt: skip
        return self._env("ok", results, truncated=len(found) > max_results, warnings=warnings,
                         resolved=resolved)  # fmt: skip

    def dataset_info(self) -> Envelope[DatasetInfo]:
        info: DatasetInfo = {
            "source": "OpenFlights (https://openflights.org/data.php)",
            "license": "Open Database License (ODbL) 1.0; attribution: OpenFlights.org",
            "version": self.version,
            "snapshot": dict(SNAPSHOT),
            "counts": self.data.stats(),
            "limitations": [
                "Routes stopped being updated in June 2014; the airport table is from about 2017.",
                "No schedules, times, prices or seat availability exist in this data.",
                "Berlin Brandenburg (BER) is missing; Berlin Tegel and Schönefeld (closed 2020) "
                "are present. Airlines such as Air Berlin and Germanwings still appear as active.",
                "The airline 'active' flag is unreliable; 21.6% of route rows are codeshares.",
                "Some route rows could not be linked to an airport and were skipped "
                "(see counts.routes_skipped).",
                "'Direct' means a route row with zero stops.",
            ],
        }
        return self._env("ok", [info])

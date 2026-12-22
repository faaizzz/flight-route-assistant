"""route-mcp use cases: the five tools' logic and the one result envelope (stdlib only)."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Literal, NotRequired, TypedDict

from route_mcp.aliases import AIRPORT_NOTES
from route_mcp.domain import (
    Airport,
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
MAX_DESTINATIONS = 300  # list_destinations: the busiest hub (FRA) has 239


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


# "from" is a keyword, hence the functional syntax. Compact on purpose: a hub has 239 of these.
Destination = TypedDict(
    "Destination",
    {
        "code": str,
        "city": str,
        "country": str,
        "from": list[str],  # codes of the origin airports that serve it
        "airlines": list[str],  # "TAP Portugal (TP)"
        "codeshare_only": list[str],  # airlines whose rows to this airport are all codeshares
    },
)


class Totals(TypedDict):
    destinations: int  # over the whole filtered set, before the limit
    country_count: int
    countries: dict[str, int]  # destinations per country, most first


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
    totals: NotRequired[Totals]


def envelope(
    status: str,
    results: list[Any],
    *,
    dataset_version: str,
    truncated: bool = False,
    warnings: list[str] | None = None,
    candidates: list[CandidateInfo] | None = None,
    resolved: dict[str, list[str]] | None = None,
    totals: Totals | None = None,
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
    if totals is not None:
        out["totals"] = totals
    return out


def _text(value: str | None, name: str) -> str:
    value = (value or "").strip()
    if not value:
        raise InvalidQuery(f"{name} must not be empty")
    if len(value) > MAX_TEXT:
        raise InvalidQuery(f"{name} is longer than {MAX_TEXT} characters")
    return value


def _limit(value: int, name: str = "limit", maximum: int = MAX_LIMIT) -> int:
    if not 1 <= value <= maximum:
        raise InvalidQuery(f"{name} must be between 1 and {maximum}")
    return value


def _airline_label(a: AirlineInfo) -> str:
    """ "TAP Portugal (TP)"; unknown airlines already carry their code in the name."""
    if not a["iata"] or a["name"].endswith(f"({a['iata']})"):
        return a["name"]
    return f"{a['name']} ({a['iata']})"


def _resolved(o: Resolution, d: Resolution) -> dict[str, list[str]]:
    return {"origin": [a.code for a in o.airports], "destination": [a.code for a in d.airports]}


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

    @staticmethod
    def _candidates(field: str, res: Resolution) -> list[CandidateInfo]:
        return [
            {"input": field, "city": c.city, "country": c.country, "airports": list(c.airports),
             "route_count": c.route_count}
            for c in res.candidates
        ]  # fmt: skip

    def _notes(self, airports: list[Airport]) -> list[str]:
        return [f"{a.code}: {AIRPORT_NOTES[a.iata]}" for a in airports if a.iata in AIRPORT_NOTES]

    def _unresolved(self, places: list[tuple[str, str, Resolution]]) -> Envelope[Any] | None:
        """A ready envelope when any place (field name, user input, resolution) is not ok."""
        if all(r.status == "ok" for _, _, r in places):
            return None
        warnings = [f"{field}: {w}" for field, _, r in places for w in r.warnings]
        cands = [
            c for field, text, r in places if r.status == "ambiguous"
            for c in self._candidates(text, r)
        ]  # fmt: skip
        if cands:
            hint = " / ".join(f"{field}_country" for field, _, _ in places)
            warnings.append(
                "Ask the user which place they mean, or call again with an IATA code or the "
                f"{hint} argument."
            )
        return self._env("ambiguous" if cands else "not_found", [], warnings=warnings,
                         candidates=cands)  # fmt: skip

    def _resolve_pair(
        self, origin: str, destination: str, o_country: str | None, d_country: str | None
    ) -> tuple[Resolution, Resolution, Envelope[Any] | None]:
        """Resolve both places; the third item is a ready envelope when either one is not ok."""
        o = self.places.resolve(_text(origin, "origin"), o_country)
        d = self.places.resolve(_text(destination, "destination"), d_country)
        return o, d, self._unresolved([("origin", origin, o), ("destination", destination, d)])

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
        used = {p[side]["code"] for p in pairs for side in ("origin", "destination")}
        unused = [a.code for a in o.airports + d.airports
                  if a.code not in used and self.data.route_count(a.id)]  # fmt: skip
        if unused:
            warnings.append(
                f"Searched, but without a direct route in this result: {', '.join(unused)}. "
                "Each of them does have routes to other places in this dataset."
            )
        if not pairs:
            warnings.append(
                f"No direct (non-stop) route from {origin} to {destination} in this dataset"
                + (f" for airline '{airline}'" if wanted else "")
                + ". suggest_alternative_routes can look for one-stop options."
            )
        return self._env("ok", pairs[:limit], truncated=len(pairs) > limit, warnings=warnings,
                         resolved=_resolved(o, d))  # fmt: skip

    def _is_airline(self, r: Route, wanted: str) -> bool:
        airline = self.data.airline(r.airline_id) if r.airline_id is not None else None
        codes = {normalise(c) for c in (r.airline_code, airline and airline.iata,
                                        airline and airline.icao) if c}  # fmt: skip
        return wanted in codes or bool(airline and wanted in normalise(airline.name))

    def list_destinations(
        self,
        origin: str,
        countries: list[str] | None = None,
        airline: str | None = None,
        limit: int = 100,
        origin_country: str | None = None,
    ) -> Envelope[Destination]:
        """Every direct destination airport of an origin (a city expands to its airports)."""
        limit = _limit(limit, maximum=MAX_DESTINATIONS)
        o = self.places.resolve(_text(origin, "origin"), origin_country)
        if early := self._unresolved([("origin", origin, o)]):
            return early
        resolved = {"origin": [a.code for a in o.airports]}
        warnings = list(o.warnings)
        keys: dict[str, str] = {}  # normalised country -> the name the user gave
        for name in countries or []:
            key = self.places.country_key(_text(name, "countries"))
            if key is None:
                warnings.append(f"Unknown country '{name}'.")
            else:
                keys.setdefault(key, name.strip())
        if countries and not keys:
            warnings.append("None of the given countries is known, so no destinations are listed.")
            return self._env("not_found", [], warnings=warnings, resolved=resolved)

        wanted = normalise(airline) if airline and airline.strip() else None
        origin_ids = {a.id for a in o.airports}
        by_dest: dict[int, list[Route]] = defaultdict(list)
        for a in o.airports:
            for r in self.data.routes_from(a.id):
                if r.stops == 0 and r.dst not in origin_ids and (
                    not wanted or self._is_airline(r, wanted)
                ):  # fmt: skip
                    by_dest[r.dst].append(r)
        found: list[Destination] = []
        for dst_id, routes in by_dest.items():
            dest = self.data.airport_by_id(dst_id)
            if dest is None or (keys and normalise(dest.country) not in keys):
                continue
            airlines = self._airlines(routes)
            sources = {r.src for r in routes}
            found.append({
                "code": dest.code, "city": dest.city, "country": dest.country,
                "from": [a.code for a in o.airports if a.id in sources],
                "airlines": [_airline_label(x) for x in airlines if not x["codeshare"]],
                "codeshare_only": [_airline_label(x) for x in airlines if x["codeshare"]],
            })  # fmt: skip
        found.sort(key=lambda d: (-len(d["airlines"]) - len(d["codeshare_only"]), d["code"]))
        per_country = Counter(d["country"] for d in found)
        totals: Totals = {
            "destinations": len(found),
            "country_count": len(per_country),
            "countries": dict(sorted(per_country.items(), key=lambda kv: (-kv[1], kv[0]))),
        }
        scope = f" with airline '{airline}'" if wanted else ""
        if keys:
            present = {normalise(c) for c in per_country}
            missing = [name for key, name in keys.items() if key not in present]
            if missing:
                warnings.append(f"No direct destinations from {origin}{scope} in: "
                                f"{', '.join(missing)}.")  # fmt: skip
        elif not found:
            warnings.append(f"No direct destinations from {origin}{scope} in this dataset.")
        warnings += self._notes(list(o.airports))
        return self._env("ok", found[:limit], truncated=len(found) > limit, warnings=warnings,
                         resolved=resolved, totals=totals)  # fmt: skip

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
            f"{a.code}-{b.code}" for a in o.airports for b in d.airports
            if a.id != b.id and any(r.stops == 0 for r in self.data.routes_between(a.id, b.id))
        ]  # fmt: skip
        if direct:
            warnings.append(
                f"Direct routes exist in this dataset: {', '.join(direct)}. Mention them first; "
                "find_direct_routes lists their airlines."
            )
        if not results:
            warnings.append("No one-stop connection found in this dataset.")
        return self._env("ok", results, truncated=len(found) > max_results, warnings=warnings,
                         resolved=_resolved(o, d))  # fmt: skip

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

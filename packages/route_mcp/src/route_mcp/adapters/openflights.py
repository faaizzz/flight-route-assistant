"""OpenFlights adapter: parses the three .dat files into in-memory indexes (implements RouteData).

Data: https://openflights.org/data.php, Open Database License (ODbL). Notes from the data analysis:
null forms are \\N, "", "-" and "N/A"; routes.dat uses CRLF; route endpoints must be joined by
airport id FIRST (the airport table is newer than the routes: route code 'IST' means Ataturk,
which airports.dat now files under 'ISL').
"""

from __future__ import annotations

import csv
import logging
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path

from route_mcp.domain import Airline, Airport, Route

log = logging.getLogger(__name__)
NULLS = {"\\N", "", "-", "N/A"}
COLUMNS = {"airports.dat": 14, "airlines.dat": 8, "routes.dat": 9}


class DataError(ValueError):
    """The dataset failed a load check."""


def _n(value: str) -> str | None:
    value = value.strip()
    return None if value in NULLS else value


def _int(value: str) -> int | None:
    v = _n(value)
    return int(v) if v is not None and v.lstrip("-").isdigit() else None


def _rows(path: Path, columns: int):
    with path.open(encoding="utf-8", newline="") as fh:
        for line_no, row in enumerate(csv.reader(fh), start=1):
            if not row:
                continue
            if len(row) != columns:
                raise DataError(
                    f"{path.name}:{line_no}: expected {columns} columns, got {len(row)}"
                )
            yield row


class InMemoryRouteData:
    def __init__(
        self,
        airports: Sequence[Airport],
        airlines: Sequence[Airline],
        routes: Sequence[Route],
        counts: dict[str, int],
    ) -> None:
        self._airports = list(airports)
        self._by_id = {a.id: a for a in airports}
        self._by_code = {a.iata: a for a in airports if a.iata}
        self._by_code.update(
            {a.icao: a for a in airports if a.icao and a.icao not in self._by_code}
        )
        self._airlines = {a.id: a for a in airlines}
        self._from: dict[int, list[Route]] = defaultdict(list)
        self._between: dict[tuple[int, int], list[Route]] = defaultdict(list)
        self._count: Counter[int] = Counter()
        for r in routes:
            self._from[r.src].append(r)
            self._between[(r.src, r.dst)].append(r)
            self._count[r.src] += 1
            self._count[r.dst] += 1
        self._stats = {**counts, "airports_with_routes": len(self._count)}

    def airports(self) -> Sequence[Airport]:
        return self._airports

    def airport(self, code: str) -> Airport | None:
        return self._by_code.get(code.upper())

    def airport_by_id(self, airport_id: int) -> Airport | None:
        return self._by_id.get(airport_id)

    def airline(self, airline_id: int) -> Airline | None:
        return self._airlines.get(airline_id)

    def routes_from(self, airport_id: int) -> Sequence[Route]:
        return self._from.get(airport_id, ())

    def routes_between(self, src: int, dst: int) -> Sequence[Route]:
        return self._between.get((src, dst), ())

    def route_count(self, airport_id: int) -> int:
        return self._count.get(airport_id, 0)

    def stats(self) -> dict[str, int]:
        return dict(self._stats)


def dataset_version(data_dir: Path) -> str:
    """'openflights@<short commit>', from the COMMIT file written by scripts/fetch_data.py."""
    marker = Path(data_dir) / "COMMIT"
    commit = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    return f"openflights@{commit[:7]}" if commit else "openflights@unknown"


def load(data_dir: Path, *, max_skipped_share: float = 0.02) -> InMemoryRouteData:
    data_dir = Path(data_dir)
    airports: list[Airport] = []
    for r in _rows(data_dir / "airports.dat", COLUMNS["airports.dat"]):
        lat, lon = float(r[6]), float(r[7])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise DataError(f"airport {r[0]}: coordinates out of range")
        iata, icao = _n(r[4]), _n(r[5])
        airports.append(Airport(int(r[0]), r[1].strip(), r[2].strip(), r[3].strip(),
                                iata.upper() if iata else None, icao.upper() if icao else None,
                                lat, lon))  # fmt: skip
    by_id = {a.id: a for a in airports}
    by_iata = {a.iata: a for a in airports if a.iata}
    by_icao = {a.icao: a for a in airports if a.icao}
    if len(by_id) != len(airports):
        raise DataError("duplicate airport ids")
    if len(by_iata) != sum(1 for a in airports if a.iata):
        raise DataError("duplicate IATA codes")

    airlines = [
        Airline(int(r[0]), r[1].strip(), _n(r[3]), _n(r[4]), _n(r[6]),
                {"Y": True, "N": False}.get(r[7].strip().upper()))  # 'n' (1 row) counts as N
        for r in _rows(data_dir / "airlines.dat", COLUMNS["airlines.dat"])
    ]  # fmt: skip
    if len({a.id for a in airlines}) != len(airlines):
        raise DataError("duplicate airline ids")

    def endpoint(code: str, ident: str) -> tuple[Airport | None, bool]:
        """Airport by id first, then IATA, then ICAO. Second item: id and code disagree."""
        by = by_id.get(_int(ident) or -1)
        found = by or by_iata.get(code) or by_icao.get(code)
        mismatch = by is not None and bool(by.iata) and by.iata != code and bool(code)
        return found, mismatch

    routes: list[Route] = []
    total = skipped = loops = mismatches = 0
    for r in _rows(data_dir / "routes.dat", COLUMNS["routes.dat"]):
        total += 1
        src, m1 = endpoint(r[2], r[3])
        dst, m2 = endpoint(r[4], r[5])
        mismatches += m1 + m2
        if src is None or dst is None:
            skipped += 1
            continue
        if src.id == dst.id:
            loops += 1
            continue
        routes.append(Route(_int(r[1]), _n(r[0]), src.id, dst.id, r[6].strip() == "Y",
                            _int(r[7]) or 0))  # fmt: skip
    if total and skipped / total > max_skipped_share:
        raise DataError(f"{skipped} of {total} routes have an unresolvable airport (too many)")
    counts = {"airports": len(airports), "airlines": len(airlines), "routes": len(routes),
              "routes_in_file": total, "routes_skipped": skipped, "routes_self_loops": loops,
              "route_endpoints_where_id_and_code_disagree": mismatches}  # fmt: skip
    log.info("dataset loaded", extra={"counts": counts})
    return InMemoryRouteData(airports, airlines, routes, counts)

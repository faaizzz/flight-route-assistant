"""Cut the small test fixtures (a slice of the real OpenFlights files) out of data/raw.

Usage: python scripts/fetch_data.py && python scripts/make_fixtures.py
The slice keeps the real quirks the tests rely on (IST/ISL id join, null IATA, null airline id,
codeshare-only pair, stops=1 row, self-loop, CRLF in routes.dat, unresolvable endpoints).
OpenFlights data: Open Database License (ODbL), https://openflights.org/data.php
"""

from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

RAW = Path("data/raw")
OUT = Path("packages/route_mcp/tests/fixtures")
IATA = """SXF TXL THF LIS OPO FAO MUC FRA HHN QEF DUS NUE CGN HAM STR LHR LGW LCY STN LTN YXU LOZ
CDG ORY LBG PRX JFK LGA JRB JRA EWR PDX PWM PTJ SJC SJO SJI SYQ SCL SCQ STI LIN MXP FCO CIA
ISL SAW IST ZRH VIE PRG BCN MAD CPH WAW AMS BRU DUB ATH SVQ HAJ GOT BHX BHM PKN DWD SYD PEK
BOM KBP RMA ZCO PZS SIC NOP BRS BRI GVA LYS NCE VLC VLN NCL NTL""".split()  # noqa: SIM905
ICAO = ["ZLIC"]  # Yinchuan: an airport without an IATA code that routes still reference
UNRESOLVED = 6  # raw rows whose endpoints are not in the airport table at all


def read(name: str) -> list[list[str]]:
    with (RAW / name).open(encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh))


def main() -> None:
    airports = {r[0]: r for r in read("airports.dat")}
    by_iata = {r[4]: r[0] for r in airports.values() if r[4] != "\\N"}
    by_icao = {r[5]: r[0] for r in airports.values() if r[5] != "\\N"}
    # case variants of one city (BRISTOL / Bristol) and the empty-city airport
    keep = {by_iata[c] for c in IATA if c in by_iata} | {by_icao[c] for c in ICAO}
    keep |= {i for i, r in airports.items() if r[2].lower() == "bristol"}
    routes = read("routes.dat")

    def ident(code: str, ident_: str) -> str | None:
        if ident_ in airports:
            return ident_
        return by_iata.get(code) or by_icao.get(code)

    def ends(r: list[str]) -> tuple[str | None, str | None]:
        return ident(r[2], r[3]), ident(r[4], r[5])

    # specific quirk rows: add their endpoints to the airport set
    extras = defaultdict(list)
    for r in routes:
        a, b = ends(r)
        if r[1] == "\\N" and r[0] == "WT":
            extras["null_airline"].append(r)
        if r[7] == "1":
            extras["stops1"].append(r)
        if a is not None and a == b:
            extras["loop"].append(r)
        if "ZLIC" in (airports.get(a, [""] * 6)[5], airports.get(b, [""] * 6)[5]):
            extras["inc"].append(r)
    for rows in extras.values():
        for r in rows[:3]:
            keep |= {x for x in ends(r) if x}
    selected = [r for r in routes if all(x in keep for x in ends(r))]
    selected += [r for r in extras["null_airline"][:2] if r not in selected]
    unresolved = [r for r in routes if None in ends(r)][:UNRESOLVED]
    out_routes = selected + [r for r in unresolved if r not in selected]

    airline_ids = {r[1] for r in out_routes if r[1] != "\\N"}
    airlines = [r for r in read("airlines.dat") if r[0] in airline_ids or r[0] == "-1"]
    out_airports = [airports[i] for i in sorted(keep, key=int)]

    OUT.mkdir(parents=True, exist_ok=True)

    # airports/airlines: rewrite the original text lines to keep \N and quoting byte-exact
    for name, rows, key in (("airports.dat", out_airports, 0), ("airlines.dat", airlines, 0)):
        wanted = {r[key] for r in rows}
        lines = (RAW / name).read_text(encoding="utf-8").splitlines()
        picked = [ln for ln in lines if ln.split(",", 1)[0] in wanted]
        (OUT / name).write_text("\n".join(picked) + "\n", encoding="utf-8", newline="")
    raw_routes = (RAW / "routes.dat").read_bytes().decode("utf-8").split("\r\n")
    wanted_rows = {",".join(r) for r in out_routes}
    (OUT / "routes.dat").write_bytes(
        ("\r\n".join(ln for ln in raw_routes if ln in wanted_rows) + "\r\n").encode("utf-8")
    )
    print(f"airports={len(out_airports)} airlines={len(airlines)} routes={len(out_routes)}")


if __name__ == "__main__":
    if not RAW.exists():
        sys.exit("run scripts/fetch_data.py first")
    main()

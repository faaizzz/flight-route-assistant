"""Acceptance checks on the full OpenFlights files (skipped when data/raw is absent).

Run `uv run python scripts/fetch_data.py` once to enable them.
"""

from pathlib import Path

import pytest
from route_mcp.adapters.openflights import load
from route_mcp.use_cases import RouteDiscovery

RAW = Path(__file__).resolve().parents[3] / "data" / "raw"
pytestmark = pytest.mark.skipif(not (RAW / "routes.dat").exists(), reason="data/raw not fetched")


@pytest.fixture(scope="module")
def rd() -> RouteDiscovery:
    return RouteDiscovery(load(RAW), "openflights@full")


def test_load_counts_match_the_data_analysis(rd):
    s = rd.data.stats()
    assert (s["airports"], s["airlines"], s["routes_in_file"]) == (7698, 6162, 67663)
    assert s["routes_skipped"] == 571
    assert s["route_endpoints_where_id_and_code_disagree"] == 727


def test_berlin_to_lisbon_is_sxf_with_tap_and_easyjet(rd):
    out = rd.find_direct_routes("Berlin", "Lisbon")
    assert out["status"] == "ok"
    assert [r["origin"]["code"] for r in out["results"]] == ["SXF"]
    assert {a["iata"] for a in out["results"][0]["airlines"]} == {"TP", "U2"}
    assert any("2020" in w for w in out["warnings"])


def test_ambiguous_cities(rd):
    for city in ("Portland", "San Jose", "Santiago", "Birmingham", "Valencia"):
        assert rd.find_direct_routes(city, "Lisbon")["status"] == "ambiguous", city
    assert rd.find_direct_routes("London", "Lisbon")["status"] == "ok"


def test_istanbul_join_by_id(rd):
    ist = rd.data.airport("ISL")  # Ataturk, filed under ISL in the airport table
    assert rd.data.route_count(ist.id) > 700
    assert rd.data.route_count(rd.data.airport("IST").id) == 0  # the new airport has no routes

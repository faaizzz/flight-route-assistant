"""Acceptance checks of the demo and design claims on the full committed OpenFlights data."""

from route_fakes import discovery


def test_berlin_to_lisbon_is_sxf_with_tap_and_easyjet():
    out = discovery().find_direct_routes("Berlin", "Lisbon")
    assert out["status"] == "ok"
    assert [r["origin"]["code"] for r in out["results"]] == ["SXF"]
    assert {a["iata"] for a in out["results"][0]["airlines"]} == {"TP", "U2"}
    assert any("2020" in w for w in out["warnings"])
    (note,) = [w for w in out["warnings"] if w.startswith("Searched, but without")]
    assert "TXL" in note and "SXF" not in note and "LIS" not in note and "THF" not in note


def test_ambiguous_cities():
    rd = discovery()
    for city in ("Portland", "San Jose", "Santiago", "Birmingham", "Valencia"):
        assert rd.find_direct_routes(city, "Lisbon")["status"] == "ambiguous", city
    assert rd.find_direct_routes("London", "Lisbon")["status"] == "ok"


SOUTH_AMERICA = [
    "Argentina", "Bolivia", "Brazil", "Chile", "Colombia", "Ecuador", "Guyana", "Paraguay",
    "Peru", "Suriname", "Uruguay", "Venezuela",
]  # fmt: skip


def test_lisbon_destination_counts():
    out = discovery().list_destinations("LIS")
    assert out["totals"]["destinations"] == 103
    assert out["totals"]["country_count"] == len(out["totals"]["countries"]) == 39
    assert out["result_count"] == 100 and out["truncated"]  # the default limit
    assert sum(out["totals"]["countries"].values()) == 103


def test_lisbon_to_south_america():
    out = discovery().list_destinations("LIS", countries=SOUTH_AMERICA, limit=300)
    assert {d["code"] for d in out["results"]} == {
        "BSB", "CCS", "CNF", "FOR", "GIG", "GRU", "NAT", "POA", "REC", "SSA", "VCP",
    }  # fmt: skip
    assert out["totals"]["destinations"] == 11 and not out["truncated"]
    assert set(out["totals"]["countries"]) == {"Brazil", "Venezuela"}
    assert any(
        w.startswith("No direct destinations from LIS in: Argentina") for w in out["warnings"]
    )


def test_berlin_expands_to_both_airports_without_double_counting():
    rd = discovery()
    assert rd.list_destinations("Berlin")["totals"]["destinations"] == 142
    assert rd.list_destinations("TXL")["totals"]["destinations"] == 109
    assert rd.list_destinations("SXF")["totals"]["destinations"] == 69


def test_frankfurt_limit_300_is_complete_and_limit_10_still_counts_everything():
    rd = discovery()
    full = rd.list_destinations("FRA", limit=300)
    assert full["result_count"] == full["totals"]["destinations"] == 239 and not full["truncated"]
    part = rd.list_destinations("FRA", limit=10)
    assert part["truncated"] and part["result_count"] == 10
    assert part["totals"]["destinations"] == 239
    assert part["totals"]["country_count"] == full["totals"]["country_count"] == 93
    assert part["results"] == full["results"][:10]


def test_istanbul_answers_point_to_every_airport_with_direct_routes():
    rd = discovery()
    ist = rd.find_direct_routes("IST", "London")
    assert ist["results"] == []
    assert any("ISL, SAW" in w and "each one" in w for w in ist["warnings"])
    saw = rd.suggest_alternatives("SAW", "London")
    (note,) = [w for w in saw["warnings"] if w.startswith("Direct routes exist")]
    assert "SAW-LGW" in note and "SAW-STN" in note and "SAW-LHR" not in note


def test_left_out_airports_belong_to_the_place_that_was_searched():
    rd = discovery()
    paris = " ".join(rd.find_direct_routes("Paris", "New York")["warnings"])
    assert "LBG" in paris and "PRX" not in paris  # PRX is in Paris, Texas
    assert "THF" in " ".join(rd.find_direct_routes("Berlin", "Lisbon")["warnings"])

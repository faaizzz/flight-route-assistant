"""Acceptance checks of the demo and design claims on the full committed OpenFlights data."""

from route_fakes import discovery


def test_berlin_to_lisbon_is_sxf_with_tap_and_easyjet():
    out = discovery().find_direct_routes("Berlin", "Lisbon")
    assert out["status"] == "ok"
    assert [r["origin"]["code"] for r in out["results"]] == ["SXF"]
    assert {a["iata"] for a in out["results"][0]["airlines"]} == {"TP", "U2"}
    assert any("2020" in w for w in out["warnings"])


def test_ambiguous_cities():
    rd = discovery()
    for city in ("Portland", "San Jose", "Santiago", "Birmingham", "Valencia"):
        assert rd.find_direct_routes(city, "Lisbon")["status"] == "ambiguous", city
    assert rd.find_direct_routes("London", "Lisbon")["status"] == "ok"

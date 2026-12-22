import pytest
from route_fakes import FakeRouteData, airport, discovery
from route_mcp.domain import InvalidQuery, Route
from route_mcp.use_cases import RouteDiscovery

ENVELOPE_KEYS = {
    "status", "results", "result_count", "truncated", "data_notice", "dataset_version",
    "snapshot", "warnings",
}  # fmt: skip


@pytest.fixture(scope="module")
def rd():
    return discovery()


def test_berlin_to_lisbon(rd):
    out = rd.find_direct_routes("Berlin", "Lisbon")
    assert out.keys() >= ENVELOPE_KEYS
    assert out["status"] == "ok"
    assert out["result_count"] == 1
    route = out["results"][0]
    assert (route["origin"]["code"], route["destination"]["code"]) == ("SXF", "LIS")
    assert {a["iata"] for a in route["airlines"]} == {"TP", "U2"}
    assert "HISTORICAL".lower() in out["data_notice"].lower()
    assert out["snapshot"] == {"routes": "about June 2014", "airports": "about 2017"}
    assert sorted(out["resolved"]["origin"]) == ["SXF", "TXL"]
    assert out["resolved"]["destination"] == ["LIS"]
    assert any("closed in 2020" in w.lower() for w in out["warnings"])  # SXF note
    assert out["dataset_version"] == "openflights@2e38b7b"


def test_airline_names_come_from_the_airline_id(rd):
    airlines = rd.find_direct_routes("SXF", "LIS")["results"][0]["airlines"]
    assert {a["name"] for a in airlines} == {"TAP Portugal", "easyJet"}


def test_airline_filter_by_code_and_name(rd):
    assert (
        rd.find_direct_routes("SXF", "LIS", airline="TP")["results"][0]["airlines"][0]["iata"]
        == "TP"
    )
    only = rd.find_direct_routes("SXF", "LIS", airline="easyjet")["results"][0]["airlines"]
    assert [a["iata"] for a in only] == ["U2"]
    assert rd.find_direct_routes("SXF", "LIS", airline="Ryanair")["result_count"] == 0


def test_no_direct_route_is_ok_with_a_hint(rd):
    out = rd.find_direct_routes("TXL", "LIS")
    assert out["status"] == "ok" and out["result_count"] == 0
    assert any("suggest_alternative_routes" in w for w in out["warnings"])


def test_ambiguous_returns_candidates_for_both_inputs(rd):
    out = rd.find_direct_routes("Portland", "San Jose")
    assert out["status"] == "ambiguous"
    assert out["results"] == []
    inputs = {c["input"] for c in out["candidates"]}
    assert inputs == {"Portland", "San Jose"}
    assert all(
        {"city", "country", "airports", "route_count"} <= c.keys() for c in out["candidates"]
    )


def test_country_argument_resolves_ambiguity(rd):
    out = rd.find_direct_routes("San Jose", "Lisbon", origin_country="Costa Rica")
    assert out["status"] == "ok"
    assert out["resolved"]["origin"][0] == "SJO"


def test_not_found(rd):
    out = rd.find_direct_routes("Xyzzyville", "Lisbon")
    assert out["status"] == "not_found"
    assert out["results"] == []
    assert any("Xyzzyville" in w for w in out["warnings"])


def test_limit_truncates(rd):
    out = rd.find_direct_routes("London", "Paris", limit=1)
    assert out["result_count"] == 1 and out["truncated"] is True


def test_alias_munchen_to_lisboa(rd):
    out = rd.find_direct_routes("München", "Lisboa")
    assert out["resolved"] == {"origin": ["MUC"], "destination": ["LIS"]}


def test_find_airports_by_country_only(rd):
    out = rd.find_airports(country="Portugal")
    assert out["status"] == "ok"
    assert out["results"][0]["code"] == "LIS"
    assert {"LIS", "FAO", "OPO"} <= {a["code"] for a in out["results"]}


def test_find_airports_by_name_city_and_code(rd):
    assert rd.find_airports("Heathrow")["results"][0]["code"] == "LHR"
    assert rd.find_airports("Zürich")["results"][0]["code"] == "ZRH"
    assert rd.find_airports("EDDF")["results"][0]["code"] == "FRA"


def test_find_airports_query_and_country(rd):
    out = rd.find_airports("Portland", country="Australia")
    assert [a["code"] for a in out["results"]] == ["PTJ"]


def test_find_airports_not_found(rd):
    out = rd.find_airports("Xyzzyville")
    assert out["status"] == "not_found"


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"query": "  "},
        {"query": "x" * 101},
        {"query": "LIS", "limit": 0},
        {"query": "LIS", "limit": 51},
    ],
)
def test_find_airports_invalid_input(rd, kwargs):
    with pytest.raises(InvalidQuery):
        rd.find_airports(**kwargs)


def test_invalid_direct_route_input(rd):
    with pytest.raises(InvalidQuery):
        rd.find_direct_routes("", "Lisbon")


def test_alternatives_txl_to_lis(rd):
    out = rd.suggest_alternatives("TXL", "LIS", max_results=3)
    assert out["status"] == "ok"
    assert 1 <= out["result_count"] <= 3
    first = out["results"][0]
    assert first["via"]["code"] not in ("TXL", "LIS")
    assert "not verified" in first["note"].lower()
    assert first["first_leg_airlines"] and first["second_leg_airlines"]


def test_alternatives_warn_when_direct_exists(rd):
    out = rd.suggest_alternatives("SXF", "LIS")
    assert any("Direct routes exist in this dataset: SXF-LIS" in w for w in out["warnings"])


def test_alternatives_ambiguous_is_a_normal_result(rd):
    assert rd.suggest_alternatives("Portland", "Lisbon")["status"] == "ambiguous"


def test_dataset_info(rd):
    out = rd.dataset_info()
    info = out["results"][0]
    assert "ODbL" in info["license"]
    assert info["counts"]["routes_skipped"] == 571
    assert any("Berlin Brandenburg" in x for x in info["limitations"])


# --- list_destinations on a tiny hand-made network ---------------------------------------------
def _route(airline: int, src: int, dst: int, codeshare: bool = False, stops: int = 0) -> Route:
    return Route(airline, "XYZ"[airline - 1] * 2, src, dst, codeshare, stops)


@pytest.fixture(scope="module")
def net() -> RouteDiscovery:
    """Origin City has two airports (1, 2); 3 Chile, 4 Peru, 5 USA, 6 Chile (stops only)."""
    airports = [
        airport(1, "ORA", "Origin City", "Ruritania"),
        airport(2, "ORB", "Origin City", "Ruritania"),
        airport(3, "DCH", "Chilean Town", "Chile"),
        airport(4, "DPE", "Peruvian Town", "Peru"),
        airport(5, "DUS", "Texan Town", "United States"),
        airport(6, "DXX", "Stop Town", "Chile"),
        airport(7, "SA1", "Springfield", "United States"),
        airport(8, "SA2", "Springfield", "Canada"),
    ]
    routes = [
        _route(1, 1, 3), _route(2, 2, 3),  # one destination served from both origin airports
        _route(1, 1, 4, codeshare=True), _route(2, 1, 4),  # X is codeshare only, Y operates
        _route(3, 1, 5), _route(3, 1, 6, stops=1),  # a one-stop row is no direct destination
        _route(1, 1, 2), _route(1, 2, 1),  # between the two origin airports: not a destination
        _route(1, 7, 3), _route(1, 8, 3),  # two Springfields with equal traffic
    ]  # fmt: skip
    return RouteDiscovery(FakeRouteData(airports, routes), "fake")


def test_destinations_codeshare_split_dedupe_and_order(net):
    out = net.list_destinations("Origin City")
    assert out.keys() >= ENVELOPE_KEYS
    assert out["status"] == "ok"
    assert out["resolved"] == {"origin": ["ORA", "ORB"]}
    assert [d["code"] for d in out["results"]] == ["DCH", "DPE", "DUS"]  # most airlines, then code
    dch, dpe, dus = out["results"]
    assert dch == {
        "code": "DCH", "city": "Chilean Town", "country": "Chile", "from": ["ORA", "ORB"],
        "airlines": ["Unknown airline (XX)", "Unknown airline (YY)"], "codeshare_only": [],
    }  # fmt: skip
    assert (dpe["airlines"], dpe["codeshare_only"]) == (
        ["Unknown airline (YY)"], ["Unknown airline (XX)"]
    )  # fmt: skip
    assert dpe["from"] == ["ORA"] and dus["airlines"] == ["Unknown airline (ZZ)"]
    assert out["totals"] == {
        "destinations": 3,
        "country_count": 3,
        "countries": {"Chile": 1, "Peru": 1, "United States": 1},
    }
    assert not out["truncated"] and out["warnings"] == []


def test_destinations_limit_truncates_but_totals_stay_exact(net):
    out = net.list_destinations("Origin City", limit=1)
    assert out["truncated"] and out["result_count"] == 1
    assert out["totals"]["destinations"] == 3


@pytest.mark.parametrize("limit", [0, 301, -1])
def test_destinations_bad_limit(net, limit):
    with pytest.raises(InvalidQuery, match="between 1 and 300"):
        net.list_destinations("Origin City", limit=limit)
    with pytest.raises(InvalidQuery, match="origin must not be empty"):
        net.list_destinations(" ")


def test_destinations_country_alias_and_close_spelling(net):
    out = net.list_destinations("Origin City", countries=["USA", "Perú"])
    assert [d["code"] for d in out["results"]] == ["DPE", "DUS"]
    assert out["totals"]["countries"] == {"Peru": 1, "United States": 1}
    assert out["warnings"] == []


def test_destinations_unknown_country_is_named_and_the_rest_still_filters(net):
    out = net.list_destinations("Origin City", countries=["Chile", "Atlantis"])
    assert out["status"] == "ok"
    assert [d["code"] for d in out["results"]] == ["DCH"]
    assert out["warnings"] == ["Unknown country 'Atlantis'."]


def test_destinations_all_countries_unknown_is_not_found_never_unfiltered(net):
    out = net.list_destinations("Origin City", countries=["Atlantis", "Mordor"])
    assert out["status"] == "not_found" and out["results"] == [] and "totals" not in out
    assert "Unknown country 'Atlantis'." in out["warnings"]
    assert "Unknown country 'Mordor'." in out["warnings"]


def test_destinations_countries_without_a_destination_get_one_warning(net):
    out = net.list_destinations("Origin City", countries=["Chile", "Ruritania", "Canada"])
    assert [d["code"] for d in out["results"]] == ["DCH"]
    assert out["warnings"] == ["No direct destinations from Origin City in: Ruritania, Canada."]
    none = net.list_destinations("Origin City", countries=["Ruritania"])
    assert none["status"] == "ok" and none["results"] == []
    assert none["totals"] == {"destinations": 0, "country_count": 0, "countries": {}}
    assert none["warnings"] == ["No direct destinations from Origin City in: Ruritania."]


def test_destinations_airline_filter(net):
    out = net.list_destinations("Origin City", airline="YY")
    assert [d["code"] for d in out["results"]] == ["DCH", "DPE"]
    assert all(d["codeshare_only"] == [] for d in out["results"])  # X's rows are filtered out
    assert out["results"][0]["from"] == ["ORB"]
    nothing = net.list_destinations("Origin City", airline="Nobody")
    assert nothing["status"] == "ok" and nothing["results"] == []
    assert nothing["warnings"] == [
        "No direct destinations from Origin City with airline 'Nobody' in this dataset."
    ]


def test_destinations_ambiguous_and_unknown_origin(net):
    out = net.list_destinations("Springfield")
    assert out["status"] == "ambiguous" and len(out["candidates"]) == 2
    assert (
        "origin_country" in out["warnings"][-1] and "destination_country" not in out["warnings"][-1]
    )
    assert net.list_destinations("Springfield", origin_country="Canada")["status"] == "ok"
    assert net.list_destinations("Xyzzyx")["status"] == "not_found"


def test_destinations_empty_origin_result_is_ok_with_a_warning(net):
    out = net.list_destinations("DXX")  # only reached by a one-stop row, nothing leaves it
    assert out["status"] == "ok" and out["results"] == [] and out["totals"]["destinations"] == 0
    assert out["warnings"][-1] == "No direct destinations from DXX in this dataset."


def test_destinations_on_the_real_data(rd):
    out = rd.list_destinations("SXF")
    assert out["status"] == "ok" and out["results"]
    assert any("closed in 2020" in w.lower() for w in out["warnings"])  # airport note
    assert "SXF" not in {d["code"] for d in out["results"]}

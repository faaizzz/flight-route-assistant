import pytest
from route_fakes import fixture_discovery
from route_mcp.domain import InvalidQuery

ENVELOPE_KEYS = {
    "status", "results", "result_count", "truncated", "data_notice", "dataset_version",
    "snapshot", "warnings",
}  # fmt: skip


@pytest.fixture(scope="module")
def rd():
    return fixture_discovery()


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
    assert out["dataset_version"] == "openflights@test"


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
    assert any("direct route exists" in w for w in out["warnings"])


def test_alternatives_ambiguous_is_a_normal_result(rd):
    assert rd.suggest_alternatives("Portland", "Lisbon")["status"] == "ambiguous"


def test_dataset_info(rd):
    out = rd.dataset_info()
    info = out["results"][0]
    assert "ODbL" in info["license"]
    assert info["counts"]["routes_skipped"] == 6
    assert any("Berlin Brandenburg" in x for x in info["limitations"])

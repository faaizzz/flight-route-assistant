import pytest
from route_fakes import FakeRouteData, airport, openflights_data, routes_to
from route_mcp.domain import (
    Airport,
    InvalidQuery,
    PlaceIndex,
    find_one_stop,
    great_circle_km,
    normalise,
)


@pytest.fixture(scope="module")
def places() -> PlaceIndex:
    data = openflights_data()
    return PlaceIndex(data.airports(), data.route_count)


def codes(res) -> set[str]:
    return {a.code for a in res.airports}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("München", "munchen"),
        ("  ZÜRICH ", "zurich"),
        ("Düsseldorf", "dusseldorf"),
        ("Straße", "strasse"),
        ("København", "kobenhavn"),
        ("St. Louis", "saint louis"),
        ("Łódź", "lodz"),
        ("Berlin-Schönefeld", "berlin schonefeld"),
    ],
)
def test_normalise(raw, expected):
    assert normalise(raw) == expected


def test_berlin_expands_to_airports_with_routes(places):
    res = places.resolve("Berlin")
    assert res.status == "ok"
    assert codes(res) == {"SXF", "TXL"}  # THF has no routes
    assert any("THF" in w for w in res.warnings)


def test_iata_icao_and_name(places):
    assert codes(places.resolve("lis")) == {"LIS"}
    assert codes(places.resolve("EDDM")) == {"MUC"}
    assert codes(places.resolve("Heathrow")) == {"LHR"}
    assert places.resolve("Heathrow").matched_by == "name"


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("München", {"MUC"}),
        ("Lisboa", {"LIS"}),
        ("Köln", {"CGN"}),
        ("Düsseldorf", {"DUS"}),
        ("Nürnberg", {"NUE"}),
        ("Gothenburg", {"GOT", "GSE"}),  # Landvetter and Säve, one metro area
        ("Seville", {"SVQ"}),
        ("Hanover", {"HAJ"}),
        ("Milan", {"LIN", "MXP"}),
        ("NYC", {"JFK", "LGA", "EWR"}),
        ("Roma", {"FCO", "CIA"}),  # the data's own "Roma" is in Australia (RMA)
    ],
)
def test_aliases(places, alias, expected):
    res = places.resolve(alias)
    assert res.status == "ok"
    assert codes(res) == expected
    assert res.matched_by == "alias"


@pytest.mark.parametrize("city", ["Portland", "San Jose", "Santiago"])
def test_cities_in_several_places_are_ambiguous(places, city):
    res = places.resolve(city)
    assert res.status == "ambiguous"
    assert len(res.candidates) >= 2
    assert res.candidates[0].route_count >= res.candidates[1].route_count


def test_portland_candidates_split_oregon_and_maine(places):
    cands = {c.airports[0] for c in places.resolve("Portland").candidates}
    assert {"PDX", "PWM"} <= cands  # two different Portlands in the same country


def test_dominant_city_resolves_with_warning(places):
    res = places.resolve("London")  # UK has ~100x the traffic of London, Ontario
    assert res.status == "ok"
    assert codes(res) == {"LHR", "LGW", "LCY", "STN", "LTN"}
    assert any("YXU" in w for w in res.warnings)


def test_country_narrows_ambiguity(places):
    assert codes(places.resolve("Portland", country="USA")).issubset({"PDX", "PWM"})
    res = places.resolve("San Jose", country="Costa Rica")
    assert res.status == "ok"
    assert "SJO" in codes(res)


def test_dominance_rule_uses_ratio():
    big = airport(1, "AAA", "Springfield", "United States", 40, -90)
    small = airport(2, "BBB", "Springfield", "Canada", 50, -100)
    hubs = [airport(10 + i, f"H{i}X", f"Hub{i}", "Nowhere") for i in range(30)]
    even = FakeRouteData([big, small, *hubs], routes_to(1, [10] * 10) + routes_to(2, [11] * 10))
    assert (
        PlaceIndex(even.airports(), even.route_count).resolve("Springfield").status == "ambiguous"
    )
    lopsided = FakeRouteData([big, small, *hubs], routes_to(1, [10] * 40) + routes_to(2, [11] * 1))
    res = PlaceIndex(lopsided.airports(), lopsided.route_count).resolve("Springfield")
    assert res.status == "ok"
    assert codes(res) == {"AAA"}


def test_fuzzy_returns_candidates_and_never_picks(places):
    res = places.resolve("Lisabon")
    assert res.status == "ambiguous"
    assert res.matched_by == "fuzzy"
    assert res.candidates[0].airports == ("LIS",)
    assert places.resolve("Fankfurt").candidates[0].airports[0] == "FRA"


def test_not_found(places):
    assert places.resolve("Xyzzyville").status == "not_found"


def test_empty_query_is_invalid(places):
    with pytest.raises(InvalidQuery):
        places.resolve("   ")


def test_new_ist_has_no_routes_and_points_to_the_old_airport(places):
    res = places.resolve("IST")
    assert codes(res) == {"IST"}
    assert any("ISL" in w for w in res.warnings)


def test_search_by_country_only(places):
    hits, total, _ = places.search(None, "Portugal", 10)
    assert [a.code for a, _ in hits][0] == "LIS"
    assert {"FAO", "OPO"} <= {a.code for a, _ in hits}
    assert total >= 3
    assert places.search(None, "Atlantis", 10)[2] == ["Unknown country 'Atlantis'."]


def test_search_country_alias_and_limit(places):
    hits, total, _ = places.search(None, "UK", 2)
    assert len(hits) == 2 < total


def test_search_ranks_iata_before_city(places):
    hits, _, _ = places.search("LIS", None, 5)
    assert hits[0][0].code == "LIS" and hits[0][1] == "iata"


def test_great_circle_distance():
    sxf = Airport(1, "a", "Berlin", "Germany", "SXF", None, 52.38, 13.52)
    lis = Airport(2, "b", "Lisbon", "Portugal", "LIS", None, 38.77, -9.13)
    assert 2280 < great_circle_km(sxf, lis) < 2330


def test_one_stop_txl_to_lis():
    d = openflights_data()
    txl, lis = d.airport("TXL"), d.airport("LIS")
    assert d.routes_between(txl.id, lis.id) == ()  # no direct route
    found = find_one_stop(txl, lis, d.routes_from, d.airport_by_id, d.routes_between, limit=5)
    assert 1 <= len(found) <= 5
    for i in found:
        assert i.via.id not in (txl.id, lis.id)
        assert i.leg1 and i.leg2
        assert i.detour_ratio >= 1.0
    assert [round(i.detour_ratio, 1) for i in found] == sorted(
        round(i.detour_ratio, 1) for i in found
    )

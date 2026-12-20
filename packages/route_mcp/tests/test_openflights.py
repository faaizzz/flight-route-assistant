import hashlib
from pathlib import Path

import pytest
from route_fakes import DATA_DIR, openflights_data
from route_mcp.adapters.openflights import DataError, dataset_version, load


def test_istanbul_routes_join_by_airport_id_not_iata():
    d = openflights_data()
    old, new = d.airport("ISL"), d.airport("IST")  # Ataturk was filed as 'IST' in routes.dat
    assert old.id == 1701 and new.id != old.id
    assert d.route_count(old.id) > 700
    assert d.route_count(new.id) == 0
    assert d.stats()["route_endpoints_where_id_and_code_disagree"] == 727


def test_airport_without_iata_is_reachable_by_id_and_icao():
    d = openflights_data()
    inc = d.airport("ZLIC")  # Yinchuan
    assert inc is not None and inc.iata is None
    assert d.route_count(inc.id) > 100


def test_null_airline_id_keeps_the_raw_code():
    d = openflights_data()
    rows = [r for a in d.airports() for r in d.routes_from(a.id) if r.airline_id is None]
    assert len(rows) > 400 and "WT" in {r.airline_code for r in rows}


def test_stops_codeshare_and_self_loop():
    d = openflights_data()
    routes = [r for a in d.airports() for r in d.routes_from(a.id)]
    assert sum(r.stops == 1 for r in routes) == 11
    assert any(r.codeshare for r in routes) and any(not r.codeshare for r in routes)
    assert all(r.src != r.dst for r in routes)
    assert d.stats()["routes_self_loops"] == 1


def test_load_counts_match_the_data_analysis():
    s = openflights_data().stats()
    assert (s["airports"], s["airlines"], s["routes_in_file"]) == (7698, 6162, 67663)
    assert s["routes_skipped"] == 571
    assert s["routes"] == s["routes_in_file"] - s["routes_skipped"] - s["routes_self_loops"]


def test_routes_file_is_crlf_and_still_parses():
    raw = (DATA_DIR / "routes.dat").read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") == 67663
    assert openflights_data().stats()["routes_in_file"] == 67663


def test_committed_files_match_their_checksums():
    """Guards byte-exactness (git must not rewrite line endings): SHA256SUMS is the reference."""
    sums = dict(reversed(ln.split()) for ln in (DATA_DIR / "SHA256SUMS").read_text().splitlines())
    assert set(sums) == {"airports.dat", "airlines.dat", "routes.dat"}
    for name, digest in sums.items():
        assert hashlib.sha256((DATA_DIR / name).read_bytes()).hexdigest() == digest, name


def test_empty_city_and_case_variants_are_loaded_as_is():
    d = openflights_data()
    assert d.airport("DWD").city == ""
    assert {a.city for a in d.airports() if a.city.lower() == "bristol"} == {"BRISTOL", "Bristol"}


def test_airline_active_flag():
    d = openflights_data()
    tp = next(
        a for a in (d.airline(i) for i in range(1, 6000)) if a and a.iata == "TP" and a.active
    )
    assert tp.name == "TAP Portugal"


def write_dataset(tmp: Path, airports: list[str], airlines: list[str], routes: list[str]) -> Path:
    (tmp / "airports.dat").write_text("\n".join(airports) + "\n", encoding="utf-8")
    (tmp / "airlines.dat").write_text("\n".join(airlines) + "\n", encoding="utf-8")
    (tmp / "routes.dat").write_bytes(("\r\n".join(routes) + "\r\n").encode("utf-8"))
    return tmp


A1 = '1,"Alpha","Alpha City","Land","AAA","AAAA",10.0,10.0,0,0,"N","UTC","airport","OurAirports"'
A2 = '2,"Beta","","Land",\\N,"BBBB",20.0,20.0,0,\\N,\\N,\\N,"airport","OurAirports"'
L1 = '1,"One Air",\\N,"-","N/A","X","Land","n"'


def test_null_forms_and_airline_flag_n(tmp_path):
    d = load(write_dataset(tmp_path, [A1, A2], [L1], ["XX,1,AAA,1,BBB,2,,0,320"]))
    airline = d.airline(1)
    assert airline.iata is None and airline.icao is None and airline.active is False
    assert d.airport("BBBB").iata is None and d.airport("AAA").city == "Alpha City"
    assert len(d.routes_from(1)) == 1


def test_wrong_column_count_fails(tmp_path):
    with pytest.raises(DataError, match="expected 14 columns"):
        load(write_dataset(tmp_path, ['1,"Alpha"'], [L1], []))


def test_too_many_unresolved_routes_fail(tmp_path):
    rows = ["XX,1,AAA,1,ZZZ,\\N,,0,320"] * 5
    with pytest.raises(DataError, match="unresolvable"):
        load(write_dataset(tmp_path, [A1], [L1], rows))


def test_bad_coordinates_fail(tmp_path):
    bad = A1.replace("10.0,10.0", "95.0,10.0")
    with pytest.raises(DataError, match="coordinates"):
        load(write_dataset(tmp_path, [bad], [L1], []))


def test_duplicate_iata_fails(tmp_path):
    dup = A2.replace('\\N,"BBBB"', '"AAA","BBBB"')
    with pytest.raises(DataError, match="duplicate IATA"):
        load(write_dataset(tmp_path, [A1, dup], [L1], []))


def test_dataset_version_reads_commit_marker(tmp_path):
    assert dataset_version(tmp_path) == "openflights@unknown"
    (tmp_path / "COMMIT").write_text("2e38b7b630b1ad1341e36357ede6eb8b8247d544\n", encoding="utf-8")
    assert dataset_version(tmp_path) == "openflights@2e38b7b"

import json
from datetime import timedelta
from urllib.error import HTTPError

import pytest

from scripts.build_rnmca_preview import capture_drift
from scripts.refresh_rnmca_snapshot import complete, refresh, reserve
from scripts.rnmca_catalog import (
    FIELDS,
    adopt,
    network_stations,
    read_additions,
    reduce_station,
    with_additions,
)
from tests.test_build_rnmca_preview import network, reading, snapshot, station, time

UNKNOWN = [{"code": "S-9", "id": 9}]


def offered(*ids, **changes):
    catalog = network(*ids)
    locations = catalog["userConfiguration"]["networks"][0]["locations"]
    locations[-1].update(altitude=120, description="private note", **changes)
    return catalog


def test_adoption_keeps_only_the_listed_fields_of_a_requested_station():
    added, rejected = adopt(network(1), offered(1, 5, 9), UNKNOWN, 25001)
    assert rejected == []
    assert added == [
        {
            "id": 9,
            "code": "S-9",
            "name": "Station 9",
            "latitude": 45.0,
            "longitude": 25.0,
            "startDate": "2020-01-01T00:00:00Z",
            "endDate": None,
            "networkLabel": "",
        }
    ]
    assert tuple(added[0]) == FIELDS


@pytest.mark.parametrize(
    "changes",
    [
        {"latitude": 50.2},
        {"longitude": 12.0},
        {"latitude": float("nan")},
        {"latitude": "45.0"},
        {"code": "S-8"},
        {"code": "s 9"},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 121},
        {"startDate": "2020-01-01T00:00:00"},
        {"startDate": None},
        {"endDate": "soon"},
        {"id": "9"},
    ],
)
def test_adoption_rejects_a_station_the_map_must_not_show(changes):
    added, rejected = adopt(network(1), offered(1, 9, **changes), UNKNOWN, 25001)
    assert added == []
    assert len(rejected) == 1 and rejected[0].startswith("S-9 (9): ")
    assert len(rejected[0]) <= 120


def test_adoption_rejects_absent_and_colliding_stations():
    assert adopt(network(1), network(1, 5), UNKNOWN, 25001) == (
        [],
        ["S-9 (9): absent from the catalog"],
    )
    clash = network(1)
    clash["userConfiguration"]["networks"][0]["locations"][0]["code"] = "S-9"
    added, rejected = adopt(clash, offered(1, 9), UNKNOWN, 25001)
    assert added == [] and "already in use" in rejected[0]
    twice = [*UNKNOWN, {"code": "S-9", "id": 9}]
    added, rejected = adopt(network(1), offered(1, 9), twice, 25001)
    assert len(added) == 1 and "already in use" in rejected[0]


def test_additions_extend_the_catalog_without_touching_reviewed_stations():
    seed = network(1)
    moved = offered(1, 9)
    moved["userConfiguration"]["networks"][0]["locations"][0].update(
        latitude=47.9, name="Renamed"
    )
    added, _ = adopt(seed, moved, UNKNOWN, 25001)
    labelled = [{**added[0], "networkLabel": "Maramures"}]
    merged = with_additions(seed, labelled, 25001)
    data = snapshot(station(1, (9, [reading(5)])), station(9, (9, [reading(6)])))
    assert capture_drift(merged, data, time(9, 5), 25001) is None
    from scripts.build_rnmca_preview import build_preview

    rows = build_preview(merged, data, time(9, 5), 25001)["stations"]
    assert [(row["code"], row["name"], row["latitude"]) for row in rows] == [
        ("S-1", "Station 1", 45.0),
        ("S-9", "Station 9", 45.0),
    ]
    assert rows[1]["networkLabel"] == "Maramures"
    assert with_additions(network(1, 9), labelled, 25001) == network(1, 9)
    assert seed == network(1)


def test_stored_additions_are_validated_again_when_read(tmp_path):
    path = tmp_path / "catalog-additions.json"
    assert read_additions(path) == [] and read_additions(None) == []
    good = reduce_station(
        {
            **offered(9)["userConfiguration"]["networks"][0]["locations"][0],
            "networkLabel": "",
        }
    )
    path.write_text(json.dumps([{**good, "note": "extra"}]))
    assert read_additions(path) == [good]
    path.write_text(json.dumps([{**good, "longitude": 99}]))
    with pytest.raises(ValueError, match="invalid station record"):
        read_additions(path)


def later(hours):
    return time(9, 5) + timedelta(hours=hours)


def drifted_state(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    refresh(state, public, network(1), time(3, 5), seed=time(3, 5))
    capture = snapshot(station(1, (9, [reading(5)])), station(9, (9, [reading(6)])))
    result = refresh(
        state, public, network(1), time(9, 5), lambda: (capture, time(9, 6), "a")
    )
    assert result["drift"]["unexpected"] == UNKNOWN
    return state, public, tmp_path / "catalog-additions.json"


def test_unknown_station_spends_the_next_slot_on_the_catalog_and_then_appears(tmp_path):
    state, public, additions = drifted_state(tmp_path)
    assert reserve(state, time(9, 59), "early")["action"] == "skipped"
    reserved = reserve(state, later(6), "run-1")
    assert (reserved["action"], reserved["kind"]) == ("reserved", "catalog")
    result = complete(
        state,
        public,
        network(1),
        "run-1",
        pytest.fail,
        additions=additions,
        catalog_fetch=lambda: (offered(1, 9), later(6), "catalog"),
    )
    assert result["status"] == "succeeded"
    assert result["catalogRefresh"]["adopted"] == ["S-9"]
    assert result["lastSuccess"] == time(9, 6).isoformat()
    assert [row["code"] for row in read_additions(additions)] == ["S-9"]
    assert [s["code"] for s in json.loads(public.read_bytes())["stations"]] == ["S-1"]
    assert reserve(state, time(15, 59), "early")["action"] == "skipped"
    reserved = reserve(state, later(12), "run-2")
    assert (reserved["action"], reserved["kind"]) == ("reserved", "data")
    merged = with_additions(network(1), read_additions(additions), 25001)
    hour = later(12).replace(minute=0)
    capture = snapshot(
        station(1, (hour.hour, [reading(5)])), station(9, (hour.hour, [reading(6)]))
    )
    result = complete(
        state,
        public,
        merged,
        "run-2",
        lambda: (capture, later(12), "b"),
        additions=additions,
    )
    assert (result["status"], result["stations"]) == ("succeeded", 2)
    assert "drift" not in result
    assert [s["code"] for s in json.loads(public.read_bytes())["stations"]] == [
        "S-1",
        "S-9",
    ]
    reserve(state, later(18), "run-3")
    moment = later(18)
    wider = snapshot(*(station(sid, (moment.hour, [reading(5)])) for sid in (1, 9, 7)))
    complete(state, public, merged, "run-3", lambda: (wider, moment, "c"))
    assert reserve(state, later(24), "run-4")["kind"] == "data"
    complete(state, public, merged, "run-4", lambda: (wider, later(24), "d"))
    assert reserve(state, later(30), "run-5")["kind"] == "catalog"
    result = complete(
        state,
        public,
        merged,
        "run-5",
        pytest.fail,
        additions=additions,
        catalog_fetch=lambda: (offered(1, 9), later(30), "catalog"),
    )
    assert result["status"] == "failed"
    assert result["catalogRefresh"]["adoptedIds"] == ["9"]
    assert "adopted" not in result["catalogRefresh"]
    assert [row["code"] for row in read_additions(additions)] == ["S-9"]


def test_each_unknown_station_is_tried_twice_and_only_one_catalog_slot_a_day(tmp_path):
    state, public, additions = drifted_state(tmp_path)
    kinds = []

    def slot(hours, name, *extra):
        reserved = reserve(state, later(hours), name)
        assert reserved["action"] == "reserved"
        kinds.append(reserved["kind"])
        moment = later(hours)
        capture = snapshot(
            *(station(sid, (moment.hour, [reading(5)])) for sid in (1, 9, *extra))
        )
        return complete(
            state,
            public,
            network(1),
            name,
            lambda: (capture, moment, name),
            additions=additions,
            catalog_fetch=lambda: (network(1, 5), moment, name),
        )

    failed = slot(6, "catalog-1")
    assert (failed["status"], failed["reason"]) == ("failed", "ValueError")
    assert not additions.exists()
    assert slot(12, "data-1")["status"] == "succeeded"
    assert slot(18, "data-2", 7)["drift"]["unexpected"][0] == {"code": "S-7", "id": 7}
    assert slot(24, "data-3", 7)["status"] == "succeeded"
    assert slot(30, "catalog-2", 7)["catalogRefresh"]["tried"] == {"7": 1, "9": 2}
    assert slot(36, "data-4", 7)["status"] == "succeeded"
    assert slot(54, "catalog-3", 7)["catalogRefresh"]["tried"] == {"7": 2, "9": 2}
    quiet = ((60, "a", (7,)), (96, "b", (7,)), (130, "c", ()), (170, "d", (7,)))
    for hours, name, extra in quiet:
        assert slot(hours, name, *extra)["status"] == "succeeded"
    assert kinds == [
        "catalog",
        *["data"] * 3,
        "catalog",
        "data",
        "catalog",
        *["data"] * 4,
    ]


def test_adopted_station_that_is_not_active_yet_is_not_requested_again(tmp_path):
    state, public, additions = drifted_state(tmp_path)
    reserve(state, later(6), "run-1")
    future = offered(1, 9, startDate="2027-06-01T00:00:00Z")
    result = complete(
        state,
        public,
        network(1),
        "run-1",
        pytest.fail,
        additions=additions,
        catalog_fetch=lambda: (future, later(6), "catalog"),
    )
    assert result["catalogRefresh"]["adoptedIds"] == ["9"]
    merged = with_additions(network(1), read_additions(additions), 25001)
    for hours in (12, 40, 80):
        reserved = reserve(state, later(hours), f"run-{hours}")
        assert reserved["kind"] == "data"
        moment = later(hours)
        capture = snapshot(
            station(1, (moment.hour, [reading(5)])),
            station(9, (moment.hour, [reading(6)])),
        )
        result = complete(
            state,
            public,
            merged,
            f"run-{hours}",
            lambda capture=capture, moment=moment: (capture, moment, str(moment)),
            additions=additions,
        )
        assert result["drift"]["unexpected"] == UNKNOWN


@pytest.mark.parametrize(
    "code,status", [(403, "operator-paused"), (429, "failed"), (503, "failed")]
)
def test_catalog_request_errors_follow_the_same_pause_rules(tmp_path, code, status):
    state, public, additions = drifted_state(tmp_path)
    reserve(state, later(6), "run-1")

    def refused():
        raise HTTPError("https://calitateaer.ro:8443", code, "refused", {}, None)

    result = complete(
        state,
        public,
        network(1),
        "run-1",
        pytest.fail,
        additions=additions,
        catalog_fetch=refused,
    )
    assert (result["status"], result["reason"]) == (status, f"http-{code}")
    assert result.get("reduced") == (True if code == 429 else None)
    assert not additions.exists()


@pytest.mark.parametrize(
    "changes",
    [{"id": "9"}, {"id": True}, {"id": 9.0}, {"endDate": ""}, {"networkLabel": None}],
)
def test_station_record_types_are_checked_directly(changes):
    record = offered(9)["userConfiguration"]["networks"][0]["locations"][0]
    valid = {**record, "networkLabel": "Maramures"}
    assert reduce_station(valid)["id"] == 9
    with pytest.raises(ValueError, match="invalid station record"):
        reduce_station({**valid, **changes})


def test_catalog_with_null_station_lists_is_read_as_empty():
    document = network(1)
    root = document["userConfiguration"]["networks"][0]
    root.update(subNetworks=None)
    document["userConfiguration"]["networks"].append(
        {"id": 7, "locations": None, "subNetworks": None}
    )
    assert adopt(document, document, [], 25001) == ([], [])
    assert with_additions(document, [], 7) == document
    record = offered(9)["userConfiguration"]["networks"][0]["locations"][0]
    added = reduce_station({**record, "networkLabel": "Maramures"})
    merged = with_additions(document, [added], 7)
    assert [row["code"] for row in network_stations(merged, 7)] == ["S-9"]
    assert network_stations(merged, 25001) == network_stations(document, 25001)

import json
from datetime import datetime

import pytest

from scripts.build_rnmca_preview import build_preview, update_preview


def time(hour, minute=0):
    return datetime.fromisoformat(f"2026-12-09T{hour:02d}:{minute:02d}:00+00:00")


def network(*station_ids):
    return {
        "userConfiguration": {
            "networks": [
                {
                    "id": 25001,
                    "locations": [
                        {
                            "id": sid,
                            "code": f"S-{sid}",
                            "name": f"Station {sid}",
                            "startDate": "2020-01-01T00:00:00Z",
                            "latitude": 45.0,
                            "longitude": 25.0,
                        }
                        for sid in station_ids
                    ],
                }
            ]
        }
    }


def reading(value, instrument="A"):
    return {
        "parameter": "NO2",
        "measurementValueName": "Valori orare",
        "measurementUnit": "µg/m³",
        "usedValue": value,
        "measurementName": instrument,
        "valid": value is not None,
        "qaqcStatus": "Corect" if value is not None else "Incorect",
        "qaqcState": "Bruta",
    }


def station(sid, *hours):
    return {
        "locationId": sid,
        "locationCode": f"S-{sid}",
        "locationDataForTimestamps": [
            {"dateTime": time(hour).isoformat(), "measurementValuesData": values}
            for hour, values in hours
        ],
    }


def snapshot(*locations):
    return {"locationsData": list(locations)}


def test_retains_last_hour_outside_next_window_and_applies_provider_correction():
    catalog = network(1, 2)
    first = build_preview(
        catalog,
        snapshot(
            station(1, (3, [reading(12), reading(13, "B")])),
            station(2, (3, [reading(20)])),
        ),
        time(3, 5),
        25001,
    )
    next_data = snapshot(station(1, (4, [])), station(2, (4, [reading(21)])))
    second = build_preview(catalog, next_data, time(4, 5), 25001, first)
    retained, updated = second["stations"]
    assert retained["retained"] is True
    assert retained["providerHour"] == time(3).isoformat()
    assert retained["readingCapturedAt"] == time(3, 5).isoformat()
    assert [row["value"] for row in retained["readings"]] == [12, 13]
    assert updated["retained"] is False
    assert updated["providerHour"] == time(4).isoformat()
    correction = snapshot(
        station(1, (3, [reading(None), reading(None, "B")]), (4, [])),
        station(2, (4, [reading(21)])),
    )
    corrected = build_preview(catalog, correction, time(4, 10), 25001, second)[
        "stations"
    ][0]
    assert corrected["providerHour"] is None
    assert corrected["readings"] == []
    assert corrected["retained"] is False


def test_uses_current_version_of_same_hour_without_filling_missing_instrument():
    catalog = network(1)
    first = build_preview(
        catalog,
        snapshot(station(1, (3, [reading(12), reading(13, "B")]))),
        time(3, 5),
        25001,
    )
    corrected = build_preview(
        catalog,
        snapshot(station(1, (3, [reading(14), reading(None, "B")]))),
        time(3, 10),
        25001,
        first,
    )["stations"][0]
    assert [row["value"] for row in corrected["readings"]] == [14]
    assert corrected["readingCapturedAt"] == time(3, 10).isoformat()
    assert corrected["retained"] is False


def test_rejects_replayed_older_conflicting_and_partial_captures_without_overwriting(
    tmp_path,
):
    output = tmp_path / "preview.json"
    catalog = network(1, 2)
    data = snapshot(station(1, (3, [reading(12)])), station(2, (3, [reading(20)])))
    update_preview(output, catalog, data, time(3, 5), 25001, "current")
    original = output.read_bytes()
    replay = update_preview(output, catalog, data, time(3, 5), 25001, "current")
    assert replay == json.loads(original)
    with pytest.raises(ValueError, match="older than"):
        update_preview(output, catalog, data, time(3, 4), 25001, "old")
    with pytest.raises(ValueError, match="same timestamp"):
        update_preview(output, catalog, data, time(3, 5), 25001, "conflicting")
    with pytest.raises(ValueError, match="active station inventory"):
        update_preview(
            output, catalog, snapshot(station(1, (4, []))), time(4, 5), 25001, "partial"
        )
    assert output.read_bytes() == original


def test_inventory_mismatch_names_the_missing_and_unexpected_stations():
    data = snapshot(station(1, (3, [])), station(4, (3, [])), station(5, (3, [])))
    data["locationsData"][2].pop("locationCode")
    with pytest.raises(ValueError) as failure:
        build_preview(network(1, 2, 3), data, time(3, 5), 25001)
    assert str(failure.value) == (
        "RNMCA capture does not match the active station inventory: "
        "2 missing ['S-2', 'S-3'], 2 unexpected ['None (5)', 'S-4 (4)']."
    )
    many = network(*range(1, 31))
    with pytest.raises(
        ValueError, match=r"29 missing \[.*'S-28'\], 0 unexpected \[\]"
    ) as failure:
        build_preview(many, snapshot(station(1, (3, []))), time(3, 5), 25001)
    assert "'S-29'" not in str(failure.value)
    verbose = snapshot(station(1, (3, [])), station(9, (3, [])))
    verbose["locationsData"][1]["locationCode"] = "x" * 500
    with pytest.raises(ValueError, match="1 unexpected") as failure:
        build_preview(network(1), verbose, time(3, 5), 25001)
    assert len(str(failure.value)) < 200

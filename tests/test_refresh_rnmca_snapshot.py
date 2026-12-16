import json
from datetime import timedelta
from http.client import IncompleteRead
from urllib.error import HTTPError

import pytest

from scripts.check_rnmca_snapshot import assess
from scripts.refresh_rnmca_snapshot import complete, refresh, reserve
from tests.test_build_rnmca_preview import network, reading, snapshot, station, time


def test_budget_success_and_restart_pause(tmp_path):
    state, public = tmp_path / "private/state.json", tmp_path / "public/snapshot.json"
    catalog = network(1)
    calls = []

    def fetch():
        calls.append("success")
        return snapshot(station(1, (9, [reading(5)]))), time(9, 6), "first"

    def limited():
        calls.append("limited")
        raise HTTPError("https://calitateaer.ro:8443", 429, "limited", {}, None)

    refresh(state, public, catalog, time(3, 5), seed=time(3, 5))
    assert refresh(state, public, catalog, time(9, 4), fetch)["skipped"] == "budget"
    assert refresh(state, public, catalog, time(9, 5), fetch)["status"] == "succeeded"
    before = public.read_bytes()
    assert (
        refresh(state, public, catalog, time(15, 5), limited)["status"]
        == "operator-paused"
    )
    assert (
        refresh(state, public, catalog, time(23), fetch)["status"] == "operator-paused"
    )
    assert public.read_bytes() == before
    assert calls == ["success", "limited"]
    assert json.loads(state.read_bytes())["lastSuccess"] == time(9, 6).isoformat()


@pytest.mark.parametrize("bad_status", [401, 403, 429, 503])
def test_first_failure_consumes_attempt_and_never_touches_snapshot(
    tmp_path, bad_status
):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    public.write_bytes(b"protected existing snapshot")
    catalog = network(1)

    def fail():
        assert json.loads(state.read_bytes())["lastAttempt"] == time(9, 5).isoformat()
        raise HTTPError("https://calitateaer.ro:8443", bad_status, "failure", {}, None)

    refresh(state, public, catalog, time(3, 5), seed=time(3, 5))
    status = refresh(state, public, catalog, time(9, 5), fail)["status"]
    assert status == ("failed" if bad_status == 503 else "operator-paused")
    assert public.read_bytes() == b"protected existing snapshot"
    assert json.loads(state.read_bytes())["reason"] == f"http-{bad_status}"


def test_empty_provider_window_keeps_local_snapshot(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    catalog = network(1)
    refresh(state, public, catalog, time(3), seed=time(3))
    refresh(
        state,
        public,
        catalog,
        time(9),
        lambda: (snapshot(station(1, (9, [reading(5)]))), time(9), "first"),
    )
    before = public.read_bytes()
    later = time(9) + timedelta(hours=6)
    result = refresh(
        state,
        public,
        catalog,
        later,
        lambda: (snapshot(station(1, (9, [reading(None)]))), later, "missing"),
    )
    assert result["status"] == "failed"
    assert public.read_bytes() == before


def served_station(sid, hour):
    return {
        "id": sid,
        "code": f"S-{sid}",
        "name": f"Station {sid}",
        "latitude": 45.0,
        "longitude": 25.0,
        "networkLabel": "",
        "providerHour": hour and hour.isoformat(),
        "readings": [{"pollutant": "NO2", "unit": "µg/m³", "value": 5}] if hour else [],
        "retained": False,
    }


def test_monitor_distinguishes_capture_age_and_measurement_age():
    report = {
        "capturedAt": time(9).isoformat(),
        "stations": [served_station(1, time(8)), served_station(2, None)],
    }
    assert assess(report, time(18))["stationsWithData"] == 1
    with pytest.raises(ValueError, match="capture is stale"):
        assess(report, time(18, 1))
    assert assess(report, time(18, 1), fresh=False)["latestHour"] == time(8).isoformat()
    report["capturedAt"] = time(19).isoformat()
    assert assess(report, time(19))["capturedAt"] == time(19).isoformat()
    report["capturedAt"] = time(19, 1).isoformat()
    with pytest.raises(ValueError, match="no recent measurement"):
        assess(report, time(19, 1))


@pytest.mark.parametrize(
    "damage",
    [
        lambda report: report["stations"].append(served_station(1, None)),
        lambda report: report["stations"][0].pop("name"),
        lambda report: report["stations"][0].update(latitude=float("nan")),
        lambda report: report["stations"][0].update(providerHour=""),
        lambda report: report["stations"][0].update(readings=[]),
        lambda report: report["stations"][0].update(retained="no"),
        lambda report: report["stations"][0]["readings"][0].update(value=None),
        lambda report: report["stations"][1].update(readings=[{}]),
        lambda report: report.update(capturedAt="2026-12-09T09:00:00"),
        lambda report: report.update(stations={}),
    ],
)
def test_monitor_rejects_snapshots_the_map_cannot_render(damage):
    report = {
        "capturedAt": time(9).isoformat(),
        "stations": [served_station(1, time(8)), served_station(2, None)],
    }
    assess(report, time(9), fresh=False)
    damage(report)
    with pytest.raises((ValueError, KeyError, TypeError)):
        assess(report, time(9), fresh=False)


def test_reservation_refuses_an_unknown_collector_status(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"lastAttempt": time(3).isoformat(), "status": "odd"}))
    with pytest.raises(ValueError, match="Unknown RNMCA collector status"):
        reserve(state, time(12), "run-1")
    assert json.loads(state.read_text())["status"] == "odd"


def test_fetch_requests_gzip_and_limits_decompressed_body(monkeypatch):
    import gzip
    import io

    from scripts import refresh_rnmca_snapshot as worker

    class Response(io.BytesIO):
        def __init__(self, body):
            super().__init__(body)
            self.headers = {"Content-Encoding": "gzip"}

    class Opener:
        def open(self, request, timeout):
            assert request.full_url == worker.ENDPOINT
            assert request.get_header("Accept-encoding") == "gzip"
            return Response(gzip.compress(b'{"locationsData": []}'))

    monkeypatch.setenv("RNMCA_USERNAME", "test#username")
    monkeypatch.setenv("RNMCA_PASSWORD", "test-password")
    monkeypatch.setattr(worker, "build_opener", lambda _: Opener())
    assert worker.fetch_network()[0] == {"locationsData": []}
    monkeypatch.setattr(worker, "MAX_RESPONSE_BYTES", 64)
    opener = Opener()
    monkeypatch.setattr(
        opener, "open", lambda *_args, **_kwargs: Response(gzip.compress(b" " * 128))
    )
    monkeypatch.setattr(worker, "build_opener", lambda _: opener)
    with pytest.raises(ValueError, match="response is too large"):
        worker.fetch_network()


def test_reservation_precedes_the_request_and_binds_its_completion(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    catalog = network(1)
    calls = []

    def fetch():
        calls.append(json.loads(state.read_bytes())["status"])
        return snapshot(station(1, (9, [reading(5)]))), time(9, 6), "first"

    assert reserve(state, time(9, 5), "run-1") == {"action": "uninitialized"}
    refresh(state, public, catalog, time(3, 5), seed=time(3, 5))
    assert reserve(state, time(9, 4), "run-1")["action"] == "skipped"
    reserved = reserve(state, time(9, 5), "run-1")
    assert (reserved["action"], reserved["status"]) == ("reserved", "attempted")
    with pytest.raises(ValueError, match="No matching RNMCA reservation"):
        complete(state, public, catalog, "run-2", fetch)
    assert complete(state, public, catalog, "run-1", fetch)["status"] == "succeeded"
    with pytest.raises(ValueError, match="No matching RNMCA reservation"):
        complete(state, public, catalog, "run-1", fetch)
    assert calls == ["attempted"]
    assert reserve(state, time(15, 4), "run-3")["action"] == "skipped"


def test_unresolved_reservation_pauses_until_an_explicit_resume(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    catalog = network(1)
    refresh(state, public, catalog, time(3, 5), seed=time(3, 5))
    assert reserve(state, time(9, 5), "run-1")["action"] == "reserved"
    entered = reserve(state, time(15, 6), "run-2")
    assert (entered["action"], entered["reason"]) == (
        "pause-entered",
        "unresolved-reservation",
    )
    assert reserve(state, time(23), "run-3")["action"] == "paused"
    with pytest.raises(ValueError, match="No matching RNMCA reservation"):
        complete(state, public, catalog, "run-1", pytest.fail)
    assert refresh(state, public, catalog, time(23), resume=True)["status"] == "ready"
    assert "reservation" not in json.loads(state.read_bytes())
    assert reserve(state, time(23, 1), "run-4")["action"] == "reserved"


def test_incomplete_http_response_is_a_recorded_failure(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    public.write_bytes(b"protected existing snapshot")
    refresh(state, public, network(1), time(3, 5), seed=time(3, 5))
    reserve(state, time(9, 5), "run-1")

    def broken():
        raise IncompleteRead(b"partial")

    result = complete(state, public, network(1), "run-1", broken)
    assert (result["status"], result["reason"]) == ("failed", "IncompleteRead")
    assert public.read_bytes() == b"protected existing snapshot"
    assert reserve(state, time(15, 4), "run-2")["action"] == "skipped"


def test_state_records_inventory_drift_and_clears_it_after_a_clean_capture(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    catalog = network(1)
    refresh(state, public, catalog, time(3, 5), seed=time(3, 5))
    known = station(1, (9, [reading(5)]))
    result = refresh(
        state,
        public,
        catalog,
        time(9, 5),
        lambda: (snapshot(known, station(7, (9, [reading(6)]))), time(9, 6), "first"),
    )
    assert result["status"] == "succeeded"
    assert result["drift"] == {"missing": [], "unexpected": [{"code": "S-7", "id": 7}]}
    assert [s["code"] for s in json.loads(public.read_bytes())["stations"]] == ["S-1"]
    assert json.loads(state.read_bytes())["drift"] == result["drift"]
    result = refresh(
        state,
        public,
        catalog,
        time(15, 6),
        lambda: (snapshot(station(1, (15, [reading(5)]))), time(15, 7), "second"),
    )
    assert result["status"] == "succeeded"
    assert "drift" not in json.loads(state.read_bytes())

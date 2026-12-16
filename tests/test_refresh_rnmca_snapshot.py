import json
from datetime import timedelta
from http.client import IncompleteRead
from urllib.error import HTTPError

import pytest

from scripts.check_rnmca_snapshot import assess
from scripts.refresh_rnmca_snapshot import complete, refresh, reserve
from tests.test_build_rnmca_preview import network, reading, snapshot, station, time


def test_one_request_per_clock_hour_then_rate_limit_fallback_and_pause(tmp_path):
    state, public = tmp_path / "private/state.json", tmp_path / "public/snapshot.json"
    catalog = network(1)
    calls = []

    def fetch():
        calls.append("success")
        return snapshot(station(1, (3, [reading(5)]))), time(4, 1), "first"

    def limited():
        calls.append("limited")
        raise HTTPError("https://calitateaer.ro:8443", 429, "limited", {}, None)

    refresh(state, public, catalog, time(3, 5), seed=time(3, 5))
    early = refresh(state, public, catalog, time(3, 59), fetch)
    assert early["skipped"] == "budget"
    assert early["nextEarliest"] == time(4).isoformat()
    assert refresh(state, public, catalog, time(4), fetch)["status"] == "succeeded"
    assert refresh(state, public, catalog, time(4, 59), fetch)["skipped"] == "budget"
    before = public.read_bytes()
    first = refresh(state, public, catalog, time(5, 5), limited)
    assert (first["status"], first["reason"]) == ("failed", "http-429")
    assert (first["reduced"], first["notBefore"]) == (True, time(11, 5).isoformat())
    assert refresh(state, public, catalog, time(11, 4), limited)["skipped"] == "budget"
    second = refresh(state, public, catalog, time(11, 5), limited)
    assert second["status"] == "operator-paused"
    assert (
        refresh(state, public, catalog, time(23), fetch)["status"] == "operator-paused"
    )
    assert public.read_bytes() == before
    assert calls == ["success", "limited", "limited"]
    assert json.loads(state.read_bytes())["lastSuccess"] == time(4, 1).isoformat()
    resumed = refresh(state, public, catalog, time(23, 1), resume=True)
    assert resumed["status"] == "ready"
    assert "reduced" not in resumed and "notBefore" not in resumed


def test_half_hour_floor_and_reduced_rate_bound_the_next_request(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    catalog = network(1)

    def fetch():
        return snapshot(station(1, (3, [reading(5)]))), time(5, 1), "first"

    refresh(state, public, catalog, time(3, 45), seed=time(3, 45))
    assert reserve(state, time(4, 14), "a")["nextEarliest"] == time(4, 15).isoformat()
    assert reserve(state, time(4, 15), "a")["action"] == "reserved"
    complete(state, public, catalog, "a", fetch)
    assert reserve(state, time(4, 50), "b")["action"] == "skipped"
    assert reserve(state, time(5), "b")["action"] == "reserved"

    def later_limit():
        headers = {"Retry-After": str(9 * 3600)}
        raise HTTPError("https://calitateaer.ro:8443", 429, "limited", headers, None)

    limited = complete(state, public, catalog, "b", later_limit)
    assert limited["notBefore"] == time(14).isoformat()
    assert reserve(state, time(13, 59), "c")["action"] == "skipped"
    assert reserve(state, time(14), "c")["action"] == "reserved"
    assert complete(state, public, catalog, "c", fetch)["status"] == "succeeded"
    slow = reserve(state, time(19, 59), "d")
    assert (slow["action"], slow["reduced"]) == ("skipped", True)
    assert slow["nextEarliest"] == time(20).isoformat()
    resumed = refresh(state, public, catalog, time(15), resume=True)
    assert "reduced" not in resumed and "notBefore" not in resumed
    assert reserve(state, time(15), "e")["action"] == "reserved"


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
    result = refresh(state, public, catalog, time(9, 5), fail)
    paused = bad_status in (401, 403)
    assert result["status"] == ("operator-paused" if paused else "failed")
    assert result.get("reduced") == (True if bad_status == 429 else None)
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
    assert assess(report, time(13))["stationsWithData"] == 1
    with pytest.raises(ValueError, match="capture is stale"):
        assess(report, time(13, 1))
    assert assess(report, time(13, 1), fresh=False)["latestHour"] == time(8).isoformat()
    report["capturedAt"] = time(14).isoformat()
    assert assess(report, time(14))["capturedAt"] == time(14).isoformat()
    report["capturedAt"] = time(14, 1).isoformat()
    with pytest.raises(ValueError, match="no recent measurement"):
        assess(report, time(14, 1))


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
    assert reserve(state, time(3, 59), "run-1")["action"] == "skipped"
    reserved = reserve(state, time(9, 5), "run-1")
    assert (reserved["action"], reserved["status"]) == ("reserved", "attempted")
    with pytest.raises(ValueError, match="No matching RNMCA reservation"):
        complete(state, public, catalog, "run-2", fetch)
    assert complete(state, public, catalog, "run-1", fetch)["status"] == "succeeded"
    with pytest.raises(ValueError, match="No matching RNMCA reservation"):
        complete(state, public, catalog, "run-1", fetch)
    assert calls == ["attempted"]
    assert reserve(state, time(9, 59), "run-3")["action"] == "skipped"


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
    assert reserve(state, time(9, 59), "run-2")["action"] == "skipped"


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


@pytest.mark.parametrize(
    "header,hours",
    [
        (None, 6),
        ("", 6),
        ("120", 6),
        ("-5", 6),
        (str(10 * 3600), 10),
        (str(10**15), 6),
        ("soon", 6),
        ("Wed, 09 Dec 2026 23:05:00 GMT", 14),
        ("Wed, 09 Dec 2026 10:00:00 GMT", 6),
        ("Wed, 09 Dec 2026 23:05:00", 6),
        ("Fri, 01 Jan 2100 00:00:00 GMT", 168),
    ],
)
def test_rate_limit_hold_is_between_six_hours_and_seven_days(tmp_path, header, hours):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    refresh(state, public, network(1), time(3, 5), seed=time(3, 5))

    def limited():
        headers = {} if header is None else {"Retry-After": header}
        raise HTTPError("https://calitateaer.ro:8443", 429, "limited", headers, None)

    result = refresh(state, public, network(1), time(9, 5), limited)
    assert result["status"] == "failed"
    expected = time(9, 5) + timedelta(hours=hours)
    assert result["notBefore"] == expected.isoformat()


def test_resume_refuses_a_reservation_in_flight(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    refresh(state, public, network(1), time(3, 5), seed=time(3, 5))
    document = json.loads(state.read_bytes())
    document.update(reduced=True)
    state.write_text(json.dumps(document))
    assert reserve(state, time(9, 5), "run-1")["action"] == "reserved"
    with pytest.raises(ValueError, match="Only a paused or rate-limited worker"):
        refresh(state, public, network(1), time(9, 6), resume=True)
    assert json.loads(state.read_bytes())["reduced"] is True


def test_resume_after_a_first_rate_limit_restores_the_hourly_rate(tmp_path):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    refresh(state, public, network(1), time(3, 5), seed=time(3, 5))

    def limited():
        raise HTTPError("https://calitateaer.ro:8443", 429, "limited", {}, None)

    first = refresh(state, public, network(1), time(9, 5), limited)
    assert (first["status"], first["reduced"]) == ("failed", True)
    resumed = refresh(state, public, network(1), time(10), resume=True)
    assert (resumed["status"], resumed["reason"]) == ("ready", None)
    assert "reduced" not in resumed and "notBefore" not in resumed
    assert reserve(state, time(10), "next")["action"] == "reserved"


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_reservation_is_refused_without_a_request(tmp_path, blank):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    refresh(state, public, network(1), time(3, 5), seed=time(3, 5))
    with pytest.raises(ValueError, match="reservation identifier"):
        reserve(state, time(9, 5), blank)
    with pytest.raises(ValueError, match="reservation identifier"):
        complete(state, public, network(1), blank, pytest.fail)
    assert json.loads(state.read_bytes())["status"] == "ready"


@pytest.mark.parametrize(
    "status,reduced,allowed",
    [
        ("ready", False, False),
        ("succeeded", False, False),
        ("failed", False, False),
        ("attempted", False, False),
        ("attempted", True, False),
        ("operator-paused", False, True),
        ("operator-paused", True, True),
        ("ready", True, True),
        ("succeeded", True, True),
        ("failed", True, True),
    ],
)
def test_resume_is_allowed_only_from_a_pause_or_the_reduced_rate(
    tmp_path, status, reduced, allowed
):
    state, public = tmp_path / "state.json", tmp_path / "snapshot.json"
    document = {
        "lastAttempt": time(3, 5).isoformat(),
        "status": status,
        "reason": "http-429",
        "reservation": "run-1",
    }
    if reduced:
        document.update(reduced=True, notBefore=time(9, 5).isoformat())
    state.write_text(json.dumps(document))
    if not allowed:
        with pytest.raises(ValueError, match="Only a paused or rate-limited worker"):
            refresh(state, public, network(1), time(4), resume=True)
        assert json.loads(state.read_bytes()) == document
        return
    resumed = refresh(state, public, network(1), time(4), resume=True)
    assert resumed == {
        "lastAttempt": time(3, 5).isoformat(),
        "status": "ready",
        "reason": None,
    }
    assert json.loads(state.read_bytes()) == resumed
    assert reserve(state, time(4), "run-2")["action"] == "reserved"


def test_resume_without_a_state_fails_and_creates_none(tmp_path):
    state, public = tmp_path / "private/state.json", tmp_path / "snapshot.json"
    with pytest.raises(FileNotFoundError):
        refresh(state, public, network(1), time(4), resume=True)
    assert not state.exists() and not public.exists()

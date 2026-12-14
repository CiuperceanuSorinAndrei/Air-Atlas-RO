import json
from datetime import timedelta
from urllib.error import HTTPError

import pytest

from scripts.check_rnmca_snapshot import assess
from scripts.refresh_rnmca_snapshot import refresh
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


def test_monitor_distinguishes_capture_age_and_measurement_age():
    report = {
        "capturedAt": time(9).isoformat(),
        "stations": [{"id": 1, "providerHour": time(8).isoformat()}],
    }
    assert assess(report, time(16))["stationsWithData"] == 1
    with pytest.raises(ValueError, match="capture is stale"):
        assess(report, time(16, 1))
    report["capturedAt"] = time(16, 1).isoformat()
    with pytest.raises(ValueError, match="no recent measurement"):
        assess(report, time(16, 1))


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

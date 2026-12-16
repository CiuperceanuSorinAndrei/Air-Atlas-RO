import argparse
import base64
import fcntl
import gzip
import hashlib
import io
import json
import os
import sys
import tempfile
import zlib
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from scripts.build_rnmca_preview import capture_drift, load_capture, update_preview
from scripts.rnmca_catalog import adopt, read_additions, with_additions

NETWORK_ID = 25001
ENDPOINT = f"https://calitateaer.ro:8443/airquality/simplified/data/recent/network?networkId={NETWORK_ID}&intervalCode=3h"
CATALOG_ENDPOINT = (
    "https://calitateaer.ro:8443/airquality/simplified/config/all?lastReceivedVersion=0"
)
FLOOR = timedelta(minutes=30)
REDUCED_INTERVAL = timedelta(hours=6)
HOLD = timedelta(hours=6)
LONGEST_HOLD = timedelta(days=7)
CATALOG_RETRY = timedelta(hours=24)
STOP_CODES = {401, 403, 429}
MAX_RESPONSE_BYTES = 16_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download(url):
    username, password = (
        os.environ.get("RNMCA_USERNAME"),
        os.environ.get("RNMCA_PASSWORD"),
    )
    if not (username or "").strip() or not (password or "").strip():
        raise ValueError(
            "Set RNMCA_USERNAME and RNMCA_PASSWORD in the worker environment."
        )
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    request = Request(
        url,
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    with build_opener(NoRedirect()).open(request, timeout=60) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        encoding = response.headers.get("Content-Encoding", "identity").lower()
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("RNMCA transport response is too large.")
    if encoding == "gzip":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                raw = compressed.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise ValueError("Invalid RNMCA compressed response.") from error
    elif encoding != "identity":
        raise ValueError("Unsupported RNMCA response encoding.")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("RNMCA response is too large.")
    captured = datetime.now(UTC)
    return json.loads(raw), captured, hashlib.sha256(raw).hexdigest()


def fetch_network():
    return download(ENDPOINT)


def fetch_catalog():
    return download(CATALOG_ENDPOINT)


def write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            json.dump(state, file, allow_nan=False, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def record(state_path, state, work):
    try:
        work()
    except HTTPError as error:
        print(f"RNMCA attempt failed: {error}", file=sys.stderr)
        limited = error.code == 429 and not state.get("reduced")
        if limited:
            start = datetime.fromisoformat(state["lastAttempt"])
            state.update(
                reduced=True, notBefore=(start + hold(error, start)).isoformat()
            )
        state.update(
            status="failed"
            if limited or error.code not in STOP_CODES
            else "operator-paused",
            reason=f"http-{error.code}",
        )
    except (
        URLError,
        HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        print(f"RNMCA attempt failed: {error}", file=sys.stderr)
        state.update(status="failed", reason=type(error).__name__)
    write_state(state_path, state)
    return state


def hold(error, start):
    value = (error.headers or {}).get("Retry-After") or ""
    try:
        wait = timedelta(seconds=int(value))
    except (ValueError, OverflowError):
        try:
            wait = parsedate_to_datetime(value) - start
        except (TypeError, ValueError, IndexError, OverflowError):
            wait = HOLD
    return min(max(wait, HOLD), LONGEST_HOLD)


def earliest(state):
    last = datetime.fromisoformat(state["lastAttempt"])
    if state.get("reduced"):
        moment = last + REDUCED_INTERVAL
    else:
        hour = last.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        moment = max(last + FLOOR, hour + timedelta(hours=1))
    if state.get("notBefore"):
        moment = max(moment, datetime.fromisoformat(state["notBefore"]))
    return moment


def attempt(state_path, state, output, catalog, fetch):
    def capture():
        data, captured, digest = fetch()
        drift = capture_drift(catalog, data, captured, NETWORK_ID)
        preview = update_preview(
            output,
            catalog,
            data,
            captured,
            NETWORK_ID,
            digest,
            require_current=True,
        )
        state.update(
            status="succeeded",
            lastSuccess=preview["capturedAt"],
            stations=len(preview["stations"]),
            measuredStations=sum(
                bool(s["providerHour"]) and not s["retained"]
                for s in preview["stations"]
            ),
        )
        if drift:
            state["drift"] = drift
            print(f"RNMCA inventory drift: {json.dumps(drift)}", file=sys.stderr)
        else:
            state.pop("drift", None)

    return record(state_path, state, capture)


def attempt_catalog(state_path, state, additions, catalog, fetch):
    def extend():
        fetched = fetch()[0]
        wanted = state["drift"]["unexpected"]
        added, rejected = adopt(catalog, fetched, wanted, NETWORK_ID)
        if rejected:
            print(f"RNMCA catalog entries not adopted: {rejected}", file=sys.stderr)
        if not added:
            raise ValueError("The RNMCA catalog offers none of the unknown stations.")
        write_state(additions, [*read_additions(additions), *added])
        refreshed = state["catalogRefresh"]
        refreshed["adopted"] = [row["code"] for row in added]
        refreshed["adoptedIds"] = sorted(
            {*refreshed.get("adoptedIds", []), *(str(row["id"]) for row in added)}
        )
        state.update(status="succeeded")
        print(f"RNMCA catalog stations adopted: {refreshed['adopted']}")

    return record(state_path, state, extend)


def catalog_due(state, now):
    unexpected = (state.get("drift") or {}).get("unexpected")
    if not unexpected:
        return None
    earlier = state.get("catalogRefresh") or {}
    if earlier and now < datetime.fromisoformat(earlier["lastAttempt"]) + CATALOG_RETRY:
        return None
    tried = earlier.get("tried", {})
    settled = earlier.get("adoptedIds", [])
    pending = [
        str(row["id"])
        for row in unexpected
        if tried.get(str(row["id"]), 0) < 2 and str(row["id"]) not in settled
    ]
    if not pending:
        return None
    counted = {sid: tried.get(sid, 0) + 1 for sid in pending}
    kept = {key: value for key, value in earlier.items() if key != "adopted"}
    return {**kept, "tried": {**tried, **counted}}


def refresh(
    state_path, output, catalog, now, fetch=fetch_network, *, seed=None, resume=False
):
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if seed is not None:
            if state_path.exists() or seed.tzinfo is None or seed > now:
                raise ValueError(
                    "Initialize only a new state with a valid last attempt time."
                )
            state = {"lastAttempt": seed.isoformat(), "status": "ready"}
            write_state(state_path, state)
            return state
        state = json.loads(state_path.read_bytes())
        if resume:
            if state["status"] == "attempted" or (
                state["status"] != "operator-paused" and not state.get("reduced")
            ):
                raise ValueError("Only a paused or rate-limited worker can be resumed.")
            state.update(status="ready", reason=None)
            for key in ("reservation", "reduced", "notBefore"):
                state.pop(key, None)
            write_state(state_path, state)
            return state
        if state["status"] == "operator-paused":
            return state
        if now < earliest(state):
            return {
                **state,
                "skipped": "budget",
                "nextEarliest": earliest(state).isoformat(),
            }

        state.update(lastAttempt=now.isoformat(), status="attempted", reason=None)
        state.pop("reservation", None)
        write_state(state_path, state)
        return attempt(state_path, state, output, catalog, fetch)


def named(reservation):
    if not reservation.strip():
        raise ValueError("A reservation identifier is required.")


def reserve(state_path, now, reservation):
    named(reservation)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not state_path.exists():
            return {"action": "uninitialized"}
        state = json.loads(state_path.read_bytes())
        if state["status"] == "operator-paused":
            return {**state, "action": "paused"}
        if state["status"] == "attempted":
            state.update(status="operator-paused", reason="unresolved-reservation")
            write_state(state_path, state)
            return {**state, "action": "pause-entered"}
        if state["status"] not in {"ready", "succeeded", "failed"}:
            raise ValueError("Unknown RNMCA collector status.")
        if now < earliest(state):
            return {
                **state,
                "action": "skipped",
                "nextEarliest": earliest(state).isoformat(),
            }
        refresh_catalog = catalog_due(state, now)
        state.update(
            lastAttempt=now.isoformat(),
            status="attempted",
            reason=None,
            reservation=reservation,
            kind="catalog" if refresh_catalog else "data",
        )
        if refresh_catalog:
            state["catalogRefresh"] = {
                **refresh_catalog,
                "lastAttempt": now.isoformat(),
            }
        write_state(state_path, state)
        return {**state, "action": "reserved"}


def complete(
    state_path,
    output,
    catalog,
    reservation,
    fetch=fetch_network,
    *,
    additions=None,
    catalog_fetch=fetch_catalog,
):
    named(reservation)
    with state_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(state_path.read_bytes())
        if state["status"] != "attempted" or state.get("reservation") != reservation:
            raise ValueError("No matching RNMCA reservation for this run.")
        if state.get("kind") == "catalog":
            return attempt_catalog(state_path, state, additions, catalog, catalog_fetch)
        return attempt(state_path, state, output, catalog, fetch)


def main():
    parser = argparse.ArgumentParser(
        description="Refresh the national RNMCA snapshot with a fixed local budget."
    )
    parser.add_argument("--catalog-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--additions", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--initialize-last-attempt", type=datetime.fromisoformat)
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--reserve")
    mode.add_argument("--complete")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_bytes())
    catalog = with_additions(
        load_capture(args.catalog_dir, "catalog", manifest["catalog"]),
        read_additions(args.additions),
        NETWORK_ID,
    )
    if args.reserve is not None:
        print(json.dumps(reserve(args.state, datetime.now(UTC), args.reserve)))
        return 0
    if args.complete is not None:
        result = complete(
            args.state, args.output, catalog, args.complete, additions=args.additions
        )
    else:
        result = refresh(
            args.state,
            args.output,
            catalog,
            datetime.now(UTC),
            seed=args.initialize_last_attempt,
            resume=args.resume,
        )
    print(json.dumps(result, sort_keys=True))
    return 1 if result["status"] in {"failed", "operator-paused"} else 0


if __name__ == "__main__":
    raise SystemExit(main())

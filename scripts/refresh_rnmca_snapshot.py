import argparse
import base64
import fcntl
import gzip
import hashlib
import io
import json
import os
import tempfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from scripts.build_rnmca_preview import load_capture, update_preview

NETWORK_ID = 25001
ENDPOINT = f"https://calitateaer.ro:8443/airquality/simplified/data/recent/network?networkId={NETWORK_ID}&intervalCode=12h"
MIN_INTERVAL = timedelta(hours=6)
STOP_CODES = {401, 403, 429}
MAX_RESPONSE_BYTES = 16_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_network():
    username, password = (
        os.environ.get("RNMCA_USERNAME"),
        os.environ.get("RNMCA_PASSWORD"),
    )
    if not username or not password:
        raise ValueError(
            "Set RNMCA_USERNAME and RNMCA_PASSWORD in the worker environment."
        )
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    request = Request(
        ENDPOINT,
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
        last_attempt = datetime.fromisoformat(state["lastAttempt"])
        if resume:
            if state["status"] != "operator-paused":
                raise ValueError("Only a paused worker can be resumed.")
            state.update(status="ready", reason=None)
            write_state(state_path, state)
            return state
        if state["status"] == "operator-paused":
            return state
        if now < last_attempt + MIN_INTERVAL:
            return {
                **state,
                "skipped": "budget",
                "nextEarliest": (last_attempt + MIN_INTERVAL).isoformat(),
            }

        state.update(lastAttempt=now.isoformat(), status="attempted", reason=None)
        write_state(state_path, state)
        try:
            data, captured, digest = fetch()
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
        except HTTPError as error:
            state.update(
                status="operator-paused" if error.code in STOP_CODES else "failed",
                reason=f"http-{error.code}",
            )
        except (
            URLError,
            TimeoutError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ) as error:
            state.update(status="failed", reason=type(error).__name__)
        write_state(state_path, state)
        return state


def main():
    parser = argparse.ArgumentParser(
        description="Refresh the national RNMCA snapshot with a fixed local budget."
    )
    parser.add_argument("--catalog-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--initialize-last-attempt", type=datetime.fromisoformat)
    mode.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_bytes())
    catalog = load_capture(args.catalog_dir, "catalog", manifest["catalog"])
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

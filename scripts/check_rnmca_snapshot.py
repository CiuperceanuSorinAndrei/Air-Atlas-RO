import argparse
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from urllib.request import build_opener

from scripts.refresh_rnmca_snapshot import NoRedirect


def assess(snapshot, now):
    captured = datetime.fromisoformat(snapshot["capturedAt"])
    stations = snapshot["stations"]
    if not stations or len({station["id"] for station in stations}) != len(stations):
        raise ValueError("RNMCA snapshot has an empty or duplicate station inventory.")
    hours = [
        datetime.fromisoformat(s["providerHour"]) for s in stations if s["providerHour"]
    ]
    if not hours or any(hour > captured for hour in hours):
        raise ValueError(
            "RNMCA snapshot has no valid measurement hour or contains a future measurement."
        )
    if not timedelta(0) <= now - captured <= timedelta(hours=7):
        raise ValueError("RNMCA snapshot capture is stale or in the future.")
    latest = max(hours)
    if now - latest > timedelta(hours=8):
        raise ValueError("RNMCA snapshot contains no recent measurement.")
    return {
        "stations": len(stations),
        "stationsWithData": len(hours),
        "latestHour": latest.isoformat(),
        "capturedAt": captured.isoformat(),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Check the publicly served RNMCA snapshot."
    )
    parser.add_argument("url")
    args = parser.parse_args()
    url = urlsplit(args.url)
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
    ):
        parser.error("Use HTTPS for the public check (HTTP is allowed on loopback).")
    with build_opener(NoRedirect()).open(args.url, timeout=15) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("RNMCA snapshot is too large.")
    print(json.dumps(assess(json.loads(raw), datetime.now(UTC)), sort_keys=True))


if __name__ == "__main__":
    main()

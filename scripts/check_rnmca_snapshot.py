import argparse
import json
from datetime import UTC, datetime, timedelta
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener

from scripts.refresh_rnmca_snapshot import NoRedirect

MAX_CAPTURE_AGE = timedelta(hours=9)
MAX_MEASUREMENT_AGE = timedelta(hours=11)
MAX_BYTES = 2_000_000


def aware(value):
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("RNMCA snapshot contains a time without an offset.")
    return moment


def number(value, limit):
    return type(value) in (int, float) and isfinite(value) and abs(value) <= limit


def station_hour(station):
    if not (
        isinstance(station["code"], str)
        and station["code"]
        and isinstance(station["name"], str)
        and station["name"]
        and isinstance(station["networkLabel"], str)
        and number(station["latitude"], 90)
        and number(station["longitude"], 180)
        and type(station["retained"]) is bool
        and isinstance(station["readings"], list)
    ):
        raise ValueError("RNMCA snapshot contains an invalid station.")
    if station["providerHour"] is None:
        if station["readings"]:
            raise ValueError("RNMCA snapshot has readings without a provider hour.")
        return None
    if not station["readings"] or not all(
        isinstance(reading, dict)
        and isinstance(reading["pollutant"], str)
        and isinstance(reading["unit"], str)
        and number(reading["value"], float("inf"))
        for reading in station["readings"]
    ):
        raise ValueError("RNMCA snapshot contains an invalid reading.")
    return aware(station["providerHour"])


def assess(snapshot, now, fresh=True):
    if not isinstance(snapshot, dict) or not isinstance(snapshot["stations"], list):
        raise TypeError("RNMCA snapshot must be an object with a station list.")
    captured = aware(snapshot["capturedAt"])
    stations = snapshot["stations"]
    if not stations or len({station["id"] for station in stations}) != len(stations):
        raise ValueError("RNMCA snapshot has an empty or duplicate station inventory.")
    hours = [hour for hour in map(station_hour, stations) if hour]
    if not hours or any(hour > captured for hour in hours):
        raise ValueError(
            "RNMCA snapshot has no valid measurement hour or contains a future measurement."
        )
    latest = max(hours)
    if fresh:
        if not timedelta(0) <= now - captured <= MAX_CAPTURE_AGE:
            raise ValueError("RNMCA snapshot capture is stale or in the future.")
        if now - latest > MAX_MEASUREMENT_AGE:
            raise ValueError("RNMCA snapshot contains no recent measurement.")
    return {
        "stations": len(stations),
        "stationsWithData": len(hours),
        "latestHour": latest.isoformat(),
        "capturedAt": captured.isoformat(),
    }


def reject_constant(name):
    raise ValueError(f"RNMCA snapshot contains the non-finite number {name}.")


def main():
    parser = argparse.ArgumentParser(
        description="Check the publicly served RNMCA snapshot or a local copy."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("url", nargs="?")
    source.add_argument("--file", type=Path)
    parser.add_argument("--no-freshness", action="store_true")
    args = parser.parse_args()
    if args.file:
        with args.file.open("rb") as snapshot:
            raw = snapshot.read(MAX_BYTES + 1)
    else:
        url = urlsplit(args.url)
        if url.scheme != "https" and not (
            url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
        ):
            parser.error(
                "Use HTTPS for the public check (HTTP is allowed on loopback)."
            )
        with build_opener(NoRedirect()).open(args.url, timeout=15) as response:
            raw = response.read(MAX_BYTES + 1)
    try:
        if len(raw) > MAX_BYTES:
            raise ValueError("RNMCA snapshot is too large.")
        document = json.loads(raw, parse_constant=reject_constant)
        report = assess(document, datetime.now(UTC), fresh=not args.no_freshness)
    except (ValueError, KeyError, TypeError) as error:
        print(f"Invalid RNMCA snapshot: {error}")
        return 3
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

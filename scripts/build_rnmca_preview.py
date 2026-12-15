import argparse
import fcntl
import gzip
import hashlib
import json
import os
from datetime import datetime
from email.utils import parsedate_to_datetime
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

UNITS = {name: "µg/m³" for name in ("PM 2.5", "PM 10", "NO2", "O3", "SO2")}
UNITS["CO"] = "mg/m³"
OUTPUT = Path(".cache/rnmca-preview.json")


def load_capture(root, name, metadata):
    filename = Path(metadata.get("archive", f"{name}.json.gz")).name
    with gzip.open(root / filename, "rb") as capture:
        raw = capture.read()
    if (
        metadata["status"] != 200
        or hashlib.sha256(raw).hexdigest() != metadata["sha256"]
    ):
        raise ValueError(f"RNMCA {name} capture failed verification.")
    return json.loads(raw)


def stations(network):
    label = (network.get("description") or "").removeprefix(
        "Agentia pentru Protectia Mediului "
    )
    for station in network.get("locations", []):
        yield {**station, "networkLabel": label}
    for child in network.get("subNetworks", []):
        yield from stations(child)


def readings_at(hour):
    readings = []
    for row in hour["measurementValuesData"]:
        parameter = row["parameter"]
        if parameter not in UNITS or row["measurementValueName"] != "Valori orare":
            continue
        value = row.get("usedValue")
        quality = row.get("qaqcState")
        if (
            row["valid"] is not True
            or row.get("qaqcStatus") != "Corect"
            or quality not in ("Bruta", "Validata")
            or type(value) not in (int, float)
            or not isfinite(value)
        ):
            continue
        if row["measurementUnit"] != UNITS[parameter]:
            raise ValueError(f"Unexpected RNMCA unit for {parameter}.")
        readings.append(
            dict(
                pollutant=parameter.replace(" ", ""),
                instrument=row["measurementName"],
                value=value,
                unit=UNITS[parameter],
                validated=quality == "Validata",
            )
        )
    instruments = {(row["pollutant"], row["instrument"]) for row in readings}
    if len(instruments) != len(readings):
        raise ValueError(
            "RNMCA reports conflicting records for one instrument and hour."
        )
    return readings


def unique_by(rows, key):
    index = {row[key]: row for row in rows}
    if len(index) != len(rows):
        raise ValueError(f"RNMCA capture contains duplicate {key} entries.")
    return index


def provider_hours(rows, captured_at, station_id):
    hours = {}
    for row in rows:
        hour = datetime.fromisoformat(row["dateTime"])
        if (
            hour.tzinfo is None
            or hour.utcoffset().total_seconds()
            or hour.minute
            or hour.second
            or hour.microsecond
        ):
            raise ValueError(f"Invalid RNMCA provider hour for {station_id}.")
        if hour in hours:
            raise ValueError(f"Duplicate RNMCA provider hour for {station_id}.")
        hours[hour] = row
    return {hour: row for hour, row in hours.items() if hour <= captured_at}


def build_preview(catalog, data, captured_at, network_id, previous=None):
    previous_stations = {}
    if previous is not None:
        if captured_at < datetime.fromisoformat(previous["capturedAt"]):
            raise ValueError("RNMCA capture is older than the current preview.")
        previous_stations = unique_by(previous["stations"], "id")
    network = unique_by(catalog["userConfiguration"]["networks"], "id")[network_id]
    active = unique_by(
        [
            s
            for s in stations(network)
            if datetime.fromisoformat(s["startDate"]) <= captured_at
            and (
                not s.get("endDate")
                or datetime.fromisoformat(s["endDate"]) > captured_at
            )
        ],
        "id",
    )
    returned = unique_by(data["locationsData"], "locationId")
    if set(active) != set(returned):
        missing = sorted(active[sid]["code"] for sid in set(active) - set(returned))
        unexpected = sorted(
            f"{returned[sid].get('locationCode')} ({sid})"[:60]
            for sid in set(returned) - set(active)
        )
        raise ValueError(
            "RNMCA capture does not match the active station inventory: "
            f"{len(missing)} missing {missing[:20]}, "
            f"{len(unexpected)} unexpected {unexpected[:20]}."
        )
    output = []
    for station_id, station in active.items():
        location = returned[station_id]
        if location["locationCode"] != station["code"] or location.get("error"):
            raise ValueError(f"Unexpected RNMCA location response for {station_id}.")
        name = station["name"]
        latitude, longitude = station["latitude"], station["longitude"]
        if not (name and abs(latitude) <= 90 and abs(longitude) <= 180):
            raise ValueError(f"Invalid RNMCA metadata for {station_id}.")
        hours = provider_hours(
            location["locationDataForTimestamps"], captured_at, station_id
        )
        latest_hour = None
        readings = []
        for hour in sorted(hours, reverse=True):
            readings = readings_at(hours[hour])
            if readings:
                latest_hour = hour
                break

        reading_captured_at = captured_at.isoformat() if latest_hour else None
        retained = False
        prior = previous_stations.get(station_id)
        if (
            prior
            and prior["code"] == station["code"]
            and prior["providerHour"]
            and prior["readings"]
        ):
            prior_hour = datetime.fromisoformat(prior["providerHour"])
            if (latest_hour is None or prior_hour > latest_hour) and (
                not hours or prior_hour < min(hours)
            ):
                latest_hour = prior_hour
                readings = prior["readings"]
                reading_captured_at = (
                    prior.get("readingCapturedAt") or previous["capturedAt"]
                )
                retained = True
        output.append(
            dict(
                id=station_id,
                code=station["code"],
                name=name,
                latitude=latitude,
                longitude=longitude,
                networkLabel=station["networkLabel"],
                providerHour=latest_hour.isoformat() if latest_hour else None,
                readings=readings,
                readingCapturedAt=reading_captured_at,
                retained=retained,
            )
        )
    return dict(
        capturedAt=captured_at.isoformat(),
        stations=sorted(output, key=lambda row: row["code"]),
    )


def update_preview(
    output,
    catalog,
    data,
    captured_at,
    network_id,
    capture_sha256,
    *,
    require_current=False,
):
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = json.loads(output.read_bytes()) if output.exists() else None
        if (
            previous
            and previous.get("captureSha256")
            and datetime.fromisoformat(previous["capturedAt"]) == captured_at
            and previous["captureSha256"] != capture_sha256
        ):
            raise ValueError("Conflicting RNMCA captures have the same timestamp.")
        preview = build_preview(catalog, data, captured_at, network_id, previous)
        if require_current and not any(
            s["providerHour"] and not s["retained"] for s in preview["stations"]
        ):
            raise ValueError(
                "RNMCA returned no eligible measurements in the current window."
            )
        preview["captureSha256"] = capture_sha256
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            try:
                json.dump(
                    preview,
                    file,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                file.flush()
                if require_current:
                    os.fchmod(file.fileno(), 0o644)
                os.fsync(file.fileno())
                temporary.replace(output)
            finally:
                temporary.unlink(missing_ok=True)
    return preview


def main():
    parser = argparse.ArgumentParser(
        description="Update a local RNMCA map from verified captures."
    )
    parser.add_argument("capture_dir", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_bytes())
    network = manifest["network"]
    source = urlsplit(network["url"])
    query = parse_qs(source.query)
    if (
        source.scheme != "https"
        or source.netloc != "calitateaer.ro:8443"
        or source.path != "/airquality/simplified/data/recent/network"
        or len(query.get("intervalCode", [])) != 1
        or query["intervalCode"][0] not in {"3h", "12h", "24h", "3d", "7d"}
    ):
        raise ValueError("Expected an RNMCA recent network capture.")
    preview = update_preview(
        args.output,
        load_capture(args.capture_dir, "catalog", manifest["catalog"]),
        load_capture(args.capture_dir, "network", network),
        parsedate_to_datetime(network["date"]),
        int(query["networkId"][0]),
        network["sha256"],
    )
    retained = sum(station["retained"] for station in preview["stations"])
    print(
        f"{len(preview['stations'])} stations written to {args.output} ({retained} retained)."
    )


if __name__ == "__main__":
    main()

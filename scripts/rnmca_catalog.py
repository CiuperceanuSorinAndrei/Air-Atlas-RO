import json
import re
from datetime import datetime
from math import isfinite

from scripts.build_rnmca_preview import stations, unique_by

CODE = re.compile(r"[A-Z]{1,3}-\d{1,3}")
FIELDS = (
    "id",
    "code",
    "name",
    "latitude",
    "longitude",
    "startDate",
    "endDate",
    "networkLabel",
)


def aware(value):
    if datetime.fromisoformat(value).tzinfo is None:
        raise ValueError("time without an offset")


def reduce_station(station):
    reduced = {field: station.get(field) for field in FIELDS}
    text = (reduced["code"], reduced["name"], reduced["networkLabel"])
    position = (reduced["latitude"], reduced["longitude"])
    if not (
        type(reduced["id"]) is int
        and all(isinstance(value, str) for value in text)
        and CODE.fullmatch(reduced["code"])
        and reduced["name"].strip()
        and len(reduced["name"]) <= 120
        and len(reduced["networkLabel"]) <= 80
        and all(type(value) in (int, float) and isfinite(value) for value in position)
        and 43.5 <= reduced["latitude"] <= 48.5
        and 20.0 <= reduced["longitude"] <= 30.0
        and isinstance(reduced["startDate"], str)
        and (
            reduced["endDate"] is None
            or (isinstance(reduced["endDate"], str) and reduced["endDate"])
        )
    ):
        raise ValueError("invalid station record")
    aware(reduced["startDate"])
    if reduced["endDate"] is not None:
        aware(reduced["endDate"])
    return reduced


def read_additions(path):
    if path is None or not path.exists():
        return []
    return [reduce_station(row) for row in json.loads(path.read_bytes())]


def network_stations(catalog, network_id):
    network = unique_by(catalog["userConfiguration"]["networks"], "id")[network_id]
    return list(stations(network))


def with_additions(catalog, additions, network_id):
    known = {station["id"] for station in network_stations(catalog, network_id)}
    extra = [row for row in additions if row["id"] not in known]
    if not extra:
        return catalog
    networks = catalog["userConfiguration"]["networks"]
    network = unique_by(networks, "id")[network_id]
    merged = {**network, "locations": [*(network.get("locations") or []), *extra]}
    others = [other for other in networks if other["id"] != network_id]
    return {
        **catalog,
        "userConfiguration": {
            **catalog["userConfiguration"],
            "networks": [*others, merged],
        },
    }


def adopt(catalog, fetched, wanted, network_id):
    current = network_stations(catalog, network_id)
    ids = {station["id"] for station in current}
    codes = {station["code"] for station in current}
    offered = unique_by(network_stations(fetched, network_id), "id")
    added, rejected = [], []
    for row in wanted:
        station = offered.get(row["id"])
        try:
            if station is None:
                raise ValueError("absent from the catalog")
            reduced = reduce_station(station)
            if reduced["code"] != row["code"]:
                raise ValueError("code differs from the data response")
            if reduced["id"] in ids or reduced["code"] in codes:
                raise ValueError("identifier or code already in use")
        except ValueError as error:
            rejected.append(f"{row['code']} ({row['id']}): {error}"[:120])
            continue
        ids.add(reduced["id"])
        codes.add(reduced["code"])
        added.append(reduced)
    return added, rejected

"""Build the bundled offline emergency-responder facility dataset.

The dataset stores verified OpenStreetMap facilities (amenity=hospital,
amenity=police or amenity=fire_station) inside the responder service region
covered by the bundled offline Bengaluru map/road graph. It is a development
time snapshot stored as local JSON and seeded into SQLite at runtime; the
portal never calls Overpass or any external service while operating.

Usage:
    python scripts/build_emergency_facilities.py [--input overpass.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
OUTPUT_PATH = BACKEND_DIR / "data" / "emergency_facilities.json"

# Respondent service region / bundled map extent (see responder-portal/config/map.ts).
SOUTH, WEST, NORTH, EAST = 12.64, 77.44, 13.18, 77.89
OVERPASS_ENDPOINT = "https://overpass-api.de/api/interpreter"
CATEGORY_BY_AMENITY = {
    "hospital": "hospital",
    "police": "police_station",
    "fire_station": "fire_station",
}
CATEGORY_ORDER = ("hospital", "police_station", "fire_station")
QUERY = f"""[out:json][timeout:120];
(
  nwr["amenity"="hospital"]({SOUTH},{WEST},{NORTH},{EAST});
  nwr["amenity"="police"]({SOUTH},{WEST},{NORTH},{EAST});
  nwr["amenity"="fire_station"]({SOUTH},{WEST},{NORTH},{EAST});
);
out center tags;"""


def _clean(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _address(tags: dict) -> str:
    full = _clean(tags.get("addr:full"))
    if full:
        return full
    parts: list[str] = []
    street = " ".join(
        part
        for part in (
            _clean(tags.get("addr:housenumber")),
            _clean(tags.get("addr:street")),
        )
        if part
    )
    if street:
        parts.append(street)
    for key in (
        "addr:housename",
        "addr:suburb",
        "addr:neighbourhood",
        "addr:block",
        "addr:city",
        "addr:district",
        "addr:state",
        "addr:postcode",
    ):
        value = _clean(tags.get(key))
        if value and value not in parts:
            parts.append(value)
    return ", ".join(parts)


def _latitude(element: dict) -> float | None:
    raw = element.get("lat")
    if raw is None:
        raw = (element.get("center") or {}).get("lat")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if -90 <= value <= 90 else None


def _longitude(element: dict) -> float | None:
    raw = element.get("lon")
    if raw is None:
        raw = (element.get("center") or {}).get("lon")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if -180 <= value <= 180 else None


def transform(payload: dict) -> dict:
    elements = payload.get("elements")
    if not isinstance(elements, list):
        raise ValueError("Overpass response has no elements list")

    facilities: list[dict] = []
    seen_refs: set[str] = set()
    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags")
        if not isinstance(tags, dict):
            continue
        category = CATEGORY_BY_AMENITY.get(tags.get("amenity"))
        name = _clean(tags.get("name"))
        if not category or not name:
            continue
        lat = _latitude(element)
        lon = _longitude(element)
        if lat is None or lon is None:
            continue
        if not (SOUTH <= lat <= NORTH and WEST <= lon <= EAST):
            continue
        element_type = element.get("type")
        element_id = element.get("id")
        if element_type not in {"node", "way", "relation"} or not isinstance(element_id, int):
            continue
        source_ref = f"osm/{element_type}/{element_id}"
        if source_ref in seen_refs:
            continue
        seen_refs.add(source_ref)
        phone = (
            _clean(tags.get("phone"))
            or _clean(tags.get("contact:phone"))
            or _clean(tags.get("phone_1"))
        )
        website = _clean(tags.get("website")) or _clean(tags.get("contact:website"))
        email = _clean(tags.get("email")) or _clean(tags.get("contact:email"))
        facilities.append(
            {
                "source_ref": source_ref,
                "name": name,
                "category": category,
                "lat": round(lat, 7),
                "lon": round(lon, 7),
                "address": _address(tags),
                "phone": phone,
                "website": website,
                "email": email,
            }
        )

    order = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    facilities.sort(
        key=lambda item: (
            order[item["category"]],
            item["name"].casefold(),
            item["source_ref"],
        )
    )
    counts = Counter(item["category"] for item in facilities)
    osm3s = payload.get("osm3s") if isinstance(payload.get("osm3s"), dict) else {}
    snapshot = _clean(osm3s.get("timestamp_osm_base")) or datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return {
        "format": "net0-emergency-facilities-v1",
        "source": "OpenStreetMap via Overpass API",
        "source_url": OVERPASS_ENDPOINT,
        "source_query": "nwr[amenity=hospital|police|fire_station] in bbox",
        "license": "Open Database License (ODbL) 1.0 - OpenStreetMap contributors",
        "snapshot_timestamp_utc": snapshot,
        "bbox": {"south": SOUTH, "west": WEST, "north": NORTH, "east": EAST},
        "counts": {category: int(counts.get(category, 0)) for category in CATEGORY_ORDER},
        "facilities": facilities,
    }


def fetch_overpass() -> dict:
    body = urllib.parse.urlencode({"data": QUERY}).encode("utf-8")
    request = urllib.request.Request(
        OVERPASS_ENDPOINT,
        data=body,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "net0-clamor-mesh-dev/1.0 (offline facility dataset builder)",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=150) as response:
        if response.status != 200:
            raise RuntimeError(f"Overpass returned HTTP {response.status}")
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Existing Overpass JSON response")
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    args = parser.parse_args()

    payload = json.loads(args.input.read_text(encoding="utf-8")) if args.input else fetch_overpass()
    dataset = transform(payload)
    if not dataset["facilities"]:
        print("No named facilities found; refusing to write an empty dataset.", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(dataset, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(
        f"Wrote {len(dataset['facilities'])} facilities to {args.output} "
        f"({args.output.stat().st_size} bytes); counts={dataset['counts']}; "
        f"snapshot={dataset['snapshot_timestamp_utc']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

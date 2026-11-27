"""Download the NEA hawker centre datasets, or one day of NEA weather readings, into data/raw/.

    python etl/fetch_data.py                # NEA centre datasets (GeoJSON + closure CSV)
    python etl/fetch_data.py --weather 2026-09-21
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

# The downloads are committed under data/raw, so a build never needs the network: etl/load.py reads only
# these files. Run this script again only to refresh the snapshot.
RAW = Path(__file__).resolve().parent.parent / "data" / "raw"
# data.gov.sg dataset id -> file name in data/raw/
DATASETS = {
    "d_4a086da0a5553be1d89383cd90d07ecd": "nea_hawker_centres.geojson",          # Hawker Centres (GEOJSON)
    "d_bda4baa634dd1cc7a6c7cad5f19e2d68": "nea_hawker_centre_closures.csv",      # Dates of Hawker Centres Closure
}
WEATHER_KINDS = ("rainfall", "air-temperature", "relative-humidity")


def fetch_datasets() -> None:
    """Download each dataset in DATASETS into data/raw/."""
    for dataset_id, filename in DATASETS.items():
        # poll-download returns a short-lived link to the file
        poll = requests.get(f"https://api-open.data.gov.sg/v1/public/api/datasets/{dataset_id}/poll-download", timeout=60).json()
        body = requests.get(poll["data"]["url"], timeout=120).content
        (RAW / filename).write_bytes(body)
        print(f"{filename}: {len(body):,} bytes")


def fetch_weather(date: str) -> None:
    """All rainfall, temperature and humidity readings for one day -> weather_<date>.json."""
    out: dict = {}
    for kind in WEATHER_KINDS:
        stations: dict = {}
        readings: list = []
        params = {"date": date}
        while True:  # follow paginationToken until the last page
            r = requests.get(f"https://api-open.data.gov.sg/v2/real-time/api/{kind}", params=params, timeout=60).json()
            data = r.get("data")
            if not data and "Rate limit" in str(r.get("errorMsg", "")):
                time.sleep(11)  # anonymous rate limit; the page token is still valid
                continue
            if not data:
                print(f"{kind}: stopped early: {r.get('errorMsg') or r}", file=sys.stderr)
                break
            for s in data.get("stations", []):
                stations[s["id"]] = s
            for block in data.get("readings", []):
                for v in block["data"]:
                    readings.append({"ts": block["timestamp"], "station": v["stationId"], "value": v["value"]})
            token = data.get("paginationToken")
            if not token:
                break
            params = {"date": date, "paginationToken": token}
        # stations are kept once per id (not per reading); etl/load.py joins them back onto each reading
        out[kind] = {"unit": data.get("readingUnit") if data else None, "stations": stations, "readings": readings}
        print(f"{kind}: {len(stations)} stations, {len(readings):,} readings")
    (RAW / f"weather_{date}.json").write_text(json.dumps(out), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--weather", metavar="YYYY-MM-DD", help="also fetch that day's weather readings")
    args = ap.parse_args()
    RAW.mkdir(parents=True, exist_ok=True)
    if args.weather:
        fetch_weather(args.weather)
    else:
        fetch_datasets()

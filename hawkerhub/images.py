"""Stall and centre photos: Google Maps photos of each centre, else all of its NEA photos.

    python -m hawkerhub.images fetch    # Google Maps photos per centre -> data/raw/centre_photos.json (needs GOOGLE_MAPS_API_KEY)
    python -m hawkerhub.images apply    # centre_photos.json -> stall_profiles.photos and centre_geo.photos (MongoDB)
"""

from __future__ import annotations

import json
import os
import sys
import time

from pymongo import UpdateOne

from hawkerhub.db import ROOT, mongo_db, sql_conn

CENTRE_PHOTOS_JSON = ROOT / "data" / "raw" / "centre_photos.json"
PLACES = "https://places.googleapis.com/v1"


# Photos are display data, not facts the app reasons about, so they live in
# MongoDB (stall_profiles.photos and centre_geo.photos) rather than in SQL.
# fetch is a one-off step that needs an API key; its output is saved to a
# JSON file so apply can run offline and reproducibly from the repo.
def fetch(max_photos: int = 4) -> dict:
    """Google Maps photos of every hawker centre via the Places API (New); saved to CENTRE_PHOTOS_JSON."""
    import requests

    key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not key:
        sys.exit("GOOGLE_MAPS_API_KEY is not set: add it to .env (Google Cloud -> APIs -> Places API (New))")
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT centre_id, name, postal_code, latitude, longitude FROM hawker_centre ORDER BY centre_id")
        centres = cur.fetchall()
    out: dict[str, dict] = {}
    for c in centres:
        # find the place by name and postal code, near the centre; ask only for the fields we use
        r = requests.post(
            f"{PLACES}/places:searchText",
            headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": "places.id,places.displayName,places.photos,places.googleMapsUri"},
            json={"textQuery": f"{c['name']} Singapore {c['postal_code'] or ''}".strip(),
                  "locationBias": {"circle": {"center": {"latitude": float(c["latitude"]), "longitude": float(c["longitude"])},
                                              "radius": 500.0}}},
            timeout=30,
        )
        places = r.json().get("places") or []
        if not places:
            print(f"no place: {c['name']} ({r.status_code})", file=sys.stderr)
            continue
        place = places[0]
        photos = []
        for ph in (place.get("photos") or [])[:max_photos]:
            # skipHttpRedirect returns the final image URL (without our key) instead of redirecting
            m = requests.get(f"{PLACES}/{ph['name']}/media",
                             params={"maxWidthPx": 800, "skipHttpRedirect": "true", "key": key}, timeout=30).json()
            uri = m.get("photoUri")
            if not uri:
                continue
            author = (ph.get("authorAttributions") or [{}])[0].get("displayName", "a Google Maps contributor")
            photos.append({"url": uri, "thumb": uri, "caption": place["displayName"]["text"],
                           "source": place.get("googleMapsUri"), "credit": f"Google Maps, {author}", "kind": "place"})
        out[str(c["centre_id"])] = {"place_id": place["id"], "name": place["displayName"]["text"],
                                    "maps_url": place.get("googleMapsUri"), "photos": photos}
        time.sleep(0.1)  # stay inside Google's rate limits
    CENTRE_PHOTOS_JSON.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(out)}/{len(centres)} centres found on Google Maps, "
          f"{sum(len(v['photos']) for v in out.values())} photos -> {CENTRE_PHOTOS_JSON}")
    return out


NEA_SOURCE = "https://data.gov.sg/datasets/d_bda4baa634dd1cc7a6c7cad5f19e2d68/view"


def nea_photos(name: str, *urls: str | None) -> list[dict]:
    """The centre's NEA photos (closure list and GeoJSON often differ), https, without duplicates."""
    seen, out = set(), []
    for url in urls:
        url = (url or "").strip().replace("http://", "https://", 1)
        if url and url not in seen:
            seen.add(url)
            out.append({"url": url, "thumb": url, "caption": name, "source": NEA_SOURCE,
                        "credit": "NEA, data.gov.sg", "kind": "centre"})
    return out


# Every stall in a centre shows that centre's photos: there are no per-stall
# photos in the source data. The updates are sent as one unordered
# bulk_write, so a single round trip covers every stall profile.
def apply(db=None) -> int:
    """Set photos on every stall profile and centre; returns how many stall profiles changed."""
    db = mongo_db() if db is None else db
    google = json.loads(CENTRE_PHOTOS_JSON.read_text(encoding="utf-8")) if CENTRE_PHOTOS_JSON.exists() else {}
    geo = {d["centre_id"]: (d.get("properties") or {}).get("PHOTOURL")
           for d in db["centre_geo"].find({}, {"centre_id": 1, "properties.PHOTOURL": 1})}
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT centre_id, name, photo_url FROM hawker_centre")
        centres = cur.fetchall()
        cur.execute("SELECT stall_id, centre_id FROM stall ORDER BY stall_id")
        stalls = cur.fetchall()
    # per centre: Google Maps photos if fetched, else every NEA photo of it
    photos = {c["centre_id"]: google.get(str(c["centre_id"]), {}).get("photos")
              or nea_photos(c["name"], c["photo_url"], geo.get(c["centre_id"])) for c in centres}
    ops = [UpdateOne({"_id": st["stall_id"]}, {"$set": {"photos": photos[st["centre_id"]]}}) for st in stalls]
    n = db["stall_profiles"].bulk_write(ops, ordered=False).modified_count if ops else 0
    db["centre_geo"].bulk_write(
        [UpdateOne({"centre_id": cid}, {"$set": {"photos": ph, **({"maps_url": google[str(cid)]["maps_url"]}
                                                                 if str(cid) in google else {})}})
         for cid, ph in photos.items()], ordered=False)
    print(f"centres pictured: {sum(1 for ph in photos.values() if ph)} of {len(photos)}, "
          f"{sum(len(ph) for ph in photos.values())} photos in total", file=sys.stderr)
    return n


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "apply"
    if cmd == "fetch":
        fetch()
    elif cmd == "apply":
        print(f"{apply()} stall profiles updated")
    else:
        print(__doc__)

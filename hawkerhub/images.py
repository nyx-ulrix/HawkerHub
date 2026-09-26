"""Representative images for stalls and centres, from Google Maps.

Where this file sits: an offline data-loading step, run by hand, not part of a web request.
It writes photo lists into MongoDB; the API (app/routes.py) later reads them from
stall_profiles.photos and centre_geo.photos and sends them to the React app.

Stalls are generated, so they have no photos of their own. A stall is pictured by the Google Maps
photos of its hawker centre (Places API (New), real photos of the place) or, when there are none, by
the NEA photo of that centre (`hawker_centre.photo_url`, data.gov.sg).

    python -m hawkerhub.images fetch    # Google Maps photos per centre -> data/raw/centre_photos.json (needs GOOGLE_MAPS_API_KEY)
    python -m hawkerhub.images apply    # centre_photos.json -> stall_profiles.photos and centre_geo.photos (MongoDB)

The photos live in the MongoDB documents (`photos[]`, an operator-editable field that
`profiles.rebuild()` preserves), not in the relational schema: presentation data with a variable
shape is what the document store is for.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from pymongo import UpdateOne

from hawkerhub.db import mongo_db, sql_conn

ROOT = Path(__file__).resolve().parent.parent
CENTRE_PHOTOS_JSON = ROOT / "data" / "raw" / "centre_photos.json"
PLACES = "https://places.googleapis.com/v1"


def fetch(max_photos: int = 4) -> dict:
    """Google Maps photos of every hawker centre through the Places API (New).

    One Text Search plus up to `max_photos` photo lookups per centre: 123 centres is a few hundred
    calls, inside Google's monthly free Maps credit. The stored URLs are the googleusercontent links
    Places returns, so no API key ends up in the page. Per-stall lookups are deliberately not done:
    6,700 searches would cost real money and generated stall names would mostly not match a place.
    """
    import requests

    key = os.environ.get("GOOGLE_MAPS_API_KEY")
    if not key:
        sys.exit("GOOGLE_MAPS_API_KEY is not set: add it to .env (Google Cloud -> APIs -> Places API (New))")
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT centre_id, name, postal_code, latitude, longitude FROM hawker_centre ORDER BY centre_id")
        centres = cur.fetchall()
    out: dict[str, dict] = {}
    for c in centres:
        # Text Search: find the place by name and postal code, preferring results within 500 m of
        # the centre's coordinates. The field mask asks Google for only the fields we use.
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
            # skipHttpRedirect: return the final image URL as JSON instead of redirecting to it,
            # so we can store that URL (it does not contain our API key).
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
        time.sleep(0.1)  # a short pause between centres to stay well inside Google's rate limits
    CENTRE_PHOTOS_JSON.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(out)}/{len(centres)} centres found on Google Maps, "
          f"{sum(len(v['photos']) for v in out.values())} photos -> {CENTRE_PHOTOS_JSON}")
    return out


def load_centre_photos() -> dict:
    """The saved result of fetch() ({centre_id: {...photos...}}), or {} if fetch() was never run."""
    return json.loads(CENTRE_PHOTOS_JSON.read_text(encoding="utf-8")) if CENTRE_PHOTOS_JSON.exists() else {}


def apply(db=None) -> int:
    """Picture every stall and centre.

    Google Maps photos of the stall's hawker centre come first; when a centre has none (or no key
    was configured), the NEA photo of that centre (`hawker_centre.photo_url`, data.gov.sg) is used
    instead, so every stall still shows a real photo of the place where it is.

    Reads stall + hawker_centre (MariaDB) and the saved JSON; writes stall_profiles.photos and
    centre_geo.photos / maps_url (MongoDB). Returns how many stall profiles changed.
    """
    db = mongo_db() if db is None else db
    google = load_centre_photos()
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT s.stall_id, s.centre_id, h.name AS centre_name, h.photo_url "
                    "FROM stall s JOIN hawker_centre h ON h.centre_id = s.centre_id ORDER BY s.stall_id")
        stalls = cur.fetchall()
    ops, from_google, from_nea = [], 0, 0
    for st in stalls:
        photos = google.get(str(st["centre_id"]), {}).get("photos") or []
        if photos:
            from_google += 1
        elif st["photo_url"]:
            photos = [{"url": st["photo_url"], "thumb": st["photo_url"], "caption": st["centre_name"],
                       "source": "https://data.gov.sg/datasets/d_bda4baa634dd1cc7a6c7cad5f19e2d68/view",
                       "credit": "NEA, data.gov.sg", "kind": "centre"}]
            from_nea += 1
        ops.append(UpdateOne({"_id": st["stall_id"]}, {"$set": {"photos": photos}}))
    # One bulk_write sends all the updates in a single round trip instead of one per stall.
    n = db["stall_profiles"].bulk_write(ops, ordered=False).modified_count if ops else 0
    if google:
        db["centre_geo"].bulk_write(
            [UpdateOne({"centre_id": int(cid)}, {"$set": {"photos": v["photos"], "maps_url": v["maps_url"]}}) for cid, v in google.items()],
            ordered=False)
    print(f"stalls pictured: {from_google} from Google Maps, {from_nea} from the NEA centre photo", file=sys.stderr)
    return n


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "apply"
    if cmd == "fetch":
        fetch()
    elif cmd == "apply":
        print(f"{apply()} stall profiles updated")
    else:
        print(__doc__)

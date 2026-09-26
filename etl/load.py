"""Build both HawkerHub databases: schema, NEA data, generated community data, read models.

    python etl/load.py                 # everything (drops and recreates all tables/collections)
    python etl/load.py --schema-only   # DDL + collections only
    python etl/load.py --scale 0.25    # a quarter of the stalls and ratings (faster runs)

Real data (data/raw, from data.gov.sg, Singapore Open Data Licence):
    nea_hawker_centre_closures.csv   centres: name, address, lat/long, stall counts, 2026 closure dates
    nea_hawker_centres.geojson       centre GeoJSON features (MongoDB centre_geo)
    weather_YYYY-MM-DD.json          NEA rainfall / temperature / humidity readings (weather_readings)

Generated data (deterministic, seed 42): stalls (one per NEA food-stall count), cuisines, dishes,
users, ratings + reviews, favourites, tags, collection slots and pre-orders. Rating scores are drawn
with a grade-dependent offset so the hygiene-vs-sentiment question has a real signal to find.

Loading order (each step needs the rows of the steps before it, because of foreign keys):
    1. schema: sql/01_schema.sql (tables, views, procedures) and the MongoDB collections/validators
    2. hawker centres and closures (parents of stalls)
    3. reference data: cuisines, dishes, tags
    4. stalls, their menus and grade history (need centres, cuisines, dishes)
    5. users, then ratings + review documents (need users and stalls)
    6. favourites, stall tags, collection slots and pre-orders
    7. MongoDB reference data: centre GeoJSON and weather readings
    8. read models built from all of the above: stall_profiles (MongoDB) and mv_stall_scores (MariaDB)

Produces: a fully populated MariaDB `hawkerhub` database and MongoDB database, ready for the site,
the tests and the benchmark.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import bcrypt
import sqlparse
from bson import ObjectId

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hawkerhub import images, profiles  # noqa: E402
from hawkerhub.db import mongo_db, sql_conn  # noqa: E402
from mongo import schema as mongo_schema  # noqa: E402

RAW = ROOT / "data" / "raw"
# Every random choice below comes from one random.Random(SEED). The same seed gives the same stalls,
# users and scores on every run, so figures in the report and benchmarks can be reproduced.
SEED = 42
DEMO_PASSWORD = "hawker123"     # shared by every seed account (stored only as a bcrypt hash)

# ------------------------------------------------------------------ reference data
CUISINES = [  # (id, parent, name, region)
    (1, None, "Chinese", "East Asia"), (2, None, "Malay", "Southeast Asia"), (3, None, "Indian", "South Asia"),
    (4, None, "Peranakan", "Southeast Asia"), (5, None, "Western", "Europe"), (6, 1, "Hainanese", "East Asia"),
    (7, 1, "Teochew", "East Asia"), (8, 1, "Hokkien", "East Asia"), (9, 1, "Cantonese", "East Asia"),
    (10, 1, "Hakka", "East Asia"), (11, 3, "South Indian", "South Asia"), (12, 3, "North Indian", "South Asia"),
    (13, 3, "Indian Muslim", "South Asia"), (14, None, "Thai", "Southeast Asia"), (15, None, "Japanese", "East Asia"),
    (16, None, "Korean", "East Asia"), (17, None, "Vegetarian", "Pan-Asian"), (18, None, "Drinks & Desserts", "Singapore"),
    (19, 1, "Zi Char & Seafood", "East Asia"), (20, 6, "Hainanese Chicken Rice", "East Asia"),
]
# (name, romanised, description, cuisine_id, price_lo, price_hi)
DISHES = [
    ("Hainanese Chicken Rice", "hai nan ji fan", "Poached chicken on fragrant rice", 20, 4.0, 6.5),
    ("Roasted Chicken Rice", "shao ji fan", "Roast chicken, chilli, ginger", 20, 4.0, 6.5),
    ("Hainanese Curry Rice", "ka li fan", "Rice drowned in curry with chap chye and pork chop", 6, 4.5, 7.0),
    ("Teochew Porridge", "chao zhou zhou", "Plain porridge with braised dishes", 7, 4.0, 9.0),
    ("Fish Ball Noodles", "yu wan mian", "Springy fish balls, mee pok, chilli", 7, 3.5, 5.5),
    ("Bak Chor Mee", "rou cuo mian", "Minced pork noodles with vinegar", 7, 4.0, 7.0),
    ("Orh Luak", "orh luak", "Fried oyster omelette", 7, 6.0, 12.0),
    ("Kway Chap", "guo zhi", "Rice sheets in braised soy broth with offal", 7, 4.5, 8.0),
    ("Braised Duck Rice", "lu ya fan", "Teochew braised duck", 7, 4.0, 7.0),
    ("Sliced Fish Soup", "yu pian tang", "Batang fish in milky broth", 7, 5.0, 9.0),
    ("Hokkien Prawn Mee", "fu jian xia mian", "Wok-fried noodles in prawn stock", 8, 5.0, 8.0),
    ("Char Kway Teow", "chao guo tiao", "Flat rice noodles, dark soy, cockles", 8, 4.0, 7.0),
    ("Lor Mee", "lu mian", "Thick starchy gravy noodles with vinegar", 8, 4.0, 6.0),
    ("Prawn Noodle Soup", "xia mian tang", "Prawn broth with pork ribs", 8, 5.0, 9.0),
    ("Bak Kut Teh", "rou gu cha", "Peppery pork rib soup", 8, 7.0, 12.0),
    ("Carrot Cake", "chai tow kway", "Fried radish cake, black or white", 8, 3.5, 6.0),
    ("Wanton Mee", "yun tun mian", "Egg noodles with char siew and dumplings", 9, 4.0, 6.5),
    ("Char Siew Rice", "cha shao fan", "Honey-glazed barbecued pork", 9, 4.0, 7.0),
    ("Roast Duck Rice", "shao ya fan", "Cantonese roast duck", 9, 4.5, 8.0),
    ("Claypot Rice", "sha bao fan", "Rice cooked in a claypot with lap cheong", 9, 6.0, 15.0),
    ("Century Egg Porridge", "pi dan zhou", "Congee with century egg and lean pork", 9, 4.0, 6.0),
    ("Dim Sum Basket", "dian xin", "Siew mai, har gow, char siew bao", 9, 3.0, 6.0),
    ("Yong Tau Foo", "niang dou fu", "Stuffed tofu and vegetables, pick your own", 10, 4.5, 8.0),
    ("Thunder Tea Rice", "lei cha fan", "Hakka rice with herb tea broth", 10, 5.0, 7.0),
    ("Nasi Lemak", "nasi lemak", "Coconut rice with sambal, ikan bilis, egg", 2, 3.5, 7.0),
    ("Mee Rebus", "mee rebus", "Yellow noodles in sweet potato gravy", 2, 3.5, 5.5),
    ("Mee Soto", "mee soto", "Spiced chicken broth noodles", 2, 3.5, 5.5),
    ("Satay", "satay", "Grilled skewers with peanut sauce, per 10 sticks", 2, 7.0, 12.0),
    ("Nasi Padang", "nasi padang", "Rice with a choice of Minang dishes", 2, 5.0, 12.0),
    ("Lontong", "lontong", "Rice cakes in vegetable coconut gravy", 2, 3.5, 5.5),
    ("Ayam Penyet", "ayam penyet", "Smashed fried chicken with sambal", 2, 6.0, 9.0),
    ("Mee Siam", "mee siam", "Thin vermicelli in tangy gravy", 2, 3.5, 5.5),
    ("Roti Prata", "roti prata", "Flaky flatbread with curry, per piece", 13, 1.2, 2.5),
    ("Thosai", "thosai", "Fermented rice crepe with sambar", 11, 2.0, 4.0),
    ("Fish Head Curry", "fish head curry", "Red snapper head in tamarind curry", 11, 22.0, 35.0),
    ("Nasi Briyani", "nasi briyani", "Spiced basmati with mutton or chicken", 13, 6.0, 10.0),
    ("Mutton Murtabak", "murtabak", "Stuffed pan-fried bread", 13, 6.0, 10.0),
    ("Vadai", "vadai", "Savoury lentil fritter", 11, 0.8, 1.5),
    ("Butter Chicken with Naan", "butter chicken", "North Indian curry with tandoor naan", 12, 8.0, 13.0),
    ("Chicken Tikka", "chicken tikka", "Tandoor-grilled marinated chicken", 12, 7.0, 11.0),
    ("Laksa", "laksa", "Coconut curry noodle soup", 4, 4.5, 7.0),
    ("Ayam Buah Keluak", "ayam buah keluak", "Peranakan chicken with black nut", 4, 10.0, 16.0),
    ("Nyonya Kueh", "kueh", "Assorted steamed cakes, per 3 pieces", 4, 2.4, 4.5),
    ("Popiah", "popiah", "Fresh spring roll with turnip", 4, 2.0, 3.5),
    ("Chicken Chop", "chicken chop", "Grilled chicken with fries and coleslaw", 5, 6.5, 10.0),
    ("Fish and Chips", "fish and chips", "Battered dory with chips", 5, 7.0, 11.0),
    ("Hainanese Pork Chop", "pork chop", "Breaded pork chop in tomato gravy", 5, 7.0, 10.0),
    ("Tom Yum Soup", "tom yum", "Hot and sour seafood soup", 14, 6.0, 10.0),
    ("Pad Thai", "pad thai", "Stir-fried rice noodles with tamarind", 14, 5.5, 8.5),
    ("Basil Chicken Rice", "pad kra pao", "Thai basil minced chicken with fried egg", 14, 5.5, 8.0),
    ("Chicken Katsu Don", "katsu don", "Breaded chicken cutlet on rice", 15, 6.5, 10.0),
    ("Salmon Sashimi Bowl", "sashimi don", "Raw salmon on sushi rice", 15, 9.0, 15.0),
    ("Tonkotsu Ramen", "ramen", "Pork bone broth ramen", 15, 8.0, 13.0),
    ("Bibimbap", "bibimbap", "Mixed rice with vegetables and gochujang", 16, 7.0, 10.0),
    ("Army Stew", "budae jjigae", "Kimchi stew with sausages and ramyeon", 16, 9.0, 14.0),
    ("Korean Fried Chicken", "yangnyeom chicken", "Double-fried chicken in sweet-spicy glaze", 16, 8.0, 14.0),
    ("Vegetarian Bee Hoon", "su mi fen", "Fried vermicelli with mock meat and vegetables", 17, 3.0, 5.0),
    ("Mock Meat Rice", "su shi fan", "Economy rice, vegetarian", 17, 3.5, 6.0),
    ("Kopi", "kopi", "Traditional coffee with condensed milk", 18, 1.2, 2.0),
    ("Teh Tarik", "teh tarik", "Pulled milk tea", 18, 1.4, 2.2),
    ("Sugarcane Juice", "gan zhe zhi", "Fresh-pressed sugarcane", 18, 1.8, 3.0),
    ("Chendol", "chendol", "Shaved ice with pandan jelly and gula melaka", 18, 2.0, 3.5),
    ("Ice Kacang", "ice kacang", "Shaved ice with red beans and syrup", 18, 2.0, 3.5),
    ("Tau Huay", "dou hua", "Silken soybean pudding", 18, 1.5, 2.5),
    ("BBQ Stingray", "sambal stingray", "Chargrilled stingray with sambal", 19, 12.0, 22.0),
    ("Chilli Crab", "chilli crab", "Mud crab in sweet chilli gravy, per crab", 19, 45.0, 80.0),
    ("Cereal Prawns", "mai pian xia", "Prawns tossed in buttery cereal", 19, 16.0, 26.0),
    ("Salted Egg Pork Ribs", "xian dan pai gu", "Pork ribs in salted egg yolk sauce", 19, 12.0, 18.0),
]
TAGS = [("halal", "dietary"), ("vegetarian-option", "dietary"), ("no-pork-no-lard", "dietary"), ("under-$5", "price"),
        ("value-set", "price"), ("long-queue", "queue"), ("fast-service", "queue"), ("air-conditioned", "seating"),
        ("sheltered-seating", "seating"), ("michelin-listed", "general"), ("cash-only", "general"), ("paynow", "general")]

# cuisine -> weight for stall assignment (Singapore hawker mix)
CUISINE_WEIGHTS = {20: 8, 6: 3, 7: 9, 8: 10, 9: 8, 10: 3, 19: 4, 2: 16, 13: 7, 11: 4, 12: 2, 4: 3, 5: 6, 14: 3,
                   15: 2, 16: 2, 17: 3, 18: 12}
# How often each NEA hygiene grade is drawn (percent; almost every stall is A or B, as in real life).
GRADE_WEIGHTS = {"A": 55, "B": 43, "C": 1.7, "D": 0.3}
# Added to a stall's expected star score by grade. Without this, grades and scores would be
# independent random numbers and the hygiene-vs-sentiment analysis could only ever find "no link".
# With it, cleaner stalls score a little higher on average; the random noise in load_ratings
# keeps the link realistic (visible in averages, not in every single review).
GRADE_EFFECT = {"A": 0.35, "B": 0.0, "C": -0.6, "D": -1.2}

CHINESE_OWNERS = ["Ah Hock", "Tian Tian", "Hai Kee", "Lian Kee", "Hong Kee", "Nam Sing", "Fatty", "Uncle Lim", "Ah Ma",
                  "Heng Heng", "Xin Xin", "Soon Heng", "Kim Kee", "Guan Kee", "Ah Seng", "Boon Tong Kee", "Kwang Kee",
                  "Lao Fu Zi", "Ah Tai", "Wah Kee", "Seng Kee", "Ho Kee", "Tiong Bahru", "Ah Lai", "Sin Kee", "Zhen Zhen"]
MALAY_OWNERS = ["Warong Pak Sapari", "Hajjah Maimunah", "Kampung", "Selera Rasa", "Rahim", "Mak Cik", "Pak Tam",
                "Warong Nasi", "Mama Ros", "Cik Ani", "Encik Yusof", "Kak Ton", "Warung Sunnah"]
INDIAN_OWNERS = ["Allauddin's", "Sakunthala's", "Mr Mohgan's", "Springleaf", "Anjappar", "Rajah's", "Muthu's", "Ananda",
                 "Zam Zam", "Mustafa", "Bismillah", "Shah's", "Komala"]
OTHER_OWNERS = ["Uncle Tan's", "The Corner", "Big Boys", "Auntie May", "Eastside", "Two Chefs", "Little Kitchen",
                "Bayfront", "Happy Belly", "Lucky", "Golden", "Sunny", "Ivan's", "Sam's", "Jo's"]
FIRST_NAMES = ["Wei Ling", "Jun Hao", "Siti", "Nur", "Ravi", "Priya", "Marcus", "Hui Min", "Farhan", "Aisyah", "Kelvin",
               "Jasmine", "Arun", "Devi", "Zhi Hao", "Mei Ling", "Hafiz", "Nadia", "Daniel", "Grace", "Kumar", "Sarah",
               "Boon Kiat", "Xin Yi", "Ilyas", "Fatimah", "Ryan", "Cheryl", "Vikram", "Anita"]
LAST_NAMES = ["Tan", "Lim", "Lee", "Ng", "Wong", "Ong", "Goh", "Chua", "Koh", "Teo", "Abdullah", "Rahman", "Ismail",
              "Kumar", "Singh", "Pillai", "Raj", "Chen", "Yeo", "Ho", "Toh", "Sim", "Seah", "Bin Omar", "Nair"]

REVIEW_TEMPLATES = {
    5: ["Best {dish} I've had in years. The queue moves fast and every plate is worth it.",
        "Went at {time} and it was packed for good reason: {dish} is {adj}, chilli is on point.",
        "Uncle still does the {dish} the old way. {adj}, generous portions, will keep coming back.",
        "{dish} here beats the famous ones downtown. Wobbly {dish} and a {adj} broth."],
    4: ["Solid {dish}, a little pricier than before but portions are {adj}.",
        "Good {dish}; the {side} could be warmer. Came at {time}, waited about 15 minutes.",
        "Reliable stall. {dish} is {adj} and the auntie is friendly. Minus one for the wait."],
    3: ["Average {dish}. Nothing wrong, nothing memorable. Convenient if you're already here.",
        "Decent {dish} but the {side} was bland today. Maybe an off day at {time}.",
        "It's fine. {dish} is {adj} but the standard has dropped since the change of hands."],
    2: ["Disappointing {dish}: lukewarm, and the {side} tasted like it sat out all afternoon.",
        "Waited 25 minutes at {time} for a {dish} that was {adj} at best. Not again.",
        "Portion shrank and the price went up. The {side} was the only good part."],
    1: ["Cold {dish}, dirty tables, and the staff were rude when we asked about the wait.",
        "Found a hair in my {dish}. The stall looked untidy and the {side} was stale.",
        "Worst {dish} I've had at a hawker centre. Avoid, especially at {time}."],
}
ADJ = {5: ["fragrant", "smoky", "silky", "perfectly charred", "rich"], 4: ["generous", "tasty", "well seasoned", "hearty"],
       3: ["okay", "passable", "decent", "ordinary"], 2: ["soggy", "greasy", "underseasoned", "watery"],
       1: ["cold", "stale", "inedible", "burnt"]}
SIDES = ["chilli", "soup", "rice", "achar", "sambal", "gravy", "broth"]
TIMES = ["7am", "8am", "11:30am", "noon", "1pm", "2pm", "5pm", "6:30pm", "8pm"]
REPLIES = ["Thanks for the feedback, we've relayed it to the stall.", "Which stall unit is this? Want to try.",
           "Agree on the {side}. Their {dish} is the reason I go.", "Went last week, standard was the same.",
           "Owner here: sorry about that, please give us another chance.", "Try going before 11am, much shorter queue."]

# ------------------------------------------------------------------ helpers


def d(s: str) -> date | None:
    """Parse an NEA dd/mm/yyyy date; anything else (blank, 'NA', 'TBC', ...) becomes None."""
    s = (s or "").strip()
    try:
        return datetime.strptime(s, "%d/%m/%Y").date()
    except ValueError:          # 'NA', 'nil', 'TBC', free text
        return None


def postal_of(address: str) -> str | None:
    """Pull the 6-digit Singapore postal code out of a free-text address, if there is one."""
    m = re.search(r"\b(\d{6})\b", address or "")
    return m.group(1) if m else None


def norm(s: str) -> str:
    """Lower-case a name and drop everything except letters and digits, for loose name matching."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def weighted(rng: random.Random, weights: dict):
    """Pick one key of `weights` at random, with probability proportional to its value."""
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


def run_sql_script(cur, path: Path) -> int:
    """Run a .sql file one statement at a time and return how many statements ran.

    sqlparse splits the file correctly even inside procedure bodies, which contain their own ';'.
    """
    n = 0
    for statement in sqlparse.split(path.read_text(encoding="utf-8")):
        cur.execute(statement)
        n += 1
    return n


def chunks(seq, size):
    """Yield the list in slices of `size`, so bulk inserts are sent in batches of a sensible size."""
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


# ------------------------------------------------------------------ loading steps


def load_centres(cur, rng) -> tuple[list[dict], list[dict]]:
    """Load the real NEA hawker centres and their closure windows.

    The closure CSV is the main source (name, address, coordinates, stall counts, closure dates).
    The GeoJSON features are matched to those centres by postal code, then by name; an existing
    centre that is only in the GeoJSON is added as well. Returns (centres with ids, geojson
    features tagged with centre_id) for the later steps.
    """
    rows = list(csv.DictReader(open(RAW / "nea_hawker_centre_closures.csv", encoding="utf-8-sig")))
    geo = json.load(open(RAW / "nea_hawker_centres.geojson", encoding="utf-8"))["features"]
    centres, closures, skipped = [], [], 0
    for r in rows:
        try:
            lat, lon = float(r["latitude_hc"]), float(r["longitude_hc"])
        except ValueError:
            skipped += 1
            continue
        if not (1.15 <= lat <= 1.50 and 103.55 <= lon <= 104.10):   # outside Singapore: bad row
            skipped += 1
            continue
        c = {
            "nea_dataset_ref": f"NEA-CLOSURE-{int(r['serial_no']):03d}",
            "name": r["name"].strip(),
            "address_myenv": r["address_myenv"].strip() or None,
            "postal_code": postal_of(r["address_myenv"]),
            "latitude": round(lat, 6), "longitude": round(lon, 6),
            "no_of_food_stalls": int(r["no_of_food_stalls"] or 0),
            "no_of_market_stalls": int(r["no_of_market_stalls"] or 0),
            "is_sheltered": 1,
            "description": (r["description_myenv"] or "").strip() or None,
            "photo_url": (r["photourl"] or "").strip() or None,
        }
        centres.append(c)
        for q in ("q1", "q2", "q3", "q4"):
            s, e = d(r[f"{q}_cleaningstartdate"]), d(r[f"{q}_cleaningenddate"])
            # NEA end dates are inclusive; the table stores [starts_on, ends_on) with an exclusive
            # end, so the day after is stored. Rows with a missing or unreadable date are skipped.
            if s and e:
                closures.append((c, s, e + timedelta(days=1), "cleaning", (r[f"remarks_{q}"] or "").strip() or None))
        s, e = d(r["other_works_startdate"]), d(r["other_works_enddate"])
        if s and e:
            closures.append((c, s, e + timedelta(days=1), "works", (r["remarks_other_works"] or "").strip() or None))

    by_postal = {c["postal_code"]: c for c in centres if c["postal_code"]}
    by_name = {norm(c["name"]): c for c in centres}
    matched = []
    for f in geo:
        p = f["properties"]
        c = by_postal.get(str(p.get("ADDRESSPOSTALCODE") or "")) or by_name.get(norm(p.get("NAME")))
        if c is None and p.get("STATUS") == "Existing":
            lon, lat = f["geometry"]["coordinates"][:2]
            c = {"nea_dataset_ref": f"NEA-GEO-{p['OBJECTID']}", "name": p["NAME"], "address_myenv": p.get("ADDRESS_MYENV"),
                 "postal_code": str(p.get("ADDRESSPOSTALCODE") or "") or None, "latitude": round(lat, 6), "longitude": round(lon, 6),
                 "no_of_food_stalls": int(p.get("NUMBER_OF_COOKED_FOOD_STALLS") or 0), "no_of_market_stalls": 0,
                 "is_sheltered": 1, "description": p.get("DESCRIPTION"), "photo_url": p.get("PHOTOURL")}
            centres.append(c)
        if c is not None:
            matched.append((c, f))

    cur.executemany(
        "INSERT INTO hawker_centre (nea_dataset_ref, name, address_myenv, postal_code, latitude, longitude, geom, "
        "no_of_food_stalls, no_of_market_stalls, is_sheltered, description, photo_url) "
        "VALUES (%s,%s,%s,%s,%s,%s,POINT(%s,%s),%s,%s,%s,%s,%s)",
        [(c["nea_dataset_ref"], c["name"], c["address_myenv"], c["postal_code"], c["latitude"], c["longitude"],
          c["longitude"], c["latitude"], c["no_of_food_stalls"], c["no_of_market_stalls"], c["is_sheltered"],
          c["description"], c["photo_url"]) for c in centres],
    )
    # executemany does not return the AUTO_INCREMENT ids, so read them back by the unique NEA reference.
    cur.execute("SELECT centre_id, nea_dataset_ref FROM hawker_centre")
    ids = {r["nea_dataset_ref"]: r["centre_id"] for r in cur.fetchall()}
    for c in centres:
        c["centre_id"] = ids[c["nea_dataset_ref"]]

    ok = rejected = 0
    # Closures go through the same overlap-guarded procedure the admin page uses (not a plain INSERT).
    # Any window in the NEA data that overlaps an earlier one for the same centre is rejected and counted.
    for c, s, e, reason, remarks in closures:
        try:
            cur.callproc("sp_add_closure", (c["centre_id"], s, e, reason, remarks, 0))
            ok += 1
        except Exception as exc:
            if "overlaps" not in str(exc):
                raise
            rejected += 1
    print(f"  centres: {len(centres)} ({skipped} rows skipped), closures: {ok} added, {rejected} overlapping windows rejected by sp_add_closure")
    return centres, [(c["centre_id"], f) for c, f in matched]


def load_reference(cur) -> None:
    """Insert the fixed cuisines, dishes and tags defined at the top of this file.

    Cuisines are inserted without a parent first and the parents are set afterwards, so the
    self-referencing foreign key (cuisine -> parent cuisine) never points at a missing row.
    """
    cur.executemany("INSERT INTO cuisine (cuisine_id, parent_cuisine_id, name, region) VALUES (%s,%s,%s,%s)",
                    [(c[0], None, c[2], c[3]) for c in CUISINES])
    cur.executemany("UPDATE cuisine SET parent_cuisine_id = %s WHERE cuisine_id = %s",
                    [(c[1], c[0]) for c in CUISINES if c[1]])
    cur.executemany("INSERT INTO dish (dish_id, name, romanised_name, description) VALUES (%s,%s,%s,%s)",
                    [(i + 1, n, r, desc) for i, (n, r, desc, *_rest) in enumerate(DISHES)])
    cur.executemany("INSERT INTO tag (tag_id, label, category) VALUES (%s,%s,%s)",
                    [(i + 1, label, cat) for i, (label, cat) in enumerate(TAGS)])


def stall_name(rng, cuisine_id: int, dish_name: str) -> str:
    """Make a believable stall name: an owner name that suits the cuisine plus the signature dish."""
    if cuisine_id in (2,):
        owner = rng.choice(MALAY_OWNERS)
    elif cuisine_id in (11, 12, 13):
        owner = rng.choice(INDIAN_OWNERS)
    elif cuisine_id in (1, 6, 7, 8, 9, 10, 19, 20, 17, 18):
        owner = rng.choice(CHINESE_OWNERS)
    else:
        owner = rng.choice(OTHER_OWNERS)
    short = dish_name.replace("Hainanese ", "").replace(" with Naan", "").replace(" Basket", "")
    return f"{owner} {short}"


def load_stalls(cur, rng, centres, scale: float) -> list[dict]:
    """Generate the stalls of every centre, with menus and hygiene grade history.

    The number of stalls per centre is NEA's real food-stall count (times --scale). Each stall gets
    a weighted-random cuisine and hygiene grade, demerit points that fit the grade, sometimes a
    suspension (grade D, some C) and a hidden "quality" value that later drives its ratings.
    Returns the stalls as dicts (with their new stall_id) for the rating and pre-order steps.
    """
    dishes_by_cuisine: dict[int, list[int]] = {}
    for i, (_n, _r, _d, cid, *_p) in enumerate(DISHES):
        dishes_by_cuisine.setdefault(cid, []).append(i)
    # a stall of a leaf cuisine can also sell its parent's dishes (Hainanese Chicken Rice -> Hainanese -> Chinese)
    parent = {c[0]: c[1] for c in CUISINES}

    def menu_pool(cid):
        """All dishes of this cuisine and of its parent cuisines (falls back to drinks & desserts)."""
        pool, cur_c = [], cid
        while cur_c:
            pool += dishes_by_cuisine.get(cur_c, [])
            cur_c = parent[cur_c]
        return pool or dishes_by_cuisine[18]

    stalls, menu, history = [], [], []
    today = date.today()
    for c in centres:
        # at least one stall for any centre that has food stalls, even at a small --scale
        n = max(1, int(round(c["no_of_food_stalls"] * scale))) if c["no_of_food_stalls"] else 0
        for i in range(n):
            cid = weighted(rng, CUISINE_WEIGHTS)
            pool = menu_pool(cid)
            sig = rng.choice(pool)
            grade = weighted(rng, GRADE_WEIGHTS)
            demerits = {"A": rng.choice([0] * 17 + [4, 4, 6]), "B": rng.choice([4, 4, 6, 6, 6, 8, 10, 12]),
                        "C": rng.choice([10, 12, 12, 14, 16]), "D": rng.choice([16, 18, 20, 24])}[grade]
            awarded = today - timedelta(days=rng.randint(10, 400))
            susp = None
            if grade == "D" or (grade == "C" and rng.random() < 0.3):
                s0 = today + timedelta(days=rng.randint(-20, 30))
                susp = (s0, s0 + timedelta(days=rng.choice([14, 14, 28])))
            unit = f"01-{i + 1:02d}" if n < 100 else f"01-{i + 1:03d}"
            stalls.append({
                "centre_id": c["centre_id"], "cuisine_id": cid, "unit_number": unit,
                "name": stall_name(rng, cid, DISHES[sig][0]),
                "licence_no": f"NEA-HS-{c['centre_id']:03d}{i + 1:03d}",
                "hygiene_grade": grade, "grade_awarded_on": awarded, "demerit_points": demerits,
                "suspension_start": susp[0] if susp else None, "suspension_end": susp[1] if susp else None,
                "trade_type": "cooked_food",
                "monthly_rental": round(rng.choice([rng.uniform(320, 1500), rng.uniform(1000, 4200)]), 2),
                "tender_awarded_on": today - timedelta(days=rng.randint(200, 3600)),
                "is_active": 0 if rng.random() < 0.03 else 1,
                "quality": rng.gauss(0, 1),          # latent, drives ratings
                "signature": sig, "menu": [sig] + rng.sample([p for p in pool if p != sig], k=min(len(pool) - 1, rng.randint(1, 4))),
                "lat": c["latitude"], "lon": c["longitude"], "centre_name": c["name"],
            })
    cur.executemany(
        "INSERT INTO stall (centre_id, cuisine_id, unit_number, name, licence_no, hygiene_grade, grade_awarded_on, demerit_points, "
        "suspension_start, suspension_end, trade_type, monthly_rental, tender_awarded_on, is_active) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        [(s["centre_id"], s["cuisine_id"], s["unit_number"], s["name"], s["licence_no"], s["hygiene_grade"], s["grade_awarded_on"],
          s["demerit_points"], s["suspension_start"], s["suspension_end"], s["trade_type"], s["monthly_rental"],
          s["tender_awarded_on"], s["is_active"]) for s in stalls],
    )
    cur.execute("SELECT stall_id, licence_no FROM stall")
    ids = {r["licence_no"]: r["stall_id"] for r in cur.fetchall()}
    for s in stalls:
        s["stall_id"] = ids[s["licence_no"]]
        s["available"] = []
        for di in s["menu"]:
            lo, hi = DISHES[di][4], DISHES[di][5]
            # the signature dish is always available; about 1 in 20 other dishes is sold out
            available = 1 if di == s["signature"] or rng.random() > 0.05 else 0
            if available:
                s["available"].append(di)
            # dish_id is the list position + 1; the price is rounded to the nearest 50 cents
            menu.append((s["stall_id"], di + 1, round(rng.uniform(lo, hi) * 2) / 2, int(di == s["signature"]), available))
        # grade history: this year's grade plus one or two earlier awards
        prev_grade = s["hygiene_grade"]
        history.append((s["stall_id"], s["hygiene_grade"], s["demerit_points"], s["grade_awarded_on"]))
        for back in (1, 2):
            if rng.random() < 0.75:
                g = prev_grade if rng.random() < 0.7 else rng.choice("AB")
                history.append((s["stall_id"], g, {"A": 0, "B": rng.choice([4, 6]), "C": 12, "D": 18}[g],
                                s["grade_awarded_on"] - timedelta(days=365 * back + rng.randint(-20, 20))))
                prev_grade = g
    cur.executemany("INSERT INTO stall_dish (stall_id, dish_id, price, is_signature, is_available) VALUES (%s,%s,%s,%s,%s)", menu)
    cur.executemany("INSERT INTO stall_grade_history (stall_id, hygiene_grade, demerit_points, awarded_on) VALUES (%s,%s,%s,%s)", history)
    print(f"  stalls: {len(stalls)}, menu rows: {len(menu)}, grade history rows: {len(history)}")
    return stalls


def load_users(cur, rng, centres, n_users: int) -> list[dict]:
    """Create the three demo accounts (fixed ids, one per role) plus random members up to n_users.

    The fixed ids and emails let the tests and the docs refer to the demo accounts directly.
    Random users get ids from the seeded generator (not uuid4), so they are the same on every run.
    """
    pw_hash = bcrypt.hashpw(DEMO_PASSWORD.encode(), bcrypt.gensalt(rounds=10)).decode()   # one hash, reused: seed users all share it
    users = [{"user_id": "11111111-1111-4111-8111-111111111111", "email": "demo@hawkerhub.sg", "display_name": "demo",
              "home_postal_code": "069184", "role": "member"},
             {"user_id": "22222222-2222-4222-8222-222222222222", "email": "moderator@hawkerhub.sg", "display_name": "moderator",
              "home_postal_code": "210665", "role": "moderator"},
             {"user_id": "33333333-3333-4333-8333-333333333333", "email": "admin@hawkerhub.sg", "display_name": "admin",
              "home_postal_code": "390051", "role": "admin"}]
    seen = {u["display_name"] for u in users}
    postals = [c["postal_code"] for c in centres if c["postal_code"]]
    while len(users) < n_users:
        fn, ln = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        handle = re.sub(r"[^a-z]", "", (fn + ln).lower()) + str(rng.randint(1, 999))
        if handle in seen:
            continue
        seen.add(handle)
        users.append({"user_id": str(uuid.UUID(int=rng.getrandbits(128), version=4)), "email": f"{handle}@example.sg",
                      "display_name": handle, "home_postal_code": rng.choice(postals),
                      "role": "stall_owner" if rng.random() < 0.02 else "member"})
    cur.executemany(
        "INSERT INTO app_user (user_id, email, password_hash, display_name, home_postal_code, role, is_verified, created_at, last_login_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        [(u["user_id"], u["email"], pw_hash, u["display_name"], u["home_postal_code"], u["role"], 1,
          datetime.now() - timedelta(days=rng.randint(30, 800)), datetime.now() - timedelta(hours=rng.randint(1, 2000))) for u in users],
    )
    print(f"  users: {len(users)} (password for every seed account: {DEMO_PASSWORD!r})")
    return users


def make_review(rng, stall, score, user_id, created, users) -> dict:
    """Build one MongoDB review document for a rating: body text written from a template that
    matches the score, some dish tags, a location near the stall, and sometimes photos, nested
    replies (up to 3 levels deep) and an edit history. rating_ref is filled in by load_ratings.
    """
    dish_names = [DISHES[i][0] for i in stall["menu"]]
    dish = rng.choice(dish_names)
    body = rng.choice(REVIEW_TEMPLATES[score]).format(dish=dish.lower(), adj=rng.choice(ADJ[score]), side=rng.choice(SIDES), time=rng.choice(TIMES))
    doc = {
        "_id": ObjectId(), "stall_id": stall["stall_id"], "user_id": user_id, "rating_ref": None, "score": score,
        "title": (rng.choice(["Worth the queue", "Solid lunch", "Hit and miss", "Not what it used to be", "Hidden gem",
                              "Overrated", "Comfort food", "Bring cash"]) if rng.random() < 0.6 else None),
        "body": body, "language": rng.choices(["en", "zh", "ms"], weights=[94, 4, 2])[0],
        "dish_tags": rng.sample(dish_names, k=min(len(dish_names), rng.randint(1, 2))),
        "location": {"type": "Point", "coordinates": [round(stall["lon"] + rng.uniform(-0.0005, 0.0005), 6),
                                                       round(stall["lat"] + rng.uniform(-0.0005, 0.0005), 6)]},
        "photos": [], "replies": [], "edit_history": [],
        "helpful_votes": min(int(rng.expovariate(0.4)), 60),
        "source": "user", "created_at": created, "updated_at": None,
    }
    if rng.random() < 0.15:
        doc["photos"] = [{"url": f"https://img.hawkerhub.sg/r/{doc['_id']}/{k}.jpg", "caption": rng.choice([dish, None]),
                          "width": 1600, "height": 1200, "bytes": rng.randint(180_000, 900_000)} for k in range(1, rng.randint(2, 4))]

    def reply(depth):
        """One reply; with some chance it gets its own reply, one level deeper."""
        r = {"reply_id": ObjectId(), "user_id": rng.choice(users)["user_id"],
             "body": rng.choice(REPLIES).format(dish=dish.lower(), side=rng.choice(SIDES)),
             "created_at": created + timedelta(hours=rng.randint(1, 400)), "replies": []}
        if depth < 3 and rng.random() < 0.35:
            r["replies"].append(reply(depth + 1))
        return r

    if rng.random() < 0.22:
        doc["replies"] = [reply(1) for _ in range(rng.choice([1, 1, 1, 2]))]
    if rng.random() < 0.04:
        doc["edit_history"] = [{"edited_at": created + timedelta(days=rng.randint(1, 30)), "previous_body": body + " (typo)"}]
        doc["updated_at"] = doc["edit_history"][0]["edited_at"]
    return doc


def load_ratings(cur, mdb, rng, stalls, users, scale: float) -> int:
    """Generate ratings (MariaDB) and their review documents (MongoDB), linked both ways.

    Write order is the same as in the app: the SQL rating row first, then the Mongo document.
    The document's ObjectId is created in Python up front and stored in rating.review_doc_id; once
    the rows exist, each document gets its rating_id in rating_ref. Returns the number of ratings.
    """
    ratings, docs = [], []
    now = datetime.now()
    for s in stalls:
        # log-normal count: most stalls get a handful of ratings, a few popular ones get many (max 120)
        n = min(int(rng.lognormvariate(math.log(6), 0.8) * scale), 120)
        if s["is_active"] == 0:
            n = min(n, 3)
        raters = rng.sample(users, k=min(n, len(users)))    # distinct users: one rating per user per stall (UNIQUE)
        for u in raters:
            # expected score = baseline 3.6 + the stall's hidden quality + its grade effect, plus
            # per-review noise; then rounded and clamped to the 1..5 star range
            mu = 3.6 + 0.6 * s["quality"] + GRADE_EFFECT[s["hygiene_grade"]] + rng.gauss(0, 0.9)
            score = max(1, min(5, int(round(mu))))
            created = now - timedelta(days=rng.randint(0, 730), minutes=rng.randint(0, 1440))
            doc = make_review(rng, s, score, u["user_id"], created, users)
            docs.append(doc)
            ratings.append((u["user_id"], s["stall_id"], score, str(doc["_id"]), created))
    for batch in chunks(ratings, 2000):
        cur.executemany("INSERT INTO rating (user_id, stall_id, score, review_doc_id, created_at) VALUES (%s,%s,%s,%s,%s)", batch)
    cur.execute("SELECT rating_id, review_doc_id FROM rating")
    ref = {r["review_doc_id"]: r["rating_id"] for r in cur.fetchall()}
    for doc in docs:                                   # two-way link: SQL row holds the ObjectId, doc holds the rating id
        doc["rating_ref"] = ref[str(doc["_id"])]
    for batch in chunks(docs, 2000):
        mdb["reviews"].insert_many(batch, ordered=False)
    print(f"  ratings: {len(ratings)} (every one with a review document)")
    return len(ratings)


def load_social(cur, rng, stalls, users) -> None:
    """Generate favourites and user-applied stall tags.

    Favourites are collected in a set so the same (user, stall) pair is never inserted twice,
    which the primary key would reject.
    """
    favs = set()
    while len(favs) < min(6000, len(stalls) * 2):
        favs.add((rng.choice(users)["user_id"], rng.choice(stalls)["stall_id"]))
    cur.executemany("INSERT INTO favourite (user_id, stall_id) VALUES (%s,%s)", list(favs))
    tags = []
    for s in stalls:
        for t in rng.sample(range(1, len(TAGS) + 1), k=rng.choice([0, 0, 1, 1, 2, 3])):
            tags.append((s["stall_id"], t, rng.choice(users)["user_id"]))
    cur.executemany("INSERT INTO stall_tag (stall_id, tag_id, tagged_by) VALUES (%s,%s,%s)", tags)
    print(f"  favourites: {len(favs)}, stall tags: {len(tags)}")


def load_preorders(cur, rng, stalls, users) -> None:
    """Create collection slots for 250 stalls (past and future days) and book pre-orders into them.

    Slots and bookings go through the same stored procedures as the app (sp_add_slot,
    sp_book_preorder, sp_cancel_preorder), so the seed data obeys the same capacity and overlap
    rules. Bookings in the past are backdated and marked collected, no-show or cancelled.
    """
    active = [s for s in stalls if s["is_active"]]
    chosen = rng.sample(active, k=min(250, len(active)))
    slots = []
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    for s in chosen:
        for day in (-6, -3, -1, 1, 2, 3):
            base = today + timedelta(days=day, hours=11, minutes=30)
            for k in range(3):
                opens, closes = base + timedelta(minutes=30 * k), base + timedelta(minutes=30 * (k + 1))
                cur.callproc("sp_add_slot", (s["stall_id"], opens, closes, rng.randint(4, 12), 0))
                # PyMySQL's callproc puts each argument in a session variable @_<proc>_<position>;
                # position 4 is the OUT parameter, so this reads back the new slot_id.
                cur.execute("SELECT @_sp_add_slot_4 AS slot_id")
                slots.append((cur.fetchone()["slot_id"], s, opens))
    try:      # negative check: the overlap guard must reject a slot inside an existing one
        cur.callproc("sp_add_slot", (chosen[0]["stall_id"], slots[0][2] + timedelta(minutes=5), slots[0][2] + timedelta(minutes=10), 5, 0))
        raise RuntimeError("sp_add_slot accepted an overlapping slot")
    except Exception as exc:
        assert "overlaps" in str(exc), exc

    booked = cancelled = full = 0
    # Book 1-3 orders into up to 900 random slots. A slot that is already full refuses the booking
    # with 'Slot is full'; that is expected and counted, anything else is a real error.
    for slot_id, s, opens in rng.sample(slots, k=min(900, len(slots))):
        for _ in range(rng.randint(1, 3)):
            items = [{"dish_id": di + 1, "quantity": rng.randint(1, 3)} for di in rng.sample(s["available"], k=min(len(s["available"]), rng.randint(1, 2)))]
            try:
                cur.callproc("sp_book_preorder", (rng.choice(users)["user_id"], slot_id, json.dumps(items), 0))
                cur.execute("SELECT @_sp_book_preorder_3 AS preorder_id")
                pid = cur.fetchone()["preorder_id"]
                booked += 1
            except Exception as exc:
                if "Slot is full" in str(exc):
                    full += 1
                    continue
                raise
            if opens < datetime.now():        # historical booking: backdate the placement, then settle it
                cur.execute("UPDATE preorder SET placed_at=%s WHERE preorder_id=%s", (opens - timedelta(hours=rng.randint(2, 30)), pid))
                r = rng.random()
                if r < 0.8:
                    cur.execute("UPDATE preorder SET status='collected', collected_at=%s WHERE preorder_id=%s", (opens + timedelta(minutes=10), pid))
                elif r < 0.9:
                    cur.execute("UPDATE preorder SET status='no_show' WHERE preorder_id=%s", (pid,))
                else:
                    cur.execute("SELECT user_id FROM preorder WHERE preorder_id=%s", (pid,))
                    cur.callproc("sp_cancel_preorder", (pid, cur.fetchone()["user_id"]))
                    cancelled += 1
    print(f"  collection slots: {len(slots)}, pre-orders booked: {booked} ({cancelled} cancelled, {full} refused as full)")


def load_mongo_reference(mdb, centre_features) -> None:
    """Load the real NEA data kept only in MongoDB: centre GeoJSON features (centre_geo) and every
    weather reading from data/raw/weather_*.json (weather_readings), each tagged with its station.
    """
    now = datetime.now(timezone.utc)
    mdb["centre_geo"].insert_many([{"centre_id": cid, "type": "Feature", "geometry": f["geometry"], "properties": f["properties"],
                                    "ingested_at": now} for cid, f in centre_features])
    files = sorted(RAW.glob("weather_*.json"))
    n = 0
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        for kind, block in data.items():
            stations = block["stations"]
            docs = []
            for r in block["readings"]:
                st = stations.get(r["station"], {"id": r["station"], "name": r["station"], "location": {}})
                loc = st.get("location") or {}
                docs.append({"ts": datetime.fromisoformat(r["ts"]), "value": r["value"],
                             "station": {"id": st["id"], "name": st.get("name"), "kind": kind,
                                         "location": {"type": "Point", "coordinates": [loc.get("longitude"), loc.get("latitude")]}}})
            for batch in chunks(docs, 5000):
                mdb["weather_readings"].insert_many(batch, ordered=False)
            n += len(docs)
    print(f"  centre_geo: {len(centre_features)} features, weather_readings: {n} readings from {len(files)} day file(s)")


# ------------------------------------------------------------------ main


def main() -> None:
    """Parse the options, then rebuild both databases in the order described at the top of this file."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--schema-only", action="store_true")
    ap.add_argument("--scale", type=float, default=1.0, help="fraction of stalls and ratings to generate")
    ap.add_argument("--users", type=int, default=800)
    args = ap.parse_args()
    rng = random.Random(SEED)
    t0 = time.time()

    conn = sql_conn()
    mdb = mongo_db()
    with conn.cursor() as cur:
        print("schema:")
        print(f"  MariaDB: {run_sql_script(cur, ROOT / 'sql' / '01_schema.sql')} statements")
        conn.commit()
        mongo_schema.apply(mdb)
        print(f"  MongoDB: collections {', '.join(mongo_schema.COLLECTIONS)}")
        if args.schema_only:
            return

        # Parents before children, and a commit after each group, so every foreign key finds its row.
        print("data:")
        centres, features = load_centres(cur, rng)
        load_reference(cur)
        conn.commit()
        stalls = load_stalls(cur, rng, centres, args.scale)
        users = load_users(cur, rng, centres, args.users)
        conn.commit()
        load_ratings(cur, mdb, rng, stalls, users, args.scale)
        load_social(cur, rng, stalls, users)
        conn.commit()
        load_preorders(cur, rng, stalls, users)
        conn.commit()
        load_mongo_reference(mdb, features)

        # Read models are copies built from the data above, so they come last:
        # stall_profiles = one ready-to-show document per stall (MongoDB),
        # mv_stall_scores = the leaderboard table refreshed from the live scores view (MariaDB).
        print("read models:")
        n = profiles.rebuild(None, db=mdb)
        print(f"  stall_profiles: {n} documents, {images.apply(mdb)} given centre photos, "
              f"{profiles.seed_opening_hours(mdb)} with opening hours")
        cur.callproc("sp_refresh_stall_scores")
        conn.commit()
        cur.execute("SELECT COUNT(*) AS n FROM mv_stall_scores")
        print(f"  mv_stall_scores: {cur.fetchone()['n']} rows")
    conn.close()
    print(f"done in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()

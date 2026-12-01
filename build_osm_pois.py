#!/usr/bin/env python3
"""Build a compact SQLite file with road-trip points of interest from an OpenStreetMap extract.

Categories: fuel, food, lodging, viewpoint, attraction, moto (motorcycle shops and tyres), parking and toll
(toll booths and free-flow gantries). Ways and relations become the centre of their bounding box, like
Overpass `out center`.

Tables
  pois(id, ref, cat, name, lat, lon, tags)   one row per (OSM object, category); ref is "node/1", "way/2"...
  pois_rtree(id, min_lat, max_lat, min_lon, max_lon)   spatial index (rowid = pois.id)
  pois_fts(name, alt)                         full-text index on names, accents removed (rowid = pois.id)
  meta(key, value)                            extract timestamp, build time, counts, bbox, licence

Usage: build_osm_pois.py INPUT.osm.pbf OUTPUT.sqlite [--extract-timestamp ISO] [--summary FILE.md]
Requires pyosmium (pip install osmium).
"""
from __future__ import annotations

import argparse, json, os, sqlite3, sys, time
from datetime import datetime, timezone

import osmium

SCHEMA_VERSION = "1"
CATS = {
    "fuel": {"amenity": {"fuel"}},
    "food": {"amenity": {"restaurant", "cafe", "fast_food"}},
    "lodging": {"tourism": {"hotel", "guest_house", "motel", "chalet", "hostel", "apartment"}},
    "viewpoint": {"tourism": {"viewpoint"}},
    "attraction": {"tourism": {"attraction", "viewpoint", "museum", "artwork"}},
    "moto": {"shop": {"motorcycle", "motorcycle_repair", "tyres"}},
    "parking": {"amenity": {"parking"}},
    "toll": {"barrier": {"toll_booth"}, "highway": {"toll_gantry"}},
}
KEYS = sorted({k for c in CATS.values() for k in c})
DROP_TAGS = {"source", "note", "fixme", "FIXME", "created_by", "check_date"}
ALT_NAMES = ("alt_name", "old_name", "official_name", "short_name", "brand", "operator")


def categories(tags) -> list[str]:
    return [cat for cat, cond in CATS.items() if any(tags.get(k) in vals for k, vals in cond.items())]


def bbox_center(locs):
    lats = [l.lat for l in locs if l.valid()]
    lons = [l.lon for l in locs if l.valid()]
    if not lats:
        return None
    return (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2


def create(db: sqlite3.Connection):
    db.executescript("""
        create table pois (id integer primary key, ref text not null, cat text not null, name text,
                           lat real not null, lon real not null, tags text not null, unique (ref, cat));
        create index pois_cat_idx on pois (cat);
        create virtual table pois_rtree using rtree (id, min_lat, max_lat, min_lon, max_lon);
        create virtual table pois_fts using fts5 (name, alt, tokenize = 'unicode61 remove_diacritics 2');
        create table meta (key text primary key, value text not null);
    """)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--extract-timestamp", default="", help="replication timestamp of the source extract (ISO 8601)")
    ap.add_argument("--summary", help="write a Markdown summary (used as release notes)")
    a = ap.parse_args()

    tmp = a.output + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    create(db)
    t0 = time.time()
    rows = 0
    key_filter = osmium.filter.KeyFilter(*KEYS)
    fp = (osmium.FileProcessor(a.input)
          .with_locations()
          .with_areas(key_filter)
          .with_filter(key_filter))
    for obj in fp:
        kind = obj.type_str()
        if kind == "n":
            ref, loc = f"node/{obj.id}", obj.location
            center = (loc.lat, loc.lon) if loc.valid() else None
        elif kind == "w":
            ref, center = f"way/{obj.id}", bbox_center([n.location for n in obj.nodes])
        elif kind == "a":
            if obj.from_way():  # the way itself was already handled
                continue
            ref = f"relation/{obj.orig_id()}"
            center = bbox_center([n.location for ring in obj.outer_rings() for n in ring])
        else:  # plain relations without area geometry
            continue
        if center is None:
            continue
        tags = {t.k: t.v for t in obj.tags if t.k not in DROP_TAGS}
        cats = categories(tags)
        if not cats:
            continue
        name = tags.get("name")
        alt = " ".join(tags[k] for k in ALT_NAMES if tags.get(k))
        lat, lon = round(center[0], 7), round(center[1], 7)
        for cat in cats:
            cur = db.execute("insert or ignore into pois (ref, cat, name, lat, lon, tags) values (?,?,?,?,?,?)",
                             (ref, cat, name, lat, lon, json.dumps(tags, ensure_ascii=False, separators=(",", ":"))))
            if cur.rowcount:
                rid = cur.lastrowid
                db.execute("insert into pois_rtree values (?,?,?,?,?)", (rid, lat, lat, lon, lon))
                if name or alt:
                    db.execute("insert into pois_fts (rowid, name, alt) values (?,?,?)", (rid, name or "", alt))
                rows += 1

    counts = dict(db.execute("select cat, count(*) from pois group by cat order by cat").fetchall())
    bbox = db.execute("select min(lat), min(lon), max(lat), max(lon) from pois").fetchone()
    meta = {
        "schema_version": SCHEMA_VERSION,
        "extract_timestamp": a.extract_timestamp,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": os.path.basename(a.input),
        "license": "Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright)",
        "counts": json.dumps(counts),
        "bbox": json.dumps([round(x, 4) for x in bbox]) if bbox[0] is not None else "",  # [s, w, n, e]
    }
    db.executemany("insert into meta values (?,?)", meta.items())
    db.commit()
    db.execute("vacuum")
    db.close()
    os.replace(tmp, a.output)

    size = os.path.getsize(a.output) / 1e6
    print(f"{rows} rows in {time.time() - t0:.0f} s, {size:.1f} MB", file=sys.stderr)
    for cat, n in counts.items():
        print(f"  {cat:<10} {n}", file=sys.stderr)
    if a.summary:
        lines = [f"OSM extract timestamp: {a.extract_timestamp or 'unknown'}", "",
                 "| category | rows |", "|---|---:|"] + [f"| {c} | {n} |" for c, n in counts.items()]
        lines += ["", f"Total: {rows} rows, {size:.1f} MB (uncompressed).", "",
                  "Data © OpenStreetMap contributors, available under the Open Database License (ODbL)."]
        with open(a.summary, "w") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Build a compact SQLite file with the roads that are not known to be paved, from an OpenStreetMap extract.

A route tool matches a route line against it: a stretch over a row with status "unpaved" is dirt or gravel, one over
"unknown" has no (or an unclear) surface tag, and a stretch over no row at all, on a road
of CLASSES, is tagged as paved.

Rows
  unpaved   surface is unpaved, in any class of CLASSES + MINOR
  unknown   no surface tag, or a value not in PAVED/UNPAVED, only in CLASSES (minor streets without the tag are left
            out: there are too many of them)

Streets outside CLASSES (and residential streets without the tag) are not covered: no row there says nothing about them.

Tables
  roads(id, way, cls, status, surface, ref, name, geom)   geom: zigzag varint deltas of lat, lon * 1e5 (see decode())
  roads_rtree(id, min_lat, max_lat, min_lon, max_lon)     spatial index (rowid = roads.id)
  meta(key, value)                                        extract timestamp, build time, counts, classes, licence

Usage: build_osm_roads.py INPUT.osm.pbf OUTPUT.sqlite [--extract-timestamp ISO] [--summary FILE.md]
Requires pyosmium (pip install osmium).
"""
from __future__ import annotations

import argparse, json, os, sqlite3, sys, time
from datetime import datetime, timezone

SCHEMA_VERSION = "1"
CLASSES = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
           "secondary_link", "tertiary", "tertiary_link", "unclassified", "road"}
MINOR = {"residential"}
PAVED = {"paved", "asphalt", "chipseal", "concrete", "concrete:plates", "concrete:lanes", "paving_stones", "sett",
         "cobblestone", "unhewn_cobblestone", "bricks", "brick", "metal", "wood", "interlock", "paving_stones:lanes"}
UNPAVED = {"unpaved", "compacted", "fine_gravel", "gravel", "pebblestone", "dirt", "earth", "ground", "mud", "sand",
           "grass", "clay", "rock", "stone", "soil", "dirt/sand", "laterite", "woodchips", "grass_paver"}
SCALE = 100_000


def classify(tags) -> str | None:
    """'unpaved', 'unknown' or None (paved, or a road this extract does not cover)."""
    cls = tags.get("highway")
    if cls not in CLASSES and cls not in MINOR:
        return None
    values = {v.strip().lower() for v in (tags.get("surface") or "").split(";") if v.strip()}
    if values & UNPAVED:
        return "unpaved"
    if values and values <= PAVED:
        return None
    return "unknown" if cls in CLASSES else None


def encode(points) -> bytes:
    out, plat, plon = bytearray(), 0, 0
    for lat, lon in points:
        la, lo = round(lat * SCALE), round(lon * SCALE)
        for d in (la - plat, lo - plon):
            z = d * 2 if d >= 0 else -d * 2 - 1
            while z >= 0x80:
                out.append(z & 0x7F | 0x80)
                z >>= 7
            out.append(z)
        plat, plon = la, lo
    return bytes(out)


def decode(blob: bytes) -> list[tuple[float, float]]:
    vals, z, shift = [], 0, 0
    for b in blob:
        z |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            vals.append(z // 2 if z % 2 == 0 else -(z + 1) // 2)
            z = shift = 0
    pts, la, lo = [], 0, 0
    for i in range(0, len(vals) - 1, 2):
        la += vals[i]
        lo += vals[i + 1]
        pts.append((la / SCALE, lo / SCALE))
    return pts


def main():
    import osmium

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--extract-timestamp", default="", help="replication timestamp of the source extract (ISO 8601)")
    ap.add_argument("--summary", help="append a Markdown summary (release notes)")
    a = ap.parse_args()

    tmp = a.output + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.executescript("""
        create table roads (id integer primary key, way integer not null, cls text not null, status text not null,
                            surface text, ref text, name text, geom blob not null);
        create virtual table roads_rtree using rtree (id, min_lat, max_lat, min_lon, max_lon);
        create table meta (key text primary key, value text not null);
    """)
    t0, rows, seen = time.time(), 0, 0
    box = [90.0, 180.0, -90.0, -180.0]
    fp = osmium.FileProcessor(a.input).with_locations().with_filter(osmium.filter.KeyFilter("highway"))
    for obj in fp:
        if not obj.is_way():
            continue
        tags = {k: obj.tags[k] for k in ("highway", "surface", "ref", "name") if k in obj.tags}
        if tags.get("highway") in CLASSES or tags.get("highway") in MINOR:
            seen += 1
        status = classify(tags)
        if not status:
            continue
        pts = [(n.location.lat, n.location.lon) for n in obj.nodes if n.location.valid()]
        if len(pts) < 2:
            continue
        la, lo = [p[0] for p in pts], [p[1] for p in pts]
        bb = (min(la), max(la), min(lo), max(lo))
        box = [min(box[0], bb[0]), min(box[1], bb[2]), max(box[2], bb[1]), max(box[3], bb[3])]
        rid = db.execute("insert into roads (way, cls, status, surface, ref, name, geom) values (?,?,?,?,?,?,?)",
                         (obj.id, tags["highway"], status, tags.get("surface"), tags.get("ref"), tags.get("name"),
                          encode(pts))).lastrowid
        db.execute("insert into roads_rtree values (?,?,?,?,?)", (rid, *bb))
        rows += 1

    counts = dict(db.execute("select status || '/' || cls, count(*) from roads group by 1 order by 1").fetchall())
    db.executemany("insert into meta values (?,?)", {
        "schema_version": SCHEMA_VERSION,
        "extract_timestamp": a.extract_timestamp,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": os.path.basename(a.input),
        "license": "Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright)",
        "classes_unknown": json.dumps(sorted(CLASSES)),
        "counts": json.dumps(counts),
        "bbox": json.dumps([round(x, 4) for x in box]) if rows else "",   # [s, w, n, e]
    }.items())
    db.commit()
    db.execute("vacuum")
    db.close()
    os.replace(tmp, a.output)

    size = os.path.getsize(a.output) / 1e6
    print(f"{rows} of {seen} ways in {time.time() - t0:.0f} s, {size:.1f} MB", file=sys.stderr)
    for k, n in counts.items():
        print(f"  {k:<28} {n}", file=sys.stderr)
    if a.summary:
        tot = {s: sum(n for k, n in counts.items() if k.startswith(s)) for s in ("unpaved", "unknown")}
        with open(a.summary, "a") as f:
            f.write(f"\nRoad surface (`osm_roads.sqlite`): {tot['unpaved']} unpaved ways and {tot['unknown']} ways "
                    f"without a clear surface tag, {size:.1f} MB (uncompressed).\n")


if __name__ == "__main__":
    main()

# moto-trip-data

Weekly SQLite extract of road-trip points of interest in Brazil, built from
[OpenStreetMap](https://www.openstreetmap.org/) data published by [Geofabrik](https://download.geofabrik.de/).

It exists so that route tools can look up fuel stations, restaurants, lodging, viewpoints, attractions,
motorcycle shops, parking and toll plazas along a route locally, without querying public Overpass servers.

## Download

Each [release](../../releases) has:

- `osm_pois.sqlite.gz`: the database (gzip)
- `osm_pois.sqlite.gz.sha256`: its SHA-256
- `osm_roads.sqlite.gz` and `osm_roads.sqlite.gz.sha256`: roads that are not known to be paved (see below)

The latest one is always at `releases/latest`. The four most recent releases are kept.

## Contents

| table | what |
|---|---|
| `pois` | one row per (OSM object, category): `ref` (`node/1`, `way/2`, `relation/3`), `cat`, `name`, `lat`, `lon`, `tags` (JSON) |
| `pois_rtree` | R*Tree spatial index, `rowid = pois.id` |
| `pois_fts` | FTS5 index on names (accents removed), `rowid = pois.id` |
| `meta` | `extract_timestamp`, `built_at`, `counts`, `license`, `schema_version` |

Categories and OSM tags:

| cat | tags |
|---|---|
| `fuel` | `amenity=fuel` |
| `food` | `amenity=restaurant\|cafe\|fast_food` |
| `lodging` | `tourism=hotel\|guest_house\|motel\|chalet\|hostel\|apartment` |
| `viewpoint` | `tourism=viewpoint` |
| `attraction` | `tourism=attraction\|viewpoint\|museum\|artwork` |
| `moto` | `shop=motorcycle\|motorcycle_repair\|tyres` |
| `parking` | `amenity=parking` |
| `toll` | `barrier=toll_booth`, `highway=toll_gantry` |

Ways and relations are reduced to the centre of their bounding box.

Example (points within a box, by category):

```sql
select p.ref, p.name, p.lat, p.lon
from pois_rtree r join pois p on p.id = r.id
where r.min_lat >= -25.6 and r.max_lat <= -25.3 and r.min_lon >= -49.4 and r.max_lon <= -49.1
  and p.cat = 'fuel';
```

## Road surface (`osm_roads.sqlite`)

Roads that are not known to be paved, with their geometry, to find dirt stretches along a route.

| table | what |
|---|---|
| `roads` | one row per way: `way` (OSM id), `cls` (`highway` value), `status`, `surface`, `ref`, `name`, `geom` |
| `roads_rtree` | R*Tree spatial index, `rowid = roads.id` |
| `meta` | `extract_timestamp`, `built_at`, `counts`, `classes_unknown`, `license`, `schema_version` |

- `status = unpaved`: the `surface` tag is an unpaved one (main roads, `unclassified` and `residential`).
- `status = unknown`: no `surface` tag, or an unclear value (main roads and `unclassified` only). It is **not** paved.
- No row: tagged as paved, or a class this file does not cover (`service`, `track`, residential streets without the tag).
- `geom`: zigzag varints of the deltas of latitude and longitude times 1e5 (`decode()` in `build_osm_roads.py`).

## Build

`.github/workflows/osm-pois.yml` runs weekly: it downloads the Brazil extract, keeps only the tags above with
`osmium tags-filter` and runs `build_osm_pois.py` and `build_osm_roads.py` (require [pyosmium](https://pypi.org/project/osmium/)).

## License

- Code: MIT (see `LICENSE`).
- Data: © OpenStreetMap contributors, available under the
  [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/). Any use must credit
  OpenStreetMap; see <https://www.openstreetmap.org/copyright>.

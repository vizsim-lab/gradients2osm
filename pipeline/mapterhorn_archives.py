"""
Listet die Mapterhorn-Archive, die einen Ausschnitt in einer Zoomstufe abdecken.

Mapterhorn speichert z0–12 in planet.pmtiles und z13+ in Teilarchiven pro
z6-Kachel (6-{x}-{y}.pmtiles). Für `pmtiles extract` braucht man je Archiv
einen eigenen Aufruf – dieses Skript liefert die Namen und die bbox.

    uv run python pipeline/mapterhorn_archives.py --pbf input/berlin.osm.pbf --zoom 14
    uv run python pipeline/mapterhorn_archives.py --bbox 5.86,47.27,15.05,55.06 --zoom 14 --json

Mit --pbf wird die bbox aus dem PBF-Header gelesen (Geofabrik setzt sie immer)
und um --buffer-deg erweitert.
"""

from __future__ import annotations

import argparse
import json
import math


def tile_xy(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    lat = max(min(lat, 85.05112878), -85.05112878)
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def archives_for(bbox: tuple[float, float, float, float], zoom: int) -> list[str]:
    if zoom <= 12:
        return ["planet.pmtiles"]
    west, south, east, north = bbox
    x0, y0 = tile_xy(west, north, 6)
    x1, y1 = tile_xy(east, south, 6)
    return [f"6-{x}-{y}.pmtiles" for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def pbf_bbox(path: str) -> tuple[float, float, float, float]:
    import osmium

    reader = osmium.io.Reader(path, osmium.osm.osm_entity_bits.NOTHING)
    box = reader.header().box()
    reader.close()
    if box.valid():
        return (box.bottom_left.lon, box.bottom_left.lat, box.top_right.lon, box.top_right.lat)
    # Kein Header-Rechteck (z. B. selbst erzeugte PBFs): über alle Knoten bestimmen
    lons, lats = [], []
    for obj in osmium.FileProcessor(path, osmium.osm.NODE):
        if obj.location.valid():
            lons.append(obj.location.lon)
            lats.append(obj.location.lat)
    if not lons:
        raise SystemExit(f"{path} enthält keine Knoten mit Koordinaten")
    return (min(lons), min(lats), max(lons), max(lats))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--bbox", help="W,S,O,N in Grad")
    src.add_argument("--pbf", help="bbox aus dem Header dieses PBF lesen")
    p.add_argument("--zoom", type=int, default=14)
    p.add_argument("--buffer-deg", type=float, default=0.01, help="Puffer um die bbox (Default 0.01°)")
    p.add_argument("--json", action="store_true", help='Ausgabe als {"bbox": "...", "archives": [...]}')
    args = p.parse_args()

    if args.pbf:
        bbox = pbf_bbox(args.pbf)
    else:
        bbox = tuple(float(v) for v in args.bbox.split(","))
        if len(bbox) != 4:
            raise SystemExit("--bbox erwartet W,S,O,N")
    b = args.buffer_deg
    bbox = (bbox[0] - b, bbox[1] - b, bbox[2] + b, bbox[3] + b)
    names = archives_for(bbox, args.zoom)
    bbox_str = ",".join(f"{v:.5f}" for v in bbox)
    if args.json:
        print(json.dumps({"bbox": bbox_str, "archives": names}))
    else:
        print(bbox_str)
        print("\n".join(names))


if __name__ == "__main__":
    main()

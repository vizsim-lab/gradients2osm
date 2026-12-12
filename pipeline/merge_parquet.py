"""
Führt die GeoParquet-Dateien mehrerer Regionen zusammen und entfernt doppelte
Ways (Geofabrik-Extrakte enthalten grenzüberschreitende Ways vollständig, sie
stehen also in beiden Nachbarländern).

    uv run python pipeline/merge_parquet.py parts/*.parquet -o output/deutschland.parquet

Liest dateiweise in Row-Groups, merkt sich nur die osm_ids.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("inputs", nargs="+", type=Path)
    p.add_argument("-o", "--output", required=True, type=Path)
    args = p.parse_args()

    seen: set[int] = set()
    writer = None
    bbox = [np.inf, np.inf, -np.inf, -np.inf]
    total = kept = 0
    geo_meta = None
    for path in sorted(args.inputs):
        pf = pq.ParquetFile(path)
        meta = pf.metadata.metadata or {}
        if b"geo" in meta:
            geo = json.loads(meta[b"geo"])
            geo_meta = geo_meta or geo
            gb = geo["columns"]["geometry"].get("bbox")
            if gb:
                bbox = [min(bbox[0], gb[0]), min(bbox[1], gb[1]), max(bbox[2], gb[2]), max(bbox[3], gb[3])]
        for i in range(pf.num_row_groups):
            table = pf.read_row_group(i)
            ids = table.column("osm_id").to_numpy()
            mask = np.fromiter((int(v) not in seen for v in ids), dtype=bool, count=len(ids))
            # Duplikate innerhalb derselben Gruppe gibt es nicht (ein Way je PBF)
            seen.update(int(v) for v in ids[mask])
            total += len(ids)
            kept += int(mask.sum())
            table = table.filter(pa.array(mask))
            if writer is None:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                writer = pq.ParquetWriter(args.output, table.schema.remove_metadata(), compression="zstd")
            writer.write_table(table.replace_schema_metadata(None))
    if writer is None:
        raise SystemExit("Keine Eingabedaten")
    geo = geo_meta or {"version": "1.1.0", "primary_column": "geometry",
                       "columns": {"geometry": {"encoding": "WKB", "geometry_types": ["LineString"]}}}
    if np.isfinite(bbox[0]):
        geo["columns"]["geometry"]["bbox"] = [float(v) for v in bbox]
    writer.add_key_value_metadata({"geo": json.dumps(geo)})
    writer.close()
    print(f"{kept:,} von {total:,} Ways übernommen ({total - kept:,} Duplikate) → {args.output}")


if __name__ == "__main__":
    main()

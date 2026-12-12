"""
Streamende GeoParquet-Ausgabe (WKB, GeoParquet 1.1) für way_gradients.py.

Schreibt in Batches, statt alle Ways im Speicher zu sammeln. manby liest
GeoParquet direkt, QGIS (GDAL ≥ 3.8) ebenfalls.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely


def lines_from_coords(coords: list[np.ndarray]) -> np.ndarray:
    """LineStrings aus einer Liste unterschiedlich langer (n, 2)-Arrays."""
    counts = np.fromiter((len(c) for c in coords), dtype=np.int64, count=len(coords))
    flat = np.concatenate(coords)
    return shapely.linestrings(flat, indices=np.repeat(np.arange(len(coords)), counts))


def simplify_lines(geoms: np.ndarray, tolerance_m: float) -> np.ndarray:
    """Douglas-Peucker in Web Mercator (Toleranz in Metern), zurück nach WGS84."""
    if tolerance_m <= 0 or len(geoms) == 0:
        return geoms
    from pyproj import Transformer

    fwd = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    inv = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)

    def _fwd(c):
        x, y = fwd.transform(c[:, 0], c[:, 1])
        return np.column_stack([x, y])

    def _inv(c):
        x, y = inv.transform(c[:, 0], c[:, 1])
        return np.column_stack([x, y])

    merc = shapely.transform(geoms, _fwd)
    simple = shapely.simplify(merc, tolerance_m, preserve_topology=False)
    return shapely.transform(simple, _inv)


class GeoParquetWriter:
    """Sammelt Zeilen und schreibt sie batchweise; Geometrie als WKB-LineString."""

    def __init__(
        self,
        path: Path,
        schema_fields: list[tuple[str, pa.DataType]],
        batch_size: int = 50_000,
        simplify_m: float = 0.0,
    ) -> None:
        self.path = Path(path)
        self.fields = schema_fields
        self.schema = pa.schema([pa.field(n, t) for n, t in schema_fields] + [pa.field("geometry", pa.binary())])
        self.batch_size = batch_size
        self.simplify_m = simplify_m
        self._rows: list[dict] = []
        self._coords: list[np.ndarray] = []
        self._bbox = [np.inf, np.inf, -np.inf, -np.inf]
        self._writer = pq.ParquetWriter(self.path, self.schema, compression="zstd")
        self.count = 0

    def add(self, row: dict, coords: np.ndarray) -> None:
        self._rows.append(row)
        self._coords.append(coords)
        if len(self._rows) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        if not self._rows:
            return
        geoms = simplify_lines(lines_from_coords(self._coords), self.simplify_m)
        bounds = shapely.total_bounds(geoms)
        self._bbox = [min(self._bbox[0], bounds[0]), min(self._bbox[1], bounds[1]),
                      max(self._bbox[2], bounds[2]), max(self._bbox[3], bounds[3])]
        arrays = []
        for name, typ in self.fields:
            arrays.append(pa.array([r.get(name) for r in self._rows], type=typ))
        arrays.append(pa.array(shapely.to_wkb(geoms), type=pa.binary()))
        self._writer.write_table(pa.Table.from_arrays(arrays, schema=self.schema))
        self.count += len(self._rows)
        self._rows.clear()
        self._coords.clear()

    def close(self) -> None:
        self.flush()
        geo = {
            "version": "1.1.0",
            "primary_column": "geometry",
            "columns": {
                "geometry": {
                    "encoding": "WKB",
                    "geometry_types": ["LineString"],
                    **({"bbox": [float(v) for v in self._bbox]} if self.count else {}),
                }
            },
        }
        self._writer.add_key_value_metadata({"geo": json.dumps(geo)})
        self._writer.close()

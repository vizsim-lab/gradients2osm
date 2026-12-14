"""
Höhenquellen für way_gradients.py.

Zwei Implementierungen mit derselben Schnittstelle (``crs`` +
``sample_points(xs, ys)``):

- ``GeoTiffDem``: beliebiges GeoTIFF (z. B. Sonny DTM), gelesen über rasterio,
  bilinear oder nearest.
- ``MapterhornDem``: Terrarium-kodierte PMTiles im Mapterhorn-Layout
  (``planet.pmtiles`` für z0–12, ``6-{x}-{y}.pmtiles`` für z13+), lokal oder
  per HTTP-Range-Requests – also direkt von Mapterhorn oder aus einem eigenen
  Mirror (z. B. einem Backblaze-B2-Bucket).

``open_dem(spec, ...)`` wählt anhand der Angabe:

    input/dtm.tif                      → GeoTiffDem
    mapterhorn                         → MapterhornDem(https://download.mapterhorn.com/)
    mapterhorn:https://host/prefix/    → MapterhornDem mit Mirror-Basis-URL
    mapterhorn:input/dem/              → MapterhornDem mit lokalem Ordner
    input/berlin.pmtiles (oder URL)    → MapterhornDem mit genau diesem Archiv

Hinweis zur Mapterhorn-Auflösung: Die Höhen sind je Zoomstufe gerundet
(z13: 25 cm, z14: 12,5 cm, z15: 6,25 cm). Für Steigungen ist z14 der
empfohlene Standard.
"""

from __future__ import annotations

import gzip
import io
import math
import mmap
import os
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

DEFAULT_MAPTERHORN_BASE = "https://download.mapterhorn.com/"
DEFAULT_DEM_ZOOM = 14
DEFAULT_TILE_CACHE = 768  # dekodierte 512er-Kacheln à 1 MiB


class DemSource(Protocol):
    """Gemeinsame Schnittstelle aller Höhenquellen."""

    crs: str

    def sample_points(self, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
        """Höhen in Metern an (xs, ys) im CRS ``self.crs``; NaN ohne Daten."""
        ...

    def describe(self) -> str: ...

    def close(self) -> None: ...


# ---------------------------------------------------------------------------
# GeoTIFF
# ---------------------------------------------------------------------------


def sample_heights(dem, xs: np.ndarray, ys: np.ndarray, method: str = "bilinear") -> np.ndarray:
    """
    Samplet Höhen aus einem rasterio-Dataset an den Punkten (xs, ys) im DEM-CRS.

    method="nearest": entspricht rasterio.sample() — jeder Punkt snappt zum
        nächsten Pixel-Mittelpunkt.
    method="bilinear": liest ein Fenster um die Punkte und interpoliert aus den
        4 umliegenden Pixeln. NoData-Ecken bekommen Gewicht 0; sind alle 4
        Ecken NoData, kommt NaN raus. Punkte außerhalb des DEM ergeben NaN.
    """
    from rasterio.windows import Window

    if method == "nearest":
        return np.array([v[0] for v in dem.sample(list(zip(xs, ys, strict=True)))], dtype=float)
    if method != "bilinear":
        raise ValueError(f"Unbekannte Sample-Methode: {method!r}")

    inv = ~dem.transform
    cols, rows = inv * (np.asarray(xs, dtype=float), np.asarray(ys, dtype=float))
    cols = np.asarray(cols, dtype=float) - 0.5  # Pixelmittelpunkte
    rows = np.asarray(rows, dtype=float) - 0.5

    n = len(cols)
    if n == 0:
        return np.array([], dtype=float)

    col_min = max(0, int(np.floor(np.nanmin(cols))) - 1)
    row_min = max(0, int(np.floor(np.nanmin(rows))) - 1)
    col_max = min(dem.width, int(np.ceil(np.nanmax(cols))) + 2)
    row_max = min(dem.height, int(np.ceil(np.nanmax(rows))) + 2)
    if col_max <= col_min or row_max <= row_min:
        return np.full(n, np.nan)

    window = Window(col_min, row_min, col_max - col_min, row_max - row_min)
    arr = dem.read(1, window=window).astype(float)
    if dem.nodata is not None:
        arr[arr == dem.nodata] = np.nan

    cols_w = cols - col_min
    rows_w = rows - row_min
    col0 = np.floor(cols_w).astype(int)
    row0 = np.floor(rows_w).astype(int)
    fx = cols_w - col0
    fy = rows_w - row0
    return _bilinear_gather(arr, row0, col0, fy, fx)


def _bilinear_gather(arr, row0, col0, fy, fx) -> np.ndarray:
    h, w = arr.shape
    out_of_range = (col0 < -1) | (row0 < -1) | (col0 > w - 1) | (row0 > h - 1)
    r0 = np.clip(row0, 0, h - 1)
    r1 = np.clip(row0 + 1, 0, h - 1)
    c0 = np.clip(col0, 0, w - 1)
    c1 = np.clip(col0 + 1, 0, w - 1)
    values = np.stack([arr[r0, c0], arr[r0, c1], arr[r1, c0], arr[r1, c1]])
    weights = np.stack([(1 - fx) * (1 - fy), fx * (1 - fy), (1 - fx) * fy, fx * fy])
    valid = np.isfinite(values)
    wsum = np.where(valid, weights, 0.0).sum(axis=0)
    wval = np.where(valid, values * weights, 0.0).sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(wsum > 0, wval / wsum, np.nan)
    out[out_of_range] = np.nan
    return out


class GeoTiffDem:
    """GeoTIFF über rasterio (z. B. Sonny DTM 20 m)."""

    def __init__(self, path: str | Path, method: str = "bilinear") -> None:
        import rasterio

        self.path = str(path)
        self.method = method
        self._ds = rasterio.open(self.path)
        self.crs = self._ds.crs.to_string() if self._ds.crs else "EPSG:4326"

    @classmethod
    def from_dataset(cls, ds, method: str = "bilinear") -> "GeoTiffDem":
        obj = cls.__new__(cls)
        obj.path = getattr(ds, "name", "<dataset>")
        obj.method = method
        obj._ds = ds
        obj.crs = ds.crs.to_string() if ds.crs else "EPSG:4326"
        return obj

    def sample_points(self, xs, ys) -> np.ndarray:
        return sample_heights(self._ds, np.asarray(xs), np.asarray(ys), self.method)

    def describe(self) -> str:
        return f"GeoTIFF {self.path} (CRS {self.crs}, NoData {self._ds.nodata}, {self.method})"

    def close(self) -> None:
        self._ds.close()


# ---------------------------------------------------------------------------
# PMTiles (minimaler Reader mit Verzeichnis-Cache)
# ---------------------------------------------------------------------------


def _read_varint(buf: io.BytesIO) -> int:
    shift = result = 0
    while True:
        b = buf.read(1)
        if not b:
            raise EOFError("Varint außerhalb des Puffers")
        byte = b[0]
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result
        shift += 7


def _decompress(data: bytes, compression: int) -> bytes:
    if compression in (0, 1):  # unknown/none
        return data
    if compression == 2:
        return gzip.decompress(data)
    raise NotImplementedError(f"PMTiles-Kompression {compression} wird nicht unterstützt")


def _parse_directory(data: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    buf = io.BytesIO(data)
    n = _read_varint(buf)
    tile_ids = np.empty(n, dtype=np.int64)
    run_lengths = np.empty(n, dtype=np.int64)
    lengths = np.empty(n, dtype=np.int64)
    offsets = np.empty(n, dtype=np.int64)
    last = 0
    for i in range(n):
        last += _read_varint(buf)
        tile_ids[i] = last
    for i in range(n):
        run_lengths[i] = _read_varint(buf)
    for i in range(n):
        lengths[i] = _read_varint(buf)
    for i in range(n):
        v = _read_varint(buf)
        offsets[i] = offsets[i - 1] + lengths[i - 1] if (v == 0 and i > 0) else v - 1
    return tile_ids, run_lengths, lengths, offsets


def zxy_to_tileid(z: int, x: int, y: int) -> int:
    from pmtiles.tile import zxy_to_tileid as _z

    return _z(z, x, y)


class PmtilesArchive:
    """Liest Kacheln aus einem PMTiles-v3-Archiv; Header und Verzeichnisse werden gecacht."""

    def __init__(self, get_bytes: Callable[[int, int], bytes], name: str) -> None:
        from pmtiles.tile import deserialize_header

        self.name = name
        self._get = get_bytes
        head = get_bytes(0, 16384)  # Header + (meist) komplettes Root-Verzeichnis
        self.header = deserialize_header(head[:127])
        self._head = head
        self._dirs: OrderedDict[tuple[int, int], tuple] = OrderedDict()
        self.min_zoom = self.header["min_zoom"]
        self.max_zoom = self.header["max_zoom"]

    def _directory(self, offset: int, length: int):
        key = (offset, length)
        hit = self._dirs.get(key)
        if hit is not None:
            self._dirs.move_to_end(key)
            return hit
        if offset + length <= len(self._head):
            raw = self._head[offset : offset + length]
        else:
            raw = self._get(offset, length)
        parsed = _parse_directory(_decompress(raw, self.header["internal_compression"].value
                                              if hasattr(self.header["internal_compression"], "value")
                                              else self.header["internal_compression"]))
        self._dirs[key] = parsed
        if len(self._dirs) > 512:
            self._dirs.popitem(last=False)
        return parsed

    def get_tile(self, z: int, x: int, y: int) -> bytes | None:
        if z < self.min_zoom or z > self.max_zoom:
            return None
        tile_id = zxy_to_tileid(z, x, y)
        offset = self.header["root_offset"]
        length = self.header["root_length"]
        for _depth in range(4):
            ids, runs, lens, offs = self._directory(offset, length)
            i = int(np.searchsorted(ids, tile_id, side="right")) - 1
            if i < 0:
                return None
            if runs[i] == 0:  # Verweis auf Leaf-Verzeichnis
                offset = self.header["leaf_directory_offset"] + int(offs[i])
                length = int(lens[i])
                continue
            if tile_id - ids[i] < runs[i]:
                data = self._get(self.header["tile_data_offset"] + int(offs[i]), int(lens[i]))
                tc = self.header["tile_compression"]
                tc = tc.value if hasattr(tc, "value") else tc
                return _decompress(data, tc) if tc == 2 else data
            return None
        return None


def _local_source(path: Path) -> Callable[[int, int], bytes]:
    fh = open(path, "rb")
    mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)

    def get_bytes(offset: int, length: int) -> bytes:
        return mm[offset : offset + length]

    return get_bytes


class _HttpSource:
    """Range-Requests mit Keep-Alive und Retries (Mapterhorn, B2, Cloudflare …)."""

    _session = None

    def __init__(self, url: str) -> None:
        self.url = url
        if _HttpSource._session is None:
            import requests
            from requests.adapters import HTTPAdapter
            from urllib3.util.retry import Retry

            s = requests.Session()
            retry = Retry(total=6, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504),
                          allowed_methods=frozenset({"GET"}))
            s.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
            s.mount("http://", HTTPAdapter(max_retries=retry, pool_maxsize=16))
            s.headers["User-Agent"] = "gradients2osm (+https://github.com/vizsim-lab/gradients2osm)"
            _HttpSource._session = s
        self.session = _HttpSource._session

    def exists(self) -> bool:
        r = self.session.get(self.url, headers={"Range": "bytes=0-6"}, timeout=60)
        if r.status_code in (403, 404):
            return False
        r.raise_for_status()
        return r.content[:7] == b"PMTiles"

    def __call__(self, offset: int, length: int) -> bytes:
        r = self.session.get(self.url, headers={"Range": f"bytes={offset}-{offset + length - 1}"}, timeout=120)
        r.raise_for_status()
        if r.status_code == 200:  # Server ignoriert Range
            return r.content[offset : offset + length]
        return r.content


def decode_terrarium(png_or_webp: bytes) -> np.ndarray:
    """Dekodiert eine Terrarium-Kachel (WebP/PNG) zu Höhen in Metern (float32)."""
    from PIL import Image

    with Image.open(io.BytesIO(png_or_webp)) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.float64)
    elev = rgb[..., 0] * 256.0 + rgb[..., 1] + rgb[..., 2] / 256.0 - 32768.0
    return elev.astype(np.float32)


def lonlat_to_global_pixel(lons, lats, z: int, tile_size: int) -> tuple[np.ndarray, np.ndarray]:
    """Web-Mercator-Pixelkoordinaten (Ursprung oben links, Pixelmitte = +0,5)."""
    lons = np.asarray(lons, dtype=float)
    lats = np.clip(np.asarray(lats, dtype=float), -85.05112878, 85.05112878)
    scale = (2 ** z) * tile_size
    gx = (lons + 180.0) / 360.0 * scale
    gy = (1.0 - np.arcsinh(np.tan(np.radians(lats))) / math.pi) / 2.0 * scale
    return gx, gy


class MapterhornDem:
    """Terrarium-PMTiles im Mapterhorn-Layout, bilinear gesampelt."""

    crs = "EPSG:4326"

    def __init__(
        self,
        location: str,
        zoom: int = DEFAULT_DEM_ZOOM,
        cache_tiles: int = DEFAULT_TILE_CACHE,
        min_zoom: int = 12,
        tile_size: int = 512,
    ) -> None:
        self.location = location
        self.zoom = int(zoom)
        self.min_zoom = min(int(min_zoom), self.zoom)
        self.tile_size = tile_size
        self.cache_tiles = cache_tiles
        self.single = location.endswith(".pmtiles")
        self.is_remote = location.startswith(("http://", "https://"))
        if not self.single and not location.endswith("/"):
            self.location = location + "/"
        self._archives: dict[str, PmtilesArchive | None] = {}
        self._tiles: OrderedDict[tuple[int, int, int], np.ndarray | None] = OrderedDict()
        self.stats = {"tiles_decoded": 0, "tiles_missing": 0, "fallback_points": 0}

    # -- Archive ---------------------------------------------------------
    def _archive_name(self, z: int, x: int, y: int) -> str:
        if self.single:
            return self.location
        if z <= 12:
            return "planet.pmtiles"
        shift = z - 6
        return f"6-{x >> shift}-{y >> shift}.pmtiles"

    def _archive(self, name: str) -> PmtilesArchive | None:
        if name in self._archives:
            return self._archives[name]
        archive = None
        target = name if self.single else self.location + name
        if self.is_remote:
            src = _HttpSource(target)
            if src.exists():
                archive = PmtilesArchive(src, target)
        else:
            path = Path(target)
            if path.exists():
                archive = PmtilesArchive(_local_source(path), str(path))
        self._archives[name] = archive
        return archive

    def _tile(self, z: int, x: int, y: int) -> np.ndarray | None:
        key = (z, x, y)
        if key in self._tiles:
            self._tiles.move_to_end(key)
            return self._tiles[key]
        archive = self._archive(self._archive_name(z, x, y))
        arr = None
        if archive is not None:
            data = archive.get_tile(z, x, y)
            if data is not None:
                arr = decode_terrarium(data)
                if arr.shape != (self.tile_size, self.tile_size):
                    raise ValueError(
                        f"Kachelgröße {arr.shape} passt nicht zu tile_size={self.tile_size}"
                    )
                self.stats["tiles_decoded"] += 1
        if arr is None:
            self.stats["tiles_missing"] += 1
        self._tiles[key] = arr
        if len(self._tiles) > self.cache_tiles:
            self._tiles.popitem(last=False)
        return arr

    # -- Sampling --------------------------------------------------------
    def _sample_at_zoom(self, lons: np.ndarray, lats: np.ndarray, z: int) -> np.ndarray:
        ts = self.tile_size
        gx, gy = lonlat_to_global_pixel(lons, lats, z, ts)
        u = gx - 0.5
        v = gy - 0.5
        x0 = np.floor(u).astype(np.int64)
        y0 = np.floor(v).astype(np.int64)
        fx = u - x0
        fy = v - y0
        max_px = (2 ** z) * ts - 1
        corners_x = np.clip(np.stack([x0, x0 + 1, x0, x0 + 1]), 0, max_px)
        corners_y = np.clip(np.stack([y0, y0, y0 + 1, y0 + 1]), 0, max_px)
        values = np.full(corners_x.shape, np.nan, dtype=np.float64)
        tx = corners_x // ts
        ty = corners_y // ts
        keys = tx * (2 ** z) + ty
        if keys.size and keys.min() == keys.max():  # häufigster Fall: eine Kachel
            key = int(keys.flat[0])
            tile = self._tile(z, key // (2 ** z), key % (2 ** z))
            if tile is not None:
                values = tile[corners_y % ts, corners_x % ts].astype(np.float64)
        else:
            for key in np.unique(keys):
                sel = keys == key
                tile = self._tile(z, int(key // (2 ** z)), int(key % (2 ** z)))
                if tile is None:
                    continue
                values[sel] = tile[corners_y[sel] % ts, corners_x[sel] % ts]
        weights = np.stack([(1 - fx) * (1 - fy), fx * (1 - fy), (1 - fx) * fy, fx * fy])
        valid = np.isfinite(values)
        wsum = np.where(valid, weights, 0.0).sum(axis=0)
        wval = np.where(valid, values * weights, 0.0).sum(axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(wsum > 0.999, wval / wsum, np.nan)

    def sample_points(self, xs, ys) -> np.ndarray:
        lons = np.asarray(xs, dtype=float)
        lats = np.asarray(ys, dtype=float)
        out = self._sample_at_zoom(lons, lats, self.zoom)
        z = self.zoom
        while z > self.min_zoom and np.isnan(out).any():
            z -= 1
            missing = np.isnan(out)
            out[missing] = self._sample_at_zoom(lons[missing], lats[missing], z)
            self.stats["fallback_points"] += int(missing.sum())
        return out

    def describe(self) -> str:
        where = self.location if self.single else f"{self.location} (planet + 6-x-y)"
        return f"Mapterhorn-Terrarium {where}, z{self.zoom}, bilinear"

    def close(self) -> None:
        self._tiles.clear()
        self._archives.clear()


# ---------------------------------------------------------------------------
# Auswahl
# ---------------------------------------------------------------------------


def open_dem(
    spec: str,
    zoom: int = DEFAULT_DEM_ZOOM,
    sample_method: str = "bilinear",
    cache_tiles: int = DEFAULT_TILE_CACHE,
) -> DemSource:
    spec = str(spec)
    if spec == "mapterhorn":
        return MapterhornDem(DEFAULT_MAPTERHORN_BASE, zoom=zoom, cache_tiles=cache_tiles)
    if spec.startswith("mapterhorn:"):
        return MapterhornDem(spec[len("mapterhorn:"):], zoom=zoom, cache_tiles=cache_tiles)
    if spec.endswith(".pmtiles"):
        return MapterhornDem(spec, zoom=zoom, cache_tiles=cache_tiles)
    if sample_method not in ("bilinear", "nearest"):
        raise ValueError(f"Unbekannte Sample-Methode: {sample_method!r}")
    if not os.path.exists(spec):
        raise FileNotFoundError(f"DEM nicht gefunden: {spec}")
    return GeoTiffDem(spec, method=sample_method)

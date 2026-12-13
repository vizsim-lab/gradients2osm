"""
Berechnet pro OSM-Way Steigungs-Metriken sowie Elevation Gain/Loss aus einem
Höhenmodell: GeoTIFF (z. B. Sonny DTM) oder Mapterhorn-Terrarium-PMTiles.

Klassische Gradient-Spalten (vergleichbar mit früheren Runs):
- gradient_abs_avg_pct: längengewichtetes Mittel über |dh|/dl pro Segment.
- gradient_smooth_pct: gleiche Methode auf Savitzky-Golay-geglättetem Profil
  (Fenster in Samples auf den OSM-Knoten).
- gradient_endpoint_pct: |h_letzter_valid - h_erster_valid| / länge.
- grade_endpoint_net_pct: dasselbe mit Vorzeichen in Way-Richtung, wie MATSims
  gradient aus den Höhen der Linkknoten.

Whittaker-Variante (neu, siehe profile_smoothing.py):
- Profil gleichmäßig alle --wh-spacing-m Meter abgetastet, Glättungslänge in
  Metern (--wh-cutoff-m), Lücken/Brückenanschlüsse mit Gewicht 0.
- gradient_wh_pct, grade_wh_net_pct (mit Vorzeichen in Way-Richtung),
  max_grade_wh_pct (steilste --wh-max-window-m Meter), elevation_gain/loss_wh_m
  (mit Hysterese), noise_rms_m (Streuung des Rohprofils um die Glättung).
- Brücken/Tunnel/überdeckte Ways bekommen interpolierte Werte zwischen den
  Anschluss-Ways statt 0 (siehe bridges.py).
- grade_uncert_pct: Unsicherheit der robusten Steigung in Prozentpunkten aus
  Querempfindlichkeit (Profile --uncert-lateral-m links/rechts versetzt,
  Anteil in uncert_lateral_pct), Profilstreuung und Länge.

Steigungs-Klassen-Anteile (slope_1..4_{fwd,bwd}_pct) werden wie bisher auf
dem Savitzky-Golay-Profil berechnet.

Ablauf: Pass 1 zählt Ways und sammelt Endknoten entkoppelter Ways, Pass 2
sammelt die Geometrien, danach werden die Ways räumlich sortiert berechnet
(wichtig für den Kachel-Cache der PMTiles-Höhenquelle) und am Ende die
Brücken/Tunnel interpoliert. Ausgabe: CSV, optional GeoParquet (streamend)
und FlatGeobuf (im Speicher gesammelt).

Das Rechnen pro Way (Abtasten, Glätten, Kennzahlen) und das Verankern kurzer
Ways verteilt --workers auf mehrere Prozesse, in räumlich zusammenhängenden
Blöcken. Die Ergebnisse kommen in der ursprünglichen Reihenfolge zurück und
sind bitgleich zum Lauf mit einem Prozess.

Aufruf (Mapterhorn, z14):
    uv run python way_gradients.py \
        --pbf input/berlin-highways.osm.pbf \
        --dem mapterhorn --dem-zoom 14 \
        --out output/berlin_gradients.csv \
        --out-parquet output/berlin_gradients.parquet

Aufruf (GeoTIFF wie bisher):
    uv run python way_gradients.py \
        --pbf input/saarland-260122-highways.osm.pbf \
        --dem "input/DTM Germany 20m v3b by Sonny.tif" \
        --out output/saarland_gradients.csv
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import logging
import math
import multiprocessing
import time
import os
import sys
from collections import defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import osmium
import pyarrow as pa
from pyproj import Transformer
from tqdm import tqdm

from bridges import harmonic_interpolation, split_edges
from dem_sources import (
    DEFAULT_DEM_ZOOM,
    DEFAULT_TILE_CACHE,
    GeoTiffDem,
    MapterhornDem,
    open_dem,
    sample_heights,  # noqa: F401  (Re-Export für bestehende Skripte)
)
from network_smoothing import (
    MERGE_TOL_M,
    NetworkGraph,
    TrendGrid,
    WayProfile,
    parse_variant,
    per_way_variant,
    plan_tiles,
    profile_metrics,
    solve_network,
    valhalla_structure_metrics,
    valhalla_way_metrics,
    variant_columns,
)
from underpasses import DEFAULT_BUFFER_M as DEFAULT_UNDERPASS_BUFFER_M
from underpasses import Structure, find_underpasses, structure_kind
from osm_checks import find_unconnected_crossings, height_jumps
from profile_smoothing import (
    DEFAULT_GAIN_HYSTERESIS_M,
    DEFAULT_WH_BRIDGE_BUFFER_M,
    DEFAULT_WH_CUTOFF_M,
    DEFAULT_WH_MAX_WINDOW_M,
    DEFAULT_WH_SPACING_M,
    DEFAULT_ANCHOR_GAIN,
    DEFAULT_ANCHOR_MAX_LEN_M,
    DEFAULT_ANCHOR_MAX_WEIGHT,
    DEFAULT_ANCHOR_MIN_SUPPORT,
    DEFAULT_ANCHOR_RADIUS_M,
    DEFAULT_APPROACH_LAYER_MAX_LEN_M,
    DEFAULT_APPROACH_MAX_LEN_M,
    DEFAULT_BRIDGE_UNCERT_MAX,
    DEFAULT_CLASS_CHECK_MAX_LEN_M,
    DEFAULT_CLASS_MAX_GRADE,
    DEFAULT_STRUCTURE_MAX_GRADE,
    DEFAULT_UNCERT_DEM_SIGMA_M,
    DEFAULT_UNCERT_LATERAL_M,
    WhParams,
    apply_anchors,
    class_max_grade,
    parse_class_max_grade,
    grade_uncertainty,
    lateral_offsets,
    support_count,
    uniform_resample,
    wh_profile_metrics,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent
INPUT_DIR = PROJECT_ROOT / "input"
OUTPUT_DIR = PROJECT_ROOT / "output"

# highway-Tags, die als "Straße" betrachtet werden.
HIGHWAY_WHITELIST = {
    "motorway", "motorway_link",
    "trunk", "trunk_link",
    "primary", "primary_link",
    "secondary", "secondary_link",
    "tertiary", "tertiary_link",
    "unclassified", "residential",
    "service", "living_street",
}

# Defaults für die Gates und die Glättung.
DEFAULT_MIN_LENGTH_M = 15.0
DEFAULT_SMOOTH_WINDOW = 5
DEFAULT_SMOOTH_POLYORDER = 2
DEFAULT_STEEP_FLAG_PCT = 30.0
DEFAULT_SAMPLE_METHOD = "bilinear"  # "bilinear" oder "nearest" (nur GeoTIFF)

# Längengewichteter Anteil des Ways pro Steigungs-Klasse, getrennt nach
# Vorwärts- (bergauf) und Rückwärtsrichtung (= bergab vorwärts). Disjunkte
# Bins nach LADOT/RSG-Schema, berechnet auf dem Savitzky-Golay-Profil.
LADOT_SLOPE_BINS = (
    ("slope_1", 0.02, 0.04),  # 2-4%
    ("slope_2", 0.04, 0.06),  # 4-6%
    ("slope_3", 0.06, 0.10),  # 6-10%
    ("slope_4", 0.10, math.inf),  # 10%+
)

_LADOT_FIELDS = tuple(
    f"{name}_{direction}_pct"
    for name, _lo, _hi in LADOT_SLOPE_BINS
    for direction in ("fwd", "bwd")
)

# Neue Spalten der Whittaker-Variante (Prozent bzw. Meter).
WH_FIELDS = (
    "gradient_wh_pct",
    "grade_wh_net_pct",
    "max_grade_wh_pct",
    "elevation_gain_wh_m",
    "elevation_loss_wh_m",
    "noise_rms_m",
)

# Unsicherheit der robusten Steigung in Prozentpunkten (gesamt und nur der
# Anteil aus der Querempfindlichkeit), siehe profile_smoothing.grade_uncertainty.
UNCERT_FIELDS = (
    "grade_uncert_pct",
    "uncert_lateral_pct",
)

# Unterführungen (underpasses.py): Art der Brücke darüber und maskierte Länge
UNDERPASS_FIELDS = (
    "underpass_kind",
    "underpass_m",
)

CSV_HEADER = [
    "osm_id",
    "length_m",
    "gradient_abs_avg_pct",
    "gradient_smooth_pct",
    "gradient_endpoint_pct",
    "grade_endpoint_net_pct",
    "elevation_gain_m",
    "elevation_loss_m",
    *_LADOT_FIELDS,
    "n_samples",
    "is_bridge_or_tunnel",
    "is_bridge_adjacent",
    "is_implausible_grad",
    *WH_FIELDS,
    "is_anchored",
    *UNCERT_FIELDS,
    *UNDERPASS_FIELDS,
]

# OSM-Tags, die als eigene Spalten im Geo-Output auftauchen.
# Alles weitere landet in der "tags_json"-Spalte.
PROMOTED_TAGS = (
    "highway",
    "name",
    "ref",
    "surface",
    "smoothness",
    "maxspeed",
    "oneway",
    "lanes",
    "bridge",
    "tunnel",
    "access",
    "bicycle",
    "foot",
)

_FLOAT_COLS = (
    "length_m",
    "gradient_abs_avg_pct",
    "gradient_smooth_pct",
    "gradient_endpoint_pct",
    "grade_endpoint_net_pct",
    "elevation_gain_m",
    "elevation_loss_m",
    *_LADOT_FIELDS,
    *WH_FIELDS,
    *UNCERT_FIELDS,
    "underpass_m",
)

PARQUET_FIELDS: list[tuple[str, pa.DataType]] = [
    ("osm_id", pa.int64()),
    *[(c, pa.float64()) for c in _FLOAT_COLS],
    ("n_samples", pa.int32()),
    ("is_bridge_or_tunnel", pa.bool_()),
    ("is_bridge_adjacent", pa.bool_()),
    ("is_implausible_grad", pa.bool_()),
    ("is_anchored", pa.bool_()),
    ("underpass_kind", pa.string()),
    # Rohhöhen alle ~5 m für kurze Ways (--rohprofil-bis-m), [ ] = nicht verwendet
    ("rohprofil", pa.string()),
    # Abschnitte ohne DGM (Brückenanschluss, unter Brücken, keine Daten) als
    # "a-b;c-d" in Metern ab Way-Anfang – für die Viz (grau im Profil)
    ("dem_masked_iv", pa.string()),
    *[(t, pa.string()) for t in PROMOTED_TAGS],
    ("tags_json", pa.string()),
]


def print_welcome_banner() -> None:
    banner = r"""
                       _ _            _        ___
                      | (_)          | |      |__ \
    __ _ _ __ __ _  __| |_  ___ _ __ | |_ ___    ) | ___  ___ _ __ ___
   / _` | '__/ _` |/ _` | |/ _ \ '_ \| __/ __|  / / / _ \/ __| '_ ` _ \
  | (_| | | | (_| | (_| | |  __/ | | | |_\__ \ / /_| (_) \__ \ | | | | |
   \__, |_|  \__,_|\__,_|_|\___|_| |_|\__|___/|____|\___/|___/_| |_| |_|
   __/ |
  |___/

              /\       /\        /\
             /  \     /  \  /\  /  \
            /    \___/    \/  \/    \
           /                          \
      ____/____________________________\____
      =======================================
      - - - - - - - - - - - - - - - - - - -
      =======================================

                    gradients2osm
    """
    print(banner, flush=True)


def resolve_input_path(path: Path) -> Path:
    if path.is_absolute():
        return path
    if path.parts and path.parts[0] in {INPUT_DIR.name, ".", ".."}:
        return PROJECT_ROOT / path
    return INPUT_DIR / path


def resolve_output_path(path: Path) -> Path:
    if path.is_absolute():
        return path
    if path.parts and path.parts[0] in {OUTPUT_DIR.name, ".", ".."}:
        return PROJECT_ROOT / path
    return OUTPUT_DIR / path


def resolve_dem_spec(spec: str) -> str:
    """Lokale Pfade wie bisher relativ zu input/ auflösen; URLs/mapterhorn unverändert."""
    if spec == "mapterhorn" or "://" in spec:
        return spec
    if spec.startswith("mapterhorn:"):
        inner = spec[len("mapterhorn:"):]
        if "://" in inner:
            return spec
        return "mapterhorn:" + str(resolve_input_path(Path(inner))) + "/"
    return str(resolve_input_path(Path(spec)))


def is_dem_decoupled(tags) -> bool:
    """
    Way ist vom DEM "entkoppelt" — das DEM bildet das Gelände ab, nicht das
    Straßenniveau. Trifft zu bei Brücken, Tunneln und überdeckten Strecken.
    """
    return (
        tags.get("bridge") not in (None, "no")
        or tags.get("tunnel") not in (None, "no")
        or tags.get("covered") not in (None, "no")
    )


def parse_layer(value) -> int:
    """OSM-layer als Ganzzahl; leer oder unlesbar = 0 (z. B. "1;2" → 1)."""
    if not value:
        return 0
    try:
        return int(float(str(value).split(";")[0].strip()))
    except ValueError:
        return 0


def savgol_smooth(
    values: np.ndarray,
    window: int = DEFAULT_SMOOTH_WINDOW,
    polyorder: int = DEFAULT_SMOOTH_POLYORDER,
) -> np.ndarray | None:
    """
    Savitzky-Golay-Smoothing für ein 1D-Höhenprofil. Gibt None zurück, wenn
    das Profil zu kurz für die gewählte Fenstergröße ist. NaN-Werte werden
    vorher linear interpoliert, an den Rändern wird mit dem Randwert gepaddet.
    """
    if window <= polyorder or window % 2 == 0 or window < 3:
        raise ValueError(
            f"Ungültige Savgol-Parameter: window={window}, polyorder={polyorder}. "
            f"window muss ungerade, >= 3 und > polyorder sein."
        )
    n = len(values)
    if n < window:
        return None

    finite = np.isfinite(values)
    if not finite.any():
        return None
    if not finite.all():
        x = np.arange(n)
        values = np.interp(x, x[finite], values[finite])

    half = window // 2
    padded = np.pad(values, half, mode="edge")
    return np.convolve(padded, _savgol_coeffs(window, polyorder)[::-1], mode="valid")


@lru_cache(maxsize=16)
def _savgol_coeffs(window: int, polyorder: int) -> np.ndarray:
    half = window // 2
    xx = np.arange(-half, half + 1, dtype=float)
    A = np.vander(xx, polyorder + 1, increasing=True)
    return np.linalg.pinv(A)[0]


def resample_line(
    xs: np.ndarray, ys: np.ndarray, max_spacing: float
) -> tuple[np.ndarray, np.ndarray, float]:
    """
    Fügt zusätzliche Stützpunkte ein, wenn ein Segment länger als max_spacing ist.
    xs/ys sind in einem metrischen CRS. Gibt resampelte Punkte und Gesamtlänge zurück.
    """
    if max_spacing <= 0:
        seg_len = np.hypot(np.diff(xs), np.diff(ys))
        return xs, ys, float(seg_len.sum())

    new_xs: list[float] = [float(xs[0])]
    new_ys: list[float] = [float(ys[0])]
    total_len = 0.0

    for i in range(len(xs) - 1):
        dx = xs[i + 1] - xs[i]
        dy = ys[i + 1] - ys[i]
        seg_len = math.hypot(dx, dy)
        total_len += seg_len
        if seg_len <= max_spacing or seg_len == 0:
            new_xs.append(float(xs[i + 1]))
            new_ys.append(float(ys[i + 1]))
            continue
        n_sub = int(math.ceil(seg_len / max_spacing))
        for k in range(1, n_sub + 1):
            t = k / n_sub
            new_xs.append(float(xs[i] + t * dx))
            new_ys.append(float(ys[i] + t * dy))

    return np.asarray(new_xs), np.asarray(new_ys), total_len


def _wh_block(
    mx: np.ndarray,
    my: np.ndarray,
    total_len: float,
    dem,
    to_dem: Transformer,
    params: WhParams,
    mask_first_m: float,
    mask_last_m: float,
    under: tuple = (),
) -> tuple[dict | None, dict | None, dict | None, dict | None]:
    """
    Whittaker-Profil: gleichmäßig abtasten, Gewichte setzen, glätten.

    mask_first_m/mask_last_m: so viele Meter am Anfang/Ende bekommen Gewicht 0
    (Brückenanschluss); under: Abschnitte unter Brücken, ebenfalls Gewicht 0.
    Gibt (Kennzahlen, Rohdaten fürs spätere Verankern, Unsicherheit,
    Rohhöhen samt Gewichten zur Diagnose) zurück.
    """
    xs_u, ys_u, s_u, step_u, _ = uniform_resample(mx, my, params.spacing_m)
    if step_u <= 0:
        return None, None, None, None
    ux, uy = to_dem.transform(xs_u, ys_u)
    h_u = dem.sample_points(np.asarray(ux), np.asarray(uy))
    w_keep = np.isfinite(h_u).astype(float)
    for a, b in under:
        # unter einer Brücke: das DGM interpoliert dort, die Glättung überbrückt
        w_keep[(s_u >= a) & (s_u <= b)] = 0.0
    w_u = w_keep.copy()
    if mask_first_m > 0:
        w_u[s_u <= mask_first_m] = 0.0
    if mask_last_m > 0:
        w_u[s_u >= total_len - mask_last_m] = 0.0
    if np.count_nonzero(w_u) < 2:
        # Way zu kurz für den Brückenpuffer: nur die Endpunkte selbst verwerfen
        # (was unter einer Brücke liegt, bleibt draußen)
        w_u = w_keep.copy()
        if mask_first_m > 0:
            w_u[0] = 0.0
        if mask_last_m > 0:
            w_u[-1] = 0.0
    diag = {"h": h_u, "w": w_u, "s": s_u, "step": step_u}
    if np.count_nonzero(w_u) < 2:
        return None, None, None, diag  # ganz unter einer Brücke: kein eigenes Profil
    m = wh_profile_metrics(h_u, w_u, step_u, total_len, params)
    if m is None:
        return None, None, None, diag
    raw = {"h": h_u, "w": w_u, "s": s_u, "step": step_u, "x": xs_u, "y": ys_u}
    side = None
    offsets = lateral_offsets(xs_u, ys_u, params.uncert_lateral_m)
    if offsets is not None:
        # eigener Aufruf, damit die Höhen des Originalprofils unverändert bleiben
        lx, ly = to_dem.transform(offsets[0].ravel(), offsets[1].ravel())
        side = dem.sample_points(np.asarray(lx), np.asarray(ly)).reshape(2, -1)
    uncert = grade_uncertainty(h_u, side, w_u, step_u, total_len, m["noise_rms_m"], params)
    return m, raw, uncert, diag


def compute_way_stats(
    coords,
    dem,
    to_dem: Transformer,
    to_metric: Transformer,
    resample_m: float,
    min_length_m: float = DEFAULT_MIN_LENGTH_M,
    smooth_window: int = DEFAULT_SMOOTH_WINDOW,
    smooth_polyorder: int = DEFAULT_SMOOTH_POLYORDER,
    steep_flag_pct: float = DEFAULT_STEEP_FLAG_PCT,
    sample_method: str = DEFAULT_SAMPLE_METHOD,
    drop_first_height: bool = False,
    drop_last_height: bool = False,
    wh_params: WhParams | None = None,
    query_node_idx=(),
    wh_mask_first_m: float | None = None,
    wh_mask_last_m: float | None = None,
    wh_under: tuple = (),
) -> dict:
    """
    Liefert {length_m, gradient_abs_avg, gradient_smooth, gradient_endpoint,
    elevation_gain_m, elevation_loss_m, n_samples, is_implausible, ladot_bins,
    wh (dict|None), node_elev}.

    ``dem`` ist eine Höhenquelle aus dem_sources (oder ein rasterio-Dataset,
    das automatisch eingepackt wird). ``node_elev`` enthält für die Knoten in
    ``query_node_idx`` je (Höhe aus dem geglätteten Whittaker-Profil, Anzahl
    gültiger Samples im Anker-Radius, Position entlang des Ways) – die
    Grundlage für Knoten-Konsens und Brücken-/Tunnel-Interpolation.
    ``wh_raw`` enthält die Rohdaten des Whittaker-Profils (fürs Verankern).

    Klassische Gradient-Werte sind None, wenn der Way kürzer als min_length_m
    ist, das Profil komplett NoData ist oder die Methode degeneriert.
    """
    if not hasattr(dem, "sample_points"):
        dem = GeoTiffDem.from_dataset(dem, method=sample_method)

    coords = np.asarray(coords, dtype=float)
    mx, my = to_metric.transform(coords[:, 0], coords[:, 1])
    mx = np.asarray(mx, dtype=float)
    my = np.asarray(my, dtype=float)
    mx_r, my_r, total_len = resample_line(mx, my, resample_m)

    result = {
        "length_m": total_len,
        "gradient_abs_avg": None,
        "gradient_smooth": None,
        "gradient_endpoint": None,
        "gradient_endpoint_net": None,
        "elevation_gain_m": None,
        "elevation_loss_m": None,
        "n_samples": 0,
        "is_implausible": 0,
        "ladot_bins": {f: None for f in _LADOT_FIELDS},
        "wh": None,
        "wh_raw": None,
        "uncert": None,
        "node_elev": {},
    }

    if total_len == 0:
        return result

    # --- Whittaker-Variante -------------------------------------------------
    if wh_params is not None:
        buf = wh_params.bridge_buffer_m
        mask_first = wh_mask_first_m if wh_mask_first_m is not None else (buf if drop_first_height else 0.0)
        mask_last = wh_mask_last_m if wh_mask_last_m is not None else (buf if drop_last_height else 0.0)
        wh, raw, uncert, result["diag"] = _wh_block(
            mx, my, total_len, dem, to_dem, wh_params, mask_first, mask_last, wh_under
        )
        if wh is not None:
            result["wh_raw"] = raw
            if len(query_node_idx):
                node_cum = np.concatenate(([0.0], np.cumsum(np.hypot(np.diff(mx), np.diff(my)))))
                for i in query_node_idx:
                    s_n = float(node_cum[i])
                    result["node_elev"][int(i)] = (
                        float(np.interp(s_n, raw["s"], wh["z"])),
                        support_count(raw["s"], raw["w"], s_n, wh_params.anchor_radius_m),
                        s_n,
                    )
            if total_len >= min_length_m:
                result["wh"] = wh
                result["uncert"] = uncert

    # --- Klassische Metriken (unverändert) ----------------------------------
    sx, sy = to_dem.transform(mx_r, my_r)
    heights = dem.sample_points(np.asarray(sx), np.asarray(sy))
    result["n_samples"] = len(heights)

    if drop_first_height and heights.size >= 1:
        heights[0] = np.nan
    if drop_last_height and heights.size >= 1:
        heights[-1] = np.nan

    if np.all(np.isnan(heights)):
        return result

    seg_dx = np.diff(mx_r)
    seg_dy = np.diff(my_r)
    seg_len = np.hypot(seg_dx, seg_dy)
    seg_dh = np.diff(heights)

    valid_dh = seg_dh[np.isfinite(seg_dh)]
    if valid_dh.size > 0:
        result["elevation_gain_m"] = float(np.sum(valid_dh[valid_dh > 0]))
        # Abstiege negiert summieren: ohne Abstieg 0,0 statt −0,0 (gleicher Betrag)
        result["elevation_loss_m"] = float(np.sum(-valid_dh[valid_dh < 0]))

    if total_len < min_length_m:
        return result

    with np.errstate(invalid="ignore", divide="ignore"):
        seg_grad_abs = np.abs(seg_dh) / np.where(seg_len > 0, seg_len, np.nan)
    valid = np.isfinite(seg_grad_abs) & (seg_len > 0)
    if np.any(valid):
        result["gradient_abs_avg"] = float(
            np.average(seg_grad_abs[valid], weights=seg_len[valid])
        )

    smoothed = savgol_smooth(heights, window=smooth_window, polyorder=smooth_polyorder)
    if smoothed is not None:
        seg_dh_s = np.diff(smoothed)
        with np.errstate(invalid="ignore", divide="ignore"):
            seg_grad_abs_s = np.abs(seg_dh_s) / np.where(seg_len > 0, seg_len, np.nan)
            seg_signed_s = seg_dh_s / np.where(seg_len > 0, seg_len, np.nan)
        valid_s = np.isfinite(seg_grad_abs_s) & (seg_len > 0)
        if np.any(valid_s):
            result["gradient_smooth"] = float(
                np.average(seg_grad_abs_s[valid_s], weights=seg_len[valid_s])
            )

        valid_signed = np.isfinite(seg_signed_s) & (seg_len > 0)
        valid_total_len = float(np.sum(seg_len[valid_signed]))
        if valid_total_len > 0:
            for name, lo, hi in LADOT_SLOPE_BINS:
                fwd_mask = valid_signed & (seg_signed_s >= lo) & (seg_signed_s < hi)
                bwd_mask = valid_signed & (-seg_signed_s >= lo) & (-seg_signed_s < hi)
                result["ladot_bins"][f"{name}_fwd_pct"] = float(
                    np.sum(seg_len[fwd_mask]) / valid_total_len * 100.0
                )
                result["ladot_bins"][f"{name}_bwd_pct"] = float(
                    np.sum(seg_len[bwd_mask]) / valid_total_len * 100.0
                )

    finite_idx = np.where(np.isfinite(heights))[0]
    if finite_idx.size >= 2:
        h_first = heights[finite_idx[0]]
        h_last = heights[finite_idx[-1]]
        cumlen = np.concatenate(([0.0], np.cumsum(seg_len)))
        endpoint_len = float(cumlen[finite_idx[-1]] - cumlen[finite_idx[0]])
        if endpoint_len > 0:
            result["gradient_endpoint"] = float(abs(h_last - h_first) / endpoint_len)
            result["gradient_endpoint_net"] = float((h_last - h_first) / endpoint_len)

    if (
        result["gradient_smooth"] is not None
        and result["gradient_smooth"] * 100 > steep_flag_pct
    ):
        result["is_implausible"] = 1

    return result


def fmt(value: float | None, digits: int) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return ""
    return f"{value:.{digits}f}"


def _round(value: float | None, digits: int = 1) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


# ---------------------------------------------------------------------------
# PBF lesen
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WayRecord:
    osm_id: int
    coords: np.ndarray  # (n, 2) lon/lat
    node_ids: np.ndarray  # (n,) int64
    decoupled: bool
    tags: dict | None
    layer: int = 0
    highway: str = ""


class WayCounter(osmium.SimpleHandler):
    """
    Erster PBF-Pass: zählt relevante Highway-Ways und sammelt die End-Node-IDs
    aller bridge/tunnel/covered Ways (für Anschluss-Erkennung und Interpolation).
    """

    def __init__(self) -> None:
        super().__init__()
        self.count = 0
        self.decoupled_endnodes: set[int] = set()

    def way(self, w) -> None:
        if w.tags.get("highway") not in HIGHWAY_WHITELIST:
            return
        self.count += 1
        if is_dem_decoupled(w.tags):
            nodes = list(w.nodes)
            if nodes:
                self.decoupled_endnodes.add(nodes[0].ref)
                self.decoupled_endnodes.add(nodes[-1].ref)


class WayCollector(osmium.SimpleHandler):
    """
    Zweiter PBF-Pass: Geometrien (und optional Tags) einsammeln. Außerdem alle
    Brücken (bridge=* an Bahn, Straße, Weg …) und man_made=bridge-Flächen für
    die Erkennung von Unterführungen (underpasses.py).
    """

    def __init__(self, progress: tqdm, collect_tags: bool, collect_structures: bool = True) -> None:
        super().__init__()
        self.progress = progress
        self.collect_tags = collect_tags
        self.collect_structures = collect_structures
        self.records: list[WayRecord] = []
        self.structures: list[Structure] = []
        self.skipped = 0

    def way(self, w) -> None:
        tags = w.tags
        relevant = tags.get("highway") in HIGHWAY_WHITELIST
        is_bridge = tags.get("bridge") not in (None, "no")
        is_area = tags.get("man_made") == "bridge"
        structure = self.collect_structures and (is_bridge or is_area)
        if not relevant and not structure:
            return
        try:
            nodes = [(n.lon, n.lat, n.ref) for n in w.nodes if n.location.valid()]
        except osmium.InvalidLocationError:
            self.skipped += relevant
            return
        if len(nodes) < 2:
            self.skipped += relevant
            return
        coords = np.array([(lon, lat) for lon, lat, _ in nodes], dtype=float)
        node_ids = np.array([ref for _, _, ref in nodes], dtype=np.int64)
        if structure:
            closed = len(nodes) >= 4 and nodes[0][2] == nodes[-1][2]
            area = is_area and not is_bridge and closed
            if is_bridge or area:
                layer = parse_layer(tags.get("layer")) if tags.get("layer") else 1
                self.structures.append(Structure(w.id, structure_kind(tags), coords, node_ids, area=area, layer=layer))
        if not relevant:
            return
        self.records.append(
            WayRecord(
                osm_id=w.id,
                coords=coords,
                node_ids=node_ids,
                decoupled=is_dem_decoupled(tags),
                tags={k: v for k, v in tags} if self.collect_tags else None,
                layer=parse_layer(tags.get("layer")),
                highway=tags.get("highway") or "",
            )
        )
        self.progress.update(1)


def count_relevant_ways(pbf_path: Path) -> tuple[int, set[int]]:
    log.info("Zähle Highway-Ways in %s ...", pbf_path)
    counter = WayCounter()
    counter.apply_file(str(pbf_path), locations=False)
    log.info(
        "Gefundene Highway-Ways: %d (davon %d bridge/tunnel/covered-Endknoten)",
        counter.count, len(counter.decoupled_endnodes),
    )
    return counter.count, counter.decoupled_endnodes


def _part1by1(v: np.ndarray) -> np.ndarray:
    v = v.astype(np.uint64) & 0xFFFF
    v = (v | (v << 8)) & 0x00FF00FF
    v = (v | (v << 4)) & 0x0F0F0F0F
    v = (v | (v << 2)) & 0x33333333
    v = (v | (v << 1)) & 0x55555555
    return v


def spatial_order(records: list[WayRecord], zoom: int = 14) -> np.ndarray:
    """Morton-Reihenfolge der z14-Kachel des ersten Knotens (Kachel-Cache-freundlich)."""
    if not records:
        return np.array([], dtype=int)
    first = np.array([r.coords[0] for r in records])
    n = 2 ** zoom
    lat = np.clip(first[:, 1], -85.0511, 85.0511)
    x = np.clip(((first[:, 0] + 180.0) / 360.0 * n).astype(np.int64), 0, n - 1)
    y = np.clip(((1.0 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2.0 * n).astype(np.int64), 0, n - 1)
    key = _part1by1(x) | (_part1by1(y) << np.uint64(1))
    return np.argsort(key, kind="stable")


# ---------------------------------------------------------------------------
# Ausgabe
# ---------------------------------------------------------------------------


def build_row(rec: WayRecord, stats: dict, is_bridge_adjacent: bool) -> dict:
    pct = lambda v: None if v is None else v * 100.0  # noqa: E731
    wh = stats.get("wh") or {}
    uncert = stats.get("uncert") or {}
    row = {
        "osm_id": rec.osm_id,
        "length_m": stats["length_m"],
        "gradient_abs_avg_pct": pct(stats["gradient_abs_avg"]),
        "gradient_smooth_pct": pct(stats["gradient_smooth"]),
        "gradient_endpoint_pct": pct(stats["gradient_endpoint"]),
        "grade_endpoint_net_pct": pct(stats.get("gradient_endpoint_net")),
        "elevation_gain_m": stats["elevation_gain_m"],
        "elevation_loss_m": stats["elevation_loss_m"],
        **stats["ladot_bins"],
        "n_samples": stats["n_samples"],
        "is_bridge_or_tunnel": rec.decoupled,
        "is_bridge_adjacent": is_bridge_adjacent,
        "is_implausible_grad": bool(stats["is_implausible"]),
        "gradient_wh_pct": pct(wh.get("gradient_wh")),
        "grade_wh_net_pct": pct(wh.get("grade_wh_net")),
        "max_grade_wh_pct": pct(wh.get("max_grade_wh")),
        "elevation_gain_wh_m": wh.get("elevation_gain_wh_m"),
        "elevation_loss_wh_m": wh.get("elevation_loss_wh_m"),
        "noise_rms_m": wh.get("noise_rms_m"),
        "is_anchored": bool(stats.get("anchored", False)),
        "grade_uncert_pct": pct(uncert.get("grade_uncert")),
        "uncert_lateral_pct": pct(uncert.get("uncert_lateral")),
        "underpass_kind": stats.get("underpass_kind"),
        "underpass_m": stats.get("underpass_m"),
        "rohprofil": stats.get("rohprofil"),
        "dem_masked_iv": stats.get("dem_masked_iv"),
    }
    for name, m in (stats.get("variants") or {}).items():
        for field, key, scale, digits in (("gradient_pct", "gradient", 100.0, 2), ("net_pct", "net", 100.0, 2),
                                          ("max_pct", "max", 100.0, 2), ("gain_m", "gain", 1.0, 2),
                                          ("loss_m", "loss", 1.0, 2)):
            row[f"{name}_{field}"] = None if m is None else _round(m[key] * scale, digits)
    return row


def csv_cells(row: dict) -> list:
    if row["is_bridge_or_tunnel"]:
        old = [f"{row['length_m']:.2f}", "0.0", "0.0", "0.0", "0.0", "0.0", "0.0",
               *(["0.0"] * len(_LADOT_FIELDS)), 0, 1, 0, 0]
    else:
        old = [
            fmt(row["length_m"], 0),
            fmt(row["gradient_abs_avg_pct"], 1),
            fmt(row["gradient_smooth_pct"], 1),
            fmt(row["gradient_endpoint_pct"], 1),
            fmt(row["grade_endpoint_net_pct"], 1),
            fmt(row["elevation_gain_m"], 1),
            fmt(row["elevation_loss_m"], 1),
            *[fmt(row[f], 1) for f in _LADOT_FIELDS],
            row["n_samples"],
            0,
            int(row["is_bridge_adjacent"]),
            int(row["is_implausible_grad"]),
        ]
    new = [fmt(row[f], 2 if f == "noise_rms_m" else 1) for f in WH_FIELDS]
    uncert = [fmt(row[f], 1) for f in UNCERT_FIELDS]
    under = [row.get("underpass_kind") or "", fmt(row.get("underpass_m"), 1)]
    extra = [fmt(row[k], 2) for k in row if k not in _CSV_BASE_KEYS and k not in _CSV_SKIP]
    return [row["osm_id"], *old, *new, int(row["is_anchored"]), *uncert, *under, *extra]


_CSV_BASE_KEYS = frozenset(CSV_HEADER)
_CSV_SKIP = frozenset({"rohprofil", "dem_masked_iv"})


def parquet_row(row: dict, tags: dict | None) -> dict:
    out = dict(row)
    if row["is_bridge_or_tunnel"]:
        for c in ("gradient_abs_avg_pct", "gradient_smooth_pct", "gradient_endpoint_pct", "grade_endpoint_net_pct",
                  "elevation_gain_m", "elevation_loss_m", *_LADOT_FIELDS):
            out[c] = 0.0
    for c in _FLOAT_COLS:
        out[c] = _round(out.get(c), 2 if c == "noise_rms_m" else 1)
    remaining = dict(tags or {})
    for key in PROMOTED_TAGS:
        out[key] = remaining.pop(key, None)
    out["tags_json"] = json.dumps(remaining, ensure_ascii=False) if remaining else None
    return out


def check_fgb_deps() -> None:
    missing = []
    for mod in ("geopandas", "shapely", "pyogrio"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        raise SystemExit("Für --out-fgb fehlen Abhängigkeiten: " + ", ".join(missing)
                         + "\nInstalliere mit: uv add " + " ".join(missing))


def write_flatgeobuf(rows: list[dict], coords: list[np.ndarray], out_path: Path, simplify_m: float = 0.0) -> None:
    """FlatGeobuf (räumlich sortiert) für QGIS; Records werden dafür im Speicher gehalten."""
    import geopandas as gpd

    from geo_output import lines_from_coords, simplify_lines

    log.info("Baue GeoDataFrame aus %d Records ...", len(rows))
    geoms = simplify_lines(lines_from_coords(coords), simplify_m)
    gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
    try:
        gdf = gdf.iloc[gdf.geometry.hilbert_distance().argsort()].reset_index(drop=True)
    except AttributeError:
        gdf = gdf.iloc[gdf.geometry.centroid.y.argsort()].reset_index(drop=True)
    log.info("Schreibe FlatGeobuf nach %s ...", out_path)
    gdf.to_file(out_path, driver="FlatGeobuf")
    log.info("FlatGeobuf geschrieben: %s (%d Zeilen)", out_path, len(gdf))


# ---------------------------------------------------------------------------
# Brücken/Tunnel
# ---------------------------------------------------------------------------


def decoupled_stats(
    rec: WayRecord,
    to_metric: Transformer,
    elev: dict[int, float],
    vertex_set: set[int],
    min_length_m: float,
) -> dict:
    mx, my = to_metric.transform(rec.coords[:, 0], rec.coords[:, 1])
    cum = np.concatenate(([0.0], np.cumsum(np.hypot(np.diff(mx), np.diff(my)))))
    length = float(cum[-1])
    stats = {
        "length_m": length, "gradient_abs_avg": 0.0, "gradient_smooth": 0.0,
        "gradient_endpoint": 0.0, "gradient_endpoint_net": 0.0, "elevation_gain_m": 0.0, "elevation_loss_m": 0.0,
        "n_samples": 0, "is_implausible": 0, "ladot_bins": {f: 0.0 for f in _LADOT_FIELDS},
        "wh": None,
    }
    h_first = elev.get(int(rec.node_ids[0]))
    h_last = elev.get(int(rec.node_ids[-1]))
    if h_first is None or h_last is None or length <= 0 or length < min_length_m:
        return stats
    gain = loss = 0.0
    max_grade = 0.0
    for a, b, sub_len in split_edges(rec.node_ids, cum, vertex_set):
        ha, hb = elev.get(a), elev.get(b)
        if ha is None or hb is None:
            continue
        dh = hb - ha
        gain += max(dh, 0.0)
        loss += max(-dh, 0.0)
        max_grade = max(max_grade, abs(dh) / sub_len)
    net = (h_last - h_first) / length
    stats["wh"] = {
        "gradient_wh": (gain + loss) / length,
        "grade_wh_net": net,
        "max_grade_wh": max(max_grade, abs(net)),
        "elevation_gain_wh_m": gain,
        "elevation_loss_wh_m": loss,
        "noise_rms_m": None,
    }
    return stats


# ---------------------------------------------------------------------------
# Rechnen: im eigenen Prozess oder in Worker-Prozessen
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalcSettings:
    """Alles, was ein Prozess zum Rechnen braucht (wird an die Worker gepickelt)."""

    dem_spec: str
    dem_zoom: int
    sample_method: str
    cache_tiles: int
    target_crs: str
    resample_m: float
    min_length_m: float
    smooth_window: int
    smooth_polyorder: int
    steep_flag_pct: float
    wh: WhParams
    keep_profiles: bool = False  # Rohprofile aller Ways zurückgeben (für --varianten)
    rohprofil_max_m: float = 0.0  # Rohhöhen kurzer Ways als Text ausgeben (Diagnose)


class CalcContext:
    """Höhenquelle und Transformer eines Prozesses."""

    def __init__(self, settings: CalcSettings, dem=None) -> None:
        self.s = settings
        self.dem = dem if dem is not None else open_dem(
            settings.dem_spec, zoom=settings.dem_zoom, sample_method=settings.sample_method,
            cache_tiles=settings.cache_tiles,
        )
        self.to_metric = Transformer.from_crs("EPSG:4326", settings.target_crs, always_xy=True)
        self.to_dem = Transformer.from_crs(settings.target_crs, self.dem.crs, always_xy=True)

    def dem_stats(self) -> dict:
        return dict(getattr(self.dem, "stats", {}) or {})


_CTX: CalcContext | None = None


def _init_worker(settings: CalcSettings) -> None:
    global _CTX
    _CTX = CalcContext(settings)


@dataclass(slots=True)
class WayTask:
    """Ein normaler Way für Pass A – nur das, was der Worker braucht."""

    coords: np.ndarray
    layer: int
    drop_first: bool
    drop_last: bool
    mask_first: float
    mask_last: float
    query_idx: list[int]
    under: tuple = ()  # Abschnitte unter Brücken (underpasses.py)
    highway: str = ""  # for the plausibility check by road class


# Liegt mindestens dieser Anteil eines Ways unter einer Brücke, wird er wie eine
# Brückenzufahrt zwischen den Nachbarn interpoliert statt aus dem Rest-Profil
UNDER_APPROACH_SHARE = 0.5


def classify_way(stats: dict, task: WayTask, wh: WhParams) -> tuple[str, bool]:
    """
    What happens after pass A: "approach" (runs straight between its
    neighbours like a bridge), "short" (anchored in pass B) or "done".

    Approaches (reason in stats["approach_reason"]): ways mostly under a
    bridge, short bridge approaches, short ways steeper than plausible for
    their road class (stats["class_max_grade"]), and short ways at a bridge
    with a large uncertainty (DEM cut or wall beside the line).
    """
    is_adjacent = task.drop_first or task.drop_last or task.mask_first > 0 or task.mask_last > 0
    length = stats["length_m"]
    own = stats["wh"]
    if own is not None and length < wh.class_check_max_len_m:
        # Short and steeper than plausible for its road class: remember the
        # limit; after the interpolation the way gets no value if it stays above
        limit = class_max_grade(wh, task.highway)
        if limit is not None and own["gradient_wh"] > limit:
            stats["class_max_grade"] = limit
    if task.under:
        masked = sum(max(0.0, min(b, length) - max(a, 0.0)) for a, b in task.under)
        if stats["wh"] is None or masked >= UNDER_APPROACH_SHARE * length:
            # (fast) ganz unter einer Brücke: Das wenige eigene Profil trägt nicht,
            # wie ein Bauwerk zwischen den Nachbarn interpolieren. Auch Stückchen
            # unter der Mindestlänge: Sie verbinden die Kette, einen eigenen Wert
            # bekommen sie wie sonst erst ab der Mindestlänge.
            stats["approach_reason"] = "unter Brücke"
            return "approach", is_adjacent
    if is_adjacent and (
        length < wh.approach_max_len_m
        or (task.layer > 0 and length < wh.approach_layer_max_len_m)
    ):
        stats["approach_reason"] = "Zufahrt"
        return "approach", is_adjacent
    if "class_max_grade" in stats:
        stats["approach_reason"] = "zu steil für die Straßenklasse"
        return "approach", is_adjacent
    uncert = (stats.get("uncert") or {}).get("grade_uncert")
    if is_adjacent and own is not None and length < wh.class_check_max_len_m and uncert is not None \
            and uncert >= wh.bridge_uncert_max:
        # very uncertain next to a bridge: DEM cut or wall beside the line
        stats["approach_reason"] = "unsicher an Brücke"
        return "approach", is_adjacent
    if wh.anchor_max_len_m > 0 and stats["wh_raw"] is not None and length < wh.anchor_max_len_m:
        return "short", is_adjacent
    return "done", is_adjacent


def approach_choice(own: dict | None, interp: dict | None, limit: float | None, max_grade: float) -> str:
    """
    After the interpolation: "interp" (use the straight line between the
    neighbours), "own" (keep the own profile) or "none" (no value).

    The DEM next to a structure is biased towards "steeper", so the straight
    line only counts if it is flatter and plausible. Ways that are too steep
    for their road class (limit) are measured against that limit and get no
    value if even the straight line exceeds it.
    """
    plausible = interp is not None and (
        interp["gradient_wh"] <= limit if limit is not None else abs(interp["grade_wh_net"]) <= max_grade
    )
    if plausible and (own is None or interp["gradient_wh"] < own["gradient_wh"]):
        return "interp"
    if limit is not None and own is not None:
        return "none"
    return "own"


def masked_intervals(s: np.ndarray, w: np.ndarray, step: float, length: float) -> str | None:
    """Abschnitte ohne Gewicht (nicht verwendet) als 'a-b;c-d' in Metern ab Way-Anfang."""
    zero = np.asarray(w) <= 0
    if not zero.any():
        return None
    # Läufe von Nullen: Anfang und Ende je Lauf
    edges = np.diff(np.concatenate(([0], zero.astype(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1) - 1
    half = step / 2.0
    return ";".join(f"{max(0.0, s[a] - half):.1f}-{min(length, s[b] + half):.1f}" for a, b in zip(starts, ends))


def pass_a_chunk(tasks: list[WayTask]) -> tuple[list[tuple[str, bool, dict]], dict]:
    """Pass A für einen Block: Kennzahlen je Way plus DEM-Statistik des Blocks."""
    ctx = _CTX
    s = ctx.s
    before = ctx.dem_stats()
    out = []
    for t in tasks:
        stats = compute_way_stats(
            t.coords, ctx.dem, ctx.to_dem, ctx.to_metric, s.resample_m,
            min_length_m=s.min_length_m,
            smooth_window=s.smooth_window,
            smooth_polyorder=s.smooth_polyorder,
            steep_flag_pct=s.steep_flag_pct,
            drop_first_height=t.drop_first,
            drop_last_height=t.drop_last,
            wh_params=s.wh,
            query_node_idx=t.query_idx,
            wh_mask_first_m=t.mask_first,
            wh_mask_last_m=t.mask_last,
            wh_under=t.under,
        )
        kind, is_adjacent = classify_way(stats, t, s.wh)
        diag = stats.pop("diag", None)
        if diag is not None:
            stats["dem_masked_iv"] = masked_intervals(diag["s"], diag["w"], diag["step"], stats["length_m"])
        if s.rohprofil_max_m > 0 and diag is not None and stats["length_m"] < s.rohprofil_max_m:
            stats["rohprofil"] = " ".join(
                (f"{h:.1f}" if w > 0 else f"[{h:.1f}]") if np.isfinite(h) else "–"
                for h, w in zip(diag["h"], diag["w"])
            )
        if s.keep_profiles:
            stats["profile"] = stats["wh_raw"]
        if kind != "short":
            stats["wh_raw"] = None
        if stats["wh"] is not None:
            stats["wh"].pop("z", None)  # nur für node_elev gebraucht
        out.append((kind, is_adjacent, stats))
    after = ctx.dem_stats()
    return out, {k: v - before.get(k, 0) for k, v in after.items()}


def pass_b_chunk(items: list[tuple[dict, list, float]]) -> list[dict | None]:
    """Pass B für einen Block: Profile mit den Nachbarhöhen als Anker neu glätten."""
    wh = _CTX.s.wh
    out = []
    for raw, anchors, length in items:
        y, w = apply_anchors(raw["h"], raw["w"], raw["s"], anchors)
        m = wh_profile_metrics(y, w, raw["step"], length, wh)
        if m is not None:
            m.pop("z", None)
        out.append(m)
    return out


class Runner:
    """Verteilt Blöcke auf Worker-Prozesse; mit einem Worker rechnet der eigene Prozess."""

    def __init__(self, settings: CalcSettings, workers: int, dem=None) -> None:
        global _CTX
        self.workers = max(1, int(workers))
        self.pool = None
        if self.workers == 1:
            _CTX = CalcContext(settings, dem=dem)
        else:
            # spawn statt fork: das PBF-Lesen hinterlässt Threads (libosmium),
            # und spawn verhält sich auf allen Plattformen gleich.
            self.pool = ProcessPoolExecutor(
                max_workers=self.workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_worker,
                initargs=(settings,),
            )

    def imap(self, fn, chunks):
        """Wie map(), Ergebnisse in Eingabereihenfolge; höchstens 2 Blöcke je Worker unterwegs."""
        if self.pool is None:
            yield from map(fn, chunks)
            return
        it = iter(chunks)
        pending = deque(self.pool.submit(fn, c) for c in itertools.islice(it, 2 * self.workers))
        while pending:
            result = pending.popleft().result()
            nxt = next(it, None)
            if nxt is not None:
                pending.append(self.pool.submit(fn, nxt))
            yield result

    def close(self, cancel: bool = False) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=cancel)
            self.pool = None


# Diagnose im Log: Bauwerke, die eine Variante steiler als das macht
STEEP_STRUCTURE_LOG = 0.06


def network_tile_chunk(jobs: list) -> list:
    """Worker: network variants for whole tiles (network_smoothing.solve_network)."""
    ctx = _CTX

    def sampler(x, y):
        lx, ly = ctx.to_dem.transform(x, y)
        return ctx.dem.sample_points(np.asarray(lx), np.asarray(ly))

    return [solve_network(profiles, [parse_variant(n) for n in names], core, sampler)
            for profiles, core, names in jobs]


def valhalla_variant_results(profiles: list[WayProfile], pending: list, sampler) -> list[dict | None]:
    """
    Valhalla nachgebaut (fremdes Verfahren): Rohprofil auch für Zufahrten und Ways
    unter Brücken, Brücken und Tunnel aus dem DGM an ihren Kantenenden.
    """
    out: list[dict | None] = []
    for pr, (rec, stats, _) in zip(profiles, pending):
        if rec.decoupled and pr.ends_xy is not None:
            x0, y0, x1, y1 = pr.ends_xy
            pts_s, xs, ys = [0.0, pr.length], [x0, x1], [y0, y1]
            for _nid, sc, xc, yc in pr.connectors:
                if MERGE_TOL_M < sc < pr.length - MERGE_TOL_M:
                    pts_s.append(sc)
                    xs.append(xc)
                    ys.append(yc)
            hs = sampler(np.asarray(xs), np.asarray(ys))
            out.append(valhalla_structure_metrics(list(zip(pts_s, (float(h) for h in hs))), pr.length))
        else:
            raw = stats.get("profile")
            out.append(valhalla_way_metrics(raw["s"], raw["h"], pr.length, [c[1] for c in pr.connectors])
                       if raw is not None and raw["s"].size >= 2 else None)
    return out


def compute_variants(
    pending: list[tuple[WayRecord, dict, bool]],
    variants: list,
    to_metric: Transformer,
    dem,
    target_crs: str,
    shared_nodes: set[int],
    min_length_m: float,
    max_structure_grade: float,
    runner: "Runner | None" = None,
    tile_m: float = 0.0,
    overlap_m: float = 500.0,
    tile_check: bool = False,
) -> list[str]:
    """
    Rechnet die Glättungs-Varianten (network_smoothing.py) für alle Ways und
    hängt sie als stats["variants"][name] an. Grundlage sind die Rohprofile aus
    Pass A. Nur mit ihren Knoten, also als Gerade zwischen den Nachbarn, zählen
    wie bei Robust: Brücken, Tunnel, überdeckte Ways, kurze Brückenzufahrten und
    Ways, die mindestens zur Hälfte unter einer Brücke liegen (classify_way).

    Network variants are solved in square tiles of tile_m with overlap_m
    (0 = the whole network in one piece), on the runner's workers if given.
    tile_check also solves in one piece and logs the difference.
    Gibt Zeilen fürs Log zurück.
    """
    import time

    t0 = time.perf_counter()
    profiles: list[WayProfile] = []
    for rec, stats, _ in pending:
        raw = stats.get("profile")
        if not rec.decoupled and not stats.get("approach") and raw is not None and raw["s"].size >= 2:
            s_arr, x_arr, y_arr = raw["s"], raw["x"], raw["y"]
            conns = []
            for i, (_h, _r, s_n) in (stats.get("node_elev") or {}).items():
                nid = int(rec.node_ids[i])
                if nid in shared_nodes:
                    conns.append((nid, float(s_n), float(np.interp(s_n, s_arr, x_arr)), float(np.interp(s_n, s_arr, y_arr))))
            profiles.append(WayProfile(length=float(stats["length_m"]), connectors=conns, s=s_arr, x=x_arr, y=y_arr,
                                       r=raw["h"], w=raw["w"]))
        else:
            mx, my = to_metric.transform(rec.coords[:, 0], rec.coords[:, 1])
            mx, my = np.asarray(mx, dtype=float), np.asarray(my, dtype=float)
            cum = np.concatenate(([0.0], np.cumsum(np.hypot(np.diff(mx), np.diff(my)))))
            conns = [(int(n), float(cum[k]), float(mx[k]), float(my[k]))
                     for k, n in enumerate(rec.node_ids.tolist()) if n in shared_nodes]
            profiles.append(WayProfile(length=float(cum[-1]), connectors=conns, structure=True,
                                       ends_xy=(float(mx[0]), float(my[0]), float(mx[-1]), float(my[-1]))))

    to_dem = Transformer.from_crs(target_crs, dem.crs, always_xy=True)

    def sampler(X, Y):
        lx, ly = to_dem.transform(X, Y)
        return dem.sample_points(np.asarray(lx), np.asarray(ly))

    lines: list[str] = []
    results: dict[str, list[dict | None]] = {}
    extras: dict[str, str] = {}
    network = [v for v in variants if v.art in ("netz", "netzk")]
    others = [v for v in variants if v.art not in ("netz", "netzk")]

    if network:
        t1 = time.perf_counter()
        if tile_m > 0:
            tiles = plan_tiles(profiles, tile_m, overlap_m)
            names = [v.name for v in network]
            # one tile per chunk: [(profiles, core, variant names)]
            jobs = ([([profiles[k] for k in members], core, names)] for members, core in tiles)
            run = runner.imap(network_tile_chunk, jobs) if runner is not None else (
                [solve_network(job[0][0], network, job[0][1], sampler)] for job in jobs)
            results = {v.name: [None] * len(profiles) for v in network}
            iters = {v.name: [] for v in network}
            not_converged = {v.name: 0 for v in network}
            sizes = []
            for (members, core), (res, infos) in zip(tiles, (r[0] for r in run)):
                core_ids = [k for k, c in zip(members, core) if c]
                sizes.append(len(members))
                for name, vals in res.items():
                    for k, m in zip(core_ids, vals):
                        results[name][k] = m
                    iters[name].append(infos[name]["iterations"])
                    not_converged[name] += not infos[name]["converged"]
            for v in network:
                extras[v.name] = (f", {len(tiles)} Kacheln, CG-Schritte bis {max(iters[v.name], default=0)}"
                                  + (f", {not_converged[v.name]} Kacheln NICHT konvergiert" if not_converged[v.name] else ""))
            lines.append(f"Varianten: Netz in {len(tiles)} Kacheln zu {tile_m / 1000:g} km mit {overlap_m:g} m "
                         f"Überlappung, je Kachel {int(np.median(sizes)) if sizes else 0:,} Ways im Median, "
                         f"höchstens {max(sizes, default=0):,} ({time.perf_counter() - t1:.1f} s für alle Netz-Varianten).")
            if tile_check:
                t2 = time.perf_counter()
                whole, _ = solve_network(profiles, network, None, sampler)
                for v in network:
                    a = np.array([m["gradient"] if m else np.nan for m in results[v.name]], dtype=float)
                    b = np.array([m["gradient"] if m else np.nan for m in whole[v.name]], dtype=float)
                    both = np.isfinite(a) & np.isfinite(b)
                    d = np.abs(a[both] - b[both]) * 100.0
                    lines.append(
                        f"Kacheln gegen ein Stück, {v.name}: {both.sum():,} Ways, Abweichung max {d.max() if d.size else 0:.3f} pp, "
                        f"p99 {np.percentile(d, 99) if d.size else 0:.3f} pp, über 0,1 pp: {(d > 0.1).sum():,}; "
                        f"nur in einem der beiden ohne Wert: {(np.isfinite(a) != np.isfinite(b)).sum():,} "
                        f"({time.perf_counter() - t2:.1f} s)")
        else:
            results, infos = solve_network(profiles, network, None, sampler)
            for v in network:
                info = infos[v.name]
                extras[v.name] = f", {info['iterations']} CG-Schritte" + ("" if info["converged"] else ", NICHT konvergiert")
                if "triplets" in info:
                    extras[v.name] += f", {info['triplets']:,} Tripel"
            lines.append(f"Varianten: Netz in einem Stück ({time.perf_counter() - t1:.1f} s für alle Netz-Varianten).")

    if others:
        # per-way variants: structures take the mean measured height at their end nodes
        graph = NetworkGraph()
        seq_of = [0] * len(profiles)
        for k in [k for k, pr in enumerate(profiles) if not pr.structure] + [k for k, pr in enumerate(profiles) if pr.structure]:
            graph.add_way(profiles[k])
            seq_of[k] = len(graph.way_seq) - 1
        vx, vy = np.asarray(graph.vx), np.asarray(graph.vy)
        sum_m = np.asarray(graph.sum_m)
        with np.errstate(invalid="ignore", divide="ignore"):
            r_vertex = np.where(sum_m > 0, np.asarray(graph.sum_mr) / np.where(sum_m > 0, sum_m, 1.0), np.nan)
        grids: dict[float, TrendGrid] = {}
        bbox = (float(vx.min()), float(vy.min()), float(vx.max()), float(vy.max())) if len(vx) else (0, 0, 1, 1)
        for sigma in sorted({v.sigma for v in others if v.sigma is not None}):
            t1 = time.perf_counter()
            grids[sigma] = TrendGrid.build(bbox, sigma, sampler)
            lines.append(f"Varianten: Trend σ {sigma:g} m auf {grids[sigma].values.size:,} Rasterpunkten "
                         f"({time.perf_counter() - t1:.1f} s).")
        for v in others:
            if v.art == "valhalla":
                results[v.name] = valhalla_variant_results(profiles, pending, sampler)
                extras[v.name] = ""
                continue
            t_vertex = grids[v.sigma].at(vx, vy) if v.art == "trend" else None
            res: list[dict | None] = [None] * len(profiles)
            for k, pr in enumerate(profiles):
                if pr.structure:
                    seq_v, _ = graph.way_seq[seq_of[k]]
                    src = t_vertex if v.art == "trend" else r_vertex
                    res[k] = per_way_variant(v, pr, None, (float(src[seq_v[0]]), float(src[seq_v[-1]])))
                else:
                    tr = grids[v.sigma].at(pr.x, pr.y) if v.art == "trend" else None
                    res[k] = per_way_variant(v, pr, tr, None)
            results[v.name] = res
            extras[v.name] = ""
    lines.insert(0, f"Varianten: {len(profiles):,} Ways vorbereitet ({time.perf_counter() - t0:.1f} s).")

    for v in variants:
        n_ok = 0
        steep: list[tuple[float, int, float]] = []  # Diagnose: Bauwerke über 6 % netto
        for k, (rec, stats, _) in enumerate(pending):
            m = results[v.name][k]
            if m is not None and (profiles[k].length < min_length_m or not np.isfinite(m["gradient"])):
                m = None
            if m is not None and rec.decoupled and abs(m["net"]) > STEEP_STRUCTURE_LOG:
                steep.append((abs(float(m["net"])), rec.osm_id, profiles[k].length))
            # Nachbauten fremder Verfahren (v.extern) behalten ihre Werte: unsere Regeln gehören nicht dazu
            if m is not None and not v.extern and rec.decoupled and abs(m["net"]) > max_structure_grade:
                m = None  # wie bei der Hauptvariante: lieber kein Wert als eine erfundene Steigung
            limit = stats.get("class_max_grade")
            if m is not None and not v.extern and limit is not None and m["gradient"] > limit:
                m = None  # too steep for its road class even in this method: no value, as in the main method
            stats.setdefault("variants", {})[v.name] = m
            n_ok += m is not None
        lines.append(f"Variante {v.name}: {n_ok:,} Ways mit Wert{extras.get(v.name, '')}.")
        if steep:
            steep.sort(reverse=True)
            dropped = sum(net > max_structure_grade for net, _, _ in steep)
            lines.append(
                f"Variante {v.name}: {len(steep)} Bauwerke über {STEEP_STRUCTURE_LOG * 100:g} % netto, "
                f"{dropped} davon über {max_structure_grade * 100:g} % verworfen; steilste: "
                + ", ".join(f"w{wid} {net * 100:.0f} % auf {length:.0f} m" for net, wid, length in steep[:8]))
    return lines


def write_diagnose(path: Path, diagnose: dict, node_lo, node_hi, node_count, records: list[WayRecord]) -> None:
    """OSM-Prüfung als JSON (osm_checks.py); Höhensprünge mit Lage des Knotens."""
    jumps = height_jumps(node_lo, node_hi, node_count)
    by_id = {rec.osm_id: rec for rec in records}
    for n, jump, w_lo, w_hi, count in jumps:
        rec = by_id.get(w_lo)
        hit = np.flatnonzero(rec.node_ids == n) if rec is not None else []
        if not len(hit):
            continue
        lon, lat = rec.coords[int(hit[0])]
        diagnose["hoehenspruenge"].append({
            "node": int(n), "jump_m": round(float(jump), 2), "way_tief": int(w_lo), "way_hoch": int(w_hi),
            "ways": int(count), "hw_tief": rec.highway, "hw_hoch": by_id[w_hi].highway if w_hi in by_id else "",
            "lon": round(float(lon), 7), "lat": round(float(lat), 7),
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump({"version": 1, **diagnose}, fh, ensure_ascii=False)
    log.info("OSM-Prüfung: %d Kreuzungen ohne Knoten, %d Höhensprünge ab 1 m, %d zu steile Bauwerke, "
             "%d Wege zu steil für ihre Straßenklasse → %s",
             len(diagnose["kreuzungen"]), len(diagnose["hoehenspruenge"]), len(diagnose["bauwerke_zu_steil"]),
             len(diagnose["zu_steil_fuer_klasse"]), path)


def default_workers() -> int:
    count = os.process_cpu_count() if hasattr(os, "process_cpu_count") else os.cpu_count()
    return max(1, count or 1)


def chunked(seq: list, size: int):
    for start in range(0, len(seq), size):
        yield seq[start:start + size]


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pbf", required=True, type=Path, help="OSM-PBF-Datei")
    parser.add_argument(
        "--dem", required=True,
        help=("Höhenquelle: GeoTIFF-Pfad, 'mapterhorn' (download.mapterhorn.com), "
              "'mapterhorn:<URL-oder-Ordner>' (Mirror im Mapterhorn-Layout) oder ein einzelnes .pmtiles"),
    )
    parser.add_argument("--dem-zoom", type=int, default=DEFAULT_DEM_ZOOM,
                        help="Zoomstufe für PMTiles-Höhenquellen (Default 14 ≈ 3 m Pixel, 12,5 cm Höhenraster)")
    parser.add_argument("--dem-cache-tiles", type=int, default=DEFAULT_TILE_CACHE,
                        help="Anzahl dekodierter DEM-Kacheln im Speicher, pro Prozess (je ~1 MiB, Default 768)")
    parser.add_argument("--unterfuehrungen", choices=("an", "aus"), default="an",
                        help="Straßen unter Brücken erkennen und dort das DGM nicht verwenden (Default an)")
    parser.add_argument("--unterfuehrung-puffer-m", type=float, default=DEFAULT_UNDERPASS_BUFFER_M,
                        help="Unterführungen: zusätzlich so viele Meter vor und hinter dem Brückendeck maskieren (Default 5)")
    parser.add_argument("--diagnose-json", type=Path, default=None,
                        help="OSM-Prüfung als JSON: Kreuzungen ohne gemeinsamen Knoten, Höhensprünge an Knoten, "
                             "zu steile Brücken/Tunnel (Grundlage für analysis_export.py)")
    parser.add_argument("--rohprofil-bis-m", type=float, default=0.0,
                        help="Diagnose: Rohhöhen für Ways kürzer als dies in die Spalte rohprofil (GeoParquet) schreiben")
    parser.add_argument("--varianten", default="",
                        help=("Zusätzliche Glättungs-Varianten zum Vergleich, kommagetrennt: netz15, netz30, "
                              "netz15_ohne_trend, netz15_sigma300, trend25, valhalla, roh (siehe network_smoothing.py)"))
    parser.add_argument("--network-tile-km", type=float, default=10.0,
                        help="Network variants: solve in square tiles of this size, in parallel "
                             "(Default 10; 0 = the whole network in one piece)")
    parser.add_argument("--network-overlap-m", type=float, default=500.0,
                        help="Network variants: overlap of the tiles in metres (Default 500; the smoothing "
                             "reaches some tens of metres)")
    parser.add_argument("--network-tile-check", action="store_true",
                        help="Network variants: also solve in one piece and log the difference to the tiles")
    parser.add_argument("--workers", type=int, default=0,
                        help="Prozesse fürs Rechnen (Default 0 = alle verfügbaren Kerne, 1 = ohne Worker)")
    parser.add_argument("--out", required=True, type=Path, help="Ziel-CSV")
    parser.add_argument("--out-parquet", type=Path, default=None,
                        help="Optional: GeoParquet mit Geometrie, OSM-Tags und Metriken (streamend geschrieben)")
    parser.add_argument("--out-fgb", type=Path, default=None,
                        help="Optional: FlatGeobuf (für QGIS; hält alle Records im Speicher)")
    parser.add_argument("--resample-m", type=float, default=25.0,
                        help="Maximaler Abstand zwischen Stützpunkten der klassischen Metriken (Default: 25)")
    parser.add_argument("--simplify-m", type=float, default=0.0,
                        help="Douglas-Peucker-Toleranz in Metern für die Geo-Ausgaben (Default 0 = aus)")
    parser.add_argument("--target-crs", default="EPSG:25832",
                        help="Metrisches CRS für Längenberechnung (Default: EPSG:25832 / UTM32N)")
    parser.add_argument("--min-length-m", type=float, default=DEFAULT_MIN_LENGTH_M,
                        help="Mindestlänge in m für Gradient-Berechnung (Default: 15)")
    parser.add_argument("--smooth-window", type=int, default=DEFAULT_SMOOTH_WINDOW,
                        help="Fenster in Samples für Savitzky-Golay in gradient_smooth_pct (Default: 5)")
    parser.add_argument("--smooth-polyorder", type=int, default=DEFAULT_SMOOTH_POLYORDER,
                        help="Polynom-Grad für Savitzky-Golay (< smooth-window, Default: 2)")
    parser.add_argument("--steep-flag-threshold", type=float, default=DEFAULT_STEEP_FLAG_PCT,
                        help="Über diesem gradient_smooth_pct wird is_implausible_grad=1 gesetzt (Default: 30)")
    parser.add_argument("--sample-method", choices=("bilinear", "nearest"), default=DEFAULT_SAMPLE_METHOD,
                        help="Sampling für GeoTIFF-Quellen (PMTiles immer bilinear)")
    parser.add_argument("--wh-spacing-m", type=float, default=DEFAULT_WH_SPACING_M,
                        help="Whittaker: Abtastabstand in Metern (Default: 5)")
    parser.add_argument("--wh-cutoff-m", type=float, default=DEFAULT_WH_CUTOFF_M,
                        help="Whittaker: Glättungslänge als Grenzwellenlänge in Metern (Default: 80)")
    parser.add_argument("--wh-bridge-buffer-m", type=float, default=DEFAULT_WH_BRIDGE_BUFFER_M,
                        help="Whittaker: so viele Meter an Brückenanschlüssen ignorieren, abzüglich des Abstands zum nächsten Brückenende (Default: 15)")
    parser.add_argument("--wh-max-window-m", type=float, default=DEFAULT_WH_MAX_WINDOW_M,
                        help="Whittaker: Fensterlänge für max_grade_wh_pct (Default: 50)")
    parser.add_argument("--gain-hysteresis-m", type=float, default=DEFAULT_GAIN_HYSTERESIS_M,
                        help="Whittaker: Hysterese für elevation_gain/loss_wh_m (Default: 0.5)")
    parser.add_argument("--wh-anchor-max-len-m", type=float, default=DEFAULT_ANCHOR_MAX_LEN_M,
                        help="Netzkontext: Ways kürzer als dies an Nachbarhöhen verankern (Default 80, 0 = aus)")
    parser.add_argument("--wh-anchor-radius-m", type=float, default=DEFAULT_ANCHOR_RADIUS_M,
                        help="Netzkontext: Radius um Kreuzungen für die Höhenschätzung (Default 25)")
    parser.add_argument("--wh-anchor-max-weight", type=float, default=DEFAULT_ANCHOR_MAX_WEIGHT,
                        help="Netzkontext: maximales Gewicht eines Ankers in Samples (Default 20)")
    parser.add_argument("--wh-anchor-min-support", type=float, default=DEFAULT_ANCHOR_MIN_SUPPORT,
                        help="Netzkontext: Mindestzahl stützender Samples der Nachbarn (Default 3)")
    parser.add_argument("--wh-approach-max-len-m", type=float, default=DEFAULT_APPROACH_MAX_LEN_M,
                        help="Brückenzufahrten kürzer als dies wie die Brücke interpolieren (Default 40, 0 = aus)")
    parser.add_argument("--wh-approach-layer-max-len-m", type=float, default=DEFAULT_APPROACH_LAYER_MAX_LEN_M,
                        help="dasselbe für Zufahrten mit layer > 0 (Default 120, 0 = aus)")
    parser.add_argument("--wh-structure-max-grade-pct", type=float, default=DEFAULT_STRUCTURE_MAX_GRADE * 100,
                        help="Interpolierte Brücken/Zufahrten steiler als dies verwerfen (Default 10)")
    parser.add_argument("--wh-class-max-grade",
                        default=",".join(f"{name}={limit * 100:g}" for name, limit in DEFAULT_CLASS_MAX_GRADE),
                        help="Plausible maximum gradient per highway class in %% for short ways (links use their "
                             "base class); steeper ways run straight between their neighbours, else no value "
                             "(empty = off)")
    parser.add_argument("--wh-class-check-max-len-m", type=float, default=DEFAULT_CLASS_CHECK_MAX_LEN_M,
                        help="Plausibility by road class only for ways shorter than this (Default 100)")
    parser.add_argument("--wh-bridge-uncert-max-pct", type=float, default=DEFAULT_BRIDGE_UNCERT_MAX * 100,
                        help="Short ways at a bridge with at least this uncertainty run straight between their "
                             "neighbours (Default 2.5)")
    parser.add_argument("--wh-anchor-gain", type=float, default=DEFAULT_ANCHOR_GAIN,
                        help="Netzkontext: Ankergewicht = gain × stützende Samples (Default 2)")
    parser.add_argument("--uncert-lateral-m", type=float, default=DEFAULT_UNCERT_LATERAL_M,
                        help="Unsicherheit: Profile so weit links/rechts versetzt abtasten (Default 3, 0 = nur Länge/Streuung)")
    parser.add_argument("--uncert-dem-sigma-m", type=float, default=DEFAULT_UNCERT_DEM_SIGMA_M,
                        help="Unsicherheit: Grundgenauigkeit des DGM zwischen nahen Punkten in m (Default 0,1)")
    args = parser.parse_args()

    if args.smooth_window < 3 or args.smooth_window % 2 == 0:
        raise SystemExit("--smooth-window muss eine ungerade Zahl >= 3 sein.")
    if args.smooth_polyorder >= args.smooth_window:
        raise SystemExit("--smooth-polyorder muss kleiner als --smooth-window sein.")
    try:
        variants = [parse_variant(v) for v in args.varianten.split(",") if v.strip()]
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    csv_header = CSV_HEADER + variant_columns(variants)
    pq_fields = PARQUET_FIELDS + [(c, pa.float64()) for c in variant_columns(variants)]

    args.pbf = resolve_input_path(args.pbf)
    dem_spec = resolve_dem_spec(args.dem)
    args.out = resolve_output_path(args.out)
    if args.out_parquet is not None:
        args.out_parquet = resolve_output_path(args.out_parquet)
    if args.out_fgb is not None:
        args.out_fgb = resolve_output_path(args.out_fgb)
        check_fgb_deps()
    if args.diagnose_json is not None:
        args.diagnose_json = resolve_output_path(args.diagnose_json)

    if not args.pbf.exists():
        raise SystemExit(f"PBF nicht gefunden: {args.pbf}")
    for p in (args.out, args.out_parquet, args.out_fgb):
        if p is not None:
            p.parent.mkdir(parents=True, exist_ok=True)

    print_welcome_banner()
    try:
        dem = open_dem(dem_spec, zoom=args.dem_zoom, sample_method=args.sample_method,
                       cache_tiles=args.dem_cache_tiles)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from exc
    log.info("Höhenquelle: %s", dem.describe())

    wh_params = WhParams(
        spacing_m=args.wh_spacing_m,
        cutoff_m=args.wh_cutoff_m,
        bridge_buffer_m=args.wh_bridge_buffer_m,
        max_window_m=args.wh_max_window_m,
        gain_hysteresis_m=args.gain_hysteresis_m,
        anchor_max_len_m=args.wh_anchor_max_len_m,
        anchor_radius_m=args.wh_anchor_radius_m,
        anchor_max_weight=args.wh_anchor_max_weight,
        anchor_min_support=args.wh_anchor_min_support,
        anchor_gain=args.wh_anchor_gain,
        approach_max_len_m=args.wh_approach_max_len_m,
        approach_layer_max_len_m=args.wh_approach_layer_max_len_m,
        structure_max_grade=args.wh_structure_max_grade_pct / 100.0,
        class_max_grade=parse_class_max_grade(args.wh_class_max_grade),
        class_check_max_len_m=args.wh_class_check_max_len_m,
        bridge_uncert_max=args.wh_bridge_uncert_max_pct / 100.0,
        uncert_lateral_m=args.uncert_lateral_m,
        uncert_dem_sigma_m=args.uncert_dem_sigma_m,
    )
    to_metric = Transformer.from_crs("EPSG:4326", args.target_crs, always_xy=True)
    settings = CalcSettings(
        dem_spec=dem_spec,
        dem_zoom=args.dem_zoom,
        sample_method=args.sample_method,
        cache_tiles=args.dem_cache_tiles,
        target_crs=args.target_crs,
        resample_m=args.resample_m,
        min_length_m=args.min_length_m,
        smooth_window=args.smooth_window,
        smooth_polyorder=args.smooth_polyorder,
        steep_flag_pct=args.steep_flag_threshold,
        wh=wh_params,
        keep_profiles=bool(variants),
        rohprofil_max_m=args.rohprofil_bis_m,
    )
    workers = args.workers if args.workers > 0 else default_workers()

    total_ways, decoupled_endnodes = count_relevant_ways(args.pbf)

    collect_tags = args.out_parquet is not None or args.out_fgb is not None
    log.info("Lese Geometrien aus %s ...", args.pbf)
    with tqdm(total=total_ways, desc="Lesen", unit=" ways") as progress:
        collector = WayCollector(progress, collect_tags, collect_structures=args.unterfuehrungen == "an")
        collector.apply_file(str(args.pbf), locations=True)
    records = collector.records
    order = spatial_order(records)

    pq_writer = None
    if args.out_parquet is not None:
        from geo_output import GeoParquetWriter

        pq_writer = GeoParquetWriter(args.out_parquet, pq_fields, simplify_m=args.simplify_m)
    fgb_rows: list[dict] = []
    fgb_coords: list[np.ndarray] = []

    # Knoten, an denen sich mindestens zwei normale Ways treffen
    normal = [r for r in records if not r.decoupled]
    if normal:
        all_nodes = np.concatenate([np.unique(r.node_ids) for r in normal])
        uniq, counts = np.unique(all_nodes, return_counts=True)
        junction_nodes = set(uniq[counts >= 2].tolist())
    else:
        junction_nodes = set()
    query_nodes = junction_nodes | decoupled_endnodes
    shared_nodes: set[int] = set()
    if variants and records:
        # Für den Netzgraphen: alle Knoten, die sich mindestens zwei Ways teilen
        all_nodes = np.concatenate([np.unique(r.node_ids) for r in records])
        uniq, counts = np.unique(all_nodes, return_counts=True)
        shared_nodes = set(uniq[counts >= 2].tolist())
        query_nodes = query_nodes | shared_nodes

    # Endpunkte entkoppelter Ways im metrischen CRS – für den Brückenpuffer
    # auch bei Ways, die nicht direkt an der Brücke hängen.
    struct_tree = None
    struct_pts = [rec.coords[[0, -1]] for rec in records if rec.decoupled]
    if struct_pts:
        from scipy.spatial import cKDTree

        pts = np.concatenate(struct_pts)
        sx, sy = to_metric.transform(pts[:, 0], pts[:, 1])
        struct_tree = cKDTree(np.column_stack([sx, sy]))

    # Reihenfolge: normale Ways räumlich sortiert für Pass A; entkoppelte
    # (Brücken/Tunnel) warten auf die Interpolation am Schluss.
    normal_idx = [int(i) for i in order if not records[i].decoupled]
    deferred: list[WayRecord] = [records[i] for i in order if records[i].decoupled]

    # Brückenpuffer nach Abstand: für alle Way-Enden auf einmal
    buf = wh_params.bridge_buffer_m
    end_mask = np.zeros((len(normal_idx), 2))
    if struct_tree is not None and buf > 0 and normal_idx:
        ends = np.concatenate([records[i].coords[[0, -1]] for i in normal_idx])
        ex, ey = to_metric.transform(ends[:, 0], ends[:, 1])
        d, _ = struct_tree.query(np.column_stack([ex, ey]))
        end_mask = np.maximum(0.0, buf - np.asarray(d, dtype=float).reshape(-1, 2))

    def metric(coord_list):
        allc = np.concatenate(coord_list)
        ux, uy = to_metric.transform(allc[:, 0], allc[:, 1])
        xy = np.column_stack([ux, uy])
        return np.split(xy, np.cumsum([len(c) for c in coord_list])[:-1])

    road_xy = None
    if normal_idx and ((args.unterfuehrungen == "an" and collector.structures) or args.diagnose_json):
        road_xy = metric([records[i].coords for i in normal_idx])

    # OSM-Prüfung: Straßen, die sich ohne gemeinsamen Knoten kreuzen
    diagnose: dict | None = None
    if args.diagnose_json is not None:
        t_c = time.perf_counter()
        crossings = find_unconnected_crossings(
            road_xy or [], [records[i].node_ids for i in normal_idx],
            [records[i].layer for i in normal_idx], [records[i].highway for i in normal_idx],
        )
        diagnose = {"kreuzungen": [], "hoehenspruenge": [], "bauwerke_zu_steil": [], "zu_steil_fuer_klasse": []}
        to_wgs84 = Transformer.from_crs(args.target_crs, "EPSG:4326", always_xy=True)
        for ka, kb, x, y in crossings:
            ra, rb = records[normal_idx[ka]], records[normal_idx[kb]]
            lon, lat = to_wgs84.transform(x, y)
            diagnose["kreuzungen"].append({
                "a": ra.osm_id, "b": rb.osm_id, "hw_a": ra.highway, "hw_b": rb.highway,
                "layer": ra.layer, "layer_b": rb.layer, "lon": round(lon, 7), "lat": round(lat, 7),
            })
        n_other = sum(1 for c in diagnose["kreuzungen"] if c["layer"] != c["layer_b"])
        log.info("OSM-Prüfung: %d Kreuzungen ohne gemeinsamen Knoten und ohne Brücke/Tunnel, davon %d auf "
                 "verschiedenem layer (%.1f s).", len(crossings), n_other, time.perf_counter() - t_c)

    # Unterführungen: Straßen unter Brücken (Bahn, Straße, Weg …)
    under_by_k = {}
    if args.unterfuehrungen == "an" and collector.structures and normal_idx:
        t_u = time.perf_counter()
        under_by_k = find_underpasses(
            road_xy,
            [records[i].node_ids for i in normal_idx],
            collector.structures,
            metric([st.coords for st in collector.structures]),
            args.unterfuehrung_puffer_m,
            road_layers=[records[i].layer for i in normal_idx],
        )
        kinds = defaultdict(int)
        for u in under_by_k.values():
            kinds[u.kind or "Nachbar"] += 1
        log.info("Unterführungen: %d Ways unter Brücken (%s), %d Brücken und Brückenflächen gelesen (%.1f s).",
                 len(under_by_k), ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) or "keine",
                 len(collector.structures), time.perf_counter() - t_u)

    def way_task(k: int) -> WayTask:
        rec = records[normal_idx[k]]
        return WayTask(
            coords=rec.coords,
            layer=rec.layer,
            drop_first=int(rec.node_ids[0]) in decoupled_endnodes,
            drop_last=int(rec.node_ids[-1]) in decoupled_endnodes,
            mask_first=float(end_mask[k, 0]),
            mask_last=float(end_mask[k, 1]),
            query_idx=[i for i, n in enumerate(rec.node_ids.tolist()) if n in query_nodes],
            under=under_by_k[k].intervals if k in under_by_k else (),
            highway=rec.highway,
        )

    def task_chunks(size: int):
        for start in range(0, len(normal_idx), size):
            yield [way_task(k) for k in range(start, min(start + size, len(normal_idx)))]

    # Blöcke: zusammenhängende Stücke der räumlichen Reihenfolge, damit jeder
    # Worker nur einen Teil der DEM-Kacheln dekodiert; ~8 Blöcke je Worker.
    if workers > 1:
        block = max(200, min(20_000, math.ceil(len(normal_idx) / (workers * 8))))
    else:
        block = 2_000
    log.info("Rechne mit %d %s, Blöcke à %d Ways.", workers, "Prozessen" if workers > 1 else "Prozess", block)

    node_sum_r: dict[int, float] = defaultdict(float)
    node_sum_rh: dict[int, float] = defaultdict(float)
    approaches: list[tuple[WayRecord, dict, bool]] = []
    short_ways: list[tuple[WayRecord, dict, bool]] = []
    anchor_on = wh_params.anchor_max_len_m > 0
    dem_stats: dict[str, int] = defaultdict(int)

    pending: list[tuple[WayRecord, dict, bool]] = []
    node_lo: dict[int, tuple[float, int]] = {}
    node_hi: dict[int, tuple[float, int]] = {}
    node_count: dict[int, int] = defaultdict(int)

    def emit(rec: WayRecord, stats: dict, bridge_adjacent: bool) -> None:
        if variants:
            # Varianten brauchen das ganze Netz: erst am Schluss schreiben
            pending.append((rec, stats, bridge_adjacent))
            return
        write_row(rec, stats, bridge_adjacent)

    def write_row(rec: WayRecord, stats: dict, bridge_adjacent: bool) -> None:
        row = build_row(rec, stats, bridge_adjacent)
        writer.writerow(csv_cells(row))
        if pq_writer is not None or args.out_fgb is not None:
            prow = parquet_row(row, rec.tags)
            if pq_writer is not None:
                pq_writer.add(prow, rec.coords)
            if args.out_fgb is not None:
                fgb_rows.append(prow)
                fgb_coords.append(rec.coords)

    runner = Runner(settings, workers, dem=dem)
    try:
        with args.out.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(csv_header)

            # Pass A: alle normalen Ways; Höhen an Kreuzungen sammeln
            with tqdm(total=len(records), desc="Rechnen", unit=" ways") as progress:
                progress.update(len(deferred))
                pos = 0
                for results, block_stats in runner.imap(pass_a_chunk, task_chunks(block)):
                    for key, value in block_stats.items():
                        dem_stats[key] += value
                    for kind, is_adjacent, stats in results:
                        rec = records[normal_idx[pos]]
                        u = under_by_k.get(pos)
                        if u is not None:
                            stats["underpass_kind"] = u.kind or None  # leer: nur Nachbar am Fußabdruck
                            stats["underpass_m"] = round(u.length_m, 1)
                        pos += 1
                        if kind == "approach":
                            # Kurze bzw. aufgeständerte Zufahrt einer Brücke/eines Tunnels:
                            # eigenes Profil ist vom Bauwerk verfälscht → wie das Bauwerk
                            # zwischen verlässlichen Knoten interpolieren. Die Netz-Varianten
                            # behandeln sie ebenso (compute_variants).
                            stats["approach"] = True
                            approaches.append((rec, stats, is_adjacent))
                            continue
                        for i, (h, r, _s) in stats["node_elev"].items():
                            n = int(rec.node_ids[i])
                            node_sum_r[n] += r
                            node_sum_rh[n] += r * h
                            if diagnose is not None and r >= wh_params.anchor_min_support:
                                lo = node_lo.get(n)
                                if lo is None or h < lo[0]:
                                    node_lo[n] = (h, rec.osm_id)
                                hi = node_hi.get(n)
                                if hi is None or h > hi[0]:
                                    node_hi[n] = (h, rec.osm_id)
                                node_count[n] += 1
                        if kind == "short":
                            short_ways.append((rec, stats, is_adjacent))
                        else:
                            emit(rec, stats, is_adjacent)
                    progress.update(len(results))

            # Pass B: kurze Ways an den Höhen der Nachbarn verankern
            n_anchored = 0
            jobs = []
            for rec, stats, is_adjacent in short_ways:
                anchors = []
                for i, (h_own, r_own, s_n) in stats["node_elev"].items():
                    n = int(rec.node_ids[i])
                    if n not in junction_nodes:
                        continue
                    r_other = node_sum_r[n] - r_own
                    if r_other < wh_params.anchor_min_support:
                        continue
                    h_other = (node_sum_rh[n] - r_own * h_own) / r_other
                    anchors.append((s_n, h_other, min(wh_params.anchor_gain * r_other, wh_params.anchor_max_weight)))
                job = (stats["wh_raw"], anchors, stats["length_m"]) if anchors and stats["wh"] is not None else None
                jobs.append(job)
            short_block = max(500, math.ceil(len(short_ways) / (workers * 4))) if workers > 1 else 5_000
            done = 0
            blocks = list(chunked(list(range(len(short_ways))), short_block))
            payloads = ([jobs[k] for k in ks if jobs[k] is not None] for ks in blocks)
            for ks, results in zip(blocks, runner.imap(pass_b_chunk, payloads)):
                res = iter(results)
                for k in ks:
                    rec, stats, is_adjacent = short_ways[k]
                    if jobs[k] is not None:
                        anchored = next(res)
                        if anchored is not None:
                            anchored["noise_rms_m"] = stats["wh"]["noise_rms_m"]
                            stats["wh"] = anchored
                            stats["anchored"] = True
                            n_anchored += 1
                    stats["wh_raw"] = None
                    emit(rec, stats, is_adjacent)
                    done += 1
            short_ways.clear()
            if anchor_on:
                log.info("Netzkontext: %d von %d kurzen Ways an Nachbarhöhen verankert.",
                         n_anchored, done)

            # Brücken/Tunnel und ihre kurzen Zufahrten: Knotenhöhen zwischen
            # verlässlichen Knoten interpolieren, dann Kennzahlen ableiten.
            if deferred or approaches:
                vertex_set = set(decoupled_endnodes)
                for rec, _, _ in approaches:
                    vertex_set.update((int(rec.node_ids[0]), int(rec.node_ids[-1])))
                edges = []
                for rec in [*deferred, *(r for r, _, _ in approaches)]:
                    mx, my = to_metric.transform(rec.coords[:, 0], rec.coords[:, 1])
                    cum = np.concatenate(([0.0], np.cumsum(np.hypot(np.diff(mx), np.diff(my)))))
                    edges.extend(split_edges(rec.node_ids, cum, vertex_set))
                known = {n: node_sum_rh[n] / node_sum_r[n] for n in vertex_set if node_sum_r.get(n, 0) > 0}
                elev = harmonic_interpolation(edges, known)
                n_ok = 0
                max_grade = wh_params.structure_max_grade
                n_implausible = 0
                for rec in deferred:
                    stats = decoupled_stats(rec, to_metric, elev, vertex_set, args.min_length_m)
                    if stats["wh"] is not None and abs(stats["wh"]["grade_wh_net"]) > max_grade:
                        # Anschlussknoten auf verschiedenen Ebenen (z. B. Rampe vs. Straße
                        # darunter): lieber kein Wert als eine erfundene Steigung.
                        if diagnose is not None:
                            mid = rec.coords[len(rec.coords) // 2]
                            diagnose["bauwerke_zu_steil"].append({
                                "way": rec.osm_id, "net_pct": round(stats["wh"]["grade_wh_net"] * 100.0, 1),
                                "length_m": round(stats["length_m"], 1), "highway": rec.highway,
                                "lon": round(float(mid[0]), 7), "lat": round(float(mid[1]), 7),
                            })
                        stats["wh"] = None
                        n_implausible += 1
                    n_ok += stats["wh"] is not None
                    emit(rec, stats, False)
                n_app = 0
                # Diagnose: Ways ganz unter einer Brücke – zwischen zwei Höhen interpoliert,
                # nur an einer Höhe hängend (dann flach) oder ganz ohne?
                under_ends = [0, 0, 0]
                for rec, stats, _ in approaches:
                    if stats.get("underpass_m") is not None and stats["wh"] is None:
                        h0, h1 = elev.get(int(rec.node_ids[0])), elev.get(int(rec.node_ids[-1]))
                        under_ends[2 if h0 is None or h1 is None else (1 if abs(h1 - h0) < 1e-6 else 0)] += 1
                reasons: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # Ways, interpoliert, ohne Wert
                for rec, stats, is_adjacent in approaches:
                    interp = decoupled_stats(rec, to_metric, elev, vertex_set, args.min_length_m)
                    own = stats["wh"]
                    limit = stats.get("class_max_grade")
                    tally = reasons[stats.get("approach_reason", "Zufahrt")]
                    tally[0] += 1
                    choice = approach_choice(own, interp["wh"], limit, max_grade)
                    if choice == "interp":
                        stats["wh"] = interp["wh"]
                        stats["anchored"] = True
                        # ganz aus der Interpolation: nichts vom eigenen DGM-Profil zählt
                        stats["dem_masked_iv"] = f"0.0-{stats['length_m']:.1f}"
                        # Wert stammt aus der Interpolation, nicht aus dem eigenen
                        # Profil – dessen Unsicherheit sagt darüber nichts aus.
                        stats["uncert"] = None
                        n_app += 1
                        tally[1] += 1
                    elif choice == "none":
                        # Too steep for its road class even between its neighbours
                        # (e.g. a link between two levels of an interchange): no value
                        # rather than an impossible slope; listed in the OSM check.
                        if diagnose is not None:
                            mid = rec.coords[len(rec.coords) // 2]
                            diagnose["zu_steil_fuer_klasse"].append({
                                "way": rec.osm_id, "pct": round(own["gradient_wh"] * 100.0, 1),
                                "interp_pct": (round(interp["wh"]["gradient_wh"] * 100.0, 1)
                                               if interp["wh"] is not None else None),
                                "limit_pct": round(limit * 100.0, 1),
                                "length_m": round(stats["length_m"], 1), "highway": rec.highway,
                                "lon": round(float(mid[0]), 7), "lat": round(float(mid[1]), 7),
                            })
                        stats["wh"] = None
                        stats["uncert"] = None
                        tally[2] += 1
                    # Zufahrten hängen an einer Brücke; Wege unter einer Brücke nicht unbedingt
                    emit(rec, stats, is_adjacent)
                log.info("Brücken/Tunnel/überdeckt: %d Ways, %d davon interpoliert (%d unplausibel verworfen); "
                         "Zufahrten: %d von %d interpoliert.", len(deferred), n_ok, n_implausible, n_app, len(approaches))
                log.info("Zwischen den Nachbarn statt aus dem eigenen Profil: %s.", "; ".join(
                    f"{reason} {n:,} (interpoliert {i:,}, ohne Wert {d:,})"
                    for reason, (n, i, d) in sorted(reasons.items())) or "keine")
                if sum(under_ends):
                    log.info("Unterführungen: %d Ways ganz unter einer Brücke; zwischen zwei Höhen interpoliert: %d, "
                             "nur eine Höhe (flach): %d, ohne Höhe: %d.", sum(under_ends), *under_ends)

            if diagnose is not None:
                write_diagnose(args.diagnose_json, diagnose, node_lo, node_hi, node_count, records)

            if variants:
                for line in compute_variants(pending, variants, to_metric, dem, args.target_crs, shared_nodes,
                                             args.min_length_m, wh_params.structure_max_grade, runner=runner,
                                             tile_m=args.network_tile_km * 1000.0, overlap_m=args.network_overlap_m,
                                             tile_check=args.network_tile_check):
                    log.info(line)
                for rec, stats, is_adjacent in pending:
                    write_row(rec, stats, is_adjacent)
                pending.clear()

    except BaseException:
        runner.close(cancel=True)
        raise
    runner.close()

    if pq_writer is not None:
        pq_writer.close()
        log.info("GeoParquet geschrieben: %s (%d Zeilen)", args.out_parquet, pq_writer.count)
    if isinstance(dem, MapterhornDem):
        log.info("DEM-Kacheln: %s", dict(dem_stats))
    log.info(
        "Fertig. %d Ways verarbeitet, %d übersprungen. Ergebnis: %s",
        len(records), collector.skipped, args.out,
    )
    if args.out_fgb is not None:
        write_flatgeobuf(fgb_rows, fgb_coords, args.out_fgb, simplify_m=args.simplify_m)
    dem.close()
    log_peak_memory()


def log_peak_memory() -> None:
    """Peak resident memory of this process and of the largest worker (Linux/macOS)."""
    try:
        import resource
    except ImportError:  # Windows
        return
    scale = 1024 if sys.platform != "darwin" else 1  # ru_maxrss: KiB on Linux, bytes on macOS
    own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale / 1e9
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale / 1e9
    log.info("Speicher: Hauptprozess höchstens %.1f GB, größter Worker %.1f GB.", own, child)


if __name__ == "__main__":
    main()

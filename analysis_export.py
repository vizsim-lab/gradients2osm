"""
Analyse-Datei für die Viz: vorausgewählte Wege der ganzen Region und die
OSM-Prüfung, als eine JSON-Datei neben den Kacheln (<name>.analyse.json).

    uv run python analysis_export.py --parquet output/berlin.parquet \
        --diagnose output/berlin_diagnose.json --out viz/data/berlin.analyse.json \
        --markdown output/pruefung.md

Vorausgewählt (nur Klassen, die in den Kacheln landen):
- kurze Wege (< 100 m) mit mindestens 4 % in einer der Kenngrößen,
- Wege, bei denen zwei Kenngrößen um mindestens 3 Prozentpunkte auseinanderliegen.
Damit kann die Viz „Steilste kurze“ und „Größte Abweichung“ für die ganze
Region zeigen, ohne alle Kacheln zu laden. Höchstens --max-wege Einträge.

Die OSM-Prüfung kommt aus way_gradients.py --diagnose-json (osm_checks.py).
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from osm_checks import NOT_IN_TILES

CLASSIC = ("gradient_smooth_pct", "gradient_abs_avg_pct", "gradient_endpoint_pct")
BASE_METRICS = ("gradient_wh_pct", *CLASSIC)
VARIANT_RE = re.compile(r"(netz|trend|valhalla|roh)\w*_gradient_pct")
INFO_FIELDS = ("length_m", "highway", "name", "ref", "is_bridge_or_tunnel", "is_bridge_adjacent", "is_anchored",
               "grade_uncert_pct", "underpass_kind", "dem_masked_iv")
STEEP_MAX_LEN_M = 100.0
STEEP_MIN_PCT = 4.0
DIFF_MIN_PP = 3.0
OSM = "https://www.openstreetmap.org"


def metric_columns(names: list[str]) -> list[str]:
    return [c for c in BASE_METRICS if c in names] + sorted(c for c in names if VARIANT_RE.fullmatch(c))


def select_ways(table, metrics: list[str], max_ways: int) -> tuple[np.ndarray, dict]:
    """Indizes der vorausgewählten Zeilen (wichtigste zuerst) und Kennzahlen zur Auswahl."""
    n = table.num_rows
    hw = np.array(table.column("highway").to_pylist(), dtype=object)
    in_tiles = np.array([h not in NOT_IN_TILES for h in hw])
    length = table.column("length_m").to_numpy(zero_copy_only=False).astype(float)
    structure = np.array(table.column("is_bridge_or_tunnel").to_pylist(), dtype=bool)
    values = np.column_stack([table.column(c).to_numpy(zero_copy_only=False).astype(float) for c in metrics]) \
        if metrics else np.full((n, 0), np.nan)
    # Bauwerke: die klassischen Kenngrößen sind dort 0 und sagen nichts
    cmp_values = values.copy()
    for j, c in enumerate(metrics):
        if c in CLASSIC:
            cmp_values[structure, j] = np.nan
    with np.errstate(all="ignore"):
        vmax = np.nanmax(np.where(np.isfinite(values), values, -np.inf), axis=1) if metrics else np.full(n, -np.inf)
        cmax = np.nanmax(np.where(np.isfinite(cmp_values), cmp_values, -np.inf), axis=1) if metrics else vmax
        cmin = np.nanmin(np.where(np.isfinite(cmp_values), cmp_values, np.inf), axis=1) if metrics else vmax
        spread = np.where(np.isfinite(cmax) & np.isfinite(cmin), cmax - cmin, 0.0)
    steep = in_tiles & (length < STEEP_MAX_LEN_M) & (vmax >= STEEP_MIN_PCT)
    diff = in_tiles & (spread >= DIFF_MIN_PP)
    chosen = np.flatnonzero(steep | diff)
    score = np.maximum(np.where(steep, vmax, 0.0), np.where(diff, spread, 0.0))[chosen]
    order = chosen[np.argsort(-score, kind="stable")]
    info = {"steil": int(steep.sum()), "abweichung": int(diff.sum()), "gesamt": int(len(chosen)),
            "gekappt": max(0, int(len(chosen)) - max_ways)}
    return order[:max_ways], info


def bounds_of(geometry_column, rows: np.ndarray) -> np.ndarray:
    import shapely

    wkb = geometry_column.take(rows).to_pylist()
    return shapely.bounds(shapely.from_wkb(wkb))


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float):
        return None if not np.isfinite(v) else round(v, 1)
    if isinstance(v, (np.floating,)):
        return None if not np.isfinite(v) else round(float(v), 1)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    return v


def load_diagnose(paths: list[Path]) -> dict | None:
    """Prüf-Dateien (eine je Region) zu einer zusammenlegen."""
    merged = None
    for path in paths:
        if not path.exists():
            continue
        d = json.loads(path.read_text(encoding="utf-8"))
        if merged is None:
            merged = {"kreuzungen": [], "hoehenspruenge": [], "bauwerke_zu_steil": [], "zu_steil_fuer_klasse": []}
        for key in merged:
            merged[key].extend(d.get(key, []))
    if merged is not None:
        merged["hoehenspruenge"].sort(key=lambda j: -j["jump_m"])
    return merged


def build(parquet: Path, diagnose: list[Path] | Path | None, max_ways: int = 20_000) -> dict:
    schema = pq.read_schema(parquet)
    metrics = metric_columns(schema.names)
    cols = ["osm_id", *metrics, *[c for c in INFO_FIELDS if c in schema.names], "geometry"]
    table = pq.read_table(parquet, columns=cols)
    rows, info = select_ways(table, metrics, max_ways)
    fields = ["osm_id", *metrics, *[c for c in INFO_FIELDS if c in schema.names]]
    data = {f: table.column(f).take(rows).to_pylist() for f in fields}
    bbox = bounds_of(table.column("geometry"), rows) if len(rows) else np.zeros((0, 4))
    ways = []
    for i in range(len(rows)):
        ways.append([*(_clean(data[f][i]) if f != "osm_id" else int(data[f][i]) for f in fields),
                     [round(float(v), 6) for v in bbox[i]]])
    out = {
        "version": 1,
        "erstellt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"),
        "auswahl": {
            "steil_kuerzer_als_m": STEEP_MAX_LEN_M, "steil_ab_pct": STEEP_MIN_PCT,
            "abweichung_ab_pp": DIFF_MIN_PP, **info,
        },
        "felder": [*fields, "bbox"],
        "wege": ways,
        "pruefung": None,
    }
    paths = [diagnose] if isinstance(diagnose, Path) else list(diagnose or [])
    d = load_diagnose(paths)
    if d is not None:
        jumps = [j for j in d.get("hoehenspruenge", [])
                 if j.get("hw_tief") not in NOT_IN_TILES or j.get("hw_hoch") not in NOT_IN_TILES]
        out["pruefung"] = {
            "kreuzungen": d.get("kreuzungen", []),
            "hoehenspruenge": jumps[:2000],
            "bauwerke_zu_steil": sorted(d.get("bauwerke_zu_steil", []), key=lambda b: -abs(b["net_pct"])),
            "zu_steil_fuer_klasse": sorted(d.get("zu_steil_fuer_klasse", []), key=lambda w: -w["pct"]),
        }
    return out


def to_markdown(doc: dict, top: int = 10) -> str:
    a = doc["auswahl"]
    lines = ["## OSM-Prüfung und Analyse-Datei\n",
             f"Analyse-Datei: {a['gesamt']:,} vorausgewählte Wege ({a['steil']:,} kurz und ab {a['steil_ab_pct']:g} % "
             f"in einer Kenngröße, {a['abweichung']:,} mit ≥ {a['abweichung_ab_pp']:g} pp Abweichung"
             + (f", {a['gekappt']:,} gekappt" if a["gekappt"] else "") + ").\n"]
    p = doc.get("pruefung")
    if not p:
        lines.append("_Keine OSM-Prüfung (way_gradients.py ohne --diagnose-json)._\n")
        return "\n".join(lines)
    same = sum(1 for c in p["kreuzungen"] if c.get("layer") == c.get("layer_b", c.get("layer")))
    lines += [
        "| Prüfung | Anzahl |", "|---|---|",
        f"| Kreuzungen ohne gemeinsamen Knoten, gleicher layer, keine Brücke/Tunnel | {same:,} |",
        f"| Kreuzungen auf verschiedenem layer, aber ohne Brücke/Tunnel | {len(p['kreuzungen']) - same:,} |",
        f"| Höhensprünge ab 1 m an Knoten | {len(p['hoehenspruenge']):,} |",
        f"| Brücken/Tunnel ohne Wert, weil zu steil | {len(p['bauwerke_zu_steil']):,} |",
        f"| Kurze Wege ohne Wert, weil zu steil für ihre Straßenklasse | {len(p.get('zu_steil_fuer_klasse', [])):,} |", "",
    ]
    if p["hoehenspruenge"]:
        lines += [f"Größte Höhensprünge an Knoten (die {min(top, len(p['hoehenspruenge']))} größten):\n",
                  "| Knoten | Sprung m | Ways | tiefer Way | höherer Way |", "|---|---|---|---|---|"]
        for j in p["hoehenspruenge"][:top]:
            lines.append(f"| [{j['node']}]({OSM}/node/{j['node']}) | {j['jump_m']:.1f} | {j['ways']} | "
                         f"[{j['way_tief']}]({OSM}/way/{j['way_tief']}) {j['hw_tief']} | "
                         f"[{j['way_hoch']}]({OSM}/way/{j['way_hoch']}) {j['hw_hoch']} |")
        lines.append("")
    if p["bauwerke_zu_steil"]:
        lines += ["Brücken/Tunnel ohne Wert, weil die Interpolation zu steil wäre:\n",
                  "| Way | highway | Länge m | netto % |", "|---|---|---|---|"]
        for b in p["bauwerke_zu_steil"][:top]:
            lines.append(f"| [{b['way']}]({OSM}/way/{b['way']}) | {b['highway']} | {b['length_m']:.0f} | {b['net_pct']:.1f} |")
        lines.append("")
    if p.get("zu_steil_fuer_klasse"):
        lines += ["Kurze Wege ohne Wert, weil sie auch zwischen ihren Nachbarn zu steil für ihre Straßenklasse wären:\n",
                  "| Way | highway | Länge m | eigenes Profil % | zwischen den Nachbarn % | Grenze % |",
                  "|---|---|---|---|---|---|"]
        for w in p["zu_steil_fuer_klasse"][:top]:
            between = "–" if w.get("interp_pct") is None else f"{w['interp_pct']:.1f}"
            lines.append(f"| [{w['way']}]({OSM}/way/{w['way']}) | {w['highway']} | {w['length_m']:.0f} | "
                         f"{w['pct']:.1f} | {between} | {w['limit_pct']:g} |")
        lines.append("")
    if p["kreuzungen"]:
        lines += [f"Kreuzungen ohne gemeinsamen Knoten (die ersten {min(top, len(p['kreuzungen']))}):\n",
                  "| Way A | Way B | layer |", "|---|---|---|"]
        for c in p["kreuzungen"][:top]:
            layers = c["layer"] if c.get("layer_b", c["layer"]) == c["layer"] else f"{c['layer']} / {c['layer_b']}"
            lines.append(f"| [{c['a']}]({OSM}/way/{c['a']}) {c['hw_a']} | [{c['b']}]({OSM}/way/{c['b']}) {c['hw_b']} "
                         f"| {layers} |")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--parquet", type=Path, required=True, help="GeoParquet aus way_gradients.py")
    ap.add_argument("--diagnose", type=Path, nargs="*", default=[],
                    help="JSON aus way_gradients.py --diagnose-json (auch mehrere, eine je Region)")
    ap.add_argument("--out", type=Path, required=True, help="Ziel, z. B. viz/data/<name>.analyse.json")
    ap.add_argument("--max-wege", type=int, default=20_000)
    ap.add_argument("--markdown", type=Path, default=None, help="Zusammenfassung für den Bericht")
    args = ap.parse_args()
    doc = build(args.parquet, args.diagnose, args.max_wege)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size = args.out.stat().st_size / 1e6
    print(f"{args.out}: {len(doc['wege']):,} Wege, {size:.1f} MB")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(to_markdown(doc), encoding="utf-8")


if __name__ == "__main__":
    main()

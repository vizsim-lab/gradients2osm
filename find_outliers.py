"""
Ausreißer-Bericht für kurze Ways mit auffällig hoher Steigung.

    uv run python find_outliers.py \
        --run ohne_anker=output/z14_ohne_anker.parquet \
        --run mit_anker=output/z14.parquet \
        --markdown output/ausreisser.md

Der letzte Run ist die Referenz für die Liste der Kandidaten; alle Runs
erscheinen als Spalten, damit man vorher/nachher vergleichen kann.
Kategorien: Brückennähe, unter einer Brücke (Unterführung), Verankerung,
service-Unterart, layer/level/covered, Unsicherheit.

Rohprofil (wenn way_gradients.py mit --rohprofil-bis-m lief): die Höhen aus
dem DGM alle ~5 m als Mini-Diagramm, in [ ] was nicht verwendet wurde (unter
einer Brücke oder am Brückenanschluss). Ein Buckel unter einer Brücke ist
fast immer ein Fehler im DGM – Straßen steigen unter Brücken nicht an; eine
Senke kann echt sein (tiefergelegte Durchfahrt).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from profile_smoothing import DEFAULT_GAIN_HYSTERESIS_M

LINK = "https://www.openstreetmap.org/way/{}"
# Diese Klassen landen nicht in den Kacheln (siehe build_pmtiles.sh, -j)
NOT_IN_TILES = {"service", "footway", "path", "steps", "bridleway", "corridor", "construction", "proposed"}


# Spalten einer Glättungs-Variante (--varianten in way_gradients.py) und
# die Spalten der Hauptvariante, deren Rolle sie im Bericht übernehmen
VARIANT_COLUMN_MAP = {
    "gradient_pct": "gradient_wh_pct",
    "net_pct": "grade_wh_net_pct",
    "max_pct": "max_grade_wh_pct",
    "gain_m": "elevation_gain_wh_m",
    "loss_m": "elevation_loss_wh_m",
}


def apply_variant(df: pd.DataFrame, variant: str) -> pd.DataFrame:
    """
    Ersetzt die Spalten der Hauptvariante durch die einer Glättungs-Variante,
    damit alle Auswertungen unverändert laufen. "sg" steht für die alte
    Savitzky-Golay-Spalte (ohne Netto-Steigung), "endpunkt" für die Höhen nur an
    den Enden des Ways, wie MATSim heute aus den Höhen der Linkknoten rechnet.
    """
    df = df.copy()
    if variant == "sg":
        df["gradient_wh_pct"] = df["gradient_smooth_pct"]
        for col in ("grade_wh_net_pct", "max_grade_wh_pct", "elevation_gain_wh_m", "elevation_loss_wh_m"):
            df[col] = float("nan")
    elif variant == "endpunkt":
        if "grade_endpoint_net_pct" not in df.columns:
            raise SystemExit("Variante 'endpunkt' braucht die Spalte grade_endpoint_net_pct (neuere Läufe)")
        df["gradient_wh_pct"] = df["gradient_endpoint_pct"]
        df["grade_wh_net_pct"] = df["grade_endpoint_net_pct"]
        df["max_grade_wh_pct"] = df["gradient_endpoint_pct"]
        # Auf und Ab gibt es nur von Ende zu Ende; mit derselben Hysterese wie bei den Varianten
        rise = df["grade_endpoint_net_pct"] / 100.0 * df["length_m"]
        df["elevation_gain_wh_m"] = rise.where(rise >= DEFAULT_GAIN_HYSTERESIS_M, 0.0).where(rise.notna())
        df["elevation_loss_wh_m"] = (-rise).where(-rise >= DEFAULT_GAIN_HYSTERESIS_M, 0.0).where(rise.notna())
    else:
        missing = [f"{variant}_{k}" for k in VARIANT_COLUMN_MAP if f"{variant}_{k}" not in df.columns]
        if missing:
            raise SystemExit(f"Variante {variant!r} fehlt in der Datei (Spalten {', '.join(missing)})")
        for suffix, target in VARIANT_COLUMN_MAP.items():
            df[target] = df[f"{variant}_{suffix}"]
    if "is_anchored" in df.columns:
        df["is_anchored"] = False  # gehört zur Hauptvariante
    return df


def load(spec) -> pd.DataFrame:
    """PFAD (.parquet oder .csv), optional PFAD#VARIANTE."""
    path, _, variant = str(spec).partition("#")
    path = Path(path)
    if path.suffix == ".parquet":
        df = pd.read_parquet(path)
        df = df.drop(columns=[c for c in ("geometry",) if c in df.columns])
    else:
        df = pd.read_csv(path)
    df["osm_id"] = df["osm_id"].astype("int64")
    for flag in ("is_bridge_or_tunnel", "is_bridge_adjacent", "is_implausible_grad", "is_anchored"):
        if flag in df.columns:
            df[flag] = df[flag].fillna(False).astype(bool)
    df = df.set_index("osm_id")
    return apply_variant(df, variant) if variant else df


SPARK = "▁▂▃▄▅▆▇█"
UNDER_LABEL = {"Bahn": "Bahnbrücke", "Straße": "Straßenbrücke", "Weg": "Fuß-/Radwegbrücke", "sonstige": "Brücke"}


def sparkline(profile: str | None) -> str:
    """'45.8 [47.3] 45.2' → Mini-Diagramm mit [ ] um nicht verwendete Stücke, dazu die Spanne."""
    if not isinstance(profile, str) or not profile.strip():
        return "–"
    vals: list[tuple[float, bool]] = []
    for tok in profile.split():
        masked = tok.startswith("[")
        try:
            vals.append((float(tok.strip("[]")), masked))
        except ValueError:
            vals.append((float("nan"), masked))
    finite = [v for v, _ in vals if v == v]
    if not finite:
        return "–"
    lo, hi = min(finite), max(finite)
    span = hi - lo
    out, inside = [], False
    for v, masked in vals:
        if masked and not inside:
            out.append("[")
        if not masked and inside:
            out.append("]")
        inside = masked
        if v != v:
            out.append("·")
        else:
            out.append(SPARK[min(len(SPARK) - 1, int((v - lo) / span * len(SPARK))) if span > 0 else 0])
    if inside:
        out.append("]")
    return f"`{''.join(out)}` {lo:.1f}–{hi:.1f}"


def underpass_note(kind, metres) -> str | None:
    if isinstance(kind, str) and kind:
        return f"unter {UNDER_LABEL.get(kind, 'Brücke')}"
    if metres is not None and pd.notna(metres):
        return "an Brücke (maskiert)"
    return None


def tag(df: pd.DataFrame, key: str) -> pd.Series:
    if key in df.columns:
        return df[key]
    if "tags_json" not in df.columns:
        return pd.Series(None, index=df.index, dtype=object)
    return df["tags_json"].map(lambda s: json.loads(s).get(key) if isinstance(s, str) else None)


def build_report(runs: dict[str, pd.DataFrame], metric: str, max_len: float, min_grade: float, top: int,
                 include_all: bool = False, info_run: str | None = None, title: str | None = None) -> str:
    """
    info_run: aus diesem Run kommen Unterführung und Rohprofil (Default: die
    Referenz) – so lässt sich die Liste eines Laufs ohne Erkennung mit den
    Angaben des Laufs mit Erkennung zeigen.
    """
    if not include_all:
        runs = {k: v[~v["highway"].isin(NOT_IN_TILES)] for k, v in runs.items()}
    names = list(runs)
    ref_name = names[-1]
    ref = runs[ref_name]
    info = runs[info_run] if info_run else ref
    scope = "alle Ways" if include_all else "nur Klassen, die in den Kacheln landen (ohne service, footway …)"
    heading = title or f"Kurze Ways mit hoher Steigung (< {max_len:.0f} m, `{metric}` ≥ {min_grade:g} %)"
    out = [f"## {heading}\n", f"Umfang: {scope}.\n"]

    out.append("| Run | kurze Ways | davon steil | Anteil |")
    out.append("|---|---|---|---|")
    for name, df in runs.items():
        short = df[(df["length_m"] < max_len) & ~df["is_bridge_or_tunnel"].astype(bool) & df[metric].notna()]
        steep = short[short[metric] >= min_grade]
        share = len(steep) / len(short) * 100 if len(short) else 0.0
        out.append(f"| {name} | {len(short):,} | {len(steep):,} | {share:.2f} % |")
    out.append("")

    short = ref[(ref["length_m"] < max_len) & ~ref["is_bridge_or_tunnel"].astype(bool) & ref[metric].notna()]
    steep = short[short[metric] >= min_grade].copy()
    if steep.empty:
        out.append(f"Keine Kandidaten im Run `{ref_name}`.\n")
        return "\n".join(out)

    def info_col(col: str) -> pd.Series:
        if col not in info.columns:
            return pd.Series(None, index=steep.index, dtype=object)
        return info[col].reindex(steep.index)

    under_kind = info_col("underpass_kind")
    under_m = info_col("underpass_m")
    service = tag(steep, "service")
    layer = tag(steep, "layer")
    level = tag(steep, "level")
    covered = tag(steep, "covered")
    cats = {
        "nahe Brücke/Tunnel": steep["is_bridge_adjacent"].astype(bool),
        "unter einer Brücke (Unterführung)": under_kind.notna() & under_kind.astype(str).ne(""),
        "davon unter einer Bahnbrücke": under_kind.eq("Bahn"),
        "neben einer Brücke (maskiert)": under_kind.isna() & under_m.notna(),
        "verankert": steep.get("is_anchored", pd.Series(False, index=steep.index)).astype(bool),
        "highway=service": steep["highway"].eq("service"),
        "mit layer/level/covered": layer.notna() | level.notna() | covered.notna(),
    }
    if "grade_uncert_pct" in steep.columns:
        for t in (2.0, 3.0):
            cats[f"unsicher (± ≥ {t:g} %)"] = steep["grade_uncert_pct"].fillna(0.0) >= t
    out.append(f"Kategorien der {len(steep):,} Kandidaten im Run `{ref_name}`:\n")
    out.append("| Kategorie | Anzahl | Anteil |")
    out.append("|---|---|---|")
    for label, mask in cats.items():
        out.append(f"| {label} | {int(mask.sum()):,} | {mask.mean() * 100:.0f} % |")
    top_service = service.dropna().value_counts().head(5)
    if not top_service.empty:
        out.append("| service-Unterarten | " + ", ".join(f"{k} ({v})" for k, v in top_service.items()) + " | |")
    out.append("")

    steep = steep.sort_values(metric, ascending=False).head(top)
    with_profile = "rohprofil" in info.columns and info["rohprofil"].reindex(steep.index).notna().any()
    out.append(f"Die {len(steep)} steilsten Kandidaten (Werte in %, Länge in m):\n")
    head = "| Way | highway | Länge | " + " | ".join(names) + " | ± % | Rauschen m | "
    rule = "|---|---|---|" + "---|" * len(names) + "---|---|"
    if with_profile:
        head += "Rohprofil (DGM, m) | "
        rule += "---|"
    out.append(head + "Hinweise |")
    out.append(rule + "---|")
    for osm_id, row in steep.iterrows():
        notes = []
        note = underpass_note(under_kind.get(osm_id), under_m.get(osm_id))
        if note:
            notes.append(note)
        if bool(row.get("is_bridge_adjacent", False)):
            notes.append("Brücke nah")
        if bool(row.get("is_anchored", False)):
            notes.append("verankert")
        for key in ("service", "layer", "level", "covered"):
            v = tag(steep.loc[[osm_id]], key).iloc[0]
            if isinstance(v, str):
                notes.append(f"{key}={v}")
        hw = row.get("highway") or ""
        vals = []
        for df in runs.values():
            v = df[metric].get(osm_id) if osm_id in df.index else None
            vals.append(f"{v:.1f}" if v is not None and pd.notna(v) else "–")
        noise = row.get("noise_rms_m")
        noise_str = f"{noise:.2f}" if noise is not None and pd.notna(noise) else "–"
        unc = row.get("grade_uncert_pct")
        unc_str = f"{unc:.1f}" if unc is not None and pd.notna(unc) else "–"
        profile = f" {sparkline(info['rohprofil'].get(osm_id))} |" if with_profile else ""
        out.append(
            f"| [{osm_id}]({LINK.format(osm_id)}) | {hw} | {row['length_m']:.0f} | "
            + " | ".join(vals) + f" | {unc_str} | {noise_str} |{profile} " + ", ".join(notes) + " |"
        )
    out.append("")
    if with_profile:
        out.append("Rohprofil: Höhen aus dem DGM alle ~5 m, in `[ ]` nicht verwendet (unter einer Brücke oder am "
                   "Brückenanschluss). Ein Buckel unter einer Brücke ist ein Fehler im DGM, eine Senke kann echt sein.\n")
    return "\n".join(out)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run", action="append", required=True, metavar="NAME=PFAD[#VARIANTE]",
                   help="Run und GeoParquet, optional mit Glättungs-Variante (z. B. output/z14.parquet#netz15); mehrfach")
    p.add_argument("--metric", default="gradient_wh_pct")
    p.add_argument("--max-len", type=float, default=60.0, help="Ways kürzer als dies gelten als kurz (Default 60 m)")
    p.add_argument("--min-grade", type=float, default=6.0, help="ab dieser Steigung in %% auffällig (Default 6)")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--alle", action="store_true", help="auch Klassen, die nicht in die Kacheln kommen (service …)")
    p.add_argument("--info-run", default=None, metavar="NAME",
                   help="Unterführung und Rohprofil aus diesem Run (Default: der letzte)")
    p.add_argument("--titel", default=None, help="eigene Überschrift des Abschnitts")
    p.add_argument("--markdown", type=Path, default=None)
    args = p.parse_args()

    runs = {}
    for spec in args.run:
        name, _, path = spec.partition("=")
        if not path:
            raise SystemExit(f"--run erwartet NAME=PFAD, bekam {spec!r}")
        runs[name] = load(path)
    if args.info_run and args.info_run not in runs:
        raise SystemExit(f"--info-run {args.info_run!r} ist keiner der Runs ({', '.join(runs)})")
    report = build_report(runs, args.metric, args.max_len, args.min_grade, args.top, include_all=args.alle,
                          info_run=args.info_run, title=args.titel)
    print(report)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()

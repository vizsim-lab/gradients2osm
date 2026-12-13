"""
Vergleicht Steigungs-Metriken über mehrere Runs (DEM-Quellen, Zoomstufen,
Glättungslängen) und schreibt eine Markdown-Zusammenfassung – gedacht für
die Job-Summary des Benchmark-Workflows, lokal genauso nutzbar.

    uv run python compare_variants.py \
        --run z14=output/berlin_z14.parquet \
        --run z15=output/berlin_z15.parquet \
        --run sonny=output/berlin_sonny.csv \
        --markdown output/benchmark.md

Abschnitte:
1. Abdeckung: Anteil der Ways mit Wert je Metrik (inkl. Brücken/Tunnel).
2. Rauschboden: Verteilung jeder Metrik auf Ways, die in allen Runs eine
   Netto-Steigung < 0,3 % über ≥ 150 m haben ("sehr wahrscheinlich flach").
3. Stabilität: mittlere absolute Abweichung derselben Metrik zwischen Runs.
4. OSM-Abgleich: Ways mit numerischem incline-Tag (z. B. "8%", "-5 %", "4°")
   gegen die vorzeichenbehaftete Netto-Steigung und die Beträge.
5. Unsicherheit: wie viele Ways (und wie viel Netzlänge) der Kachel-Klassen
   die Viz bei welcher Schwelle als unsicher markieren würde.

Mit --rangliste statt der Abschnitte 1–4 eine Tabelle mit einer Zeile je
Verfahren. Runs heißen dann zZOOM:VERFAHREN, z. B.

    --run z14:wh=output/z14.parquet --run z14:netz15=output/z14.parquet#netz15
    --run z13:netz15=output/z13.parquet#netz15 …

PFAD#VARIANTE liest die Spalten einer Glättungs-Variante aus way_gradients.py
--varianten (sg = alte Savitzky-Golay-Spalte).
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import re
from pathlib import Path

import pandas as pd

from find_outliers import NOT_IN_TILES
from find_outliers import load as load_run

METRICS = ["gradient_abs_avg_pct", "gradient_smooth_pct", "gradient_endpoint_pct", "gradient_wh_pct"]
LABELS = {
    "gradient_abs_avg_pct": "Mittel \\|abs\\|",
    "gradient_smooth_pct": "Geglättet (SG)",
    "gradient_endpoint_pct": "Endpunkt",
    "gradient_wh_pct": "Robust (Whittaker)",
}
FLAT_NET_PCT = 0.3
FLAT_MIN_LEN = 150.0
UNCERT_THRESHOLDS = (1.0, 2.0, 3.0, 5.0)
SHORT_LEN = 60.0
STEEP_PCT = 6.0


def load(path) -> pd.DataFrame:
    return load_run(path)


def parse_incline(value) -> float | None:
    """Gibt die Steigung in Prozent zurück (Vorzeichen = Way-Richtung), sonst None."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower().replace(",", ".")
    m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(%|°)?", v)
    if not m:
        return None
    num = float(m.group(1))
    if m.group(2) == "°":
        return math.tan(math.radians(num)) * 100.0
    return num


def incline_of(df: pd.DataFrame) -> pd.Series:
    if "incline" in df.columns:
        raw = df["incline"]
    elif "tags_json" in df.columns:
        raw = df["tags_json"].map(lambda s: json.loads(s).get("incline") if isinstance(s, str) else None)
    else:
        return pd.Series(dtype=float)
    return raw.map(parse_incline).dropna()


def q(series: pd.Series) -> str:
    s = series.dropna()
    if s.empty:
        return "–"
    return f"{s.median():.2f} / {s.quantile(0.9):.2f} / {s.quantile(0.95):.2f}"


def build_report(runs: dict[str, pd.DataFrame]) -> str:
    out: list[str] = []
    names = list(runs)
    out.append("## Steigungs-Benchmark\n")
    out.append("Runs: " + ", ".join(f"`{n}` ({len(df):,} Ways)" for n, df in runs.items()) + "\n")

    # 1) Abdeckung
    out.append("### Abdeckung (Anteil Ways mit Wert)\n")
    out.append("| Metrik | " + " | ".join(names) + " |")
    out.append("|---|" + "---|" * len(names))
    for m in METRICS:
        cells = []
        for df in runs.values():
            if m not in df.columns:
                cells.append("–")
                continue
            has = df[m].notna()
            if "is_bridge_or_tunnel" in df.columns:
                # alte Metriken setzen Brücken auf 0 – das zählt nicht als echter Wert
                has &= ~(df["is_bridge_or_tunnel"] & (m != "gradient_wh_pct"))
            cells.append(f"{has.mean() * 100:.1f} %")
        out.append(f"| {LABELS[m]} | " + " | ".join(cells) + " |")
    out.append("")

    # 2) Rauschboden auf sehr wahrscheinlich flachen Ways
    common = set.intersection(*(set(df.index) for df in runs.values()))
    flat = set(common)
    for df in runs.values():
        if "grade_wh_net_pct" not in df.columns:
            continue
        bridge = df["is_bridge_or_tunnel"] if "is_bridge_or_tunnel" in df.columns else False
        ok = df.index[(df["grade_wh_net_pct"].abs() < FLAT_NET_PCT) & (df["length_m"] >= FLAT_MIN_LEN)
                      & ~pd.Series(bridge, index=df.index, dtype=bool)]
        flat &= set(ok)
    out.append(f"### Rauschboden auf {len(flat):,} wahrscheinlich flachen Ways\n")
    out.append(f"Netto-Steigung < {FLAT_NET_PCT} % über ≥ {FLAT_MIN_LEN:.0f} m in allen Runs. "
               "Werte: Median / p90 / p95 in %; kleiner = weniger Rauschen.\n")
    out.append("| Metrik | " + " | ".join(names) + " |")
    out.append("|---|" + "---|" * len(names))
    flat_idx = sorted(flat)
    for m in METRICS:
        cells = [q(df.loc[flat_idx, m]) if (m in df.columns and flat_idx) else "–" for df in runs.values()]
        out.append(f"| {LABELS[m]} | " + " | ".join(cells) + " |")
    out.append("")

    # 3) Stabilität zwischen Runs
    if len(names) >= 2:
        out.append("### Stabilität zwischen Runs (mittlere absolute Abweichung in Prozentpunkten)\n")
        pairs = list(itertools.combinations(names, 2))
        out.append("| Metrik | " + " | ".join(f"{a} ↔ {b}" for a, b in pairs) + " |")
        out.append("|---|" + "---|" * len(pairs))
        idx = sorted(common)
        for m in METRICS:
            cells = []
            for a, b in pairs:
                if m not in runs[a].columns or m not in runs[b].columns:
                    cells.append("–")
                    continue
                d = (runs[a].loc[idx, m] - runs[b].loc[idx, m]).abs().dropna()
                cells.append(f"{d.mean():.2f}" if not d.empty else "–")
            out.append(f"| {LABELS[m]} | " + " | ".join(cells) + " |")
        out.append("")

    # 4) OSM-incline-Abgleich
    first = runs[names[0]]
    inc = incline_of(first)
    out.append(f"### Abgleich mit OSM-`incline` ({len(inc):,} Ways mit Zahlenwert)\n")
    if len(inc) >= 5:
        out.append("Median des Betrags der Abweichung in Prozentpunkten (Anteil innerhalb ±2 pp).\n")
        out.append("| Metrik | " + " | ".join(names) + " |")
        out.append("|---|" + "---|" * len(names))
        rows = [("Netto mit Vorzeichen (Robust)", "grade_wh_net_pct", True)] + [(LABELS[m], m, False) for m in METRICS]
        for label, col, signed in rows:
            cells = []
            for df in runs.values():
                if col not in df.columns:
                    cells.append("–")
                    continue
                idx = inc.index.intersection(df.index)
                pred = df.loc[idx, col]
                ref = inc.loc[idx] if signed else inc.loc[idx].abs()
                err = (pred - ref).abs().dropna()
                cells.append(f"{err.median():.2f} ({(err <= 2).mean() * 100:.0f} %)" if not err.empty else "–")
            out.append(f"| {label} | " + " | ".join(cells) + " |")
        out.append("")
        out.append("Hinweis: incline-Tags sind oft Schilderwerte für das steilste Stück, nicht der Mittelwert.\n")
    else:
        out.append("Zu wenige Ways mit numerischem incline-Tag für einen Abgleich.\n")

    out.extend(uncertainty_section(runs))
    return "\n".join(out)


def uncertainty_section(runs: dict[str, pd.DataFrame]) -> list[str]:
    """Anteile über der Unsicherheits-Schwelle, nur Klassen aus den Kacheln."""
    have = {n: df for n, df in runs.items() if "grade_uncert_pct" in df.columns}
    if not have:
        return []
    out = ["### Unsicherheit (`grade_uncert_pct`, nur Klassen aus den Kacheln)\n",
           "Anteil der Ways mit Wert, die bei der Schwelle als unsicher gelten; in Klammern der "
           "Anteil an der Netzlänge. „kurz & steil“: unter "
           f"{SHORT_LEN:.0f} m und Robust ≥ {STEEP_PCT:g} %.\n"]
    names = list(have)
    out.append("| Schwelle | " + " | ".join(f"{n}: alle" for n in names) + " | "
               + " | ".join(f"{n}: kurz & steil" for n in names) + " |")
    out.append("|---|" + "---|" * (2 * len(names)))
    scoped = {}
    for n, df in have.items():
        d = df[~df["highway"].isin(NOT_IN_TILES)] if "highway" in df.columns else df
        scoped[n] = d[d["grade_uncert_pct"].notna() & d["gradient_wh_pct"].notna()]
    for t in UNCERT_THRESHOLDS:
        cells_all, cells_steep = [], []
        for d in scoped.values():
            flag = d["grade_uncert_pct"] >= t
            share = flag.mean() * 100 if len(d) else 0.0
            share_len = d.loc[flag, "length_m"].sum() / d["length_m"].sum() * 100 if len(d) else 0.0
            cells_all.append(f"{share:.1f} % ({share_len:.1f} %)")
            steep = d[(d["length_m"] < SHORT_LEN) & (d["gradient_wh_pct"] >= STEEP_PCT)]
            n_flag = int((steep["grade_uncert_pct"] >= t).sum())
            cells_steep.append(f"{n_flag} von {len(steep)}" if len(steep) else "–")
        out.append(f"| ± ≥ {t:g} % | " + " | ".join(cells_all) + " | " + " | ".join(cells_steep) + " |")
    out.append("")
    out.append("Verteilung in Prozentpunkten (Median / p90 / p95 / p99) und Anteil, bei dem die "
               "Querempfindlichkeit den größeren Teil ausmacht:\n")
    out.append("| Run | Ways | alle | kürzer als 60 m | Quer > Zufall |")
    out.append("|---|---|---|---|---|")
    for n, d in scoped.items():
        def qq(x: pd.Series) -> str:
            x = x.dropna()
            if x.empty:
                return "–"
            return " / ".join(f"{x.quantile(p):.1f}" for p in (0.5, 0.9, 0.95, 0.99))
        lat = d.get("uncert_lateral_pct")
        dominant = "–"
        if lat is not None:
            flagged = d[d["grade_uncert_pct"] >= 2.0]
            if len(flagged):
                lat_f = flagged["uncert_lateral_pct"].fillna(0.0)
                dominant = f"{(2 * lat_f ** 2 > flagged['grade_uncert_pct'] ** 2).mean() * 100:.0f} % (bei ± ≥ 2)"
        out.append(f"| {n} | {len(d):,} | {qq(d['grade_uncert_pct'])} | "
                   f"{qq(d.loc[d['length_m'] < SHORT_LEN, 'grade_uncert_pct'])} | {dominant} |")
    out.append("")
    return out


CANDIDATE_LABELS = {
    "wh": "Robust heute (Whittaker 80 m + Netzkontext)",
    "wh_ohne_netz": "Whittaker 80 m ohne Netzkontext",
    "wh40": "Whittaker 40 m + Netzkontext",
    "wh_ohne_unterf": "Robust heute ohne Unterführungs-Erkennung",
    "sg": "Savitzky-Golay (alt, „Geglättet“)",
    "endpunkt": "Endpunkt (wie MATSim heute)",
}


def candidate_label(name: str) -> str:
    if name in CANDIDATE_LABELS:
        return CANDIDATE_LABELS[name]
    try:
        from network_smoothing import parse_variant

        return parse_variant(name).label
    except ValueError:
        return name


def ranking_section(runs: dict[str, pd.DataFrame]) -> list[str]:
    """
    Eine Zeile je Verfahren (Runs zZOOM:NAME). Gemessen auf den Klassen aus den
    Kacheln, für die Haupt-Zoomstufe (14, sonst die häufigste); Stabilität
    gegen die Nachbar-Zoomstufen desselben Verfahrens.
    """
    groups: dict[str, dict[int, pd.DataFrame]] = {}
    for name, df in runs.items():
        m = re.fullmatch(r"z(\d+):(.+)", name)
        zoom, cand = (int(m.group(1)), m.group(2)) if m else (0, name)
        d = df[~df["highway"].isin(NOT_IN_TILES)] if "highway" in df.columns else df
        groups.setdefault(cand, {})[zoom] = d
    zooms = sorted({z for g in groups.values() for z in g})
    main = 14 if 14 in zooms else max(zooms, key=lambda z: sum(z in g for g in groups.values()))
    cands = [c for c, g in groups.items() if main in g]

    # wahrscheinlich flach: in allen Verfahren mit Netto-Steigung < 0,3 % über ≥ 150 m
    flat = None
    for c in cands:
        d = groups[c][main]
        if d["grade_wh_net_pct"].notna().sum() == 0:
            continue  # Verfahren ohne Netto-Steigung (sg) zählt hier nicht mit
        ok = set(d.index[(d["grade_wh_net_pct"].abs() < FLAT_NET_PCT) & (d["length_m"] >= FLAT_MIN_LEN)
                         & ~d["is_bridge_or_tunnel"].astype(bool)])
        flat = ok if flat is None else flat & ok
    flat_idx = sorted(flat or [])
    ref = groups[cands[0]][main]
    inc = incline_of(ref)

    out = [f"### Rangliste der Glättungs-Verfahren (z{main}, Klassen aus den Kacheln)\n",
           "- **Rauschboden:** mittlere |Steigung| auf "
           f"{len(flat_idx):,} Ways, die in allen Verfahren flach sind (< {FLAT_NET_PCT} % netto, ab "
           f"{FLAT_MIN_LEN:.0f} m), Median / p90 in %. Kleiner = weniger Scheinsteigung.",
           "- **kurz & steil:** Ways unter 60 m mit ≥ 6 % (echte Rampen gibt es auch).",
           f"- **incline:** Median der Abweichung der Netto-Steigung von {len(inc)} OSM-incline-Tags in pp, in "
           "Klammern Anteil innerhalb ±2 pp.",
           "- **Anstieg:** Summe der Anstiege je km Netz. Weniger heißt glatter, die Wahrheit ist unbekannt.",
           "- **Brücken steil:** Brücken/Tunnel mit mehr als 6 % netto.",
           "- **Stabilität:** mittlere Abweichung derselben Werte gegen z13 bzw. z15 in pp; klein = robust "
           "gegen Auflösung und Rundung.\n"]
    head = ["Verfahren", "Abdeckung", "Rauschboden", "kurz & steil", "incline", "Anstieg m/km", "Brücken steil"]
    others = [z for z in zooms if z != main]
    head += [f"Stabilität z{z}" for z in others]
    out.append("| " + " | ".join(head) + " |")
    out.append("|---|" + "---|" * (len(head) - 1))
    for c in cands:
        d = groups[c][main]
        g = d["gradient_wh_pct"]
        net = d["grade_wh_net_pct"]
        cells = [candidate_label(c), f"{g.notna().mean() * 100:.1f} %"]
        cells.append(q2(d.loc[flat_idx, "gradient_wh_pct"]) if flat_idx else "–")
        short = d[(d["length_m"] < 60) & ~d["is_bridge_or_tunnel"].astype(bool) & g.notna()]
        cells.append(f"{int((short['gradient_wh_pct'] >= 6).sum()):,}")
        idx = inc.index.intersection(d.index)
        err = (net.loc[idx] - inc.loc[idx]).abs().dropna()
        cells.append(f"{err.median():.2f} ({(err <= 2).mean() * 100:.0f} %)" if len(err) else "–")
        gain = d["elevation_gain_wh_m"]
        okg = gain.notna()
        cells.append(f"{gain[okg].sum() / d.loc[okg, 'length_m'].sum() * 1000:.2f}" if okg.any() else "–")
        br = d[d["is_bridge_or_tunnel"].astype(bool) & net.notna()]
        cells.append(f"{int((br['grade_wh_net_pct'].abs() > 6).sum())} von {len(br)}" if len(br) else "–")
        for z in others:
            o = groups[c].get(z)
            if o is None:
                cells.append("–")
                continue
            common = d.index.intersection(o.index)
            diff = (d.loc[common, "gradient_wh_pct"] - o.loc[common, "gradient_wh_pct"]).abs().dropna()
            cells.append(f"{diff.mean():.2f}" if len(diff) else "–")
        out.append("| " + " | ".join(cells) + " |")
    out.append("")
    return out


def q2(series: pd.Series) -> str:
    s = series.dropna()
    if s.empty:
        return "–"
    return f"{s.median():.2f} / {s.quantile(0.9):.2f}"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run", action="append", required=True, metavar="NAME=PFAD[#VARIANTE]",
                   help="Run-Name und Ergebnisdatei (.parquet oder .csv), optional mit Glättungs-Variante; mehrfach")
    p.add_argument("--rangliste", action="store_true",
                   help="eine Zeile je Verfahren statt der Einzelabschnitte (Runs als zZOOM:NAME benennen)")
    p.add_argument("--markdown", type=Path, default=None, help="Optional: Markdown zusätzlich in Datei schreiben")
    args = p.parse_args()

    runs = {}
    for spec in args.run:
        name, _, path = spec.partition("=")
        if not path:
            raise SystemExit(f"--run erwartet NAME=PFAD, bekam {spec!r}")
        runs[name] = load(path)
    if args.rangliste:
        main_runs = {k: v for k, v in runs.items() if k.endswith(":wh")} or runs
        report = "\n".join(["## Glättungs-Vergleich\n", *ranking_section(runs), *uncertainty_section(
            {k: v for k, v in main_runs.items() if k.startswith("z14")} or main_runs)])
    else:
        report = build_report(runs)
    print(report)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()

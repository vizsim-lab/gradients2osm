"""
Whittaker-Variante für Höhenprofile entlang von OSM-Ways.

Idee: Das Profil wird *gleichmäßig in Metern* abgetastet (unabhängig davon,
wie dicht ein Way in OSM gemappt ist) und mit einem Whittaker-Glätter
(penalisierte kleinste Quadrate auf zweiten Differenzen, Eilers 2003)
geglättet:

    minimiere  Σ w_i (y_i − z_i)²  +  λ Σ (z_{i−1} − 2 z_i + z_{i+1})²

- Die Glättungslänge wird in Metern angegeben (Grenzwellenlänge ``cutoff_m``),
  λ folgt daraus über die Schrittweite. Dadurch glättet ein dicht gemappter
  Way genauso stark wie ein grob gemappter.
- Lücken (NoData, Brückenanschlüsse) bekommen Gewicht 0 und werden vom
  Glätter überbrückt; es gibt kein künstliches Abflachen an den Enden wie
  beim Randwert-Padding.
- Bei großem λ geht die Lösung in die Regressionsgerade über – kurze Ways
  bekommen also eine robuste mittlere Steigung statt gar keines Werts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.linalg import solveh_banded

DEFAULT_WH_SPACING_M = 5.0
DEFAULT_WH_CUTOFF_M = 80.0
DEFAULT_WH_BRIDGE_BUFFER_M = 15.0
DEFAULT_WH_MAX_WINDOW_M = 50.0
DEFAULT_GAIN_HYSTERESIS_M = 0.5
DEFAULT_ANCHOR_MAX_LEN_M = 80.0
DEFAULT_ANCHOR_RADIUS_M = 25.0
DEFAULT_ANCHOR_MAX_WEIGHT = 20.0
DEFAULT_ANCHOR_MIN_SUPPORT = 3.0
DEFAULT_ANCHOR_GAIN = 2.0
DEFAULT_APPROACH_MAX_LEN_M = 40.0
DEFAULT_APPROACH_LAYER_MAX_LEN_M = 120.0
DEFAULT_STRUCTURE_MAX_GRADE = 0.10
# Plausibility by road class: short ways steeper than this are not trusted
# (DEM walls or cut flanks next to the line) and run straight between their
# neighbours like bridge approaches; if that is still too steep, they get no
# value. Links (motorway_link, …) use the limit of their base class.
DEFAULT_CLASS_MAX_GRADE = (
    ("motorway", 0.08), ("trunk", 0.08), ("primary", 0.12), ("secondary", 0.12), ("tertiary", 0.18),
)
DEFAULT_CLASS_CHECK_MAX_LEN_M = 100.0
# Ways at a bridge this uncertain are treated like approaches as well
DEFAULT_BRIDGE_UNCERT_MAX = 0.025
# Unsicherheit: seitliche Verschiebung für die Querempfindlichkeit und
# Grundgenauigkeit des DGM (relativ zwischen nahen Punkten)
DEFAULT_UNCERT_LATERAL_M = 3.0
DEFAULT_UNCERT_DEM_SIGMA_M = 0.1


@dataclass(frozen=True)
class WhParams:
    spacing_m: float = DEFAULT_WH_SPACING_M
    cutoff_m: float = DEFAULT_WH_CUTOFF_M
    bridge_buffer_m: float = DEFAULT_WH_BRIDGE_BUFFER_M
    max_window_m: float = DEFAULT_WH_MAX_WINDOW_M
    gain_hysteresis_m: float = DEFAULT_GAIN_HYSTERESIS_M
    # Netzkontext: Ways kürzer als anchor_max_len_m übernehmen an Kreuzungen
    # die Höhe der Nachbar-Ways (0 = aus).
    anchor_max_len_m: float = DEFAULT_ANCHOR_MAX_LEN_M
    anchor_radius_m: float = DEFAULT_ANCHOR_RADIUS_M
    anchor_max_weight: float = DEFAULT_ANCHOR_MAX_WEIGHT
    anchor_min_support: float = DEFAULT_ANCHOR_MIN_SUPPORT
    # Ankergewicht = gain × stützende Samples der Nachbarn (gedeckelt)
    anchor_gain: float = DEFAULT_ANCHOR_GAIN
    # Kurze (bzw. aufgeständerte, layer > 0) Ways an Brücken/Tunneln werden wie
    # das Bauwerk zwischen verlässlichen Knoten interpoliert (0 = aus).
    approach_max_len_m: float = DEFAULT_APPROACH_MAX_LEN_M
    approach_layer_max_len_m: float = DEFAULT_APPROACH_LAYER_MAX_LEN_M
    # Interpolierte Bauwerke/Zufahrten steiler als dies gelten als unplausibel
    structure_max_grade: float = DEFAULT_STRUCTURE_MAX_GRADE
    # Plausibility by road class for ways shorter than class_check_max_len_m,
    # and the uncertainty above which a way at a bridge is not trusted
    class_max_grade: tuple[tuple[str, float], ...] = DEFAULT_CLASS_MAX_GRADE
    class_check_max_len_m: float = DEFAULT_CLASS_CHECK_MAX_LEN_M
    bridge_uncert_max: float = DEFAULT_BRIDGE_UNCERT_MAX
    # Unsicherheit: Profile so weit links/rechts parallel versetzt abtasten
    # (0 = keine Querempfindlichkeit) und Grundgenauigkeit des DGM in Metern
    uncert_lateral_m: float = DEFAULT_UNCERT_LATERAL_M
    uncert_dem_sigma_m: float = DEFAULT_UNCERT_DEM_SIGMA_M


def class_max_grade(params: WhParams, highway: str) -> float | None:
    """
    Plausible maximum gradient for a highway class, or None. An entry for the
    exact class wins (e.g. motorway_link=10); otherwise links use their base class.
    """
    candidates = [highway]
    if highway.endswith("_link"):
        candidates.append(highway[: -len("_link")])
    limits = dict(params.class_max_grade)
    for name in candidates:
        if name in limits:
            return limits[name]
    return None


def parse_class_max_grade(text: str) -> tuple[tuple[str, float], ...]:
    """'motorway=8,primary=12' → (("motorway", 0.08), ("primary", 0.12)); empty = off."""
    out = []
    for part in text.split(","):
        if not part.strip():
            continue
        name, _, pct = part.partition("=")
        out.append((name.strip(), float(pct) / 100.0))
    return tuple(out)


def uniform_resample(mx: np.ndarray, my: np.ndarray, spacing_m: float):
    """
    Tastet eine Linie (metrisches CRS) in exakt gleichen Abständen ≤ spacing_m ab.
    Gibt (xs, ys, s, step, total_len) zurück; s ist die Distanz entlang der Linie.
    """
    seg = np.hypot(np.diff(mx), np.diff(my))
    cum = np.concatenate(([0.0], np.cumsum(seg)))
    total = float(cum[-1])
    if total <= 0:
        return mx[:1], my[:1], np.zeros(1), 0.0, 0.0
    n = max(2, int(math.ceil(total / spacing_m)) + 1)
    s = np.linspace(0.0, total, n)
    # np.interp braucht streng monotone Stützstellen: doppelte Knoten entfernen
    keep = np.concatenate(([True], np.diff(cum) > 0))
    xs = np.interp(s, cum[keep], mx[keep])
    ys = np.interp(s, cum[keep], my[keep])
    return xs, ys, s, total / (n - 1), total


def lambda_for_cutoff(cutoff_m: float, step_m: float) -> float:
    """λ für eine Halbwerts-Grenzwellenlänge cutoff_m bei Schrittweite step_m.

    Übertragungsfunktion des Whittaker-Glätters (2. Ordnung):
    H(ω) = 1 / (1 + λ (2 − 2 cos ω)²) ≈ 1 / (1 + λ ω⁴); H = ½ bei ω = λ^(−1/4).
    """
    if step_m <= 0:
        return 0.0
    return (cutoff_m / (2.0 * math.pi * step_m)) ** 4


def whittaker_smooth(y: np.ndarray, w: np.ndarray, lam: float) -> np.ndarray | None:
    """
    Löst (W + λ DᵀD) z = W y mit D = zweite Differenzen (pentadiagonal, O(n)).
    Gibt None zurück, wenn weniger als zwei Punkte Gewicht > 0 haben.
    """
    y = np.asarray(y, dtype=float)
    w = np.where(np.isfinite(y), np.asarray(w, dtype=float), 0.0)
    y = np.where(w > 0, y, 0.0)
    n = y.size
    if np.count_nonzero(w > 0) < 2:
        return None
    if n == 2 or lam <= 0:
        if lam <= 0:
            return np.where(w > 0, y, np.nan)
        return y.copy()

    i = np.arange(n)
    d_main = (i <= n - 3).astype(float) + 4.0 * ((i >= 1) & (i <= n - 2)) + (i >= 2).astype(float)
    j = np.arange(n - 1)
    d_off1 = -2.0 * (j <= n - 3) - 2.0 * ((j >= 1) & (j <= n - 2))

    ab = np.zeros((3, n))
    ab[2] = w + lam * d_main + 1e-12
    ab[1, 1:] = lam * d_off1
    ab[0, 2:] = lam
    return solveh_banded(ab, w * y, check_finite=False)


def hysteresis_gain_loss(z: np.ndarray, threshold_m: float) -> tuple[float, float]:
    """Auf-/Abstieg mit Hysterese: Änderungen < threshold_m zählen nicht."""
    if z.size < 2:
        return 0.0, 0.0
    if threshold_m <= 0:
        dz = np.diff(z)
        # Abstiege negiert summieren: ohne Abstieg 0,0 statt −0,0
        return float(dz[dz > 0].sum()), float((-dz[dz < 0]).sum())
    gain = loss = 0.0
    ref = float(z[0])
    for v in z[1:]:
        dv = float(v) - ref
        if dv >= threshold_m:
            gain += dv
            ref = float(v)
        elif dv <= -threshold_m:
            loss -= dv
            ref = float(v)
    return gain, loss


def max_window_grade(z: np.ndarray, step_m: float, window_m: float) -> float:
    """Betrag der steilsten mittleren Steigung über window_m (bzw. den ganzen Way)."""
    n = z.size
    if n < 2 or step_m <= 0:
        return float("nan")
    k = max(1, int(round(window_m / step_m)))
    if k >= n - 1:
        return abs(float(z[-1] - z[0])) / (step_m * (n - 1))
    return float(np.max(np.abs(z[k:] - z[:-k]))) / (k * step_m)


def wh_profile_metrics(
    heights: np.ndarray,
    weights: np.ndarray,
    step_m: float,
    total_len_m: float,
    params: WhParams,
) -> dict | None:
    """
    Glättet ein gleichmäßig abgetastetes Profil und leitet die Kennzahlen ab.
    Rückgabe in Bruchteilen (nicht Prozent) bzw. Metern; None ohne genug Daten.
    """
    lam = lambda_for_cutoff(params.cutoff_m, step_m)
    z = whittaker_smooth(heights, weights, lam)
    if z is None:
        return None
    seg_grade = np.diff(z) / step_m
    valid = (weights > 0) & np.isfinite(heights)
    resid = heights[valid] - z[valid]
    gain, loss = hysteresis_gain_loss(z, params.gain_hysteresis_m)
    return {
        "z": z,
        "gradient_wh": float(np.mean(np.abs(seg_grade))),
        "grade_wh_net": float(z[-1] - z[0]) / total_len_m,
        "max_grade_wh": max_window_grade(z, step_m, params.max_window_m),
        "elevation_gain_wh_m": gain,
        "elevation_loss_wh_m": loss,
        "noise_rms_m": float(np.sqrt(np.mean(resid ** 2))) if resid.size else float("nan"),
    }


def whittaker_smooth_columns(Y: np.ndarray, w: np.ndarray, lam: float) -> np.ndarray | None:
    """
    Wie whittaker_smooth, aber für mehrere Profile (Spalten von Y) mit
    denselben Gewichten: eine Zerlegung, mehrere rechte Seiten.
    """
    Y = np.asarray(Y, dtype=float)
    w = np.asarray(w, dtype=float)
    n = Y.shape[0]
    if np.count_nonzero(w > 0) < 2:
        return None
    Y = np.where(w[:, None] > 0, Y, 0.0)
    if n == 2 or lam <= 0:
        return Y.copy()
    i = np.arange(n)
    d_main = (i <= n - 3).astype(float) + 4.0 * ((i >= 1) & (i <= n - 2)) + (i >= 2).astype(float)
    j = np.arange(n - 1)
    d_off1 = -2.0 * (j <= n - 3) - 2.0 * ((j >= 1) & (j <= n - 2))
    ab = np.zeros((3, n))
    ab[2] = w + lam * d_main + 1e-12
    ab[1, 1:] = lam * d_off1
    ab[0, 2:] = lam
    return solveh_banded(ab, w[:, None] * Y, check_finite=False)


def lateral_offsets(xs: np.ndarray, ys: np.ndarray, offset_m: float) -> tuple[np.ndarray, np.ndarray] | None:
    """
    Punkte offset_m links und rechts der Linie (metrisches CRS), senkrecht zur
    lokalen Richtung. Rückgabe (X, Y) mit Form (2, n): Zeile 0 links, Zeile 1 rechts.
    """
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    n = xs.size
    if n < 2 or offset_m <= 0:
        return None
    tx = np.empty(n)
    ty = np.empty(n)
    tx[1:-1] = xs[2:] - xs[:-2]
    ty[1:-1] = ys[2:] - ys[:-2]
    tx[0], ty[0] = xs[1] - xs[0], ys[1] - ys[0]
    tx[-1], ty[-1] = xs[-1] - xs[-2], ys[-1] - ys[-2]
    norm = np.hypot(tx, ty)
    bad = norm <= 0
    if bad.any():
        gx, gy = xs[-1] - xs[0], ys[-1] - ys[0]
        g = math.hypot(gx, gy)
        if g <= 0:
            return None
        tx[bad], ty[bad], norm[bad] = gx, gy, g
    nx = -ty / norm * offset_m
    ny = tx / norm * offset_m
    return np.stack([xs + nx, xs - nx]), np.stack([ys + ny, ys - ny])


def grade_uncertainty(
    heights: np.ndarray,
    side_heights: np.ndarray | None,
    weights: np.ndarray,
    step_m: float,
    total_len_m: float,
    noise_rms_m: float | None,
    params: WhParams,
) -> dict:
    """
    Unsicherheit der robusten Steigung (Bruchteil, nicht Prozent).

    - Querempfindlichkeit: dieselbe Kennzahl (mittlere |Steigung| des
      geglätteten Profils) auf zwei parallel versetzten Profilen links und
      rechts; RMS der Abweichungen vom Original. Groß an Böschungen, Mauern,
      Trögen und Brückenrampen, klein auf gleichmäßigen Hängen.
    - Zufall: Höhenfehler σ = √(σ_DGM² + noise_rms²) an beiden Enden,
      √2·σ / Länge – kurze Ways sind dadurch grundsätzlich unsicherer.
    """
    lateral = 0.0
    if side_heights is not None and step_m > 0:
        side = np.asarray(side_heights, dtype=float)
        ok = np.isfinite(heights) & np.isfinite(side).all(axis=0)
        w = np.where(ok, weights, 0.0)
        lam = lambda_for_cutoff(params.cutoff_m, step_m)
        Z = whittaker_smooth_columns(np.column_stack([heights, side[0], side[1]]), w, lam)
        if Z is not None:
            g = np.mean(np.abs(np.diff(Z, axis=0)), axis=0) / step_m
            lateral = math.sqrt(((g[1] - g[0]) ** 2 + (g[2] - g[0]) ** 2) / 2.0)
    noise = noise_rms_m if noise_rms_m is not None and math.isfinite(noise_rms_m) else 0.0
    random = math.sqrt(2.0) * math.hypot(params.uncert_dem_sigma_m, noise) / total_len_m if total_len_m > 0 else math.inf
    return {"grade_uncert": math.hypot(lateral, random), "uncert_lateral": lateral}


def support_count(s_u: np.ndarray, w_u: np.ndarray, s_node: float, radius_m: float) -> float:
    """Wie viele gültige Samples liegen innerhalb radius_m um die Knotenposition?"""
    return float(np.count_nonzero((w_u > 0) & (np.abs(s_u - s_node) <= radius_m)))


def apply_anchors(
    heights: np.ndarray,
    weights: np.ndarray,
    s_u: np.ndarray,
    anchors: list[tuple[float, float, float]],
) -> tuple[np.ndarray, np.ndarray]:
    """
    Fügt Pseudo-Beobachtungen (Position s, Höhe h, Gewicht W) hinzu. Liegt s
    zwischen zwei Samples, wird W linear nach Abstand auf beide verteilt; liegt
    s auf einem Sample (etwa an den Way-Enden), bekommt es das ganze Gewicht.
    Je Sample entspricht das einer zusätzlichen Messung:
    y' = (w·y + W_k·h) / (w + W_k), w' = w + W_k.

    Das Ergebnis hängt so stetig von der Lage des Knotens ab. Mit „nächstes
    Sample“ entschied bei einem Knoten genau in der Mitte zwischen zwei Samples
    (Stichweg A→B→A) Rundungsrauschen, und die Netto-Steigung kippte.
    """
    y = np.where(np.isfinite(heights) & (weights > 0), heights, 0.0).astype(float)
    w = np.where(np.isfinite(heights), weights, 0.0).astype(float)
    n = len(s_u)
    for s_n, h_a, w_a in anchors:
        if n < 2:
            parts = ((0, 1.0),)
        else:
            j = min(max(int(np.searchsorted(s_u, s_n, side="right")) - 1, 0), n - 2)
            span = float(s_u[j + 1] - s_u[j])
            t = min(max((s_n - float(s_u[j])) / span, 0.0), 1.0) if span > 0 else 0.0
            parts = ((j, 1.0 - t), (j + 1, t))
        for i, share in parts:
            if share <= 0.0:
                continue
            w_k = w_a * share
            y[i] = (w[i] * y[i] + w_k * h_a) / (w[i] + w_k)
            w[i] = w[i] + w_k
    return y, w

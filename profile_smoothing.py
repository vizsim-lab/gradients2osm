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
        return float(dz[dz > 0].sum()), float(-dz[dz < 0].sum())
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
    Fügt Pseudo-Beobachtungen (Position s, Höhe h, Gewicht W) am jeweils
    nächsten Sample hinzu. Das entspricht einer zusätzlichen Messung an dieser
    Stelle: y' = (w·y + W·h) / (w + W), w' = w + W.
    """
    y = np.where(np.isfinite(heights) & (weights > 0), heights, 0.0).astype(float)
    w = np.where(np.isfinite(heights), weights, 0.0).astype(float)
    for s_n, h_a, w_a in anchors:
        i = int(np.argmin(np.abs(s_u - s_n)))
        y[i] = (w[i] * y[i] + w_a * h_a) / (w[i] + w_a)
        w[i] = w[i] + w_a
    return y, w

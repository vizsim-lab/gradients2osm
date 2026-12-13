"""
Glättungs-Varianten zum Vergleich mit der Whittaker-Variante (profile_smoothing.py).

Alle Varianten arbeiten auf denselben Rohdaten wie die Whittaker-Variante: dem
gleichmäßig (≤ 5 m) abgetasteten Höhenprofil jedes Ways samt Gewichten (NoData
und Brückenpuffer = 0) aus Pass A. Sie unterscheiden sich nur darin, wie daraus
die Höhen entlang des Ways werden:

- ``netz`` (V6 aus dem Konzept „Höhen am Link“): eine Ausgleichsrechnung auf dem
  Graphen aller Abtastpunkte des ganzen Netzes. An gemeinsamen Knoten teilen sich
  die Ways einen Punkt, jede Kreuzung hat also genau eine Höhe::

      min  Σ_Kanten (z_i − z_j − t_ij)² / Δs_ij  +  Σ_Punkte (m_i / ℓ²) · (z_i − r_i)²

  r ist die gemessene Höhe, m die Länge, für die ein Punkt steht. t_ij = T_i − T_j
  ist die Höhendifferenz eines flächig geglätteten Höhenmodells T (Gauß σ): Die
  Glättung zieht so nur Abweichungen vom großräumigen Hang glatt, eine geneigte
  Ebene bleibt exakt. Ohne Trend ist t = 0. Brücken, Tunnel und überdeckte Ways
  haben keinen Messwert-Term und t = 0: Dort ergibt sich die Gerade zwischen den
  Anschlusshöhen.
- ``netzk`` (Netz mit Krümmung): dieselbe Ausgleichsrechnung auf dem ganzen Netz,
  aber bestraft wird die Krümmung statt der Steigung, wie bei Whittaker::

      min  Σ_Tripel  2/(h₁+h₂) · ((z_c − z_b)/h₂ − (z_b − z_a)/h₁)²  +  Σ_Punkte (m_i / λ) · (z_i − r_i)²

  mit λ = (L / 2π)⁴ für die Grenzwellenlänge L (wie die Whittaker-Variante).
  Tripel sind drei aufeinanderfolgende Punkte eines Ways und, über Knoten
  hinweg, Paare von Ways, die fast gerade weiterlaufen (≥ 150°). In Lücken ohne
  Messwert (unter Brücken, an Brückenanschlüssen) setzt sich die Steigung fort,
  statt gerade überbrückt zu werden – Senken und Rampen bleiben erhalten. Ein
  winziger Steigungsterm bindet Punkte ohne Tripel (lose Enden) an ihre Nachbarn.
- ``trend``: nur das flächig geglättete Höhenmodell (Gauß σ), an den Punkten
  abgelesen; Bauwerke als Gerade zwischen den Enden.
- ``valhalla``: der Router Valhalla nachgebaut (mjolnir/elevationbuilder.cc und
  skadi/util.cc, Stand Dezember 2026), als fremdes Verfahren ohne unsere Masken
  und Plausibilitätsregeln. Je Kante zwischen Kreuzungen Höhen ab dem Anfang alle
  60 m plus das Ende; jede Abschnittssteigung wird durch 60 m geteilt, auch das
  kürzere Reststück und ganze Kanten unter 60 m. Daraus das energiegewichtete
  Mittel (Abschnitte auf −10 bis +15 % gekappt, Gewicht 1 + g/7 bergauf,
  1 + g/17 bergab), auf Valhallas 4-bit-Klasse gerundet; Kanten unter 10 m 0.
  Brücken und Tunnel: Steigung aus dem DGM an den Kantenenden, Klasse auf etwa
  ±3 % gekappt. Auf und Ab aus dem gespeicherten Profil (höchstens alle 32 m).
- ``grob60``: bis Dezember 2026 als „Valhalla-artig“ geführt: Rohprofil
  gleichmäßig alle höchstens 60 m je Way mit echter Länge, Steigung 0 unter 10 m;
  Bauwerke als Gerade zwischen den Enden. Ein einfacher 60-m-Tiefpass.
- ``roh``: Rohprofil alle 5 m ohne Glättung, als Untergrenze.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

from profile_smoothing import hysteresis_gain_loss, max_window_grade

# Abstand, bis zu dem ein Knoten mit dem nächsten Abtastpunkt zusammenfällt
MERGE_TOL_M = 0.5
# netzk: Ways, die über einen Knoten mindestens so gerade weiterlaufen, teilen den Krümmungsterm
STRAIGHT_DEG = 150.0
# netzk: Gewicht (m²) des Steigungsterms, der Punkte ohne Tripel an ihre Nachbarn bindet;
# entspricht einer Glättung von weniger als 2 m – praktisch keiner
TIE_M2 = 1e-4

VARIANT_FIELDS = ("gradient_pct", "net_pct", "max_pct", "gain_m", "loss_m")


@dataclass(frozen=True)
class Variant:
    name: str
    art: str  # netz, netzk, trend, valhalla, grob60, roh
    ell: float | None = None  # Glättungslänge (netz) bzw. Grenzwellenlänge (netzk)
    sigma: float | None = None  # Trend: Gauß-σ in Metern; None = ohne Trend
    label: str = ""
    # Nachbau eines fremden Verfahrens: ohne unsere Plausibilitätsregeln (Bauwerke, Straßenklassen)
    extern: bool = False


def parse_variant(name: str) -> Variant:
    """
    Namen wie netz15, netz30_sigma300, netz15_ohne_trend, netzk80, trend25, valhalla, grob60, roh.
    Default-Trend der Netzglättung: σ = 150 m.
    """
    n = name.strip()
    m = re.fullmatch(r"netzk(\d+(?:\.\d+)?)", n)
    if m:
        cutoff = float(m.group(1))
        return Variant(n, "netzk", ell=cutoff, label=f"Netz mit Krümmung, {cutoff:g} m")
    m = re.fullmatch(r"netz(\d+(?:\.\d+)?)(?:_sigma(\d+(?:\.\d+)?))?(_ohne_trend)?", n)
    if m:
        ell = float(m.group(1))
        sigma = None if m.group(3) else float(m.group(2) or 150.0)
        label = f"Netz ℓ {ell:g} m" + (" ohne Trend" if sigma is None else (f", Trend σ {sigma:g} m" if m.group(2) else ""))
        return Variant(n, "netz", ell=ell, sigma=sigma, label=label)
    m = re.fullmatch(r"trend(\d+(?:\.\d+)?)", n)
    if m:
        return Variant(n, "trend", sigma=float(m.group(1)), label=f"Trend σ {float(m.group(1)):g} m")
    if n == "valhalla":
        return Variant(n, "valhalla", label="Valhalla (nachgebaut)", extern=True)
    if n == "grob60":
        return Variant(n, "grob60", label="Grob 60 m (früher „Valhalla-artig“)")
    if n == "roh":
        return Variant(n, "roh", label="Roh (5 m, ungeglättet)")
    raise ValueError(f"Unbekannte Variante {name!r} (netz15, netz30, netz15_ohne_trend, netzk80, trend25, valhalla, grob60, roh …)")


def variant_columns(variants: list[Variant]) -> list[str]:
    return [f"{v.name}_{f}" for v in variants for f in VARIANT_FIELDS]


# ---------------------------------------------------------------------------
# Trend: flächig geglättetes Höhenmodell
# ---------------------------------------------------------------------------


class TrendGrid:
    """Gauß-geglättetes Höhenmodell auf einem Raster im metrischen CRS."""

    def __init__(self, x0: float, y0: float, spacing: float, values: np.ndarray) -> None:
        self.x0, self.y0, self.spacing, self.values = x0, y0, spacing, values

    @classmethod
    def build(cls, bbox, sigma: float, sampler, spacing: float | None = None) -> "TrendGrid":
        """
        bbox = (xmin, ymin, xmax, ymax) im metrischen CRS; sampler(xs, ys) liefert
        Höhen (NaN ohne Daten). Abgetastet wird zeilenweise in Bändern, damit der
        Kachel-Cache der Höhenquelle trifft; NoData zählt in der Glättung nicht.
        """
        from scipy.ndimage import gaussian_filter

        if spacing is None:
            spacing = max(5.0, sigma / 2.0 if sigma <= 50 else sigma / 3.0)
        # Rand: gaussian_filter reicht 4 σ weit; die Fortsetzung am Rand ist konstant,
        # das Raster muss daher weiter als 4 σ über das Netz hinausreichen
        margin = 5.0 * sigma
        # Grid points on a fixed lattice (multiples of spacing): tiles of the
        # network then sample the same points as one big grid and get the same
        # trend. Shifted grids differ in the bilinear slope between the points,
        # by several percent on steep slopes.
        x0 = math.floor((bbox[0] - margin) / spacing) * spacing
        y0 = math.floor((bbox[1] - margin) / spacing) * spacing
        xs = x0 + spacing * np.arange(int(math.ceil((bbox[2] + margin - x0) / spacing)) + 1)
        ys = y0 + spacing * np.arange(int(math.ceil((bbox[3] + margin - y0) / spacing)) + 1)
        vals = np.empty((ys.size, xs.size))
        band = max(1, int(1500.0 / spacing))
        for r0 in range(0, ys.size, band):
            yy = ys[r0:r0 + band]
            X, Y = np.meshgrid(xs, yy)
            vals[r0:r0 + band] = np.asarray(sampler(X.ravel(), Y.ravel()), dtype=float).reshape(X.shape)
        ok = np.isfinite(vals)
        s = sigma / spacing
        num = gaussian_filter(np.where(ok, vals, 0.0), s, mode="nearest")
        den = gaussian_filter(ok.astype(float), s, mode="nearest")
        with np.errstate(invalid="ignore", divide="ignore"):
            smooth = np.where(den > 1e-3, num / den, np.nan)
        return cls(float(xs[0]), float(ys[0]), spacing, smooth)

    def at(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Bilinear abgelesen; außerhalb des Rasters NaN."""
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        fc = (x - self.x0) / self.spacing
        fr = (y - self.y0) / self.spacing
        ny, nx = self.values.shape
        c0 = np.floor(fc).astype(np.int64)
        r0 = np.floor(fr).astype(np.int64)
        inside = (c0 >= 0) & (r0 >= 0) & (c0 < nx - 1) & (r0 < ny - 1)
        out = np.full(x.shape, np.nan)
        if inside.any():
            c, r = c0[inside], r0[inside]
            dx, dy = fc[inside] - c, fr[inside] - r
            v = self.values
            out[inside] = ((1 - dx) * (1 - dy) * v[r, c] + dx * (1 - dy) * v[r, c + 1]
                           + (1 - dx) * dy * v[r + 1, c] + dx * dy * v[r + 1, c + 1])
        return out


# ---------------------------------------------------------------------------
# Netzgraph
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WayProfile:
    """
    Rohdaten eines Ways für die Varianten. Bei Bauwerken (oder Ways ohne
    Höhendaten) fehlen die Abtastpunkte; dann zählen nur die Knoten.
    """

    length: float
    # gemeinsame Knoten: (OSM-Knoten, Abstand entlang des Ways, x, y)
    connectors: list[tuple[int, float, float, float]]
    s: np.ndarray | None = None
    x: np.ndarray | None = None
    y: np.ndarray | None = None
    r: np.ndarray | None = None
    w: np.ndarray | None = None
    structure: bool = False
    # Lage der Enden (x0, y0, x1, y1) für Ways ohne Abtastpunkte
    ends_xy: tuple[float, float, float, float] | None = None


@dataclass
class NetworkGraph:
    """Graph aller Abtastpunkte: Kanten entlang der Ways, gemeinsame Knoten verbinden."""

    vx: list[float] = field(default_factory=list)
    vy: list[float] = field(default_factory=list)
    sum_m: list[float] = field(default_factory=list)
    sum_mr: list[float] = field(default_factory=list)
    ei: list[int] = field(default_factory=list)
    ej: list[int] = field(default_factory=list)
    ec: list[float] = field(default_factory=list)
    estruct: list[bool] = field(default_factory=list)
    node_vertex: dict[int, int] = field(default_factory=dict)
    # je Way: (Vertex-IDs entlang des Ways, Abstände)
    way_seq: list[tuple[np.ndarray, np.ndarray] | None] = field(default_factory=list)
    way_has_data: list[bool] = field(default_factory=list)
    way_structure: list[bool] = field(default_factory=list)

    def _new_vertex(self, x: float, y: float) -> int:
        self.vx.append(float(x))
        self.vy.append(float(y))
        self.sum_m.append(0.0)
        self.sum_mr.append(0.0)
        return len(self.vx) - 1

    def _vertex_for_node(self, nid: int, x: float, y: float) -> int:
        v = self.node_vertex.get(nid)
        if v is None:
            v = self._new_vertex(x, y)
            self.node_vertex[nid] = v
        return v

    def _edge(self, a: int, b: int, ds: float, structure: bool) -> None:
        if a == b or ds <= 1e-6:
            return
        self.ei.append(a)
        self.ej.append(b)
        self.ec.append(1.0 / ds)
        self.estruct.append(structure)

    def add_way(self, p: WayProfile) -> None:
        if p.s is not None and p.s.size >= 2 and not p.structure:
            self._add_ground(p)
        else:
            self._add_structure(p)

    def _add_ground(self, p: WayProfile) -> None:
        s, x, y, r, w = p.s, p.x, p.y, p.r, p.w
        n = s.size
        step = p.length / (n - 1)
        mass = np.full(n, step)
        mass[0] = mass[-1] = step / 2.0
        mass = mass * np.where(np.isfinite(r), w, 0.0)
        assign = [-1] * n
        inserts: list[tuple[float, int]] = []
        for nid, sc, xc, yc in p.connectors:
            j = int(np.argmin(np.abs(s - sc)))
            if abs(float(s[j]) - sc) <= MERGE_TOL_M and assign[j] == -1:
                assign[j] = self._vertex_for_node(nid, xc, yc)
            else:
                inserts.append((sc, self._vertex_for_node(nid, xc, yc)))
        for j in range(n):
            if assign[j] == -1:
                assign[j] = self._new_vertex(float(x[j]), float(y[j]))
            if mass[j] > 0:
                v = assign[j]
                self.sum_m[v] += float(mass[j])
                self.sum_mr[v] += float(mass[j] * r[j])
        seq_s = np.concatenate([s, np.array([a for a, _ in inserts], dtype=float)])
        seq_v = np.concatenate([np.asarray(assign, dtype=np.int64), np.array([b for _, b in inserts], dtype=np.int64)])
        order = np.argsort(seq_s, kind="stable")
        seq_s, seq_v = seq_s[order], seq_v[order]
        for k in range(seq_s.size - 1):
            self._edge(int(seq_v[k]), int(seq_v[k + 1]), float(seq_s[k + 1] - seq_s[k]), False)
        self.way_seq.append((seq_v, seq_s))
        self.way_has_data.append(bool(mass.sum() > 0))
        self.way_structure.append(False)

    def _add_structure(self, p: WayProfile) -> None:
        pts: list[tuple[float, int]] = []
        for nid, sc, xc, yc in sorted(p.connectors, key=lambda t: t[1]):
            pts.append((sc, self._vertex_for_node(nid, xc, yc)))
        ex = p.ends_xy or (0.0, 0.0, 0.0, 0.0)
        if not any(abs(sc) <= 1e-6 for sc, _ in pts):
            pts.append((0.0, self._new_vertex(ex[0], ex[1])))
        if not any(abs(sc - p.length) <= 1e-6 for sc, _ in pts):
            pts.append((p.length, self._new_vertex(ex[2], ex[3])))
        pts.sort(key=lambda t: t[0])
        for (sa, va), (sb, vb) in zip(pts, pts[1:]):
            self._edge(va, vb, sb - sa, True)
        self.way_seq.append((np.array([v for _, v in pts], dtype=np.int64), np.array([s for s, _ in pts], dtype=float)))
        self.way_has_data.append(False)
        self.way_structure.append(bool(p.structure))

    # -- Lösen -------------------------------------------------------------
    def solve(self, ell: float, trend: np.ndarray | None, tol: float = 1e-10) -> tuple[np.ndarray, dict]:
        """
        Löst das Ausgleichsproblem für die Glättungslänge ell; trend sind die
        Trendhöhen T je Vertex (oder None). Vertices in Komponenten ohne
        Messwert bekommen NaN.
        """
        from scipy.sparse import coo_matrix, diags
        from scipy.sparse.csgraph import connected_components
        from scipy.sparse.linalg import cg

        nv = len(self.vx)
        i = np.asarray(self.ei, dtype=np.int64)
        j = np.asarray(self.ej, dtype=np.int64)
        c = np.asarray(self.ec, dtype=float)
        struct = np.asarray(self.estruct, dtype=bool)
        m = np.asarray(self.sum_m, dtype=float)
        with np.errstate(invalid="ignore", divide="ignore"):
            r = np.where(m > 0, np.asarray(self.sum_mr) / np.where(m > 0, m, 1.0), np.nan)

        t = np.zeros(c.size)
        if trend is not None:
            ti, tj = trend[i], trend[j]
            ok = ~struct & np.isfinite(ti) & np.isfinite(tj)
            t[ok] = (ti - tj)[ok]

        dw = m / (ell * ell)
        lap = coo_matrix((np.concatenate([-c, -c]), (np.concatenate([i, j]), np.concatenate([j, i]))), shape=(nv, nv)).tocsr()
        deg = np.bincount(i, weights=c, minlength=nv) + np.bincount(j, weights=c, minlength=nv)
        diag = deg + dw
        eps = 1e-9 * (float(diag.mean()) if nv else 1.0)
        A = lap + diags(diag + eps)
        b = dw * np.nan_to_num(r) + np.bincount(i, weights=c * t, minlength=nv) - np.bincount(j, weights=c * t, minlength=nv)

        ncomp, labels = connected_components(lap, directed=False)
        comp_data = np.bincount(labels, weights=m, minlength=ncomp) > 0
        x0 = np.where(np.isfinite(r), r, 0.0)
        # Startwert: Komponentenmittel der Messwerte, damit CG schnell konvergiert
        cm = np.bincount(labels, weights=np.nan_to_num(r) * m, minlength=ncomp)
        cw = np.bincount(labels, weights=m, minlength=ncomp)
        with np.errstate(invalid="ignore", divide="ignore"):
            mean_c = np.where(cw > 0, cm / np.where(cw > 0, cw, 1.0), 0.0)
        x0 = np.where(np.isfinite(r), r, mean_c[labels])
        if trend is not None:
            tr = np.where(np.isfinite(trend), trend, np.nan)
            # Ohne Messwert: Trend als Start
            x0 = np.where(np.isfinite(r), r, np.where(np.isfinite(tr), tr, x0))
        inv = 1.0 / (diag + eps)
        from scipy.sparse.linalg import LinearOperator

        M = LinearOperator((nv, nv), matvec=lambda v: inv * v)
        iters = [0]

        def count(_):
            iters[0] += 1

        z, info = cg(A, b, x0=x0, rtol=tol, atol=0.0, M=M, maxiter=20_000, callback=count)
        z = np.where(comp_data[labels], z, np.nan)
        return z, {"vertices": nv, "edges": int(c.size), "components": int(ncomp),
                   "iterations": iters[0], "converged": info == 0}


    # -- Krümmung (netzk) ----------------------------------------------------
    def structure_gaps(self) -> np.ndarray:
        """
        Punkte ohne Messwert, die über ebensolche an einem Bauwerk hängen: das
        Bauwerk selbst und die maskierten Meter seiner Zufahrten. Dort gilt kein
        Krümmungsterm; die Lücke wird gerade zwischen den letzten Messwerten
        beiderseits gefüllt, wie bei der Netzglättung erster Ordnung.
        """
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components

        nv = len(self.vx)
        if not nv:
            return np.zeros(0, dtype=bool)
        empty = np.asarray(self.sum_m, dtype=float) <= 0
        i = np.asarray(self.ei, dtype=np.int64)
        j = np.asarray(self.ej, dtype=np.int64)
        struct = np.asarray(self.estruct, dtype=bool)
        seed = np.zeros(nv, dtype=bool)
        seed[i[struct]] = True
        seed[j[struct]] = True
        seed &= empty
        both = empty[i] & empty[j]
        links = coo_matrix((np.ones(int(both.sum())), (i[both], j[both])), shape=(nv, nv))
        ncomp, labels = connected_components(links, directed=False)
        touched = np.bincount(labels, weights=seed.astype(float), minlength=ncomp) > 0
        return empty & touched[labels]

    def curvature_triplets(self, straight_deg: float = STRAIGHT_DEG):
        """
        Tripel (a, b, c, h₁, h₂): drei aufeinanderfolgende Punkte eines Ways und,
        über Knoten hinweg, zwei Ways, die fast gerade weiterlaufen. Nicht über
        Brückenenden und nicht in der Lücke um ein Bauwerk (structure_gaps): Dort
        würde der Krümmungsterm die Steigung der letzten Messwerte über die
        maskierten Meter verlängern, und kurze Brücken bekämen aus dem Rauschen
        beider Seiten eine erfundene Steigung.
        """
        nv = len(self.vx)
        vx = np.asarray(self.vx)
        vy = np.asarray(self.vy)
        is_node = np.zeros(nv, dtype=bool)
        if self.node_vertex:
            is_node[np.fromiter(self.node_vertex.values(), dtype=np.int64)] = True
        parts: list[tuple[np.ndarray, ...]] = []
        half: dict[int, list[tuple[int, int]]] = {}  # Knoten-Vertex → [(Nachbar, Way)]
        for w, seq in enumerate(self.way_seq):
            if seq is None:
                continue
            v, sv = seq
            if v.size < 2:
                continue
            h = np.diff(sv)
            if v.size >= 3:
                ok = (h[:-1] > 1e-6) & (h[1:] > 1e-6)
                if ok.any():
                    parts.append((v[:-2][ok], v[1:-1][ok], v[2:][ok], h[:-1][ok], h[1:][ok]))
            for k in np.flatnonzero(is_node[v]).tolist():
                if k > 0 and h[k - 1] > 1e-6:
                    half.setdefault(int(v[k]), []).append((int(v[k - 1]), w))
                if k < v.size - 1 and h[k] > 1e-6:
                    half.setdefault(int(v[k]), []).append((int(v[k + 1]), w))
        cos_lim = math.cos(math.radians(straight_deg))
        xa, xb, xc, x1, x2 = [], [], [], [], []
        for vtx, hs in half.items():
            if len(hs) < 2:
                continue
            units = []
            for nb, w in hs:
                dx, dy = vx[nb] - vx[vtx], vy[nb] - vy[vtx]
                d = math.hypot(dx, dy)
                units.append((nb, w, d, dx / d if d > 1e-6 else 0.0, dy / d if d > 1e-6 else 0.0))
            for i in range(len(units)):
                for j in range(i + 1, len(units)):
                    na, wa, da, ua, va = units[i]
                    nc, wc, dc, uc, vc = units[j]
                    if wa == wc or da <= 1e-6 or dc <= 1e-6:
                        continue  # gleicher Way: steckt schon in den Tripeln oben
                    if self.way_structure[wa] or self.way_structure[wc]:
                        continue
                    if ua * uc + va * vc <= cos_lim:
                        xa.append(na)
                        xb.append(vtx)
                        xc.append(nc)
                        x1.append(da)
                        x2.append(dc)
        if xa:
            parts.append((np.array(xa, dtype=np.int64), np.array(xb, dtype=np.int64), np.array(xc, dtype=np.int64),
                          np.array(x1, dtype=float), np.array(x2, dtype=float)))
        if not parts:
            empty = np.zeros(0, dtype=np.int64)
            return empty, empty, empty, np.zeros(0), np.zeros(0)
        a, b, c, h1, h2 = (np.concatenate(cols) for cols in zip(*parts))
        gap = self.structure_gaps()
        keep = ~(gap[a] | gap[b] | gap[c])
        return a[keep], b[keep], c[keep], h1[keep], h2[keep]

    def solve_curvature(self, cutoff_m: float, tol: float = 1e-8,
                        straight_deg: float = STRAIGHT_DEG) -> tuple[np.ndarray, dict]:
        """
        Netz mit Krümmungsterm für die Grenzwellenlänge cutoff_m (siehe netzk).
        Startwert ist die Netzglättung erster Ordnung; Vertices in Komponenten
        ohne Messwert bekommen NaN.
        """
        from scipy.sparse import coo_matrix, diags
        from scipy.sparse.csgraph import connected_components
        from scipy.sparse.linalg import LinearOperator, cg

        nv = len(self.vx)
        a, b, c, h1, h2 = self.curvature_triplets(straight_deg)
        wt = 2.0 / (h1 + h2)
        ca, cb, cc = 1.0 / h1, -(1.0 / h1 + 1.0 / h2), 1.0 / h2
        coef = (ca, cb, cc)
        idx = (a, b, c)
        rows, cols, vals = [], [], []
        for p in range(3):
            for q in range(3):
                rows.append(idx[p])
                cols.append(idx[q])
                vals.append(wt * coef[p] * coef[q])
        K = coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(nv, nv)).tocsr()

        # winziger Steigungsterm nur an Kanten zu Punkten ohne Tripel (lose Enden,
        # Bauwerke samt maskierter Zufahrt): füllt sie gerade zwischen ihren
        # Nachbarn, ohne den Rest zu verbiegen
        in_trip = np.zeros(nv, dtype=bool)
        for arr in (a, b, c):
            in_trip[arr] = True
        i = np.asarray(self.ei, dtype=np.int64)
        j = np.asarray(self.ej, dtype=np.int64)
        e = np.asarray(self.ec, dtype=float) * TIE_M2 * ~(in_trip[i] & in_trip[j])
        lap = coo_matrix((np.concatenate([-e, -e]), (np.concatenate([i, j]), np.concatenate([j, i]))), shape=(nv, nv)).tocsr()
        deg = np.bincount(i, weights=e, minlength=nv) + np.bincount(j, weights=e, minlength=nv)

        m = np.asarray(self.sum_m, dtype=float)
        with np.errstate(invalid="ignore", divide="ignore"):
            r = np.where(m > 0, np.asarray(self.sum_mr) / np.where(m > 0, m, 1.0), np.nan)
        lam = (cutoff_m / (2.0 * math.pi)) ** 4
        dw = m / lam
        A = K + lap + diags(deg + dw)
        diag = A.diagonal()
        eps = 1e-12 * (float(diag.mean()) if nv else 1.0)
        A = A + diags(np.full(nv, eps))
        rhs = dw * np.nan_to_num(r)

        x0, _ = self.solve(15.0, None)
        x0 = np.nan_to_num(x0)
        inv = 1.0 / (diag + eps)
        M = LinearOperator((nv, nv), matvec=lambda v: inv * v)
        iters = [0]

        def count(_):
            iters[0] += 1

        z, info = cg(A, rhs, x0=x0, rtol=tol, atol=0.0, M=M, maxiter=50_000, callback=count)
        links = coo_matrix((np.ones(i.size), (i, j)), shape=(nv, nv))
        ncomp, labels = connected_components(links, directed=False)
        comp_data = np.bincount(labels, weights=m, minlength=ncomp) > 0
        z = np.where(comp_data[labels], z, np.nan)
        return z, {"vertices": nv, "triplets": int(a.size), "iterations": iters[0], "converged": info == 0}


# ---------------------------------------------------------------------------
# Kennzahlen
# ---------------------------------------------------------------------------


def profile_metrics(s: np.ndarray, z: np.ndarray, length: float, spacing: float = 5.0,
                    window_m: float = 50.0, hysteresis_m: float = 0.5) -> dict | None:
    """Kennzahlen eines Höhenverlaufs z(s) (Bruchteile bzw. Meter), wie bei der Whittaker-Variante."""
    ok = np.isfinite(z)
    if length <= 0 or ok.sum() < 2:
        return None
    s, z = s[ok], z[ok]
    if s[-1] - s[0] <= 0:
        return None
    n_u = max(2, int(math.ceil(length / spacing)) + 1)
    su = np.linspace(0.0, length, n_u)
    zu = np.interp(su, s, z)
    step = length / (n_u - 1)
    gain, loss = hysteresis_gain_loss(zu, hysteresis_m)
    return {
        "gradient": float(np.sum(np.abs(np.diff(zu)))) / length,
        "net": float(zu[-1] - zu[0]) / length,
        "max": max_window_grade(zu, step, window_m),
        "gain": gain,
        "loss": loss,
    }


# ---------------------------------------------------------------------------
# Tiles: the network solve in square pieces with overlap
# ---------------------------------------------------------------------------


def way_extent(p: WayProfile) -> tuple[float, float, float, float, float, float]:
    """(xmin, ymin, xmax, ymax, cx, cy) of a way in the metric CRS."""
    if p.x is not None and p.x.size:
        xs, ys = p.x, p.y
    else:
        e = p.ends_xy or (0.0, 0.0, 0.0, 0.0)
        xs = np.array([e[0], e[2], *[c[2] for c in p.connectors]], dtype=float)
        ys = np.array([e[1], e[3], *[c[3] for c in p.connectors]], dtype=float)
    return (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()),
            float(0.5 * (xs.min() + xs.max())), float(0.5 * (ys.min() + ys.max())))


def plan_tiles(profiles: list[WayProfile], tile_m: float, overlap_m: float) -> list[tuple[list[int], list[bool]]]:
    """
    Split the network into square tiles of tile_m. Per tile: the member ways
    (every way reaching into the tile plus overlap_m, and everything attached
    through structures, so a long bridge or tunnel keeps both connection
    heights) and which members have their centre in the tile. Only those
    results count; the overlap keeps the tile border away from them. The
    smoothing reaches some tens of metres, so with an overlap of several
    hundred metres a way gets practically the same value as in one piece.
    """
    from collections import defaultdict

    n = len(profiles)
    ext = np.array([way_extent(p) for p in profiles]) if n else np.zeros((0, 6))
    core_key = [(int(np.floor(e[4] / tile_m)), int(np.floor(e[5] / tile_m))) for e in ext]
    members: dict[tuple[int, int], set[int]] = defaultdict(set)
    for k, e in enumerate(ext):
        ix0, ix1 = int(np.floor((e[0] - overlap_m) / tile_m)), int(np.floor((e[2] + overlap_m) / tile_m))
        iy0, iy1 = int(np.floor((e[1] - overlap_m) / tile_m)), int(np.floor((e[3] + overlap_m) / tile_m))
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                members[(ix, iy)].add(k)
    # Ways meeting at a node, to follow chains of structures beyond the overlap
    at_node: dict[int, list[int]] = defaultdict(list)
    for k, p in enumerate(profiles):
        for nid, *_ in p.connectors:
            at_node[nid].append(k)
    structural = [p.structure or p.s is None for p in profiles]
    tiles = []
    for key in sorted(set(core_key)):
        mem = set(members[key])
        todo = [k for k in mem if structural[k]]
        while todo:
            k = todo.pop()
            for nid, *_ in profiles[k].connectors:
                for j in at_node[nid]:
                    if j not in mem:
                        mem.add(j)
                        if structural[j]:
                            todo.append(j)
        ordered = sorted(mem)
        tiles.append((ordered, [core_key[k] == key for k in ordered]))
    return tiles


def solve_network(profiles: list[WayProfile], variants: list[Variant], core: list[bool] | None = None,
                  trend_sampler=None) -> tuple[dict[str, list[dict | None]], dict[str, dict]]:
    """
    Network variants (netz, netzk) on one connected piece of the network. Returns
    per variant the metrics of the core ways (all ways if core is None) in input
    order, and per variant the solver info. trend_sampler(x, y) gives DEM heights
    for the trend of netz variants with σ.
    """
    graph = NetworkGraph()
    seq_of = [0] * len(profiles)
    # ways with data first, so shared nodes get the position of their samples
    for k in [k for k, p in enumerate(profiles) if not p.structure] + [k for k, p in enumerate(profiles) if p.structure]:
        graph.add_way(profiles[k])
        seq_of[k] = len(graph.way_seq) - 1
    vx, vy = np.asarray(graph.vx), np.asarray(graph.vy)
    keep = [k for k in range(len(profiles)) if core is None or core[k]]
    grids: dict[float, TrendGrid] = {}
    results: dict[str, list[dict | None]] = {}
    infos: dict[str, dict] = {}
    for v in variants:
        if v.art == "netz":
            trend = None
            if v.sigma is not None and len(vx):
                if v.sigma not in grids:
                    bbox = (float(vx.min()), float(vy.min()), float(vx.max()), float(vy.max()))
                    grids[v.sigma] = TrendGrid.build(bbox, v.sigma, trend_sampler)
                trend = grids[v.sigma].at(vx, vy)
            z, info = graph.solve(v.ell, trend)
        elif v.art == "netzk":
            z, info = graph.solve_curvature(v.ell)
        else:
            raise ValueError(f"{v.name} is not a network variant")
        out = []
        for k in keep:
            seq_v, seq_s = graph.way_seq[seq_of[k]]
            out.append(profile_metrics(seq_s, z[seq_v], profiles[k].length))
        results[v.name] = out
        infos[v.name] = info
    return results, infos


def solve_tiled(profiles: list[WayProfile], variants: list[Variant], tile_m: float, overlap_m: float,
                trend_sampler=None) -> dict[str, list[dict | None]]:
    """Like solve_network, tile by tile in this process (the pipeline spreads tiles over workers)."""
    out = {v.name: [None] * len(profiles) for v in variants}
    for members, core in plan_tiles(profiles, tile_m, overlap_m):
        res, _ = solve_network([profiles[k] for k in members], variants, core, trend_sampler)
        core_ids = [k for k, c in zip(members, core) if c]
        for name, vals in res.items():
            for k, m in zip(core_ids, vals):
                out[name][k] = m
    return out


def raw_profile(p: WayProfile) -> tuple[np.ndarray, np.ndarray] | None:
    """Gemessene Höhen ohne Lücken (linear überbrückt)."""
    if p.s is None or p.r is None:
        return None
    ok = np.isfinite(p.r) & (p.w > 0)
    if ok.sum() < 2:
        return None
    return p.s, np.interp(p.s, p.s[ok], p.r[ok])


# ---------------------------------------------------------------------------
# Valhalla nachgebaut (mjolnir/elevationbuilder.cc, skadi/util.cc, Stand Dezember 2026)
# ---------------------------------------------------------------------------

# Abstand der Höhenproben je Kante; jede Abschnittssteigung wird durch ihn geteilt
VALHALLA_POSTING_M = 60.0
# kürzere Kanten bekommen Steigung 0
VALHALLA_MIN_EDGE_M = 10.0
# gespeichertes Höhenprofil (Auf und Ab): höchstens alle 32 m, dazu die Kantenenden
VALHALLA_PROFILE_M = 32.0
# Brücken und Tunnel: Klasse 4 bis 8 (etwa ±3 %), steilster Abschnitt höchstens 3 %
VALHALLA_STRUCTURE_CLASSES = (4, 8)
VALHALLA_STRUCTURE_MAX_PCT = 3.0


def valhalla_positions(length: float) -> np.ndarray:
    """Abtaststellen einer Kante ab ihrem Anfang: alle 60 m, solange vor dem Ende, dazu das Ende."""
    return np.append(np.arange(0.0, length, VALHALLA_POSTING_M), length)


def valhalla_weighted_grade(heights: np.ndarray) -> tuple[float, float, float]:
    """
    Wie skadi::weighted_grade: Steigung je Abschnitt = Δh · 100 / 60 (Prozent), auf
    −10 bis +15 % gekappt und mit 1 + g/7 (bergauf) bzw. 1 + g/17 gewichtet gemittelt.
    Dazu der steilste Auf- und Abschnitt, ungekappt. Rückgabe in Prozent.
    """
    g = np.diff(np.asarray(heights, dtype=float)) * (100.0 / VALHALLA_POSTING_M)
    if g.size == 0:
        return 0.0, 0.0, 0.0
    gc = np.clip(g, -10.0, 15.0)
    weight = 1.0 + gc / np.where(gc > 0, 7.0, 17.0)
    return float(np.sum(gc * weight) / np.sum(weight)), float(max(0.0, g.max())), float(min(0.0, g.min()))


def valhalla_grade_class(weighted_pct: float) -> int:
    """Valhallas 4-bit-Klasse: 0 = −10 %, 6 = 0 %, 15 = +15 %."""
    return int(min(15, max(0, math.floor(weighted_pct * 0.6 + 6.5))))


def valhalla_class_grade(cls: int) -> float:
    """Klassenmitte als Steigung (Bruchteil)."""
    return (cls - 6) / 0.6 / 100.0


def _valhalla_bounds(length: float, cuts) -> list[float]:
    inner = sorted(float(c) for c in cuts if MERGE_TOL_M < c < length - MERGE_TOL_M)
    out = [0.0]
    for c in inner:
        if c - out[-1] > MERGE_TOL_M:
            out.append(c)
    out.append(float(length))
    return out


def _valhalla_sum(edges: list[tuple[float, int, float, float]], z: np.ndarray, length: float) -> dict:
    """edges: (Länge, Klasse, steilster Auf-, steilster Abschnitt in %) → Kennzahlen je Way."""
    net = sum(le * valhalla_class_grade(c) for le, c, _, _ in edges) / length
    grad = sum(le * abs(valhalla_class_grade(c)) for le, c, _, _ in edges) / length
    mx = max((max(up, -down) / 100.0 for _, _, up, down in edges), default=0.0)
    gain, loss = hysteresis_gain_loss(z, 0.5)
    return {"gradient": grad, "net": net, "max": mx, "gain": gain, "loss": loss}


def valhalla_way_metrics(s: np.ndarray, h: np.ndarray, length: float, cuts) -> dict | None:
    """
    Ein Way mit Rohhöhen h(s), geteilt an den Kreuzungen (cuts, Abstand entlang des
    Ways) in Valhallas Kanten. Masken zählen nicht: Valhalla nimmt das DGM, wie es ist.
    Netto- und mittlere Steigung längengewichtet über die Kanten, in Way-Richtung.
    """
    s = np.asarray(s, dtype=float)
    h = np.asarray(h, dtype=float)
    ok = np.isfinite(h)
    if length <= 0 or ok.sum() < 2:
        return None
    s, h = s[ok], h[ok]
    edges, zs = [], []
    bounds = _valhalla_bounds(length, cuts)
    for a, b in zip(bounds[:-1], bounds[1:]):
        le = b - a
        heights = np.interp(a + valhalla_positions(le), s, h)
        wg, up, down = valhalla_weighted_grade(heights) if le >= VALHALLA_MIN_EDGE_M else (0.0, 0.0, 0.0)
        edges.append((le, valhalla_grade_class(wg), up, down))
        prof = np.interp(a + np.linspace(0.0, le, int(le // VALHALLA_PROFILE_M) + 2), s, h)
        zs.append(prof if not zs else prof[1:])
    return _valhalla_sum(edges, np.concatenate(zs), length)


def valhalla_structure_metrics(points: list[tuple[float, float]], length: float) -> dict | None:
    """
    Brücke oder Tunnel: points = (Abstand, DGM-Höhe) an den Kantenenden. Wie im
    elevationbuilder laufen die Höhen linear vom Anfang aus in Schritten Δh / Punktzahl
    (das Ende wird knapp verfehlt); die Klasse wird auf 4 bis 8 gekappt, der steilste
    Abschnitt auf 3 %. Auf und Ab aus der Geraden zwischen den Knotenhöhen.
    """
    pts = sorted(points)
    if length <= 0 or len(pts) < 2 or not all(np.isfinite(hh) for _, hh in pts):
        return None
    lo, hi = VALHALLA_STRUCTURE_CLASSES
    edges, z = [], [pts[0][1]]
    for (a, ha), (b, hb) in zip(pts[:-1], pts[1:]):
        le = b - a
        if le <= 0:
            continue
        n = valhalla_positions(le).size
        heights = ha + (hb - ha) / n * np.arange(n)
        wg, up, down = valhalla_weighted_grade(heights) if le >= VALHALLA_MIN_EDGE_M else (0.0, 0.0, 0.0)
        cls = min(hi, max(lo, valhalla_grade_class(wg)))
        edges.append((le, cls, min(up, VALHALLA_STRUCTURE_MAX_PCT), max(down, -VALHALLA_STRUCTURE_MAX_PCT)))
        z.append(hb)
    if not edges:
        return None
    return _valhalla_sum(edges, np.asarray(z, dtype=float), length)


def per_way_variant(v: Variant, p: WayProfile, trend_at_samples: np.ndarray | None,
                    end_heights: tuple[float, float] | None) -> dict | None:
    """Varianten ohne Netz: trend, valhalla, grob60, roh. end_heights für Bauwerke."""
    if v.art == "valhalla":
        # Bauwerke brauchen DGM-Höhen an den Enden, das übernimmt der Aufrufer
        if p.structure or p.s is None or p.r is None:
            return None
        return valhalla_way_metrics(p.s, p.r, p.length, [c[1] for c in p.connectors])
    if p.structure or p.s is None:
        if end_heights is None or not all(np.isfinite(end_heights)):
            return None
        return profile_metrics(np.array([0.0, p.length]), np.array(end_heights, dtype=float), p.length)
    if v.art == "trend":
        if trend_at_samples is None:
            return None
        return profile_metrics(p.s, trend_at_samples, p.length)
    raw = raw_profile(p)
    if raw is None:
        return None
    s, r = raw
    if v.art == "roh":
        return profile_metrics(s, r, p.length)
    if v.art == "grob60":
        if p.length < 10.0:
            return {"gradient": 0.0, "net": 0.0, "max": 0.0, "gain": 0.0, "loss": 0.0}
        n = max(2, int(math.ceil(p.length / 60.0)) + 1)
        sv = np.linspace(0.0, p.length, n)
        return profile_metrics(sv, np.interp(sv, s, r), p.length)
    raise ValueError(v.art)

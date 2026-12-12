"""
Höhen für Brücken, Tunnel und überdeckte Ways ("DEM-entkoppelt").

Das DEM zeigt dort das Gelände unter bzw. über dem Bauwerk, nicht die
Fahrbahn. Statt solche Ways mit Steigung 0 zu belegen, werden ihre Knoten
zwischen den bekannten Höhen der Anschluss-Ways interpoliert:

- Jeder entkoppelte Way wird an seinen Endknoten und an inneren Knoten, an
  denen ein anderer entkoppelter Way endet, in Kanten zerlegt (Gewicht 1/Länge).
- Bekannte Höhen kommen von normalen Ways, die einen dieser Knoten berühren
  (Wert aus deren geglättetem Profil; mehrere Werte werden gemittelt).
- Pro Zusammenhangskomponente wird die harmonische Interpolation gelöst
  (Laplace mit Dirichlet-Rändern). Für eine einfache Kette ist das genau die
  lineare Interpolation entlang der Strecke zwischen den Widerlagern.
- Komponenten ohne bekannte Höhe bleiben ohne Wert (NaN).

Vorbild: GraphHopper und openrouteservice interpolieren Brücken und Tunnel
ebenfalls zwischen Anfangs- und Endhöhe.
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np


def split_edges(node_ids: np.ndarray, cumlen: np.ndarray, vertex_set: set[int]) -> list[tuple[int, int, float]]:
    """Zerlegt einen Way an Knoten aus vertex_set (plus Endknoten) in Kanten (a, b, länge)."""
    idx = [0] + [i for i in range(1, len(node_ids) - 1) if int(node_ids[i]) in vertex_set] + [len(node_ids) - 1]
    edges = []
    for a, b in zip(idx[:-1], idx[1:], strict=True):
        length = float(cumlen[b] - cumlen[a])
        na, nb = int(node_ids[a]), int(node_ids[b])
        if na != nb:
            edges.append((na, nb, max(length, 0.1)))
    return edges


def harmonic_interpolation(
    edges: list[tuple[int, int, float]],
    known: dict[int, float],
) -> dict[int, float]:
    """Löst die Knotenhöhen je Komponente; bekannte Knoten bleiben fest."""
    adj: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for a, b, length in edges:
        w = 1.0 / length
        adj[a].append((b, w))
        adj[b].append((a, w))

    result: dict[int, float] = {}
    seen: set[int] = set()
    for start in adj:
        if start in seen:
            continue
        comp = []
        stack = [start]
        seen.add(start)
        while stack:
            v = stack.pop()
            comp.append(v)
            for u, _ in adj[v]:
                if u not in seen:
                    seen.add(u)
                    stack.append(u)

        fixed = {v: known[v] for v in comp if v in known}
        if not fixed:
            continue
        free = [v for v in comp if v not in fixed]
        result.update(fixed)
        if not free:
            continue
        pos = {v: i for i, v in enumerate(free)}
        m = len(free)
        if m <= 2000:
            A = np.zeros((m, m))
            rhs = np.zeros(m)
            for v in free:
                i = pos[v]
                for u, w in adj[v]:
                    A[i, i] += w
                    if u in pos:
                        A[i, pos[u]] -= w
                    else:
                        rhs[i] += w * fixed[u]
            sol = np.linalg.solve(A, rhs)
        else:  # sehr große Tunnelnetze: dünn besetzt lösen
            from scipy.sparse import coo_matrix
            from scipy.sparse.linalg import spsolve

            rows, cols, vals = [], [], []
            rhs = np.zeros(m)
            for v in free:
                i = pos[v]
                for u, w in adj[v]:
                    rows.append(i)
                    cols.append(i)
                    vals.append(w)
                    if u in pos:
                        rows.append(i)
                        cols.append(pos[u])
                        vals.append(-w)
                    else:
                        rhs[i] += w * fixed[u]
            sol = spsolve(coo_matrix((vals, (rows, cols)), shape=(m, m)).tocsc(), rhs)
        for v, h in zip(free, sol, strict=True):
            result[v] = float(h)
    return result

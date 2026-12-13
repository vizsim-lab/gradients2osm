"""
OSM-Prüfung: Stellen, an denen OSM-Daten und Höhenmodell nicht zusammenpassen.

Nichts davon fließt in die Steigungen ein; die Listen helfen, Fehler in OSM
(oder im DGM) zu finden, die sich sonst als Scheinsteigung zeigen:

- Kreuzungen ohne gemeinsamen Knoten: Zwei Straßen kreuzen sich, ohne
  verbunden zu sein, und keine ist als Brücke/Tunnel getaggt. Auf gleichem
  layer fehlt meist ein Kreuzungsknoten oder ein bridge/tunnel-Tag, auf
  verschiedenem layer fehlt das Bauwerk-Tag – dann rechnet die obere Straße mit
  dem Gelände der unteren.
- Höhensprünge an Knoten: Die geglätteten Profile der Ways, die sich an einem
  Knoten treffen, enden auf verschiedenen Höhen. Typisch für fehlende
  Brücken-/Tunnel-Tags, Rampen, Böschungen und Fehler im DGM.
- Zu steile Brücken/Tunnel: Die Interpolation zwischen den Anschlüssen ergab
  mehr als --wh-structure-max-grade-pct; meist hängt ein Ende in OSM auf der
  falschen Ebene.
"""

from __future__ import annotations

import numpy as np

# Klassen, die nicht in die Kacheln kommen (wie build_pmtiles.sh) – dort
# kreuzen Wege Straßen oft ohne Knoten, ohne dass es für Routing zählt.
NOT_IN_TILES = {"service", "footway", "path", "steps", "bridleway", "corridor", "construction", "proposed",
                "platform", "elevator", "escalator"}

DEFAULT_JUMP_MIN_M = 1.0


def find_unconnected_crossings(
    road_xy: list[np.ndarray],
    road_nodes: list[np.ndarray],
    road_layers: list[int],
    road_highways: list[str],
    exclude: set[str] = NOT_IN_TILES,
) -> list[tuple[int, int, float, float]]:
    """
    Paare (k_a, k_b, x, y) von Straßen (Indizes in road_xy, ohne Brücken und
    Tunnel), die sich im Inneren kreuzen, ohne einen Knoten zu teilen. Ob der
    layer gleich ist, entscheidet der Aufrufer. Geschlossene Ways (Flächen,
    Kreisverkehre) zählen nicht. Koordinaten metrisch.
    """
    import shapely
    from shapely import STRtree

    idx = [
        k for k, xy in enumerate(road_xy)
        if road_highways[k] not in exclude and len(xy) >= 2
        and not (len(road_nodes[k]) > 3 and road_nodes[k][0] == road_nodes[k][-1])
    ]
    if len(idx) < 2:
        return []
    lines = [shapely.LineString(road_xy[k]) for k in idx]
    tree = STRtree(lines)
    left, right = tree.query(lines, predicate="crosses")
    out = []
    for ia, ib in zip(left.tolist(), right.tolist()):
        if ia >= ib:
            continue  # jedes Paar einmal
        ka, kb = idx[ia], idx[ib]
        if np.intersect1d(road_nodes[ka], road_nodes[kb]).size:
            continue
        inter = shapely.intersection(lines[ia], lines[ib])
        pts = [g for g in getattr(inter, "geoms", [inter]) if g.geom_type == "Point" and not g.is_empty]
        if not pts:
            continue
        out.append((ka, kb, float(pts[0].x), float(pts[0].y)))
    return out


def height_jumps(
    node_lo: dict[int, tuple[float, int]],
    node_hi: dict[int, tuple[float, int]],
    node_count: dict[int, int],
    min_jump_m: float = DEFAULT_JUMP_MIN_M,
) -> list[tuple[int, float, int, int, int]]:
    """(Knoten, Sprung m, Way tief, Way hoch, Anzahl Ways) für Sprünge ab min_jump_m, größte zuerst."""
    out = []
    for n, (h_lo, w_lo) in node_lo.items():
        if node_count.get(n, 0) < 2:
            continue
        h_hi, w_hi = node_hi[n]
        jump = h_hi - h_lo
        if jump >= min_jump_m and w_lo != w_hi:
            out.append((n, jump, w_lo, w_hi, node_count[n]))
    out.sort(key=lambda t: -t[1])
    return out

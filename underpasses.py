"""
Unterführungen: Straßen, die unter einer Brücke hindurchführen.

Das Höhenmodell (DGM) kennt die Brücke nicht, aber auch nicht die Straße
darunter: Unter dem Brückendeck gibt es keine Bodenpunkte, das DGM
interpoliert dort zwischen dem, was ringsum liegt – an Bahndämmen auch
zwischen Widerlagern und Dammschultern. Entlang der Straße entsteht dann ein
Buckel oder eine Stufe, die es nicht gibt; kurze Ways unter Bahnbrücken
landen so ganz oben in der Ausreißer-Liste.

Erkannt wird eine Unterführung in OSM daran, dass eine Brücke (bridge=* an
Bahn, Straße, Weg, Kanal …) die Straße kreuzt, ohne einen Knoten mit ihr zu
teilen. Die Straße wird unter dem Brückendeck samt Puffer für die Widerlager
maskiert: Dort zählt das DGM nicht, die Glättung überbrückt die Lücke aus
den Höhen davor und dahinter.

Breite des Decks: aus einer man_made=bridge-Fläche, wenn es eine gibt,
sonst eine typische halbe Breite je Brückenart, geteilt durch den Sinus des
Kreuzungswinkels (schräge Brücken überdecken mehr Straße).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np

# typische halbe Breite des Brückendecks in Metern
HALF_WIDTH_M = {"Bahn": 7.0, "Straße": 8.0, "Weg": 2.5, "sonstige": 5.0}
# Reihenfolge, wenn mehrere Brücken über einem Way liegen
KIND_RANK = {"Bahn": 0, "Straße": 1, "Weg": 2, "sonstige": 3}
PATH_HIGHWAYS = {"footway", "path", "cycleway", "steps", "pedestrian", "bridleway", "corridor", "track"}
DEFAULT_BUFFER_M = 5.0
# Kreuzung so nah am Brückenende: die Brücke endet auf der Straße, statt sie zu überspannen
END_TOL_M = 1.0


def structure_kind(tags) -> str:
    if tags.get("railway"):
        return "Bahn"
    hw = tags.get("highway")
    if hw in PATH_HIGHWAYS:
        return "Weg"
    if hw:
        return "Straße"
    return "sonstige"


@dataclass(slots=True)
class Structure:
    """Brücke (Linie) oder Brückenfläche (man_made=bridge) aus OSM."""

    osm_id: int
    kind: str
    coords: np.ndarray  # (n, 2) lon/lat
    node_ids: np.ndarray
    area: bool = False
    layer: int = 1  # Brücke ohne layer-Tag: über dem Boden


@dataclass(slots=True)
class Underpass:
    """Ergebnis je Straße: maskierte Abschnitte (Abstand entlang) und Brückenart."""

    intervals: tuple[tuple[float, float], ...]
    kind: str
    length_m: float


def _merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _direction(line, s: float) -> np.ndarray:
    import shapely

    length = line.length
    p0 = shapely.line_interpolate_point(line, max(0.0, s - 1.0))
    p1 = shapely.line_interpolate_point(line, min(length, s + 1.0))
    v = np.array([p1.x - p0.x, p1.y - p0.y])
    n = np.hypot(*v)
    return v / n if n > 0 else np.array([1.0, 0.0])


def find_underpasses(
    road_coords: list[np.ndarray],
    road_nodes: list[np.ndarray],
    structures: list[Structure],
    structure_coords: list[np.ndarray],
    buffer_m: float = DEFAULT_BUFFER_M,
    road_layers: list[int] | None = None,
) -> dict[int, Underpass]:
    """
    road_coords / structure_coords: metrische Koordinaten (gleiches CRS).
    Gibt für jede betroffene Straße (Index in road_coords) die maskierten
    Abschnitte zurück. Die Straße, die unter der Brücke kreuzt, trägt die
    Brückenart; Nachbar-Ways, die im Fußabdruck enden (OSM teilt Straßen oft
    genau an der Brücke), werden dort ebenfalls maskiert, aber nicht als
    Unterführung gekennzeichnet.

    Keine Unterführung: Straßen mit höherem layer als die Brücke, und Brücken,
    die nur mit einem freien Ende auf der Straße liegen (bei geteilten
    Viadukten schließt dort die nächste Brücke an, das zählt).
    """
    import shapely
    from shapely import STRtree

    if not road_coords or not structures:
        return {}
    lines = [i for i, st in enumerate(structures) if not st.area and len(structure_coords[i]) >= 2]
    areas = [i for i, st in enumerate(structures) if st.area and len(structure_coords[i]) >= 4]
    if not lines:
        return {}
    roads = [shapely.LineString(c) for c in road_coords]
    road_tree = STRtree(roads)
    struct_lines = [shapely.LineString(structure_coords[i]) for i in lines]
    tree = STRtree(struct_lines)
    area_geoms = []
    for i in areas:
        try:
            poly = shapely.Polygon(structure_coords[i])
            area_geoms.append(poly if poly.is_valid else poly.buffer(0))
        except Exception:  # noqa: BLE001 – kaputte Fläche: ohne sie weiter
            continue
    area_tree = STRtree(area_geoms) if area_geoms else None
    # Brückenenden, an denen eine weitere Brücke anschließt
    end_use = Counter(int(n) for i in lines for n in (structures[i].node_ids[0], structures[i].node_ids[-1]))

    intervals: dict[int, list[tuple[float, float]]] = {}
    kinds: dict[int, str] = {}

    def add(ri: int, a: float, b: float) -> None:
        a, b = max(0.0, a), min(roads[ri].length, b)
        if b > a:
            intervals.setdefault(ri, []).append((a, b))

    road_idx, line_idx = tree.query(roads, predicate="intersects")
    for ri, li in zip(road_idx.tolist(), line_idx.tolist()):
        st = structures[lines[li]]
        # angeschlossen (gemeinsamer Knoten): keine Unterführung, sondern Zufahrt
        if np.intersect1d(road_nodes[ri], st.node_ids).size:
            continue
        if road_layers is not None and road_layers[ri] > st.layer:
            continue  # Straße liegt über der Brücke
        road, bridge = roads[ri], struct_lines[li]
        inter = shapely.intersection(road, bridge)
        points = [g for g in getattr(inter, "geoms", [inter]) if g.geom_type == "Point" and not g.is_empty]
        for pt in points:  # keine Punkte: liegen längs übereinander, keine Kreuzung
            sb = float(bridge.project(pt))
            if sb < END_TOL_M or sb > bridge.length - END_TOL_M:
                end = st.node_ids[0] if sb < END_TOL_M else st.node_ids[-1]
                if end_use[int(end)] < 2:
                    continue  # freies Brückenende auf der Straße
            s = float(road.project(pt))
            u, v = _direction(road, s), _direction(bridge, sb)
            sin = abs(float(u[0] * v[1] - u[1] * v[0]))
            half = HALF_WIDTH_M.get(st.kind, 5.0) / max(sin, 0.3)
            a, b = s - half, s + half
            if area_tree is not None:
                for ai in area_tree.query(pt, predicate="intersects").tolist():
                    covered = shapely.intersection(road, area_geoms[ai])
                    for seg in getattr(covered, "geoms", [covered]):
                        if seg.is_empty or seg.geom_type != "LineString":
                            continue
                        sa = float(road.project(shapely.Point(seg.coords[0])))
                        se = float(road.project(shapely.Point(seg.coords[-1])))
                        lo, hi = min(sa, se), max(sa, se)
                        if lo - 1.0 <= s <= hi + 1.0:
                            a, b = lo, hi  # Fläche bekannt: deren Ausdehnung statt der Annahme
            add(ri, a - buffer_m, b + buffer_m)
            if KIND_RANK.get(st.kind, 9) < KIND_RANK.get(kinds.get(ri, ""), 9):
                kinds[ri] = st.kind
            # Nachbar-Ways im Fußabdruck (Kreis um den Kreuzungspunkt)
            radius = max(s - a, b - s) + buffer_m
            for rj in road_tree.query(pt.buffer(radius), predicate="intersects").tolist():
                if rj == ri:
                    continue
                d = float(roads[rj].distance(pt))
                if d >= radius:
                    continue
                sj = float(roads[rj].project(pt))
                half_j = float(np.sqrt(radius * radius - d * d))
                add(rj, sj - half_j, sj + half_j)
    out = {}
    for ri, ivs in intervals.items():
        merged = _merge(ivs)
        out[ri] = Underpass(tuple(merged), kinds.get(ri, ""), float(sum(b - a for a, b in merged)))
    return out

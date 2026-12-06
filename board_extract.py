"""
board_extract — read the geometry freespace.py needs from the live KiCad board.

  outline    Edge.Cuts shapes chained into closed loops (mm)
  obstacles  fixed footprints (locked, or listed in fixed_refs), keepout rule areas
  parts      movable footprints with courtyard size and cluster name

Coordinates: kipy gives nanometres; everything here is converted to mm.
"""

from __future__ import annotations

import math

from kipy import KiCad
from kipy.proto.board.board_types_pb2 import BoardLayer, FootprintMountingStyle, PadType
from kipy.board_types import (BoardSegment, BoardArc, BoardCircle, BoardRectangle,
                              BoardPolygon, BoardBezier)

from freespace import Obstacle, Part, Loop

NM = 1_000_000.0
ARC_STEPS_PER_90 = 8


def _mm(v) -> tuple[float, float]:
    return (v.x / NM, v.y / NM)


# --------------------------------------------------------------------------- #
# Shapes -> polylines
# --------------------------------------------------------------------------- #

def _arc_points(start, mid, end) -> list[tuple[float, float]]:
    """Approximate a 3-point arc with line segments."""
    (x1, y1), (x2, y2), (x3, y3) = _mm(start), _mm(mid), _mm(end)
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [(x1, y1), (x3, y3)]
    ux = ((x1**2 + y1**2) * (y2 - y3) + (x2**2 + y2**2) * (y3 - y1) + (x3**2 + y3**2) * (y1 - y2)) / d
    uy = ((x1**2 + y1**2) * (x3 - x2) + (x2**2 + y2**2) * (x1 - x3) + (x3**2 + y3**2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1 = math.atan2(y1 - uy, x1 - ux)
    a2 = math.atan2(y2 - uy, x2 - ux)
    a3 = math.atan2(y3 - uy, x3 - ux)

    def ccw(a, b):  # angle from a to b going counter-clockwise, in [0, 2pi)
        return (b - a) % (2 * math.pi)

    sweep = ccw(a1, a3)
    if ccw(a1, a2) > sweep:  # mid not on the ccw path -> go clockwise
        sweep -= 2 * math.pi
    n = max(2, int(abs(sweep) / (math.pi / 2) * ARC_STEPS_PER_90))
    return [(ux + r * math.cos(a1 + sweep * i / n), uy + r * math.sin(a1 + sweep * i / n))
            for i in range(n + 1)]


def _circle_points(center, radius_point) -> Loop:
    cx, cy = _mm(center)
    px, py = _mm(radius_point)
    r = math.hypot(px - cx, py - cy)
    n = 4 * ARC_STEPS_PER_90
    return [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n))
            for i in range(n)]


def _polyline_points(polyline) -> list[tuple[float, float]]:
    pts = []
    for node in polyline.nodes:
        if node.has_point:
            pts.append(_mm(node.point))
        else:  # arc node
            arc = node.arc
            pts.extend(_arc_points(arc.start, arc.mid, arc.end))
    return pts


def shapes_to_loops(shapes, tol_mm: float = 0.01) -> list[Loop]:
    """Turn a set of graphic shapes into closed loops.

    Closed shapes (circle, rectangle, polygon) become loops directly; open
    pieces (segments, arcs, beziers) are chained end-to-end.
    """
    loops: list[Loop] = []
    pieces: list[list[tuple[float, float]]] = []
    for s in shapes:
        if isinstance(s, BoardCircle):
            loops.append(_circle_points(s.center, s.radius_point))
        elif isinstance(s, BoardRectangle):
            (x1, y1), (x2, y2) = _mm(s.top_left), _mm(s.bottom_right)
            loops.append([(x1, y1), (x2, y1), (x2, y2), (x1, y2)])
        elif isinstance(s, BoardPolygon):
            for pwh in s.polygons:
                loops.append(_polyline_points(pwh.outline))
                for hole in pwh.holes:
                    loops.append(_polyline_points(hole))
        elif isinstance(s, BoardSegment):
            pieces.append([_mm(s.start), _mm(s.end)])
        elif isinstance(s, BoardArc):
            pieces.append(_arc_points(s.start, s.mid, s.end))
        elif isinstance(s, BoardBezier):  # rare on Edge.Cuts; straight-line approximation
            pieces.append([_mm(s.start), _mm(s.end)])

    def close(a, b):
        return abs(a[0] - b[0]) <= tol_mm and abs(a[1] - b[1]) <= tol_mm

    while pieces:
        chain = pieces.pop()
        grown = True
        while grown and not (len(chain) > 2 and close(chain[0], chain[-1])):
            grown = False
            for i, p in enumerate(pieces):
                if close(chain[-1], p[0]):
                    chain += p[1:]
                elif close(chain[-1], p[-1]):
                    chain += p[::-1][1:]
                elif close(chain[0], p[-1]):
                    chain = p[:-1] + chain
                elif close(chain[0], p[0]):
                    chain = p[::-1][:-1] + chain
                else:
                    continue
                pieces.pop(i)
                grown = True
                break
        if len(chain) > 2 and close(chain[0], chain[-1]):
            loops.append(chain[:-1])
        # open chains are ignored (broken outline); DRC reports those anyway
    return [l for l in loops if len(l) >= 3]


def _bbox(loops: list[Loop]) -> tuple[float, float, float, float]:
    xs = [p[0] for l in loops for p in l]
    ys = [p[1] for l in loops for p in l]
    return (min(xs), min(ys), max(xs), max(ys))


# --------------------------------------------------------------------------- #
# Board readers
# --------------------------------------------------------------------------- #

def board_outline(board) -> list[Loop]:
    edge = [s for s in board.get_shapes() if s.layer == BoardLayer.BL_Edge_Cuts]
    return shapes_to_loops(edge)


def _side(fp) -> str:
    return "B" if fp.layer == BoardLayer.BL_B_Cu else "F"


def _is_through_hole(fp) -> bool:
    try:
        if fp.attributes.mounting_style == FootprintMountingStyle.FMS_THROUGH_HOLE:
            return True
    except Exception:
        pass
    return any(p.pad_type in (PadType.PT_PTH, PadType.PT_NPTH) for p in fp.definition.pads)


def footprint_courtyard(board, fp) -> tuple[list[Loop], tuple[float, float, float, float]]:
    """Courtyard loops + bbox in mm; falls back to KiCad's footprint bounding box."""
    layer = BoardLayer.BL_B_CrtYd if _side(fp) == "B" else BoardLayer.BL_F_CrtYd
    crt = [s for s in fp.definition.shapes if s.layer == layer]
    loops = shapes_to_loops(crt) if crt else []
    if loops:
        bb = _bbox(loops)
        px, py = _mm(fp.position)
        # sanity check: courtyard must be near the footprint origin (absolute coords)
        if bb[0] - 2 <= px <= bb[2] + 2 and bb[1] - 2 <= py <= bb[3] + 2:
            return loops, bb
    box = board.get_item_bounding_box(fp)
    if box is None:
        px, py = _mm(fp.position)
        return [], (px, py, px, py)
    x, y = box.pos.x / NM, box.pos.y / NM
    return [], (x, y, x + box.size.x / NM, y + box.size.y / NM)


def _cluster_name(fp, group_by: str, groups: dict[str, str]) -> str:
    ref = fp.reference_field.text.value
    if ref in groups:
        return groups[ref]
    if group_by == "prefix":
        return "".join(ch for ch in ref if ch.isalpha()) or "?"
    # Prefer the sheet *file* name: imported projects (e.g. from Altium) often have
    # placeholder sheet names like "/Designator_1/", while the file says what it is.
    fname = getattr(fp, "symbol_sheet_filename", "") or ""
    sname = (getattr(fp, "symbol_sheet_name", "") or "").strip("/")
    if fname:
        stem = fname.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        stem = stem[:-len(".kicad_sch")] if stem.endswith(".kicad_sch") else stem
        if sname == "":  # root sheet
            return "root"
        return stem
    return sname or "root"


def _inside(loops: list[Loop], x: float, y: float) -> bool:
    inside = False
    for loop in loops:
        n = len(loop)
        for i in range(n):
            (ax, ay), (bx, by) = loop[i], loop[(i + 1) % n]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
    return inside


def extract(fixed_refs: list[str] | None = None, group_by: str = "sheet",
            groups: dict[str, str] | None = None, block: str = "locked"):
    """Read outline, obstacles and parts from the board open in KiCad.

    fixed_refs: extra references to treat as fixed (besides locked footprints)
    group_by:   "sheet" (schematic sheet name) or "prefix" (C, R, U ...)
    groups:     explicit {ref: cluster} overrides
    block:      "locked" -> only fixed parts block space (planning a re-layout)
                "all"    -> every placed part on the board blocks space (what is left now)
    """
    board = KiCad().get_board()
    outline = board_outline(board)
    fixed = set(fixed_refs or [])
    groups = groups or {}

    obstacles: list[Obstacle] = []
    parts: list[Part] = []
    skipped_outside = []

    for fp in board.get_footprints():
        ref = fp.reference_field.text.value
        loops, bb = footprint_courtyard(board, fp)
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        on_board = bool(outline) and _inside(outline, cx, cy)
        is_fixed = fp.locked or ref in fixed
        side = _side(fp)

        if is_fixed or (block == "all" and on_board):
            if on_board or is_fixed:
                obstacles.append(Obstacle(
                    name=ref,
                    side="both" if _is_through_hole(fp) else side,
                    bbox=bb, loops=loops))
            if is_fixed:
                continue
        if not on_board:
            skipped_outside.append(ref)
        parts.append(Part(ref=ref, cluster=_cluster_name(fp, group_by, groups), side=side,
                          w=bb[2] - bb[0], h=bb[3] - bb[1]))

    for z in board.get_zones():
        if not z.is_rule_area():
            continue
        st = z.rule_area_settings
        if st is None or not st.keepout_footprints:
            continue
        layers = set(z.layers)
        f = BoardLayer.BL_F_Cu in layers
        b = BoardLayer.BL_B_Cu in layers
        zside = "both" if (f and b) or not (f or b) else ("F" if f else "B")
        loops = [_polyline_points(z.outline.outline)]
        obstacles.append(Obstacle(name="keepout", side=zside, bbox=_bbox(loops), loops=loops))

    meta = {
        "board": board.name,
        "fixed_parts": sorted(o.name for o in obstacles if o.name != "keepout"),
        "keepouts": sum(1 for o in obstacles if o.name == "keepout"),
        "movable_parts": len(parts),
        "movable_parts_outside_outline": len(skipped_outside),
    }
    return outline, obstacles, parts, meta

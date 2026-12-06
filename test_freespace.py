"""Tests for freespace.py and the outline chaining in board_extract.py (no KiCad needed).

Run:  python -m pytest -q test_freespace.py
"""

import numpy as np
import pytest

from freespace import (Grid, Obstacle, Part, analyze, dilate, largest_rectangle,
                       label_regions, public)


def rect_loop(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def test_largest_rectangle_simple():
    free = np.ones((4, 6), dtype=bool)
    free[1, 2] = False
    r, c, h, w = largest_rectangle(free)
    assert h * w == 12          # 2 rows x 6 cols (rows 2-3) or 4 x 3 (cols 3-5)
    assert free[r:r + h, c:c + w].all()


def test_largest_rectangle_min_size():
    free = np.zeros((10, 10), dtype=bool)
    free[0, :] = True            # 1 x 10 sliver
    free[4:7, 4:7] = True        # 3 x 3 block
    assert largest_rectangle(free) == (0, 0, 1, 10)
    assert largest_rectangle(free, 2, 2) == (4, 4, 3, 3)


def test_largest_rectangle_none():
    assert largest_rectangle(np.zeros((3, 3), dtype=bool)) is None


def test_dilate_and_labels():
    m = np.zeros((7, 7), dtype=bool)
    m[3, 3] = True
    assert dilate(m, 1).sum() == 9
    free = np.zeros((5, 5), dtype=bool)
    free[0, 0] = free[4, 4] = True
    _, n = label_regions(free)
    assert n == 2


def test_cutout_is_not_free():
    g = Grid(0, 0, 10, 10, 1.0)
    board = g.fill_loops([rect_loop(0, 0, 10, 10), rect_loop(4, 4, 6, 6)])
    assert board.sum() == 100 - 4


def test_analyze_board_with_fixed_parts():
    # 100 x 60 board, a fixed 20x60 connector strip on the left, a fixed THT part on the right
    outline = [rect_loop(0, 0, 100, 60)]
    obstacles = [
        Obstacle("J1", "both", (0, 0, 20, 60)),
        Obstacle("U9", "F", (80, 0, 100, 20)),
        Obstacle("Q1", "B", (40, 20, 60, 40)),     # bottom side, must not block F
    ]
    parts = [Part("U1", "mcu", "F", 10, 10), Part("C1", "mcu", "F", 1, 0.5),
             Part("R5", "power", "F", 2, 1)]
    rep = analyze(outline, obstacles, parts, side="F", res=0.5, clearance_mm=0,
                  edge_clearance_mm=0, min_side_mm=5)
    assert rep["board_area_mm2"] == pytest.approx(6000)
    assert rep["free_area_mm2"] == pytest.approx(6000 - 1200 - 400)
    top = rep["free_rects"][0]
    assert top["area_mm2"] == pytest.approx(60 * 60)   # x 20..80, full height
    assert (top["x"], top["y"], top["w"], top["h"]) == (20, 0, 60, 60)
    assert rep["free_rects"][1]["area_mm2"] == pytest.approx(20 * 40)  # right of it, below U9
    total = sum(r["area_mm2"] for r in rep["free_rects"])
    assert total == pytest.approx(rep["free_area_mm2"])  # no slivers here
    names = [c["name"] for c in rep["clusters"]]
    assert names == ["mcu", "power"]
    assert all(m["rect_rank"] is not None for m in rep["matches"])
    # bottom side: Q1 + J1 block, U9 does not
    rep_b = analyze(outline, obstacles, parts, side="B", res=0.5, clearance_mm=0,
                    edge_clearance_mm=0)
    assert rep_b["free_area_mm2"] == pytest.approx(6000 - 1200 - 400)


def test_clearances_and_slivers():
    outline = [rect_loop(0, 0, 50, 50)]
    obstacles = [Obstacle("H1", "both", (22, 0, 28, 50))]  # wall in the middle
    rep = analyze(outline, obstacles, [], res=0.5, clearance_mm=1, edge_clearance_mm=1,
                  min_side_mm=5)
    rects = rep["free_rects"]
    assert len(rects) == 2
    # each side: x from 1 to 21 (edge clearance 1, part clearance 1) -> 20 wide, 48 tall
    for r in rects:
        assert r["w"] == pytest.approx(20) and r["h"] == pytest.approx(48)
    assert len(rep["regions"]) == 2
    assert "_grid" not in public(rep)


def test_cluster_too_big_gets_no_rect():
    outline = [rect_loop(0, 0, 30, 30)]
    parts = [Part("U1", "big", "F", 40, 5)]   # longer than any free rectangle
    rep = analyze(outline, [], parts, edge_clearance_mm=0, clearance_mm=0)
    assert rep["matches"][0]["rect_rank"] is None


def test_outline_chaining_with_kipy_shapes():
    kipy = pytest.importorskip("kipy")
    from kipy.board_types import BoardSegment, BoardArc
    from kipy.geometry import Vector2
    from board_extract import shapes_to_loops

    def seg(a, b):
        s = BoardSegment()
        s.start = Vector2.from_xy_mm(*a)
        s.end = Vector2.from_xy_mm(*b)
        return s

    # square 0..10 with the right edge replaced by an outward arc, pieces shuffled/reversed
    arc = BoardArc()
    arc.start = Vector2.from_xy_mm(10, 0)
    arc.mid = Vector2.from_xy_mm(12, 5)
    arc.end = Vector2.from_xy_mm(10, 10)
    shapes = [seg((0, 10), (10, 10)), arc, seg((0, 0), (0, 10)), seg((10, 0), (0, 0))]
    loops = shapes_to_loops(shapes)
    assert len(loops) == 1
    xs = [p[0] for p in loops[0]]
    assert max(xs) == pytest.approx(12, abs=0.05)
    g = Grid(0, 0, 12, 10, 0.25)
    area = g.fill_loops(loops).sum() * 0.0625
    assert 100 < area < 115

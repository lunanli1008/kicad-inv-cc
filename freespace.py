"""
freespace — find and rank free placement area on a PCB.

Pure geometry, no KiCad dependency (numpy only), so it can be tested on its
own. All units are millimetres.

Pipeline
  1. rasterize the board outline into a grid (cutouts handled by even-odd fill)
  2. mark blocked cells: fixed footprints, keepout rule areas, edge clearance
  3. split the free cells into disjoint rectangles, largest first
  4. rank the rectangles and match them against component clusters

Grid resolution trades accuracy for speed: 0.5 mm is a good default for
controller-sized boards (~150 x 100 mm -> 60k cells).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, asdict
import math

import numpy as np

Point = tuple[float, float]
Loop = list[Point]  # closed polygon, last point need not repeat the first


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass
class Obstacle:
    """Something that blocks placement.

    side: "F", "B" or "both" (through-hole parts and holes block both sides).
    loops: closed polygons (even-odd). If empty, bbox is used.
    """
    name: str
    side: str
    bbox: tuple[float, float, float, float]  # xmin, ymin, xmax, ymax
    loops: list[Loop] = field(default_factory=list)


@dataclass
class Part:
    """A movable component that still needs a place."""
    ref: str
    cluster: str
    side: str
    w: float  # courtyard bbox width (mm)
    h: float  # courtyard bbox height (mm)

    @property
    def area(self) -> float:
        return self.w * self.h


@dataclass
class FreeRect:
    rank: int
    x: float  # left (mm)
    y: float  # top (mm), KiCad y grows downward
    w: float
    h: float
    region: int  # id of the connected free region it lies in

    @property
    def area(self) -> float:
        return self.w * self.h

    @property
    def aspect(self) -> float:
        return max(self.w, self.h) / max(min(self.w, self.h), 1e-9)


@dataclass
class Cluster:
    name: str
    parts: list[str]
    part_area: float      # sum of courtyard areas (mm^2)
    needed_area: float    # part_area * fill_factor
    max_w: float          # largest part dimension (long side)
    max_h: float          # largest part dimension (short side)


# --------------------------------------------------------------------------- #
# Rasterization
# --------------------------------------------------------------------------- #

class Grid:
    """Cell-centre grid covering a bounding box."""

    def __init__(self, xmin: float, ymin: float, xmax: float, ymax: float, res: float):
        self.res = res
        self.x0 = xmin
        self.y0 = ymin
        self.nx = max(1, int(math.ceil((xmax - xmin) / res)))
        self.ny = max(1, int(math.ceil((ymax - ymin) / res)))
        self.xc = self.x0 + (np.arange(self.nx) + 0.5) * res  # cell centres
        self.yc = self.y0 + (np.arange(self.ny) + 0.5) * res

    def cols(self, x_lo: float, x_hi: float) -> slice:
        a = int(math.floor((x_lo - self.x0) / self.res))
        b = int(math.ceil((x_hi - self.x0) / self.res))
        return slice(max(a, 0), min(b, self.nx))

    def rows(self, y_lo: float, y_hi: float) -> slice:
        a = int(math.floor((y_lo - self.y0) / self.res))
        b = int(math.ceil((y_hi - self.y0) / self.res))
        return slice(max(a, 0), min(b, self.ny))

    def fill_loops(self, loops: list[Loop], mask: np.ndarray | None = None,
                   bbox: tuple[float, float, float, float] | None = None) -> np.ndarray:
        """Even-odd point-in-polygon for all cell centres (optionally only inside bbox).

        Returns a bool array of shape (ny, nx). If mask is given, True cells are OR-ed into it.
        """
        out = mask if mask is not None else np.zeros((self.ny, self.nx), dtype=bool)
        if not loops:
            return out
        if bbox is None:
            xs = [p[0] for l in loops for p in l]
            ys = [p[1] for l in loops for p in l]
            bbox = (min(xs), min(ys), max(xs), max(ys))
        rs, cs = self.rows(bbox[1], bbox[3]), self.cols(bbox[0], bbox[2])
        if rs.start >= rs.stop or cs.start >= cs.stop:
            return out
        X, Y = np.meshgrid(self.xc[cs], self.yc[rs])
        inside = np.zeros(X.shape, dtype=bool)
        for loop in loops:
            if len(loop) < 3:
                continue
            pts = np.asarray(loop, dtype=float)
            x1, y1 = pts[:, 0], pts[:, 1]
            x2, y2 = np.roll(x1, -1), np.roll(y1, -1)
            for ax, ay, bx, by in zip(x1, y1, x2, y2):
                if ay == by:
                    continue
                cond = (ay > Y) != (by > Y)
                xint = ax + (Y - ay) * (bx - ax) / (by - ay)
                inside ^= cond & (X < xint)
        out[rs, cs] |= inside
        return out

    def fill_bbox(self, mask: np.ndarray, bbox: tuple[float, float, float, float]) -> None:
        """Mark every cell whose centre lies inside bbox."""
        xmin, ymin, xmax, ymax = bbox
        cs = np.nonzero((self.xc >= xmin) & (self.xc <= xmax))[0]
        rs = np.nonzero((self.yc >= ymin) & (self.yc <= ymax))[0]
        if len(cs) and len(rs):
            mask[rs[0]:rs[-1] + 1, cs[0]:cs[-1] + 1] = True


def dilate(mask: np.ndarray, cells: int) -> np.ndarray:
    """Grow True regions by `cells` in every direction (square kernel)."""
    if cells <= 0:
        return mask.copy()
    out = mask.copy()
    # separable: rows then columns
    tmp = out.copy()
    for d in range(1, cells + 1):
        tmp[d:, :] |= out[:-d, :]
        tmp[:-d, :] |= out[d:, :]
    out = tmp.copy()
    for d in range(1, cells + 1):
        out[:, d:] |= tmp[:, :-d]
        out[:, :-d] |= tmp[:, d:]
    return out


# --------------------------------------------------------------------------- #
# Free space -> rectangles
# --------------------------------------------------------------------------- #

def largest_rectangle(free: np.ndarray, min_w: int = 1, min_h: int = 1):
    """Largest all-True axis-aligned rectangle (histogram/stack method, O(rows*cols)).

    Only rectangles at least min_w cells wide and min_h cells tall count.
    Returns (row, col, height, width) in cells, or None.
    """
    ny, nx = free.shape
    heights = np.zeros(nx + 1, dtype=np.int64)  # sentinel column of height 0
    best = None
    best_area = 0
    for r in range(ny):
        row = free[r]
        heights[:nx] = np.where(row, heights[:nx] + 1, 0)
        if heights[:nx].max(initial=0) < min_h:
            continue
        stack: list[int] = []
        h = heights
        for c in range(nx + 1):
            while stack and h[stack[-1]] >= h[c]:
                top = stack.pop()
                height = int(h[top])
                left = stack[-1] + 1 if stack else 0
                width = c - left
                # every height <= h[top] over [left, c) is also feasible,
                # but the maximal one for this column span is h[top]
                if width >= min_w and height >= min_h:
                    area = width * height
                    if area > best_area:
                        best_area = area
                        best = (r - height + 1, left, height, width)
            stack.append(c)
    return best


def label_regions(free: np.ndarray) -> tuple[np.ndarray, int]:
    """4-connected component labelling of True cells (labels start at 1)."""
    ny, nx = free.shape
    labels = np.zeros((ny, nx), dtype=np.int32)
    n = 0
    for r0, c0 in zip(*np.nonzero(free)):
        if labels[r0, c0]:
            continue
        n += 1
        labels[r0, c0] = n
        q = deque([(r0, c0)])
        while q:
            r, c = q.popleft()
            for rr, cc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
                if 0 <= rr < ny and 0 <= cc < nx and free[rr, cc] and not labels[rr, cc]:
                    labels[rr, cc] = n
                    q.append((rr, cc))
    return labels, n


def segment_free_space(free: np.ndarray, grid: Grid, min_side_mm: float,
                       max_rects: int = 30) -> tuple[list[FreeRect], np.ndarray, int]:
    """Greedily cut the free area into disjoint rectangles, largest first.

    Rectangles narrower than min_side_mm in either direction are discarded
    (slivers along edges and between fixed parts).
    """
    labels, n_regions = label_regions(free)
    remaining = free.copy()
    min_cells = max(1, int(math.ceil(min_side_mm / grid.res)))
    rects: list[FreeRect] = []
    while len(rects) < max_rects:
        found = largest_rectangle(remaining, min_cells, min_cells)
        if found is None:
            break
        r, c, h, w = found
        remaining[r:r + h, c:c + w] = False
        rects.append(FreeRect(
            rank=len(rects) + 1,
            x=round(grid.x0 + c * grid.res, 3),
            y=round(grid.y0 + r * grid.res, 3),
            w=round(w * grid.res, 3),
            h=round(h * grid.res, 3),
            region=int(labels[r, c]),
        ))
    return rects, labels, n_regions


# --------------------------------------------------------------------------- #
# Clusters
# --------------------------------------------------------------------------- #

def build_clusters(parts: list[Part], fill_factor: float) -> list[Cluster]:
    groups: dict[str, list[Part]] = {}
    for p in parts:
        groups.setdefault(p.cluster, []).append(p)
    clusters = []
    for name, ps in groups.items():
        area = sum(p.area for p in ps)
        long_side = max(max(p.w, p.h) for p in ps)
        short_side = max(min(p.w, p.h) for p in ps)
        clusters.append(Cluster(
            name=name,
            parts=sorted(p.ref for p in ps),
            part_area=round(area, 2),
            needed_area=round(area * fill_factor, 2),
            max_w=round(long_side, 2),
            max_h=round(short_side, 2),
        ))
    clusters.sort(key=lambda c: c.needed_area, reverse=True)
    return clusters


def rect_fits(rect: FreeRect, cl: Cluster) -> bool:
    if rect.area < cl.needed_area:
        return False
    long_r, short_r = max(rect.w, rect.h), min(rect.w, rect.h)
    return long_r >= cl.max_w and short_r >= cl.max_h


def match_clusters(clusters: list[Cluster], rects: list[FreeRect]) -> list[dict]:
    """Greedy: biggest cluster first, gets the smallest free rectangle that fits."""
    used: set[int] = set()
    result = []
    for cl in clusters:
        candidates = [r for r in rects if r.rank not in used and rect_fits(r, cl)]
        best = min(candidates, key=lambda r: r.area) if candidates else None
        if best:
            used.add(best.rank)
        result.append({
            "cluster": cl.name,
            "needed_area_mm2": cl.needed_area,
            "rect_rank": best.rank if best else None,
            "rect_fill": round(cl.needed_area / best.area, 2) if best else None,
        })
    return result


# --------------------------------------------------------------------------- #
# Top level
# --------------------------------------------------------------------------- #

def analyze(outline: list[Loop], obstacles: list[Obstacle], parts: list[Part], *,
            side: str = "F", res: float = 0.5, clearance_mm: float = 0.5,
            edge_clearance_mm: float = 1.0, min_side_mm: float = 5.0,
            fill_factor: float = 1.6, max_rects: int = 30) -> dict:
    """Run the full pipeline and return a JSON-serialisable report."""
    if not outline:
        raise ValueError("No board outline (Edge.Cuts) found.")
    xs = [p[0] for l in outline for p in l]
    ys = [p[1] for l in outline for p in l]
    # margin so the outside exists for edge clearance; whole cells keep the grid aligned
    pad = math.ceil(edge_clearance_mm / res + 2) * res
    grid = Grid(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad, res)

    board = grid.fill_loops(outline)
    board_area = float(board.sum()) * res * res

    blocked = np.zeros_like(board)
    used_obstacles = 0
    for ob in obstacles:
        if ob.side not in (side, "both"):
            continue
        used_obstacles += 1
        if ob.loops:
            grid.fill_loops(ob.loops, blocked, ob.bbox)
        # always include the bbox for tiny parts that fall between cell centres
        cx, cy = (ob.bbox[0] + ob.bbox[2]) / 2, (ob.bbox[1] + ob.bbox[3]) / 2
        if not ob.loops or (ob.bbox[2] - ob.bbox[0]) < res or (ob.bbox[3] - ob.bbox[1]) < res:
            grid.fill_bbox(blocked, ob.bbox)
            grid.fill_bbox(blocked, (cx, cy, cx, cy))
    blocked = dilate(blocked, int(round(clearance_mm / res)))

    outside = ~board
    near_edge = dilate(outside, int(round(edge_clearance_mm / res)))

    free = board & ~blocked & ~near_edge
    free_area = float(free.sum()) * res * res

    rects, labels, n_regions = segment_free_space(free, grid, min_side_mm, max_rects)
    region_area = {i: float((labels == i).sum()) * res * res for i in range(1, n_regions + 1)}

    side_parts = [p for p in parts if p.side == side]
    clusters = build_clusters(side_parts, fill_factor)
    matches = match_clusters(clusters, rects)

    in_rects = sum(r.area for r in rects)
    return {
        "side": side,
        "settings": {"grid_mm": res, "clearance_mm": clearance_mm,
                     "edge_clearance_mm": edge_clearance_mm, "min_side_mm": min_side_mm,
                     "fill_factor": fill_factor},
        "board_area_mm2": round(board_area, 1),
        "free_area_mm2": round(free_area, 1),
        "free_area_in_rects_mm2": round(in_rects, 1),
        "discarded_slivers_mm2": round(free_area - in_rects, 1),
        "fixed_obstacles_on_side": used_obstacles,
        "regions": [{"region": i, "area_mm2": round(a, 1)}
                    for i, a in sorted(region_area.items(), key=lambda kv: -kv[1])],
        "free_rects": [dict(asdict(r), area_mm2=round(r.area, 1),
                            aspect=round(r.aspect, 2)) for r in rects],
        "clusters": [asdict(c) for c in clusters],
        "cluster_total_needed_mm2": round(sum(c.needed_area for c in clusters), 1),
        "matches": matches,
        "_grid": grid, "_free": free, "_board": board, "_blocked": blocked,
    }


def public(report: dict) -> dict:
    """Strip the internal arrays from a report."""
    return {k: v for k, v in report.items() if not k.startswith("_")}


def render_png(report: dict, path: str, obstacles: list[Obstacle] | None = None) -> str:
    """Draw board / blocked / free cells with the ranked rectangles (needs matplotlib)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    g: Grid = report["_grid"]
    img = np.full((g.ny, g.nx, 3), 1.0)                 # outside: white
    img[report["_board"]] = (0.85, 0.85, 0.85)          # board, unusable: light grey
    img[report["_board"] & report["_blocked"]] = (0.55, 0.55, 0.6)  # fixed parts
    img[report["_free"]] = (0.80, 0.93, 0.80)           # free: light green
    ext = (g.x0, g.x0 + g.nx * g.res, g.y0 + g.ny * g.res, g.y0)
    fig, ax = plt.subplots(figsize=(10, 10 * g.ny / max(g.nx, 1) + 0.5))
    ax.imshow(img, extent=ext, interpolation="nearest")
    for r in report["free_rects"]:
        ax.add_patch(Rectangle((r["x"], r["y"]), r["w"], r["h"], fill=False,
                               edgecolor="tab:green", linewidth=1.5))
        ax.text(r["x"] + r["w"] / 2, r["y"] + r["h"] / 2,
                f'#{r["rank"]}\n{r["w"]:.0f}x{r["h"]:.0f}', ha="center", va="center",
                fontsize=8, color="darkgreen")
    if obstacles:
        for ob in obstacles:
            if ob.side in (report["side"], "both"):
                ax.text((ob.bbox[0] + ob.bbox[2]) / 2, (ob.bbox[1] + ob.bbox[3]) / 2,
                        ob.name, ha="center", va="center", fontsize=6, color="black")
    ax.set_xlabel("x (mm)")
    ax.set_ylabel("y (mm)")
    ax.set_title(f'Free area, side {report["side"]}: {report["free_area_mm2"]:.0f} mm² '
                 f'of {report["board_area_mm2"]:.0f} mm²')
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path

"""
Free-area analysis from the terminal, on the board open in KiCad.

  python freespace_cli.py                      # front side, summary table
  python freespace_cli.py --side B --png b.png # bottom side + picture
  python freespace_cli.py --fixed J1 J2 H1 --block all --json report.json

KiCad must be running with the API enabled and the board open in the PCB editor.
"""

import argparse
import json

import board_extract
import freespace


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side", default="F", choices=["F", "B"])
    ap.add_argument("--grid", type=float, default=0.5, help="grid resolution in mm (default 0.5)")
    ap.add_argument("--clearance", type=float, default=0.5, help="gap kept around fixed parts, mm")
    ap.add_argument("--edge", type=float, default=1.0, help="gap kept to the board edge, mm")
    ap.add_argument("--min-side", type=float, default=5.0, help="discard free strips narrower than this, mm")
    ap.add_argument("--fill", type=float, default=1.6, help="area factor per cluster for routing/spacing")
    ap.add_argument("--block", default="locked", choices=["locked", "all"],
                    help="locked: only fixed parts block; all: every placed part blocks")
    ap.add_argument("--group-by", default="sheet", choices=["sheet", "prefix"])
    ap.add_argument("--fixed", nargs="*", default=[], help="extra references to treat as fixed")
    ap.add_argument("--groups", help='JSON file with {"ref": "cluster"} overrides')
    ap.add_argument("--png", help="write a picture of the free area to this file")
    ap.add_argument("--json", help="write the full report to this file")
    a = ap.parse_args()

    groups = json.load(open(a.groups)) if a.groups else None
    outline, obstacles, parts, meta = board_extract.extract(
        fixed_refs=a.fixed, group_by=a.group_by, groups=groups, block=a.block)
    rep = freespace.analyze(outline, obstacles, parts, side=a.side, res=a.grid,
                            clearance_mm=a.clearance, edge_clearance_mm=a.edge,
                            min_side_mm=a.min_side, fill_factor=a.fill)

    print(f"Board {meta['board']}  side {a.side}")
    print(f"  fixed parts: {', '.join(meta['fixed_parts']) or '(none - lock parts in KiCad or use --fixed)'}")
    print(f"  keepouts: {meta['keepouts']}   movable parts: {meta['movable_parts']}"
          f" ({meta['movable_parts_outside_outline']} outside the outline)")
    print(f"  board {rep['board_area_mm2']:.0f} mm²  free {rep['free_area_mm2']:.0f} mm²"
          f"  in rectangles {rep['free_area_in_rects_mm2']:.0f} mm²"
          f"  slivers {rep['discarded_slivers_mm2']:.0f} mm²")
    print("\nFree rectangles (x, y = top-left):")
    print("  #   x       y       w      h      area    region")
    for r in rep["free_rects"]:
        print(f"  {r['rank']:<3} {r['x']:<7.1f} {r['y']:<7.1f} {r['w']:<6.1f} {r['h']:<6.1f}"
              f" {r['area_mm2']:<7.0f} {r['region']}")
    print(f"\nClusters (needed = courtyard area x {a.fill}):")
    match = {m["cluster"]: m for m in rep["matches"]}
    for c in rep["clusters"]:
        m = match[c["name"]]
        fit = f"-> rect #{m['rect_rank']} ({m['rect_fill']:.0%} full)" if m["rect_rank"] else "-> no single rectangle fits"
        print(f"  {c['name']:<24} {len(c['parts']):>3} parts  needed {c['needed_area']:>7.0f} mm²  {fit}")
    print(f"  total needed {rep['cluster_total_needed_mm2']:.0f} mm² vs free {rep['free_area_mm2']:.0f} mm²")

    if a.png:
        freespace.render_png(rep, a.png, obstacles)
        print(f"\nPicture: {a.png}")
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"board": meta, **freespace.public(rep)}, f, indent=1)
        print(f"Report: {a.json}")


if __name__ == "__main__":
    main()

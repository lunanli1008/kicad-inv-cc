"""
kicad-mythos — an MCP server that lets Claude drive KiCad.

Exposes 4 tools over MCP (stdio):
  1. get_board_info   - board name + summary stats
  2. list_components  - every footprint: ref, value, footprint, position (mm)
  3. move_component   - move a component to (x, y) in mm, live, with undo
  4. run_drc          - run the design rule check, report violation count

Requires a running KiCad with the API server enabled and a board open
in the PCB editor.
"""

from fastmcp import FastMCP
from kipy import KiCad
from kipy.geometry import Vector2

mcp = FastMCP("kicad-mythos")

NM_PER_MM = 1_000_000  # KiCad stores coordinates in nanometers


def _board():
    """Connect to the running KiCad and return the open board."""
    return KiCad().get_board()


@mcp.tool
def get_board_info() -> str:
    """Return the open board's name and a summary of its contents."""
    board = _board()
    footprints = board.get_footprints()
    return (
        f"Board: {board.name}\n"
        f"Components: {len(footprints)}\n"
        f"Nets: {len(board.get_nets())}\n"
        f"Tracks: {len(board.get_tracks())}"
    )


@mcp.tool
def list_components() -> str:
    """List every component on the board: reference, value, footprint, and position in mm."""
    board = _board()
    lines = []
    for fp in board.get_footprints():
        ref = fp.reference_field.text.value
        val = fp.value_field.text.value
        pos = fp.position
        x_mm = pos.x / NM_PER_MM
        y_mm = pos.y / NM_PER_MM
        lines.append(f"{ref}: {val}  @ ({x_mm:.2f}, {y_mm:.2f}) mm")
    if not lines:
        return "No components found on the board."
    return "\n".join(lines)


@mcp.tool
def move_component(reference: str, x_mm: float, y_mm: float) -> str:
    """Move a component (by its reference, e.g. 'R1') to position (x_mm, y_mm) in millimeters.

    The change appears live in KiCad and is a single undo step.
    """
    board = _board()
    target = None
    for fp in board.get_footprints():
        if fp.reference_field.text.value == reference:
            target = fp
            break
    if target is None:
        return f"No component named '{reference}' found on the board."

    commit = board.begin_commit()
    target.position = Vector2.from_xy(int(x_mm * NM_PER_MM), int(y_mm * NM_PER_MM))
    board.update_items([target])
    board.push_commit(commit, f"Move {reference} to ({x_mm}, {y_mm}) mm")
    return f"Moved {reference} to ({x_mm}, {y_mm}) mm."


@mcp.tool
def run_drc(board_path: str) -> str:
    """Run a design rule check via kicad-cli and report the violation count.

    board_path: full path to the .kicad_pcb file, e.g.
    C:\\Users\\12968\\Documents\\KiCad\\...\\video.kicad_pcb
    """
    import subprocess, json, os
    out_path = os.path.join(os.path.dirname(board_path), "drc.json")
    subprocess.run(
        ["kicad-cli", "pcb", "drc", board_path, "-o", out_path, "--format", "json"],
        capture_output=True, text=True,
    )
    with open(out_path) as f:
        report = json.load(f)
    violations = report.get("violations", [])
    return f"DRC completed: {len(violations)} violation(s) found."

if __name__ == "__main__":
    mcp.run()  # stdio transport — what Claude Desktop expects
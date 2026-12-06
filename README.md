# kicad-inv-cc

KiCad tooling for TUfast inverter boards: an MCP server that lets Claude read and drive the live KiCad board, plus layout analysis tools. Based on the kicad-mythos prototype (without the Devin integration).

Talk to Claude ("list the components", "move R1 to 50,50") and watch your KiCad board update live.

## How it works

Claude Desktop  →  MCP (stdio)  →  server.py  →  kipy  →  KiCad IPC socket  →  live board

The server talks to KiCad over a **local socket**. Everything runs on your own machine — each person sets up their own copy. There is no shared/remote board; the repo just shares the code.

## Tools

| Tool | What it does |
|------|--------------|
| `get_board_info` | Board name + component/net/track counts |
| `list_components` | Every footprint: ref, value, position (mm) |
| `move_component` | Move a component to (x, y) mm — live, single undo |
| `run_drc` | Design rule check (needs `kicad-cli` on PATH — see Notes) |
| `plan_free_space` | Free placement area: ranked free rectangles + cluster fit (see below) |

## Free-area analysis

Finds where there is room on the board and whether each group of parts fits.

1. **Fixed** = locked footprints (lock them in KiCad, or pass `--fixed J1 J2 ...`) and keepout rule areas (with "footprints" disallowed). Through-hole parts block both sides.
2. **Free** = board outline (Edge.Cuts, cutouts respected) minus fixed parts + `--clearance`, minus `--edge` clearance to the board edge.
3. The free area is cut into disjoint rectangles, largest first. Strips narrower than `--min-side` are discarded as slivers.
4. **Clusters** = movable parts grouped by schematic sheet (`--group-by prefix` or a `--groups` JSON file as alternatives). Needed area = courtyard area x `--fill` (default 1.6, room for routing). Each cluster is matched to the smallest free rectangle that fits its area and its largest part.

```powershell
python freespace_cli.py                       # front side, table in the terminal
python freespace_cli.py --side B --png b.png  # bottom side + picture
python freespace_cli.py --block all           # space left with every placed part counted
```

`--block locked` (default) answers "where can the movable parts go?"; `--block all` answers "what is still empty right now?".
Limitations: courtyards are rasterized on a grid (`--grid`, default 0.5 mm); free rectangles are axis-aligned; the cluster fit checks area and the largest part, not an actual packing.
Tests: `python -m pytest -q test_freespace.py` (no KiCad needed).

## Setup (~20 min)

1. **Install KiCad 9 or later** — https://www.kicad.org/download/

2. **Enable the API server** inside KiCad:
   `Preferences → Plugins → KiCad API Server` → turn on → **restart KiCad**.

3. **Install Python 3.10+** — https://www.python.org/downloads/
   (tick "Add Python to PATH" during install). Verify: `python --version`

4. **Clone this repo and install dependencies:**
   ```
   git clone https://github.com/lunanli1008/kicad-mythos.git
   cd kicad-mythos
   pip install -r requirements.txt
   ```

5. **Open a board in KiCad's PCB editor.**
   `File → Open Demo Project` → e.g. `video` → double-click `video.kicad_pcb`.
   Leave KiCad running with the board open.

6. **Sanity-check the connection:**
   ```
   python sanity.py
   ```
   Should print `Connected! Board: video.kicad_pcb`. If not, see Troubleshooting.

7. **Register the server in Claude Desktop.**
   Open the config file:
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

   Add the `kicad-mythos` block inside `mcpServers` (use **your** full Python path
   and the full path to `server.py` on your machine):
   ```json
   {
     "mcpServers": {
       "kicad-mythos": {
         "command": "C:\\path\\to\\python.exe",
         "args": ["C:\\path\\to\\kicad-mythos\\server.py"]
       }
     }
   }
   ```
   Find your Python path with `where python` (Windows) or `which python` (macOS/Linux).

8. **Fully quit and reopen Claude Desktop** (tray/menu → Quit, not just the window).
   Start a new chat, confirm `kicad-mythos` is enabled in the connectors (+) menu.

## Demo

With KiCad open on a board, type in Claude Desktop:

- `list the components on my board`
- `move R1 to 50, 50`  ← watch KiCad update live

## Troubleshooting

- **`no handler for GetOpenDocuments`** → the PCB *editor* isn't open. Open the
  `.kicad_pcb` itself, not just the project manager.
- **Connection timeout** → API server not enabled, or KiCad needs a restart after enabling it.
- **`kicad-mythos` not in connectors** → check the config JSON paths, then fully restart Claude Desktop. Logs: `%APPDATA%\Claude\logs\mcp-server-kicad-mythos.log`.

## Notes

- `run_drc` shells out to `kicad-cli`, which ships with KiCad but may not be on PATH.
  Find it under your KiCad install (`Help → About` shows the path), e.g.
  `...\KiCad\<version>\bin\kicad-cli.exe`, and either add it to PATH or hardcode
  the full path in `server.py`.
- Schematic-level edits are not supported — the IPC API currently exposes the PCB editor only.

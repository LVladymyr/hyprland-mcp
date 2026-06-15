# hyprland-mcp

MCP server for Hyprland desktop automation. Gives AI assistants the ability to see the screen, control mouse and keyboard, manage windows, and find and click UI elements — all through Hyprland's native Wayland tools and the AT-SPI2 accessibility bus. No X11 required.

Built for [Claude Code](https://docs.anthropic.com/en/docs/claude-code), but works with any MCP client.

> **Hard fork** of [alderban107/hyprland-mcp](https://github.com/alderban107/hyprland-mcp) (forked at `2ed3b21`). History was restarted for this fork; the original project remains the upstream reference. Relicensed to **GPL-2.0** (the original MIT terms are retained for the upstream portions — see [Licensing](#licensing)).

## What it does

- **Screenshots** — Capture the full desktop, a specific monitor, window, or region. Images are automatically resized and JPEG-compressed to fit within MCP output limits. Every screenshot includes a coordinate mapping so the AI can translate image positions to absolute screen coordinates.
- **Find & click elements** — `click_element("Send")` finds a text or UI element and clicks it in one call. It tries the AT-SPI2 accessibility tree first (pixel-exact, no vision needed), then an optional local CV backend, then falls back to the calling model's own vision. `find_on_screen` returns coordinates without clicking.
- **Accessibility tree** — `get_window_structure` dumps the active window's UI element tree (roles, names, states, screen bounds) via AT-SPI2.
- **Mouse** — Move, click, scroll, and drag. Positioning uses Hyprland's native `movecursor` (pixel-accurate, no mouse acceleration).
- **Keyboard** — Type text or send key combinations. Shortcuts can target specific windows without focusing them.
- **Window management** — List, focus, close, move, resize, fullscreen, and float windows.
- **Workspaces & monitors** — List workspaces, switch between them, query monitor layout and cursor position.

For the full design, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). For the requirements it satisfies, see [`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md).

## Requirements

- [Hyprland](https://hyprland.org/) **0.55+** (Wayland compositor). Window/input control is issued through Hyprland's 0.55 Lua dispatcher API (`hl.dsp.*`); the pre-0.55 string dispatch syntax is not supported.
- Python 3.10+
- System tools: `grim`, `wtype`, `ydotool` (+ `ydotoold`)
- For the accessibility features: `at-spi2-core` running (on NixOS: `services.gnome.at-spi2-core.enable = true;`)

The install script checks for the system tools and offers to install any that are missing.

Optional, only if you want a local computer-vision backend instead of the model's own vision:

- `tesseract` (text-only OCR), or `torch`-based backends (OmniParser, GroundingDINO) — installed via the Python extras below.

## Installation

```bash
curl -sSL https://raw.githubusercontent.com/alderban107/hyprland-mcp/main/install.sh | bash
```

The install script handles everything automatically:
1. Detects your package manager (pacman, apt, dnf, zypper, xbps, emerge, nix)
2. Installs any missing system dependencies
3. Installs hyprland-mcp via pipx
4. Registers the MCP server with Claude Code

Restart Claude Code after installing. Verify with `claude mcp list` — you should see `hyprland: ✓ Connected`.

<details>
<summary>Manual installation</summary>

```bash
pipx install git+https://github.com/alderban107/hyprland-mcp.git
claude mcp add --transport stdio --scope user hyprland -- hyprland-mcp
```

Or from a local clone:

```bash
git clone https://github.com/alderban107/hyprland-mcp.git
cd hyprland-mcp
python3 -m venv .venv
.venv/bin/pip install -e .
claude mcp add --transport stdio --scope user hyprland -- /path/to/hyprland-mcp/.venv/bin/hyprland-mcp
```

</details>

### Optional vision backends

By default, element finding uses the calling model's own vision. To use a local CV backend instead, install the matching extra and set `HYPRLAND_MCP_VISION_BACKEND`:

```bash
pip install -e ".[tesseract]"       # then: HYPRLAND_MCP_VISION_BACKEND=tesseract
pip install -e ".[omniparser]"      # then: HYPRLAND_MCP_VISION_BACKEND=omniparser
pip install -e ".[grounding-dino]"  # then: HYPRLAND_MCP_VISION_BACKEND=grounding_dino
```

Tesseract is text-only. OmniParser and GroundingDINO can detect semantic UI elements (icons, buttons) but require `torch`.

## Tools (25)

### Screen & elements

| Tool | Description |
|------|-------------|
| `screenshot` | Capture desktop, monitor, window, or region. Returns inline JPEG + coordinate mapping for translating image positions to screen coordinates. |
| `find_on_screen` | Find a text/UI element and return screen coordinates of all matches, or (no target) capture + extract everything. Uses AT-SPI2 → CV backend → LLM vision. |
| `click_element` | Find a text/UI element and click it in one call. Prefers the element's own AT-SPI action for plain left-clicks; falls back to the tiered coordinate strategy. |
| `wait_for_element` | Poll the tiered finder until a target appears (or times out) — for sequencing multi-step flows. |
| `get_window_structure` | Dump the active window's AT-SPI2 element tree (stable per-node `index`, roles, names, states, screen bounds, optional actions). |
| `click_element_index` | Click an element by its `index` from a `get_window_structure` snapshot. |

### Mouse

| Tool | Description |
|------|-------------|
| `mouse_move` | Move cursor to absolute coordinates (pixel-accurate via Hyprland's `movecursor`). |
| `mouse_click` | Click at a position or current location (left/right/middle, single/double). |
| `mouse_scroll` | Scroll wheel up/down at a position or current location. |
| `mouse_drag` | Click-drag from one position to another. |

### Keyboard

| Tool | Description |
|------|-------------|
| `type_text` | Type text as keyboard input (via `wtype`), with optional inter-keystroke delay. |
| `key_press` | Press a key combination like `ctrl+c`, `alt+F4`, `super+1` (via Hyprland `sendshortcut`); can target a window without focusing it. |

### Window management

| Tool | Description |
|------|-------------|
| `list_windows` | List all windows with class, title, size, position (filterable by workspace/monitor). |
| `get_active_window` | Get details about the currently focused window. |
| `focus_window` | Focus a window by class or title selector. |
| `close_window` | Close a window gracefully (WM_CLOSE — apps can show save dialogs). |
| `move_window` | Move a window to a pixel position and/or another workspace. |
| `resize_window` | Resize a window to exact pixel dimensions. |
| `toggle_fullscreen` | Toggle fullscreen or maximize mode. |
| `toggle_floating` | Toggle floating mode. |

### Workspace & monitor

| Tool | Description |
|------|-------------|
| `list_monitors` | List connected monitors with resolution, position, refresh rate. |
| `list_workspaces` | List active workspaces with window counts. |
| `switch_workspace` | Switch to a workspace by name or number. |
| `get_cursor_position` | Get current cursor position in absolute layout coordinates. |

### Diagnostics

| Tool | Description |
|------|-------------|
| `doctor` | Health-check the environment — system tools, Hyprland version, dispatch round-trip, ydotool/uinput, AT-SPI usability, vision backend, MCP sampling. Run first when tools "succeed" but nothing happens on screen. |

## How it works

### Element location — three tiers

`click_element` and `find_on_screen` resolve a description to screen coordinates by trying, in order:

1. **AT-SPI2 accessibility tree** — fast, pixel-exact, no vision required. Works for any app that exposes accessibility.
2. **Local CV backend** — only if `HYPRLAND_MCP_VISION_BACKEND` is set (Tesseract / OmniParser / GroundingDINO).
3. **The calling model's own vision** — the default fallback, via MCP sampling. This is why no local ML stack is needed out of the box.

All three return the same shape, so a click works the same regardless of which tier found the element. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#4-element-location-the-three-tier-fallback).

### Screenshot coordinate mapping

Every `screenshot` call returns a coordinate mapping alongside the image:

```
Coordinate mapping: This 941x1030 image covers screen region
starting at absolute (5447, 38), native size 941x1030.
To convert image coordinates to absolute screen coordinates:
  screen_x = image_x * 1.00 + 5447
  screen_y = image_y * 1.00 + 38
```

This prevents using image pixel positions directly as screen coordinates — a common failure mode on multi-monitor setups where monitors sit at different layout offsets, and whenever the image has been downscaled.

### Auto-scoping

Element-finding defaults to capturing just the **active window** (`scope="auto"`) rather than the whole desktop. Smaller capture area = better detection accuracy. Use `scope="full"` for the entire desktop, or pass an explicit `monitor`/`window`/`region`.

### Mouse positioning

Cursor movement uses Hyprland's native `hl.dsp.cursor.move({x, y})` dispatcher — it sets the cursor to exact pixel coordinates. No acceleration, no relative movement, no drift. `ydotool` is used only for click/scroll/drag events (which don't involve positioning), and its daemon `ydotoold` is started and supervised automatically.

> **Hyprland 0.55 note:** 0.55 replaced the legacy string dispatchers (`hyprctl dispatch movecursor X Y`) with a Lua API (`hl.dsp.*`), and `hyprctl` still exits 0 even when a dispatch fails. All dispatch goes through `hyprctl.dispatch()`, which emits the Lua form and inspects the output for `error:` so a failed dispatch raises instead of silently doing nothing.

### Screenshot sizing

Screenshots are scaled to fit MCP output limits (default max width 1024px, JPEG quality 60). A 2560×1440 desktop becomes ~80–100 KB. For fine text or detail, capture a smaller `region` at full resolution, or a specific `window`.

## Project structure

```
hyprland_mcp/
  server.py          # FastMCP instance, all 22 tool definitions, entry point
  hyprctl.py         # Async hyprctl IPC: query (JSON) + dispatch (0.55 hl.dsp.* Lua, error-checked)
  screenshot.py      # grim capture + Pillow resize/compress + coordinate mapping
  input.py           # Mouse (movecursor + ydotool) and keyboard (wtype + sendshortcut)
  ydotoold.py        # ydotoold daemon lifecycle (auto-start, restart, liveness)
  accessibility.py   # AT-SPI2 element tree access over D-Bus
  vision/            # Optional pluggable CV/OCR backends (tesseract, omniparser, grounding_dino)
  errors.py          # Exception hierarchy + tool availability checks
docs/
  REQUIREMENTS.md    # What the server must do (functional + non-functional)
  ARCHITECTURE.md    # How it's built and why
```

## Safety

- `close_window` sends WM_CLOSE — apps can show "save changes?" dialogs. There is no force-kill tool.
- No filesystem access — the server can see the screen and interact with it, but cannot read or write files.
- No app launching or shell execution. All subprocesses run with explicit argument lists (no shell expansion).
- Missing system tools produce clear error messages listing what to install.

## Development & conventions

Rules and hard-won gotchas for working on this server. Deeper detail is in
[`docs/`](docs/) (`REQUIREMENTS.md`, `ARCHITECTURE.md`, `IMPROVEMENTS.md`).

### Hyprland dispatch (0.55 Lua API)
- **Never** use the legacy `hyprctl dispatch <name> <args>` string syntax. Hyprland
  0.55's Lua config removed it — legacy calls evaluate as broken Lua and
  **silently no-op** (`hyprctl` still exits 0).
- All dispatch goes through `hyprctl.dispatch(call)` with a `hl.dsp.*` expression,
  e.g. `hl.dsp.cursor.move({x=1, y=2})`, `hl.dsp.focus({window="class:firefox"})`.
  Escape selectors with `hyprctl.lua_str(...)`.
- `hyprctl.dispatch()` inspects output for `error:` and raises — don't revert it to
  a return-code-only check, or failures go silent again.
- `hyprctl … -j` **queries** are unaffected; only dispatch changed.

### Element finding
- Resolution order is **AT-SPI → CV backend → LLM vision** (ARCHITECTURE §4); keep
  the order and the uniform match shape. Prefer an element's own AT-SPI action over
  a synthesized click for plain left-clicks.
- **AT-SPI may be unusable on a host** (e.g. `NO_AT_BRIDGE=1` or accessibility
  disabled) — then finding depends on the vision/CV tier. Degrade gracefully; don't
  assume AT-SPI works. Run `doctor` to check; to enable it on NixOS see
  [`docs/ATSPI_NIXOS_SETUP.md`](docs/ATSPI_NIXOS_SETUP.md).

### Diagnostics & vision
- When tools "succeed" but nothing happens, run **`doctor`** first.
- Vision backends are optional and lazy — never import `torch`/heavy deps unless a
  backend is selected. OmniParser needs weights at
  `~/.cache/omniparser/weights/best.pt` (or `OMNIPARSER_MODEL_PATH`). Smaller
  screenshots = fewer vision tokens.

### Coordinates, input & safety
- Coordinates exchanged with callers are **absolute layout coordinates**, correct
  across multi-monitor. Positioning is `hl.dsp.cursor.move` (exact); `ydotool` only
  generates click/scroll/drag events.
- Do not regress safety: no filesystem, no app launch, no shell (`exec` with arg
  lists only), graceful close only.

### Testing
- `uv run python tests/dispatch/run_test.py` — dispatch regression guard.
- `HYPRLAND_MCP_VISION_BACKEND=tesseract uv run python tests/ui_benchmark/run_benchmark.py`
  — accuracy/time/token benchmark for UI-element work (see
  [`tests/ui_benchmark/README.md`](tests/ui_benchmark/README.md)).
- `uv run python -m compileall hyprland_mcp` before committing.

### Git
- **No `Co-Authored-By` trailers** in commits.
- On `main`, branch first and merge fast-forward. Commit/push only when asked.

## Licensing

This project is licensed under the **GNU General Public License, version 2**
(see [`LICENSE`](LICENSE)).

It is a hard fork of [alderban107/hyprland-mcp](https://github.com/alderban107/hyprland-mcp),
whose original code was released under the MIT License. MIT is GPL-compatible, so
the upstream portions are incorporated here and the combined work is distributed
under GPL-2.0; the original MIT copyright and permission notice are retained in
[`LICENSE.MIT`](LICENSE.MIT) as required.

- Original work: © 2026 Ellie, MIT (see `LICENSE.MIT`)
- This fork and subsequent modifications: GPL-2.0-only (see `LICENSE`)

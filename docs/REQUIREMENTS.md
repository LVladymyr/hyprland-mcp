# Requirements — hyprland-mcp

Status: **descriptive** — this document records the requirements the current
implementation satisfies, not a forward-looking wishlist. When a tool or module
changes, update the matching requirement here.

The product is an [MCP](https://modelcontextprotocol.io) server that gives an AI
assistant the ability to observe and control a [Hyprland](https://hyprland.org)
desktop (Wayland) through native compositor and Wayland utilities — no X11, no
screen-scraping hacks that depend on a display server protocol Hyprland doesn't
speak.

---

## 1. Scope

### 1.1 In scope
- Reading desktop state: monitors, workspaces, windows, cursor, active window.
- Window management: focus, close, move, resize, fullscreen, float.
- Input synthesis: mouse move/click/scroll/drag, keyboard typing and shortcuts.
- Screen observation: screenshots with coordinate mapping for accurate clicking.
- Element location: finding text/UI elements on screen and resolving them to
  absolute screen coordinates, by three independent strategies.
- Accessibility introspection: dumping the active window's AT-SPI2 element tree.

### 1.2 Out of scope (deliberately not implemented)
- **No filesystem access.** The server cannot read or write user files. Its only
  effects on the system are screen capture and input synthesis.
- **No force-kill.** `close_window` sends a graceful close (WM_CLOSE) only; there
  is no tool to SIGKILL a process.
- **No app launching / shell execution.** Previously present `launch_app` was
  removed (commit `a10cf24`). The server does not spawn arbitrary processes.
- **No clipboard access.** Previously present clipboard tools were removed
  (commit `a10cf24`).
- **No X11 support.** Wayland/Hyprland only.

---

## 2. Functional requirements

Each requirement maps to one or more MCP tools in `hyprland_mcp/server.py`.
There are **22 tools** total.

### FR-1 Monitor & workspace observability
- **FR-1.1** List all connected monitors with name, resolution, refresh rate,
  layout position, and active workspace. → `list_monitors`
- **FR-1.2** List active workspaces with id, name, window count, and monitor.
  → `list_workspaces`
- **FR-1.3** Switch the focused workspace by name or number (incl. `special:`
  scratchpads). → `switch_workspace`
- **FR-1.4** Report the current cursor position in absolute layout coordinates.
  → `get_cursor_position`

### FR-2 Window observability
- **FR-2.1** List open windows with class, title, size, position, and workspace;
  filterable by workspace number and monitor name. → `list_windows`
- **FR-2.2** Report details of the currently focused window (class, title, size,
  position, workspace, monitor, floating/fullscreen state). → `get_active_window`

### FR-3 Window management
- **FR-3.1** Focus a window by class or title selector. → `focus_window`
- **FR-3.2** Close a window gracefully (WM_CLOSE), targeted or active.
  → `close_window`
- **FR-3.3** Move a window to an exact pixel position and/or to another
  workspace. → `move_window`
- **FR-3.4** Resize a window to exact pixel dimensions. → `resize_window`
- **FR-3.5** Toggle fullscreen vs. maximize for the active window.
  → `toggle_fullscreen`
- **FR-3.6** Toggle floating mode for a window. → `toggle_floating`

### FR-4 Mouse input
- **FR-4.1** Move the cursor to absolute layout coordinates with pixel accuracy
  and no pointer acceleration. → `mouse_move`
- **FR-4.2** Click (left/right/middle, single or double) at a given position or
  the current position. → `mouse_click`
- **FR-4.3** Scroll the wheel up/down by N steps at a given or current position.
  → `mouse_scroll`
- **FR-4.4** Drag from one position to another holding a given button.
  → `mouse_drag`

### FR-5 Keyboard input
- **FR-5.1** Type arbitrary text, with optional inter-keystroke delay.
  → `type_text`
- **FR-5.2** Send a key combination (e.g. `ctrl+c`, `alt+F4`, `super+1`,
  `Return`), optionally targeting a specific window without focusing it.
  → `key_press`

### FR-6 Screen capture
- **FR-6.1** Capture the full desktop, a specific monitor, a specific window, or
  an arbitrary region. → `screenshot`
- **FR-6.2** Every capture is returned as an inline image **plus** a coordinate
  mapping string that tells the caller how to convert image-pixel positions into
  absolute screen coordinates. This is mandatory because image scaling and
  multi-monitor layout offsets otherwise cause systematic click misses.
- **FR-6.3** Captures are resized (default max width 1024px) and JPEG-compressed
  (default quality 60) to fit within MCP output limits, with both parameters
  caller-overridable.
- **FR-6.4** Cursor inclusion in the capture is opt-in.

### FR-7 On-screen element location
- **FR-7.1** Given a text/element description, return absolute screen
  coordinates of every match (`find_on_screen` with a target), or capture +
  extract everything when no target is given.
- **FR-7.2** Given a text/element description, locate it and click it in a single
  call. → `click_element`
- **FR-7.3** Location must work through a tiered strategy, transparently to the
  caller (see [ARCHITECTURE.md §4](ARCHITECTURE.md#4-element-location-the-three-tier-fallback)):
  1. AT-SPI2 accessibility tree (pixel-exact, no vision needed),
  2. an optional local CV backend (when `HYPRLAND_MCP_VISION_BACKEND` is set),
  3. the calling LLM's own vision via MCP sampling (the default fallback).
- **FR-7.4** Searches can be scoped: `auto` (active window only, the default, for
  accuracy) or `full` (entire desktop), and further narrowed by monitor, window,
  or region.
- **FR-7.5** When multiple matches exist, the caller can select which one to act
  on by 1-based `occurrence`.

### FR-8 Accessibility introspection
- **FR-8.1** Return the active window's UI element tree via AT-SPI2, with role,
  name, description, states, optional screen bounds, and optional available
  actions per node. → `get_window_structure`
- **FR-8.2** Tree traversal is bounded by a caller-supplied depth (capped) and a
  hard node-count cap, with truncation reported in metadata.

---

## 3. Non-functional requirements

### NFR-1 Platform
- **NFR-1.1** Targets Hyprland **0.55+** on Wayland. No X11 fallback.
- **NFR-1.2** Python ≥ 3.10.
- **NFR-1.3** Transport is MCP over stdio (`mcp.run(transport="stdio")`).
- **NFR-1.4** All compositor commands are issued through Hyprland 0.55's Lua
  dispatcher API (`hl.dsp.*`); the pre-0.55 string dispatch syntax
  (`hyprctl dispatch movecursor X Y`) is not supported. Because `hyprctl` exits
  0 even when a Lua dispatch fails, `hyprctl.dispatch()` inspects output for
  `error:` and raises on failure rather than silently no-op'ing (see
  [ARCHITECTURE.md §3.4](ARCHITECTURE.md#34-input)).

### NFR-2 External tool dependencies
The server shells out to native utilities rather than reimplementing them. The
required tools (declared in `errors.REQUIRED_TOOLS`) are:

| Tool        | Purpose                              | Used by |
|-------------|--------------------------------------|---------|
| `hyprctl`   | Hyprland IPC (query + dispatch)      | `hyprctl.py` |
| `grim`      | Screenshot capture                   | `screenshot.py` |
| `wtype`     | Text typing                          | `input.py` |
| `ydotool`   | Mouse click/scroll/drag events       | `input.py` |
| `ydotoold`  | uinput daemon backing `ydotool`      | `ydotoold.py` |

- **NFR-2.1** A missing tool must produce a clear, actionable error naming the
  tool and how to install it (`ToolNotFoundError`), not a stack trace. Each tool
  is checked at the point of use via `require_tool`.

### NFR-3 Python dependencies
- Core: `mcp[cli]`, `Pillow`, `dbus-fast>=2.0.0`.
- Vision backends are **optional extras**, never imported unless selected:
  `tesseract`, `omniparser`, `grounding-dino` (see `pyproject.toml`
  `[project.optional-dependencies]`).

### NFR-4 Accuracy & correctness
- **NFR-4.1** Cursor positioning must be exact: it uses Hyprland's native
  `movecursor` dispatch (absolute coordinates), never relative `ydotool`
  movement, to avoid acceleration drift.
- **NFR-4.2** All on-screen coordinates returned to the caller are **absolute
  layout coordinates**, correct across a multi-monitor layout (origins computed
  from monitor positions / region offsets, never assumed to be `0,0`).
- **NFR-4.3** AT-SPI2 element bounds must be corrected for apps (Chrome/Chromium)
  that report window-relative coordinates instead of screen coordinates.

### NFR-5 Robustness
- **NFR-5.1** The `ydotoold` daemon is auto-started on first input use and
  restarted if it has died, guarded by an asyncio lock against races.
- **NFR-5.2** All D-Bus calls are bounded by a timeout (`_DBUS_TIMEOUT = 3.0s`)
  so an unresponsive app cannot hang a tool call.
- **NFR-5.3** AT-SPI2 unavailability degrades gracefully: element-finding falls
  through to vision rather than failing (`find_elements` returns `[]`), though
  `get_window_structure` raises a descriptive `AccessibilityError`.
- **NFR-5.4** AT-SPI2 traversal is bounded (`_MAX_DEPTH_CAP = 15`,
  `_MAX_NODES_CAP = 500`) to prevent runaway walks of huge UI trees.

### NFR-6 Safety
- **NFR-6.1** No filesystem read/write, no arbitrary process spawning, no shell
  expansion (all subprocesses use `create_subprocess_exec` with arg lists, never
  a shell string).
- **NFR-6.2** Destructive actions are graceful only: `close_window` is WM_CLOSE,
  letting apps prompt to save. No force-kill exists.

### NFR-7 Performance / payload size
- **NFR-7.1** Screenshots must fit inline in an MCP response; a 2560×1440 desktop
  compresses to roughly 80–100 KB at defaults.
- **NFR-7.2** Element-finding prefers AT-SPI2 first because it is faster and
  exact, only paying the cost of a screenshot + vision round-trip when AT-SPI2
  yields nothing.

### NFR-8 Configurability
- **NFR-8.1** `HYPRLAND_MCP_VISION_BACKEND` selects the CV backend
  (`tesseract` | `omniparser` | `grounding_dino`); unset means LLM vision.
- **NFR-8.2** The provider is resolved once and cached (`lru_cache`) so heavy
  models load at most once per process.

---

## 4. Constraints & assumptions

- **C-1** The server runs in the same session as the user's Hyprland instance and
  inherits `HYPRLAND_INSTANCE_SIGNATURE` / session D-Bus from the environment.
- **C-2** The user has access to `/dev/uinput` (e.g. membership in the `input`
  group) for `ydotoold` to synthesize input.
- **C-3** AT-SPI2 must be running for accessibility features
  (`at-spi2-core`; on NixOS `services.gnome.at-spi2-core.enable = true`). Apps
  must opt into accessibility for their trees to be visible.
- **C-4** Vision-based location quality is bounded by the chosen backend:
  Tesseract is text-only and weak on dark themes; OmniParser/GroundingDINO can
  find semantic elements but require `torch`.

---

## 5. Traceability summary

| Requirement group | Primary module(s)                          |
|-------------------|--------------------------------------------|
| FR-1, FR-2, FR-3  | `hyprctl.py`, `server.py`                  |
| FR-4, FR-5        | `input.py`, `ydotoold.py`                  |
| FR-6              | `screenshot.py`                            |
| FR-7              | `server.py` (orchestration), `accessibility.py`, `vision/` |
| FR-8              | `accessibility.py`                         |
| NFR-2, NFR-6      | `errors.py`, all subprocess call sites     |

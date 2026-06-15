# Architecture — hyprland-mcp

Audience: contributors and maintainers. This describes how the server is built,
why the pieces are split the way they are, and the non-obvious mechanics
(coordinate math, the element-location fallback, the ydotool daemon, AT-SPI2
quirks) that you need to understand before changing anything.

See [REQUIREMENTS.md](REQUIREMENTS.md) for *what* the server must do; this
document is *how*.

---

## 1. Big picture

```
                    ┌─────────────────────────────────────────────┐
   MCP client       │                 server.py                   │
  (Claude Code, …)  │   FastMCP instance + 22 @mcp.tool() defs     │
        │  stdio    │   - thin orchestration, no heavy logic       │
        └──────────▶│   - imports submodules lazily inside tools   │
                    └───┬───────┬───────┬───────┬───────┬──────────┘
                        │       │       │       │       │
              ┌─────────▼─┐ ┌───▼────┐ ┌▼──────┐│  ┌────▼────────┐
              │ hyprctl.py│ │input.py│ │screen-││  │accessibility│
              │  IPC      │ │        │ │shot.py││  │   .py       │
              └─────┬─────┘ └──┬──┬──┘ └──┬────┘│  └─────┬───────┘
                    │          │  │       │     │        │
            hyprctl ▼   ydotool│  │wtype  ▼grim │        ▼ D-Bus
          (query/dispatch) ┌───▼┐ │      (PNG)  │   AT-SPI2 bus
                           │ydot│ │             │  (a11y tree)
                           │oold│ │       ┌─────▼──────┐
                           └────┘ │       │  vision/   │
                                  │       │ (optional  │
                          movecursor      │ CV backends)│
                          (via hyprctl)   └────────────┘
```

**Design stance: the server is a thin, stateless adapter.** Every tool is a
small async function that translates MCP arguments into calls on native Wayland/
Hyprland utilities and formats the result as text or an image. There is no
in-process world model, no caching of desktop state, no background polling. The
only long-lived state is the `ydotoold` subprocess handle and the cached vision
provider.

---

## 2. Modules

| Module            | Responsibility | Talks to |
|-------------------|----------------|----------|
| `server.py`       | FastMCP app, all tool definitions, orchestration of the element-location fallback, entry point (`main` → stdio). | every other module |
| `hyprctl.py`      | Async wrappers over the `hyprctl` CLI: `query` (JSON) and `dispatch` (emits Hyprland 0.55 `hl.dsp.*` Lua calls, error-checked), plus `lua_str` for escaping selectors. The sole channel for compositor state and window/workspace commands. | `hyprctl` |
| `screenshot.py`   | Capture via `grim`, native-dimension tracking, Pillow resize/JPEG-compress, and construction of the coordinate-mapping string. | `grim`, `hyprctl` (for monitor/window geometry) |
| `input.py`        | Mouse positioning (`movecursor` via hyprctl), click/scroll/drag (`ydotool`), text (`wtype`), key combos (`sendshortcut` via hyprctl). | `hyprctl`, `ydotool`, `wtype`, `ydotoold` |
| `ydotoold.py`     | Lifecycle of the `ydotoold` uinput daemon: lazy start, liveness check, restart, async-lock guarded. | `ydotoold`, `pgrep` |
| `accessibility.py`| AT-SPI2 access over D-Bus: connect to the a11y bus, locate the app root by PID (fallback: title), walk/search the element tree, normalize bounds to screen coordinates. | session D-Bus / AT-SPI2 |
| `vision/`         | Optional pluggable CV/OCR backends behind a `VisionProvider` Protocol. `__init__.py` does selection + provides the shared text-matching mixin and convenience functions. | torch/tesseract (only if selected) |
| `errors.py`       | Exception hierarchy (`HyprlandMCPError` and subclasses) and tool-availability checks (`require_tool`, `check_tools`, `REQUIRED_TOOLS`). | `shutil.which` |

### 2.1 Why lazy imports inside tools
`server.py` imports submodules *inside* each tool body (`from . import input as
inp`) rather than at module top. This keeps server startup cheap and, critically,
means the heavy optional dependencies (`torch`, etc.) and even `dbus_fast` are
only touched when a tool that needs them is actually invoked. A user who never
calls `click_element` never pays for the vision stack.

---

## 3. Data flow patterns

### 3.1 The common case: state query
`list_windows` → `hyprctl.query("clients")` → filter in Python → format text.
No other module involved. This pattern covers FR-1, FR-2, and the read side of
FR-3.

### 3.2 Window command
`focus_window("class:firefox")` → `hyprctl.dispatch('hl.dsp.focus({window =
"class:firefox"})')` → return confirmation string. The dispatch helper checks the
output for `error:` (see §3.4) but otherwise doesn't parse it.

### 3.3 Screenshot + coordinate mapping (the heart of accurate clicking)
`screenshot.capture_raw` computes `(png_bytes, origin_x, origin_y)` where the
origin is the **absolute screen coordinate of the capture's top-left corner**:

- **region** → parsed from the `"X,Y WxH"` string
- **window** → the window's `at` from hyprctl `clients`
- **monitor** → that monitor's `x,y` from hyprctl `monitors`
- **full desktop** → `min(x)`, `min(y)` across all monitors (handles monitors at
  negative offsets / left of the primary)

`take_screenshot` then resizes to `max_width`, records the scale factor, and
emits the mapping string:

```
screen_x = image_x * inv_scale + origin_x
screen_y = image_y * inv_scale + origin_y
```

This is the contract that lets a vision-based caller turn an image pixel into a
clickable screen coordinate. It exists because the two failure modes — image
downscaling and multi-monitor layout offsets — are invisible to a model looking
only at the picture, and both produce confidently-wrong clicks.

### 3.4 Input
Positioning and event generation are deliberately split:
- **Positioning** is always `hl.dsp.cursor.move({x, y})` — absolute, exact,
  acceleration-free.
- **Events** (button down/up, wheel) are `ydotool`, which needs no positioning
  because the cursor is already where we put it.
- **Drag** interleaves the two: `cursor.move` → `ydotool click <down-code>` →
  `cursor.move` → `ydotool click <up-code>`, with 50ms settling sleeps.
- **Typing** is `wtype`; **key combos** are `hl.dsp.send_shortcut({mods, key,
  window?})`, which can target a window selector without focusing it.

ydotool button codes are encoded in `input.py`: `0xC0/0xC1/0xC2` are
down+up for left/right/middle; `0x40/0x80` families are the separate down/up
codes used for drag.

#### The Hyprland 0.55 dispatch contract
Hyprland 0.55 replaced the legacy string dispatchers with a Lua API: `hyprctl
dispatch X` is now evaluated as `return hl.dispatch(X)`, so callers must pass a
dispatcher *expression* (`hl.dsp.cursor.move({x=1, y=2})`), not `"movecursor 1
2"`. Two consequences shape `hyprctl.dispatch()`:
1. It builds `hl.dsp.*` calls, interpolating selectors via `lua_str()` (which
   escapes `"` and `\`). The legacy→Lua mapping for every dispatcher used lives
   at the call sites in `server.py`/`input.py`.
2. **`hyprctl` exits 0 even when the Lua eval errors** — the failure is printed
   as `error: …`. So `dispatch()` inspects the combined stdout/stderr and raises
   `HyprctlError` when it starts with `error:`, instead of trusting the return
   code. Without this, a future API change would silently no-op every dispatch
   (exactly the 0.55 regression). `tests/dispatch/run_test.py` guards this by
   asserting `move_cursor` actually changes `cursorpos`.

---

## 4. Element location: the three-tier fallback

This is the most important design decision in the project. `click_element` and
`find_on_screen` (with a target) resolve a human description to screen
coordinates by trying three independent strategies in order of
speed-and-precision, in `server.py`:

```
1. AT-SPI2 accessibility tree   ── _atspi_find_element(target)
        │ (empty?)
        ▼
2. Local CV backend             ── _cv_find_element(...)   [if HYPRLAND_MCP_VISION_BACKEND set]
        │ (not configured?)
        ▼
3. LLM's own vision             ── _llm_find_element(ctx, ...)   [default]
```

All three return matches in a **uniform shape** — `{"text", "screen_x",
"screen_y", optional "box", optional "conf"}` — so the orchestration code in
`click_element` is identical regardless of which tier produced the hit.

**Tier 1 — AT-SPI2 (`accessibility.find_elements`).** Tried first because it is
fast and gives exact, scale-independent screen bounds directly from the
toolkit. No screenshot, no model. Returns `[]` (not an error) when AT-SPI is
unavailable or the app exposes no matching element, so the chain continues.

**Tier 2 — CV backend (`vision.detect_elements` + `find_text`).** Only active
when `HYPRLAND_MCP_VISION_BACKEND` is set. Operates on the captured PNG and adds
the capture origin to convert detected boxes to screen coordinates. Tesseract is
text-only; OmniParser / GroundingDINO can detect semantic UI elements.

**Tier 3 — LLM vision (`_llm_find_element`).** The default when no CV backend is
configured. Uses **MCP sampling**: the server calls
`ctx.session.create_message(...)` with the screenshot and a strict prompt asking
for a JSON array of `{text, x, y}` in image-pixel space, then validates and
converts each to screen coordinates with the capture origin. This is why the
server needs no local ML stack out of the box — it borrows the client model's
eyes.

Only the screenshot-based tiers (2, 3) need the capture; tier 1 short-circuits
before `_auto_scope_capture` is even called.

### 4.1 Auto-scoping
`_auto_scope_capture` defaults to capturing **just the active window** (scope
`auto`) rather than the whole desktop. Smaller capture → better OCR/vision
accuracy → more reliable coordinates. `scope="full"` opts into the whole
desktop; explicit `monitor`/`window`/`region` always wins over auto-scoping.

---

## 5. AT-SPI2 internals (`accessibility.py`)

AT-SPI2 is the freedesktop accessibility protocol, spoken over a dedicated D-Bus
connection. The flow:

1. **Find the a11y bus.** Connect to the session bus, ask `org.a11y.Bus` for the
   accessibility bus address, then connect to *that* bus. (`_get_atspi_bus`)
2. **Find the app root.** Enumerate registry children and match by process id
   (`_find_app_by_pid`). PID matching walks up to 5 parent PIDs via
   `/proc/<pid>/status` because the AT-SPI app may register under a parent
   process. If PID matching fails (notably Chrome/Chromium), fall back to
   matching a frame/window child by title (`_find_app_by_title`).
3. **Walk or search the tree.** `_walk_tree` builds the full structure for
   `get_window_structure`; `_search_tree` collects only name-matching, visible,
   positively-sized nodes for `find_elements`.

### 5.1 Two quirks worth knowing
- **Properties fallback.** Chrome/Chromium don't expose
  `org.freedesktop.DBus.Properties`, so `_get_property` falls back to calling the
  interface's generated `get_<prop>()` method directly.
- **Window-relative coordinates.** Some apps (again Chrome/Chromium) return
  window-relative coordinates from `get_extents(0)` instead of screen
  coordinates. `find_elements` detects this — all bounds inside the window
  rectangle while the window itself is offset — and adds the window origin to
  correct them. This is heuristic; see the comment block in `find_elements`.

### 5.2 Bounds & safety
- Every D-Bus call is wrapped in `asyncio.wait_for(..., timeout=3.0)`.
- Traversal is capped at depth 15 and 500 nodes; `get_window_structure` reports
  truncation in its `metadata`, and deep nodes record `children_truncated`.
- State bitfields (two uint32 words) are decoded against `_STATE_NAMES` into
  readable state lists.

---

## 6. The vision provider abstraction (`vision/`)

A `VisionProvider` is a `Protocol` (structural, `@runtime_checkable`) with three
methods: `extract_text`, `detect_elements`, `find_text`. Detected things are
`DetectedElement` dataclasses (`text`, `x/y/w/h`, `conf`, `role`, `metadata`,
plus a `center` property).

- `get_provider()` reads `HYPRLAND_MCP_VISION_BACKEND`, lazily imports and
  constructs the matching backend, and is `lru_cache`d so a heavy model loads at
  most once per process. Unset → returns `None` (LLM-vision path).
- `FindTextMixin` supplies a default `find_text` shared by backends: single-word
  substring match, or multi-word matching across consecutive same-line elements
  with confidence-sorted results.
- Backends live in their own files (`tesseract.py`, `omniparser.py`,
  `grounding_dino.py`) and are only imported when selected, keeping `torch` etc.
  out of the default install.

Adding a backend: implement the three Protocol methods (optionally mix in
`FindTextMixin`), add a branch in `get_provider()`, and add an extras entry in
`pyproject.toml`.

---

## 7. The ydotoold lifecycle (`ydotoold.py`)

`ydotool` needs its daemon (`ydotoold`) talking to `/dev/uinput`. Rather than
make the user manage it, the server owns it:

- `ensure_running()` is called before every `ydotool` invocation in `input.py`.
- Liveness is checked two ways: the tracked `asyncio.subprocess` handle, then
  `pgrep -x ydotoold` to catch a daemon someone else started.
- Start is guarded by a lazily-created `asyncio.Lock` with a double-check inside
  the critical section, so concurrent input calls don't spawn duplicates.
- After spawning, it polls up to 2s for readiness; failure raises `InputError`
  with the `/dev/uinput` / `input`-group hint.

---

## 8. Error handling

`errors.py` defines a small hierarchy under `HyprlandMCPError`: `HyprctlError`,
`ScreenshotError`, `InputError`, `AccessibilityError`, `ToolNotFoundError`.

- `require_tool(name)` is called at each subprocess boundary and raises
  `ToolNotFoundError` (with an install hint) when the binary is absent — this is
  how a missing `grim`/`wtype`/etc. becomes a clear message instead of a
  `FileNotFoundError` traceback.
- Subprocess failures surface the captured `stderr` in the exception message.
- FastMCP turns raised exceptions into MCP tool errors; tools generally don't
  catch their own exceptions except where graceful degradation is intended
  (AT-SPI returning `[]`).

---

## 9. Concurrency model

Everything is `asyncio`. Each tool is an `async def`; subprocess calls use
`asyncio.create_subprocess_exec` + `communicate()`. There is no shared mutable
state except the ydotoold handle (lock-guarded) and the cached vision provider
(`lru_cache`, effectively immutable after first call). Tools are therefore safe
to run concurrently; ordering of *desktop effects* is the caller's
responsibility.

---

## 10. Security boundary

The server's entire reach is: read compositor state, capture pixels, synthesize
input. It cannot read or write files, cannot spawn arbitrary processes, and uses
no shell (all `create_subprocess_exec` with arg lists — no shell injection
surface). The only destructive primitive is graceful window close. See
[REQUIREMENTS.md §1.2 / NFR-6](REQUIREMENTS.md#12-out-of-scope-deliberately-not-implemented).

---

## 11. Map for newcomers

- **Add/modify a tool** → `server.py` (and the matching submodule for real
  logic).
- **Change how the desktop is queried/commanded** → `hyprctl.py`.
- **Change capture or coordinate math** → `screenshot.py`.
- **Change how clicks/keys are produced** → `input.py` (+ `ydotoold.py` for
  daemon behavior).
- **Change element-finding strategy/order** → `_atspi_find_element` /
  `_cv_find_element` / `_llm_find_element` and their call sites in `server.py`.
- **Change accessibility traversal** → `accessibility.py`.
- **Add a vision backend** → `vision/` (+ `pyproject.toml` extras).


## 12. Context footprint

The server advertises ~25 tools whose descriptions total **~2,000 tokens** (plus
~50 for the server `instructions`). That cost is paid **only when the tool
definitions are loaded into the model's context** — not while the server sits
idle:

- **Clients with MCP tool search (Claude Code) auto-defer these tools.** When MCP
  tool definitions exceed ~10% of the context window, their schemas are withheld
  and the model loads them on demand via a tool-search tool (on by default). So
  when desktop automation isn't being used, the hyprland tools contribute ~nothing
  beyond their names. Verified active in the current setup (the client surfaces
  the tools as deferred). Client-side knobs, not server config:
  `ENABLE_TOOL_SEARCH=auto` loads schemas upfront when they fit under the
  threshold and defers only the overflow; the threshold can be raised (e.g. 15%).

- **Because deferral makes the idle cost ~0, tool descriptions are kept verbose on
  purpose.** The inline guidance (the coordinate-mapping contract, the Hyprland
  0.55 dispatch note, vision-cost caveats, `doctor`'s "run this first") is worth
  more than the tokens it costs, since that cost is only incurred while the tools
  are actually in use.

- **If you ever target a client without tool search**, trim the longest
  descriptions first — by current measurement: `wait_for_element`,
  `click_element`, `screenshot`, `find_on_screen`, `get_window_structure`.

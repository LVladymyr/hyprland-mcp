# Improvements roadmap

Forward-looking work for hyprland-mcp. Unlike [REQUIREMENTS.md](REQUIREMENTS.md)
(which describes the current state), this tracks planned improvements. Items are
checked off as they land.

**Why this list exists:** the Hyprland 0.55 Lua-dispatch break (every dispatch
silently no-op'd while `hyprctl` returned exit 0) showed that this server's
biggest risk is *environmental preconditions failing invisibly*. Most items
below make failures loud and recovery cheap. The semantic-action / wait /
indexing items close the gaps found when comparing against `kwin-mcp` and
`agent-sh/computer-use-linux`.

## Checklist

- [x] **1. `doctor` diagnostic tool** — actively probe every precondition and
  return a structured `ok | warn | fail` report. Checks: system tools
  (`errors.check_tools`), Hyprland reachable + version, **dispatch round-trip**
  (the 0.55 bug), ydotoold + `/dev/uinput`, AT-SPI bus
  (`accessibility._get_atspi_bus`), vision backend (`vision.get_provider`), MCP
  sampling capability. New `hyprland_mcp/diagnostics.py` + `@mcp.tool()` in
  `server.py`. ✅ Done — verified live (catches the 0.55 dispatch break; input
  check accounts for a separately-privileged ydotoold).

- [x] **2. Semantic AT-SPI actions** — when an element is found via AT-SPI,
  invoke its own accessibility action (`do_action`) instead of synthesizing a
  pointer click at its center. More reliable for scrolled/precise targets.
  Builds on the existing `get_n_actions`/`get_action_name` reads in
  `accessibility.py`. ✅ Done — `accessibility.activate_element()`; `click_element`
  prefers it for plain left-clicks, falls back to coordinates (right/middle/
  double always use coordinates). ⚠️ `do_action` not exercised live — no open app
  here exposes accessible actionable elements; discovery + graceful None-fallback
  verified.

- [x] **3. `wait_for_element(target, timeout)`** — poll AT-SPI/vision until a
  target appears (or timeout), so multi-step flows don't blind-retry. New tool in
  `server.py` reusing `_atspi_find_element` / the vision path. ✅ Done — polls the
  full tier with configurable `timeout_seconds`/`poll_interval`; documents the
  LLM-vision polling cost. Found + timeout paths unit-tested.

- [x] **4. Stable element handles** — have `get_window_structure` /
  `find_on_screen` return a stable index per snapshot so a follow-up call can act
  by index instead of re-matching by name. ✅ Done — `get_window_structure` now
  emits a DFS `index` per node; new `click_element_index(index, max_depth)` tool
  resolves it via `accessibility.find_by_index` and clicks the bounds center.
  (`find_on_screen` already selects via its `occurrence` arg.) DFS resolution +
  click branches tested; live index-assignment shares the no-accessible-app
  caveat of item 2.

- [x] **5. Startup capability detection** — resolve once (cached) whether
  dispatch works, AT-SPI is up, and sampling is available; fail fast with a clear
  message rather than degrading silently. Generalizes the error-detection added
  to `hyprctl.dispatch()`. ✅ Done — `diagnostics.startup_checks()` (fast subset:
  tools, Hyprland, dispatch round-trip, vision config) run in `main()`, printing
  any problems to stderr at launch. (AT-SPI/sampling left to on-demand `doctor` —
  too slow / needs a client session at startup.)

- [x] **6. Vision-backend config validation** — validate
  `HYPRLAND_MCP_VISION_BACKEND` (and that its extra is installed) at startup, not
  on first use, so typos surface immediately. In `vision.get_provider()` /
  startup. ✅ Done — `vision.validate_backend_config()` (cheap name check, run in
  `main()`); `get_provider()` now raises an install hint on missing extras.

- [x] **7. CI for the dispatch regression test** — run
  `tests/dispatch/run_test.py` on a Hyprland-capable runner so a future API change
  fails loudly instead of silently. ✅ Done — `.github/workflows/ci.yml` (uv +
  `compileall` + the regression test; Hyprland-dependent checks auto-skip on
  hosted runners). Documents a self-hosted/headless-Hyprland job for full
  dispatch coverage. Test hardened to poll for the cursor position (robust to
  stray input).

## Progress log

- **2026-06-15** — Perf: AT-SPI was the dominant task latency (`find_elements`
  2.5–4.4 s). Cause: `accessibility._call_method`/`_get_property` ran a full
  `bus.introspect()` round-trip on *every* call — thousands per tree walk. Added
  an introspection cache keyed by `(bus_name, path)` → warm `find_elements` ~290 ms
  (~10× faster), cold ~1.1 s. Benefits all AT-SPI paths (find, structure, activate,
  doctor). Also added the task-success harness (`tests/ui_benchmark/run_tasks.py`
  + `task_target.html`): scripted scenarios verified via window title, reporting
  success-rate / steps / vision-equivalent tokens / time. Result: 3/3 tasks, 0
  tokens via AT-SPI, ~1–2 s/task (first task pays a one-time cold AT-SPI connect).
- **2026-06-14** — Investigated why AT-SPI returns 0 elements on this host.
  Root cause (proven by experiment): `NO_AT_BRIDGE=1` in the session env disables
  the in-app AT-SPI bridge, and `org.a11y.Status.IsEnabled=false` tells toolkits
  to skip a11y — so apps never register on the a11y bus (the daemons themselves
  run fine). With both flags corrected, Chrome registered and `find_elements`
  returned exact bounds. Upgraded `diagnostics._check_atspi` to detect this
  precisely (NO_AT_BRIDGE / IsEnabled / registered-app count) instead of only
  reporting "bus reachable". The persistent fix is in the host's
  NixOS/home-manager config, not this repo.

- **2026-06-13** — Item 1 done. Added `hyprland_mcp/diagnostics.py` (active
  probes) and the `doctor` MCP tool in `server.py`. Verified against live
  Hyprland 0.55: all checks green except `mcp sampling` (needs a real client
  context). The dispatch round-trip check reproduces the exact signal that the
  0.55 Lua break would have failed on.
- **2026-06-13** — Item 6 done. `vision.validate_backend_config()` does a cheap
  startup name-check (called in `main()`, warns to stderr); `get_provider()` now
  raises an install-hint `ImportError` when a backend's extra is missing. Verified.
- **2026-06-13** — Item 2 done. `accessibility.activate_element()` invokes an
  element's default AT-SPI action; `click_element` prefers it for plain
  left-clicks with coordinate fallback. Compile + discovery probe pass. Note: the
  only open GUI apps (KeePassXC, Zen) don't register AT-SPI trees on this box, so
  the `do_action` firing wasn't exercised end-to-end; verify against a GTK app or
  Chromium-with-accessibility when available.
- **2026-06-13** — Item 3 done. `wait_for_element` MCP tool polls the tiered
  finder until found/timeout (`timeout_seconds`, `poll_interval`). Loop verified:
  returns on poll 2 when the element appears; reports timeout after N checks.
- **2026-06-13** — Item 5 done. `diagnostics.startup_checks()` (fast subset) runs
  in `main()` and prints any non-OK results to stderr at launch. Verified healthy
  (all ok) and simulated-failure (broken dispatch + bad vision config → 2 fails)
  paths.
- **2026-06-13** — Item 4 done. `_walk_tree` assigns a DFS `index`;
  `accessibility.find_by_index` resolves it; `click_element_index` MCP tool clicks
  the resolved bounds center. Verified find / click / not-found / no-bounds
  branches.
- **2026-06-13** — Item 7 done. Added `.github/workflows/ci.yml` (uv sync →
  `compileall` → regression test). Verified the CI steps run locally. Hardened
  `_test_move_cursor_moves`: polls for the exact target, and if never observed,
  distinguishes a cursor *moving on its own* (live human input → SKIP) from one
  *frozen off-target* (the dispatch no-op → FAIL). CI/headless always runs
  strict. **All 7 roadmap items complete.**

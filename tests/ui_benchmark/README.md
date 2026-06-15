# UI element benchmark

Two complementary harnesses for evaluating how well the server works with UI
elements:

- **`run_benchmark.py`** — *micro*: per-operation accuracy, latency, and token
  cost across the backend tiers (this file, below).
- **`run_tasks.py`** — *macro*: whether the server **completes multi-step tasks**,
  and at what cost (see [Task-success harness](#task-success-harness)).

## Per-operation benchmark (`run_benchmark.py`)

Measures the **accuracy, latency, and token cost** of locating and clicking
user-interface elements across the server's backend tiers, so the element-finding
pipeline can be evaluated and tuned objectively.

```bash
# Default (AT-SPI oracle + token sweep + end-to-end click; no CV backend)
uv run python tests/ui_benchmark/run_benchmark.py

# Include a local CV tier (recommended — gives real accuracy numbers)
HYPRLAND_MCP_VISION_BACKEND=tesseract  uv run python tests/ui_benchmark/run_benchmark.py
HYPRLAND_MCP_VISION_BACKEND=omniparser uv run python tests/ui_benchmark/run_benchmark.py

# Save machine-readable results for tracking over time
uv run python tests/ui_benchmark/run_benchmark.py --json results.json

# Options
#   --browser <bin>   force a specific Chromium-family browser
#   --keep            leave the test window open after the run
```

**Requires** a Chromium-family browser (`google-chrome`, `chromium`, `brave`, …)
launched with `--force-renderer-accessibility`. It opens the controlled page
`../click_accuracy/test_target.html` (six fixed-size labelled buttons at known
positions) and positions it at known screen coordinates.

## What it measures

| Tier | Accuracy | Time | LLM tokens |
|------|----------|------|------------|
| **AT-SPI** | toolkit-exact (used as the oracle) | per-element D-Bus walk | 0 |
| **CV backend** (tesseract / omniparser) | offset + hit vs oracle | 1 screenshot + 1 inference for all elements | 0 (local) |
| **LLM vision** | not run here* | model round-trip (not measured) | **estimated** from the screenshot size |

\* The LLM-vision tier needs a live MCP client with sampling, so it can't run in
a standalone script. Instead its cost is reported as the **estimated token price
of the screenshot it would send** (`≈ width × height / 750`), swept across capture
widths.

### Accuracy oracle
Per element, the reference center is **AT-SPI's reported bounds** when available
(pixel-exact); otherwise it falls back to the **CSS geometry** of the controlled
page (fixed 150×40 buttons at known offsets). The report names which oracle was
used. `hit` = the detected/clicked point lands inside the oracle rectangle.

### Reading the token sweep
The sweep captures the window at several `max_width` values and reports estimated
image tokens, JPEG size, and (if a CV backend is set) how many elements are still
found. **Pick the smallest width that still detects everything** — that is the
token-efficient setting for `screenshot` / `find_on_screen` on similar content.
Example observed: 512px (~262 tok) missed elements, 768px (~590 tok) found all —
so 768px beat the 1024px default with no accuracy loss.

## Interpreting results
- **AT-SPI found things** → prefer it: 0 tokens, sub-100ms, exact. Tune nothing.
- **AT-SPI found nothing** (app/desktop not exposing accessibility) → CV/vision is
  the only path; use the sweep to minimise token cost, and confirm CV offset is
  within the element (hit-rate).
- **End-to-end `land_offset` > 0** → cursor positioning is off (investigate the
  dispatch / `move_cursor` path); it should be 0px.

See [../../docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md) §4 for the tiered
element-location design this benchmark exercises.

## Task-success harness

`run_tasks.py` answers the macro question: **does the server actually finish
multi-step UI tasks, and how expensive is each?** It runs scripted scenarios
(find+click, focus+type, click+wait-for-async-result) against `task_target.html`,
which reflects every interaction into its **window title** — so each step is
verified deterministically via `hyprctl clients`, no OCR needed for verification
(the find tiers are still used to *locate* targets).

```bash
HYPRLAND_MCP_VISION_BACKEND=tesseract uv run python tests/ui_benchmark/run_tasks.py
uv run python tests/ui_benchmark/run_tasks.py --json tasks.json   # for tracking
```

Per task it reports:

| Column | Meaning |
|--------|---------|
| `ok` | did every step's effect land (task completed correctly)? |
| `steps` | round-trips — the tool calls a model would make |
| `shots` | screenshots taken to locate targets (the CV/vision work) |
| `~vis_tok` | vision-equivalent token cost = `shots × ~(w·h/750)` — what the LLM-vision tier would cost; **0 when AT-SPI locates the targets** |
| `time` | wall-clock per task |

Plus an aggregate **success rate**. Track these over time (`--json`) to catch
regressions. A healthy run on an AT-SPI-enabled host shows 100% success at
**0 vis-tokens** (the optimal tier); when AT-SPI is unavailable, success may hold
but `shots`/`~vis_tok` rise — that delta is the concrete cost of not having the
accessibility tier (see [../../docs/ATSPI_NIXOS_SETUP.md](../../docs/ATSPI_NIXOS_SETUP.md)).

#!/usr/bin/env python3
"""UI element benchmark — accuracy, latency, and token cost per backend tier.

Launches a controlled test page with known element positions and, for each
element, exercises each available element-finding tier, recording:

  - accuracy : pixel offset from the reference center, and hit-within-bounds.
               AT-SPI's toolkit-reported bounds are used as the accuracy oracle
               (they are pixel-exact); CV / vision are scored against it.
  - time     : wall-clock latency to detect (and to click, end-to-end).
  - tokens   : LLM token cost. AT-SPI and CV run locally -> 0 LLM tokens. The
               LLM-vision tier needs a live MCP client with sampling, so it can't
               run here; instead its cost is reported as the estimated token price
               of the screenshot it WOULD send (~w*h/750), swept across capture
               widths to expose the accuracy/token tradeoff.

This is what lets you compare "AT-SPI: free, instant, exact" against
"vision: ~N tokens and a model round-trip, with some offset" and tune the
screenshot size for the vision path.

Usage:
    uv run python tests/ui_benchmark/run_benchmark.py
    HYPRLAND_MCP_VISION_BACKEND=omniparser uv run python tests/ui_benchmark/run_benchmark.py
    uv run python tests/ui_benchmark/run_benchmark.py --json results.json --browser chromium
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from hyprland_mcp import hyprctl, screenshot, input as inp, accessibility  # noqa: E402
from hyprland_mcp import vision  # noqa: E402

# ── Config ────────────────────────────────────────────────────────────

WINDOW_W, WINDOW_H = 800, 600
HTML_FILE = PROJECT_ROOT / "tests" / "click_accuracy" / "test_target.html"
WINDOW_TITLE = "HyprMCP Click Test"

# Fixed element size set in test_target.html (.target width/height) — gives a
# known ground-truth rectangle when AT-SPI isn't available as an oracle.
BTN_W, BTN_H = 150, 40

# (label, css_left, css_top) — ground-truth positions in the test page.
TEST_ELEMENTS = [
    ("TOPLEFT", 50, 50),
    ("CENTER", 350, 270),
    ("BOTTOMRIGHT", 600, 500),
    ("CLICKME", 200, 200),
    ("SEARCH", 500, 100),
    ("BUTTON", 100, 400),
]

# Capture widths to sweep for the vision token/accuracy tradeoff.
SWEEP_WIDTHS = [512, 768, 1024, 1536]

# Browsers to try (Chromium family — needed for --force-renderer-accessibility).
BROWSERS = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "brave", "brave-browser", "vivaldi",
]


def est_image_tokens(w: int, h: int) -> int:
    """Anthropic image-token estimate: ~ (width * height) / 750."""
    return round(w * h / 750)


def dist(ax: float, ay: float, bx: float, by: float) -> float:
    return math.sqrt((ax - bx) ** 2 + (ay - by) ** 2)


# ── Window plumbing (uses the migrated hl.dsp.* dispatch) ─────────────

async def get_cursor_pos() -> tuple[int, int]:
    pos = await hyprctl.query("cursorpos")
    return pos["x"], pos["y"]


async def monitor_bounds() -> tuple[int, int, int, int]:
    mons = await hyprctl.query("monitors")
    return (
        min(m["x"] for m in mons),
        min(m["y"] for m in mons),
        max(m["x"] + m["width"] for m in mons),
        max(m["y"] + m["height"] for m in mons),
    )


def find_browser(override: str | None) -> str | None:
    if override:
        return override if shutil.which(override) else None
    return next((b for b in BROWSERS if shutil.which(b)), None)


async def find_test_window(timeout: float = 12.0) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for c in await hyprctl.query("clients"):
            if WINDOW_TITLE in c.get("title", ""):
                return c
        await asyncio.sleep(0.3)
    return None


async def position_window(address: str, wx: int, wy: int) -> None:
    sel = hyprctl.lua_str(f"address:{address}")
    await hyprctl.dispatch(f'hl.dsp.window.float({{action = "toggle", window = {sel}}})')
    await asyncio.sleep(0.1)
    await hyprctl.dispatch(f"hl.dsp.window.move({{x = {wx}, y = {wy}, window = {sel}}})")
    await asyncio.sleep(0.1)
    await hyprctl.dispatch(
        f"hl.dsp.window.resize({{x = {WINDOW_W}, y = {WINDOW_H}, window = {sel}}})"
    )
    await asyncio.sleep(0.3)
    await hyprctl.dispatch(f"hl.dsp.focus({{window = {sel}}})")
    await asyncio.sleep(0.3)


# ── Benchmark tiers ───────────────────────────────────────────────────

async def bench_atspi() -> dict:
    """Per-element AT-SPI find — the accuracy oracle. Returns label -> record."""
    out = {}
    for label, _, _ in TEST_ELEMENTS:
        t0 = time.perf_counter()
        try:
            matches = await accessibility.find_elements(label)
        except Exception as e:
            out[label] = {"found": False, "ms": None, "error": str(e)}
            continue
        ms = (time.perf_counter() - t0) * 1000
        if not matches:
            out[label] = {"found": False, "ms": ms}
            continue
        b = matches[0]["bounds"]
        cx, cy = b["x"] + b["width"] // 2, b["y"] + b["height"] // 2
        out[label] = {
            "found": True, "ms": ms, "cx": cx, "cy": cy, "bounds": b,
            "source": "atspi",
        }
    return out


def css_oracle(origin_x: int, origin_y: int) -> dict:
    """Ground-truth element rectangles derived from the controlled test page.

    Each .target is a fixed BTN_W x BTN_H box at its CSS (left, top); in Chrome
    --app mode the window content origin ≈ the window's screen position, so the
    true screen rectangle is (origin + css_left/top, BTN_W, BTN_H). Used as the
    accuracy oracle when AT-SPI is unavailable (approximate to a few px).
    """
    out = {}
    for label, cl, ct in TEST_ELEMENTS:
        x, y = origin_x + cl, origin_y + ct
        out[label] = {
            "found": True, "source": "css",
            "cx": x + BTN_W // 2, "cy": y + BTN_H // 2,
            "bounds": {"x": x, "y": y, "width": BTN_W, "height": BTN_H},
        }
    return out


async def bench_cv(oracle: dict) -> dict:
    """One screenshot + one inference locates all elements; scored vs oracle."""
    try:
        provider = vision.get_provider()
    except Exception as e:
        return {"enabled": False, "error": str(e)}
    if provider is None:
        return {"enabled": False}

    t0 = time.perf_counter()
    png, ox, oy = await screenshot.capture_raw(window=f"title:{WINDOW_TITLE}")
    capture_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    elements = vision.detect_elements(png)
    detect_ms = (time.perf_counter() - t1) * 1000

    per_label = {}
    for label, _, _ in TEST_ELEMENTS:
        matches = vision.find_text(elements, label)
        if not matches:
            per_label[label] = {"found": False}
            continue
        m = matches[0]
        sx, sy = m.x + ox + m.w // 2, m.y + oy + m.h // 2
        rec = {"found": True, "cx": sx, "cy": sy, "conf": m.conf}
        orc = oracle.get(label, {})
        if orc.get("found"):
            rec["offset"] = round(dist(sx, sy, orc["cx"], orc["cy"]), 1)
            b = orc["bounds"]
            rec["hit"] = (b["x"] <= sx <= b["x"] + b["width"]
                          and b["y"] <= sy <= b["y"] + b["height"])
            rec["oracle"] = orc.get("source")
        per_label[label] = rec

    return {
        "enabled": True, "name": getattr(provider, "name", "?"),
        "capture_ms": capture_ms, "detect_ms": detect_ms,
        "n_detected": len(elements), "per_label": per_label,
    }


async def sweep_tokens() -> list[dict]:
    """Capture the window at several widths; report token estimate + JPEG size.

    If a CV backend is configured, also run detection at each width as a proxy
    for how detection quality degrades as the (vision) image shrinks.
    """
    png, ox, oy = await screenshot.capture_raw(window=f"title:{WINDOW_TITLE}")
    from PIL import Image as PILImage
    import io
    native_w, native_h = PILImage.open(io.BytesIO(png)).size

    try:
        provider = vision.get_provider()
    except Exception:
        provider = None
    rows = []
    for width in SWEEP_WIDTHS:
        img, scale = screenshot.resize_and_compress(png, max_width=width, quality=60)
        rw = int(native_w * scale) if scale != 1.0 else native_w
        rh = int(native_h * scale) if scale != 1.0 else native_h
        row = {
            "max_width": width,
            "dims": f"{rw}x{rh}",
            "est_tokens": est_image_tokens(rw, rh),
            "jpeg_kb": round(len(img.data) / 1024, 1),
        }
        if provider is not None:
            try:
                els = vision.detect_elements(img.data, scale=scale)
                found = sum(
                    1 for label, _, _ in TEST_ELEMENTS
                    if vision.find_text(els, label)
                )
                row["cv_found"] = f"{found}/{len(TEST_ELEMENTS)}"
            except Exception as e:
                row["cv_found"] = f"err: {str(e)[:20]}"
        rows.append(row)
    return rows


async def bench_click_e2e(centers: dict, tier: str) -> list[dict]:
    """Move + click each found element; measure latency and landing accuracy."""
    out = []
    for label, _, _ in TEST_ELEMENTS:
        c = centers.get(label, {})
        if not c.get("found"):
            out.append({"label": label, "skipped": True})
            continue
        t0 = time.perf_counter()
        await inp.move_cursor(c["cx"], c["cy"])
        await inp.click("left")
        ms = (time.perf_counter() - t0) * 1000
        ax, ay = await get_cursor_pos()
        out.append({
            "label": label, "tier": tier, "click_ms": round(ms, 1),
            "land_offset": round(dist(ax, ay, c["cx"], c["cy"]), 1),
        })
    return out


# ── Report ────────────────────────────────────────────────────────────

def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def report(atspi: dict, cv: dict, sweep: list[dict], e2e: list[dict]) -> dict:
    n = len(TEST_ELEMENTS)
    print("\n" + "=" * 78)
    print("UI ELEMENT BENCHMARK — accuracy / time / tokens")
    print("=" * 78)

    # AT-SPI (oracle)
    a_found = [r for r in atspi.values() if r.get("found")]
    a_ms = _mean([r.get("ms") for r in atspi.values()])
    print(f"\n[AT-SPI]  (accuracy oracle; local D-Bus; 0 LLM tokens)")
    print(f"  detection : {len(a_found)}/{n} elements")
    print(f"  latency   : {a_ms:.1f} ms/element" if a_ms else "  latency   : n/a")
    for label, _, _ in TEST_ELEMENTS:
        r = atspi.get(label, {})
        if r.get("found"):
            print(f"    {label:<12} center=({r['cx']},{r['cy']})  {r['ms']:.1f}ms")
        else:
            print(f"    {label:<12} NOT FOUND" + (f"  ({r['error'][:40]})" if r.get("error") else ""))

    # CV
    print(f"\n[CV backend]")
    if not cv.get("enabled"):
        print("  disabled (set HYPRLAND_MCP_VISION_BACKEND=omniparser|tesseract)")
    else:
        pl = cv["per_label"]
        found = [r for r in pl.values() if r.get("found")]
        offs = [r.get("offset") for r in pl.values() if r.get("offset") is not None]
        hits = [r.get("hit") for r in pl.values() if "hit" in r]
        print(f"  backend   : {cv['name']}  (local; 0 LLM tokens)")
        print(f"  detection : {len(found)}/{n} elements  ({cv['n_detected']} regions total)")
        print(f"  latency   : capture {cv['capture_ms']:.0f}ms + inference "
              f"{cv['detect_ms']:.0f}ms (one-shot for all elements)")
        if offs:
            src = next((r.get("oracle") for r in pl.values() if r.get("oracle")), "?")
            print(f"  accuracy  : mean offset {_mean(offs):.1f}px vs {src} oracle, "
                  f"hit-rate {sum(bool(h) for h in hits)}/{len(hits)}")
        for label, _, _ in TEST_ELEMENTS:
            r = pl.get(label, {})
            if r.get("found"):
                extra = (f"off={r.get('offset','?')}px hit={r.get('hit','?')}"
                         if "offset" in r else f"center=({r['cx']},{r['cy']})")
                print(f"    {label:<12} {extra} conf={r.get('conf','?')}%")
            else:
                print(f"    {label:<12} NOT FOUND")

    # Token sweep
    print(f"\n[Vision token sweep]  (cost of the screenshot the LLM tier would send)")
    print(f"  {'width':>6} {'dims':>12} {'est.tokens':>11} {'jpeg':>9} {'cv_found':>10}")
    for r in sweep:
        print(f"  {r['max_width']:>6} {r['dims']:>12} {r['est_tokens']:>11} "
              f"{r['jpeg_kb']:>7}KB {r.get('cv_found','-'):>10}")

    # End-to-end click
    print(f"\n[End-to-end click]  (move + click latency, landing accuracy)")
    for r in e2e:
        if r.get("skipped"):
            print(f"    {r['label']:<12} skipped (not found)")
        else:
            print(f"    {r['label']:<12} {r['click_ms']:.1f}ms  land_offset={r['land_offset']}px")

    # Recommendation
    print("\n" + "-" * 78)
    print("READ-OUT:")
    if a_found:
        print(f"  • AT-SPI found {len(a_found)}/{n} at ~{a_ms:.0f}ms each, 0 tokens, "
              f"pixel-exact → prefer it whenever the app exposes accessibility.")
    else:
        print("  • AT-SPI found nothing (app not exposing a11y) → vision/CV is the only path.")
    if cv.get("enabled"):
        offs = [r.get("offset") for r in cv["per_label"].values() if r.get("offset") is not None]
        if offs:
            print(f"  • {cv['name']}: 0 LLM tokens, ~{cv['detect_ms']:.0f}ms one-shot, "
                  f"mean {_mean(offs):.1f}px off oracle.")
    if sweep:
        lo, hi = sweep[0], sweep[-1]
        print(f"  • Vision token cost scales with capture size: {lo['max_width']}px "
              f"≈{lo['est_tokens']} tok vs {hi['max_width']}px ≈{hi['est_tokens']} tok "
              f"— shrink max_width to save tokens until detection drops.")
    print("=" * 78)

    return {
        "atspi": atspi, "cv": cv, "sweep": sweep, "e2e": e2e,
    }


# ── Main ──────────────────────────────────────────────────────────────

async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="write full results to this JSON file")
    ap.add_argument("--browser", help="force a specific browser binary")
    ap.add_argument("--keep", action="store_true", help="leave the test window open")
    args = ap.parse_args()

    browser = find_browser(args.browser)
    if not browser:
        print("ERROR: no Chromium-family browser found "
              f"(tried: {', '.join(BROWSERS)}). Install one or pass --browser.")
        return 2
    if not HTML_FILE.exists():
        print(f"ERROR: test page missing: {HTML_FILE}")
        return 2

    min_x, min_y, max_x, max_y = await monitor_bounds()
    wx = min_x + (max_x - min_x - WINDOW_W) // 2
    wy = min_y + (max_y - min_y - WINDOW_H) // 2

    print(f"Launching {browser} with the test page...")
    proc = subprocess.Popen(
        [browser, f"--app=file://{HTML_FILE.resolve()}",
         f"--window-size={WINDOW_W},{WINDOW_H}",
         "--no-first-run", "--disable-extensions", "--disable-default-apps",
         "--force-renderer-accessibility"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        win = await find_test_window()
        if not win:
            print("ERROR: test window did not appear.")
            return 1
        await position_window(win["address"], wx, wy)

        print("Benchmarking AT-SPI (oracle)...")
        atspi = await bench_atspi()

        # Build the accuracy oracle: prefer AT-SPI's exact bounds per element,
        # fall back to the controlled CSS geometry (from the actual window pos).
        win2 = await find_test_window(timeout=3) or win
        ax, ay = win2.get("at", [wx, wy])
        css = css_oracle(ax, ay)
        oracle = {
            label: (atspi[label] if atspi.get(label, {}).get("found") else css[label])
            for label, _, _ in TEST_ELEMENTS
        }

        print("Benchmarking CV backend...")
        cv = await bench_cv(oracle)
        print("Sweeping screenshot token cost...")
        sweep = await sweep_tokens()

        # End-to-end on the best available tier (AT-SPI if it found anything, else CV).
        if any(r.get("found") for r in atspi.values()):
            centers, tier = atspi, "atspi"
        elif cv.get("enabled"):
            centers, tier = cv.get("per_label", {}), "cv"
        else:
            centers, tier = {}, "none"
        print(f"Benchmarking end-to-end click ({tier})...")
        e2e = await bench_click_e2e(centers, tier)

        results = report(atspi, cv, sweep, e2e)
        if args.json:
            Path(args.json).write_text(json.dumps(results, indent=2, default=str))
            print(f"\nWrote {args.json}")
        return 0
    finally:
        if not args.keep:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

#!/usr/bin/env python3
"""Task-success harness — the macro counterpart to run_benchmark.py.

Where run_benchmark.py measures *per-operation* quality (offset/latency/tokens),
this measures whether the server actually *completes multi-step UI tasks*, and at
what cost. It runs scripted scenarios (find+click, type, wait-for-async-result)
against a controlled page that reflects every interaction into its window title,
so each step is verified deterministically via `hyprctl clients` — no OCR needed
for verification (the find tiers are still used to *locate* the targets).

Per task it reports:
  - success    : did every step's effect land (task completed correctly)?
  - steps      : round-trips (the tool calls a model would make)
  - shots      : screenshots taken to locate targets (the CV/vision work)
  - vis_tokens : vision-equivalent token cost (shots x est. screenshot tokens) —
                 what the LLM-vision tier would cost; 0 for AT-SPI.
  - time       : wall-clock.

Usage:
    HYPRLAND_MCP_VISION_BACKEND=tesseract uv run python tests/ui_benchmark/run_tasks.py
    uv run python tests/ui_benchmark/run_tasks.py --json tasks.json --browser chromium
"""

from __future__ import annotations

import argparse
import asyncio
import json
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

WINDOW_W, WINDOW_H = 800, 600
TITLE_PREFIX = "HyprMCP Task"
HTML_FILE = Path(__file__).parent / "task_target.html"
BROWSERS = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
            "brave", "brave-browser", "vivaldi"]

# Estimated Anthropic image tokens for one capture of this window (~w*h/750).
TOKENS_PER_SHOT = round(WINDOW_W * WINDOW_H / 750)

# Scenarios. Each step is verified against the window title after it runs.
TASKS = [
    {"name": "two-step click", "steps": [
        {"op": "click", "label": "SEND", "expect": "last=SEND"},
        {"op": "click", "label": "SUBMIT", "expect": "last=SUBMIT"},
    ]},
    {"name": "focus + type", "steps": [
        {"op": "click", "label": "FIELD", "expect": "last=FIELD"},
        {"op": "type", "text": "hi there", "expect": "typed=hi there"},
    ]},
    {"name": "click + async wait", "steps": [
        {"op": "click", "label": "CLICKME", "expect": ["working", "last=DONE"]},
        {"op": "wait", "expect": "last=DONE", "timeout": 5},
    ]},
]


# ── plumbing ──────────────────────────────────────────────────────────

def find_browser(override):
    if override:
        return override if shutil.which(override) else None
    return next((b for b in BROWSERS if shutil.which(b)), None)


async def monitor_bounds():
    mons = await hyprctl.query("monitors")
    return (min(m["x"] for m in mons), min(m["y"] for m in mons),
            max(m["x"] + m["width"] for m in mons), max(m["y"] + m["height"] for m in mons))


async def find_window(timeout=12.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for c in await hyprctl.query("clients"):
            if TITLE_PREFIX in c.get("title", ""):
                return c
        await asyncio.sleep(0.3)
    return None


async def get_title():
    for c in await hyprctl.query("clients"):
        if TITLE_PREFIX in c.get("title", ""):
            return c["title"]
    return ""


async def position_window(address):
    sel = hyprctl.lua_str(f"address:{address}")
    minx, miny, maxx, maxy = await monitor_bounds()
    wx = minx + (maxx - minx - WINDOW_W) // 2
    wy = miny + (maxy - miny - WINDOW_H) // 2
    await hyprctl.dispatch(f'hl.dsp.window.float({{action = "toggle", window = {sel}}})')
    await asyncio.sleep(0.1)
    await hyprctl.dispatch(f"hl.dsp.window.move({{x = {wx}, y = {wy}, window = {sel}}})")
    await asyncio.sleep(0.1)
    await hyprctl.dispatch(f"hl.dsp.window.resize({{x = {WINDOW_W}, y = {WINDOW_H}, window = {sel}}})")
    await asyncio.sleep(0.3)
    await hyprctl.dispatch(f"hl.dsp.focus({{window = {sel}}})")
    await asyncio.sleep(0.3)


def _matches(title, expect):
    opts = expect if isinstance(expect, list) else [expect]
    return any(o in title for o in opts)


async def find_center(label, counters):
    """Locate a target via AT-SPI, else the CV backend. Returns (x, y) or None."""
    try:
        m = await accessibility.find_elements(label)
        if m:
            b = m[0]["bounds"]
            return b["x"] + b["width"] // 2, b["y"] + b["height"] // 2
    except Exception:
        pass
    try:
        provider = vision.get_provider()
    except Exception:
        provider = None
    if provider is None:
        return None
    png, ox, oy = await screenshot.capture_raw(window=f"title:{TITLE_PREFIX}")
    counters["shots"] += 1
    els = vision.detect_elements(png)
    mt = vision.find_text(els, label)
    if not mt:
        return None
    e = mt[0]
    return e.x + ox + e.w // 2, e.y + oy + e.h // 2


# ── step execution ────────────────────────────────────────────────────

async def _poll_title(expect, timeout, interval=0.03):
    """Wait until the window title reflects `expect` (event-driven verification).

    Returns as soon as the effect lands instead of sleeping a fixed amount —
    so the measured time is the real time-to-effect, not a padded constant.
    """
    deadline = time.monotonic() + timeout
    title = await get_title()
    while True:
        if _matches(title, expect):
            return True, f"title={title!r}"
        if time.monotonic() >= deadline:
            return False, f"timeout; title={title!r}"
        await asyncio.sleep(interval)
        title = await get_title()


async def run_step(step, counters):
    op = step["op"]
    if op == "click":
        loc = await find_center(step["label"], counters)
        if loc is None:
            return False, f"could not locate {step['label']!r}"
        await inp.move_cursor(*loc)
        await inp.click("left")
        return await _poll_title(step["expect"], timeout=1.5)
    if op == "type":
        await inp.type_text(step["text"])
        return await _poll_title(step["expect"], timeout=1.5)
    if op == "wait":
        return await _poll_title(step["expect"], timeout=step.get("timeout", 5), interval=0.05)
    return False, f"unknown op {op!r}"


async def run_task(task):
    counters = {"shots": 0}
    t0 = time.perf_counter()
    steps = 0
    ok = True
    detail = "all steps verified"
    for step in task["steps"]:
        steps += 1
        passed, why = await run_step(step, counters)
        if not passed:
            ok = False
            detail = f"step {steps} ({step['op']}) failed: {why}"
            break
    return {
        "name": task["name"], "success": ok, "steps": steps,
        "shots": counters["shots"], "vis_tokens": counters["shots"] * TOKENS_PER_SHOT,
        "ms": round((time.perf_counter() - t0) * 1000, 1), "detail": detail,
    }


# ── report ────────────────────────────────────────────────────────────

def report(results):
    print("\n" + "=" * 78)
    print("TASK-SUCCESS HARNESS — completion / steps / cost")
    print("=" * 78)
    print(f"  {'task':<22} {'ok':>4} {'steps':>6} {'shots':>6} {'~vis_tok':>9} {'time':>8}")
    for r in results:
        print(f"  {r['name']:<22} {('YES' if r['success'] else 'NO'):>4} "
              f"{r['steps']:>6} {r['shots']:>6} {r['vis_tokens']:>9} {r['ms']:>7.0f}ms")
        if not r["success"]:
            print(f"      └─ {r['detail']}")
    n = len(results)
    succ = sum(r["success"] for r in results)
    tot_tok = sum(r["vis_tokens"] for r in results)
    print("-" * 78)
    print(f"  success rate : {succ}/{n} ({100*succ//max(n,1)}%)")
    print(f"  vis-equiv tokens : {tot_tok} total "
          f"(0 if AT-SPI is used; this run located targets via CV/vision)")
    print("=" * 78)
    return {"results": results, "success_rate": succ / n if n else 0, "vis_tokens_total": tot_tok}


# ── main ──────────────────────────────────────────────────────────────

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--browser")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    browser = find_browser(args.browser)
    if not browser:
        print(f"ERROR: no Chromium-family browser found (tried {', '.join(BROWSERS)}).")
        return 2
    if not HTML_FILE.exists():
        print(f"ERROR: task page missing: {HTML_FILE}")
        return 2

    print(f"Launching {browser} with the task page...")
    proc = subprocess.Popen(
        [browser, f"--app=file://{HTML_FILE.resolve()}", f"--window-size={WINDOW_W},{WINDOW_H}",
         "--no-first-run", "--disable-extensions", "--disable-default-apps",
         "--force-renderer-accessibility", "--user-data-dir=/tmp/hyprmcp-task-profile"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        win = await find_window()
        if not win:
            print("ERROR: task window did not appear.")
            return 1
        await position_window(win["address"])

        results = []
        for task in TASKS:
            print(f"Running task: {task['name']} ...")
            results.append(await run_task(task))

        out = report(results)
        if args.json:
            Path(args.json).write_text(json.dumps(out, indent=2))
            print(f"\nWrote {args.json}")
        return 0 if out["success_rate"] == 1 else 1
    finally:
        if not args.keep:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

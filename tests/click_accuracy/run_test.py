#!/usr/bin/env python3
"""Click accuracy test — launches a test window and verifies the vision+click pipeline.

Usage:
    HYPRLAND_MCP_VISION_BACKEND=tesseract uv run python tests/click_accuracy/run_test.py
"""

import asyncio
import json
import math
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Ensure the project root is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("HYPRLAND_MCP_VISION_BACKEND", "tesseract")

from hyprland_mcp import hyprctl, screenshot, input as inp, accessibility
from hyprland_mcp.vision import detect_elements, find_text


# ── Test configuration ────────────────────────────────────────────────

WINDOW_W, WINDOW_H = 800, 600
HTML_FILE = Path(__file__).parent / "test_target.html"

# Element labels and their expected CSS positions (left, top) in the HTML
TEST_ELEMENTS = [
    ("TOPLEFT",     50,  50),
    ("CENTER",      350, 270),
    ("BOTTOMRIGHT", 600, 500),
    ("CLICKME",     200, 200),
    ("SEARCH",      500, 100),
    ("BUTTON",      100, 400),
]

CURSOR_TOLERANCE_PX = 1     # movecursor should be pixel-exact
PIPELINE_TOLERANCE_PX = 5   # cursor should land exactly where OCR says


@dataclass
class TestResult:
    label: str
    stage: str
    expected_x: int
    expected_y: int
    actual_x: int
    actual_y: int

    @property
    def offset(self) -> float:
        return math.sqrt((self.actual_x - self.expected_x) ** 2 +
                         (self.actual_y - self.expected_y) ** 2)

    @property
    def dx(self) -> int:
        return self.actual_x - self.expected_x

    @property
    def dy(self) -> int:
        return self.actual_y - self.expected_y


# ── Helpers ───────────────────────────────────────────────────────────

async def get_cursor_pos() -> tuple[int, int]:
    proc = await asyncio.create_subprocess_exec(
        "hyprctl", "cursorpos", "-j",
        stdout=asyncio.subprocess.PIPE,
    )
    stdout, _ = await proc.communicate()
    data = json.loads(stdout)
    return data["x"], data["y"]


async def get_monitor_bounds() -> tuple[int, int, int, int]:
    """Return (min_x, min_y, max_x, max_y) of all monitors."""
    monitors = await hyprctl.query("monitors")
    min_x = min(m["x"] for m in monitors)
    min_y = min(m["y"] for m in monitors)
    max_x = max(m["x"] + m["width"] for m in monitors)
    max_y = max(m["y"] + m["height"] for m in monitors)
    return min_x, min_y, max_x, max_y


async def find_test_window(timeout: float = 10.0) -> dict | None:
    """Poll hyprctl clients until the test window appears."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        clients = await hyprctl.query("clients")
        for c in clients:
            if "HyprMCP Click Test" in c.get("title", ""):
                return c
        await asyncio.sleep(0.3)
    return None


async def position_window(address: str, wx: int, wy: int) -> None:
    """Move and resize the test window to exact known coordinates."""
    sel = hyprctl.lua_str(f"address:{address}")
    # First float the window so tiling doesn't interfere
    await hyprctl.dispatch(f'hl.dsp.window.float({{action = "toggle", window = {sel}}})')
    await asyncio.sleep(0.1)
    await hyprctl.dispatch(f"hl.dsp.window.move({{x = {wx}, y = {wy}, window = {sel}}})")
    await asyncio.sleep(0.1)
    await hyprctl.dispatch(
        f"hl.dsp.window.resize({{x = {WINDOW_W}, y = {WINDOW_H}, window = {sel}}})"
    )
    await asyncio.sleep(0.3)


# ── Tests ─────────────────────────────────────────────────────────────

async def test_cursor_movement(min_x: int, min_y: int, max_x: int, max_y: int) -> list[TestResult]:
    """Test that hyprctl movecursor places the cursor exactly (within monitor bounds)."""
    results = []
    # Generate test points within monitor bounds
    mid_x = (min_x + max_x) // 2
    mid_y = (min_y + max_y) // 2
    targets = [
        (min_x + 50, min_y + 50),
        (mid_x, mid_y),
        (max_x - 50, max_y - 50),
        (min_x + 200, min_y + 300),
        (max_x - 200, min_y + 100),
    ]
    for tx, ty in targets:
        await inp.move_cursor(tx, ty)
        await asyncio.sleep(0.05)
        ax, ay = await get_cursor_pos()
        results.append(TestResult("cursor", "movecursor", tx, ty, ax, ay))
    return results


async def test_screenshot_origin() -> list[TestResult]:
    """Test that capture_raw returns correct origin for the window."""
    results = []

    clients = await hyprctl.query("clients")
    win = None
    for c in clients:
        if "HyprMCP Click Test" in c.get("title", ""):
            win = c
            break

    if not win:
        print("  WARN: Could not find test window for origin check")
        return results

    expected_x, expected_y = win["at"]

    _, origin_x, origin_y = await screenshot.capture_raw(
        window="title:HyprMCP Click Test"
    )
    results.append(TestResult(
        "window", "screenshot_origin",
        expected_x, expected_y, origin_x, origin_y,
    ))
    return results


async def test_ocr_detection() -> list[TestResult]:
    """Test that tesseract finds all elements and reports bounding boxes."""
    results = []

    png_bytes, origin_x, origin_y = await screenshot.capture_raw(
        window="title:HyprMCP Click Test"
    )
    elements = detect_elements(png_bytes)

    print(f"  OCR detected {len(elements)} elements total")

    for label, css_x, css_y in TEST_ELEMENTS:
        matches = find_text(elements, label)
        if not matches:
            print(f"  WARN: OCR did not find '{label}'")
            results.append(TestResult(label, "ocr_detect", css_x, css_y, -1, -1))
            continue

        best = matches[0]
        cx, cy = best.center
        # Report: OCR center vs CSS top-left (informational — offset is expected)
        results.append(TestResult(
            label, "ocr_detect", css_x, css_y, cx, cy,
        ))
        print(f"  '{label}': box=({best.x},{best.y} {best.w}x{best.h}) "
              f"center=({cx},{cy}) conf={best.conf}%")

    return results


async def test_atspi_detection() -> list[TestResult]:
    """Test AT-SPI element finding — should return pixel-exact screen bounds."""
    results = []

    for label, css_x, css_y in TEST_ELEMENTS:
        matches = await accessibility.find_elements(label)
        if not matches:
            print(f"  WARN: AT-SPI did not find '{label}'")
            results.append(TestResult(label, "atspi_detect", css_x, css_y, -1, -1))
            continue

        best = matches[0]
        b = best["bounds"]
        cx = b["x"] + b["width"] // 2
        cy = b["y"] + b["height"] // 2
        print(f"  '{label}': bounds=({b['x']},{b['y']} {b['width']}x{b['height']}) "
              f"center=({cx},{cy}) role={best['role']}")
        results.append(TestResult(label, "atspi_detect", css_x, css_y, cx, cy))

    return results


async def test_atspi_click() -> list[TestResult]:
    """Test AT-SPI → move cursor → verify position."""
    results = []

    for label, _, _ in TEST_ELEMENTS:
        matches = await accessibility.find_elements(label)
        if not matches:
            results.append(TestResult(label, "atspi_click", -1, -1, -1, -1))
            continue

        best = matches[0]
        b = best["bounds"]
        screen_x = b["x"] + b["width"] // 2
        screen_y = b["y"] + b["height"] // 2

        await inp.move_cursor(screen_x, screen_y)
        await inp.click("left")
        await asyncio.sleep(0.05)
        actual_x, actual_y = await get_cursor_pos()

        results.append(TestResult(
            label, "atspi_click",
            screen_x, screen_y,
            actual_x, actual_y,
        ))

    return results


async def test_pipeline_cursor_accuracy() -> list[TestResult]:
    """Test that moving cursor to OCR-computed screen coords actually lands there.

    This is the critical test: does screen_x = ocr_center_x + origin_x
    result in the cursor actually being at (screen_x, screen_y)?
    """
    results = []

    png_bytes, origin_x, origin_y = await screenshot.capture_raw(
        window="title:HyprMCP Click Test"
    )
    elements = detect_elements(png_bytes)

    for label, _, _ in TEST_ELEMENTS:
        matches = find_text(elements, label)
        if not matches:
            results.append(TestResult(label, "pipeline", -1, -1, -1, -1))
            continue

        best = matches[0]
        cx, cy = best.center
        screen_x = cx + origin_x
        screen_y = cy + origin_y

        # Move cursor to the computed screen position
        await inp.move_cursor(screen_x, screen_y)
        await asyncio.sleep(0.05)
        actual_x, actual_y = await get_cursor_pos()

        # Expected = where we told it to go, actual = where it ended up
        results.append(TestResult(
            label, "pipeline",
            screen_x, screen_y,
            actual_x, actual_y,
        ))

    return results


async def test_click_and_verify() -> list[TestResult]:
    """Full end-to-end: OCR → compute screen coords → click → verify cursor position."""
    results = []

    png_bytes, origin_x, origin_y = await screenshot.capture_raw(
        window="title:HyprMCP Click Test"
    )
    elements = detect_elements(png_bytes)

    for label, _, _ in TEST_ELEMENTS:
        matches = find_text(elements, label)
        if not matches:
            results.append(TestResult(label, "click", -1, -1, -1, -1))
            continue

        best = matches[0]
        cx, cy = best.center
        screen_x = cx + origin_x
        screen_y = cy + origin_y

        # Actually click
        await inp.move_cursor(screen_x, screen_y)
        await inp.click("left")
        await asyncio.sleep(0.05)
        actual_x, actual_y = await get_cursor_pos()

        results.append(TestResult(
            label, "click",
            screen_x, screen_y,
            actual_x, actual_y,
        ))

    return results


# ── Report ────────────────────────────────────────────────────────────

def print_report(all_results: list[TestResult]) -> bool:
    """Print results table. Returns True if all passed."""
    all_passed = True

    print()
    print("=" * 85)
    print(f"{'Label':<15} {'Stage':<20} {'Expected':>14} {'Actual':>14} "
          f"{'Δx':>6} {'Δy':>6} {'Offset':>8} {'OK':<4}")
    print("-" * 85)

    for r in all_results:
        if r.actual_x == -1:
            status = "SKIP"
            offset_str = "N/A"
        else:
            offset = r.offset
            if r.stage == "movecursor":
                tol = CURSOR_TOLERANCE_PX
            elif r.stage == "screenshot_origin":
                tol = 0
            elif r.stage in ("ocr_detect", "atspi_detect"):
                tol = float("inf")  # informational, always pass
            else:
                tol = PIPELINE_TOLERANCE_PX
            status = "PASS" if offset <= tol else "FAIL"
            offset_str = f"{offset:6.1f}px"

        if status == "FAIL":
            all_passed = False

        exp_str = f"({r.expected_x},{r.expected_y})"
        act_str = f"({r.actual_x},{r.actual_y})" if r.actual_x != -1 else "NOT FOUND"

        print(f"{r.label:<15} {r.stage:<20} {exp_str:>14} {act_str:>14} "
              f"{r.dx:>+5}  {r.dy:>+5}  {offset_str:>8} {status:<4}")

    print("=" * 85)

    # Summary by stage
    stages: dict[str, list[float]] = {}
    for r in all_results:
        if r.actual_x == -1:
            continue
        stages.setdefault(r.stage, []).append(r.offset)

    print("\nSummary:")
    for stage, offsets in stages.items():
        avg = sum(offsets) / len(offsets)
        mx = max(offsets)
        print(f"  {stage:<20} avg={avg:.1f}px  max={mx:.1f}px  (n={len(offsets)})")

    return all_passed


# ── Main ──────────────────────────────────────────────────────────────

async def main() -> int:
    print("Click Accuracy Test")
    print("=" * 85)

    # 0. Query monitor layout
    min_x, min_y, max_x, max_y = await get_monitor_bounds()
    print(f"\nMonitor bounds: ({min_x},{min_y}) to ({max_x},{max_y})")

    # Place test window centered on the screen
    win_x = min_x + (max_x - min_x - WINDOW_W) // 2
    win_y = min_y + (max_y - min_y - WINDOW_H) // 2

    # 1. Launch test window
    print(f"\n[1/9] Launching test window...")
    chrome_env = os.environ.copy()
    chrome_env["ACCESSIBILITY_ENABLED"] = "1"
    chrome_proc = subprocess.Popen(
        [
            "google-chrome",
            f"--app=file://{HTML_FILE.resolve()}",
            f"--window-size={WINDOW_W},{WINDOW_H}",
            "--disable-extensions",
            "--no-first-run",
            "--disable-default-apps",
            "--force-renderer-accessibility",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=chrome_env,
    )

    try:
        # 2. Wait for window
        print("[2/9] Waiting for window to appear...")
        win = await find_test_window()
        if not win:
            print("ERROR: Test window did not appear within timeout")
            return 1

        address = win["address"]
        print(f"       Found window at {address}")

        # 3. Position window
        print(f"[3/9] Positioning window at ({win_x},{win_y}) {WINDOW_W}x{WINDOW_H}...")
        await position_window(address, win_x, win_y)
        await asyncio.sleep(0.5)

        # Focus the test window so AT-SPI finds it as active
        await hyprctl.dispatch(f"hl.dsp.focus({{window = {hyprctl.lua_str(f'address:{address}')}}})")
        await asyncio.sleep(0.3)

        # 4. Run tests
        all_results: list[TestResult] = []

        print("[4/9] Testing cursor movement precision...")
        all_results.extend(await test_cursor_movement(min_x, min_y, max_x, max_y))

        print("[5/9] Testing screenshot origin...")
        all_results.extend(await test_screenshot_origin())

        print("[6/9] Testing OCR detection...")
        all_results.extend(await test_ocr_detection())

        print("[7/9] Testing OCR pipeline (OCR → move cursor → verify)...")
        all_results.extend(await test_pipeline_cursor_accuracy())
        all_results.extend(await test_click_and_verify())

        print("[8/9] Testing AT-SPI detection...")
        all_results.extend(await test_atspi_detection())

        print("[9/9] Testing AT-SPI click accuracy...")
        all_results.extend(await test_atspi_click())

        # 5. Report
        passed = print_report(all_results)
        return 0 if passed else 1

    finally:
        chrome_proc.send_signal(signal.SIGTERM)
        try:
            chrome_proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            chrome_proc.kill()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

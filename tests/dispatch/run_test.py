#!/usr/bin/env python3
"""Dispatch regression test — guards against the Hyprland 0.55 Lua-dispatch break.

Hyprland 0.55 removed the legacy `hyprctl dispatch <name> <args>` syntax in favor
of Lua `hl.dsp.*` calls. The old syntax silently no-op'd (hyprctl still exits 0),
so cursor moves / focus / window ops did nothing while reporting success.

This test fails loudly if dispatch ever silently stops working again:
  1. move_cursor() must actually change the reported cursor position.
  2. hyprctl.dispatch() must RAISE on an invalid dispatcher (not swallow it).
  3. lua_str() must escape quotes/backslashes (no Hyprland needed).

Usage:
    uv run python tests/dispatch/run_test.py
    # or, if pytest is installed:  pytest tests/dispatch/run_test.py
"""

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from hyprland_mcp import hyprctl, input as inp  # noqa: E402


def _hyprland_available() -> bool:
    """True if hyprctl exists and a compositor instance answers."""
    if shutil.which("hyprctl") is None:
        return False
    try:
        r = subprocess.run(["hyprctl", "cursorpos"], capture_output=True, timeout=3)
        return r.returncode == 0
    except Exception:
        return False


def _cursorpos() -> tuple[int, int]:
    out = subprocess.run(["hyprctl", "cursorpos"], capture_output=True, text=True).stdout
    x, y = (int(v) for v in out.strip().split(","))
    return x, y


def test_lua_str_escaping() -> None:
    """lua_str must produce a valid, escaped Lua string literal (no compositor needed)."""
    assert hyprctl.lua_str("class:firefox") == '"class:firefox"'
    assert hyprctl.lua_str('say "hi"') == '"say \\"hi\\""'
    assert hyprctl.lua_str("a\\b") == '"a\\\\b"'
    print("ok  lua_str escaping")


async def _moved_to(target, tries: int = 5) -> tuple[int, int] | None:
    """Poll cursorpos right after a move; return the matching sample or None.

    Polling for an exact match (rather than a single delayed read) makes the
    check robust to a stray physical mouse event landing *after* the move, while
    still cleanly distinguishing a real move from the frozen no-op the pre-0.55
    dispatch bug produced.
    """
    for _ in range(tries):
        if _cursorpos() == target:
            return target
        await asyncio.sleep(0.02)
    return None


async def _test_move_cursor_moves() -> None:
    """move_cursor() must land the cursor on the requested coordinates.

    Run on an idle machine — continuous physical mouse input during the test can
    race the position read. (CI / headless Hyprland has no such input.)
    """
    mons = await hyprctl.query("monitors")
    m = next((x for x in mons if x.get("focused")), mons[0])
    # Pick two distinct points well inside the focused monitor.
    p1 = (m["x"] + m["width"] // 3, m["y"] + m["height"] // 3)
    p2 = (m["x"] + 2 * m["width"] // 3, m["y"] + 2 * m["height"] // 3)
    start = _cursorpos()
    try:
        for target in (p1, p2):
            await inp.move_cursor(*target)
            if await _moved_to(target) == target:
                print(f"ok  move_cursor{target} -> {target}")
                continue
            # Target never observed. Distinguish the two cases that matter:
            #   - cursor moving on its own  -> live human input, can't verify (SKIP)
            #   - cursor frozen off-target  -> the dispatch no-op bug (FAIL)
            a = _cursorpos()
            await asyncio.sleep(0.05)
            b = _cursorpos()
            if a != b:
                print(
                    f"SKIP move_cursor{target}: cursor moving on its own "
                    f"({a} -> {b}); live mouse input — run on an idle machine."
                )
                continue
            assert a == target, (
                f"move_cursor{target} left cursor frozen at {a} — dispatch no-op"
            )
            print(f"ok  move_cursor{target} -> {a}")
    finally:
        await inp.move_cursor(*start)  # restore


async def _test_invalid_dispatch_raises() -> None:
    """A bad dispatcher must raise — not silently succeed (hyprctl exits 0 on Lua error)."""
    try:
        await hyprctl.dispatch("hl.dsp.bogus.nope({})")
    except hyprctl.HyprctlError:
        print("ok  invalid dispatch raises HyprctlError")
        return
    raise AssertionError("invalid dispatch did NOT raise — error detection is broken")


def test_dispatch_against_live_hyprland() -> None:
    """Live checks; skipped (not failed) when no Hyprland instance is reachable."""
    if not _hyprland_available():
        print("SKIP  no reachable Hyprland instance")
        return
    asyncio.run(_test_move_cursor_moves())
    asyncio.run(_test_invalid_dispatch_raises())


if __name__ == "__main__":
    test_lua_str_escaping()
    test_dispatch_against_live_hyprland()
    print("\nAll dispatch regression checks passed.")

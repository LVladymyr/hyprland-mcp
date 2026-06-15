"""Hyprland MCP server — desktop automation tools for Claude."""

from __future__ import annotations

import base64
import json
import re

from mcp.server.fastmcp import FastMCP, Context, Image
from mcp import types as mcp_types

from . import hyprctl
from .errors import check_tools

mcp = FastMCP(
    "hyprland",
    instructions=(
        "Desktop automation server for Hyprland (Wayland). "
        "Provides screenshots, mouse/keyboard input, window management, "
        "and app launching. All tools wrap native Hyprland "
        "and Wayland utilities — no X11 required."
    ),
)


# ── Monitors & Workspaces ──────────────────────────────────────────────


@mcp.tool()
async def list_monitors() -> str:
    """List all connected monitors with resolution, position, and active workspace."""
    monitors = await hyprctl.query("monitors")
    lines = []
    for m in monitors:
        lines.append(
            f"- {m['name']}: {m['width']}x{m['height']}@{m['refreshRate']:.0f}Hz "
            f"at ({m['x']},{m['y']}), workspace {m['activeWorkspace']['name']}"
            f"{' [focused]' if m.get('focused') else ''}"
        )
    return "\n".join(lines)


@mcp.tool()
async def list_workspaces() -> str:
    """List all active workspaces with window counts."""
    workspaces = await hyprctl.query("workspaces")
    workspaces.sort(key=lambda w: w["id"])
    lines = []
    for w in workspaces:
        lines.append(
            f"- Workspace {w['name']} (id={w['id']}): "
            f"{w['windows']} window(s), monitor {w['monitor']}"
        )
    return "\n".join(lines)


@mcp.tool()
async def switch_workspace(workspace: str) -> str:
    """Switch to a workspace by name or number.

    Args:
        workspace: Workspace name or number (e.g. "1", "3", "special:scratchpad")
    """
    await hyprctl.dispatch(f"hl.dsp.focus({{workspace = {hyprctl.lua_str(workspace)}}})")
    return f"Switched to workspace {workspace}"


@mcp.tool()
async def get_cursor_position() -> str:
    """Get the current cursor position in absolute layout coordinates."""
    pos = await hyprctl.query("cursorpos")
    return f"Cursor at ({pos['x']}, {pos['y']})"


# ── Window Management ──────────────────────────────────────────────────


@mcp.tool()
async def list_windows(workspace: int | None = None, monitor: str | None = None) -> str:
    """List all open windows with class, title, size, and position.

    Args:
        workspace: Filter to a specific workspace number
        monitor: Filter to a specific monitor name
    """
    clients = await hyprctl.query("clients")
    if workspace is not None:
        clients = [c for c in clients if c["workspace"]["id"] == workspace]
    if monitor is not None:
        clients = [c for c in clients if c["monitor"] == monitor]
    if not clients:
        return "No windows found matching the filter."
    lines = []
    for c in clients:
        focused = " [focused]" if c.get("focusHistoryID") == 0 else ""
        lines.append(
            f"- [{c['class']}] \"{c['title']}\" — "
            f"{c['size'][0]}x{c['size'][1]} at ({c['at'][0]},{c['at'][1]}), "
            f"workspace {c['workspace']['name']}{focused}"
        )
    return "\n".join(lines)


@mcp.tool()
async def get_active_window() -> str:
    """Get details about the currently focused window."""
    w = await hyprctl.query("activewindow")
    if not w or not w.get("class"):
        return "No window is currently focused."
    return (
        f"Active window: [{w['class']}] \"{w['title']}\"\n"
        f"Size: {w['size'][0]}x{w['size'][1]}, Position: ({w['at'][0]},{w['at'][1]})\n"
        f"Workspace: {w['workspace']['name']}, Monitor: {w['monitor']}\n"
        f"Floating: {w['floating']}, Fullscreen: {w['fullscreen']}"
    )


@mcp.tool()
async def focus_window(target: str) -> str:
    """Focus a window by class or title.

    Args:
        target: Window selector — "class:firefox", "title:My Document", etc.
    """
    await hyprctl.dispatch(f"hl.dsp.focus({{window = {hyprctl.lua_str(target)}}})")
    return f"Focused window matching '{target}'"


@mcp.tool()
async def close_window(target: str | None = None) -> str:
    """Close a window (sends WM_CLOSE — apps can show save dialogs).

    Args:
        target: Window selector (e.g. "class:firefox"). If omitted, closes the active window.
    """
    if target:
        await hyprctl.dispatch(f"hl.dsp.window.close({{window = {hyprctl.lua_str(target)}}})")
    else:
        await hyprctl.dispatch("hl.dsp.window.close()")
    return f"Closed window{f' matching {target!r}' if target else ' (active)'}"


@mcp.tool()
async def move_window(
    target: str | None = None,
    x: int | None = None,
    y: int | None = None,
    workspace: str | None = None,
) -> str:
    """Move a window to a position or workspace.

    Args:
        target: Window selector. If omitted, moves the active window.
        x: Target X position in pixels
        y: Target Y position in pixels
        workspace: Target workspace name/number to move the window to
    """
    results = []
    win = f", window = {hyprctl.lua_str(target)}" if target else ""
    if x is not None and y is not None:
        await hyprctl.dispatch(f"hl.dsp.window.move({{x = {int(x)}, y = {int(y)}{win}}})")
        results.append(f"Moved to ({x},{y})")
    if workspace is not None:
        await hyprctl.dispatch(
            f"hl.dsp.window.move({{workspace = {hyprctl.lua_str(workspace)}{win}}})"
        )
        results.append(f"Moved to workspace {workspace}")
    if not results:
        return "No position or workspace specified — nothing to do."
    return "; ".join(results)


@mcp.tool()
async def resize_window(
    width: int,
    height: int,
    target: str | None = None,
) -> str:
    """Resize a window to exact pixel dimensions.

    Args:
        width: Target width in pixels
        height: Target height in pixels
        target: Window selector. If omitted, resizes the active window.
    """
    win = f", window = {hyprctl.lua_str(target)}" if target else ""
    await hyprctl.dispatch(f"hl.dsp.window.resize({{x = {int(width)}, y = {int(height)}{win}}})")
    return f"Resized to {width}x{height}"


@mcp.tool()
async def toggle_fullscreen(mode: str = "fullscreen") -> str:
    """Toggle fullscreen for the active window.

    Args:
        mode: "fullscreen" for real fullscreen, "maximize" for maximized (keeps bar)
    """
    lua_mode = "fullscreen" if mode == "fullscreen" else "maximized"
    await hyprctl.dispatch(f'hl.dsp.window.fullscreen({{mode = "{lua_mode}"}})')
    return f"Toggled {mode}"


@mcp.tool()
async def toggle_floating(target: str | None = None) -> str:
    """Toggle floating mode for a window.

    Args:
        target: Window selector. If omitted, toggles the active window.
    """
    win = f", window = {hyprctl.lua_str(target)}" if target else ""
    await hyprctl.dispatch(f'hl.dsp.window.float({{action = "toggle"{win}}})')
    return f"Toggled floating{f' for {target}' if target else ''}"


# ── Input: Mouse ───────────────────────────────────────────────────────


@mcp.tool()
async def mouse_move(x: int, y: int) -> str:
    """Move the mouse cursor to absolute layout coordinates.

    Uses Hyprland's native movecursor — pixel-accurate, no acceleration issues.

    Args:
        x: Target X coordinate
        y: Target Y coordinate
    """
    from . import input as inp
    await inp.move_cursor(x, y)
    return f"Moved cursor to ({x}, {y})"


@mcp.tool()
async def mouse_click(
    button: str = "left",
    x: int | None = None,
    y: int | None = None,
    double: bool = False,
) -> str:
    """Click the mouse at a position (or current position if no coordinates given).

    Args:
        button: "left", "right", or "middle"
        x: X coordinate to click at (optional — clicks at current position if omitted)
        y: Y coordinate to click at (optional)
        double: Whether to double-click
    """
    from . import input as inp
    if x is not None and y is not None:
        await inp.move_cursor(x, y)
    await inp.click(button, double=double)
    pos = f" at ({x},{y})" if x is not None and y is not None else ""
    kind = "Double-clicked" if double else "Clicked"
    return f"{kind} {button}{pos}"


@mcp.tool()
async def mouse_scroll(
    direction: str = "down",
    amount: int = 3,
    x: int | None = None,
    y: int | None = None,
) -> str:
    """Scroll the mouse wheel.

    Args:
        direction: "up" or "down"
        amount: Number of scroll steps (default 3)
        x: X coordinate to scroll at (optional)
        y: Y coordinate to scroll at (optional)
    """
    from . import input as inp
    if x is not None and y is not None:
        await inp.move_cursor(x, y)
    await inp.scroll(direction, amount)
    pos = f" at ({x},{y})" if x is not None and y is not None else ""
    return f"Scrolled {direction} {amount} steps{pos}"


@mcp.tool()
async def mouse_drag(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    button: str = "left",
) -> str:
    """Drag from one position to another.

    Args:
        start_x: Starting X coordinate
        start_y: Starting Y coordinate
        end_x: Ending X coordinate
        end_y: Ending Y coordinate
        button: Mouse button to hold during drag ("left", "right", "middle")
    """
    from . import input as inp
    await inp.drag(start_x, start_y, end_x, end_y, button)
    return f"Dragged {button} from ({start_x},{start_y}) to ({end_x},{end_y})"


# ── Input: Keyboard ────────────────────────────────────────────────────


@mcp.tool()
async def type_text(text: str, delay_ms: int = 0) -> str:
    """Type text as if from a keyboard.

    Args:
        text: The text to type
        delay_ms: Delay between keystrokes in milliseconds (0 = instant)
    """
    from . import input as inp
    await inp.type_text(text, delay_ms=delay_ms)
    return f"Typed {len(text)} characters"


@mcp.tool()
async def key_press(keys: str, target: str | None = None) -> str:
    """Press a key combination.

    Uses Hyprland's native sendshortcut — can target specific windows without focusing them.

    Args:
        keys: Key combo string like "ctrl+c", "alt+F4", "super+1", "Return"
        target: Optional window selector to send the key to (e.g. "class:firefox").
                If omitted, sends to the active window.
    """
    from . import input as inp
    await inp.key_press(keys, target=target)
    return f"Pressed {keys}{f' on {target}' if target else ''}"


# ── Screenshot ─────────────────────────────────────────────────────────


@mcp.tool()
async def screenshot(
    monitor: str | None = None,
    window: str | None = None,
    region: str | None = None,
    max_width: int = 1024,
    quality: int = 60,
    include_cursor: bool = False,
) -> list:
    """Take a screenshot and return it as an inline image with coordinate mapping.

    Returns the image AND a coordinate mapping guide so you can convert image
    pixel positions to absolute screen coordinates for mouse tools.

    Supports three capture modes:
    - Full desktop/monitor (default): overview at reduced resolution
    - Window: capture a specific window by class/title
    - Region: capture a specific rectangle at higher resolution

    Args:
        monitor: Capture a specific monitor (e.g. "DP-1"). Default: all monitors.
        window: Capture a specific window by selector (e.g. "class:firefox")
        region: Capture a region as "X,Y WxH" (e.g. "100,200 800x600")
        max_width: Maximum output width in pixels (default 1024, lower = smaller output)
        quality: JPEG quality 1-100 (default 60, lower = smaller output)
        include_cursor: Whether to include the cursor in the screenshot
    """
    from . import screenshot as ss
    image, coord_info = await ss.take_screenshot(
        monitor=monitor,
        window=window,
        region=region,
        max_width=max_width,
        quality=quality,
        include_cursor=include_cursor,
    )
    return [image, coord_info]


# ── OCR & Smart Actions ────────────────────────────────────────────────


async def _auto_scope_capture(
    monitor: str | None,
    window: str | None,
    region: str | None,
    scope: str = "auto",
) -> tuple[bytes, int, int]:
    """Capture screenshot, auto-scoping to the active window if no scope specified.

    When scope is "auto" and no monitor/window/region is given, captures just
    the active window for better accuracy. Use scope="full" for entire desktop.
    """
    from . import screenshot as ss

    if scope == "full" and not (monitor or window or region):
        return await ss.capture_raw()

    if monitor or window or region:
        return await ss.capture_raw(monitor=monitor, window=window, region=region)

    # Auto-scope to active window
    active = await hyprctl.query("activewindow")
    if active and active.get("class"):
        x, y = active["at"]
        w, h = active["size"]
        return await ss.capture_raw(region=f"{x},{y} {w}x{h}")

    # No active window — fall back to full desktop
    return await ss.capture_raw()


def _get_vision_provider():
    """Get the configured CV backend, or None if using LLM vision (default)."""
    from . import vision
    return vision.get_provider()


async def _llm_find_element(
    ctx: Context,
    png_bytes: bytes,
    target: str,
    origin_x: int,
    origin_y: int,
) -> list[dict]:
    """Use the LLM's own vision to find an element on a screenshot.

    Sends the image to the LLM via create_message() and asks it to locate
    the target text or UI element, returning pixel coordinates in the original image space.
    """
    from PIL import Image as PILImage
    import io

    img = PILImage.open(io.BytesIO(png_bytes))
    native_w, native_h = img.width, img.height

    image_data = base64.standard_b64encode(png_bytes).decode("utf-8")

    result = await ctx.session.create_message(
        messages=[
            mcp_types.SamplingMessage(
                role="user",
                content=[
                    mcp_types.ImageContent(
                        type="image",
                        data=image_data,
                        mimeType="image/png",
                    ),
                    mcp_types.TextContent(
                        type="text",
                        text=(
                            f"Find ALL occurrences of \"{target}\" (which could be text, an icon, or a UI element) in this "
                            f"{native_w}x{native_h} screenshot. For each occurrence, "
                            f"return the center (x, y) coordinates in image pixels.\n\n"
                            f"Respond ONLY with a JSON array. Each element must have:\n"
                            f"  {{\"text\": \"description or text\", \"x\": <center_x>, \"y\": <center_y>}}\n\n"
                            f"If the element is not found, respond with: []\n"
                            f"Coordinates must be in image pixel space (0-{native_w} for x, "
                            f"0-{native_h} for y)."
                        ),
                    ),
                ],
            )
        ],
        max_tokens=1024,
        system_prompt=(
            "You are a precise UI element locator. You analyze screenshots and return "
            "exact pixel coordinates of text elements. Always respond with valid JSON only, "
            "no markdown fences, no explanation."
        ),
    )

    # Parse LLM response
    if isinstance(result.content, list):
        text_parts = [
            block.text for block in result.content
            if isinstance(block, mcp_types.TextContent)
        ]
        response_text = "\n".join(text_parts)
    else:
        response_text = result.content.text

    # Strip markdown fences if present
    response_text = response_text.strip()
    response_text = re.sub(r"^```(?:json)?\s*", "", response_text)
    response_text = re.sub(r"\s*```$", "", response_text)

    try:
        matches = json.loads(response_text)
    except json.JSONDecodeError:
        return []

    if not isinstance(matches, list):
        return []

    # Validate and convert image coordinates to screen coordinates
    valid = []
    for m in matches:
        if not isinstance(m, dict):
            continue
        x, y = m.get("x"), m.get("y")
        if not (isinstance(x, (int, float)) and isinstance(y, (int, float))):
            continue
        if 0 <= x < native_w and 0 <= y < native_h:
            m["screen_x"] = int(x) + origin_x
            m["screen_y"] = int(y) + origin_y
            valid.append(m)

    return valid


async def _cv_find_element(
    png_bytes: bytes,
    target: str,
    origin_x: int,
    origin_y: int,
) -> list[dict]:
    """Use a local CV backend to find an element or text on a screenshot."""
    from . import vision

    elements = vision.detect_elements(png_bytes)
    matches = vision.find_text(elements, target)

    return [
        {
            "text": m.text,
            "x": m.x + m.w // 2,
            "y": m.y + m.h // 2,
            "screen_x": m.x + origin_x + m.w // 2,
            "screen_y": m.y + origin_y + m.h // 2,
            "conf": m.conf,
            "box": {"x": m.x + origin_x, "y": m.y + origin_y, "w": m.w, "h": m.h},
        }
        for m in matches
    ]


async def _atspi_activate(target: str, occurrence: int) -> dict | None:
    """Invoke an element's own AT-SPI action; None if unavailable/no match."""
    from . import accessibility

    try:
        return await accessibility.activate_element(target, occurrence)
    except Exception:
        return None


async def _atspi_find_element(target: str) -> list[dict]:
    """Try to find element via AT-SPI2 accessibility tree.

    Returns matches in the same format as _cv_find_element / _llm_find_element.
    Returns empty list if AT-SPI is unavailable or no matches found.
    """
    from . import accessibility

    results = await accessibility.find_elements(target)
    matches = []
    for r in results:
        b = r["bounds"]
        cx = b["x"] + b["width"] // 2
        cy = b["y"] + b["height"] // 2
        label = r["text"] or r["role"]
        matches.append({
            "text": label,
            "screen_x": cx,
            "screen_y": cy,
            "box": {"x": b["x"], "y": b["y"], "w": b["width"], "h": b["height"]},
            "conf": 100,
        })
    return matches


async def _cv_extract_text(png_bytes: bytes) -> str:
    """Use a local CV backend to extract all text from a screenshot."""
    from . import vision
    return vision.extract_text(png_bytes)


@mcp.tool()
async def click_element(
    target: str,
    ctx: Context,
    button: str = "left",
    double: bool = False,
    monitor: str | None = None,
    window: str | None = None,
    region: str | None = None,
    occurrence: int = 1,
    scope: str = "auto",
) -> str:
    """Find text or UI element on screen and click it — screenshot + vision + click in one call.

    By default uses the LLM's own vision to locate the target. Optionally, set
    HYPRLAND_MCP_VISION_BACKEND env var for a local CV backend (tesseract, omniparser, etc.).
    OmniParser can find semantic UI elements (like "cart icon" or "settings button"),
    while Tesseract is strictly for text.

    Args:
        target: Text or element description to find and click (case-insensitive)
        button: Mouse button ("left", "right", "middle")
        double: Whether to double-click
        monitor: Limit search to a specific monitor
        window: Limit search to a specific window (e.g. "class:discord")
        region: Limit search to a region "X,Y WxH"
        occurrence: Which match to click if multiple found (1 = first/best, 2 = second, etc.)
        scope: "auto" (default) searches the active window. "full" searches entire desktop.
    """
    from . import input as inp

    # For a plain left click, prefer invoking the element's own accessibility
    # action — more reliable than a synthesized pointer click (works for
    # scrolled/occluded widgets, no coordinate rounding). Right/middle/double
    # need a real pointer event, so they skip this and use the coordinate path.
    if button == "left" and not double:
        acted = await _atspi_activate(target, occurrence)
        if acted is not None:
            return (
                f"Activated '{acted['text']}' ({acted['role']}) "
                f"via AT-SPI {acted['action']!r}"
            )

    # Try AT-SPI first (fast, pixel-exact screen coordinates)
    matches = await _atspi_find_element(target)

    # Fall back to vision if AT-SPI found nothing
    if not matches:
        png_bytes, origin_x, origin_y = await _auto_scope_capture(
            monitor, window, region, scope,
        )

        provider = _get_vision_provider()
        if provider is not None:
            matches = await _cv_find_element(png_bytes, target, origin_x, origin_y)
        else:
            matches = await _llm_find_element(ctx, png_bytes, target, origin_x, origin_y)

    if not matches:
        return f"Could not find '{target}' on screen."

    if occurrence > len(matches):
        return (
            f"Only found {len(matches)} match(es) for '{target}', "
            f"but occurrence={occurrence} requested."
        )

    match = matches[occurrence - 1]
    screen_x = match["screen_x"]
    screen_y = match["screen_y"]

    await inp.move_cursor(screen_x, screen_y)
    await inp.click(button, double=double)

    kind = "Double-clicked" if double else "Clicked"
    conf = f" [conf: {match['conf']}%]" if "conf" in match else ""
    return f"{kind} '{match['text']}' at ({screen_x}, {screen_y}){conf}"


@mcp.tool()
async def find_on_screen(
    ctx: Context,
    target: str | None = None,
    monitor: str | None = None,
    window: str | None = None,
    region: str | None = None,
    max_width: int = 1024,
    quality: int = 60,
    scope: str = "auto",
) -> list | str:
    """Take a screenshot with optional text/element detection.

    By default uses the LLM's own vision. Optionally, set
    HYPRLAND_MCP_VISION_BACKEND env var for a local CV backend.
    OmniParser can detect semantic UI elements (icons, buttons).

    When target is given, finds all occurrences and returns their screen coordinates.
    When target is omitted, returns the screenshot image plus all detected text/elements.

    Args:
        target: Text or UI element to search for (case-insensitive). If omitted, returns all text.
        monitor: Capture a specific monitor
        window: Capture a specific window (e.g. "class:discord")
        region: Capture a region as "X,Y WxH"
        max_width: Maximum output width for the image (default 1024)
        quality: JPEG quality for the image (default 60)
        scope: "auto" (default) captures the active window. "full" captures entire desktop.
    """
    from . import screenshot as ss

    png_bytes, origin_x, origin_y = await _auto_scope_capture(
        monitor, window, region, scope,
    )

    provider = _get_vision_provider()

    if target:
        # Search mode — try AT-SPI first, fall back to vision
        matches = await _atspi_find_element(target)

        if not matches:
            if provider is not None:
                matches = await _cv_find_element(png_bytes, target, origin_x, origin_y)
            else:
                matches = await _llm_find_element(ctx, png_bytes, target, origin_x, origin_y)

        if not matches:
            return f"Text '{target}' not found on screen."

        lines = [f"Found {len(matches)} match(es) for '{target}':"]
        for m in matches:
            conf = f", conf: {m['conf']}%" if "conf" in m else ""
            box = f", box: {m['box']['x']},{m['box']['y']} {m['box']['w']}x{m['box']['h']}" if "box" in m else ""
            lines.append(
                f"- \"{m['text']}\" at screen ({m['screen_x']}, {m['screen_y']})"
                f"{box}{conf}"
            )
        return "\n".join(lines)

    # Full text extraction mode
    image, _ = ss.resize_and_compress(png_bytes, max_width=max_width, quality=quality)

    if provider is not None:
        text = await _cv_extract_text(png_bytes)
        return [image, f"Detected text:\n{text}"]

    # No CV backend — return just the image for the LLM to read visually
    return [image, "No CV backend configured — use your vision to read the screenshot."]


@mcp.tool()
async def wait_for_element(
    target: str,
    ctx: Context,
    timeout_seconds: float = 10.0,
    poll_interval: float = 1.0,
    monitor: str | None = None,
    window: str | None = None,
    region: str | None = None,
    scope: str = "auto",
) -> str:
    """Wait until a text/UI element appears on screen, then return its location.

    Polls the same tiered finder as click_element (AT-SPI → CV backend → LLM
    vision) until the target is found or the timeout elapses. Use this between
    steps of a flow — e.g. after clicking, wait for the resulting dialog before
    acting on it — instead of guessing how long to sleep.

    NOTE on cost: AT-SPI and local CV backends are cheap to poll. With the
    default LLM-vision finder, every poll is a sampling round-trip — keep
    timeout_seconds modest and poll_interval ≥ 1s to bound the cost.

    Args:
        target: Text or UI element to wait for (case-insensitive).
        timeout_seconds: Maximum time to wait (default 10).
        poll_interval: Seconds between checks (default 1.0).
        monitor: Limit search to a specific monitor.
        window: Limit search to a specific window (e.g. "class:discord").
        region: Limit search to a region "X,Y WxH".
        scope: "auto" (active window, default) or "full" (entire desktop).
    """
    import asyncio
    import time

    deadline = time.monotonic() + max(0.0, timeout_seconds)
    attempts = 0

    while True:
        attempts += 1

        matches = await _atspi_find_element(target)
        if not matches:
            png_bytes, origin_x, origin_y = await _auto_scope_capture(
                monitor, window, region, scope,
            )
            provider = _get_vision_provider()
            if provider is not None:
                matches = await _cv_find_element(png_bytes, target, origin_x, origin_y)
            else:
                matches = await _llm_find_element(ctx, png_bytes, target, origin_x, origin_y)

        if matches:
            m = matches[0]
            return (
                f"'{target}' appeared after {attempts} check(s) at screen "
                f"({m['screen_x']}, {m['screen_y']})."
            )

        if time.monotonic() >= deadline:
            return (
                f"'{target}' did not appear within {timeout_seconds:g}s "
                f"({attempts} check(s))."
            )

        await asyncio.sleep(poll_interval)


# ── Accessibility ─────────────────────────────────────────────────────


@mcp.tool()
async def get_window_structure(
    max_depth: int = 5,
    include_bounds: bool = True,
    include_actions: bool = False,
) -> str:
    """Get the UI element tree of the active window via AT-SPI2 accessibility.

    Returns JSON with a stable `index`, role, name, states, and screen bounds for
    each UI element. Useful for understanding window layout and finding
    interactive elements. Pass an element's `index` to `click_element_index` (with
    the same `max_depth`) to click it without re-describing it.

    Args:
        max_depth: Maximum tree depth to traverse (default 5, max 15).
        include_bounds: Include screen coordinate bounds for each element (default True).
        include_actions: Include available actions for each element (default False).
    """
    import json

    from . import accessibility

    result = await accessibility.get_window_structure(
        max_depth=max_depth,
        include_bounds=include_bounds,
        include_actions=include_actions,
    )
    return json.dumps(result, indent=2)


@mcp.tool()
async def click_element_index(
    index: int,
    button: str = "left",
    double: bool = False,
    max_depth: int = 5,
) -> str:
    """Click an element by its `index` from a get_window_structure snapshot.

    Resolves the index back to the element's screen bounds and clicks its center.
    Indices are stable only for the current window state — re-run
    get_window_structure (with the same max_depth) if the UI has changed.

    Args:
        index: The element index from a get_window_structure result.
        button: Mouse button ("left", "right", "middle").
        double: Whether to double-click.
        max_depth: Must match the max_depth used for get_window_structure (default 5).
    """
    from . import accessibility, input as inp

    node = await accessibility.find_by_index(index, max_depth=max_depth)
    if node is None:
        return (
            f"No element with index {index}. Re-run get_window_structure "
            f"(indices are valid only for the current window snapshot, and "
            f"max_depth must match)."
        )
    bounds = node.get("bounds")
    if not bounds:
        label = node.get("name") or node.get("role")
        return f"Element [{index}] '{label}' has no screen bounds to click."

    cx = bounds["x"] + bounds["width"] // 2
    cy = bounds["y"] + bounds["height"] // 2
    await inp.move_cursor(cx, cy)
    await inp.click(button, double=double)

    label = node.get("name") or node.get("role")
    kind = "Double-clicked" if double else "Clicked"
    return f"{kind} element [{index}] '{label}' at ({cx}, {cy})"


# ── Diagnostics ───────────────────────────────────────────────────────


@mcp.tool()
async def doctor(ctx: Context) -> str:
    """Check that the server's environment is healthy and report any problems.

    Actively probes every precondition (not just whether binaries exist):
    system tools, Hyprland reachability/version, that dispatch actually takes
    effect, ydotool's uinput access, the AT-SPI2 accessibility bus, the
    configured vision backend, and MCP sampling support. Returns a per-check
    ok/warn/fail report with remediation hints. Run this first when tools
    "succeed" but nothing happens on screen.
    """
    from . import diagnostics

    overall, checks = await diagnostics.run_diagnostics(ctx)
    return diagnostics.format_report(overall, checks)


# ── Entry Point ────────────────────────────────────────────────────────


def main():
    import asyncio
    import sys

    from . import diagnostics

    # Fast startup checks: surface a broken environment (esp. the silent
    # dispatch failure mode) on stderr instead of failing invisibly mid-task.
    try:
        checks = asyncio.run(diagnostics.startup_checks())
        problems = [c for c in checks if c.status != diagnostics.OK]
        if problems:
            print("hyprland-mcp: startup checks found issues:", file=sys.stderr)
            for c in problems:
                print(f"  [{c.status}] {c.name}: {c.detail}", file=sys.stderr)
                if c.hint:
                    print(f"      → {c.hint}", file=sys.stderr)
            print("  Run the 'doctor' tool for a full report.", file=sys.stderr)
    except Exception as e:
        print(f"hyprland-mcp: startup checks skipped ({e})", file=sys.stderr)

    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

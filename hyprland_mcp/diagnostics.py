"""Readiness diagnostics for the doctor tool.

Every check is *active* — it exercises the real code path rather than just
checking that a binary exists — because the failure modes this server hits are
silent (e.g. a dispatch that errors but still exits 0, a present `ydotool` whose
daemon can't reach `/dev/uinput`, an AT-SPI bus that isn't running).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from . import errors, hyprctl

OK = "ok"
WARN = "warn"
FAIL = "fail"

_SYMBOL = {OK: "✓", WARN: "!", FAIL: "✗"}


@dataclass(slots=True)
class Check:
    name: str
    status: str
    detail: str
    hint: str = ""


async def _check_tools() -> Check:
    avail = errors.check_tools()
    missing = [t for t, ok in avail.items() if not ok]
    if not missing:
        return Check("system tools", OK, f"all present: {', '.join(avail)}")
    return Check(
        "system tools", FAIL, f"missing: {', '.join(missing)}",
        "Install via your package manager (see README requirements).",
    )


async def _check_hyprland() -> Check:
    try:
        ver = await hyprctl.query("version")
    except Exception as e:
        return Check(
            "hyprland", FAIL, f"hyprctl not responding: {e}",
            "Is Hyprland running and HYPRLAND_INSTANCE_SIGNATURE set in this env?",
        )
    tag = ver.get("tag", "?") if isinstance(ver, dict) else "?"
    return Check("hyprland", OK, f"reachable, version {tag}")


async def _check_dispatch() -> Check:
    """The 0.55 regression guard: a dispatch must actually take, not silently no-op."""
    try:
        pos = await hyprctl.query("cursorpos")
        x, y = pos["x"], pos["y"]
    except Exception as e:
        return Check("dispatch", WARN, f"could not read cursorpos to test: {e}")
    try:
        # No-op move (same coords) — exercises the dispatch path without side effects.
        await hyprctl.dispatch(f"hl.dsp.cursor.move({{x = {int(x)}, y = {int(y)}}})")
    except errors.HyprctlError as e:
        return Check(
            "dispatch", FAIL, f"dispatch failed: {e}",
            "Hyprland 0.55+ requires the hl.dsp.* Lua API; the server emits it. "
            "If this fails, the Hyprland API may have changed again.",
        )
    return Check("dispatch", OK, "hl.dsp.cursor.move round-trip succeeded")


async def _check_input() -> Check:
    dev = "/dev/uinput"
    try:
        from . import ydotoold
        running = ydotoold._is_running()
    except Exception:
        running = False

    # A running daemon already has the access it needs — input works regardless
    # of whether *this* process can write to uinput directly.
    if running:
        return Check("input (uinput)", OK, "ydotoold running; input available")

    if not os.path.exists(dev):
        return Check(
            "input (uinput)", FAIL, f"ydotoold not running and {dev} does not exist",
            "Load the uinput kernel module (e.g. `modprobe uinput`).",
        )
    if os.access(dev, os.W_OK):
        return Check(
            "input (uinput)", OK, f"{dev} writable; ydotoold will auto-start on first action",
        )
    return Check(
        "input (uinput)", WARN,
        f"ydotoold not running and {dev} not writable by this user",
        "ydotoold may run separately (then input still works). If clicks fail, "
        "add your user to the 'input' group and re-login.",
    )


async def _atspi_is_enabled() -> bool | None:
    """Read org.a11y.Status.IsEnabled from the session bus (None if unknown)."""
    try:
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        try:
            intro = await bus.introspect("org.a11y.Bus", "/org/a11y/bus")
            obj = bus.get_proxy_object("org.a11y.Bus", "/org/a11y/bus", intro)
            props = obj.get_interface("org.freedesktop.DBus.Properties")
            val = await asyncio.wait_for(
                props.call_get("org.a11y.Status", "IsEnabled"), timeout=2.0
            )
            return bool(getattr(val, "value", val))
        finally:
            bus.disconnect()
    except Exception:
        return None


async def _check_atspi() -> Check:
    """Probe whether AT-SPI is actually *usable* — not just whether the bus is up.

    "Bus reachable" is necessary but not sufficient: if NO_AT_BRIDGE is set or
    accessibility is globally disabled, apps never register and element-finding
    silently falls back to vision. This check distinguishes those cases.
    """
    no_bridge = os.environ.get("NO_AT_BRIDGE", "") in ("1", "true", "TRUE")

    try:
        from . import accessibility
        bus = await accessibility._get_atspi_bus()
    except errors.AccessibilityError as e:
        return Check(
            "at-spi2", WARN, f"bus unavailable: {e}",
            "Element-finding falls back to vision. Enable at-spi2-core to use it "
            "(NixOS: services.gnome.at-spi2-core.enable).",
        )
    except Exception as e:
        return Check("at-spi2", WARN, f"probe error: {e}")

    try:
        try:
            n_apps = len(await accessibility._get_registry_children(bus))
        except Exception:
            n_apps = None
    finally:
        bus.disconnect()

    enabled = await _atspi_is_enabled()

    if no_bridge or enabled is False:
        causes = []
        if no_bridge:
            causes.append("NO_AT_BRIDGE is set (disables the in-app AT-SPI bridge)")
        if enabled is False:
            causes.append("accessibility is disabled (org.a11y.Status.IsEnabled=false)")
        apps = f"; {n_apps} app(s) registered" if n_apps is not None else ""
        return Check(
            "at-spi2", WARN,
            "bus reachable but NOT usable — " + "; ".join(causes) + apps,
            "Element-finding falls back to vision. To enable the exact/free AT-SPI "
            "tier: unset NO_AT_BRIDGE and enable accessibility (toolkit-accessibility "
            "/ org.a11y.Status IsEnabled=true), then relaunch apps.",
        )

    detail = "accessibility bus reachable"
    if n_apps is not None:
        detail += f"; {n_apps} app(s) registered"
        if n_apps == 0:
            detail += " (none open right now)"
    return Check("at-spi2", OK, detail)


async def _check_vision() -> Check:
    backend = os.environ.get("HYPRLAND_MCP_VISION_BACKEND", "")
    if not backend:
        return Check("vision backend", OK, "none configured — using LLM vision (default)")
    try:
        from . import vision
        provider = vision.get_provider()
    except Exception as e:
        return Check(
            "vision backend", FAIL, f"backend {backend!r} failed to load: {e}",
            "Check HYPRLAND_MCP_VISION_BACKEND and that its extra is installed "
            "(e.g. pip install 'hyprland-mcp[omniparser]').",
        )
    name = getattr(provider, "name", backend)
    return Check("vision backend", OK, f"loaded: {name}")


async def _check_sampling(ctx) -> Check:
    """Whether the MCP client supports sampling (needed for the LLM-vision fallback)."""
    if ctx is None:
        return Check("mcp sampling", WARN, "no context provided")
    try:
        from mcp import types as mcp_types
        cap = mcp_types.ClientCapabilities(sampling=mcp_types.SamplingCapability())
        supported = ctx.session.check_client_capability(cap)
    except Exception as e:
        return Check("mcp sampling", WARN, f"could not determine ({e})")
    if supported:
        return Check("mcp sampling", OK, "client supports sampling (LLM vision works)")
    return Check(
        "mcp sampling", WARN, "client does not advertise sampling",
        "The default LLM-vision fallback needs sampling; set a local "
        "HYPRLAND_MCP_VISION_BACKEND or use a sampling-capable client.",
    )


async def startup_checks() -> list[Check]:
    """Fast subset run at server startup to fail loud, not silent.

    Includes only quick, critical checks: tools, Hyprland reachability, the
    dispatch round-trip (the 0.55 silent-failure mode), and the cheap vision
    config name-check. Excludes the AT-SPI connect (can block up to the D-Bus
    timeout and is non-critical — vision is the fallback) and MCP sampling (no
    client session exists yet at startup). Run `doctor` for the full report.
    """
    from . import vision

    checks = [
        await _check_tools(),
        await _check_hyprland(),
        await _check_dispatch(),
    ]
    err = vision.validate_backend_config()
    checks.append(Check("vision config", FAIL if err else OK, err or "ok"))
    return checks


async def run_diagnostics(ctx=None) -> tuple[str, list[Check]]:
    """Run all checks. Returns (overall_status, checks)."""
    checks = [
        await _check_tools(),
        await _check_hyprland(),
        await _check_dispatch(),
        await _check_input(),
        await _check_atspi(),
        await _check_vision(),
        await _check_sampling(ctx),
    ]
    if any(c.status == FAIL for c in checks):
        overall = FAIL
    elif any(c.status == WARN for c in checks):
        overall = WARN
    else:
        overall = OK
    return overall, checks


def format_report(overall: str, checks: list[Check]) -> str:
    lines = [f"hyprland-mcp doctor — overall: {_SYMBOL[overall]} {overall.upper()}", ""]
    for c in checks:
        lines.append(f"  {_SYMBOL[c.status]} {c.name}: {c.detail}")
        if c.hint and c.status != OK:
            lines.append(f"      → {c.hint}")
    return "\n".join(lines)

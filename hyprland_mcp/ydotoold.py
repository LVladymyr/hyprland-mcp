"""Manage the ydotoold daemon lifecycle.

ydotool requires its daemon (ydotoold) to be running for mouse events
to reach Wayland via uinput.  This module auto-starts the daemon on
first use and restarts it if it crashes mid-session.
"""

import asyncio
import subprocess

from .errors import InputError, require_tool

_lock: asyncio.Lock | None = None
_process: asyncio.subprocess.Process | None = None


def _get_lock() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


def _is_running() -> bool:
    """Check whether any ydotoold instance is alive."""
    global _process
    if _process is not None and _process.returncode is None:
        return True
    result = subprocess.run(
        ["pgrep", "-x", "ydotoold"],
        capture_output=True,
    )
    return result.returncode == 0


async def ensure_running() -> None:
    """Ensure ydotoold is running, starting it if necessary."""
    if _is_running():
        return

    async with _get_lock():
        # Double-check after acquiring lock
        if _is_running():
            return
        await _start()


async def _start() -> None:
    """Start ydotoold and wait for it to initialise."""
    global _process
    require_tool("ydotoold")

    _process = await asyncio.create_subprocess_exec(
        "ydotoold",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )

    # Poll for up to 2 s until the daemon is responsive
    for _ in range(40):
        await asyncio.sleep(0.05)
        if _process.returncode is not None:
            _, stderr = await _process.communicate()
            msg = stderr.decode().strip() if stderr else "unknown error"
            raise InputError(
                f"ydotoold failed to start: {msg}. "
                "Ensure your user has access to /dev/uinput "
                "(e.g. add user to the 'input' group)."
            )
        if _is_running():
            return

    raise InputError("ydotoold did not become ready within 2 seconds.")

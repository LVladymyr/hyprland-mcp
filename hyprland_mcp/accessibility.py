"""AT-SPI2 accessibility tree access via D-Bus."""

import asyncio

from dbus_fast import BusType, Variant
from dbus_fast.aio import MessageBus

from . import hyprctl
from .errors import AccessibilityError

# Cache D-Bus introspection results per (bus_name, path). Without this, every
# property read and method call re-runs bus.introspect() — a full round-trip —
# so walking a real app's tree (4-5 calls per node, hundreds of nodes) cost
# thousands of introspects and several seconds. Introspection XML is a stable
# schema, so caching the parsed result and rebuilding the (local, cheap) proxy
# per call removes the round-trips while staying correct across connections.
_introspection_cache: dict = {}
_INTROSPECTION_CACHE_CAP = 4096


async def _get_proxy(bus, bus_name: str, path: str):
    """Return a proxy for (bus_name, path), reusing cached introspection XML."""
    key = (bus_name, path)
    introspection = _introspection_cache.get(key)
    if introspection is None:
        introspection = await bus.introspect(bus_name, path)
        if len(_introspection_cache) >= _INTROSPECTION_CACHE_CAP:
            _introspection_cache.clear()
        _introspection_cache[key] = introspection
    return bus.get_proxy_object(bus_name, path, introspection)

# AT-SPI2 state bits → human-readable names (from at-spi2-core enum)
_STATE_NAMES = {
    0: "invalid",
    1: "active",
    2: "armed",
    3: "busy",
    4: "checked",
    5: "collapsed",
    6: "defunct",
    7: "editable",
    8: "enabled",
    9: "expandable",
    10: "expanded",
    11: "focusable",
    12: "focused",
    13: "has_tooltip",
    14: "horizontal",
    15: "iconified",
    16: "modal",
    17: "multi_line",
    18: "multiselectable",
    19: "opaque",
    20: "pressed",
    21: "resizable",
    22: "selectable",
    23: "selected",
    24: "sensitive",
    25: "showing",
    26: "single_line",
    27: "stale",
    28: "transient",
    29: "vertical",
    30: "visible",
    31: "manages_descendants",
    32: "indeterminate",
    33: "required",
    34: "truncated",
    35: "animated",
    36: "invalid_entry",
    37: "supports_autocompletion",
    38: "selectable_text",
    39: "is_default",
    40: "visited",
    41: "checkable",
    42: "has_popup",
    43: "read_only",
}

_ATSPI_IFACE = "org.a11y.atspi.Accessible"
_ATSPI_COMPONENT = "org.a11y.atspi.Component"
_ATSPI_ACTION = "org.a11y.atspi.Action"
_ATSPI_APP = "org.a11y.atspi.Application"
_DBUS_PROPS = "org.freedesktop.DBus.Properties"

_MAX_DEPTH_CAP = 15
_MAX_NODES_CAP = 500
_DBUS_TIMEOUT = 3.0


def _decode_states(state_array: list[int]) -> list[str]:
    """Decode AT-SPI2 state bitfield (two uint32) into list of state names."""
    states = []
    for word_idx, word in enumerate(state_array):
        for bit in range(32):
            if word & (1 << bit):
                state_id = word_idx * 32 + bit
                name = _STATE_NAMES.get(state_id)
                if name:
                    states.append(name)
    return states


async def _get_atspi_bus() -> MessageBus:
    """Connect to the AT-SPI2 accessibility bus."""
    try:
        session_bus = await MessageBus(bus_type=BusType.SESSION).connect()
    except Exception as e:
        raise AccessibilityError(f"Cannot connect to session D-Bus: {e}") from e

    try:
        introspection = await session_bus.introspect("org.a11y.Bus", "/org/a11y/bus")
        proxy = session_bus.get_proxy_object("org.a11y.Bus", "/org/a11y/bus", introspection)
        iface = proxy.get_interface("org.a11y.Bus")
        address = await asyncio.wait_for(iface.call_get_address(), timeout=_DBUS_TIMEOUT)
    except Exception as e:
        session_bus.disconnect()
        raise AccessibilityError(
            f"AT-SPI2 bus not available. Ensure at-spi2-core is running. "
            f"On NixOS: services.gnome.at-spi2-core.enable = true; — {e}"
        ) from e

    session_bus.disconnect()

    try:
        a11y_bus = await MessageBus(bus_address=address).connect()
    except Exception as e:
        raise AccessibilityError(f"Cannot connect to AT-SPI2 bus at {address}: {e}") from e

    return a11y_bus


async def _get_property(bus, bus_name, path, iface, prop_name):
    """Get a single D-Bus property.

    Tries org.freedesktop.DBus.Properties first, then falls back to reading
    the property directly from the interface (needed for Chrome/Chromium which
    doesn't expose DBus.Properties).
    """
    proxy = await _get_proxy(bus, bus_name, path)
    try:
        props = proxy.get_interface(_DBUS_PROPS)
        result = await asyncio.wait_for(
            props.call_get(iface, prop_name), timeout=_DBUS_TIMEOUT
        )
        return result.value if isinstance(result, Variant) else result
    except Exception:
        # Fallback: read property directly from the interface
        iface_obj = proxy.get_interface(iface)
        # dbus-fast maps property "Name" to get_name(), "Description" to get_description(), etc.
        getter = getattr(iface_obj, f"get_{prop_name.lower()}", None)
        if getter is None:
            raise
        return await asyncio.wait_for(getter(), timeout=_DBUS_TIMEOUT)


async def _call_method(bus, bus_name, path, iface_name, method, *args):
    """Call a D-Bus method on an interface."""
    proxy = await _get_proxy(bus, bus_name, path)
    iface = proxy.get_interface(iface_name)
    fn = getattr(iface, f"call_{method}")
    return await asyncio.wait_for(fn(*args), timeout=_DBUS_TIMEOUT)


async def _get_registry_children(bus) -> list[tuple[str, str]]:
    """Get all top-level AT-SPI2 application roots from the registry."""
    return await _call_method(
        bus,
        "org.a11y.atspi.Registry",
        "/org/a11y/atspi/accessible/root",
        _ATSPI_IFACE,
        "get_children",
    )


async def _find_app_by_pid(bus, target_pid: int) -> tuple[str, str] | None:
    """Find an AT-SPI2 application root by PID."""
    children = await _get_registry_children(bus)

    # Collect all parent PIDs for fallback matching
    target_pids = {target_pid}
    try:
        pid = target_pid
        for _ in range(5):
            with open(f"/proc/{pid}/status") as f:
                for line in f:
                    if line.startswith("PPid:"):
                        pid = int(line.split()[1])
                        if pid > 1:
                            target_pids.add(pid)
                        break
                else:
                    break
    except (FileNotFoundError, ValueError, PermissionError):
        pass

    for bus_name, obj_path in children:
        try:
            app_pid = await _call_method(
                bus, bus_name, obj_path, _ATSPI_IFACE, "get_process_id"
            )
            if app_pid in target_pids:
                return (bus_name, obj_path)
        except Exception:
            continue

    return None


async def _find_app_by_title(bus, window_title: str) -> tuple[str, str] | None:
    """Find an AT-SPI2 application by searching for a frame/window child matching the title."""
    children = await _get_registry_children(bus)
    title_lower = window_title.lower()

    for bus_name, obj_path in children:
        try:
            # Check immediate children (frames/windows) for title match
            app_children = await _call_method(
                bus, bus_name, obj_path, _ATSPI_IFACE, "get_children"
            )
            for child_bus, child_path in app_children:
                try:
                    role = await _call_method(
                        bus, child_bus, child_path, _ATSPI_IFACE, "get_role_name"
                    )
                    if role not in ("frame", "window", "dialog"):
                        continue
                    introspection = await bus.introspect(child_bus, child_path)
                    proxy = bus.get_proxy_object(child_bus, child_path, introspection)
                    acc = proxy.get_interface(_ATSPI_IFACE)
                    name = await asyncio.wait_for(acc.get_name(), timeout=_DBUS_TIMEOUT)
                    if name and title_lower in name.lower():
                        # Return the frame/window node (not the app root)
                        return (child_bus, child_path)
                except Exception:
                    continue
        except Exception:
            continue

    return None


async def _walk_tree(
    bus,
    bus_name: str,
    path: str,
    max_depth: int,
    current_depth: int,
    node_counter: list[int],
    include_bounds: bool,
    include_actions: bool,
) -> dict | None:
    """Recursively walk the accessibility tree."""
    if node_counter[0] >= _MAX_NODES_CAP:
        return None

    node_counter[0] += 1
    node_index = node_counter[0]

    try:
        role_name = await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_role_name")
    except Exception:
        role_name = "unknown"

    try:
        name = await _get_property(bus, bus_name, path, _ATSPI_IFACE, "Name")
    except Exception:
        name = ""

    try:
        description = await _get_property(bus, bus_name, path, _ATSPI_IFACE, "Description")
    except Exception:
        description = ""

    try:
        state_array = await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_state")
        states = _decode_states(state_array)
    except Exception:
        states = []

    node: dict = {
        "index": node_index,
        "role": role_name,
        "name": name,
    }
    if description:
        node["description"] = description
    node["states"] = states

    if include_bounds:
        try:
            extents = await _call_method(
                bus, bus_name, path, _ATSPI_COMPONENT, "get_extents", 0  # screen coords
            )
            node["bounds"] = {
                "x": extents[0], "y": extents[1],
                "width": extents[2], "height": extents[3],
            }
        except Exception:
            pass

    if include_actions:
        try:
            n_actions = await _call_method(
                bus, bus_name, path, _ATSPI_ACTION, "get_n_actions"
            )
            actions = []
            for i in range(n_actions):
                action_name = await _call_method(
                    bus, bus_name, path, _ATSPI_ACTION, "get_action_name", i
                )
                actions.append(action_name)
            if actions:
                node["actions"] = actions
        except Exception:
            pass

    if current_depth < max_depth:
        try:
            children = await _call_method(
                bus, bus_name, path, _ATSPI_IFACE, "get_children"
            )
            child_nodes = []
            for child_bus, child_path in children:
                if node_counter[0] >= _MAX_NODES_CAP:
                    break
                child = await _walk_tree(
                    bus, child_bus, child_path,
                    max_depth, current_depth + 1, node_counter,
                    include_bounds, include_actions,
                )
                if child is not None:
                    child_nodes.append(child)
            node["children"] = child_nodes
        except Exception:
            node["children"] = []
    else:
        try:
            child_count = await _call_method(
                bus, bus_name, path, _ATSPI_IFACE, "get_child_count"
            )
            if child_count > 0:
                node["children_truncated"] = child_count
        except Exception:
            pass

    return node


async def _search_tree(
    bus,
    bus_name: str,
    path: str,
    target: str,
    max_depth: int,
    current_depth: int,
    node_counter: list[int],
    results: list[dict],
) -> None:
    """Walk the accessibility tree collecting elements that match target."""
    if node_counter[0] >= _MAX_NODES_CAP:
        return

    node_counter[0] += 1

    try:
        role_name = await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_role_name")
    except Exception:
        role_name = "unknown"

    try:
        name = await _get_property(bus, bus_name, path, _ATSPI_IFACE, "Name")
    except Exception:
        name = ""

    # Check if this node matches the target by name only
    # (matching by role causes false positives — e.g. searching "button" matches every button)
    matched = bool(name and target in name.lower())

    if matched:
        # Only include elements that are visible and have bounds
        try:
            state_array = await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_state")
            states = _decode_states(state_array)
        except Exception:
            states = []

        if "visible" in states and "showing" in states:
            try:
                extents = await _call_method(
                    bus, bus_name, path, _ATSPI_COMPONENT, "get_extents", 0,
                )
                x, y, w, h = extents[0], extents[1], extents[2], extents[3]
                if w > 0 and h > 0:
                    results.append({
                        "text": name,
                        "role": role_name,
                        "bounds": {"x": x, "y": y, "width": w, "height": h},
                        "depth": current_depth,
                    })
            except Exception:
                pass

    # Recurse into children
    if current_depth < max_depth:
        try:
            children = await _call_method(
                bus, bus_name, path, _ATSPI_IFACE, "get_children"
            )
            for child_bus, child_path in children:
                if node_counter[0] >= _MAX_NODES_CAP:
                    break
                await _search_tree(
                    bus, child_bus, child_path,
                    target, max_depth, current_depth + 1,
                    node_counter, results,
                )
        except Exception:
            pass


async def find_elements(target: str, max_depth: int = 10) -> list[dict]:
    """Find UI elements by name in the active window's accessibility tree.

    Returns list of matches with screen-coordinate bounds, sorted by tree depth
    (shallowest first). Each match: {"text", "role", "bounds": {x, y, width, height}, "depth"}.
    Returns empty list if AT-SPI is unavailable or no matches found.
    """
    max_depth = min(max(1, max_depth), _MAX_DEPTH_CAP)
    target_lower = target.lower()

    window_info = await hyprctl.query("activewindow")
    if not window_info or not window_info.get("pid"):
        return []

    pid = window_info["pid"]

    try:
        bus = await _get_atspi_bus()
    except AccessibilityError:
        return []

    try:
        # Try PID match first, fall back to title match (e.g. Chrome)
        app_ref = await _find_app_by_pid(bus, pid)
        if app_ref is None:
            window_title = window_info.get("title", "")
            if window_title:
                app_ref = await _find_app_by_title(bus, window_title)
        if app_ref is None:
            return []

        bus_name, obj_path = app_ref
        node_counter = [0]
        results: list[dict] = []

        await _search_tree(
            bus, bus_name, obj_path,
            target_lower, max_depth, 0,
            node_counter, results,
        )

        # Some apps (Chrome/Chromium) report window-relative coordinates instead
        # of screen coordinates from get_extents(0). Detect this by checking if
        # all element bounds fall within (0, 0, win_w, win_h) but the window is
        # positioned elsewhere, then add the window offset.
        if results:
            win_x, win_y = window_info.get("at", [0, 0])
            win_w, win_h = window_info.get("size", [0, 0])
            all_relative = all(
                r["bounds"]["x"] < win_w and r["bounds"]["y"] < win_h
                for r in results
            )
            window_offset = win_x > 50 or win_y > 50
            if all_relative and window_offset:
                for r in results:
                    r["bounds"]["x"] += win_x
                    r["bounds"]["y"] += win_y

        # Sort by depth (shallower = more likely the intended element)
        results.sort(key=lambda r: r["depth"])
        return results
    finally:
        bus.disconnect()


async def _search_actionable(
    bus,
    bus_name: str,
    path: str,
    target: str,
    max_depth: int,
    current_depth: int,
    node_counter: list[int],
    results: list[dict],
) -> None:
    """Collect visible elements matching target that expose an AT-SPI action."""
    if node_counter[0] >= _MAX_NODES_CAP:
        return
    node_counter[0] += 1

    try:
        role_name = await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_role_name")
    except Exception:
        role_name = "unknown"

    try:
        name = await _get_property(bus, bus_name, path, _ATSPI_IFACE, "Name")
    except Exception:
        name = ""

    if name and target in name.lower():
        try:
            states = _decode_states(
                await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_state")
            )
        except Exception:
            states = []
        if "visible" in states and "showing" in states:
            try:
                n_actions = await _call_method(
                    bus, bus_name, path, _ATSPI_ACTION, "get_n_actions"
                )
            except Exception:
                n_actions = 0
            if n_actions and n_actions > 0:
                results.append({
                    "bus": bus_name, "path": path,
                    "text": name, "role": role_name, "depth": current_depth,
                })

    if current_depth < max_depth:
        try:
            children = await _call_method(bus, bus_name, path, _ATSPI_IFACE, "get_children")
            for child_bus, child_path in children:
                if node_counter[0] >= _MAX_NODES_CAP:
                    break
                await _search_actionable(
                    bus, child_bus, child_path,
                    target, max_depth, current_depth + 1, node_counter, results,
                )
        except Exception:
            pass


async def activate_element(
    target: str, occurrence: int = 1, max_depth: int = 10
) -> dict | None:
    """Invoke the default AT-SPI action of a matching element (e.g. press a button).

    Finds the occurrence-th (1-based, shallowest-first) visible element in the
    active window whose name contains `target` AND exposes an action, then calls
    its action 0. This is more reliable than a synthesized pointer click: it
    works for scrolled/partially-occluded widgets and needs no coordinates.

    Returns {"text", "role", "action"} on success, or None if AT-SPI is
    unavailable, no actionable match is found, or occurrence is out of range.
    """
    max_depth = min(max(1, max_depth), _MAX_DEPTH_CAP)
    target_lower = target.lower()

    window_info = await hyprctl.query("activewindow")
    if not window_info or not window_info.get("pid"):
        return None

    try:
        bus = await _get_atspi_bus()
    except AccessibilityError:
        return None

    try:
        app_ref = await _find_app_by_pid(bus, window_info["pid"])
        if app_ref is None:
            title = window_info.get("title", "")
            if title:
                app_ref = await _find_app_by_title(bus, title)
        if app_ref is None:
            return None

        bus_name, obj_path = app_ref
        node_counter = [0]
        results: list[dict] = []
        await _search_actionable(
            bus, bus_name, obj_path, target_lower, max_depth, 0, node_counter, results,
        )
        if not results or occurrence > len(results):
            return None

        results.sort(key=lambda r: r["depth"])
        chosen = results[occurrence - 1]

        try:
            action_name = await _call_method(
                bus, chosen["bus"], chosen["path"], _ATSPI_ACTION, "get_action_name", 0
            )
        except Exception:
            action_name = "default action"

        await _call_method(
            bus, chosen["bus"], chosen["path"], _ATSPI_ACTION, "do_action", 0
        )
        return {"text": chosen["text"], "role": chosen["role"], "action": action_name}
    finally:
        bus.disconnect()


async def get_window_structure(
    max_depth: int = 5,
    include_bounds: bool = True,
    include_actions: bool = False,
) -> dict:
    """Get the UI element tree of the active window via AT-SPI2.

    Returns a dict with window info, element tree, and metadata.
    """
    max_depth = min(max(1, max_depth), _MAX_DEPTH_CAP)

    # Get active window info from Hyprland
    window_info = await hyprctl.query("activewindow")
    if not window_info or not window_info.get("pid"):
        raise AccessibilityError("No active window found.")

    pid = window_info["pid"]
    window_class = window_info.get("class", "")
    window_title = window_info.get("title", "")

    # Connect to AT-SPI2 bus
    bus = await _get_atspi_bus()

    try:
        # Find the application by PID, fall back to title match
        app_ref = await _find_app_by_pid(bus, pid)
        if app_ref is None and window_title:
            app_ref = await _find_app_by_title(bus, window_title)
        if app_ref is None:
            raise AccessibilityError(
                f"Window (class={window_class!r}, pid={pid}) not found in AT-SPI2. "
                f"The application may not support accessibility."
            )

        bus_name, obj_path = app_ref

        # Walk the tree
        node_counter = [0]
        tree = await _walk_tree(
            bus, bus_name, obj_path,
            max_depth, 0, node_counter,
            include_bounds, include_actions,
        )

        return {
            "window": {
                "class": window_class,
                "title": window_title,
                "pid": pid,
            },
            "tree": tree,
            "metadata": {
                "depth_limit": max_depth,
                "total_nodes": node_counter[0],
                "truncated": node_counter[0] >= _MAX_NODES_CAP,
            },
        }
    finally:
        bus.disconnect()


async def find_by_index(index: int, max_depth: int = 5) -> dict | None:
    """Resolve a node `index` from a get_window_structure snapshot back to its node.

    Re-walks the active window's tree (same DFS order, so `index` is stable as
    long as the UI hasn't changed) and returns the node dict — including its
    screen `bounds` — or None if no node has that index. Must use the same
    `max_depth` as the get_window_structure call that produced the index.
    """
    result = await get_window_structure(max_depth=max_depth, include_bounds=True)
    stack = [result.get("tree")]
    while stack:
        node = stack.pop()
        if not node:
            continue
        if node.get("index") == index:
            return node
        stack.extend(node.get("children", []))
    return None

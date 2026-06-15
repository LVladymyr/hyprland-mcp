# Enabling AT-SPI2 on NixOS — agent runbook

**Goal:** make the AT-SPI element tier of hyprland-mcp work, so apps expose their
accessibility trees and `find_elements` / `get_window_structure` /
`click_element` return real elements instead of silently falling back to the
vision/CV tier.

**Audience:** an agent editing the host's NixOS / home-manager configuration.
These changes are in the *host config repo*, **not** in hyprland-mcp.

**Root cause this fixes** (verified on the target host): the AT-SPI daemons run
and the bus is reachable, but apps never register because
- `NO_AT_BRIDGE=1` is set in the session env (disables the in-app AT-SPI bridge), and
- `org.a11y.Status.IsEnabled = false` (accessibility globally off, so toolkits skip a11y).

Option names below were confirmed against current nixpkgs:
`services.gnome.at-spi2-core.enable` (boolean — it is *not* a GNOME desktop, just
namespaced), `programs.dconf.enable`, and home-manager `dconf.settings`.

---

## Step 0 — Diagnose (confirm before changing anything)

```bash
env | grep NO_AT_BRIDGE
# BROKEN if it prints: NO_AT_BRIDGE=1

busctl --user get-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled
# BROKEN if it prints: b false
```

Optional, if hyprland-mcp is available: run its `doctor` tool — the `at-spi2`
line will say *"bus reachable but NOT usable — NO_AT_BRIDGE is set …"*.

## Step 1 — Locate the config and find NO_AT_BRIDGE

Find the NixOS/home-manager config (e.g. `/etc/nixos`, `~/nixos`,
`~/.config/home-manager`, or a flake repo), then:

```bash
grep -rn "NO_AT_BRIDGE" <config-dir>
```

It is usually in one of: `home.sessionVariables`, `environment.sessionVariables`,
`environment.variables`, or a Hyprland env line
(`wayland.windowManager.hyprland.settings.env = [ "NO_AT_BRIDGE,1" ]` or an
`env = NO_AT_BRIDGE,1` line in `hyprland.conf`).

## Step 2 — Remove NO_AT_BRIDGE

Delete the entry entirely (do not set it to `0` — remove it). Examples:

```nix
# home.sessionVariables — DELETE the NO_AT_BRIDGE line:
home.sessionVariables = {
-  NO_AT_BRIDGE = "1";
   # …keep the rest…
};

# or a Hyprland env list — DELETE the entry:
wayland.windowManager.hyprland.settings.env = [
-  "NO_AT_BRIDGE,1"
   # …keep the rest…
];
```

## Step 3 — Enable the AT-SPI service and dconf (NixOS module)

```nix
# configuration.nix (or a NixOS module)
services.gnome.at-spi2-core.enable = true;  # provides org.a11y.Bus + registry
programs.dconf.enable = true;               # required to persist the a11y toggle
```

## Step 4 — Turn accessibility on globally (the IsEnabled flag)

The flag `org.a11y.Status.IsEnabled` is derived from the
`org/gnome/desktop/interface/toolkit-accessibility` dconf key. Set it
declaratively in **home-manager**:

```nix
# home.nix
dconf.settings."org/gnome/desktop/interface".toolkit-accessibility = true;
```

(If the host doesn't use home-manager's dconf, set it once imperatively instead:
`dconf write /org/gnome/desktop/interface/toolkit-accessibility true`.)

Qt apps usually pick this up automatically; if a specific Qt app still doesn't
expose a tree, also add `QT_ACCESSIBILITY = "1"` to `home.sessionVariables`.

## Step 5 — Apply and re-login

```bash
# whichever applies to the host:
sudo nixos-rebuild switch            # or:  --flake <path>#<host>
home-manager switch                  # if home-manager is standalone
```

**Log out and back in** (or restart the Hyprland session). This is required —
`NO_AT_BRIDGE` / session variables are read once at session start, and apps read
the a11y flag at launch.

## Step 6 — Verify

```bash
# new shell after re-login:
env | grep NO_AT_BRIDGE        # -> empty
busctl --user get-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled
# -> b true
```

Then launch a GTK/Chromium app and confirm element discovery works — either via
the hyprland-mcp `doctor` tool (`at-spi2` line should be OK with
"N app(s) registered") or the benchmark:

```bash
uv run python tests/ui_benchmark/run_benchmark.py
# AT-SPI rows should now populate (oracle = atspi), not 0/6
```

## Step 7 — Rollback

Revert the config edits and rebuild, or temporarily re-add `NO_AT_BRIDGE=1` to
the session env and re-login.

---

## Notes
- `services.gnome.at-spi2-core` does **not** install a GNOME session/desktop — the
  name is just where the option lives. It's a small D-Bus daemon.
- There is no lighter cross-toolkit alternative to AT-SPI2, and no
  Wayland/Hyprland-native accessibility protocol — this is the only path to the
  free/exact element tier. Without it, hyprland-mcp relies on the vision/CV tier.
- A temporary, session-only enable (no rebuild) for testing:
  `busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true`
  — but apps launched with `NO_AT_BRIDGE=1` still won't bridge, so the env fix +
  re-login is what actually makes it stick.

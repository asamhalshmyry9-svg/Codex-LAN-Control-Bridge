---
name: gugu-computer-use
description: Control any Windows computer joined to Codex LAN Bridge without relying on the native Computer Use login session. Use when Codex needs to inspect screens, enumerate or activate windows, click, move or scroll the mouse, send keys, type text, keep a target temporarily available during a remote-control plan, or manage the bridge's persistent no-auto-lock/no-auto-sleep setting on the host, self, or any peer.
---

# GuGu Computer Use

Use `scripts/gugu_computer.py` as the only desktop-control entry point. It talks to the target computer through that machine's local Codex LAN Bridge routing graph.

## Start a control plan

1. Run `targets` and select an explicit target ID. Never rely on `default` when multiple devices are online.
2. Acquire a temporary availability lease before the first inspection or action:

```powershell
python scripts/gugu_computer.py availability --target <id> acquire --owner <task-id> --ttl 1800
```

3. List matching windows, then capture the target before acting:

```powershell
python scripts/gugu_computer.py windows --target <id> --title "Starsector|远行星号"
python scripts/gugu_computer.py screenshot --target <id> --hwnd <hwnd> --out C:\Users\Administrator\.codex\tmp\target.jpg
```

4. Inspect the local screenshot with the image-viewing tool. Use window-relative coordinates by supplying the same `--hwnd`; this survives window movement.
5. Capture again after any consequential action and verify visible state.
6. Release the named lease when the plan ends. Desktop actions also renew an automatic 10-minute fail-safe lease, so an interrupted agent does not leave the guard active forever.

```powershell
python scripts/gugu_computer.py availability --target <id> release --owner <task-id>
```

## Desktop commands

- `targets`: list all routed computers.
- `capabilities --target <id>`: inspect desktop availability and virtual-screen bounds.
- `windows --target <id> [--title <regex>]`: enumerate top-level windows and HWNDs.
- `screenshot --target <id> --out <path> [--hwnd <n>]`: capture the virtual desktop or a window. Prefer JPEG for bridge latency; use PNG for pixel-sensitive UI.
- `activate --target <id> --hwnd <n>`: restore and foreground a window.
- `mouse --target <id> --action move|click|double_click|down|up|scroll|hscroll --x <n> --y <n> [--hwnd <n>]`: send pointer input. Coordinates with HWND are client-relative.
- `key --target <id> --keys "ctrl+shift+s" [--action press|down|up]`: send physical key input suitable for games.
- `type --target <id> --text <value>`: send Unicode text. Use `key` for game movement or shortcuts.
- `batch --target <id> --file <json>`: execute up to 64 input actions with bounded pauses in one bridge round trip.
- `availability --target <id> status|acquire|release|persistent-on|persistent-off`: inspect or control the no-auto-lock/no-auto-sleep guard.

## Availability guard

- Temporary leases and persistent mode prevent idle-triggered locking and sleep by maintaining Windows execution state and the user-idle timer.
- They do not unlock Windows, do not bypass credentials, and do not block deliberate `Win+L`, Start-menu sleep, or the physical power button.
- A human may enable persistent mode in the bridge GUI under `设置 → 保持远程可用（防自动锁屏和睡眠）`.
- Set persistent mode through the bridge only when the user explicitly requests it. Temporary mode is the default for every Codex remote-control plan.
- The display may be physically switched off. Windows may keep its display output logically active while the guard runs.

## Reliability rules

- Treat a locked, logged-out, disconnected, UAC-secure, or sleeping target as unavailable; report that a human must restore an interactive session. Do not attempt credential entry.
- Prefer foreground/window capture for games. `PrintWindow` can return stale or black pixels for some GPU surfaces; retry with `--screen-copy` after foregrounding the window.
- Use `batch` for held keys and short timing-sensitive sequences. Always release keys explicitly if an action is interrupted.
- If a target request returns HTTP 502, rerun `targets`. Retry once only if the same target remains present.
- Keep persistent applications and games in visible foreground windows. Closing the physical monitor is safe; minimizing or locking Windows can prevent GPU applications from rendering.

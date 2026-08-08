---
name: gugu-computer-use
description: Control any Windows computer joined to Codex LAN Bridge without relying on native Computer Use. Use when Codex must inspect Windows screens, identify or activate application windows, click, scroll, send keys, type text, keep a target temporarily available, or validate desktop-control support on the bridge host, current machine, or a peer.
---

# GuGu Computer Use

Use `scripts/gugu_computer.py` as the only desktop-control entry point.

## Start a control plan

1. Run `targets`, then use `request_origin` and `is_current_machine` to identify the machine running Codex. Treat `peer` and `role` as bridge-topology fields; `peer: 本机` means the bridge host, not necessarily the current Codex PC.
2. Run `identify --target <id>` before the first action. Select the target by `client_id` plus hostname/display name. Do not control the current PC indirectly through another machine or through a remote-desktop window when that PC is itself an online target.
3. Acquire a named temporary availability lease.
4. Find the application by process and title, then capture the exact HWND before acting.

```powershell
python scripts/gugu_computer.py targets
python scripts/gugu_computer.py identify --target <id>
python scripts/gugu_computer.py availability --target <id> acquire --owner <task-id> --ttl 1800
python scripts/gugu_computer.py windows --target <id> --process "chrome\.exe$" --title "ChatGPT|Chrome"
python scripts/gugu_computer.py screenshot --target <id> --hwnd <hwnd> --client --out C:\Users\Administrator\.codex\tmp\target.jpg
```

5. Inspect the screenshot. For pointer actions, pass image-pixel coordinates through the generated sidecar instead of calculating source-screen scaling yourself:

```powershell
python scripts/gugu_computer.py map-point --screenshot C:\Users\Administrator\.codex\tmp\target.jpg --x <image-x> --y <image-y>
python scripts/gugu_computer.py mouse --target <id> --action click --from-screenshot C:\Users\Administrator\.codex\tmp\target.jpg --x <image-x> --y <image-y>
```

6. Capture again after every consequential action. Re-run `windows` when focus, minimization, title, PID, or HWND may have changed.
7. Release the named lease when the plan ends.

```powershell
python scripts/gugu_computer.py availability --target <id> release --owner <task-id>
```

## Identity and window rules

- Trust `request_origin.client_id` and `is_current_machine`, not `peer: 本机`, to identify the current PC.
- Match applications with `--process` whenever possible. Electron apps and Chrome can share `Chrome_WidgetWin_1`; titles such as `ChatGPT` can also belong to Codex overlays.
- Verify `process_name`, `process_path`, title, rectangle, minimization, and a captured image before sending input.
- Prefer direct control of an online target. Treat VNC, RDP, UU Remote, Parsec, and similar windows as viewports, not as the identity of the machine shown inside them.

## Screenshot coordinates

- The screenshot file has a `.json` sidecar containing target ID, HWND, source rectangle, output dimensions, and coordinate mapping.
- The output image may be downscaled by `--max-width`; image pixels are not source-screen pixels.
- Use `--hwnd --client` for UI actions. This makes the screenshot and HWND mouse coordinates share the same client-area origin.
- Use `mouse --from-screenshot` for clicks, movement, and scroll placement. It validates the target and maps image pixels deterministically.
- For a non-client HWND or full-desktop capture, the mapper converts image pixels to absolute virtual-screen coordinates and omits HWND.
- File format follows `.jpg`, `.jpeg`, or `.png`. An explicit conflicting `--format` is rejected.

## Commands

- `targets`: list routed machines and annotate the current API caller.
- `identify --target <id>`: show the current machine and selected target together.
- `capabilities --target <id>`: inspect desktop availability and virtual-screen bounds.
- `windows --target <id> [--process <regex>] [--title <regex>]`: enumerate HWNDs with process identity.
- `screenshot --target <id> --out <path> [--hwnd <n>] [--client]`: capture a desktop or window and write coordinate metadata. HWND captures temporarily set the window topmost by default, wait for repaint, then restore its original topmost state; use `--no-topmost` only when preserving the current Z-order matters more than occlusion-free capture.
- `map-point --screenshot <path> --x <n> --y <n>`: preview image-to-input coordinate mapping.
- `activate --target <id> --hwnd <n>`: restore and foreground a window.
- `mouse`, `key`, `type`: send input; use `--activate` only after verifying the HWND.
- `batch --target <id> --file <json>`: execute up to 64 bounded actions.
- `availability --target <id> status|acquire|release|persistent-on|persistent-off`: control the availability guard.

## Reliability rules

- Treat a locked, logged-out, disconnected, UAC-secure, or sleeping target as unavailable. Do not attempt credential entry.
- Treat `PrintWindow` output as untrusted until visually checked; retry GPU surfaces with `--screen-copy` after foregrounding.
- Keep automatic temporary topmost enabled for HWND screenshots. It avoids capturing overlapping windows without stealing keyboard focus or leaving the target permanently topmost.
- If a target request returns HTTP 502, rerun `targets`; retry once only while the exact target remains online.
- If `activate` reports `GetCurrentThreadId` missing, the target bridge predates the Win32 activation fix. Stop desktop input on that target and report that its bridge must be updated.
- A successful API response does not prove the image is current or nonblank. Validate captures visually.
- Use `batch` for held keys and timing-sensitive sequences, and explicitly release held keys after interruption.

## Availability guard

- `requested` reports whether persistent mode or any lease requests protection; `active` reports whether Windows accepted it.
- Temporary leases and persistent mode prevent idle locking/sleep without bypassing deliberate lock, sleep, credentials, or the power button.
- Enable persistent mode only when the user explicitly requests it. Temporary named leases are the default.

## Bridge-wide validation

When asked whether desktop control works on every joined computer, validate every target returned by `targets`: acquire a short lease, run `identify`, `capabilities`, and `windows`, capture and visually inspect a distinct desktop image, then release the lease. Report per-target results; do not infer fleet-wide support from one node.

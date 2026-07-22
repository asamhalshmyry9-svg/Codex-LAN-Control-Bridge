---
name: codex-lan-bridge
description: Control any joined Windows PC through the local Codex LAN bridge. Use when the bridge GUI or tray app is running and you need to list host and peer targets, run PowerShell on any device, inspect or edit remote files, transfer folders and logs, or synchronize files during Windows LAN work.
---

# Codex LAN Bridge

Use this skill for Windows LAN sessions where every joined device can control the host, itself, and other joined devices through its local Codex LAN Bridge API.

## Workflow

1. Start the host GUI on the control machine and set the host password.
2. Start the slave GUI on each joined machine and connect it with the host IP, port, and password.
3. Install and use the bundled CLI on any joined device; it talks to that device's local API.
4. Run `targets`, then use explicit target IDs whenever multiple devices are online.

## Commands

Run the bundled client from `skills/codex-lan-bridge/scripts/bridge_client.py`.

- `targets`: list the host and all online peers.
- `ps --target <id> --command "<powershell>"`: execute a PowerShell command.
- `ps64 --target <id> --command "<script>"`: encode a PowerShell script before remote execution.
- `ps-file --target <id> --script <local.ps1>`: execute a local PowerShell script on the slave without local shell quoting problems.
- `ps-stdin --target <id>`: read a PowerShell script from stdin and execute it remotely.
- `ls --target <id> --path <remote-path>`: list a remote directory.
- `read --target <id> --path <remote-path>`: read a remote file.
- `write --target <id> --path <remote-path> --text <value>`: write a remote file.
- `delete --target <id> --path <remote-path> [--recursive]`: delete a remote file or folder.
- `push --target <id> --local <local-path> --remote <remote-path>`: send a local file or folder to a slave.
- `pull --target <id> --remote <remote-path> --local <local-path> [--chunk-size 1m] [--resume]`: fetch a remote file or folder to the host; files are pulled in chunks.
- `grep --target <id> --path <remote-log> --pattern <regex> --last 300 --line-number`: filter a remote file on the slave and return only matching lines.
- `tail --target <id> --path <remote-log> --lines 500`: return the remote file tail.
- `log-slice --target <id> --path <remote-log> --since-pattern <regex> --pattern <regex>`: filter a later slice of a remote log.
- `profile set <name> --target <id> --root <remote-root> --log <relative-or-absolute-log> --mod <relative-or-absolute-mod>`: store a repeated target/path profile.
- `logs --profile <name> --pattern <regex> --last 300 --line-number --local-out <path>`: query a profile log with bounded output.
- `sync-dir --target <id> --local <local-dir> --remote <remote-dir> --verify`: push a directory and compare version, file count, total bytes, jar SHA256, and BOM status.
- `sync-mod --profile <name> --local <local-mod-dir> --verify`: sync a mod directory to the profile mod path and verify it.
- `self-update --target <id> --url <release-zip-url> --install-dir <remote-CodexLanBridge-dir> --sha256 <hash> [--keep-backup]`: start a hidden remote updater that downloads, verifies, replaces, and restarts the slave bridge.

The client reads `CODEX_LAN_BRIDGE_URL` and `CODEX_LAN_BRIDGE_TOKEN` first. If those are unset, it reads `%APPDATA%\CodexLanBridge\skill_config.json`.

## Notes

- The bridge is Windows-only.
- The local Skill API runs on `127.0.0.1`.
- The bridge coordinator routes authenticated requests without per-device ACLs; every joined device is treated as user-authorized.
- Prefer `ps-file`, `ps-stdin`, or `ps64` over `ps --command` for scripts containing `$`, `$_`, pipes, braces, or nested quotes.
- Prefer `grep`, `tail`, `log-slice`, or `logs` over pulling an entire large log when only diagnostic lines are needed.
- Prefer `self-update` for bridge upgrades. Use `--keep-backup` on machines where rollback is needed; omit it when the old slave install should be deleted after the new bridge starts.

---
name: codex-lan-bridge
description: Control any joined Windows PC through the local Codex LAN bridge. Use when the bridge GUI or tray app is running and you need to list host and peer targets, run bounded PowerShell jobs, inspect or edit remote files, transfer folders and logs, or synchronize files during Windows LAN work.
---

# Codex LAN Bridge

Use this Skill for authenticated Windows LAN sessions where each joined device can control the host, itself, and other joined devices through its local bridge API.

## Required Workflow

1. Run `targets` before target-scoped work.
2. Use the exact target ID when more than one device is online.
3. Check that the selected target reports `shell_jobs_v1` before running expensive, recursive, or retry-sensitive PowerShell.
4. Give every PowerShell call an explicit bridge `--timeout` based on the expected work.
5. When invoking the CLI through another command runner, set that runner's timeout to at least the bridge timeout plus 20 seconds.
6. Record the `bridge execution_id=...` line emitted when a managed shell starts.
7. If the caller times out or is interrupted, use `ps-status` with that execution ID. Do not retry until the old execution is terminal and its cleanup is verified. Use `ps-cancel` when it is still running.

## Commands

Run `skills/codex-lan-bridge/scripts/bridge_client.py`.

- `targets`: list the host and all online peers, versions, and capabilities.
- `ps --target <id> --timeout <sec> --command <powershell>`: execute a bounded PowerShell command.
- `ps64 --target <id> --timeout <sec> --command <script>`: execute a complex script without local shell expansion.
- `ps-file --target <id> --timeout <sec> --script <local.ps1>`: execute a UTF-8 script file.
- `ps-stdin --target <id> --timeout <sec>`: execute script text read from stdin.
- Add `--user-session` to `ps`, `ps64`, `ps-file`, or `ps-stdin` to launch PowerShell in the active user's Windows desktop session. This requires `user_session_start_v1`, requires an explicit target ID, and deliberately detaches the launched process.
- `ps-status --target <id> --execution-id <id>`: query `starting`, `running`, `completed`, `timed_out`, `cancelled`, `failed`, or `cleanup_failed` state.
- `ps-cancel --target <id> --execution-id <id>`: cancel a managed shell job and its descendants.
- `ls`, `read`, `write`, `delete`: perform remote filesystem operations.
- `push`, `pull`: transfer files or directories; large files use verified chunks.
- `grep`, `tail`, `log-slice`, `logs`: retrieve bounded diagnostic text.
- `sync-dir`, `sync-mod`: synchronize and verify application content.
- `profile set|show|list`: store repeated target and path mappings.

The client reads `CODEX_LAN_BRIDGE_URL` and `CODEX_LAN_BRIDGE_TOKEN` first, then `CODEX_LAN_BRIDGE_CONFIG_DIR\skill_config.json` when that override is set, otherwise `%APPDATA%\CodexLanBridge\skill_config.json`. Set the override to `%APPDATA%\CodexShadowBridge` when intentionally using the shadow control plane.

## Managed Shell Lifecycle

- Bridge v1.2.0 and later run each shell in a Windows Job Object. The job owns the root process and every descendant.
- A shell job has a wall-clock timeout, a default 2 GiB aggregate memory limit, a 64-process limit, and a 16 MiB captured-output limit. Raise a limit only for a concrete, reviewed need.
- Timeout, cancellation, HTTP disconnect, peer disconnect, bridge shutdown, parent-process exit, and execution failure all trigger bounded tree cleanup.
- Ordinary shell jobs are never detached. Children cannot outlive the remote call. Long-lived services require an explicit user-managed, visible launch workflow outside ordinary bridge shell execution.
- User-session launches are the explicit exception for starting a bridge or other user-session process. They use `CreateProcessAsUserW` on `winsta0\\default`, return the launcher PID and session ID, and are not placed in the ordinary Job Object. The command itself must start the long-lived process.
- `ps-file`, `ps-stdin`, and `ps64` submit script text directly to the managed PowerShell process. They must not create a second wrapper PowerShell.
- Targets without `shell_jobs_v1` use a legacy compatibility path that cannot query or cancel execution reliably. Limit legacy use to short diagnostics, never retry after an ambiguous timeout, and upgrade the target through the human-operated GUI before high-risk work.
- Targets without `user_session_start_v1` must not receive `--user-session`; the CLI refuses to fall back to an ordinary shell.

## Script Design Rules

- Treat recursive scans as untrusted workloads. Stream counters and byte totals instead of materializing an entire tree.
- Do not use `$items = @(Get-ChildItem -Recurse ...)`, full-tree sorting, or full-tree hashing unless the directory is already proven small and bounded.
- Add explicit path scope, file-count or depth limits, and progress output for large scans.
- Prefer native `fs` operations, `grep`, `tail`, or `log-slice` when they cover the task.
- A local tool timeout means only that the caller stopped waiting. Always query the execution ID before retrying.
- Never start a second copy of a timed-out operation until the first reports a terminal state and `cleanup.verified=true`.

## Transfer Reliability

- Treat the default 16 MiB push threshold as a switch, not a guarantee. After a smaller request stalls, retry with `--chunk-threshold 1m --chunk-size 1m` and require remote size and SHA-256 to match.
- For many small files, create a stable ZIP or TAR archive, hash it, transfer it in chunks, verify it, and extract into staging before touching a live destination.
- For a live log, first create a stable target-side snapshot, then pull it and require `hash_match=true`.
- Prefer filtered or tailed log reads over transferring a complete large log.

## Failure Handling

- On HTTP 502, rerun `targets`. If the target disappeared, preserve work as pending. If it remains, retry only a read-only probe once, then inspect host GUI, route, token, and target status.
- On shell timeout, report the execution ID, terminal state, root PID, cleanup method, cleanup verification, and configured limits.
- On `cleanup_failed` or `cleanup.verified=false`, stop retries and perform a target process audit before any further shell work.
- Keep command output bounded. Use files or filtered reads for large results.

## Bridge Release Boundary

- Never update, replace, move, delete, restart, or self-update the LAN bridge through the running bridge, remote PowerShell, file transfer, or a bridge-launched updater.
- Bridge releases are built, hashed, and published to the official GitHub repository. A human performs each machine's update through the GUI's built-in update flow.
- Update one machine at a time. Verify version, configuration retention, process state, connectivity, and rollback availability before updating the next machine.
- Keep protocol envelope compatibility during rolling updates. New optional operations must be capability-gated.

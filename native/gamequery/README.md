# Windows game process query

The launcher first asks tasklist for game PIDs. For a nonempty list it runs
this one-shot helper with no arguments or shell, in a separate process so a
blocked WMI provider cannot hold the launcher's shutdown check indefinitely.
The parent enforces a three-second deadline including COM startup. This is a
Windows-only binary. Use tools/build_native.py to install it for a checkout.

The helper reads two fields of local BeamNG.drive.x64.exe processes through
Win32_Process with the current credentials. It writes a UTF-8 JSON array to
the parent pipe. Only rows containing the literal --type substring are needed.
The parent's exact CEF token rule decides which PIDs to exclude. Never log or
persist this pipe because arguments may be private. An unreadable row leaves its
process in play. A failed or timed-out query leaves all candidates in play.

The windows crate supplies COM/WMI bindings and serde_json encodes the reply.
No Python, PowerShell or .NET runtime is required by the child. The launcher
still supplies a subprocess adapter and JSON decoding through earthfast.
On Windows cargo test --locked also exercises the local provider against the
test process. The production query does not accept a PID or query from callers.

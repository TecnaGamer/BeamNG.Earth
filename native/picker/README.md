# Windows file and folder picker

The console launcher and settings page need the player's interactive desktop to select an existing local or network path. A short-lived process owns the Explorer dialog, COM apartment and invisible topmost owner. The parent can end it on the existing 900-second deadline even if a shell extension stalls. It has no file-writing, approval, installation or network-client logic. Windows itself can of course access network drives while browsing.

The launcher invokes the absolute path to earth-picker.exe with no arguments and passes BNGE_PICK_KIND (file or folder), BNGE_PICK_TITLE, BNGE_PICK_START and BNGE_PICK_FILTER (alternating labels and patterns separated by pipes) in the child environment. Exit 0 carries one UTF-8 path on stdout, 1 means cancellation and 2 means no selection UI was available. Where the helper is missing or fails, apppaths.pick opens PowerShell's window instead, and manual path entry stays available. This helper never authorizes a typed path or answers an approval prompt.

Build with tools/build_native.py --windows-helpers. The Windows release signs the helper when signing is enabled, then checks its bytes inside the one-file download. The Linux package excludes this binary and uses system zenity or kdialog only on supported desktops. They translate requests into the desktop's own UI. The permission question is a program of its own (native/consent).

## Dependencies

The helper uses the Rust standard library and Microsoft's windows 0.58.0 bindings (MIT OR Apache-2.0, also pinned by earthfast). COM, Shell and User32 provide the system dialog, filesystem path, owner and cancellation result. No Python, CLR, C# compiler, PowerShell or WebView runtime is needed by this executable. Cargo.lock pins the generated bindings, target import libraries and build-time macros.

## Desktop verification

Run cargo test --release --locked here, then test from both the console and in-game settings on Windows. Check foreground ownership, the initial directory and BeamMP executable filter, a non-ASCII folder, pressing Escape, a disconnected drive and expiration. Verify cancellation makes no change and manual entry still follows the existing approval checks. A cross-build alone cannot verify these interactions.

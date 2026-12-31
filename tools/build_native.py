#!/usr/bin/env python3
"""Build the world server's Rust kernels (native/earthfast) and put the module next to the server:
server/earthfast.abi3.so (Linux) or server/earthfast.pyd (Windows). One build works for every Python from 3.10
(the stable ABI). Needs Rust (https://rustup.rs). The server requires this module at fast.MIN_VERSION or newer.

    python3 tools/build_native.py              # this platform
    python3 tools/build_native.py --windows    # server/earthfast.pyd from Linux: cargo-zigbuild, zig on PATH,
                                               # rustup target add x86_64-pc-windows-gnu
    python3 tools/build_native.py --fast       # a development build (cargo profile "fast": no LTO, incremental),
                                               # several times quicker to rebuild; never commit or ship it (a
                                               # release build afterwards clears the FAST_MARK warning file)
    python3 tools/build_native.py --windows-helpers    # only the small Windows programs (WIN_HELPERS) into
                                               # build/winhelpers, on Windows or from Linux as with --windows
"""
import glob


def install(src, dst):
    """Copy src to dst through a new file renamed into place: a server running with the old module keeps its
    mapping (copying over a loaded .so rewrote it under the running server: a segfault, 2026-10-15)."""
    tmp = dst + ".new"
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CRATE = os.path.join(ROOT, "native", "earthfast")


WIN_TARGET = "x86_64-pc-windows-gnu"
FAST_MARK = os.path.join(ROOT, "server", "earthfast.FAST-BUILD-do-not-commit")
# our small Windows programs, native/<crate>: the program (apppaths.windows_helper finds them, tools/build_app.py packs them)
WIN_HELPERS = {"consent": "earth-consent.exe", "gamequery": "earth-game-query.exe", "picker": "earth-picker.exe"}
LINUX_TARGET = "x86_64-unknown-linux-gnu"
LINUX_GLIBC = "2.35"           # the oldest glibc the Linux module runs on (the AppImage's own limit too)


def ispc_gnu_env():
    """The environment for a windows-gnu build with intel_tex_2 (the far textures' BC1 kernels, bc1fast.rs): the crate
    ships its prebuilt ISPC libraries for Windows as MSVC .lib files only and asks the linker for <name><target>, so
    copies of the same COFF archives go under the gnu target's names into a folder of our own, which rustc searches
    (CARGO_TARGET_..._RUSTFLAGS -L) when it bundles them into the crate's rlib. The files come from the crate as cargo
    fetched it (its checksum in Cargo.lock)."""
    import json
    meta = json.loads(subprocess.run(["cargo", "metadata", "--format-version", "1", "--filter-platform", WIN_TARGET],
                                     cwd=CRATE, check=True, capture_output=True, text=True).stdout)
    pkg = [p for p in meta["packages"] if p["name"] == "intel_tex_2"]
    env = dict(os.environ)
    if not pkg:
        return env
    src = os.path.join(os.path.dirname(pkg[0]["manifest_path"]), "src", "ispc")
    out = os.path.join(CRATE, "target", "ispc-" + WIN_TARGET)
    os.makedirs(out, exist_ok=True)
    msvc = "x86_64-pc-windows-msvc"
    for lib, gnu in ((f"kernel{msvc}.lib", f"libkernel{WIN_TARGET}.a"),
                     (f"kernel_astc{msvc}.lib", f"libkernel_astc{WIN_TARGET}.a"),
                     (f"ispc_texcomp_astc{msvc}-MD.lib", f"libispc_texcomp_astc{WIN_TARGET}-MD.a")):
        shutil.copyfile(os.path.join(src, lib), os.path.join(out, gnu))
    key = "CARGO_TARGET_" + WIN_TARGET.upper().replace("-", "_") + "_RUSTFLAGS"
    env[key] = (env.get(key, "") + " -L native=" + out).strip()
    return env


def windows():
    """Cross-build the Windows module. pyo3 makes python3.dll's import library as python3.dll.a; zig's linker
    looks for libpython3.a, so the first build fails at the link, gets a copy and builds again."""
    cmd = ["cargo", "zigbuild", "--release", "--target", WIN_TARGET]
    env = ispc_gnu_env()
    if subprocess.run(cmd, cwd=CRATE, env=env).returncode != 0:
        libs = glob.glob(os.path.join(CRATE, "target", WIN_TARGET, "release", "build", "pyo3-ffi-*", "out", "lib"))
        for d in libs:
            if os.path.isfile(os.path.join(d, "python3.dll.a")):
                shutil.copyfile(os.path.join(d, "python3.dll.a"), os.path.join(d, "libpython3.a"))
        subprocess.run(cmd, cwd=CRATE, check=True, env=env)
    dst = os.path.join(ROOT, "server", "earthfast.pyd")
    install(os.path.join(CRATE, "target", WIN_TARGET, "release", "earthfast.dll"), dst)
    print("built", dst)


def windows_helpers():
    """Build WIN_HELPERS into build/winhelpers. Without them PowerShell does their work."""
    cross = sys.platform != "win32"
    target = os.path.join(ROOT, "build", "winhelpers-target")
    out = os.path.join(ROOT, "build", "winhelpers")
    os.makedirs(out, exist_ok=True)
    for crate, exe in WIN_HELPERS.items():
        subprocess.run(["cargo", "zigbuild" if cross else "build", "--release", "--locked", "--target-dir", target] +
                       (["--target", WIN_TARGET] if cross else []), cwd=os.path.join(ROOT, "native", crate), check=True)
        install(os.path.join(target, WIN_TARGET if cross else "", "release", exe), os.path.join(out, exe))
        print("built", os.path.join(out, exe))


def fast_build():
    """The development profile for this platform only (no glibc pin: a local module for tests and A/Bs)."""
    subprocess.run(["cargo", "build", "--profile", "fast"], cwd=CRATE, check=True)
    lib = "earthfast.dll" if sys.platform == "win32" else "libearthfast.dylib" if sys.platform == "darwin" \
        else "libearthfast.so"
    dst = os.path.join(ROOT, "server", "earthfast.pyd" if sys.platform == "win32" else "earthfast.abi3.so")
    install(os.path.join(CRATE, "target", "fast", lib), dst)
    with open(FAST_MARK, "w") as f:
        f.write("server/earthfast was built with tools/build_native.py --fast: rebuild without --fast before "
                "committing it\n")
    print("built", dst, "(FAST development build: rebuild without --fast before committing)")


def _zig_on_path():
    """zig from the main checkout's .claude/devtools/ziglang put on PATH when none is (a git worktree, such as an
    agent's, has no .claude/devtools of its own: found through the common git dir)."""
    if shutil.which("zig"):
        return
    try:
        common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return
    zdir = os.path.join(os.path.dirname(common), ".claude", "devtools", "ziglang")
    if os.path.isfile(os.path.join(zdir, "zig")):
        os.environ["PATH"] = zdir + os.pathsep + os.environ.get("PATH", "")


def _host_glibc():
    """This machine's glibc as (major, minor); (0, 0) when unknown (a non-glibc libc: nothing to refuse)."""
    try:
        ver = os.confstr("CS_GNU_LIBC_VERSION").split()[-1]
        return tuple(int(p) for p in ver.split(".")[:2])
    except (AttributeError, ValueError, OSError, IndexError):
        return (0, 0)


def main():
    _zig_on_path()
    if "--windows-helpers" in sys.argv[1:]:
        windows_helpers()
        return
    if "--fast" in sys.argv[1:]:
        fast_build()
        return
    if "--windows" in sys.argv[1:]:
        windows()
        return
    if os.path.exists(FAST_MARK):
        os.remove(FAST_MARK)
    if sys.platform.startswith("linux") and not (shutil.which("cargo-zigbuild") and shutil.which("zig")) \
            and "--host-glibc" not in sys.argv[1:] and _host_glibc() > tuple(map(int, LINUX_GLIBC.split("."))):
        # (a host no newer than LINUX_GLIBC, such as CI's and the release's ubuntu-22.04 (2.35), builds as before)
        # (a release module built against this rolling distro's glibc (2.44) fails to load on older systems; an agent
        # worktree has no .claude/devtools, so a $PWD zig path came up empty and the build fell through silently,
        # 2026-11-18: refuse instead; --host-glibc for a local-only module)
        msg = ("build_native: no zig / cargo-zigbuild on PATH: the Linux module would need this machine's glibc. "
               "Put .claude/devtools/ziglang (the main checkout's) on PATH, or pass --host-glibc for a local build.")
        if os.environ.get("CI") != "true":
            sys.exit(msg)
        # (a CI job builds a module only for itself, e.g. the data repo's BNWT builders on ubuntu-26.04 (2026-11-19:
        # refused, every shard failed); the release ships from ubuntu-22.04, whose glibc passes the check above)
        print("warning: " + msg + " (CI: built for this runner only)", file=sys.stderr)
    if sys.platform.startswith("linux") and shutil.which("cargo-zigbuild") and shutil.which("zig"):
        # against glibc LINUX_GLIBC (cargo-zigbuild), not this machine's: built on a rolling distro, the module asked
        # for glibc 2.43 / 2.44 and failed to load on a Steam Deck (2.43 without the 2.44 symbols) and would on every
        # older system (Ubuntu 22.04: 2.35), 2026-10-22
        subprocess.run(["cargo", "zigbuild", "--release", "--target", f"{LINUX_TARGET}.{LINUX_GLIBC}"], cwd=CRATE,
                       check=True)
        install(os.path.join(CRATE, "target", LINUX_TARGET, "release", "libearthfast.so"),
                os.path.join(ROOT, "server", "earthfast.abi3.so"))
        print("built", os.path.join(ROOT, "server", "earthfast.abi3.so"), f"(glibc {LINUX_GLIBC})")
        return
    env = None
    if sys.platform == "darwin":    # (a Python extension on macOS leaves Python's symbols to the interpreter that loads
        env = dict(os.environ)      # it; without this the link fails on every _Py* symbol: the M1 build, 2026-11-18)
        env["RUSTFLAGS"] = (env.get("RUSTFLAGS", "") + " -C link-arg=-undefined -C link-arg=dynamic_lookup").strip()
    subprocess.run(["cargo", "build", "--release"], cwd=CRATE, check=True, env=env)
    rel = os.path.join(CRATE, "target", "release")
    if sys.platform == "win32":
        src, dst = os.path.join(rel, "earthfast.dll"), os.path.join(ROOT, "server", "earthfast.pyd")
    elif sys.platform == "darwin":
        src, dst = os.path.join(rel, "libearthfast.dylib"), os.path.join(ROOT, "server", "earthfast.abi3.so")
    else:
        src, dst = os.path.join(rel, "libearthfast.so"), os.path.join(ROOT, "server", "earthfast.abi3.so")
    install(src, dst)
    print("built", dst)


if __name__ == "__main__":
    main()

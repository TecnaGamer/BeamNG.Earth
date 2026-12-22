"""Build-only offline test packages. No release workflow or signing."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "BeamNG.Earth-Offline"
RUNTIME = "617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46"
TOOL = "e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03"
ALLOWED = set("dae webp lua ogg json js png cdae vue md txt dds wav jpg html hlsl css".split())


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def inputs():
    """Take only tracked game content, with the exact bytes in the checkout."""
    names = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", "HEAD", "--", "mod/beamng_earth", "mod/texture_sources"],
        cwd=ROOT)
    for entry in names.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = ROOT / name.decode()
        key = path.relative_to(ROOT / "mod").as_posix()
        if (mode != b"100644" or kind != b"blob" or not stat.S_ISREG(path.lstat().st_mode)
                or path.suffix.lower()[1:] not in ALLOWED or path.resolve() != path):
            raise ValueError(f"Unexpected content {key}")
        data = path.read_bytes()
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest().encode() != oid:
            raise ValueError(f"Uncommitted or filtered content {key}")
        if data.startswith((b"MZ", b"\x7fELF", b"#!", b"PK\x03\x04", b"\x1bLua", b"\x1bLJ")):
            raise ValueError(f"Unexpected executable, archive or bytecode {key}")
        yield key, data


def linux(args, work, output):
    # Same level preview as the regular package. Nothing in build_app ships.
    from build_app import make_icons
    if digest(args.runtime) != RUNTIME or digest(args.tool) != TOOL:
        raise ValueError("Unexpected AppImage build tool or runtime")
    with args.launcher.open("rb") as source:
        if source.read(6) != b"\x7fELF\x02\x01":
            raise ValueError("Expected a 64-bit Linux binary")
    image = work / "AppDir"
    home = image / "usr/lib" / NAME
    home.mkdir(parents=True)
    shutil.copyfile(args.launcher, home / NAME)
    (home / NAME).chmod(0o755)
    (image / "AppRun").symlink_to((home / NAME).relative_to(image))
    for name, data in inputs():
        dest = home / "mod" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    for name in ["LICENSE", "CREDITS.md", "SOURCES.md"]:
        shutil.copyfile(ROOT / name, home / name)
    shutil.copyfile(args.notices, home / "THIRD_PARTY.txt")
    png, _ = make_icons(str(work))
    for name in ("earth-offline.png", ".DirIcon"):
        shutil.copyfile(png, image / name)
    desktop = image / "earth-offline.desktop"
    desktop.write_text(f"[Desktop Entry]\nType=Application\nName=BeamNG.Earth Offline (test)\n"
                       f"Exec={NAME}\nIcon=earth-offline\nCategories=Game;\nTerminal=true\n")
    # Keep extraction safe under a restrictive umask, including for an
    # AppImage moved to a different account.
    for p in [image, *image.rglob("*")]:
        if not p.is_symlink():
            p.chmod(0o755 if p.is_dir() or p == home / NAME else 0o644)
    # The pinned runtime can leave its extracted helper tree behind. Use
    # the private build directory so concurrent builds never share it and
    # TemporaryDirectory cleans up on both success and failure.
    subprocess.run([args.tool, "--appimage-extract-and-run", "--no-appstream",
                    "--runtime-file", args.runtime, "--mksquashfs-opt", "-processors",
                    "--mksquashfs-opt", "2", image, output], check=True, cwd=work,
                   env=dict(os.environ, ARCH="x86_64", TMPDIR=str(work)))
    output.chmod(0o755)
    return {path.relative_to(image).as_posix(): digest(path)
            for path in sorted(image.rglob("*")) if path.is_file() and not path.is_symlink()}


def windows(args, work, output):
    """Attach assets as read-only data in an unsigned PE32+ test build."""
    import struct
    with args.launcher.open("rb") as file:
        if file.read(2) != b"MZ":
            raise ValueError("Expected a PE file")
        file.seek(60)
        offset, = struct.unpack("<I", file.read(4))
        file.seek(offset)
        if file.read(6) != b"PE\0\0\x64\x86":
            raise ValueError("Expected an x86-64 Windows launcher")
        file.seek(offset + 24)
        hdr = file.read(152)
        if hdr[:2] != b"\x0b\x02" or any(hdr[144:152]):
            raise ValueError("Expected unsigned PE32+")
        base, = struct.unpack_from("<Q", hdr, 24)
        size, = struct.unpack_from("<I", hdr, 56)
        if b"invalid embedded mod bundle" not in file.read():
            raise ValueError("Rebuild the Windows launcher with --features embedded-mod")
    raw = work / "mod.bin"
    files = {}
    with raw.open("xb") as file:
        checksum = hashlib.sha256()

        def emit(data):
            checksum.update(data)
            file.write(data)

        def put(name, data):
            encoded = name.encode("utf-8")
            if name in files or len(encoded) > 4096 or len(data) > 64 * 1024**2:
                raise ValueError(name)
            emit(struct.pack("<H", len(encoded)))
            emit(encoded)
            emit(struct.pack("<Q", len(data)))
            emit(data)
            files[name] = hashlib.sha256(data).hexdigest()

        emit(b"BNGEMOD1")
        for name, data in inputs():
            put(name, data)
        # Keep licenses separate from the tree installed in the game.
        for notice in ["LICENSE", "CREDITS.md", "SOURCES.md"]:
            put("texture_sources/" + notice, (ROOT / notice).read_bytes())
        put("texture_sources/THIRD_PARTY.txt", args.notices.read_bytes())
        emit(b"\0\0")
        file.write(checksum.digest())
    subprocess.run(["objcopy", "--add-section", f".bngmod={raw}",
                    "--set-section-flags", ".bngmod=alloc,load,readonly,data,contents",
                    "--change-section-vma", f".bngmod={base + size:#x}",
                    args.launcher, output], check=True)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--notices", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tool", type=Path)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    output = args.output.absolute()
    manifest = output.with_suffix(output.suffix + ".json")
    if os.path.lexists(output) or os.path.lexists(manifest):
        parser.error("Use a new output path")
    if args.launcher.stat().st_size > 64 * 1024**2 or b"--stage-bundled-mod" not in args.launcher.read_bytes():
        parser.error("Expected a release launcher with bundled-mod support")
    if not args.notices.read_text(encoding="utf-8").strip():
        parser.error("Third-party notices are required")
    if output.suffix.lower() == ".exe":
        build = windows
    elif output.suffix == ".AppImage" and args.tool and args.runtime:
        args.tool = args.tool.resolve(strict=True)
        args.runtime = args.runtime.resolve(strict=True)
        build = linux
    else:
        parser.error("Use .exe or .AppImage with --tool and --runtime")
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        candidate = Path(work) / output.name
        files = build(args, Path(work), candidate)
        report = dict(sha256=digest(candidate), size=candidate.stat().st_size,
                      launcher=digest(args.launcher), files=files)
        # The manifest is build evidence, never an input to the application.
        with manifest.open("x") as handle:
            json.dump(report, handle, indent=2)
        candidate.rename(output)


if __name__ == "__main__":
    main()

"""Build-only offline test packages. No release workflow or signing."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "BeamNG.Earth-Offline"
RUNTIME = "617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46"
TOOL = "e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03"
ALLOWED = set("dae webp lua ogg json js png cdae vue md txt dds wav jpg html hlsl css".split())
ENCODER = "texdds-1 texture-compressor-0.2.4 quality"
MAX_FILE = 64 * 1024**2
MAX_DATA = 300 * 1024**2
# farcliffs samples these lossless sources in linear light.
DETAIL = {"levels/beamng_earth/art/shapes/beamngEarth/cliff/" + name + ".color.webp"
          for name in ("natural_base", "canyon_far_base", "arid_far_base")}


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


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate texture manifest or stamp field")
    return obj


def baked_files(root):
    """Accept a private earth-textures output tree containing only regular files."""
    if root.resolve(strict=True) != Path(os.path.abspath(root)) or not root.is_dir():
        raise ValueError(f"Expected a real texture staging directory: {root}")
    root = root.resolve(strict=True)
    files = {}
    folders = [root]
    while folders:
        for path in folders.pop().iterdir():
            info = path.lstat()
            if path.resolve(strict=True) != path:
                raise ValueError(f"Linked texture entry {path}")
            if stat.S_ISDIR(info.st_mode):
                folders.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_size <= MAX_FILE:
                files[path.relative_to(root).as_posix()] = path
            else:
                raise ValueError(f"Unexpected texture entry {path}")
    return files


def check_dds(data, fmt, name):
    # Match texdds.rs's full DX10 header and every mip down to 1x1.
    if len(data) < 148:
        raise ValueError(f"Truncated DDS {name}")
    h, w = struct.unpack_from("<II", data, 12)
    if not w or not h or w & (w - 1) or h & (h - 1):
        raise ValueError(f"Invalid texture dimensions {name}")
    dxgi = {"BC4": 80, "BC5": 83, "BC7": 98, "BC7_SRGB": 99}[fmt]
    block = 8 if dxgi == 80 else 16
    levels = max(w, h).bit_length()
    sizes = [max(1, w >> (i + 2)) * max(1, h >> (i + 2)) * block for i in range(levels)]
    if len(data) != 148 + sum(sizes):
        raise ValueError(f"Invalid DDS mip chain {name}")
    caps = 0x401008 if levels > 1 else 0x1000
    header = struct.pack("<4s7I44xII4s20xI16x5I", b"DDS ", 124, 0xA1007, h, w,
                         sizes[0], 1, levels, 32, 4, b"DX10", caps, dxgi, 3, 0, 1, 0)
    if data[:148] != header:
        raise ValueError(f"Unexpected DDS header {name}")


def package_inputs(prebuilt):
    """Validate all tracked sources even when only their derived DDS ships."""
    if prebuilt is None:
        yield from inputs()
        return
    sources = {}
    manifest = None
    for name, data in inputs():
        if name.startswith("texture_sources/"):
            rel = name.removeprefix("texture_sources/")
            if rel == "prebuilt.json" or rel.startswith("ready/"):
                raise ValueError(f"Reserved texture path {name}")
            if rel == "textures.json":
                manifest = data
            sources[rel] = hashlib.sha256(data).hexdigest()
            if rel.lower().endswith(".webp") and rel not in DETAIL:
                continue
        yield name, data
    if not manifest or not DETAIL.issubset(sources):
        raise ValueError("Missing texture manifest or cliff detail source")
    entries = json.loads(manifest, object_pairs_hook=unique_fields)["textures"]
    omitted = {name for name in sources if name.lower().endswith(".webp")} - DETAIL
    if omitted - {entry["source"] for entry in entries.values()}:
        raise ValueError("Cannot discard a WebP outside the texture manifest")
    files = baked_files(prebuilt)
    stamp = files.pop(".bne_textures.json", None)
    if not stamp or stamp.stat().st_size > 4 * 1024**2:
        raise ValueError("Missing or oversized earth-textures stamp")
    records = json.loads(stamp.read_bytes(), object_pairs_hook=unique_fields)
    if entries.keys() != records.keys() or entries.keys() != files.keys():
        raise ValueError("Expected exactly the texture manifest outputs, including cliffs")
    ready = {}
    index = {}
    for name, entry in sorted(entries.items()):
        source_hash = sources[entry["source"]]
        fields = [ENCODER, entry["format"], entry["role"], entry.get("derive", ""), source_hash]
        key = hashlib.sha256("\0".join(fields).encode()).hexdigest()
        data = files[name].read_bytes()
        check_dds(data, entry["format"], name)
        sha = hashlib.sha256(data).hexdigest()
        if records[name] != dict(key=key, size=len(data), sha256=sha) or type(records[name]["size"]) is not int:
            raise ValueError(f"Texture stamp mismatch for {name}")
        index[name] = dict(records[name], source_sha256=source_hash)
        if key in ready:
            if ready[key] != sha:
                raise ValueError(f"Conflicting DDS outputs for {key}")
        else:
            ready[key] = sha
            yield f"texture_sources/ready/{key}.dds", data
    info = dict(version=1, encoder=ENCODER, manifest_sha256=hashlib.sha256(manifest).hexdigest(),
                textures=index)
    yield "texture_sources/prebuilt.json", json.dumps(info, sort_keys=True, separators=(",", ":")).encode()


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
    for name, data in package_inputs(args.prebuilt_textures):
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
        remaining = MAX_DATA

        def emit(data):
            checksum.update(data)
            file.write(data)

        def put(name, data):
            nonlocal remaining
            encoded = name.encode("utf-8")
            if name in files or len(encoded) > 4096 or len(data) > MAX_FILE:
                raise ValueError(name)
            if len(data) > remaining:
                raise ValueError("Embedded mod exceeds the 300 MiB data limit")
            remaining -= len(data)
            emit(struct.pack("<H", len(encoded)))
            emit(encoded)
            emit(struct.pack("<Q", len(data)))
            emit(data)
            files[name] = hashlib.sha256(data).hexdigest()

        emit(b"BNGEMOD1")
        for name, data in package_inputs(args.prebuilt_textures):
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
    parser.add_argument("--prebuilt-textures", type=Path, metavar="DIR",
                        help="Use a clean earth-textures output directory with all cliffs enabled")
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

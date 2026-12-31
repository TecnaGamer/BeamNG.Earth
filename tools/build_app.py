#!/usr/bin/env python3
"""Build the one-file player downloads of launcher.py (the mod, the world server and its Python inside):

    Linux:   dist/BeamNG.Earth-<VERSION>-x86_64.AppImage   (PyInstaller one-folder app in an AppImage)
    Windows: dist/BeamNG.Earth-<VERSION>.exe               (PyInstaller one-file app)

    python tools/build_app.py [--appimagetool PATH]

Needs, in the Python that runs it: pyinstaller and the server's packages (server/requirements.txt). The Rust kernels
(server/earthfast.abi3.so / .pyd) and, on Linux, tools/gcpatch/build/libbngearth_gcpatch.so go in when they exist
(tools/build_native.py, tools/gcpatch/build.sh); earthfast is required by the world server. The AppImage step needs appimagetool
(https://github.com/AppImage/appimagetool); GitHub Actions builds both (.github/workflows/release.yml).

The .exe, against antivirus false positives (VirusTotal, 2026-10-17: 2/60 on 1.4.35, Bkav Pro and SecureAge's
generic heuristics): PyInstaller's bootloader built from source when tools/build_bootloader.py has made one for this
PyInstaller (build/bootloader/<version>/run.exe; the wheel's prebuilt one, shared by every PyInstaller app, else,
with a warning), no UPX, a version resource (company, product, description, file version from VERSION, original
file name) and a manifest naming the app. Still one file: the release, README and launcher (it starts itself again
as the server, sys.executable --server) are made for one download to run.
"""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
try:        # (first: numpy's AVX-512 kernels held back before anything imports numpy, tools/npyfirst.py)
    import npyfirst  # noqa: E402,F401
except ImportError:     # (loaded by its path into another process, a test: that process's entry point guards)
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "BeamNG.Earth"
APP_ID = "io.github.tecnagamer.beamng_earth"     # (the AppImage's AppStream component ID and desktop file name)
IS_WIN = os.name == "nt"
SEP = ";" if IS_WIN else ":"


def _overture_release():
    """overturepick.RELEASE (overture.RELEASE), read from the source (the build script does not import the server)."""
    import re
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "overturepick.py"), encoding="utf-8") as f:
        return re.search(r'^RELEASE = "([^"]+)"', f.read(), re.M).group(1)


def _stac_bundles():
    """server/overture_stac_<release>.json.gz of the pinned release and of every newer one in the tree (sorted)."""
    import glob
    import re
    pinned = _overture_release()
    out = []
    for f in sorted(glob.glob(os.path.join(ROOT, "server", "overture_stac_*.json.gz"))):
        m = re.fullmatch(r"overture_stac_(\d{4}-\d{2}-\d{2}\.\d+)\.json\.gz", os.path.basename(f))
        if m and tuple(map(int, re.split(r"[-.]", m.group(1)))) >= tuple(map(int, re.split(r"[-.]", pinned))):
            out.append(f)
    if f"overture_stac_{pinned}.json.gz" not in [os.path.basename(f) for f in out]:
        sys.exit(f"missing: server/overture_stac_{pinned}.json.gz")
    return out


def version():
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as f:
        return f.read().strip()


def make_icons(work):
    """icon.png (256 px, the level's preview cropped square) and icon.ico."""
    from PIL import Image
    im = Image.open(os.path.join(ROOT, "mod", "beamng_earth", "levels", "beamng_earth", "beamng_earth_preview.jpg"))
    s = min(im.size)
    im = im.crop(((im.width - s) // 2, (im.height - s) // 2, (im.width + s) // 2, (im.height + s) // 2))
    im = im.convert("RGBA").resize((256, 256), Image.LANCZOS)
    png, ico = os.path.join(work, "icon.png"), os.path.join(work, "icon.ico")
    im.save(png)
    im.save(ico, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return png, ico


def win_version(ver):
    """'1.4.35-beta' -> (1, 4, 35, 0): the four numbers of a Windows version resource (a development build's number
    the fourth: '1.7.2-beta.dev.37' -> (1, 7, 2, 37))."""
    nums = []
    for part in ver.split("-")[0].split(".")[:3]:
        digits = "".join(c for c in part if c.isdigit())
        nums.append(min(int(digits or 0), 65535))
    nums += [0] * (3 - len(nums))
    m = re.search(r"\.dev\.(\d+)$", ver)
    return tuple(nums + [min(int(m.group(1)), 65535) if m else 0])


def version_files(work, ver):
    """PyInstaller's --version-file (the Details tab of the .exe's Properties) and --manifest. An unsigned .exe
    without either is what heuristic scanners see most from packed malware; the manifest is PyInstaller's own
    (asInvoker, the supported Windows versions, long paths; it adds Common Controls) with the app's identity."""
    v4 = win_version(ver)
    dotted = ".".join(map(str, v4))
    strings = {"CompanyName": "TecnaGamer", "FileDescription": "BeamNG.Earth launcher and world server",
               "FileVersion": ver, "InternalName": NAME, "LegalCopyright": "Copyright (c) 2026 TecnaGamer, MIT License",
               "OriginalFilename": f"{NAME}-{ver}.exe", "ProductName": NAME, "ProductVersion": ver,
               "Comments": "Drive the real world in BeamNG.drive. https://github.com/TecnaGamer/BeamNG.Earth"}
    vf = os.path.join(work, "version_info.txt")
    with open(vf, "w", encoding="utf-8") as f:
        f.write("VSVersionInfo(\n"
                f"  ffi=FixedFileInfo(filevers={v4}, prodvers={v4}, mask=0x3f, flags=0x0, OS=0x40004,\n"
                "                    fileType=0x1, subtype=0x0, date=(0, 0)),\n"
                "  kids=[\n"
                "    StringFileInfo([StringTable('040904B0', [\n")
        f.write(",\n".join(f"      StringStruct({k!r}, {v!r})" for k, v in strings.items()))
        f.write("])]),\n"
                "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
                "  ]\n)\n")
    mf = os.path.join(work, "app.manifest")
    with open(mf, "w", encoding="utf-8") as f:
        f.write(f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity type="win32" name="BeamNG.Earth.Launcher" version="{dotted}" processorArchitecture="amd64"/>
  <description>{strings["FileDescription"]}</description>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{{e2011457-1546-43c5-a5fe-008deee3d3f0}}"/>
      <supportedOS Id="{{35138b9a-5d96-4fbd-8e2d-a2440225f93a}}"/>
      <supportedOS Id="{{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}}"/>
      <supportedOS Id="{{1f676c76-80e1-4239-95bb-83d0f6d0da78}}"/>
      <supportedOS Id="{{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}}"/>
    </application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
</assembly>
""")
    return vf, mf


def own_bootloader():
    """build/bootloader/<this PyInstaller>/run.exe (tools/build_bootloader.py), or None."""
    import PyInstaller
    p = os.path.join(ROOT, "build", "bootloader", PyInstaller.__version__, "run.exe")
    return p if os.path.isfile(p) else None


# PyInstaller with EXE's bootloader lookup (one function since 3.x) pointed at our own run.exe: the console,
# release variant is the only one this build asks for. The installed package stays as it is.
BOOT_SHIM = ("import sys\n"
             "from PyInstaller.building import api\n"
             "boot = sys.argv.pop(1)\n"
             "api.EXE._bootloader_file = lambda self, exe, extension=None: boot\n"
             "from PyInstaller.__main__ import run\n"
             "run(sys.argv[1:])\n")


def pyinstaller(work, ico, onefile, ver=None, boot=None):
    server = os.path.join(ROOT, "server")
    mods = sorted(os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(server, "*.py")))
    cmd = [sys.executable] + (["-c", BOOT_SHIM, boot] if boot else ["-m", "PyInstaller"])
    cmd += ["--noconfirm", "--clean", "--console", "--noupx", "--name", NAME,
           "--distpath", os.path.join(work, "dist"), "--workpath", os.path.join(work, "build"),
           "--specpath", work, "--paths", server, "--paths", ROOT, "--icon", ico,
           "--collect-submodules", "fsspec",
           "--hidden-import", "certifi", "--collect-data", "certifi",   # CA bundle fallback (launcher.ensure_ca_certs)
           "--hidden-import", "truststore",     # Windows: the native certificate store (netfetch.windows_ssl_context, PR #371)
           "--add-data", f"{os.path.join(ROOT, 'mod', 'beamng_earth')}{SEP}mod/beamng_earth",
           # (the mod's DDS textures' lossless sources: modtextures.py makes the DDS at install)
           "--add-data", f"{os.path.join(ROOT, 'mod', 'texture_sources')}{SEP}mod/texture_sources",
           "--hidden-import", "modtextures",
           "--hidden-import", "cliffstock",
           "--hidden-import", "clifftextures",
           "--add-data", f"{os.path.join(ROOT, 'VERSION')}{SEP}.",
           "--add-data", f"{os.path.join(ROOT, 'LICENSE')}{SEP}.",
           "--add-data", f"{os.path.join(ROOT, 'CREDITS.md')}{SEP}.",
           "--add-data", f"{os.path.join(ROOT, 'docs', 'RELAUNCH_TROUBLESHOOTING.md')}{SEP}docs",
           "--add-data", f"{os.path.join(ROOT, 'docs', 'STABILITY_VALIDATION.md')}{SEP}docs",
           "--add-data", f"{os.path.join(ROOT, 'docs', 'nvdb-tunnel-data.md')}{SEP}docs",
           "--add-data", f"{os.path.join(server, 'bridges_us.npz')}{SEP}.",     # (bridgetypes.DB_PATH: beside the modules)
           "--add-data", f"{os.path.join(server, 'bridges_wd.npz')}{SEP}.",     # (bridgetypes.WD_PATH)
           "--add-data", f"{os.path.join(server, 'koppen_1991_2020_0p1.png')}{SEP}.",  # (climate.PATH)
           # (PR #1545's species maps. Vegetation reads the forest type map in leaftype.PATHS.)
           "--add-data", f"{os.path.join(server, 'ecoregions_2017_0p05.png')}{SEP}.",  # (ecoregion.PATH)
           "--add-data", f"{os.path.join(server, 'ecoregions_2017.json')}{SEP}.",  # (ecoregion.META_PATH)
           "--add-data", f"{os.path.join(server, 'leaftype_2019.png')}{SEP}.",  # (leaftype.PATH, leaftype.PATHS)
           "--add-data", f"{os.path.join(server, 'treegenus_2020.npz')}{SEP}.",  # (treegenus.PATH)
           "--add-data", f"{os.path.join(server, 'oil_wells.npz')}{SEP}.",  # (oilwells.PATH)
           "--add-data", f"{os.path.join(server, 'wind_turbine_phase1.json')}{SEP}.",  # (windturbines.DATA_PATH)
           "--add-data", f"{os.path.join(server, 'wind_turbines.npz')}{SEP}.",  # (windturbines.INDEX_PATH)
           "--add-data", f"{os.path.join(server, 'wind_turbines.provenance.json')}{SEP}.",
           "--add-data", f"{os.path.join(server, 'refineries.npz')}{SEP}.",  # (industry.PATH)
           "--add-data", f"{os.path.join(server, 'power_plants.npz')}{SEP}.",  # (powerplants.PATH)
           "--add-data", f"{os.path.join(server, 'power_plants.provenance.json')}{SEP}.",
           # (overture.BUNDLED: the pinned release's STAC index, tools/build_stac_index.py) and the newer releases' the
           # switch file may move players to (a release read from its shipped file asks STAC for no file list)
           *[a for f in _stac_bundles() for a in ("--add-data", f"{f}{SEP}.")],
           "--add-data", f"{os.path.join(server, 'lidarbc_index.json.gz')}{SEP}.",     # (lidarbc.INDEX_PATH)
           "--add-data", f"{os.path.join(server, 'lidarbc_dsm_index.json.gz')}{SEP}.",     # (lidarbc.DSM_INDEX_PATH)
           "--add-data", f"{os.path.join(server, 'lidarbc_ortho_index.json.gz')}{SEP}.",     # (bcortho.INDEX_PATH)
           "--add-data", f"{os.path.join(server, 'nzortho_index.json.gz')}{SEP}.",     # (nzortho.INDEX_PATH)
           "--add-data", f"{os.path.join(server, 'usgs3dep_index.json.gz')}{SEP}.",     # (roadz.LIDAR_INDEX_PATH)
           # the highway signs' lettering metrics and US state outlines (exitsigns.GLYPHS, signstates.DATA)
           "--add-data", f"{os.path.join(server, 'sign_glyphs.json')}{SEP}.",
           "--add-data", f"{os.path.join(server, 'search_categories.json')}{SEP}.",     # (geocode.CATEGORIES)
           "--add-data", f"{os.path.join(server, 'sign_states.geojson')}{SEP}.",
           # server/data/ (billboardsource.PATH: the mapped billboards; missing from 1.8.0's exe, a warning per worker)
           "--add-data", f"{os.path.join(server, 'data')}{SEP}data",
           "--add-data", f"{os.path.join(server, 'elevation_sources.json')}{SEP}.",
           "--add-data", f"{os.path.join(server, 'mile_markers_us.json')}{SEP}.",
           "--add-data", f"{os.path.join(server, 'ky_interstate_medians.json')}{SEP}.",
           # threedmr.position_fix's offline table (probe/position_audit.json's own OSM-measured corrections)
           "--add-data", f"{os.path.join(server, 'threedmr_position_fixes.json')}{SEP}."]
    # the licence texts CREDITS.md names, where it says they are (the zip's list: tools/package.py)
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import package
    for rel in package.licence_texts():
        cmd += ["--add-data", f"{os.path.join(ROOT, *rel.split('/'))}{SEP}{os.path.dirname(rel)}"]
    # Cliff geometry inputs are read beside the server modules, including in a frozen app.
    for name in ("cliff_height.png", "cliff_cut_height.png", "cliff_arid_cut_height.png",
                 "cliff_canyon_height.png", "cliff_transition_means.json"):
        cmd += ["--add-data", f"{os.path.join(server, name)}{SEP}."]
    # every server source's fingerprint (blockcache._code_id: earthd's own copy of the block build is in no revisit
    # closure)
    sys.path.insert(0, server)
    import revisit
    with open(os.path.join(work, "CODE_ID"), "w", encoding="ascii") as f:
        f.write(revisit.all_source_id(server))
    cmd += ["--add-data", f"{os.path.join(work, 'CODE_ID')}{SEP}."]
    # (the revisit cache's own fingerprint: only the modules its items are made with, revisit.source_id; an update of
    # the rest keeps every place's cache)
    import revisit
    with open(os.path.join(work, "REVISIT_ID"), "w", encoding="ascii") as f:
        f.write(revisit.source_id(server))
    cmd += ["--add-data", f"{os.path.join(work, 'REVISIT_ID')}{SEP}."]
    # the AVX-512 targets of the numpy this app bundles (npyguard: held back on an AVX-512 CPU), from that numpy
    # itself; the release workflow then runs the built executable's --check-numpy (numpy imports with them, -W error)
    import json
    import npyguard
    names = npyguard.dispatch_names()
    import importlib.metadata
    with open(os.path.join(work, npyguard.FROZEN_FILE), "w", encoding="utf-8") as f:
        json.dump({"numpy": importlib.metadata.version("numpy"), "names": list(names)}, f)
    cmd += ["--add-data", f"{os.path.join(work, npyguard.FROZEN_FILE)}{SEP}."]
    cmd += ["--onefile"] if onefile else ["--onedir"]
    if IS_WIN:
        vf, mf = version_files(work, ver)
        cmd += ["--version-file", vf, "--manifest", mf]
    for m in mods:                                  # the server runs from launcher.py --server: all of it
        cmd += ["--hidden-import", m]
    for lib in ("earthfast.pyd", "earthfast.abi3.so"):
        p = os.path.join(server, lib)
        if os.path.isfile(p) and (lib.endswith(".pyd") == IS_WIN):
            cmd += ["--add-binary", f"{p}{SEP}."]
    gc = os.path.join(ROOT, "tools", "gcpatch", "build", "libbngearth_gcpatch.so")
    if not IS_WIN and os.path.isfile(gc):
        cmd += ["--add-binary", f"{gc}{SEP}gcpatch"]
    # the live weather sounds' synth (tools/build_weathersynth.py; signed by the release workflow before this), next to
    # the modules where server/liveaudio.py looks (sys._MEIPASS). Linux: copied in after PyInstaller (bundle_weathersynth)
    if IS_WIN and os.path.isfile(WEATHERSYNTH):
        cmd += ["--add-binary", f"{WEATHERSYNTH}{SEP}."]
    # our small Windows programs (tools/build_native.py --windows-helpers; signed before this too), where
    # apppaths.windows_helper looks. One that is not there: PowerShell does its work
    if IS_WIN:
        for exe in WIN_HELPERS:
            if os.path.isfile(exe):
                cmd += ["--add-binary", f"{exe}{SEP}."]
    # its thunder grain bank beside it (the release workflow's one pack for both platforms; weathersynth looks next to
    # itself). Data, not a binary: PyInstaller copies it as it is
    if IS_WIN and os.path.isfile(GRAIN_BANK):
        cmd += ["--add-data", f"{GRAIN_BANK}{SEP}."]
    # and the recorded rain / wind texture bank (`weathersynth texbank-pack`, the same job)
    if IS_WIN and os.path.isfile(TEX_BANK):
        cmd += ["--add-data", f"{TEX_BANK}{SEP}."]
    cmd.append(os.path.join(ROOT, "launcher.py"))
    subprocess.run(cmd, check=True, cwd=ROOT)
    return os.path.join(work, "dist")


WEATHERSYNTH = os.path.join(ROOT, "build", "weathersynth", "weathersynth.exe" if IS_WIN else "weathersynth")
WIN_HELPERS = [os.path.join(ROOT, "build", "winhelpers", exe)
               for exe in ("earth-consent.exe", "earth-game-query.exe", "earth-picker.exe")]
# the thunder grain bank (`weathersynth grainbank-pack`; the release workflow's grains job packs it once)
GRAIN_BANK = os.path.join(ROOT, "build", "weathersynth", "thunder_grains.bin")
# the recorded rain / wind texture bank (`weathersynth texbank-pack`; packed in the same job)
TEX_BANK = os.path.join(ROOT, "build", "weathersynth", "tex_bank.bin")


def bundle_weathersynth(dist):
    """Linux: the synth into the one-folder app's module folder (sys._MEIPASS: _internal), copied as it is. Not through
    PyInstaller's --add-binary: its dependency scan would bundle the build machine's libasound.so.2, whose compiled-in
    plugin path (Ubuntu's) misses the player's PipeWire / PulseAudio ALSA plugins on other distributions (SteamOS,
    Arch): the synth must load the system's own."""
    base = os.path.join(dist, NAME)
    internal = os.path.join(base, "_internal")
    folder = internal if os.path.isdir(internal) else base
    dst = os.path.join(folder, "weathersynth")
    shutil.copy2(WEATHERSYNTH, dst)
    os.chmod(dst, 0o755)
    if os.path.isfile(GRAIN_BANK):
        shutil.copy2(GRAIN_BANK, os.path.join(folder, "thunder_grains.bin"))
    if os.path.isfile(TEX_BANK):
        shutil.copy2(TEX_BANK, os.path.join(folder, "tex_bank.bin"))
    return dst


def appimage(dist, png, out, tool):
    appdir = os.path.join(os.path.dirname(dist), "AppDir")
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(os.path.join(dist, NAME), os.path.join(appdir, "usr", "lib", NAME), symlinks=True)
    # AppRun is the app itself (a link), not a shell script: an older copy hands over to this file (launcher.hand_over)
    # with its own bundle's LD_LIBRARY_PATH, and /bin/sh (bash on Arch, CachyOS, SteamOS) died under that bundle's
    # libreadline ("symbol lookup error: rl_trim_arg_from_keyseq"), so every update from 1.8.1 .. 1.8.2-beta.dev.226
    # fell back to the old copy (2026-11-07). The PyInstaller bootloader needs only libc, libdl, libz and libpthread.
    os.symlink(os.path.join("usr", "lib", NAME, NAME), os.path.join(appdir, "AppRun"))
    # the desktop file and the AppStream metadata (tools/appimage/<APP_ID>.appdata.xml) are named after its component
    # ID: appimagetool reads usr/share/metainfo/<desktop file name>.appdata.xml, and appstreamcli validate-tree wants
    # that name to be the ID and the desktop file in usr/share/applications too
    desktop = (f"[Desktop Entry]\nType=Application\nName={NAME}\nComment=Drive the real world in BeamNG.drive\n"
               "Exec=BeamNG.Earth\nIcon=beamng-earth\nCategories=Game;\nTerminal=false\n")
    apps, meta = os.path.join(appdir, "usr", "share", "applications"), os.path.join(appdir, "usr", "share", "metainfo")
    os.makedirs(apps)
    os.makedirs(meta)
    for d in (appdir, apps):
        with open(os.path.join(d, APP_ID + ".desktop"), "w") as f:
            f.write(desktop)
    shutil.copyfile(os.path.join(ROOT, "tools", "appimage", APP_ID + ".appdata.xml"),
                    os.path.join(meta, APP_ID + ".appdata.xml"))
    shutil.copyfile(png, os.path.join(appdir, "beamng-earth.png"))
    shutil.copyfile(png, os.path.join(appdir, ".DirIcon"))
    env = dict(os.environ, ARCH="x86_64")
    subprocess.run([tool, "--appimage-extract-and-run", appdir, out] if tool.endswith(".AppImage") else
                   [tool, appdir, out], check=True, env=env)


def verify_server_modules(executable):
    """Check the module archive inside each executable before signing or AppImage assembly."""
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(executable)
    modules = set()
    for name, entry in archive.toc.items():
        if entry[-1] == "z":
            modules.update(archive.open_embedded_archive(name).toc)
    missing = {"earthd", "blockworker", "threedmr", "fast", "jobtrace"} - modules
    if missing:
        sys.exit(f"Missing packaged server modules: {sorted(missing)}")


def verify_windows_helpers(executable):
    """The packed programs are byte for byte the signed ones from build/winhelpers."""
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(executable)
    for exe in filter(os.path.isfile, WIN_HELPERS):
        name = os.path.basename(exe)
        with open(exe, "rb") as f:
            if name not in archive.toc or archive.extract(name) != f.read():
                sys.exit(f"Missing or changed packaged Windows program: {name}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--appimagetool", default=shutil.which("appimagetool") or "appimagetool",
                    help="Linux: the appimagetool executable (or its .AppImage)")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--stock-bootloader", action="store_true",
                    help="Windows: PyInstaller's prebuilt bootloader even when tools/build_bootloader.py made one")
    ap.add_argument("--require-own-bootloader", action="store_true",
                    help="Windows: stop when tools/build_bootloader.py has not made one (CI)")
    ap.add_argument("--require-weathersynth", action="store_true",
                    help="stop when tools/build_weathersynth.py has not made the live weather sounds' synth (CI)")
    ap.add_argument("--require-windows-helpers", action="store_true",
                    help="Windows: stop when tools/build_native.py --windows-helpers has not made its programs (CI)")
    a = ap.parse_args()
    work = os.path.join(ROOT, "build", "app")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    os.makedirs(a.out, exist_ok=True)
    png, ico = make_icons(work)
    ver = version()
    if not os.path.isfile(WEATHERSYNTH):
        if a.require_weathersynth:
            sys.exit(f"no {WEATHERSYNTH}: run tools/build_weathersynth.py")
        print("WARNING: no live weather sounds' synth (tools/build_weathersynth.py): the Live setting falls back")
    if not os.path.isfile(GRAIN_BANK):
        if a.require_weathersynth:
            sys.exit(f"no {GRAIN_BANK}: run `weathersynth grainbank-pack --out {GRAIN_BANK}` in native/weathersynth")
        print("WARNING: no thunder grain bank: the live thunder falls back to the procedural model")
    if not os.path.isfile(TEX_BANK):
        if a.require_weathersynth:
            sys.exit(f"no {TEX_BANK}: run `weathersynth texbank-pack --out {TEX_BANK}` in native/weathersynth")
        print("WARNING: no texture bank: the Recorded rain plays from the mod's files, not live")
    missing = [os.path.basename(exe) for exe in WIN_HELPERS if not os.path.isfile(exe)] if IS_WIN else []
    if missing:
        if a.require_windows_helpers:
            sys.exit(f"no {', '.join(missing)}: run tools/build_native.py --windows-helpers")
        print(f"WARNING: no {', '.join(missing)} (tools/build_native.py --windows-helpers): PowerShell does the work")
    if IS_WIN:
        boot = None if a.stock_bootloader else own_bootloader()
        if boot:
            print(f"bootloader: {boot} (built from source)")
        elif a.require_own_bootloader:
            sys.exit("no bootloader built for this PyInstaller: run tools/build_bootloader.py")
        else:
            print("WARNING: PyInstaller's prebuilt bootloader (antivirus heuristics know it): "
                  "run tools/build_bootloader.py first")
        dist = pyinstaller(work, ico, onefile=True, ver=ver, boot=boot)
        out = os.path.join(a.out, f"{NAME}-{ver}.exe")
        verify_server_modules(os.path.join(dist, NAME + ".exe"))
        verify_windows_helpers(os.path.join(dist, NAME + ".exe"))
        shutil.copyfile(os.path.join(dist, NAME + ".exe"), out)
    else:
        dist = pyinstaller(work, ico, onefile=False)
        verify_server_modules(os.path.join(dist, NAME, NAME))
        if os.path.isfile(WEATHERSYNTH):
            print(f"bundled {bundle_weathersynth(dist)}")
        out = os.path.join(a.out, f"{NAME}-{ver}-x86_64.AppImage")
        appimage(dist, png, out, a.appimagetool)
    print(f"built {out} ({os.path.getsize(out) / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()

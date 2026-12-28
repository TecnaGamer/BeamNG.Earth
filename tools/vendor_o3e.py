#!/usr/bin/env python3
"""Copy open3dEarth's own reader of its instruction files into native/o3i/vendor, unchanged, so that both projects read
the files with the same code. Never edit the copies: change them in open3dEarth and run this again.

    python3 tools/vendor_o3e.py ../open3dEarth            # copy, and write vendor/SOURCE.json
    python3 tools/vendor_o3e.py --check                   # are the copies what SOURCE.json says?
    python3 tools/vendor_o3e.py ../open3dEarth --check    # ... and the same as that checkout's files?

SOURCE.json: the open3dEarth commit ("+worktree" when the files were not that commit's) and each copy's sha256.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(ROOT, "native", "o3i", "vendor")
CRATES = ("o3e-reader", "o3e-reader-host", "o3e-terrain")
RECORD = "SOURCE.json"


def files_under(top):
    """The files of a folder, relative with /, sorted. A link is refused: the copy would not be what it points to."""
    out = []
    for folder, dirs, names in os.walk(top):
        for name in dirs + names:
            if os.path.islink(os.path.join(folder, name)):
                sys.exit(f"a link: {os.path.join(folder, name)}")
        out += [os.path.relpath(os.path.join(folder, name), top).replace(os.sep, "/") for name in names]
    return sorted(out)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def upstream(checkout):
    """{path in vendor: bytes} of a checkout: the crates' sources (not their tests, one needs a file of that
    repository) and the licence."""
    native = os.path.join(checkout, "native")
    out = {"LICENSE": read(os.path.join(checkout, "LICENSE"))}
    for crate in CRATES:
        out[f"{crate}/Cargo.toml"] = read(os.path.join(native, crate, "Cargo.toml"))
        src = os.path.join(native, crate, "src")
        out.update({f"{crate}/src/{rel}": read(os.path.join(src, rel)) for rel in files_under(src)})
    return out


def commit(checkout):
    git = ["git", "-C", checkout]
    paths = ["LICENSE", *(f"native/{c}/{p}" for c in CRATES for p in ("Cargo.toml", "src"))]
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    changed = subprocess.run([*git, "status", "--porcelain", "--", *paths], check=True, capture_output=True, text=True)
    return head + ("+worktree" if changed.stdout.strip() else "")


def digests(files):
    return {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(files.items())}


def vendor(checkout):
    files = upstream(checkout)
    if os.path.isdir(VENDOR):
        for rel in files_under(VENDOR):
            if rel not in files:
                os.remove(os.path.join(VENDOR, rel))
    for rel, data in files.items():
        path = os.path.join(VENDOR, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    with open(os.path.join(VENDOR, RECORD), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"commit": commit(checkout), "files": digests(files)}, f, indent=1)
        f.write("\n")
    print(f"copied {len(files)} files")


def differences(checkout=None, vendor=VENDOR):
    """The paths in vendor that are not as recorded (or, with a checkout, not as there); [] when all are."""
    have = digests({rel: read(os.path.join(vendor, rel)) for rel in files_under(vendor) if rel != RECORD})
    want = [json.loads(read(os.path.join(vendor, RECORD)))["files"]]
    if checkout:
        want.append(digests(upstream(checkout)))
    return sorted({rel for w in want for rel in {*have, *w} if have.get(rel) != w.get(rel)})


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("checkout", nargs="?", help="a folder with open3dEarth's repository")
    ap.add_argument("--check", action="store_true", help="copy nothing, say what differs")
    a = ap.parse_args()
    if a.check:
        bad = differences(a.checkout)
        if bad:
            sys.exit("not the recorded copies: " + ", ".join(bad))
        print("the copies are as recorded")
    elif a.checkout:
        vendor(a.checkout)
    else:
        ap.error("which open3dEarth checkout?")


if __name__ == "__main__":
    main()

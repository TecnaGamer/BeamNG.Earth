#!/usr/bin/env python3
"""Compare stdout from the Linux, Wine and ARM digest_selftest binaries."""

import argparse
from pathlib import Path
import re


def read_digests(path):
    lines = path.read_bytes().splitlines()
    names = (b"MOD1", b"CLD1", b"MOD1+CLD1", b"EQ")
    if len(lines) != len(names):
        raise ValueError(f"{path} must contain four digest lines")
    for name, line in zip(names, lines):
        pattern = re.escape(name) + rb" SHA-256 [0-9a-f]{64}"
        if re.fullmatch(pattern, line) is None:
            raise ValueError(f"{path} has an invalid {name.decode()} digest line")
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for platform in ("linux", "wine", "arm"):
        parser.add_argument(platform, type=Path)
    args = parser.parse_args()

    try:
        linux = read_digests(args.linux)
        for platform, path in (("Wine", args.wine), ("ARM", args.arm)):
            for expected, actual in zip(linux, read_digests(path)):
                if actual != expected:
                    raise ValueError(
                        f"{platform} mismatch\n"
                        f"Linux {expected.decode()}\n"
                        f"{platform} {actual.decode()}"
                    )
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print("Linux, Wine and ARM digests match.")


if __name__ == "__main__":
    main()

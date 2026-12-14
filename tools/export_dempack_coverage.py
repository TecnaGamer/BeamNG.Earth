#!/usr/bin/env python3
"""Copy GeoPackage WKB from a pinned local source tarball into a DPC2 file.

dempack handles the geometry, CRS conversion and rasterisation. This tool only
unwraps the tar/SQLite/GeoPackage containers and records both checksums.
"""
import argparse
from contextlib import closing
import hashlib
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import struct
import tarfile
import tempfile


MAX_GPKG_BYTES = 1 << 30


def quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


class HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.md5()

    def read(self, size):
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def export(gpkg, output, tarball_md5):
    with gpkg.open("rb") as stream:
        md5 = hashlib.file_digest(stream, "md5").digest()
    with closing(sqlite3.connect(gpkg.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {
            name for _, name, kind, *_ in db.execute("PRAGMA main.table_list") if kind == "table"
        }
        tables &= {
            name for (name,) in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")
        }
        if not {"gpkg_geometry_columns", "gpkg_spatial_ref_sys"} <= tables:
            raise ValueError("expected real GeoPackage metadata tables")
        rows = db.execute(
            "SELECT c.table_name, c.column_name, c.srs_id, s.organization, s.organization_coordsys_id "
            "FROM gpkg_geometry_columns c JOIN gpkg_spatial_ref_sys s ON c.srs_id=s.srs_id "
            "WHERE upper(c.geometry_type_name) IN ('POLYGON','MULTIPOLYGON','GEOMETRY') "
            "ORDER BY c.table_name"
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("expected exactly one polygon coverage layer")
        table, column, local_srs, organization, epsg = rows[0]
        if table not in tables:
            raise ValueError("expected a real GeoPackage coverage table")
        if organization.upper() != "EPSG" or epsg not in (4326, 3857):
            raise ValueError(f"unsupported coverage CRS {organization}:{epsg}")
        out = output.open("xb")
        try:
            with out:
                out.write(b"DPC2" + struct.pack("<I", epsg) + md5 + tarball_md5)
                sql = f"SELECT {quote(column)} FROM {quote(table)} WHERE {quote(column)} IS NOT NULL ORDER BY rowid"
                for (blob,) in db.execute(sql):
                    if len(blob) < 8 or blob[:3] != b"GP\0":
                        raise ValueError("invalid GeoPackage geometry header")
                    flags = blob[3]
                    if flags & 16:
                        continue
                    srs = int.from_bytes(blob[4:8], "little" if flags & 1 else "big", signed=True)
                    if srs != local_srs or flags & 224:
                        raise ValueError("invalid or extended GeoPackage geometry")
                    envelope = (0, 4, 6, 6, 8)
                    layout = (flags >> 1) & 7
                    if layout >= len(envelope) or len(blob) <= 8 + 8 * envelope[layout]:
                        raise ValueError("invalid GeoPackage envelope")
                    wkb = blob[8 + 8 * envelope[layout]:]
                    out.write(struct.pack("<I", len(wkb)))
                    out.write(wkb)
                out.write(b"\0" * 4)
        except BaseException:
            output.unlink()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tarball-md5", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{32}", args.tarball_md5):
        parser.error("--tarball-md5 expects a lowercase 32-digit MD5")
    with tempfile.TemporaryDirectory(prefix="dempack-coverage-", dir=args.output.parent) as work:
        gpkg = Path(work) / "coverage.gpkg"
        with args.source.open("rb") as raw:
            stream = HashingReader(raw)
            with tarfile.open(fileobj=stream, mode="r|*") as source:
                for member in source:
                    if member.isfile() and PurePosixPath(member.name).name == "coverage.gpkg":
                        if not 0 <= member.size <= MAX_GPKG_BYTES:
                            raise ValueError("coverage.gpkg exceeds the 1 GiB extraction limit or has an invalid size")
                        with gpkg.open("xb") as out, source.extractfile(member) as content:
                            shutil.copyfileobj(content, out)
                        break
                else:
                    raise ValueError("no coverage.gpkg in source tarball")
            # tarfile can stop before EOF and may have read ahead internally.
            while stream.read(1 << 20):
                pass
        if stream.digest.hexdigest() != args.tarball_md5:
            raise ValueError("source tarball MD5 mismatch")
        export(gpkg, args.output, stream.digest.digest())


if __name__ == "__main__":
    main()

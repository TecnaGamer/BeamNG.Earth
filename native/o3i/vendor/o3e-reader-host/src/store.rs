//! One pinned build of a site, for hosts that read many tiles. The index is
//! checked once. Later calls trust only the digests taken from it.
use crate::{
    area_name,
    frame::{area_frame, AreaFrame},
    hex, read, site,
    Error::*,
    Result,
};
use o3e_reader::{container, digest::sha256, fmath, tables::parse_manifest, value::Value};
use std::{
    collections::BTreeMap,
    fs, io,
    path::{Path, PathBuf},
};

/// Width of a cell with facades, in metres.
pub const CELL_M: f64 = 128.;
/// Beyond this a level frame needs the slope of the geoid.
pub const MAX_EXTENT_M: f64 = 2000.;
const MAX_STORED: usize = 8 << 20;
// Real cells hold a few hundred kilobytes. Decoding takes some thirty times as much.
const MAX_RAW: usize = 4 << 20;
const MAX_MATERIALS: usize = 1 << 20;

pub struct Cell {
    pub root: [u8; 32],
    pub sha: String,
    /// Origin of the facades, if the cell has any.
    pub origin: Option<[f64; 3]>,
    pub bytes: usize,
    pub raw: usize,
    /// The cell has roofs or other merged geometry.
    pub geo: bool,
    /// Placement of the facades, column-major in glTF axes.
    pub frame: Option<[f64; 16]>,
}

pub struct Material {
    pub name: String,
    /// Colour texture relative to the site, named by its own digest.
    pub map: Option<String>,
    pub color: [f64; 3],
}

/// Plain data, so that threads can share it.
pub struct Site {
    pub area: String,
    /// Full digest of the index.
    pub pin: String,
    /// `sha256:` digest of the frame record, as in the index.
    pub frame_digest: String,
    pub tables_sha256: String,
    pub materials_sha256: String,
    pub frame: AreaFrame,
    /// Extent of the cells in level metres: east, north, east, north.
    pub level_box: [f64; 4],
    /// The checked bytes of `instr/facade_tables.json`.
    pub tables: Vec<u8>,
    pub materials: Vec<Material>,
    pub cells: BTreeMap<(i32, i32), Cell>,
    dir: PathBuf,
}

// The only published area. Several need a choice by the caller.
fn single_area(dir: &Path) -> Result<String> {
    let mut found = None;
    for entry in fs::read_dir(dir.join("tiles"))? {
        let entry = entry?;
        if !entry.path().join("latest.json").is_file() {
            continue;
        }
        let name = entry.file_name().into_string();
        let name = name.ok().filter(|s| area_name(s));
        if name.is_none() || found.is_some() {
            return Err(Unsupported("areas"));
        }
        found = name;
    }
    found.ok_or(Io(io::ErrorKind::NotFound))
}

fn materials(data: &[u8]) -> Result<Vec<Material>> {
    let bad = || Integrity("materials");
    let doc = parse_manifest(data).map_err(|_| bad())?;
    let mut rows = Vec::new();
    for (name, m) in doc.dict()? {
        let map = m.get("maps")?.map(|v| v.get("map")).transpose()?.flatten();
        let map = match map {
            None | Some(Value::Null) => None,
            Some(v) => {
                // No separators or dot names can leave the texture folder.
                let path = v.str()?;
                let file = path.strip_prefix("materials/").ok_or_else(bad)?;
                let (stem, kind) = file.split_once('.').ok_or_else(bad)?;
                if !area_name(stem) || !area_name(kind) {
                    return Err(bad());
                }
                Some(path.to_owned())
            }
        };
        rows.push(Material {
            name: name.to_string(),
            map,
            color: site::vector(m.field("color")?)?,
        });
    }
    Ok(rows)
}

impl Site {
    /// Open the current build, or exactly the build of `pin` even if a newer
    /// one was published since. `area` may be omitted if there is only one.
    pub fn open(dir: &Path, area: Option<&str>, pin: Option<&str>) -> Result<Site> {
        let dir = dir.canonicalize()?;
        let area = match area {
            Some(s) if area_name(s) => s.to_owned(),
            Some(_) => return Err(Usage),
            None => single_area(&dir)?,
        };
        let pin = match pin {
            Some(s) => {
                site::hash(s)?;
                s.to_owned()
            }
            None => site::latest(&dir, &area)?,
        };
        let index = site::index(&dir, &area, &pin, None)?;
        let mut cells = BTreeMap::new();
        let mut level_box = [f64::MAX, f64::MAX, f64::MIN, f64::MIN];
        site::walk(&index, |_, level, object| {
            if level != 2 {
                return Ok(());
            }
            let o = object.ok_or(Unsupported("no-instructions"))?;
            for i in 0..2 {
                level_box[i] = level_box[i].min(o.bbox[i]);
                level_box[i + 2] = level_box[i + 2].max(o.bbox[i + 2]);
            }
            let cell = Cell {
                root: o.root,
                sha: o.sha,
                origin: o.origin,
                bytes: o.bytes,
                raw: o.raw,
                geo: o.geo,
                frame: o.frame,
            };
            cells.insert(o.xy, cell);
            Ok(())
        })?;
        if cells.is_empty() {
            return Err(Unsupported("no-cells"));
        }
        let [e0, n0, e1, n1] = level_box;
        if fmath::hypot(e0.abs().max(e1.abs()), n0.abs().max(n1.abs())) > MAX_EXTENT_M {
            return Err(Unsupported("needs geoid term"));
        }

        let base = site::base(&area, &pin);
        let data = site::materials(&dir, &base, &index)?;
        if data.len() > MAX_MATERIALS {
            return Err(Unsupported("materials-size"));
        }
        let (tables, _) = site::tables(&dir, &index)?;
        let frame_digest = index.field("manifest")?.field("frame")?.str()?.to_owned();
        let record = read(&dir, &format!("{base}/frame.json"), 1 << 16).map_err(|e| match e {
            Io(io::ErrorKind::NotFound) => Unsupported("no frame.json"),
            e => e,
        })?;
        Ok(Site {
            frame: area_frame(&record, &frame_digest)?,
            frame_digest,
            tables_sha256: hex(&sha256(&tables)),
            materials_sha256: hex(&sha256(&data)),
            materials: materials(&data)?,
            tables,
            level_box,
            cells,
            area,
            pin,
            dir,
        })
    }

    /// Cells that touch the box (east, north, east, north) or adjoin one that
    /// does, sorted. A building or its roof can reach into the next cell.
    pub fn near(&self, level_box: [f64; 4]) -> Vec<(i32, i32)> {
        let [e0, n0, e1, n1] = level_box;
        let touches = |i: i32, lo: f64, hi: f64| {
            let low = f64::from(i) * CELL_M;
            low - CELL_M <= hi && low + 2. * CELL_M >= lo
        };
        self.cells
            .keys()
            .filter(|&&(x, y)| touches(x, e0, e1) && touches(y, n0, n1))
            .copied()
            .collect()
    }

    pub(crate) fn raw(&self, cell: &Cell) -> Result<Vec<u8>> {
        if cell.bytes > MAX_STORED || cell.raw > MAX_RAW {
            return Err(Unsupported("object-size"));
        }
        crate::stored(&self.dir, &cell.sha, cell.bytes, cell.raw)
    }

    /// The decoded object of one cell, checked down to its root.
    pub fn object(&self, cell: (i32, i32)) -> Result<Vec<u8>> {
        let cell = self.cells.get(&cell).ok_or(Integrity("missing-tile"))?;
        let bytes = self.raw(cell)?;
        container::read(&bytes, &cell.root)?;
        Ok(bytes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_site_is_shared_between_threads() {
        fn shared<T: Send + Sync>() {}
        shared::<Site>();
    }

    #[test]
    fn texture_paths_stay_in_their_folder() {
        let row = |map: &str| format!(r#"{{"a":{{"color":[1,0.5,0],"maps":{{"map":{map}}}}}}}"#);
        let ok = materials(row(r#""materials/0f.webp""#).as_bytes()).unwrap();
        assert_eq!(ok[0].map.as_deref(), Some("materials/0f.webp"));
        assert_eq!((&*ok[0].name, ok[0].color), ("a", [1., 0.5, 0.]));
        assert!(materials(row("null").as_bytes()).unwrap()[0].map.is_none());
        for map in [
            "../x.webp",
            "materials/../x",
            "materials/a/b.webp",
            "materials/..",
            "/etc/x",
            "",
        ] {
            let text = row(&format!("{map:?}"));
            assert!(materials(text.as_bytes()).is_err(), "{map}");
        }
    }
}

//! C-3a index and C-4a store. No manifest-supplied filename is opened.
use crate::{canonical, hex, read, Error::*, Result};
use o3e_reader::{
    container::MAX_OBJECT,
    digest::sha256,
    tables::{parse_manifest, Tables, RULES},
    value::Value,
};
use std::{collections::HashMap, path::Path};

pub struct Object {
    pub level: u8,
    pub xy: (i32, i32),
    pub origin: Option<[f64; 3]>,
    pub geo: bool,
    pub sha: String,
    pub root: [u8; 32],
    pub bytes: usize,
    pub raw: usize,
    /// Facade placement, column-major in glTF axes, applied after the origin.
    pub frame: Option<[f64; 16]>,
    /// Level metres: east, north, east, north.
    pub bbox: [f64; 4],
}

impl Object {
    pub fn read(&self, site: &Path) -> Result<Vec<u8>> {
        crate::stored(site, &self.sha, self.bytes, self.raw)
    }
}

pub struct Release {
    pub pin: String,
    pub tables: Tables,
    pub object: Object,
}

pub(crate) fn hash(s: &str) -> Result<[u8; 32]> {
    if s.len() != 64
        || !s
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err(Integrity("digest"));
    }
    let mut bytes = [0; 32];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).map_err(|_| Integrity("digest"))?;
    }
    Ok(bytes)
}

fn pin(data: &[u8]) -> Result<String> {
    let p = parse_manifest(data).map_err(|_| Integrity("pointer-json"))?;
    let sha = p.field("manifest_sha256")?.str()?;
    hash(sha)?;
    if p.dict()?.len() != 2 || p.field("build")?.str()? != &sha[..16] {
        return Err(Integrity("pointer"));
    }
    Ok(sha.to_owned())
}

pub fn latest(site: &Path, area: &str) -> Result<String> {
    pin(&read(
        site,
        &format!("tiles/{area}/latest.json"),
        MAX_OBJECT,
    )?)
}

pub(crate) fn vector<const N: usize>(value: &Value) -> Result<[f64; N]> {
    let list = value.list()?;
    if list.len() != N {
        return Err(Integrity("vector"));
    }
    let mut values = [0.; N];
    for (slot, v) in values.iter_mut().zip(list) {
        *slot = v.num()?;
    }
    Ok(values)
}

fn check_frame(value: &Value) -> Result<[f64; 16]> {
    // Column-major glTF. Check homogeneous row and proper orthonormal rotation.
    let m: [f64; 16] = vector(value)?;
    if [m[3], m[7], m[11], m[15]] != [0., 0., 0., 1.] {
        return Err(Integrity("frame"));
    }
    for i in 0..3 {
        for j in 0..3 {
            let dot: f64 = (0..3).map(|k| m[4 * k + i] * m[4 * k + j]).sum();
            if (dot - f64::from(i == j)).abs() > 1e-9 {
                return Err(Integrity("frame"));
            }
        }
    }
    let det = m[0] * (m[5] * m[10] - m[6] * m[9]) - m[4] * (m[1] * m[10] - m[2] * m[9])
        + m[8] * (m[1] * m[6] - m[2] * m[5]);
    if det <= 0. {
        return Err(Integrity("frame"));
    }
    Ok(m)
}

fn key(s: &str) -> Result<(u8, i32, i32)> {
    let mut parts = s.split('_');
    let bad = Integrity("tile-id");
    let lvl: u8 = parts.next().and_then(|p| p.parse().ok()).ok_or(bad)?;
    let mut coord = || {
        parts
            .next()
            .and_then(|p| p.parse::<i32>().ok())
            .ok_or(Integrity("tile-id"))
    };
    let (x, y) = (coord()?, coord()?);
    if lvl > 2 || format!("{lvl}_{x}_{y}") != s {
        return Err(Integrity("tile-id"));
    }
    Ok((lvl, x, y))
}

fn size(v: &Value) -> Result<usize> {
    let n = v.num()?;
    if n.fract() != 0. || !(1.0..=MAX_OBJECT as f64).contains(&n) {
        return Err(Integrity("size"));
    }
    Ok(n as usize)
}

const CELL: [f64; 3] = [2048., 512., 128.];

// Check the whole graph and visit every node in index order.
pub(crate) fn walk(
    index: &Value,
    mut visit: impl FnMut(&str, u8, Option<Object>) -> Result<()>,
) -> Result<()> {
    let mut children = HashMap::new();
    let mut roots = index.field("roots")?.list()?.iter();
    let mut framed = false;
    let nodes = index.field("nodes")?.list()?;
    for node in nodes {
        let id = node.field("id")?.str()?;
        let (level, x, y) = key(id)?;
        if node.field("lvl")?.num()? != f64::from(level)
            || children
                .insert((level, x, y), node.field("children")?.list()?.iter())
                .is_some()
        {
            return Err(Integrity("node"));
        }
        let bbox: [f64; 6] = vector(node.field("bbox")?)?;
        if (0..3).any(|i| bbox[i] > bbox[i + 3]) || node.field("err")?.num()? < 0. {
            return Err(Integrity("bounds"));
        }
        let geo = node.get("geo")?;
        let fac = node.get("fac")?;
        let obj = node.get("obj")?;
        for v in [Some(node), geo, obj].into_iter().flatten() {
            if v.get("frame")?.is_some() {
                return Err(Integrity("frame"));
            }
        }
        let cell = CELL[usize::from(level)];
        let expected = [f64::from(x) * cell, f64::from(y) * cell, 0.];
        for v in [geo, fac].into_iter().flatten() {
            if v.get("file")?.is_some()
                || v.get("root")?.is_some()
                || vector(v.field("origin")?)? != expected
            {
                return Err(Integrity("origin"));
            }
        }
        let mut placement = None;
        if let Some(f) = fac {
            if level != 2 {
                return Err(Integrity("facade-level"));
            }
            if let Some(frame) = f.get("frame")? {
                placement = Some(check_frame(frame)?);
                framed = true;
            }
        }
        if obj.is_some() != (geo.is_some() || fac.is_some()) {
            return Err(Integrity("classes"));
        }
        if node.get("file")?.is_some() || node.get("pack")?.is_some() {
            hash(node.field("sha256")?.str()?)?;
        } else if obj.is_none() {
            return Err(Integrity("missing-content"));
        }
        if let Some(o) = obj {
            if o.field("file")?.str()? != format!("o/{id}.o3i.br") {
                return Err(Integrity("logical-name"));
            }
            let sha = o.field("sha256")?.str()?;
            hash(sha)?;
            let root = hash(o.field("root")?.str()?)?;
            let bytes = size(o.field("bytes")?)?;
            let raw = size(o.field("raw")?)?;
            let object = Object {
                level,
                xy: (x, y),
                origin: fac.map(|_| expected),
                geo: geo.is_some(),
                sha: sha.to_owned(),
                root,
                bytes,
                raw,
                frame: placement,
                bbox: [bbox[0], -bbox[5], bbox[3], -bbox[2]],
            };
            visit(id, level, Some(object))?;
        } else {
            visit(id, level, None)?;
        }
    }
    // Reconstruct build.link_nodes in index order, including negative cells.
    for node in nodes {
        let id = node.field("id")?.str()?;
        let (level, x, y) = key(id)?;
        let siblings = if level == 0 {
            &mut roots
        } else {
            children
                .get_mut(&(level - 1, x.div_euclid(4), y.div_euclid(4)))
                .ok_or(Integrity("hierarchy"))?
        };
        if siblings.next().map(Value::str).transpose()? != Some(id) {
            return Err(Integrity("hierarchy"));
        }
    }
    if roots.len() != 0 || children.values().any(|v| v.len() != 0) {
        return Err(Integrity("hierarchy"));
    }
    let requires = index.field("requires")?.list()?;
    let supported = match requires {
        [a] => !framed && a.str()? == "o3e-tile-o3i@2",
        [a, b] => framed && a.str()? == "o3e-tile-o3i@2" && b.str()? == "o3e-facade-frame@1",
        _ => false,
    };
    if !supported {
        return Err(Unsupported("requires"));
    }
    Ok(())
}

pub(crate) fn base(area: &str, pin: &str) -> String {
    format!("tiles/{area}/{}", &pin[..16])
}

/// The index of one build, checked against its full digest.
pub(crate) fn index(site: &Path, area: &str, pin_sha: &str, want: Option<&str>) -> Result<Value> {
    let build = &pin_sha[..16];
    let base = base(area, pin_sha);
    if pin(&read(site, &format!("{base}/pin.json"), MAX_OBJECT)?)? != pin_sha {
        return Err(Integrity("release"));
    }
    let index = parse_manifest(&read(site, &format!("{base}/index.json"), MAX_OBJECT)?)
        .map_err(|_| Integrity("index-json"))?;
    if hex(&canonical::digest(&index)?) != pin_sha
        || index.field("build")?.str()? != build
        || index.field("area")?.str()? != area
        || index.get("manifest_sha256")?.is_some()
    {
        return Err(Integrity("manifest"));
    }
    let meta = index.field("manifest")?;
    let objects = index.field("objects")?;
    if index.field("schema")?.str()? != "o3e.web.index"
        || index.field("version")?.num()? != 1.
        || meta.field("version")?.num()? != 1.
        || objects.field("format")?.num()? != 2.
        || objects.field("encoding")?.str()? != "br"
        || objects.field("dir")?.str()? != "o"
        || objects.field("worker")?.str()? != "instr/tile_worker.mjs"
        || index.get("facades")?.is_some()
        || index.get("geoms")?.is_some()
    {
        return Err(Unsupported("format"));
    }
    let frame = meta.field("frame")?.str()?;
    hash(frame.strip_prefix("sha256:").ok_or(Integrity("frame"))?)?;
    let crs = meta.field("crs_epsg")?.num()?;
    if want.is_some_and(|s| s != frame)
        || crs <= 0.
        || crs.fract() != 0.
        || vector(meta.field("cell_m")?)? != CELL
        || index.field("axes")?.str()? != "glTF (x, y, z) = (east, up, -north) metres, level frame"
    {
        return Err(Integrity("frame"));
    }
    hash(meta.field("daylight_sha256")?.str()?)?;
    let plan = meta.field("store_plan_sha256")?;
    if !matches!(plan, Value::Null) {
        hash(plan.str()?)?;
    }
    Ok(index)
}

pub(crate) fn materials(site: &Path, base: &str, index: &Value) -> Result<Vec<u8>> {
    let bad = Integrity("materials");
    if index.field("materials")?.str()? != "materials.json" {
        return Err(bad);
    }
    let expected = hash(index.field("manifest")?.field("materials_sha256")?.str()?)?;
    let data = read(site, &format!("{base}/materials.json"), MAX_OBJECT)?;
    if sha256(&data) != expected {
        return Err(bad);
    }
    Ok(data)
}

pub(crate) fn tables(site: &Path, index: &Value) -> Result<(Vec<u8>, Tables)> {
    const PATH: &str = "instr/facade_tables.json";
    let objects = index.field("objects")?;
    if objects.field("style")?.str()? != RULES
        || objects.field("tables")?.str()? != PATH
        || objects.field("quant")?.str()? != "u16-pos/i8-nrm/f16-uv@1"
    {
        return Err(Unsupported("rules"));
    }
    let expected = hash(objects.field("tables_sha256")?.str()?)?;
    if hash(objects.field("files")?.field(PATH)?.str()?)? != expected {
        return Err(Integrity("table-pin"));
    }
    let data = read(site, PATH, MAX_OBJECT)?;
    let mut tables = Tables::default();
    tables.load(&data, &expected)?;
    Ok((data, tables))
}

/// Everything one tile needs. `manifest` refuses any other current build.
pub fn resolve(
    site: &Path,
    area: &str,
    id: &str,
    manifest: Option<&str>,
    frame: Option<&str>,
) -> Result<Release> {
    key(id)?;
    let pin_sha = latest(site, area)?;
    if manifest.is_some_and(|s| s != pin_sha) {
        return Err(Integrity("stale"));
    }
    let index = index(site, area, &pin_sha, frame)?;
    let mut selected = None;
    walk(&index, |name, _, object| {
        if name == id {
            selected = Some(object.ok_or(Unsupported("no-instructions"))?);
        }
        Ok(())
    })?;
    let object = selected.ok_or(Integrity("missing-tile"))?;
    materials(site, &base(area, &pin_sha), &index)?;
    let tables = match object.origin {
        Some(_) => tables(site, &index)?.1,
        None => Tables::default(),
    };
    Ok(Release {
        pin: pin_sha,
        tables,
        object,
    })
}

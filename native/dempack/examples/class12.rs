//! Build the legacy Mapterhorn z12 class map from offline, checksum-pinned inputs.
//! The shared modules also supply the full pack builder.
#![allow(dead_code)]
#[path = "../src/archive.rs"]
mod archive;
#[path = "../src/coverage.rs"]
mod coverage;
#[path = "../src/formats.rs"]
mod formats;
#[path = "../src/grid.rs"]
mod grid;

use archive::{hilbert_xy, zoom_start, Archive};
use coverage::{Coverage, Inventory, Kind};
use formats::{Class, Classes};
use grid::{Rect, Z};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

#[derive(Deserialize)]
struct Input {
    path: PathBuf,
    sha256: String,
}

impl Input {
    fn read(&self, root: &Path) -> Result<Vec<u8>> {
        let path = root.join(&self.path);
        let data = fs::read(&path)?;
        if format!("{:x}", Sha256::digest(&data)) != self.sha256 {
            return Err(format!("SHA-256 mismatch on {}", path.display()).into());
        }
        Ok(data)
    }
}

#[derive(Deserialize)]
struct Source {
    id: String,
    #[serde(rename = "type")]
    kind: Kind,
    resolution_m: f64,
    licence: String,
    attribution: String,
}

#[derive(Deserialize)]
struct PolygonInput {
    #[serde(flatten)]
    export: Input,
    tarball_md5: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Inputs {
    release: String,
    coverage_index: Input,
    registry: Input,
    #[serde(default)]
    polygons: BTreeMap<String, PolygonInput>,
}

fn tile_class(
    inventory: &Inventory,
    coverage: Option<&Coverage>,
    id: u64,
    x: u32,
    y: u32,
) -> Result<Class> {
    if inventory.candidate(id) {
        let Some(coverage) = coverage else {
            // The buffered index establishes possible DTM coverage only.
            return Ok(Class::P);
        };
        if let Some(mask) = coverage.raster(Rect::tile(x, y))? {
            if mask.iter().all(|&p| p != 0) {
                return Ok(Class::D);
            }
            if mask.iter().any(|&p| p != 0) {
                return Ok(Class::P);
            }
        }
    }
    Ok(if inventory.other(id) {
        // Preserve uncertain non-GLO inputs, including mixed products.
        Class::Sea
    } else if inventory.glo(id) {
        Class::G
    } else {
        Class::Sea
    })
}

fn build(input: &Path, output: &Path, index_only: bool) -> Result<()> {
    let root = input.parent().unwrap_or(Path::new("."));
    let inputs: Inputs = serde_json::from_slice(&fs::read(input)?)?;
    if inputs.release.trim().is_empty() {
        return Err("a pinned Mapterhorn release is required".into());
    }
    let mut registry = BTreeMap::new();
    for row in serde_json::from_slice::<Vec<Source>>(&inputs.registry.read(root)?)? {
        if row.id.is_empty()
            || !row.resolution_m.is_finite()
            || row.resolution_m <= 0.0
            || row.licence.trim().is_empty()
            || row.attribution.trim().is_empty()
            || registry.insert(row.id, row.kind).is_some()
        {
            return Err("invalid or duplicate elevation source registry entry".into());
        }
    }
    if registry.get("glo30") != Some(&Kind::Dsm) {
        return Err("registry must identify glo30 as dsm".into());
    }

    // Parse the verified bytes, even if the input path is replaced during a build.
    let mut index = tempfile::NamedTempFile::new()?;
    index.write_all(&inputs.coverage_index.read(root)?)?;
    let inventory = Inventory::load(&mut Archive::open(index.path())?, &registry)?;
    if inventory.dtms.is_empty() {
        return Err("no national DTM sources found in the z12 coverage index".into());
    }
    let mut geometry = Coverage::default();
    let coverage = if index_only {
        if !inputs.polygons.is_empty() {
            return Err("index-only mode takes no polygon inputs".into());
        }
        None
    } else {
        if !inventory.dtms.iter().eq(inputs.polygons.keys()) {
            return Err("supply exactly one DPC2 export for every DTM in the z12 index".into());
        }
        for (i, (id, polygon)) in inputs.polygons.iter().enumerate() {
            let mut export = tempfile::NamedTempFile::new()?;
            export.write_all(&polygon.export.read(root)?)?;
            geometry
                .load(export.path(), u16::try_from(i + 1)?, &polygon.tarball_md5)
                .map_err(|e| format!("{id}: {e}"))?;
        }
        Some(&geometry)
    };

    let mut classes = Classes::new();
    let mut counts = [0usize; 4];
    let start = zoom_start(Z);
    for id in start..zoom_start(Z + 1) {
        if !(inventory.candidate(id) || inventory.glo(id)) {
            counts[0] += 1;
            continue;
        }
        let (x, y) = hilbert_xy(Z, id - start);
        let class = tile_class(&inventory, coverage, id, x, y)?;
        classes.set(x, y, class);
        counts[class as usize] += 1;
    }
    let data = classes.encode();
    let folder = output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut file = tempfile::NamedTempFile::new_in(folder)?;
    file.write_all(&data)?;
    file.persist_noclobber(output)?;
    println!(
        "{} {}: 0={} G={} D={} P={}, sha256={:x}",
        inputs.release,
        if index_only { "index-only" } else { "exact" },
        counts[0],
        counts[1],
        counts[2],
        counts[3],
        Sha256::digest(data),
    );
    Ok(())
}

fn main() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let (Some(input), Some(output)) = (args.next(), args.next()) else {
        return Err("usage: class12 INPUTS.json OUTPUT.bin [--index-only]".into());
    };
    let index_only = match (args.next(), args.next()) {
        (None, None) => false,
        (Some(flag), None) if flag == "--index-only" => true,
        _ => return Err("usage: class12 INPUTS.json OUTPUT.bin [--index-only]".into()),
    };
    build(Path::new(&input), Path::new(&output), index_only)
}

#[cfg(test)]
mod tests {
    use super::*;
    use archive::{fixture, tile_id};
    use serde_json::json;

    #[test]
    fn exact_polygon_coverage_creates_d_and_p_and_replays_bytes() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        let z12_y = 2048;
        let index = root.join("coverage.pmtiles");
        fixture::write(
            &index,
            0,
            (2048..=2050)
                .map(|x| {
                    (
                        tile_id(Z, x, z12_y),
                        1,
                        br#"{"national": {}, "glo30": {}}"#.to_vec(),
                    )
                })
                .collect(),
        )?;

        // One tile completely covered, half of the next one, and a buffered
        // candidate with no exact data. EPSG:3857 keeps the fixture on the tile grid.
        let side = 2.0 * std::f64::consts::PI * grid::RADIUS / grid::TILES as f64;
        let mut wkb = vec![1];
        for n in [3u32, 1, 5] {
            wkb.extend(n.to_le_bytes());
        }
        for (x, y) in [
            (0.0, 0.0),
            (side * 1.5, 0.0),
            (side * 1.5, -side),
            (0.0, -side),
            (0.0, 0.0),
        ] {
            wkb.extend(x.to_le_bytes());
            wkb.extend(y.to_le_bytes());
        }
        let mut export = b"DPC2".to_vec();
        export.extend(3857u32.to_le_bytes());
        export.extend([0; 32]);
        export.extend((wkb.len() as u32).to_le_bytes());
        export.extend(wkb);
        export.extend([0; 4]);

        let registry = br#"[
            {"id":"glo30","type":"dsm","resolution_m":30,"licence":"fixture","attribution":"fixture"},
            {"id":"national","type":"dtm","resolution_m":20,"licence":"fixture","attribution":"fixture"}
        ]"#;
        fs::write(root.join("registry.json"), registry)?;
        fs::write(root.join("national.dpc"), &export)?;
        let config = json!({
            "release": "fixture",
            "coverage_index": {"path": "coverage.pmtiles", "sha256": format!("{:x}", Sha256::digest(fs::read(index)?))},
            "registry": {"path": "registry.json", "sha256": format!("{:x}", Sha256::digest(registry))},
            "polygons": {
                "national": {"path": "national.dpc", "sha256": format!("{:x}", Sha256::digest(export)), "tarball_md5": "0".repeat(32)}
            }
        });
        let inputs = root.join("inputs.json");
        fs::write(&inputs, serde_json::to_vec(&config)?)?;
        let first = root.join("first.bin");
        let second = root.join("second.bin");
        build(&inputs, &first, false)?;
        build(&inputs, &second, false)?;
        let bytes = fs::read(first)?;
        assert_eq!(bytes, fs::read(second)?);
        let classes = Classes::decode(&bytes)?;
        assert_eq!(classes.get(2048, z12_y), Class::D);
        assert_eq!(classes.get(2049, z12_y), Class::P);
        assert_eq!(classes.get(2050, z12_y), Class::G);
        assert_eq!(classes.get(2051, z12_y), Class::Sea);
        Ok(())
    }
}

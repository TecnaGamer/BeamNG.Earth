//! Checks how far the buildings of a site can be drawn one by one. Prints
//! counts, areas and shares only: no id, name or coordinate.
#![forbid(unsafe_code)]
use o3e_reader_host::{
    buildings::{Batch, RoofArea},
    store::Site,
    Error::{self, *},
};
use std::{
    collections::BTreeMap,
    io::{self, Write},
    path::PathBuf,
    process::ExitCode,
};

/// Width of a zoom 17 tile at 39 degrees latitude.
const WINDOW_M: f64 = 237.;
const BLOCK: i32 = 4;
const COVERS: [(f64, &str); 7] = [
    (0.5, "below_0.50"),
    (0.9, "0.50_to_0.90"),
    (0.97, "0.90_to_0.97"),
    (0.999, "0.970_to_0.999"),
    (1.001, "0.999_to_1.001"),
    (1.1, "1.001_to_1.100"),
    (f64::INFINITY, "above_1.10"),
];

#[derive(Default)]
struct Report {
    cells: u32,
    unreadable_cells: u32,
    buildings: u32,
    osm_id: u32,
    closed_ring: u32,
    accepted: u32,
    roof: RoofArea,
    full_vertices: u64,
    plain_vertices: u64,
    refused: BTreeMap<&'static str, u32>,
    cover: BTreeMap<&'static str, u32>,
    materials: BTreeMap<&'static str, u64>,
    /// Vertices of the full and the plain form.
    windows: BTreeMap<(i64, i64), [u64; 2]>,
}

/// Triangles are counted by these words. The names themselves can hold more.
fn class(name: &str) -> &'static str {
    let name = name.strip_prefix("o3e_v_").unwrap_or(name);
    for (prefix, class) in [
        ("facade_generic_roof", "roof_main"),
        ("rc_", "roof_coloured"),
        ("roof_", "roof_parts"),
        ("gen_roof", "roof_steep"),
        ("lib_roof", "roof_steep"),
        ("gen_detail", "detail_atlas"),
        ("lib_stone", "trim_stone"),
        ("gen_wall", "wall_generated"),
    ] {
        if name.starts_with(prefix) {
            return class;
        }
    }
    if !name.starts_with("lib_wall") {
        return "other";
    }
    for (word, class) in [
        ("painted", "wall_painted"),
        ("render", "wall_render"),
        ("stucco", "wall_render"),
        ("concrete", "wall_concrete"),
        ("brick", "wall_brick"),
        ("stone", "wall_stone"),
        ("marble", "wall_stone"),
    ] {
        if name.contains(word) {
            return class;
        }
    }
    "wall_other"
}

fn audit(site: &Site) -> Result<Report, Error> {
    let mut out = Report::default();
    // Blocks bound the memory. Owners do not depend on them.
    let mut blocks: BTreeMap<(i32, i32), Vec<(i32, i32)>> = BTreeMap::new();
    for &(x, y) in site.cells.keys() {
        let block = (x.div_euclid(BLOCK), y.div_euclid(BLOCK));
        blocks.entry(block).or_default().push((x, y));
    }
    for cells in blocks.values() {
        let batch = Batch::load(site, cells)?;
        out.cells += cells.len() as u32;
        out.unreadable_cells += cells
            .iter()
            .filter(|c| batch.skipped().contains_key(c))
            .count() as u32;
        let roof = batch.roof_area();
        out.roof.total += roof.total;
        out.roof.unowned += roof.unowned;
        out.roof.double += roof.double;
        for b in batch.list()? {
            out.buildings += 1;
            let key = b.id[2].split_once('/');
            out.osm_id += u32::from(
                b.id[1] == "org.osm.overpass"
                    && key.is_some_and(|(kind, n)| {
                        matches!(kind, "way" | "relation") && n.parse::<u64>().is_ok()
                    }),
            );
            let closed = b.refuse != Some("ring");
            out.closed_ring += u32::from(closed);
            if closed && b.refuse != Some("area") {
                let bin = COVERS.iter().find(|(top, _)| b.cover < *top);
                *out.cover
                    .entry(bin.map_or("above_1.10", |c| c.1))
                    .or_default() += 1;
            }
            if let Some(reason) = b.refuse {
                *out.refused.entry(reason).or_default() += 1;
                continue;
            }
            out.accepted += 1;
            out.full_vertices += u64::from(b.n_full);
            out.plain_vertices += u64::from(b.n_plain);
            for part in batch.full(&b)? {
                *out.materials.entry(class(&part.name)).or_default() += part.t.len() as u64;
            }
            let [x, y, ..] = b.foot[0];
            let window = |v: f64| (v / WINDOW_M).floor() as i64;
            let sum = out.windows.entry((window(x), window(y))).or_default();
            sum[0] += u64::from(b.n_full);
            sum[1] += u64::from(b.n_plain);
        }
    }
    Ok(out)
}

fn object<K: std::fmt::Display, V: std::fmt::Display>(
    rows: impl IntoIterator<Item = (K, V)>,
) -> String {
    let rows: Vec<_> = rows
        .into_iter()
        .map(|(k, v)| format!("\"{k}\":{v}"))
        .collect();
    format!("{{{}}}", rows.join(","))
}

impl Report {
    fn rows(&self) -> Vec<(&'static str, String)> {
        // Windows are sorted by size, so that their order tells no place.
        let mut full: Vec<_> = self.windows.values().map(|w| w[0]).collect();
        let mut plain: Vec<_> = self.windows.values().map(|w| w[1]).collect();
        full.sort_by(|a, b| b.cmp(a));
        plain.sort_by(|a, b| b.cmp(a));
        let order = COVERS
            .iter()
            .filter_map(|(_, k)| Some((*k, self.cover.get(k)?)));
        vec![
            ("cells", self.cells.to_string()),
            ("unreadable_cells", self.unreadable_cells.to_string()),
            ("buildings", self.buildings.to_string()),
            ("osm_id", self.osm_id.to_string()),
            ("closed_ring", self.closed_ring.to_string()),
            ("accepted", self.accepted.to_string()),
            ("refused", object(&self.refused)),
            ("roof_cover", object(order)),
            ("roof_m2", format!("{:.1}", self.roof.total)),
            ("roof_unowned_m2", format!("{:.1}", self.roof.unowned)),
            ("roof_double_m2", format!("{:.1}", self.roof.double)),
            ("full_vertices", self.full_vertices.to_string()),
            ("plain_vertices", self.plain_vertices.to_string()),
            ("window_full_vertices", format!("{full:?}")),
            ("window_plain_vertices", format!("{plain:?}")),
            ("material_triangles", object(&self.materials)),
        ]
    }
}

fn run() -> Result<(), Error> {
    let mut site = None;
    let mut json = false;
    for arg in std::env::args_os().skip(1) {
        if arg == "--json" && !json {
            json = true;
        } else if site.is_none() {
            site = Some(PathBuf::from(arg));
        } else {
            return Err(Usage);
        }
    }
    let rows = audit(&Site::open(&site.ok_or(Usage)?, None, None)?)?.rows();
    let mut out = io::stdout().lock();
    if json {
        writeln!(out, "{}", object(rows))?;
    } else {
        for (name, value) in rows {
            writeln!(out, "{name}: {value}")?;
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let Err(err) = run() else {
        return ExitCode::SUCCESS;
    };
    let (status, class, mut detail) = err.describe();
    if err == Usage {
        detail = "o3e-audit SITE [--json]".into();
    }
    let _ = writeln!(io::stderr().lock(), "{class} {detail}");
    ExitCode::from(status)
}

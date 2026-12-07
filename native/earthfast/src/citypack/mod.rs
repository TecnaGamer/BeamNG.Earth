//! City packs' buildings (server/citypackbuildings.py, BNE_CITY_PACKS names the packs, off by default): a pack is a
//! folder of tables (server/data/citypacks/<id>/: its area, zones, rules, archetypes and facade-sheet atlas, see
//! tables.rs). Inside a pack's area a footprint gets one of the pack's archetypes (zone, floors, area, class, the
//! hand-drawn neighbourhoods, parks, known stores, open heights), and its walls and roof are drawn as bands of the
//! archetype's facade sheets, one quad per wall floor. Nothing here names a city: every city-specific value is in the
//! pack's tables, `pack.json` included.
//!
//! Ported from a Python building engine and checked against its output on the fixtures in `fixtures/<pack>/` (tests/):
//! the seeds and Python's own geometry helpers bit for bit; repaired rings and the shapely replacements within 1e-9 m;
//! designs within 1e-9; meshes (the fixtures hold rounded numbers) within 1.5e-4 m, UVs within 1.5e-5. The seed hash
//! and the geometry keep Python's float semantics (hash.rs, geom.rs).
//!
//! Every random choice is a hash of the building's seed (hash.rs: BLAKE2b-64 of a repr of the seed and the keys).
//!
//! Where two enabled packs' areas overlap, the server asks them in the order BNE_CITY_PACKS lists them, so the first
//! one wins (citypackbuildings.pack_at).

pub mod arrange; // noding and faces of a closed curve (what GEOS does inside make_valid and buffer)
pub mod classify;
pub mod geom;
pub mod hash;
pub mod mesh;
pub mod model;
pub mod pick;
pub mod shape; // the three polygon operations of the mesher: repair, inset, contains
pub mod simplify; // topology-preserving Douglas-Peucker (GEOS')
pub mod tables;
#[cfg(test)]
mod tests;

use std::collections::HashMap;
use std::sync::{OnceLock, RwLock};

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;

use mesh::Sink;
use model::{Building, Design};
use tables::{Tables, Vocab};

/// The loaded packs by id: each read once, kept for the process (a pack's tables never change while it runs).
static PACKS: OnceLock<RwLock<HashMap<String, &'static Tables>>> = OnceLock::new();

fn packs() -> &'static RwLock<HashMap<String, &'static Tables>> {
    PACKS.get_or_init(|| RwLock::new(HashMap::new()))
}

fn tables(pack: &str) -> PyResult<&'static Tables> {
    packs()
        .read()
        .unwrap()
        .get(pack)
        .copied()
        .ok_or_else(|| PyRuntimeError::new_err(format!("citypack_load() was not called for pack {pack:?}")))
}

/// Load the tables of pack `pack` once from `files` {name: bytes} (its folder's data files as the server read them,
/// citypackbuildings._snapshot); later calls for the same pack change nothing. A missing or malformed file raises.
#[pyfunction]
pub fn citypack_load(pack: &str, files: HashMap<String, PyBackedBytes>) -> PyResult<()> {
    if packs().read().unwrap().contains_key(pack) {
        return Ok(());
    }
    let bytes: HashMap<&str, &[u8]> = files.iter().map(|(name, data)| (name.as_str(), &data[..])).collect();
    let t = std::panic::catch_unwind(|| Tables::from_files(&bytes))
        .map_err(|e| e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default())
        .and_then(|r| r)
        .map_err(|why| PyValueError::new_err(format!("city pack {pack:?}: {why}")))?;
    packs().write().unwrap().entry(pack.to_string()).or_insert_with(|| Box::leak(Box::new(t)));
    Ok(())
}

/// Whether (lat, lon) (degrees) is inside the pack's area (the union of its area polygons).
#[pyfunction]
pub fn citypack_in_area(pack: &str, lat: f64, lon: f64) -> PyResult<bool> {
    Ok(classify::area::in_area(tables(pack)?, lat, lon))
}

/// (the Design as JSON, its height in m) of a Building (JSON, model.rs: what the map says of the footprint, its class
/// and facade material as the map gives them), its roof the one the mesher draws, or None (not the pack's). A footprint
/// the map gives neither floors nor a height takes the open heights' floors (known::open_floors).
#[pyfunction]
pub fn citypack_classify(pack: &str, building: &str) -> PyResult<Option<(String, f64)>> {
    let mut b: Building = serde_json::from_str(building).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let t = tables(pack)?;
    // the map's class and facade material in the rules' words (rules.json `vocab`), for their `use` and `material`
    b.use_ = Vocab::word(&t.rules.vocab.use_, &b.cls);
    b.material = Vocab::word(&t.rules.vocab.material, &b.facade_material);
    b.floors = b.floors.filter(|f| *f > 0);
    if b.floors.is_none() && b.height.is_none() {
        b.floors = classify::known::open_floors(t, b.lat, b.lon).filter(|f| *f > 0);
    }
    let Some(mut d) = classify::classify(t, &b) else { return Ok(None) };
    let ring: Vec<(f64, f64)> = b.ring.iter().map(|p| (p[0], p[1])).collect();
    let drawn = mesh::drawn_roof(&ring, &d);
    classify::set_drawn_roof(t, &mut d, drawn);
    Ok(Some((serde_json::to_string(&d).map_err(|e| PyValueError::new_err(e.to_string()))?, d.height())))
}

type Drawn = (Vec<(String, f64, f64, f64)>, Vec<usize>, Vec<f64>, Vec<f64>);

/// One building's mesh: (looks [(material, r, g, b)], ops [kind, points, look] flat (0 quad, 1 tri, 2 poly), P xyz flat,
/// UV flat). `design` from `citypack_classify` of the same pack, `ring` x, y flat (tile metres, ccw), `lod` "full",
/// "lite" or "collision".
#[pyfunction]
pub fn citypack_draw(pack: &str, design: &str, ring: Vec<f64>, base_z: f64, bottom_z: f64, lod: &str) -> PyResult<Drawn> {
    let d: Design = serde_json::from_str(design).map_err(|e| PyValueError::new_err(e.to_string()))?;
    if !mesh::LODS.contains(&lod) {
        return Err(PyValueError::new_err(format!("lod {lod}")));
    }
    let ring: Vec<(f64, f64)> = ring.chunks_exact(2).map(|c| (c[0], c[1])).collect();
    let mut s = Sink::new();
    mesh::draw(&mut s, &tables(pack)?.atlas, &ring, &d, base_z, bottom_z, lod);
    let looks = s.raw_looks.iter().map(|l| (l.0.clone(), l.1[0], l.1[1], l.1[2])).collect();
    Ok((looks, s.ops.iter().flatten().copied().collect(), s.p, s.uv))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(citypack_load, m)?)?;
    m.add_function(wrap_pyfunction!(citypack_in_area, m)?)?;
    m.add_function(wrap_pyfunction!(citypack_classify, m)?)?;
    m.add_function(wrap_pyfunction!(citypack_draw, m)?)?;
    Ok(())
}

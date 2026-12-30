//! Python ownership stays with the modules whose caches are configured.
use super::profile;
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::{PyDict, PyTuple},
};

#[pyfunction]
fn ram_road_processes(cpus: i64, gb: f64) -> i64 {
    profile::road_processes(cpus, gb)
}

#[pyfunction]
fn ram_worker_ceilings(small: bool, gb: Option<f64>, tier: Option<&str>, limit: f64) -> (i64, i64) {
    profile::ceilings(small, gb, tier, limit)
}

#[pyfunction]
fn ram_desktop_caches(limit: f64, dem: i64, packed: bool, packed_tiles: i64) -> (i64, Option<i64>) {
    profile::desktop_caches(limit, dem, packed, packed_tiles)
}

#[pyfunction]
fn ram_small_caches(gb: Option<f64>, tier: &str) -> (i64, i64, i64, i64, bool, (f64, i64)) {
    let p = profile::small_caches(gb, tier);
    (p.dem, p.data, p.walls, p.facts, p.lean, p.far)
}

#[pyfunction]
fn ram_imagery(gb: Option<f64>, lean: bool, finished: i64, decoded: i64) -> PyResult<(i64, i64)> {
    profile::imagery(gb, lean, finished, decoded).map_err(|message| {
        if gb.is_some_and(f64::is_nan) {
            PyValueError::new_err(message)
        } else {
            PyOverflowError::new_err(message)
        }
    })
}

#[pyfunction]
fn ram_lean_caches(images: i64, tiles: i64, range_bytes: i64, sea: i64) -> (i64, i64, i64, i64) {
    profile::lean_caches(images, tiles, range_bytes, sea)
}

#[pyfunction]
fn ram_scale_far(
    far: (f64, i64),
    radii: &Bound<'_, PyDict>,
    textures: &Bound<'_, PyDict>,
) -> PyResult<()> {
    let (scale, max_tex) = far;
    // Replace only values, keeping each outer dictionary and its key order.
    for (cells, table) in radii.iter() {
        let result = PyDict::new(radii.py());
        for (level, k) in table.cast::<PyDict>()?.iter() {
            result.set_item(level, k.extract::<f64>()? * scale)?;
        }
        radii.set_item(cells, result)?;
    }
    for (cells, tex) in textures.iter() {
        let sizes = tex.extract::<Vec<i64>>()?;
        textures.set_item(
            cells,
            PyTuple::new(textures.py(), sizes.into_iter().map(|s| s.min(max_tex)))?,
        )?;
    }
    Ok(())
}

#[pyfunction]
fn ram_low_free_gb(gb: Option<f64>) -> f64 {
    profile::low_free_gb(gb)
}

#[pyfunction]
fn ram_tree_mb(gb: Option<f64>) -> f64 {
    profile::tree_mb(gb)
}

#[pyfunction]
fn ram_tree_should_shed(mine: f64, total: f64, n: i64, budget: f64, floor: i64) -> bool {
    profile::tree_should_shed(mine, total, n, budget, floor)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    super::host::py::register(m)?;
    m.add("RAM_PROFILE_ABI", 1)?;
    let defaults = PyDict::new(m.py());
    macro_rules! expose {
        ($($name:ident),* $(,)?) => {$(
            defaults.set_item(stringify!($name),profile::$name)?;
        )*}
    }
    expose!(
        TINY_GB,
        SMALL_DEM_TILES,
        SMALL_WALL_CELLS,
        SMALL_MAPDATA_MB,
        SMALL_BIG_GB,
        SMALL_LOW_MAPDATA_MB,
        TINY_DEM_TILES,
        TINY_MAPDATA_MB,
        SMALL_ROAD_PROCESSES,
        SMALL_FAR_K,
        SMALL_FAR_TEX,
        FIN_MB_PER_GB,
        SMALL_FIN_MB,
        SMALL_FIN_DECODED,
        LEAN_DEM_TILES,
        LEAN_MAPDATA_MB,
        LEAN_WALL_CELLS,
        LEAN_FACTS_CELLS,
        LEAN_FIN_MB,
        LEAN_FIN_DECODED,
        LEAN_IMAGERY_TILES,
        LEAN_PMTILES_MB,
        LEAN_RANGEREAD_MB,
        LEAN_SEA_CELLS,
        LEAN_FAR_K,
        LEAN_FAR_TEX,
        EMERGENCY_DEM_TILES,
        EMERGENCY_MAPDATA_MB,
        EMERGENCY_FAR_K,
        EMERGENCY_FAR_TEX,
        LEAN_SHED_MB,
        LEAN_ROTATE_MB,
        EMERGENCY_SHED_MB,
        EMERGENCY_ROTATE_MB,
        SMALL_FACTS_CELLS,
        SMALL_SHED_MB,
        TINY_SHED_MB,
        LOW_FREE_FRAC,
        LOW_FREE_MIN_GB,
        LOW_FREE_MAX_GB,
        SMALL_ROTATE_MB,
        TREE_FRAC,
        TREE_MIN_MB
    );
    defaults.set_item(
        "ROAD_PROCESSES_BY_CPU",
        PyTuple::new(m.py(), profile::ROAD_PROCESSES_BY_CPU)?,
    )?;
    m.add("RAM_PROFILE_DEFAULTS", defaults)?;
    m.add_function(wrap_pyfunction!(ram_road_processes, m)?)?;
    super::allocator::py::register(m)?;
    m.add_function(wrap_pyfunction!(ram_worker_ceilings, m)?)?;
    m.add_function(wrap_pyfunction!(ram_desktop_caches, m)?)?;
    m.add_function(wrap_pyfunction!(ram_small_caches, m)?)?;
    m.add_function(wrap_pyfunction!(ram_imagery, m)?)?;
    m.add_function(wrap_pyfunction!(ram_lean_caches, m)?)?;
    m.add_function(wrap_pyfunction!(ram_scale_far, m)?)?;
    m.add_function(wrap_pyfunction!(ram_low_free_gb, m)?)?;
    m.add_function(wrap_pyfunction!(ram_tree_mb, m)?)?;
    m.add_function(wrap_pyfunction!(ram_tree_should_shed, m)?)?;
    Ok(())
}

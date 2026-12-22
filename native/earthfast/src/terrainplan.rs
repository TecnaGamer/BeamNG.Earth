//! Terrain material planning boundary. The caller supplies parsed Lua tables
//! and constructs Pack objects only for the distinct sources emitted here.
mod core;
use self::core::{Fields, Input, Materials, Pack};
use pyo3::prelude::*;
use std::collections::BTreeMap;

#[pyfunction]
fn terrain_slot(fields: Fields, slot: &str, px: usize, what: &str) -> Vec<Pack> {
    let mut result = Vec::new();
    core::slot(&fields, slot, px, what, None, |p| result.push(p));
    result
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn terrain_plan(
    py: Python<'_>,
    level: Materials,
    stock: Materials,
    fallback: Materials,
    runtime: Materials,
    layers: Vec<String>,
    steps: BTreeMap<usize, Fields>,
    sizes: Vec<usize>,
    dimensions: (usize, usize, usize),
    root: String,
    wet_only: bool,
    active: Option<usize>,
) -> (Vec<Pack>, Vec<(String, Vec<usize>)>) {
    let (detail, macro_px, default) = dimensions;
    let input = Input {
        level,
        stock,
        fallback,
        runtime,
        layers,
        steps,
        sizes,
        detail,
        macro_px,
        default,
        root,
    };
    py.detach(move || {
        let plan = input.plan(active, wet_only);
        (plan.packs, plan.wet)
    })
}

#[pyfunction]
fn terrain_base_map(path: &str, size: usize, default: usize) -> String {
    core::base(path, size, default)
}

#[pyfunction]
fn terrain_order(rows: Vec<(String, String, usize, bool)>, active: Option<usize>) -> Vec<String> {
    core::order(rows, active)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_PLAN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_slot, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_plan, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_base_map, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_order, m)?)?;
    Ok(())
}

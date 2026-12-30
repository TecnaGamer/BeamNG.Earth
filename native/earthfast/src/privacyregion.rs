//! The launcher and world server share the same local choice of consent defaults.
mod core;

use pyo3::prelude::*;

#[pyfunction]
pub fn privacy_region() -> (&'static str, bool) {
    core::region()
}

#[pyfunction]
#[pyo3(signature = (zone, country=None))]
pub fn privacy_decide(zone: &str, country: Option<&str>) -> (&'static str, bool) {
    core::decide(zone, country.unwrap_or_default())
}

//! Map zooms for one ENU anchor. Compute the projected circumference once.
//! L0 uses the terrain data. More distant levels sample half the vertex
//! spacing, capped at z14. Keep each log2 and ceil together: subtracting
//! integer levels after rounding can change a zoom near a power of two.
#[derive(Clone, Debug, Copy, PartialEq, Eq)]
pub struct Zooms {
    pub levels: [u32; 11],
    pub global: u32,
}

pub fn plan(lat: f64, cells: u32, fine: u32) -> Zooms {
    let angle = lat.abs().min(85.0511287798).to_radians();
    let circumference = 40075016.686 * libm::cos(angle).max(1e-6);
    let zoom =
        |pixel: f64, cap| (libm::log2(circumference / (512. * pixel)).ceil() as u32).min(cap);
    let mut levels = [0; 11];
    levels[0] = zoom(1.25, fine);
    for (i, z) in levels.iter_mut().enumerate().skip(1) {
        let side = (256_u32 << i) as f64;
        *z = zoom(side / cells as f64 / 2., 14);
    }
    // The nearest global tiles correspond to level three, with a 2048 m edge.
    let global = libm::log2(circumference / (0.7 * 2048.)).floor() as u32;
    Zooms { levels, global }
}

use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};

#[pyfunction]
fn anchor_lod(
    py: Python<'_>,
    lat: f64,
    cells: u32,
    fine: i64,
) -> PyResult<(i64, Bound<'_, PyDict>, u32)> {
    if lat.is_nan() || cells == 0 {
        return Err(PyValueError::new_err("invalid anchor or grid"));
    }
    let zooms = plan(lat, cells, fine.clamp(0, u32::MAX as i64) as u32);
    let terrain = i64::from(zooms.levels[0]).min(fine);
    let levels = PyDict::new(py);
    for (level, zoom) in zooms.levels.iter().enumerate().skip(1) {
        levels.set_item(level, *zoom)?;
    }
    // Existing workers serialize the far levels first, then the shared L0.
    levels.set_item(0, terrain)?;
    Ok((terrain, levels, zooms.global))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ANCHOR_LOD_ABI", 1)?;
    m.add_function(wrap_pyfunction!(anchor_lod, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn terrain_and_far_caps_are_independent() {
        let a = plan(0., 32, 16);
        assert_eq!(a.levels, [16, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5]);
        assert_eq!(a.global, 14);
        let b = plan(0., 32, 15);
        assert_eq!(b.levels[0], 15);
        assert_eq!(a.levels[1..], b.levels[1..]);
        assert_eq!(plan(45., 64, 16), a);
    }
    #[test]
    fn polar_clamp_matches_both_hemispheres() {
        let edge = plan(90., 32, 16);
        assert_eq!(edge, plan(-85.0511287798, 32, 16));
        assert_eq!(edge.levels, [13, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1]);
        assert_eq!(edge.global, 11);
    }
}

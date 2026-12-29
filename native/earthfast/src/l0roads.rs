//! NumPy boundary for the provisional terrain worker.
mod flatten;
use flatten::{Road, Settings};
use numpy::{PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray2};
use pyo3::prelude::*;

/// u (ny, nx) [row = y index, col = x index]: heights of the lattice x0 + sq * col, y0 + sq * row, changed in place.
/// Roads: polyline k is pts[starts[k] .. starts[k + 1]] (m, 2) in the same plane; core[k] its flat half width (m),
/// sigma[k] / median_m[k] its profile smoothing (m), rank[k] its class rank. A road ending within join_reach m of a
/// higher rank's core, or of an equal rank's away from that one's ends (a T junction), takes that road's height there
/// (when they differ by at most join_max_dz m), eased in along it at join_grade over join_ease_min .. join_taper m (the
/// grading's junction snap, grading.JUNCTION_*); the higher ranks are laid over the lower by their ease (a main road
/// keeps its height across a side road's mouth), equal ranks blend by 1 / (1 + (d / blend_r)^blend_pow) (grading.BLEND_R).
/// t_min / t_max / slope_run: the ease back to the ground beyond the core, slope_run x the height change, between t_min
/// and t_max m. step: m between profile stations. blur_m: the targets rounded over this (a Gaussian's sigma, m; 0: not). Returns (samples changed, the largest |change| m, ends joined).
#[pyfunction]
#[pyo3(signature = (u, x0, y0, sq, pts, starts, core, sigma, median_m, rank, t_min, t_max, slope_run, step,
                    join_reach, join_max_dz, join_grade, join_taper, join_ease_min, blend_r, blend_pow, blur_m))]
#[allow(clippy::too_many_arguments)]
pub fn l0_flatten(
    py: Python<'_>,
    mut u: PyReadwriteArray2<'_, f64>,
    x0: f64,
    y0: f64,
    sq: f64,
    pts: PyReadonlyArray2<'_, f64>,
    starts: PyReadonlyArray1<'_, i64>,
    core: PyReadonlyArray1<'_, f64>,
    sigma: PyReadonlyArray1<'_, f64>,
    median_m: PyReadonlyArray1<'_, f64>,
    rank: PyReadonlyArray1<'_, f64>,
    t_min: f64,
    t_max: f64,
    slope_run: f64,
    step: f64,
    join_reach: f64,
    join_max_dz: f64,
    join_grade: f64,
    join_taper: f64,
    join_ease_min: f64,
    blend_r: f64,
    blend_pow: f64,
    blur_m: f64,
) -> PyResult<(usize, f64, usize)> {
    let pts = pts.as_array();
    let starts = starts.as_array();
    let (core, sigma, median_m, rank) = (
        core.as_array(),
        sigma.as_array(),
        median_m.as_array(),
        rank.as_array(),
    );
    let nk = starts.len().saturating_sub(1);
    if core.len() < nk
        || sigma.len() < nk
        || median_m.len() < nk
        || rank.len() < nk
        || pts.shape()[1] < 2
    {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "l0_flatten: array lengths disagree",
        ));
    }

    let roads: Vec<_> = (0..nk)
        .map(|k| {
            let (a, b) = (
                starts[k].max(0) as usize,
                (starts[k + 1].max(0) as usize).min(pts.shape()[0]),
            );
            Road {
                points: (a..b).map(|i| [pts[[i, 0]], pts[[i, 1]]]).collect(),
                core: core[k],
                sigma: sigma[k],
                median_m: median_m[k],
                rank: rank[k],
            }
        })
        .collect();
    let settings = Settings {
        x0,
        y0,
        sq,
        t_min,
        t_max,
        slope_run,
        step,
        join_reach,
        join_max_dz,
        join_grade,
        join_taper,
        join_ease_min,
        blend_r,
        blend_pow,
        blur_m,
    };
    let mut grid = u.as_array_mut();
    py.detach(move || {
        let shape = grid.dim();
        if let Some(slice) = grid.as_slice_mut() {
            return flatten::flatten(slice, shape, &roads, settings);
        }
        // Preserve row order for Fortran, sliced and reversed views.
        let mut values: Vec<_> = grid.iter().copied().collect();
        let result = flatten::flatten(&mut values, shape, &roads, settings)?;
        for (dst, value) in grid.iter_mut().zip(values) {
            *dst = value;
        }
        Ok(result)
    })
    .map_err(pyo3::exceptions::PyValueError::new_err)
}

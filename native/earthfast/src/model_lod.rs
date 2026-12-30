//! Screen-size policy for an imported model and the procedural geometry it replaces.

use pyo3::prelude::*;

/// model_lod_sizes' interface and weights: one up when either changes (threedmr.MODEL_LOD_ABI with it, which is in the
/// road tiles' keys: the sizes are in the shapes).
pub const MODEL_LOD_ABI: u32 = 1;

// A conservative cost proxy for draw calls and unique texture pixels. These are relative weights,
// not milliseconds or a prediction of texture residency. Stock procedural materials are shared.
fn cost(triangles: u32, batches: u32, texels: u64) -> u64 {
    u64::from(triangles) + 16 * u64::from(batches) + texels.div_ceil(1024)
}

/// Lowest visible size and the projected size at which to keep the original detail. A switch of
/// zero means this model needs only one detail. Keep the default if no procedural mesh is available.
#[pyfunction]
pub fn model_lod_sizes(
    triangles: u32,
    batches: u32,
    texels: u64,
    procedural_triangles: u32,
    procedural_batches: u32,
) -> (u32, u32) {
    if procedural_triangles == 0 {
        return (2, 0);
    }
    let imported = cost(triangles, batches, texels);
    let procedural = cost(procedural_triangles, procedural_batches, 0);
    if imported <= procedural {
        return (1, 0);
    }
    // A small difference is a poor reason for a visible switch. Above double the estimated cost,
    // the larger threshold gives the expensive detail a shorter reach on the same camera settings.
    if imported < 2 * procedural {
        return (2, 0);
    }
    (2, (24 * imported / procedural).min(192) as u32)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cost_comparison_and_switch_bounds() {
        assert_eq!(model_lod_sizes(30, 1, 2048, 32, 1), (1, 0));
        assert_eq!(model_lod_sizes(30, 1, 2049, 32, 1), (2, 0));
        assert_eq!(model_lod_sizes(79, 1, 0, 32, 1), (2, 0));
        assert_eq!(model_lod_sizes(80, 1, 0, 32, 1), (2, 48));
        assert_eq!(model_lod_sizes(32, 1, 4096 * 4096, 32, 1), (2, 192));
        assert_eq!(model_lod_sizes(30, 1, 0, 0, 0), (2, 0));
    }
}

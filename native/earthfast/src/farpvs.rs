//! The far field's potentially visible set (the retro study's item C: Quake's PVS / Doom's REJECT for far textures):
//! which parts of the anchor's plane can be seen from a set of viewpoints (the player's terrain block and a look-ahead
//! round it, each eye at its ground plus a height), from coarse elevation rasters. A far tile whose footprint holds no
//! visible cell is hidden behind terrain from all of them and keeps a small texture (earthd's far PVS) until it is not.
//!
//! - far_pvs: the visibility of each ring's cells, in blocks of gran x gran cells, from each viewpoint.
//!
//! Conservative where it can be: the occluders come from the rings' min rasters with the unrefracted earth's drop (lower
//! than the ground), the targets from the max rasters with the refracted earth's (higher), so a cell is hidden only when
//! terrain that is surely there hides all the ground that may be there; a cell outside every ring is never hidden (the
//! caller treats a tile not wholly inside them as visible).
mod camera;
mod camera_api;
pub mod prepare;
use crate::dm::Dm;

mod bridge;
pub use bridge::far_pvs;
use numpy::PyReadonlyArray2;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

// Adapt the original interleaved test fixtures to the same native trace.
#[cfg(test)]
use numpy::ndarray::Array3;
#[cfg(test)]
struct Ring {
    lohi: Vec<[f32; 2]>,
    x0: f64,
    y0: f64,
    cell: f64,
    n: usize,
}

#[cfg(test)]
#[allow(clippy::too_many_arguments)]
fn run<const PACKED: bool>(rs: &[Ring], views: &[[f64; 3]], azimuths: usize, gran: usize, d0: f64, rmax: f64, r_occ: f64, r_tgt: f64)
       -> Vec<Array3<u8>> {
    use prepare::core::{self, rays};
    let planes: Vec<(Vec<_>, Vec<_>)> = rs.iter().map(|r| r.lohi.iter().map(|&[l, h]| (l, h)).unzip()).collect();
    let rings: Vec<_> = rs.iter().zip(&planes).map(|(r, (lo, hi))| core::Ring {
        lo, hi, n: r.n, x0: r.x0, y0: r.y0, cell: r.cell,
    }).collect();
    let rules = rays::Rules { azimuths, gran, d0, rmax, r_occ, r_tgt };
    rays::trace::<PACKED>(&rings, views, rules).unwrap().into_iter().map(|b| {
        Array3::from_shape_vec((views.len(), b.height, b.width), b.data).unwrap()
    }).collect()
}

// --- a set's texture sizes (farpvs.Set.tex_px / hidden) ---------------------------------------------------------------

mod size_api;
mod sizing;
pub use size_api::far_pvs_tex_px;

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::Array2;

    fn ring(n: usize, cell: f64, f: impl Fn(f64, f64) -> f32) -> (Array2<f32>, f64, f64, f64) {
        let x0 = -(n as f64) * cell / 2.0;
        let a = Array2::from_shape_fn((n, n), |(j, i)| f(x0 + (i as f64 + 0.5) * cell, x0 + (j as f64 + 0.5) * cell));
        (a, x0, x0, cell)
    }

    /// The OR of the views' visibility (one ring, its blocks).
    fn vis_of(lo: &Array2<f32>, x0: f64, cell: f64, views: &[[f64; 3]], gran: usize) -> Array2<u8> {
        let n = lo.nrows();
        let lohi = lo.iter().map(|&v| [v, v]).collect();
        let rs = vec![Ring { lohi, x0, y0: x0, cell, n }];
        let v = run::<false>(&rs, views, 1024, gran, 50.0, 1e9, 6.371e6, 7.3e6).remove(0);
        v.fold_axis(numpy::ndarray::Axis(0), 0u8, |&acc, &b| acc | b)
    }

    #[test]
    fn flat_ground_all_seen_within_the_horizon() {
        let (a, x0, _, cell) = ring(200, 100.0, |_, _| 0.0);
        // an eye at 1000 m over a flat sea sees ~113 km: the whole 20 km square (in blocks of 2 x 2 cells: a ray
        // stepping a cell at a time can pass a cell's corner without a sample in it)
        let v = vis_of(&a, x0, cell, &[[0.0, 0.0, 1000.0]], 2);
        assert_eq!(v.iter().filter(|&&b| b == 0).count(), 0);
        // ... and from 2 m: the sea's horizon is ~5 km away, the 1 km round the eye all seen
        let v = vis_of(&a, x0, cell, &[[0.0, 0.0, 2.0]], 2);
        assert!(v.slice(numpy::ndarray::s![45..55, 45..55]).iter().all(|&b| b == 1));
        assert_eq!(v[[50, 2]], 0);              // 9.5 km away: below it
    }

    #[test]
    fn a_wall_hides_what_is_behind_it() {
        // a 500 m wall at x = 2 km .. 2.2 km, ground at 0 elsewhere; the eye at 2 m at the origin
        let (a, x0, _, cell) = ring(200, 100.0, |x, _| if (2000.0..2200.0).contains(&x) { 500.0 } else { 0.0 });
        let v = vis_of(&a, x0, cell, &[[0.0, 0.0, 2.0]], 1);
        let at = |x: f64, y: f64| v[[((y - x0) / cell) as usize, ((x - x0) / cell) as usize]];
        assert_eq!(at(1000.0, 0.0), 1);         // before the wall
        assert_eq!(at(2050.0, 0.0), 1);         // the wall itself
        assert_eq!(at(6000.0, 0.0), 0);         // behind it
        assert_eq!(at(-6000.0, 0.0), 1);        // the other way
        // a second viewpoint high above sees over it (its own shadow right behind the wall: 2000 m / 2200 m slope)
        let v2 = vis_of(&a, x0, cell, &[[0.0, 0.0, 2.0], [0.0, 0.0, 2000.0]], 1);
        let at2 = |x: f64, y: f64| v2[[((y - x0) / cell) as usize, ((x - x0) / cell) as usize]];
        assert_eq!(at2(6000.0, 0.0), 1);
        assert_eq!(at2(2350.0, 0.0), 0);
    }

    #[test]
    fn granularity_ors_cells_and_views_apart() {
        let (a, x0, _, cell) = ring(200, 100.0, |x, _| if (2000.0..2200.0).contains(&x) { 500.0 } else { 0.0 });
        let v = vis_of(&a, x0, cell, &[[0.0, 0.0, 2.0]], 4);
        assert_eq!(v.nrows(), 50);
        let fine = vis_of(&a, x0, cell, &[[0.0, 0.0, 2.0]], 1);
        for j in 0..50 {
            for i in 0..50 {
                let any = (0..4).any(|dj| (0..4).any(|di| fine[[4 * j + dj, 4 * i + di]] == 1));
                assert_eq!(v[[j, i]] == 1, any);
            }
        }
        // two views in one call: each its own, the same as alone
        let n = a.nrows();
        let rs = vec![Ring { lohi: a.iter().map(|&v| [v, v]).collect(), x0, y0: x0, cell, n }];
        let both = run::<false>(&rs, &[[0.0, 0.0, 2.0], [0.0, 0.0, 2000.0]], 1024, 1, 50.0, 1e9, 6.371e6, 7.3e6).remove(0);
        let lone = run::<false>(&rs, &[[0.0, 0.0, 2000.0]], 1024, 1, 50.0, 1e9, 6.371e6, 7.3e6).remove(0);
        assert_eq!(both.index_axis(numpy::ndarray::Axis(0), 1), lone.index_axis(numpy::ndarray::Axis(0), 0));
        assert_ne!(both.index_axis(numpy::ndarray::Axis(0), 0), both.index_axis(numpy::ndarray::Axis(0), 1));
    }
}

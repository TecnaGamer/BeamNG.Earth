//! Offline placement tests. Also runnable directly using rustc --test.
#[path = "../src/vegscatter/core.rs"]
mod scatter;
use scatter::*;

fn rules() -> Rules {
    let mut p = [(0., 0.); 256];
    p[60] = (0., 1.);
    p[10] = (1., 0.);
    Rules {
        cover: [10, 60, 20, 30, 100, 50],
        ground: [1, 2, 3],
        understory: 10,
        bush_min: 1.,
        tree_min: 3.,
        edge_p: 1.,
        probability: p,
    }
}

#[test]
fn signed_cells_keep_their_wrapping_jitter() {
    for ((i, j), bits) in [
        ((-1, 0), 4595166584173863328),
        ((0, -2), 4600756877182907486),
        ((17, 13), 4600248474785234912),
        ((1 << 50, 4), 4601502608674681282),
    ] {
        assert_eq!(Cell(i, j).rand(11).to_bits(), bits);
    }
}

#[test]
fn dilation_matches_square_neighborhood_at_borders() {
    let (w, h) = (11, 7);
    let m = (0..w * h).map(|i| i % 19 == 2).collect::<Vec<_>>();
    for radius in 0..=14 {
        let got = dilate(&m, w, radius);
        for i in 0..w * h {
            let want = (0..w * h).any(|j| {
                m[j] && (i / w).abs_diff(j / w) <= radius && (i % w).abs_diff(j % w) <= radius
            });
            assert_eq!(got[i], want);
        }
    }
}

#[test]
fn edge_mask_requires_canopy_and_forest() {
    let raster = Canopy {
        transform: [-2., 1., 1., 1.],
        width: 4,
        height: 1,
        mask: &[true, false, true, true],
        heights: &[3., 6., 2.9, 4.],
        ground: None,
    };
    let g = Grid::generate([-2., 0., 2., 1.], 1., true, &raster, &rules()).unwrap();
    assert_eq!(g.cells.iter().map(|p| p.0).collect::<Vec<_>>(), [-2, 1]);
    let plan = Plan::choose(&g.cells, &g.x, &g.y, &[10, 50], &raster, &rules(), true);
    assert_eq!(plan.keep.len(), 1);
    let items = Items::make(&plan, &g.cells, &g.x, &g.y, true, [1, 2]);
    assert_eq!(items.kind, [1]);
    assert_eq!(items.size, [1.2 + 1.8 * g.cells[0].rand(24)]);
}

#[test]
fn bare_probes_town_exclusion_beaches_and_slope_keep_order() {
    let raster = Canopy {
        transform: [0., 1., 1., 1.],
        width: 9,
        height: 1,
        mask: &[false; 9],
        heights: &[0., 0., 0., 0., 0., 0., 0., 9., 9.],
        ground: Some(&[1, 2, 3, 0, 0, 0, 0, 0, 0]),
    };
    let g = Grid::generate([0., 0., 9., 1.], 1., false, &raster, &rules()).unwrap();
    let mut plan = Plan::choose(
        &g.cells,
        &g.x,
        &g.y,
        &[60, 60, 20, 60, 60, 60, 60, 60, 10],
        &raster,
        &rules(),
        false,
    );
    assert_eq!(plan.bare, [2, 3, 4, 5, 6]);
    plan.exclude_town(&[1, 2, 0, 0, 0]);
    let beach = plan.beach(&rules());
    assert_eq!(beach, [0, 1, 2, 3]);
    plan.reject(&beach, |k, _| k == 1);
    let rocks = plan.rocks(&rules());
    plan.slope(&g.cells, &rocks, &[0., f64::NAN, 0.2], [0.02, 0.1]);
    let items = Items::make(&plan, &g.cells, &g.x, &g.y, false, [1, 2]);
    assert_eq!(items.lon, [g.x[6], g.x[8]]);
    assert_eq!(items.kind, [2, 1]);
}

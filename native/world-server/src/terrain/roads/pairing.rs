//! The two carriageways of a divided road are found and sized by the Python
//! server's own rules. Here the layer's typed values become theirs.
use super::{
    dimensions::formulas as width,
    levels::np_sum,
    passes,
    specs::{Feature, Ground, Pairing, Spec},
};

#[rustfmt::skip]
#[allow(dead_code)]
#[path = "../../../../earthfast/src/roadnet/dualpair.rs"]
mod dualpair;
#[rustfmt::skip]
#[allow(dead_code)]
#[path = "../../../../earthfast/src/specs/dual.rs"]
mod shared;
use shared::{Beside, Dual, Road};

/// DUAL_GAP_M, DUAL_SHARE and DUAL_COS.
fn beside() -> Beside {
    Beside {
        gap: (4., 45.),
        share: 0.6,
        cos: libm::cos(25f64.to_radians()),
    }
}

pub(super) fn apply(
    features: &[Feature<'_>],
    ground: &mut [Option<Ground<'_>>],
    options: Pairing<'_>,
) {
    let Some(names) = options.names else { return };
    let rules = passes::rules();
    let mut specs: Vec<_> = (ground.iter())
        .map(|g| {
            let sp = g.as_ref()?.spec.shared();
            rules.widths.has(sp.cls, width::F_DUAL).then_some(sp)
        })
        .collect();
    let dual = Dual {
        rules,
        beside: beside(),
        left_hand: options.left_hand,
        revamped: None,
    };
    let road = |i: usize| Road {
        name: names[i],
        generated: features[i].generated.count.is_some_and(|n| n > 0),
        strict: options.european_tertiary.is_some_and(|v| v[i]),
        mapped: features[i].values.mapped(),
        both_sides: ground[i].as_ref().is_none_or(|g| g.developed_both),
    };
    let pairs = dual.pair(&mut specs, &road, |i| features[i].points.iter().copied());
    dual.one_sided(&mut specs, &pairs, &road);
    for (g, sp) in ground.iter_mut().zip(specs) {
        if let (Some(g), Some(sp)) = (g, sp) {
            g.spec = Spec::from_shared(g.spec.road.class, sp);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn measure(a: &[[f64; 2]], b: &[[f64; 2]]) -> Option<(f64, f64)> {
        shared::measure(a, b, &beside())
    }

    #[test]
    fn inclusive_limits_and_direction() {
        let a = [[0., 0.], [100., 0.]];
        for d in [4., 45.] {
            let b = [[100., d], [0., d]];
            assert_eq!(measure(&a, &b), Some((1., d)));
            assert_eq!(measure(&[a[1], a[0]], &b), Some((-1., d)));
        }
        for d in [3.999, 45.001] {
            assert_eq!(measure(&a, &[[0., d], [100., d]]), None);
        }
    }

    #[test]
    fn overlap_and_original_vertex_median() {
        let a = [[0., 0.], [40., 0.]];
        let b = [[10., 10.], [30., 10.]];
        assert_eq!(measure(&a, &b), Some((1., 200f64.sqrt())));
        let shifted = [[10.1, 10.], [30., 10.]];
        assert!(measure(&a, &shifted).is_some());
        let sparse = [[0., 0.], [400., 0.]];
        assert_eq!(
            measure(&sparse, &[[50., 10.], [350., 10.]]),
            Some((1., 2600f64.sqrt()))
        );
    }

    #[test]
    fn a_too_short_neighbour_is_no_pair() {
        // 11 samples, one every 10 m: 7 beside the neighbour are enough, 6 are not. At 45 m, the widest gap, none counts
        // past the neighbour's end
        let a = [[0., 0.], [100., 0.]];
        assert!(measure(&a, &[[0., 45.], [60., 45.]]).is_some());
        assert_eq!(measure(&a, &[[0., 45.], [59., 45.]]), None);
        assert_eq!(measure(&a, &[[41., -45.], [100., -45.]]), None);
    }

    #[test]
    fn first_tied_segment_and_empty_geometry() {
        let a = [[0., 0.], [10., 0.]];
        let b = [[0., 8.], [10., 8.], [10., 12.]];
        assert_eq!(measure(&a, &b), Some((1., 8.)));
        assert!(measure(&a, &[]).is_none());
        assert!(measure(&[[0., 0.]; 3], &b).is_none());
        assert!(measure(&a, &[[0., 8.]; 3]).is_none());
    }
}

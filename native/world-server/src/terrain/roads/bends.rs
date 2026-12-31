//! Pass-road and winding-road width adjustments. Apply after carriageway
//! pairing and urban corrections using only the first ring of a feature.
#[cfg(test)]
use super::surfaces::Kind;
use super::{
    dimensions::Road,
    levels::{np_sum, Ring},
    locations::Region,
    passes::{self, Bends, Pass, Winding},
};

#[path = "../../../../earthfast/src/specs/bends.rs"]
pub(super) mod kernel;
pub use kernel::{switchbacks, winding};

const SPAN: f64 = 20.;
const TURN: f64 = 150.;
const PASS: Pass = Pass {
    switchbacks: 3.,
    span: SPAN,
    turn: TURN,
    road: 6.,
};
const WINDING: Winding = Winding {
    deg_km: 500.,
    min_m: 800.,
    step: 20.,
};

#[derive(Clone, Copy, Debug)]
pub struct Options {
    pub mountain: bool,
    pub winding: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            mountain: true,
            winding: true,
        }
    }
}

/// The mountain flag also controls the grading shoulder, even when
/// the road was already narrower than the six-metre cap.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Adjustment {
    pub width: f64,
    pub mountain: bool,
}

impl Options {
    /// Pass the presence of a mapped width, including an out-of-range
    /// width rule. A missing region disables the measured width model.
    pub fn adjust(
        self,
        road: Road<'_>,
        first: Ring<'_>,
        width: f64,
        mapped: bool,
        median: Option<f64>,
        region: Option<Region>,
    ) -> Adjustment {
        let cap = region.and_then(|r| road.winding_cap(r));
        let bends = Bends {
            pass: self.mountain.then_some(PASS),
            winding: self.winding.then_some(WINDING),
            max_lanes: 2.,
        };
        let mut sp = passes::plain(road, width, median);
        sp.bends(
            &passes::rules(),
            &bends,
            mapped,
            cap.unwrap_or(f64::NAN),
            || first,
        );
        Adjustment {
            width: sp.width,
            mountain: sp.mountain,
        }
    }
}

/// Longitude, latitude, widened width and taper span at the middle
/// vertex of each contiguous run of tight bends.
pub fn hairpin_tapers(points: Ring<'_>, width: f64) -> Vec<[f64; 4]> {
    let mut out = Vec::new();
    if points.len() >= 3 {
        kernel::Line::new(points).apexes(SPAN, TURN, |i| {
            let [lon, lat] = points[i];
            out.push([lon, lat, width + 4., 22.]);
        });
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn road(class: &str) -> Road<'_> {
        Road {
            class,
            kind: Kind::Paved,
            urban: false,
            oneway: false,
            lanes: Some(2),
            link: false,
        }
    }

    #[test]
    fn hairpins_count_runs_and_preserve_narrow_passes() {
        let points = [
            [0., 0.],
            [0.001, 0.],
            [0.002, 0.],
            [0.002, 0.],
            [0.001, 0.],
            [0., 0.],
            [0.001, 0.],
            [0.002, 0.],
            [0.001, 0.],
            [0., 0.],
        ];
        assert_eq!(switchbacks(&points, SPAN, TURN), 3);
        assert_eq!(
            hairpin_tapers(&points, 6.),
            vec![
                [0.002, 0., 10., 22.],
                [0., 0., 10., 22.],
                [0.002, 0., 10., 22.]
            ]
        );
        let options = Options::default();
        let r = road("secondary");
        let adjust = |width, mapped| options.adjust(r, &points, width, mapped, None, None);
        assert_eq!(
            adjust(5., false),
            Adjustment {
                width: 5.,
                mountain: true
            }
        );
        assert_eq!(adjust(10., false).width, 6.);
        assert_eq!(
            adjust(10., true),
            Adjustment {
                width: 10.,
                mountain: false
            }
        );
    }

    #[test]
    fn winding_rule_keeps_one_way_roads_and_excludes_links() {
        let pts: Vec<_> = (0..25)
            .map(|i| [f64::from(i) * 0.0004, f64::from(i % 2) * 0.0004])
            .collect();
        let r = Road {
            oneway: true,
            ..road("trunk")
        };
        let adjust = |r, region| Options::default().adjust(r, &pts, 9.6, false, None, region);
        assert_eq!(adjust(r, Some(Region::Japan)).width, 6.5);
        assert_eq!(adjust(r, Some(Region::Us)).width, 7.);
        assert_eq!(adjust(r, None).width, 9.6);
        assert_eq!(
            adjust(Road { link: true, ..r }, Some(Region::Us)).width,
            9.6
        );
    }

    #[test]
    fn short_and_stationary_lines() {
        assert_eq!(switchbacks(&[], SPAN, TURN), 0);
        assert_eq!(winding(&[[1., 0.]; 5], 20.), (0., 0.));
        assert!(hairpin_tapers(&[[1., 0.]; 5], 6.).is_empty());
        let pair = [[0., 0.], [0., 0.0001]];
        assert_eq!(winding(&pair, 20.), (0., 0.0001 * 110540.));
        assert_eq!(winding(&pair, 0.), (0., 0.0001 * 110540.));
    }
}

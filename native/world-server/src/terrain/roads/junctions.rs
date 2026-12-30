//! Choose road and bridge lane counts after mapped counts, generated
//! highway runs and the optional cross-cell flow solve.
use super::{
    attributes::Row,
    flow::{Correction, Segment},
    lanes::Generated,
    levels::Ring,
    widths::Values,
};
use std::collections::HashMap;

#[derive(Clone, Copy)]
pub struct Road<'a> {
    first: Ring<'a>,
    highway: bool,
    ring: bool,
    link: bool,
    oneway: bool,
    count: Option<u8>,
}

impl<'a> Road<'a> {
    /// Supply the first ring of the first part, empty when absent. Unlike
    /// the full road span used for flow, other parts cannot form a junction.
    /// Keep even ineligible rows here. Only the selected output is filtered.
    pub fn new(
        row: Row,
        class: &str,
        first: Ring<'a>,
        values: Values,
        generated: Generated,
    ) -> Self {
        Self {
            first,
            highway: matches!(class, "motorway" | "trunk"),
            ring: row.ring,
            link: generated.link,
            oneway: values.oneway.is_some(),
            count: if values.osm_lanes.is_finite() {
                Some(values.osm_lanes as u8)
            } else {
                generated.count
            },
        }
    }

    fn fallback(self) -> Option<u8> {
        if self.ring {
            None
        } else if self.link {
            Some(if self.oneway { 1 } else { 2 })
        } else {
            self.highway.then_some(2)
        }
    }

    fn ends(self) -> Option<[Key; 2]> {
        (self.highway && self.first.len() >= 2).then(|| {
            [self.first[0], self.first[self.first.len() - 1]]
                .map(|point| point.map(|q| (q / 1e-5).round_ties_even() as i64))
        })
    }
}

type Key = [i64; 2];

// All we need from a bucket is a ramp and a through road distinct from
// the query. A loop whose ends share a key still counts as one road.
#[derive(Default)]
struct Bucket {
    link: bool,
    first: Option<usize>,
    multiple: bool,
}

#[derive(Default)]
struct Index(HashMap<Key, Bucket>);

impl Index {
    fn new(roads: &[Road<'_>]) -> Self {
        let mut index = Self::default();
        if !roads
            .iter()
            .any(|r| r.link && r.highway && r.first.len() >= 2)
        {
            return index;
        }
        for (i, r) in roads.iter().enumerate() {
            let Some(ends) = r.ends() else { continue };
            for key in ends {
                let node = index.0.entry(key).or_default();
                if r.link {
                    node.link = true;
                } else if *node.first.get_or_insert(i) != i {
                    node.multiple = true;
                }
            }
        }
        index
    }

    fn meets(&self, i: usize, r: Road<'_>) -> bool {
        if self.0.is_empty() || r.link {
            return false;
        }
        let Some(ends) = r.ends() else { return false };
        for [x, y] in ends {
            let (mut ramp, mut other) = (false, false);
            // Orthogonal neighbours only. Both witnesses must touch
            // the same end, but can be in different adjacent buckets.
            for key in [
                [x, y],
                [x.wrapping_add(1), y],
                [x.wrapping_sub(1), y],
                [x, y.wrapping_add(1)],
                [x, y.wrapping_sub(1)],
            ] {
                if let Some(node) = self.0.get(&key) {
                    ramp |= node.link;
                    other |= node.multiple || node.first.is_some_and(|j| i != j);
                    if ramp && other {
                        return true;
                    }
                }
            }
        }
        false
    }
}

pub fn ramp_junction(roads: &[Road<'_>]) -> Vec<bool> {
    let index = Index::new(roads);
    roads
        .iter()
        .enumerate()
        .map(|(i, &r)| index.meets(i, r))
        .collect()
}

/// Return one count per selected index in caller order, preserving
/// duplicates. Corrections may be borrowed from a cached home solve or
/// produced on demand. Ramp checks and flow need only one combined solve.
pub fn lane_counts<T: AsRef<[Correction]>>(
    roads: &[Road<'_>],
    selected: &[usize],
    segments: &[Segment<'_>],
    solve: impl FnOnce() -> Result<T, &'static str>,
) -> Result<Vec<Option<u8>>, &'static str> {
    if segments.len() != roads.len() {
        return Err("lane segments must match road layer");
    }
    if selected.iter().any(|&i| i >= roads.len()) {
        return Err("lane feature outside road layer");
    }
    let ramps = segments.iter().any(|s| s.check_ramp);
    let mut index = None;
    let mut wants_flow = |i: usize| {
        let r = roads[i];
        !r.highway || index.get_or_insert_with(|| Index::new(roads)).meets(i, r)
    };
    // The dev callback tests for an unresolved counted road anywhere in
    // the layer, including roads outside the selected bridge/ground subset.
    let maybe = || {
        roads
            .iter()
            .zip(segments)
            .any(|(r, s)| r.count.is_none() && s.direction != 0 && s.ends.is_some())
    };
    let corrections = if ramps
        || (maybe()
            && selected
                .iter()
                .any(|&i| roads[i].count.is_none() && wants_flow(i)))
    {
        let values = solve()?;
        if values.as_ref().len() != roads.len() {
            return Err("lane flow must match road layer");
        }
        Some(values)
    } else {
        None
    };
    Ok(selected
        .iter()
        .map(|&i| {
            let r = roads[i];
            let solved = corrections
                .as_ref()
                .map(|v| v.as_ref()[i])
                .unwrap_or_default();
            let fixed = if ramps { solved.ramp } else { None };
            fixed
                .or(r.count)
                .or_else(|| solved.flow.filter(|_| wants_flow(i)))
                .or_else(|| r.fallback())
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    const ZERO: [f64; 2] = [0., 0.];
    const MAIN: Road<'static> = Road {
        first: &[ZERO, [1., 0.]],
        highway: true,
        ring: false,
        oneway: true,
        link: false,
        count: None,
    };
    const RAMP: Road<'static> = Road {
        link: true,
        first: &[ZERO, [5., 0.]],
        ..MAIN
    };
    const COUNTED: Segment<'static> = Segment {
        id: "r",
        ends: Some([0., 0., 1., 0.]),
        direction: 1,
        count: None,
        link: false,
        default: Some(2),
        check_ramp: false,
    };

    #[test]
    fn both_witnesses_must_meet_the_same_end_and_exclude_self() {
        let before = Road {
            first: &[[-1., 0.], [0., 1e-5]],
            ..MAIN
        };
        let cross = Road {
            first: &[[1e-5, 0.], [3., 0.]],
            ..RAMP
        };
        assert_eq!(ramp_junction(&[MAIN, before, cross]), [true, false, false]);
        let diagonal = Road {
            first: &[[1e-5, -1e-5], [3., 0.]],
            ..RAMP
        };
        assert_eq!(ramp_junction(&[MAIN, before, diagonal]), [false; 3]);
        let at_end = Road {
            first: &[[1., 0.], [2., 0.]],
            ..RAMP
        };
        assert_eq!(ramp_junction(&[MAIN, before, at_end]), [false; 3]);
        let looped = Road {
            first: &[ZERO, ZERO],
            ..MAIN
        };
        assert_eq!(ramp_junction(&[looped, RAMP]), [false; 2]);
        assert_eq!(ramp_junction(&[looped, MAIN, RAMP]), [true, true, false]);
    }

    #[test]
    fn a_tie_rounds_to_even_and_short_rings_are_ignored() {
        let before = Road {
            first: &[[-1., 0.], ZERO],
            ..MAIN
        };
        let tie = Road {
            first: &[[1.5 * 1e-5, 0.], [3., 0.]],
            ..RAMP
        };
        assert!(!ramp_junction(&[MAIN, before, tie])[0]);
        let short = Road {
            first: &[ZERO],
            ..RAMP
        };
        assert!(!ramp_junction(&[MAIN, before, short])[0]);
    }

    #[test]
    fn ramp_correction_precedes_mapped_count_and_flow_only_changes_a_junction() {
        let roads = [
            MAIN,
            Road {
                count: Some(4),
                ..RAMP
            },
            MAIN,
            Road { first: &[], ..MAIN },
        ];
        let mut segments = [COUNTED; 4];
        segments[1].check_ramp = true;
        let got = lane_counts(&roads, &[3, 1, 2, 0, 1], &segments, || {
            let mut fixed = [Correction {
                flow: Some(3),
                ramp: None,
            }; 4];
            fixed[1].ramp = Some(1);
            Ok(fixed)
        })
        .unwrap();
        assert_eq!(got, [Some(2), Some(1), Some(3), Some(3), Some(1)]);
    }

    #[test]
    fn no_solve_for_mapped_counts_through_highways_or_uncounted_roads() {
        let roads = [
            MAIN,
            RAMP,
            Road {
                oneway: false,
                ..RAMP
            },
            Road {
                ring: true,
                first: &[],
                ..MAIN
            },
            Road {
                count: Some(4),
                highway: false,
                ..MAIN
            },
        ];
        let never = || -> Result<Vec<Correction>, &'static str> { panic!() };
        assert_eq!(
            lane_counts(&roads, &[0, 1, 2, 3, 4], &[COUNTED; 5], never).unwrap(),
            [Some(2), Some(1), Some(2), None, Some(4)]
        );
        let ordinary = [Road {
            highway: false,
            ..MAIN
        }];
        let uncounted = Segment {
            direction: 0,
            ..COUNTED
        };
        assert_eq!(
            lane_counts(&ordinary, &[0], &[uncounted], never).unwrap(),
            [None]
        );
        assert!(lane_counts(&ordinary, &[0], &[COUNTED], || Ok(Vec::new())).is_err());
        assert!(lane_counts(&ordinary, &[1], &[COUNTED], never).is_err());
        assert!(lane_counts(&ordinary, &[0], &[], never).is_err());
    }
}

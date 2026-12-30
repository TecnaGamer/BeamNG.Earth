//! Lane counts at merges and splits across a road cell and its neighbours.
#[path = "../../../../earthfast/src/roadlanes/flow.rs"]
mod kernel;

use super::{attributes::Row, lanes::Generated};

/// Endpoints in raw geometry order, even for a reversed one-way road.
#[derive(Clone, Copy)]
pub struct Segment<'a> {
    pub id: &'a str,
    pub ends: Option<[f64; 4]>,
    pub direction: i8,
    pub count: Option<u8>,
    pub link: bool,
    pub default: Option<u8>,
    pub check_ramp: bool,
}

/// Width evidence is evaluated after rejecting right-of-way widths, but
/// before clipping OSM widths to the 2..40 m range used by road specs.
#[derive(Clone, Copy)]
pub struct RampEvidence<'a> {
    pub enabled: bool,
    pub has_width: bool,
    pub turn_lanes: [Option<&'a str>; 4],
    /// Keys from all merged way parts. Even an empty tagged value counts.
    pub part_keys: &'a [&'a str],
}

impl Row {
    pub fn segment<'a>(
        self,
        id: &'a str,
        class: &str,
        points: &[[f64; 2]],
        lanes: Generated,
        evidence: impl FnOnce() -> RampEvidence<'a>,
    ) -> Segment<'a> {
        let ends = (points.len() >= 2).then(|| {
            let [x, y] = points[0];
            let [u, v] = points[points.len() - 1];
            [x, y, u, v]
        });
        let mut result = Segment {
            id,
            ends,
            direction: 0,
            count: None,
            link: false,
            default: None,
            check_ramp: false,
        };
        if !self.road {
            return result;
        }
        let Some(d) = lanes.oneway else {
            return result;
        };
        result.default = Some(match class {
            "motorway" | "trunk" => 2,
            "primary" | "secondary" => 1,
            _ => return result,
        });
        result.direction = if d < 0. { -1 } else { 1 };
        result.count = lanes.count;
        result.link = lanes.link;
        if class == "motorway"
            && lanes.link
            && lanes
                .count
                .is_some_and(|k| f64::from(k) >= kernel::RAMP_RULE_MIN_LANES)
        {
            let e = evidence();
            result.check_ramp = e.enabled
                && !e.has_width
                && e.turn_lanes.iter().flatten().all(|v| v.is_empty())
                && !e.part_keys.iter().any(|k| k.starts_with("turn:lanes"));
        }
        result
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Correction {
    pub flow: Option<u8>,
    pub ramp: Option<u8>,
}

/// Neighbours are supplied in map order. If no local segment can use a
/// result, do not materialize any neighbouring layers.
pub fn resolve<'a>(
    home: &[Segment<'a>],
    neighbours: impl FnOnce() -> Vec<&'a [Segment<'a>]>,
    max_lanes: u8,
) -> Vec<Correction> {
    if !home.iter().any(|r| r.direction != 0 && r.ends.is_some()) {
        return vec![Correction::default(); home.len()];
    }
    let others = neighbours();
    let total = home.len() + others.iter().map(|cell| cell.len()).sum::<usize>();
    let rows = home
        .iter()
        .chain(others.into_iter().flatten())
        .map(|s| kernel::Input {
            id: s.id.trim_end_matches('\0'),
            ends: s.ends,
            attrs: [
                f64::from(s.direction),
                s.count.map_or(f64::NAN, f64::from),
                u8::from(s.link).into(),
                s.default.map_or(f64::NAN, f64::from),
            ],
            ramp: s.check_ramp,
        });
    let (flow, ramp) = kernel::cells(home.len(), total, rows, f64::from(max_lanes));
    home.iter()
        .zip(flow)
        .zip(ramp)
        .map(|((r, v), fixed)| Correction {
            flow: (!r.link && v.is_finite()).then_some(v as u8),
            ramp: fixed.is_finite().then_some(fixed as u8),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::super::attributes::Columns;
    use super::super::levels::Tags;
    use super::*;
    fn road(id: &str, x: f64, y: f64, n: Option<u8>) -> Segment<'_> {
        Segment {
            id,
            ends: Some([x, 0., y, 0.]),
            direction: 1,
            count: n,
            link: false,
            default: Some(1),
            check_ramp: false,
        }
    }

    #[test]
    fn crossing_a_cell_deduplicates_and_a_blocker_suppresses_the_merge() {
        let home = [road("missing", 0., 1., None)];
        let before = road("before", -1., 0., Some(2));
        let ramp = Segment {
            link: true,
            ..road("ramp", -2., 0., None)
        };
        let halo = [before, ramp, road("before", -2., 0., Some(8))];
        assert_eq!(resolve(&home, || vec![&halo], 8)[0].flow, Some(3));
        let block = Segment {
            direction: 0,
            ..road("block", 0., -3., None)
        };
        let second = [block];
        assert_eq!(resolve(&home, || vec![&halo, &second], 8)[0].flow, None);
        assert_eq!(resolve(&second, || panic!(), 8), [Correction::default()]);
    }

    #[test]
    fn diverge_correction_requires_an_unconfirmed_ramp() {
        let row = Columns::default()
            .resolve(&["unknown"], &[Tags::default()])
            .unwrap()
            .rows[0];
        let lanes = Generated {
            oneway: Some(-1.),
            link: true,
            count: Some(3),
        };
        let select = |has_width, keys| {
            row.segment("exit", "motorway", &[[2., 0.], [0., 0.]], lanes, || {
                RampEvidence {
                    enabled: true,
                    has_width,
                    turn_lanes: [None; 4],
                    part_keys: keys,
                }
            })
        };
        let main = [road("in", -1., 0., Some(3)), road("out", 0., 1., Some(3))];
        let ramp = select(false, &[]);
        assert_eq!(
            resolve(&[ramp], || vec![&main], 8),
            [Correction {
                flow: None,
                ramp: Some(1)
            }]
        );
        assert!(!select(true, &[]).check_ramp);
        assert!(!select(false, &["turn:lanes:forward"]).check_ramp);
        assert!(
            !row.segment("other", "trunk", &[], lanes, || panic!())
                .check_ramp
        );
    }
}

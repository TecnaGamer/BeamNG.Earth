//! Land cover along road centrelines and beside them. Evaluate a layer in
//! one batch, before Swedish, ring and divided carriageway corrections.
use super::{
    levels::{np_sum, Point, Ring},
    surfaces::Kind,
};

// The Python server's own test.
#[rustfmt::skip]
#[path = "../../../../earthfast/src/specs/town.rs"]
mod town;
use town::{Probes, Town};

#[derive(Clone, Copy)]
pub struct Road<'a> {
    pub class: &'a str,
    /// Entire contiguous feature span, including all parts and rings.
    pub points: Ring<'a>,
    pub kind: Kind,
    /// Candidate with a positive regional gravel vote for this class.
    pub regional: bool,
    /// Result of attributes::Row::needs_spec.
    pub eligible: bool,
}

impl Road<'_> {
    fn highway(self) -> bool {
        matches!(self.class, "motorway" | "trunk")
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Settings {
    pub european: bool,
    /// BNE_URBAN_BESIDE_SHARE
    pub beside_share: f64,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            european: false,
            beside_share: 0.35,
        }
    }
}

impl Settings {
    /// The constants of roads.py.
    fn town(self) -> Town {
        Town {
            sample_m: 20.,
            share: 0.5,
            beside_m: 30.,
            highway_m: 90.,
            beside_share: self.beside_share,
            both_share: 0.1,
            street_share: 0.2,
            edge_m: 9.,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Vote {
    pub urban: bool,
    pub kind: Kind,
    /// True by default when no samples were requested. Used for primary
    /// roads after divided carriageway pairing.
    pub developed_both: bool,
    /// Left and right built-up shares at the European frontage distance.
    pub frontage: Option<[f64; 2]>,
}

/// Points are longitude, latitude. Return one built-up flag per point.
pub type Cover<'a> = dyn FnMut(&[Point]) -> Result<Vec<bool>, &'static str> + 'a;

impl Road<'_> {
    /// town: None for a road without samples.
    fn vote(self, town: Option<town::Vote>) -> Vote {
        let urban = town.is_some_and(|t| t.urban);
        let street = town.is_some_and(|t| t.street) && self.class != "service";
        Vote {
            urban,
            kind: if self.eligible && self.regional && !urban && !street {
                Kind::Gravel
            } else {
                self.kind
            },
            developed_both: town.is_none_or(|t| t.both),
            frontage: town.and_then(|t| t.edge),
        }
    }
}

pub fn resolve(
    roads: &[Road<'_>],
    settings: Settings,
    cover: Option<&mut Cover<'_>>,
) -> Result<Vec<Vote>, &'static str> {
    let asked = |r: &Road<'_>| {
        r.eligible && matches!(r.kind, Kind::Paved | Kind::Cobble) && !r.points.is_empty()
    };
    let Some(read) = cover.filter(|_| roads.iter().any(asked)) else {
        return Ok(roads.iter().map(|r| r.vote(None)).collect());
    };
    let town = settings.town();
    let mut probes = Probes::default();
    for r in roads.iter().filter(|r| asked(r)) {
        probes.road(&town, r.points, r.highway())?;
    }
    probes.sides(&town, settings.european)?;
    let flags = read(&probes.points)?;
    let mut votes = probes.votes(&town, &flags)?;
    Ok(roads
        .iter()
        .map(|r| r.vote(if asked(r) { votes.next() } else { None }))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    const LAT_M: f64 = 110540.;

    fn classify(
        road: Road<'_>,
        settings: Settings,
        flags: &[bool],
        n: usize,
        start: usize,
        count: usize,
    ) -> Vote {
        let town = settings.town();
        road.vote(Some(town.vote(
            flags,
            n,
            start..start + count,
            road.highway(),
        )))
    }

    fn road<'a>(class: &'a str, points: Ring<'a>) -> Road<'a> {
        Road {
            class,
            points,
            kind: Kind::Paved,
            regional: false,
            eligible: true,
        }
    }

    #[test]
    fn distances_and_frontage_follow_one_batched_callback() {
        let points = [[0., 0.], [40. / 111320., 0.]];
        let roads = [road("trunk", &points), road("primary", &points[..1])];
        let mut calls = 0;
        let votes = resolve(
            &roads,
            Settings {
                european: true,
                ..Settings::default()
            },
            Some(&mut |q| {
                calls += 1;
                assert_eq!(q.len(), 20);
                for (channel, metres) in [0., 90., -90., 9., -9.].into_iter().enumerate() {
                    assert_eq!(q[4 * channel + 1], [20. / 111320., metres / LAT_M]);
                    assert_eq!(q[4 * channel + 3], points[0]);
                }
                Ok((0..20).map(|i| i < 16).collect())
            }),
        )
        .unwrap();
        assert_eq!(calls, 1);
        assert!(votes
            .iter()
            .all(|v| v.urban && v.frontage == Some([1., 0.])));
    }

    #[test]
    fn inclusive_thresholds_and_highway_both_sides_rule() {
        let mut flags = [false; 60];
        flags[..10].fill(true);
        flags[20..27].fill(true);
        flags[40] = true;
        let vote = |class, flags: &[bool]| {
            classify(road(class, &[]), Settings::default(), flags, 20, 0, 20)
        };
        assert!(vote("primary", &flags).urban);
        assert!(!vote("trunk", &flags).urban);
        flags[41] = true;
        assert!(vote("motorway", &flags).urban);
        flags[26] = false;
        assert!(!vote("primary", &flags).urban);
    }

    #[test]
    fn farm_driveways_keep_the_regional_gravel_vote() {
        let mut flags = [false; 15];
        flags[5] = true;
        let vote = |class| {
            classify(
                Road {
                    regional: true,
                    ..road(class, &[])
                },
                Settings::default(),
                &flags,
                5,
                0,
                5,
            )
        };
        assert_eq!(vote("service").kind, Kind::Gravel);
        assert_eq!(vote("residential").kind, Kind::Paved);
    }

    #[test]
    fn skipped_roads_do_not_trigger_cover_and_bad_responses_fail() {
        let p = [[0., 0.]; 2];
        let mut r = road("service", &p);
        r.regional = true;
        let settings = Settings::default();
        let rural = resolve(&[r], settings, None).unwrap()[0];
        assert!(!rural.urban && rural.developed_both && rural.kind == Kind::Gravel);
        let skip = [
            Road {
                eligible: false,
                ..r
            },
            Road {
                kind: Kind::Dirt,
                ..r
            },
            Road { points: &[], ..r },
        ];
        let a = resolve(&skip, settings, Some(&mut |_| panic!("unexpected read"))).unwrap();
        assert_eq!(a[0].kind, Kind::Paved);
        assert_eq!(a[2], rural);
        assert!(resolve(&[r], settings, Some(&mut |_| Ok(vec![true]))).is_err());
        assert_eq!(
            resolve(&[r], settings, Some(&mut |_| Err("missing tile"))),
            Err("missing tile")
        );
    }
}

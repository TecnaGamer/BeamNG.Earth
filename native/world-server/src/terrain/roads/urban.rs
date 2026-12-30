//! Land cover along road centrelines and beside them. Evaluate a layer in
//! one batch, before Swedish, ring and divided carriageway corrections.
use super::{
    levels::{endpoint, np_sum, Point, Ring},
    surfaces::Kind,
};

const SAMPLE_M: f64 = 20.;
const BESIDE_M: f64 = 30.;
const HIGHWAY_M: f64 = 90.;
const FRONTAGE_M: f64 = 9.;
const URBAN_SHARE: f64 = 0.5;
const BOTH_SHARE: f64 = 0.1;
const REGIONAL_SHARE: f64 = 0.2;
const LAT_M: f64 = 110540.;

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

fn scale(lat: f64) -> f64 {
    111320. * libm::cos(lat.to_radians())
}

/// Append equally spaced samples, advancing a single cursor over the
/// original road. Interpolation reuses the level cut's exact-hit rules.
fn sample(line: Ring<'_>, dist: &mut Vec<f64>, out: &mut Vec<Point>) -> Result<(), &'static str> {
    if line.len() < 2 {
        out.extend_from_slice(line);
        return Ok(());
    }
    let (mut min, mut max) = (line[0][1], line[0][1]);
    for &[_x, y] in line {
        min = min.min(y);
        max = max.max(y);
    }
    let sx = scale(0.5 * (min + max));
    dist.clear();
    dist.push(0.);
    let mut length = 0.;
    for pair in line.windows(2) {
        let dx = (pair[1][0] - pair[0][0]) * sx;
        let dy = (pair[1][1] - pair[0][1]) * LAT_M;
        length += (dx * dx + dy * dy).sqrt();
        dist.push(length);
    }
    if length < 1e-8 {
        out.push(line[0]);
        return Ok(());
    }
    let intervals = ((length / SAMPLE_M).ceil() as usize).max(1);
    let count = intervals
        .checked_add(1)
        .ok_or("road sample count overflow")?;
    out.try_reserve(count)
        .map_err(|_| "road samples too large")?;
    let spacing = length / intervals as f64;
    let mut upper = 0;
    for j in 0..count {
        let s = if j == intervals {
            length
        } else {
            j as f64 * spacing
        };
        while upper < line.len() && dist[upper] <= s {
            upper += 1;
        }
        out.push(endpoint(line, dist, s, upper));
    }
    Ok(())
}

/// All centres first, then left, right and optional left/right frontage.
/// Both reaches use the same unit normal. Keep the multiplication before
/// the subtraction to preserve the reference's projected tangents.
fn beside(
    points: &mut [Point],
    n: usize,
    start: usize,
    count: usize,
    reach: f64,
    scratch: &mut Vec<f64>,
) {
    let end = start + count;
    if count == 1 {
        for i in (start + n..points.len()).step_by(n) {
            points[i] = points[start];
        }
        return;
    }
    scratch.clear();
    scratch.extend(points[start..end].iter().map(|p| p[1]));
    let sx = scale(np_sum(scratch) / count as f64);
    let european = points.len() > 3 * n;
    for i in start..end {
        let prev = points[if i == start { i } else { i - 1 }];
        let next = points[(i + 1).min(end - 1)];
        let factor = if i == start || i + 1 == end { 1. } else { 0.5 };
        let dx = (next[0] * sx - prev[0] * sx) * factor;
        let dy = (next[1] * LAT_M - prev[1] * LAT_M) * factor;
        let h = libm::hypot(dx, dy);
        let h = if h < 1e-9 { 1e-9 } else { h };
        let normal = [-dy / h, dx / h];
        let [x, y] = points[i];
        let mut put = |channel: usize, d: f64| {
            let ox = normal[0] * d / sx;
            let oy = normal[1] * d / LAT_M;
            points[i + channel * n] = [x + ox, y + oy];
            points[i + (channel + 1) * n] = [x - ox, y - oy];
        };
        put(1, reach);
        if european {
            put(3, FRONTAGE_M);
        }
    }
}

fn classify(
    road: Road<'_>,
    settings: Settings,
    flags: &[bool],
    n: usize,
    start: usize,
    count: usize,
) -> Vote {
    let mut vote = Vote {
        urban: false,
        kind: road.kind,
        developed_both: true,
        frontage: None,
    };
    if !road.eligible {
        return vote;
    }
    let mut street = false;
    if count != 0 {
        let mut centre = 0;
        let mut either = 0;
        let mut both = 0;
        for i in start..start + count {
            let (left, right) = (flags[n + i], flags[2 * n + i]);
            centre += usize::from(flags[i]);
            either += usize::from(left || right);
            both += usize::from(left && right);
        }
        let fraction = |k: usize| k as f64 / count as f64;
        let by = fraction(either);
        vote.developed_both = fraction(both) >= BOTH_SHARE;
        vote.urban = fraction(centre) >= URBAN_SHARE
            && by >= settings.beside_share
            && (!road.highway() || vote.developed_both);
        street = road.class != "service" && by >= REGIONAL_SHARE;
        if settings.european {
            vote.frontage = Some([3, 4].map(|channel| {
                let k = channel * n + start;
                fraction(flags[k..k + count].iter().filter(|&&b| b).count())
            }));
        }
    }
    if road.regional && !vote.urban && !street {
        vote.kind = Kind::Gravel;
    }
    vote
}

pub fn resolve(
    roads: &[Road<'_>],
    settings: Settings,
    cover: Option<&mut Cover<'_>>,
) -> Result<Vec<Vote>, &'static str> {
    let mut points = Vec::new();
    let mut scratch = Vec::new();
    let mut counts = Vec::with_capacity(roads.len());
    for &road in roads {
        let start = points.len();
        if cover.is_some() && road.eligible && matches!(road.kind, Kind::Paved | Kind::Cobble) {
            sample(road.points, &mut scratch, &mut points)?;
        }
        counts.push(points.len() - start);
    }
    let n = points.len();
    let flags = if let Some(read) = cover.filter(|_| n > 0) {
        let size = n
            .checked_mul(if settings.european { 5 } else { 3 })
            .ok_or("road probe count overflow")?;
        points
            .try_reserve_exact(size - n)
            .map_err(|_| "road probes too large")?;
        points.resize(size, [0.; 2]);
        let mut start = 0;
        for (&road, &count) in roads.iter().zip(&counts) {
            if count > 0 {
                let reach = if road.highway() { HIGHWAY_M } else { BESIDE_M };
                beside(&mut points, n, start, count, reach, &mut scratch);
                start += count;
            }
        }
        drop(scratch);
        let flags = read(&points)?;
        if flags.len() != size {
            return Err("expected one cover value per probe");
        }
        flags
    } else {
        Vec::new()
    };
    drop(points);
    let mut start = 0;
    Ok(roads
        .iter()
        .zip(counts)
        .map(|(&road, count)| {
            let vote = classify(road, settings, &flags, n, start, count);
            start += count;
            vote
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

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

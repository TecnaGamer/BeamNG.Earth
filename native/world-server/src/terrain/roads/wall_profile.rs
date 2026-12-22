//! Street cross-sections in local metres. The ray provider finds the first
//! wall ahead of a point, returning its distance or NaN for a miss.
use super::levels::{endpoint, Point, Ring};

pub(super) const WALK_MIN: f64 = 1.8;
pub(super) const WALK_MAX: f64 = 4.5;
pub(super) const CLEAR_SLACK_M: f64 = 0.3;
const REACH: f64 = 25.;

fn arc(line: Ring<'_>) -> Vec<f64> {
    let mut s = Vec::with_capacity(line.len());
    let mut total = 0.;
    s.push(total);
    for pair in line.windows(2) {
        total += libm::hypot(pair[1][0] - pair[0][0], pair[1][1] - pair[0][1]);
        s.push(total);
    }
    s
}

enum Mode {
    Measure,
    Clearance,
}

/// Walk ordered stations once. The incoming segment sets the normal at
/// a vertex, even if interpolation spans repeated coordinates there.
fn sections(
    line: Ring<'_>,
    mode: Mode,
    mut ray: impl FnMut(Point, Point, f64) -> f64,
    mut visit: impl FnMut(f64, f64),
) -> usize {
    if line.len() < 2 {
        return 0;
    }
    let s = arc(line);
    let total = s[line.len() - 1];
    if !total.is_finite() {
        return 0;
    }
    let (skip, step) = match mode {
        Mode::Measure if total < 26. => return 0,
        Mode::Measure => (10., 6.),
        Mode::Clearance => {
            let skip = 8_f64.min(total * 0.25);
            (skip, ((total - 2. * skip) / 2.).clamp(0.5, 4.))
        }
    };
    let count = ((total - skip + 1e-9 - skip) / step).ceil() as usize;
    let mut used = 0;
    let mut j = 1;
    let mut cached = None;
    for i in 0..count {
        let at = skip + i as f64 * step;
        while j + 1 < line.len() && s[j] < at {
            j += 1;
            cached = None;
        }
        let normal = if let Some(value) = cached {
            value
        } else {
            let dx = line[j][0] - line[j - 1][0];
            let dy = line[j][1] - line[j - 1][1];
            let length = libm::hypot(dx, dy);
            if length < 1e-6 {
                continue;
            }
            let value = [-dy / length, dx / length];
            cached = Some(value);
            value
        };
        let point = if at >= total {
            line[line.len() - 1]
        } else if at == s[j] {
            line[j]
        } else {
            endpoint(line, &s, at, j)
        };
        let left = ray(point, normal, REACH);
        let right = ray(point, [-normal[0], -normal[1]], REACH);
        visit(left, right);
        used += 1;
    }
    used
}

/// Two consecutive order statistics without sorting the full profile.
fn pair(v: &mut [f64], i: usize) -> (f64, f64) {
    let (_, a, rest) = v.select_nth_unstable_by(i, f64::total_cmp);
    (*a, rest.iter().copied().fold(f64::INFINITY, f64::min))
}

fn percentile(v: &mut [f64], q: f64) -> f64 {
    let idx = q * (v.len() - 1) as f64;
    let lo = idx as usize;
    let g = idx - lo as f64;
    let (a, b) = pair(v, lo);
    // NumPy interpolates from the closer endpoint.
    if g >= 0.5 {
        b - (b - a) * (1. - g)
    } else {
        a + (b - a) * g
    }
}

/// Median right-of-way where both walls are present at 60% or more
/// of the sampled sections and the interquartile range is at most 30%.
pub fn measure_row(line: Ring<'_>, ray: impl FnMut(Point, Point, f64) -> f64) -> Option<f64> {
    let mut widths = Vec::new();
    let n = sections(line, Mode::Measure, ray, |a, b| {
        let width = a + b;
        if !width.is_nan() {
            widths.push(width);
        }
    });
    let m = widths.len();
    if m < 4 || m as f64 / (n as f64) < 0.6 {
        return None;
    }
    let median = if m % 2 == 1 {
        *widths.select_nth_unstable_by(m / 2, f64::total_cmp).1
    } else {
        let (a, b) = pair(&mut widths, m / 2 - 1);
        (a + b) / 2.
    };
    let spread = percentile(&mut widths, 0.75) - percentile(&mut widths, 0.25);
    if spread / median > 0.3 {
        None
    } else {
        Some(median)
    }
}

// Clearance takes the element at floor(n / 4), with no interpolation.
fn limit(values: &mut [f64], sections: usize) -> Option<f64> {
    let n = values.len();
    if n < 2 || n < sections.div_ceil(4) {
        return None;
    }
    Some(*values.select_nth_unstable_by(n / 4, f64::total_cmp).1)
}

/// Available centred width and wall-to-wall width. Each limit is
/// independent and is absent when too few sections have a hit.
pub fn clearance_row(
    line: Ring<'_>,
    ray: impl FnMut(Point, Point, f64) -> f64,
) -> (Option<f64>, Option<f64>) {
    let mut room = Vec::new();
    let mut width = Vec::new();
    let n = sections(line, Mode::Clearance, ray, |a, b| {
        let near = 2. * a.min(b);
        if near.is_finite() {
            room.push(near);
        }
        let both = a + b;
        if both.is_finite() {
            width.push(both);
        }
    });
    (limit(&mut room, n), limit(&mut width, n))
}

/// Shares of left and right façades within 4, 9.5 and 14.5 metres
/// of the road edge. Here the outgoing segment sets the vertex normal.
pub fn verge_frontage(
    line: Ring<'_>,
    width: f64,
    mut ray: impl FnMut(Point, Point, f64) -> f64,
) -> [[f64; 3]; 2] {
    let mut shares = [[0.; 3]; 2];
    let s = arc(line);
    let total = s[s.len() - 1];
    if total <= 1. || !total.is_finite() {
        return shares;
    }
    let count = ((total / 5.).floor().clamp(2., 30.) as usize) + 1;
    let edge = 4_f64.min(0.12 * total);
    let stop = total - edge;
    let step = (stop - edge) / (count - 1) as f64;
    let mut probes = [([0.; 2], [0.; 2]); 31];
    let mut j = 0;
    for (i, probe) in probes[..count].iter_mut().enumerate() {
        let at = if i + 1 == count {
            stop
        } else {
            edge + i as f64 * step
        };
        while j + 2 < line.len() && s[j + 1] <= at {
            j += 1;
        }
        let len = (s[j + 1] - s[j]).max(1e-9);
        let t = (at - s[j]) / len;
        let dx = line[j + 1][0] - line[j][0];
        let dy = line[j + 1][1] - line[j][1];
        *probe = (
            [line[j][0] + dx * t, line[j][1] + dy * t],
            [-(dy / len), dx / len],
        );
    }
    let half = width / 2.;
    for (i, side) in shares.iter_mut().enumerate() {
        for &(p, [x, y]) in &probes[..count] {
            let d = if i == 0 { [x, y] } else { [-x, -y] };
            let gap = ray(p, d, half + 14.5) - half;
            if gap >= 0.2 {
                for (value, threshold) in side.iter_mut().zip([4., 9.5, 14.5]) {
                    if gap <= threshold {
                        *value += 1.;
                    }
                }
            }
        }
        for value in side {
            *value /= count as f64;
        }
    }
    shares
}

/// Split a measured right-of-way into carriageway and one sidewalk
/// width. A pair of narrower walks must still leave a 3 m carriageway.
pub fn split(row: f64) -> Option<(f64, f64)> {
    let walk = (0.2 * row)
        .clamp(WALK_MIN, WALK_MAX)
        .min(((row - 3.) / 2.).max(0.6));
    let road = row - 2. * walk;
    if road < 3. {
        None
    } else {
        Some((road, walk))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn measurement_requires_walls_and_consistent_width() {
        let line = [[0., 0.], [74., 0.]];
        let measured = |widths: &[f64]| {
            measure_row(&line, |[x, _], _, _| {
                widths
                    .get(((x - 10.) / 6.) as usize)
                    .map_or(f64::NAN, |w| w / 2.)
            })
        };
        assert_eq!(measured(&[8.; 5]), None);
        assert_eq!(measured(&[10., 9., 9., 10., 10., 10.]), Some(10.));
        assert_eq!(measured(&[4., 4., 4., 16., 16., 16.]), None);
    }

    #[test]
    fn clearance_uses_one_side_and_a_discrete_lower_quarter() {
        let line = [[0., 0.], [28., 0.]];
        let got = clearance_row(&line, |[x, _], [_, dy], reach| {
            assert_eq!(reach, 25.);
            if dy < 0. {
                f64::NAN
            } else {
                x / 2.
            }
        });
        // The end skip is limited to 28 / 4 m. Sections at 7, 11, 15 and 19 m.
        assert_eq!(got, (Some(11.), None));
        assert_eq!(
            clearance_row(&[[0., 0.], [2., 0.]], |_, _, _| 3.),
            (Some(6.), Some(6.))
        );
        assert_eq!(
            clearance_row(&[[0., 0.]; 2], |_, _, _| panic!()),
            (None, None)
        );
    }

    #[test]
    fn frontage_checks_gaps_from_each_edge_and_uses_outgoing_tangent() {
        let line = [[0., 0.], [4., 0.], [4., 36.]];
        let mut first = true;
        let got = verge_frontage(&line, 8., |p, d, reach| {
            if first {
                assert_eq!(p, [4., 0.]);
                assert_eq!(d, [-1., 0.]);
                first = false;
            }
            assert_eq!(reach, 18.5);
            if d[0] < 0. {
                8.
            } else {
                13.5
            }
        });
        assert_eq!(got, [[1., 1., 1.], [0., 1., 1.]]);
    }

    #[test]
    fn walk_split_limits() {
        assert_eq!(split(4.19), None);
        assert_eq!(split(5.), Some((3., 1.)));
        assert_eq!(split(10.), Some((6., 2.)));
        assert_eq!(split(30.), Some((21., 4.5)));
    }
}

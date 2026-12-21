//! Route geometry is independent of the network providers. Subdivide a
//! continuous longitude line, then wrap only at the map's output boundary.
use crate::{dm::Dm, py_hypot};
pub type Point = (f64, f64);
pub const MAX_CHARS: usize = 2_000_000;
pub const MAX_SHIFT: u32 = 30;

pub fn decode(s: &[u8], precision: i64) -> Result<Vec<Point>, &'static str> {
    if s.len() > MAX_CHARS {
        return Err("bad shape");
    }
    let scale = match precision {
        5 => 1e5,
        6 => 1e6,
        _ => return Err("bad precision"),
    };
    let mut pts = Vec::new();
    let mut bytes = s.iter();
    let (mut lat, mut lon) = (0i64, 0i64);
    while !bytes.as_slice().is_empty() {
        for axis in [&mut lat, &mut lon] {
            let mut shift = 0;
            let mut v = 0i64;
            loop {
                let b = bytes.next().copied().ok_or("bad shape")?.wrapping_sub(63);
                if shift > MAX_SHIFT || b >= 64 {
                    return Err("bad shape");
                }
                v |= i64::from(b & 31) << shift;
                if b < 32 {
                    break;
                }
                shift += 5;
            }
            *axis += (v >> 1) ^ -(v & 1);
        }
        let p = (lat as f64 / scale, lon as f64 / scale);
        if p.0.abs() > 90. || p.1.abs() > 180. {
            return Err("bad shape");
        }
        pts.push(p);
    }
    Ok(pts)
}

fn project(points: &[Point], mut store: impl FnMut(f64, Point)) {
    let mut prev = points[0].1;
    let cos = points[0].0.to_radians().dcos();
    let mut offset = 0.;
    for &(lat, lon) in points {
        let delta = lon + offset - prev;
        if delta > 180. {
            offset -= 360.;
        } else if delta < -180. {
            offset += 360.;
        }
        prev = lon + offset;
        store(prev, (prev * 111320. * cos, lat * 111320.));
    }
}

/// Iterative Ramer-Douglas-Peucker. Select the first vertex in a tie and
/// return indices so the caller can retain the original objects.
pub fn simplify(points: &[Point], tol: f64) -> Vec<usize> {
    let n = points.len();
    if n < 3 {
        return (0..n).collect();
    }
    let mut xy = Vec::with_capacity(n);
    project(points, |_, p| xy.push(p));
    let mut keep = vec![false; n];
    keep[0] = true;
    keep[n - 1] = true;
    let mut stack = vec![(0, n - 1)];
    while let Some((a, b)) = stack.pop() {
        let (ax, ay) = xy[a];
        let (dx, dy) = (xy[b].0 - ax, xy[b].1 - ay);
        let length2 = dx * dx + dy * dy;
        let mut best = tol * tol;
        let mut chosen = None;
        for (offset, &(x, y)) in xy[a + 1..b].iter().enumerate() {
            let (qx, qy) = if length2 > 0. {
                let t = (((x - ax) * dx + (y - ay) * dy) / length2).clamp(0., 1.);
                (ax + t * dx, ay + t * dy)
            } else {
                (ax, ay)
            };
            let (rx, ry) = (x - qx, y - qy);
            let d = rx * rx + ry * ry;
            if d > best {
                best = d;
                chosen = Some(a + 1 + offset);
            }
        }
        if let Some(i) = chosen {
            keep[i] = true;
            if a + 1 < i {
                stack.push((a, i));
            }
            if i + 1 < b {
                stack.push((i, b));
            }
        }
    }
    keep.into_iter()
        .enumerate()
        .filter_map(|(i, k)| k.then_some(i))
        .collect()
}

/// CPython 3.12 and later sum float lengths with a compensation term.
/// The subsequent distance walk still uses ordinary, ordered additions.
pub fn samples(
    points: &[Point],
    count: i64,
    min_step: f64,
    compensated: bool,
) -> Vec<(f64, f64, f64)> {
    let n = points.len();
    if n == 0 {
        return vec![];
    }
    let mut lon = Vec::with_capacity(n);
    let mut seg = Vec::with_capacity(n - 1);
    let mut prev = None;
    let (mut total, mut low) = (0f64, 0f64);
    project(points, |l, (x, y)| {
        lon.push(l);
        if let Some((u, v)) = prev {
            let d = py_hypot(x - u, y - v);
            let t = total + d;
            if compensated {
                low += if total.abs() >= d.abs() {
                    (total - t) + d
                } else {
                    (d - t) + total
                };
            }
            total = t;
            seg.push(d);
        }
        prev = Some((x, y));
    });
    if low.is_finite() && low != 0. {
        total += low;
    }
    if total <= 0. {
        return vec![(points[0].0, points[0].1, 0.)];
    }
    let step = min_step.max(total / count.saturating_sub(1).max(1) as f64);
    let mut out = Vec::new();
    let (mut i, mut done, mut s) = (0usize, 0., 0.);
    while s <= total {
        while i < n - 2 && done + seg[i] < s {
            done += seg[i];
            i += 1;
        }
        let f = if seg[i] > 0. {
            ((s - done) / seg[i]).clamp(0., 1.)
        } else {
            0.
        };
        let lat = points[i].0 + f * (points[i + 1].0 - points[i].0);
        let mut l = lon[i] + f * (lon[i + 1] - lon[i]);
        if !(-180.0..=180.0).contains(&l) {
            l = (l + 180.).rem_euclid(360.) - 180.;
        }
        out.push((lat, l, s));
        if s + step <= s || !step.is_finite() {
            break;
        }
        s += step;
    }
    if out.last().is_some_and(|p| p.2 < total - 1e-6) {
        out.push((points[n - 1].0, points[n - 1].1, total));
    }
    out
}

// Median of five with replicated edges. Keep only two filtered values and
// the next median instead of a padded copy and stacked sample buffers.
pub fn smooth(n: usize, z: impl Fn(usize) -> f64) -> Vec<f64> {
    if n < 5 {
        return (0..n).map(z).collect();
    }
    let median = |i: usize| {
        let mut a = [
            z(i.saturating_sub(2)),
            z(i.saturating_sub(1)),
            z(i),
            z((i + 1).min(n - 1)),
            z((i + 2).min(n - 1)),
        ];
        if let Some(v) = a.iter().find(|x| x.is_nan()) {
            return *v;
        }
        a.sort_unstable_by(|x, y| x.total_cmp(y));
        a[2] + 0.
    };
    let mut out = Vec::with_capacity(n);
    let mut b = median(0);
    let mut a = b;
    for i in 1..n {
        let c = median(i);
        out.push((a + b + c) / 3.);
        a = b;
        b = c;
    }
    out.push((a + b + b) / 3.);
    out
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn two_crossings_stay_in_the_pacific() {
        let points = [(0., 179.9), (0., -179.9), (0., 179.9)];
        assert_eq!(simplify(&points, 4.), vec![0, 1, 2]);
        let result = samples(&points, 9, 50., true);
        assert!(result.iter().all(|p| p.1.abs() >= 179.89));
        assert!((result.last().unwrap().2 - 44528.).abs() < 0.000001);
    }
    #[test]
    fn decoder_limits() {
        assert_eq!(decode(b"??", 6).unwrap(), [(0., 0.)]);
        for s in ["?", "_______?", "~", "~~!?", "?????"] {
            assert_eq!(decode(s.as_bytes(), 6), Err("bad shape"));
        }
    }
    #[test]
    fn remove_short_spikes() {
        let z = [1., 1., 7., 7., 1., 1.];
        assert_eq!(smooth(z.len(), |i| z[i]), vec![1.; 6]);
    }
}

//! Horizontal geometry for exit signs, gantries and their supports.
//! Coordinates are local metres. The caller owns the road metadata and
//! samples elevation only after the horizontal clearance tests pass.

pub type Point = [f64; 2];

fn sub(a: Point, b: Point) -> Point {
    [a[0] - b[0], a[1] - b[1]]
}
fn dot(a: Point, b: Point) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}
fn norm(a: Point) -> f64 {
    dot(a, a).sqrt()
}
fn along(a: Point, d: Point, t: f64) -> Point {
    [a[0] + t * d[0], a[1] + t * d[1]]
}
fn floor_length(x: f64, min: f64) -> f64 {
    if x < min {
        min
    } else {
        x
    }
}

fn edges(points: impl Iterator<Item = Point>) -> impl Iterator<Item = (Point, Point)> {
    let mut previous = None;
    points.filter_map(move |b| previous.replace(b).map(|a| (a, b)))
}

#[derive(Debug)]
pub struct Station {
    pub segment: usize,
    pub fraction: f64,
    pub axis: Point,
    pub length: f64,
}

/// Measure twice instead of keeping an arc array. At a repeated vertex
/// use the last equal offset. At the end use the last segment, even if
/// it has zero length.
pub fn station(path: impl Iterator<Item = Point> + Clone, distance: f64) -> Option<Station> {
    let length = edges(path.clone()).fold(0., |s, (a, b)| s + norm(sub(b, a)));
    if length < 1e-3 {
        return None;
    }
    let target = if distance < 0. {
        0.
    } else if distance > length {
        length
    } else {
        distance
    };
    let mut start = 0.;
    let mut segments = edges(path).enumerate().peekable();
    while let Some((segment, (a, b))) = segments.next() {
        let delta = sub(b, a);
        let size = norm(delta);
        let end = start + size;
        if end > target || segments.peek().is_none() {
            let denominator = floor_length(size, 1e-9);
            return Some(Station {
                segment,
                fraction: (target - start) / denominator,
                axis: delta.map(|v| v / denominator),
                length,
            });
        }
        start = end;
    }
    None
}

#[derive(Debug)]
pub struct Projection {
    pub distance: f64,
    pub segment: usize,
    pub fraction: f64,
    pub point: Point,
    pub axis: Point,
}

/// Strict comparison preserves the first segment at shared endpoints.
/// A NaN distance owns the first NaN slot, as with argmin on the input.
pub fn project(q: Point, path: impl Iterator<Item = Point>) -> Option<Projection> {
    let mut best: Option<Projection> = None;
    for (segment, (a, b)) in edges(path).enumerate() {
        let d = sub(b, a);
        let square = floor_length(dot(d, d), 1e-12);
        // The reference's two-column reduction starts at positive zero.
        // Two negative-zero products must still give a positive fraction.
        let fraction = ((0. + dot(sub(q, a), d)) / square).clamp(0., 1.);
        let point = along(a, d, fraction);
        let distance = norm(sub(point, q));
        if best.as_ref().is_some_and(|p| distance >= p.distance) {
            continue;
        }
        let denominator = square.sqrt();
        best = Some(Projection {
            distance,
            segment,
            fraction,
            point,
            axis: d.map(|v| v / denominator),
        });
        if distance.is_nan() {
            break;
        }
    }
    best
}

pub fn on_deck(q: Point, path: impl Iterator<Item = Point>, width: f64, radius: f64) -> bool {
    project(q, path).is_some_and(|p| p.distance < width / 2. + radius)
}

fn overlaps(q: Point, r: f64, lo: Point, hi: Point) -> bool {
    (0..2).all(|i| q[i] + r >= lo[i] && q[i] - r <= hi[i])
}

pub fn near_rows(q: Point, r: f64, bounds: impl Iterator<Item = (Point, Point)>) -> Vec<usize> {
    bounds
        .enumerate()
        .filter_map(|(i, (lo, hi))| overlaps(q, r, lo, hi).then_some(i))
        .collect()
}

#[derive(Debug, PartialEq)]
pub enum InvalidOutline {
    Empty,
    NoEdges,
}

/// A post must stay outside the pavement and at least radius away from
/// each edge. Work relative to its centre *before* differencing endpoints.
/// Changing that order can change the decision at exact tangency.
pub fn clear(
    q: Point,
    r: f64,
    polygon: impl Iterator<Item = Point> + Clone,
) -> Result<bool, InvalidOutline> {
    let mut bounds = polygon.clone();
    let mut lo = bounds.next().ok_or(InvalidOutline::Empty)?;
    let mut hi = lo;
    for p in bounds {
        for i in 0..2 {
            if p[i] < lo[i] || p[i].is_nan() {
                lo[i] = p[i]
            }
            if p[i] > hi[i] || p[i].is_nan() {
                hi[i] = p[i]
            }
        }
    }
    if (0..2).any(|i| q[i] + r < lo[i] || q[i] - r > hi[i]) {
        return Ok(true);
    }
    let mut inside = false;
    let mut minimum = None;
    for (a, b) in edges(polygon.map(|v| sub(v, q))) {
        let d = sub(b, a);
        let t = (-dot(a, d) / floor_length(dot(d, d), 1e-12)).clamp(0., 1.);
        let distance = norm(along(a, d, t));
        if minimum.is_none_or(|prev| distance < prev || distance.is_nan()) {
            minimum = Some(distance)
        }
        if (a[1] > 0.) != (b[1] > 0.) && a[0] - a[1] * d[0] / d[1] > 0. {
            inside = !inside
        }
    }
    let nearest = minimum.ok_or(InvalidOutline::NoEdges)?;
    Ok(!inside && (nearest.is_nan() || r.is_nan() || nearest >= r))
}

/// Pair sorted crossings of the section normal to travel. A looping
/// pavement can contribute more than one interval to an exit gore.
pub fn spans(
    polygon: impl Iterator<Item = Point>,
    at: Point,
    travel: Point,
    outward: Point,
) -> Vec<(f64, f64)> {
    let mut cuts = Vec::new();
    for (a, b) in edges(polygon.map(|p| sub(p, at))) {
        let da = dot(a, travel);
        let db = dot(b, travel);
        if (da > 0.) != (db > 0.) {
            let hit = along(a, sub(b, a), -da / (db - da));
            cuts.push(dot(hit, outward));
        }
    }
    cuts.sort_by(|a, b| {
        a.partial_cmp(b)
            .unwrap_or_else(|| a.is_nan().cmp(&b.is_nan()))
    });
    cuts.chunks_exact(2).map(|v| (v[0], v[1])).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stations_skip_repeated_offsets() {
        let p = [[0., 0.], [1., 0.], [1., 0.], [1., 2.], [1., 2.]];
        let s = station(p.into_iter(), 1.).unwrap();
        assert_eq!(
            (s.segment, s.fraction, s.axis, s.length),
            (2, 0., [0., 1.], 3.)
        );
        let end = station(p.into_iter(), 100.).unwrap();
        assert_eq!((end.segment, end.axis), (3, [0., 0.]));
        assert!(station([[0., 0.], [0., 0.0009]].into_iter(), 0.).is_none());
    }
    #[test]
    fn collapsed_segment_has_positive_zero_fraction() {
        let hit = project([0., 0.], [[1., 2.], [1., 2.]].into_iter()).unwrap();
        assert_eq!(hit.fraction.to_bits(), 0);
    }
    #[test]
    fn projection_keeps_first_tie() {
        let p = [[0., 0.], [2., 0.], [0., 0.]];
        let hit = project([1., 1.], p.into_iter()).unwrap();
        assert_eq!(
            (hit.segment, hit.fraction, hit.point, hit.axis),
            (0, 0.5, [1., 0.], [1., 0.])
        );
        assert!(project([0., 0.], std::iter::empty()).is_none());
    }
    #[test]
    fn deck_tangent_is_clear_but_box_tangent_is_a_candidate() {
        let p = [[0., 0.], [2., 0.]];
        assert!(!on_deck([1., 2.], p.into_iter(), 2., 1.));
        assert!(on_deck([1., 1.99], p.into_iter(), 2., 1.));
        assert_eq!(near_rows([1., 2.], 2., [(p[0], p[1])].into_iter()), vec![0]);
    }
    #[test]
    fn post_hits_interior_or_edge() {
        let p = [[0., 0.], [5., 0.], [5., 5.], [0., 5.], [0., 0.]];
        assert_eq!(clear([2., 2.], 1., p.into_iter()), Ok(false));
        assert_eq!(clear([6., 2.], 1., p.into_iter()), Ok(true));
        assert_eq!(clear([5.9, 2.], 1., p.into_iter()), Ok(false));
        assert_eq!(
            clear([0., 0.], 1., p[..1].iter().copied()),
            Err(InvalidOutline::NoEdges)
        );
    }
    #[test]
    fn disjoint_cross_section() {
        let p = [
            [-5., -5.],
            [5., -5.],
            [5., -2.],
            [-3., -2.],
            [-3., 2.],
            [5., 2.],
            [5., 5.],
            [-5., 5.],
            [-5., -5.],
        ];
        assert_eq!(
            spans(p.into_iter(), [0., 0.], [1., 0.], [0., -1.]),
            vec![(-5., -2.), (2., 5.)]
        );
    }
}

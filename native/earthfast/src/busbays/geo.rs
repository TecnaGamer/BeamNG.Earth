//! Bus bay geometry in the operation order used by the station layout and mesh.
use crate::dm::Dm;

pub(super) type P = [f64; 2];
pub(super) type Quad = [P; 4];

pub(super) fn add(a: P, b: P) -> P {
    [a[0] + b[0], a[1] + b[1]]
}

pub(super) fn sub(a: P, b: P) -> P {
    [a[0] - b[0], a[1] - b[1]]
}

pub(super) fn mul(a: P, s: f64) -> P {
    [a[0] * s, a[1] * s]
}

pub(super) fn div(a: P, s: f64) -> P {
    [a[0] / s, a[1] / s]
}

pub(super) fn neg(a: P) -> P {
    [-a[0], -a[1]]
}

pub(super) fn left(t: P) -> P {
    [-t[1], t[0]]
}

pub(super) fn dot(a: P, b: P) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}

pub(super) fn norm(a: P) -> f64 {
    a[0].dhypot(a[1])
}

pub(super) fn unit(a: P) -> P {
    let length = norm(a);
    if length > 1e-9 {
        div(a, length)
    } else {
        [1.0, 0.0]
    }
}

pub(super) fn reading(a: P) -> P {
    let t = unit(a);
    if t[0] < -1e-9 || (t[0].abs() <= 1e-9 && t[1] < 0.0) {
        neg(t)
    } else {
        t
    }
}

/// The caller closes the path if necessary. Keep the first tie (including a
/// zero-length segment) and the first NaN just as argmin does.
pub(super) fn nearest(points: &[P], p: P) -> Option<(f64, P, P)> {
    let mut best: Option<(f64, P, P)> = None;
    for pair in points.windows(2) {
        let a = pair[0];
        let ab = sub(pair[1], a);
        let scale = dot(ab, ab).max(1e-9);
        let t = (dot(sub(p, a), ab) / scale).clamp(0.0, 1.0);
        let q = add(a, mul(ab, t));
        let distance = norm(sub(q, p));
        if distance.is_nan() {
            return Some((distance, q, unit(ab)));
        }
        if best.is_none_or(|(d, _, _)| distance < d) {
            best = Some((distance, q, ab));
        }
    }
    best.map(|(d, q, ab)| (d, q, unit(ab)))
}

/// Near start, near end, far start, far end. This differs from polygon order.
pub(super) fn corners(c: P, t: P, n: P, length: f64, width: f64) -> Quad {
    let along = div(mul(t, length), 2.0);
    let a = sub(c, along);
    let b = add(c, along);
    let h = div(mul(n, width), 2.0);
    [sub(a, h), sub(b, h), add(a, h), add(b, h)]
}

pub(super) fn samples(c: P, t: P, n: P, length: f64, width: f64) -> [P; 12] {
    let [a, b, d, e] = corners(c, t, n, length, width);
    let quarter = div(mul(t, length), 4.0);
    [
        a,
        b,
        d,
        e,
        div(add(a, b), 2.0),
        div(add(d, e), 2.0),
        div(add(a, d), 2.0),
        div(add(b, e), 2.0),
        c,
        // The rounded average of the corners need not equal c.
        div(add(add(add(a, b), d), e), 4.0),
        add(c, quarter),
        sub(c, quarter),
    ]
}

/// Scalar projection extrema for both convex overlap and row extent.
pub(super) fn projection(points: &[P], axis: P) -> (f64, f64) {
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for &point in points {
        let value = dot(point, axis);
        if value.is_nan() {
            return (value, value);
        }
        if value <= lo {
            lo = value;
        }
        if value >= hi {
            hi = value;
        }
    }
    (lo, hi)
}

/// Penetration over both polygons' edge normals. The binding handles invalid
/// shapes, empty reductions and the scalar type of the original depth sentinel.
pub(super) fn sat(r1: &[P], r2: &[P]) -> f64 {
    let mut depth = 1e9;
    for ring in [r1, r2] {
        for (&a, &b) in ring.iter().zip(ring.iter().cycle().skip(1)) {
            let normal = left(sub(b, a));
            let length = norm(normal);
            if length < 1e-9 {
                continue;
            }
            let axis = div(normal, length);
            let (lo1, hi1) = projection(r1, axis);
            let (lo2, hi2) = projection(r2, axis);
            // Python min/max retain the first argument on unordered comparisons.
            let hi = if hi2 < hi1 { hi2 } else { hi1 };
            let lo = if lo2 > lo1 { lo2 } else { lo1 };
            let overlap = hi - lo;
            if overlap <= 0.0 {
                return 0.0;
            }
            if overlap < depth {
                depth = overlap;
            }
        }
    }
    depth
}

/// NumPy reduces contiguous segments in one pairwise tree, with a +0.0 seed.
pub(super) fn sum(seg: &[f64]) -> f64 {
    0.0 + crate::levels::np_pairwise(seg)
}

/// For a C-order (N, 2) array NumPy accumulates each column in row order.
pub(super) fn mean(pts: &[P]) -> P {
    div(pts.iter().copied().fold([0.0, 0.0], add), pts.len() as f64)
}

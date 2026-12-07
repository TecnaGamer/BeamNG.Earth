//! 2D helpers of the mesher on plain f64. Points are (x, y); rings counter-clockwise, not
//! closed. Every arithmetic expression keeps Python's operand order (float64 with the same operations): on the fixtures
//! Python's own helpers give the same bits, a repaired ring agrees within 1e-9 m up to its start vertex
//! (tests/geom.rs). `hypot` is CPython 3.12's own algorithm, not libm's.

use crate::dm::Dm;

pub type P = (f64, f64);

pub const DUP_M: f64 = 0.05; // m: vertices closer than this are one
pub const COLLINEAR_M: f64 = 0.05; // m: a vertex this close to the line of its neighbours is dropped
pub const MIN_AREA_M2: f64 = 2.0; // footprints smaller than this are not drawn
pub const MAX_VERTS: usize = 64; // more than this: simplified

/// The rounding error `a * b - p` of `p = a * b`, exactly (Veltkamp's split, Dekker's two-product): plain
/// multiplications and subtractions, which Rust never fuses, so no CPU runs a hardware FMA here.
/// shortcut: exact while |a|, |b| < 2^996 and |a * b| > 2^-969; hypot's inputs are scaled to <= 1, and only a side
/// under 2^-484 of the other one is below that (never in metres).
pub(crate) fn product_error(a: f64, b: f64, p: f64) -> f64 {
    let split = |v: f64| {
        let t = 134_217_729.0 * v; // 2^27 + 1
        let hi = t - (t - v);
        (hi, v - hi)
    };
    let ((ah, al), (bh, bl)) = (split(a), split(b));
    al * bl - (((p - ah * bh) - al * bh) - ah * bl)
}

/// `math.hypot(x, y)` as CPython 3.12 computes it (scaled, with the square's rounding error carried along).
pub fn hypot(x: f64, y: f64) -> f64 {
    let (ax, ay) = (x.abs(), y.abs());
    if ax.is_infinite() || ay.is_infinite() {
        return f64::INFINITY;
    }
    if x.is_nan() || y.is_nan() {
        return f64::NAN;
    }
    let max = ax.max(ay);
    if max == 0.0 || ax.min(ay) == 0.0 {
        return max;
    }
    // frexp: max = m * 2^e with 0.5 <= m < 1
    let bits = max.to_bits();
    let ex = ((bits >> 52) & 0x7ff) as i32;
    if ex == 0 || ex - 1022 > 1000 {
        return x.dhypot(y); // shortcut: subnormals and huge values never occur in metres; libm is fine there
    }
    let max_e = ex - 1022;
    let scale = f64::from_bits(((1023 - max_e) as u64) << 52); // 2^-max_e
    let (mut csum, mut frac1, mut frac2) = (1.0f64, 0.0f64, 0.0f64);
    for v in [ax, ay] {
        let v = v * scale;
        let hi = v * v;
        let lo = product_error(v, v, hi);
        let s = csum + hi;
        let s_lo = (csum - s) + hi;
        csum = s;
        frac1 += lo;
        frac2 += s_lo;
    }
    let mut h = (csum - 1.0 + (frac1 + frac2)).sqrt();
    let hi = -h * h;
    let lo = product_error(-h, h, hi);
    let s = csum + hi;
    let s_lo = (csum - s) + hi;
    csum = s;
    frac1 += lo;
    frac2 += s_lo;
    let corr = csum - 1.0 + (frac1 + frac2);
    h += corr / (2.0 * h);
    h / scale
}

/// Signed area, counter-clockwise positive.
pub fn area(p: &[P]) -> f64 {
    let mut s = 0.0;
    let n = p.len();
    for i in 0..n {
        let (x0, y0) = p[i];
        let (x1, y1) = p[(i + 1) % n];
        s += x0 * y1 - x1 * y0;
    }
    s / 2.0
}

pub fn dist_to_line(p: P, a: P, b: P) -> f64 {
    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
    let l = hypot(dx, dy);
    if l < 1e-12 {
        return hypot(p.0 - a.0, p.1 - a.1);
    }
    ((p.0 - a.0) * dy - (p.1 - a.1) * dx).abs() / l
}

/// q the tip of a needle: its neighbours coincide or the angle at q is under ~3 degrees.
pub fn spike(a: P, q: P, b: P) -> bool {
    let (ax, ay, bx, by) = (a.0 - q.0, a.1 - q.1, b.0 - q.0, b.1 - q.1);
    let (la, lb) = (hypot(ax, ay), hypot(bx, by));
    if hypot(a.0 - b.0, a.1 - b.1) < DUP_M {
        return true;
    }
    la > 0.0 && lb > 0.0 && (ax * bx + ay * by) / (la * lb) > 0.9986
}

/// Drop duplicate and nearly collinear vertices (spikes included) until none is left.
pub fn simplify_ring(p: Vec<P>) -> Vec<P> {
    let mut p = p;
    let mut changed = true;
    while changed && p.len() >= 3 {
        changed = false;
        let mut out: Vec<P> = Vec::with_capacity(p.len());
        for &q in &p {
            if out.is_empty() || hypot(q.0 - out[out.len() - 1].0, q.1 - out[out.len() - 1].1) >= DUP_M {
                out.push(q);
            }
        }
        while out.len() > 1 && hypot(out[0].0 - out[out.len() - 1].0, out[0].1 - out[out.len() - 1].1) < DUP_M {
            out.pop();
        }
        if out.len() != p.len() {
            changed = true;
        }
        p = out;
        let n = p.len();
        if n < 3 {
            break;
        }
        for i in 0..n {
            let (a, q, b) = (p[(i + n - 1) % n], p[i], p[(i + 1) % n]);
            if dist_to_line(q, a, b) < COLLINEAR_M || spike(a, q, b) {
                p.remove(i);
                changed = true;
                break;
            }
        }
    }
    p
}

/// The ring as a counter-clockwise list without closing point, duplicate or collinear vertices, simple (not
/// self-intersecting) and with at most MAX_VERTS vertices; None if nothing drawable is left.
pub fn clean(ring: &[P]) -> Option<Vec<P>> {
    if ring.len() < 3 || !ring.iter().all(|q| q.0.is_finite() && q.1.is_finite()) {
        return None;
    }
    let mut p = simplify_ring(ring.to_vec());
    if p.len() < 3 {
        return None;
    }
    if area(&p) < 0.0 {
        p.reverse();
    }
    if p.len() > MAX_VERTS || !is_simple(&p) {
        p = repair(&p)?;
    }
    if p.len() < 3 || area(&p) < MIN_AREA_M2 {
        return None;
    }
    Some(p)
}

/// A self-intersecting or too detailed ring: its largest valid part, simplified (shapely make_valid + simplify).
pub fn repair(p: &[P]) -> Option<Vec<P>> {
    let mut g = crate::citypack::shape::make_valid_largest(p)?;
    let mut tol = 0.0;
    while g.ext.len() > MAX_VERTS && tol < 5.0 {
        tol = if tol != 0.0 { tol * 2.0 } else { 0.25 };
        g = crate::citypack::simplify::simplify_polygon(&g, tol);
    }
    let mut q = simplify_ring(g.ext.clone()); // (GEOS' order: clockwise for a rebuilt ring, reversed just below)
    if q.len() < 3 {
        return None;
    }
    if area(&q) < 0.0 {
        q.reverse();
    }
    if is_simple(&q) {
        Some(q)
    } else {
        None
    }
}

fn orient(p: P, q: P, r: P) -> f64 {
    (q.0 - p.0) * (r.1 - p.1) - (q.1 - p.1) * (r.0 - p.0)
}

pub fn cross_segments(a: P, b: P, c: P, d: P) -> bool {
    let (d1, d2) = (orient(c, d, a), orient(c, d, b));
    let (d3, d4) = (orient(a, b, c), orient(a, b, d));
    ((d1 > 0.0) != (d2 > 0.0)) && ((d3 > 0.0) != (d4 > 0.0)) && d1 != 0.0 && d2 != 0.0 && d3 != 0.0 && d4 != 0.0
}

/// No two edges cross.
pub fn is_simple(p: &[P]) -> bool {
    let n = p.len();
    if n <= 3 {
        return true;
    }
    for i in 0..n {
        let (a, b) = (p[i], p[(i + 1) % n]);
        for j in (i + 2)..n {
            if i == 0 && j == n - 1 {
                continue;
            }
            if cross_segments(a, b, p[j], p[(j + 1) % n]) {
                return false;
            }
        }
    }
    true
}

/// (length, unit direction, outward unit normal) of edge a -> b of a counter-clockwise ring.
pub fn edge_frame(a: P, b: P) -> (f64, P, P) {
    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
    let l = hypot(dx, dy);
    if l < 1e-12 {
        return (0.0, (1.0, 0.0), (0.0, -1.0));
    }
    (l, (dx / l, dy / l), (dy / l, -dx / l))
}

/// Minimum-area rectangle along one of the ring's edges: (centre, u along the long side, half length, half width).
/// u points +x (or +y when along y), so the same footprint always gives the same box.
pub fn oriented_box(p: &[P]) -> (P, P, f64, f64) {
    // (area, ux, uy, vx, vy, amin, amax, bmin, bmax)
    let mut best: Option<[f64; 9]> = None;
    let n = p.len();
    for i in 0..n {
        let (l, (ux, uy), _) = edge_frame(p[i], p[(i + 1) % n]);
        if l < 1e-9 {
            continue;
        }
        let (vx, vy) = (-uy, ux);
        let (mut amin, mut bmin) = (f64::INFINITY, f64::INFINITY);
        let (mut amax, mut bmax) = (f64::NEG_INFINITY, f64::NEG_INFINITY);
        for &(x, y) in p {
            let (s, t) = (x * ux + y * uy, x * vx + y * vy);
            amin = amin.min(s);
            amax = amax.max(s);
            bmin = bmin.min(t);
            bmax = bmax.max(t);
        }
        let ar = (amax - amin) * (bmax - bmin);
        if best.map_or(true, |b| ar < b[0] - 1e-9) {
            best = Some([ar, ux, uy, vx, vy, amin, amax, bmin, bmax]);
        }
    }
    // a ring without an edge of positive length is a bug of the caller
    let [_, ux, uy, vx, vy, amin, amax, bmin, bmax] = best.expect("oriented_box: no edge of positive length");
    let (sa, sb) = ((amin + amax) / 2.0, (bmin + bmax) / 2.0);
    let c = (ux * sa + vx * sb, uy * sa + vy * sb);
    let (mut hl, mut hw) = ((amax - amin) / 2.0, (bmax - bmin) / 2.0);
    let mut u = (ux, uy);
    if hw > hl {
        u = (vx, vy);
        std::mem::swap(&mut hl, &mut hw);
    }
    if u.0 < -1e-9 || (u.0.abs() <= 1e-9 && u.1 < 0.0) {
        u = (-u.0, -u.1);
    }
    (c, u, hl, hw)
}

/// The box as a counter-clockwise ring: edge 0 and 2 along u (the long sides), 1 and 3 the ends.
pub fn box_ring(c: P, u: P, hl: f64, hw: f64) -> Vec<P> {
    let (vx, vy) = (-u.1, u.0);
    vec![
        (c.0 - u.0 * hl - vx * hw, c.1 - u.1 * hl - vy * hw),
        (c.0 + u.0 * hl - vx * hw, c.1 + u.1 * hl - vy * hw),
        (c.0 + u.0 * hl + vx * hw, c.1 + u.1 * hl + vy * hw),
        (c.0 - u.0 * hl + vx * hw, c.1 - u.1 * hl + vy * hw),
    ]
}

/// The offset of a corner between edges of outward normals n0, n1 for a unit offset of both edges (default limit 2.5).
pub fn miter(n0: P, n1: P, limit: f64) -> P {
    let s = 1.0 + n0.0 * n1.0 + n0.1 * n1.1;
    let (mut mx, mut my) = (n0.0 + n1.0, n0.1 + n1.1);
    if s < 1e-6 {
        return n1;
    }
    mx /= s;
    my /= s;
    let k = hypot(mx, my);
    if k > limit {
        mx = mx / k * limit;
        my = my / k * limit;
    }
    (mx, my)
}

pub const MITER_LIMIT: f64 = 2.5;

/// The ring moved d m outward (inward when d < 0), mitred corners (limited on sharp ones).
pub fn offset(p: &[P], d: f64) -> Vec<P> {
    let n = p.len();
    let normals: Vec<P> = (0..n).map(|i| edge_frame(p[i], p[(i + 1) % n]).2).collect();
    (0..n)
        .map(|i| {
            let m = miter(normals[(i + n - 1) % n], normals[i], MITER_LIMIT);
            (p[i].0 + m.0 * d, p[i].1 + m.1 * d)
        })
        .collect()
}

pub fn seg_dist(p: P, a: P, b: P) -> f64 {
    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
    let l2 = dx * dx + dy * dy;
    let t = if l2 < 1e-18 { 0.0 } else { (((p.0 - a.0) * dx + (p.1 - a.1) * dy) / l2).min(1.0).max(0.0) };
    hypot(p.0 - a.0 - dx * t, p.1 - a.1 - dy * t)
}

fn cross(o: P, a: P, b: P) -> f64 {
    (a.0 - o.0) * (b.1 - o.1) - (a.1 - o.1) * (b.0 - o.0)
}

/// Ear clipping of a simple counter-clockwise ring: index triples (counter-clockwise). On a ring that is not simple the
/// remainder is fanned (never fails).
pub fn triangulate(p: &[P]) -> Vec<(usize, usize, usize)> {
    let n = p.len();
    if n < 3 {
        return vec![];
    }
    let mut idx: Vec<usize> = (0..n).collect();
    let mut tris = Vec::new();
    let mut guard = 0usize;
    while idx.len() > 3 && guard < 4 * n * n {
        guard += 1;
        let m = idx.len();
        let mut found = false;
        for k in 0..m {
            let (i0, i1, i2) = (idx[(k + m - 1) % m], idx[k], idx[(k + 1) % m]);
            let (a, b, c) = (p[i0], p[i1], p[i2]);
            let cr = cross(a, b, c);
            if cr <= 1e-12 {
                if cr.abs() <= 1e-12 {
                    // a flat corner: dropped without a triangle
                    idx.remove(k);
                    found = true;
                    break;
                }
                continue;
            }
            let mut ok = true;
            for &j in &idx {
                if j == i0 || j == i1 || j == i2 {
                    continue;
                }
                let q = p[j];
                if cross(a, b, q) >= -1e-12 && cross(b, c, q) >= -1e-12 && cross(c, a, q) >= -1e-12 {
                    ok = false;
                    break;
                }
            }
            if ok {
                tris.push((i0, i1, i2));
                idx.remove(k);
                found = true;
                break;
            }
        }
        if !found {
            break;
        }
    }
    if idx.len() >= 3 {
        for k in 1..idx.len() - 1 {
            let (a, b, c) = (p[idx[0]], p[idx[k]], p[idx[k + 1]]);
            let cr = cross(a, b, c);
            if cr.abs() > 1e-12 {
                tris.push(if cr > 0.0 { (idx[0], idx[k], idx[k + 1]) } else { (idx[0], idx[k + 1], idx[k]) });
            }
        }
    }
    tris
}

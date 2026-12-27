//! Ordered polygon operations in the segment's (u,v) frame.
use crate::{
    error::{Code::RuleNonFinite, Result},
    fmath::{js_max, js_min},
};
use std::cmp::Ordering;
pub type Point = [f64; 2];
pub type Tri = [Point; 3];
pub type Rect = [f64; 4];

fn edges(poly: &[Point]) -> impl Iterator<Item = (&Point, &Point)> {
    poly.iter().zip(poly.iter().cycle().skip(1))
}
pub fn clip(poly: &[Point], vertical: bool, val: f64, ge: bool) -> Vec<Point> {
    let coord = |p: &Point| if vertical { p[1] } else { p[0] };
    let inside = |x: f64| if ge { x >= val } else { x <= val };
    let mut out = Vec::new();
    for (a, b) in edges(poly) {
        let (x, y) = (coord(a), coord(b));
        if inside(x) {
            out.push(*a);
        }
        if inside(x) != inside(y) {
            let t = (val - x) / (y - x);
            out.push([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]);
        }
    }
    out
}
pub fn area(poly: &[Point]) -> f64 {
    let mut s = 0.;
    for (p, q) in edges(poly) {
        s += p[0] * q[1] - q[0] * p[1];
    }
    0.5 * s
}
pub fn det(a: Point, b: Point, c: Point) -> f64 {
    (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
}
pub fn sort_tuples<const N: usize>(a: &mut [[f64; N]]) -> Result<()> {
    if a.iter().flatten().any(|x| !x.is_finite()) {
        return Err(RuleNonFinite.at(0));
    }
    a.sort_by(|x, y| {
        for (i, j) in x.iter().zip(y) {
            if i < j {
                return Ordering::Less;
            }
            if i > j {
                return Ordering::Greater;
            }
        }
        Ordering::Equal
    });
    Ok(())
}
pub fn merge(mut iv: Vec<Point>, tol: f64) -> Result<Vec<Point>> {
    sort_tuples(&mut iv)?;
    let mut out: Vec<Point> = Vec::new();
    for [a, b] in iv {
        if let Some(last) = out.last_mut() {
            if a <= last[1] + tol {
                last[1] = js_max(last[1], b);
                continue;
            }
        }
        out.push([a, b]);
    }
    Ok(out)
}
pub struct Face {
    pub tri: Tri,
    pub lo: Point,
    pub hi: Point,
}
impl Face {
    fn hline(&self, v: f64) -> Option<Point> {
        if !(self.lo[1] <= v && self.hi[1] >= v) {
            return None;
        }
        let mut lo = f64::INFINITY;
        let mut hi = f64::NEG_INFINITY;
        let mut any = false;
        for (a, b) in edges(&self.tri) {
            let (da, db) = (a[1] - v, b[1] - v);
            let u = if da == 0. {
                a[0]
            } else if (da < 0. && db > 0.) || (db < 0. && da > 0.) {
                a[0] + da / (da - db) * (b[0] - a[0])
            } else {
                continue;
            };
            any = true;
            lo = js_min(lo, u);
            hi = js_max(hi, u);
        }
        any.then_some([lo, hi])
    }
}
pub struct Region {
    pub faces: Vec<Face>,
    pub bounds: Rect,
}
impl Region {
    pub fn new(tris: impl Iterator<Item = Tri>) -> Self {
        let mut faces = Vec::new();
        let (mut u0, mut v0) = (f64::INFINITY, f64::INFINITY);
        let (mut u1, mut v1) = (f64::NEG_INFINITY, f64::NEG_INFINITY);
        for [a, b, c] in tris {
            let d = det(a, b, c);
            if d.abs() > 1e-9 {
                let tri = if d < 0. { [c, b, a] } else { [a, b, c] };
                let lo = [
                    js_min(js_min(a[0], b[0]), c[0]),
                    js_min(js_min(a[1], b[1]), c[1]),
                ];
                let hi = [
                    js_max(js_max(a[0], b[0]), c[0]),
                    js_max(js_max(a[1], b[1]), c[1]),
                ];
                u0 = js_min(u0, lo[0]);
                v0 = js_min(v0, lo[1]);
                u1 = js_max(u1, hi[0]);
                v1 = js_max(v1, hi[1]);
                faces.push(Face { tri, lo, hi });
            }
        }
        let bounds = if faces.is_empty() {
            [0.; 4]
        } else {
            [u0, u1, v0, v1]
        };
        Self { faces, bounds }
    }
    pub fn rect_inside(&self, [u0, u1, v0, v1]: Rect) -> bool {
        if u1 <= u0 || v1 <= v0 {
            return false;
        }
        let target = (u1 - u0) * (v1 - v0);
        let mut s = 0.;
        for Face { tri, lo, hi } in &self.faces {
            if !(lo[0] < u1 && hi[0] > u0 && lo[1] < v1 && hi[1] > v0) {
                continue;
            }
            let mut p = tri.to_vec();
            for (axis, val, ge) in [
                (false, u0, true),
                (false, u1, false),
                (true, v0, true),
                (true, v1, false),
            ] {
                p = clip(&p, axis, val, ge);
                if p.len() < 3 {
                    break;
                }
            }
            if p.len() >= 3 {
                s += area(&p);
            }
        }
        if (s - target).abs() > 1e-6 * js_max(target, 1.) {
            return false;
        }
        let g = [0., 0.25, 0.5, 0.75, 1.];
        for gv in g {
            for gu in g {
                let p = [
                    u0 + (u1 - u0) * (0.001 + 0.998 * gu),
                    v0 + (v1 - v0) * (0.001 + 0.998 * gv),
                ];
                if !self
                    .faces
                    .iter()
                    .any(|f| edges(&f.tri).all(|(a, b)| det(*a, *b, p) >= -1e-7))
                {
                    return false;
                }
            }
        }
        true
    }
    pub fn band_spans(&self, v0: f64, v1: f64) -> Result<Vec<Point>> {
        if v1 <= v0 {
            return Ok(Vec::new());
        }
        let line = |v| merge(self.faces.iter().filter_map(|f| f.hline(v)).collect(), 1e-4);
        let mut cur = line(v0 + 1e-4)?;
        for v in [0.5 * (v0 + v1), v1 - 1e-4] {
            let set = line(v)?;
            let mut nx = Vec::new();
            for [a, b] in cur {
                for &[c, d] in &set {
                    if js_min(b, d) > js_max(a, c) {
                        nx.push([js_max(a, c), js_min(b, d)]);
                    }
                }
            }
            cur = nx;
        }
        cur.retain(|&[a, b]| b - a >= 1e-3 && self.rect_inside([a, b, v0, v1]));
        Ok(cur)
    }
}

#[test]
fn ordered_keys() {
    for zero in [0., -0.] {
        let mut a = [[zero, 1.], [-zero, 1.], [zero, 0.]];
        assert!(sort_tuples(&mut a).is_ok());
        assert_eq!(a[1][0].to_bits(), zero.to_bits());
        assert_eq!(a[2][0].to_bits(), (-zero).to_bits());
    }
    assert!(sort_tuples(&mut [[f64::INFINITY]]).is_err());
}

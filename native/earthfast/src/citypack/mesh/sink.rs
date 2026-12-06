//! What the mesher draws: flat arrays, the calls that made them, and the looks (material + tint) in first-use order.
use crate::citypack::geom::{self, P};
use crate::citypack::model::Look;

pub type P3 = (f64, f64, f64);
pub type Uv = (f64, f64);

/// Flat arrays: P (x y z ...), UV (u v ...), T (i j k per triangle), M (look index per triangle), looks in first-use order.
#[derive(Debug, Default, Clone)]
pub struct Sink {
    pub looks: Vec<Look>,
    /// The first look seen for each entry of `looks`, tint unrounded (what a caller that makes materials from it needs).
    pub raw_looks: Vec<Look>,
    /// One (kind, points, look) per call, kind 0 quad, 1 tri, 2 poly: lets a caller replay the calls on its own mesh.
    pub ops: Vec<[usize; 3]>,
    pub p: Vec<f64>,
    pub uv: Vec<f64>,
    pub t: Vec<usize>,
    pub m: Vec<usize>,
    n: usize,
}

/// Python's `round(x, 4)` (Rust's formatter rounds the exact decimal value, half to even, as Python does).
fn r4(x: f64) -> f64 {
    format!("{:.4}", x).parse().unwrap()
}

impl Sink {
    pub fn new() -> Sink {
        Sink::default()
    }

    /// shortcut: looks are keyed by name and tint rounded to 4 decimals (as the fixtures key them); a per-vertex tint
    /// buffer, as RecordingSink keeps, is needed only if the boundary to upstream wants it.
    fn look(&mut self, l: &Look) -> usize {
        let key = Look(l.0.clone(), l.1.map(r4));
        match self.looks.iter().position(|k| *k == key) {
            Some(i) => i,
            None => {
                self.looks.push(key);
                self.raw_looks.push(l.clone());
                self.looks.len() - 1
            }
        }
    }

    fn push(&mut self, pts: &[P3], uvs: &[Uv]) {
        for q in pts {
            self.p.extend([q.0, q.1, q.2]);
        }
        for t in uvs {
            self.uv.extend([t.0, t.1]);
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn quad(&mut self, a: P3, b: P3, c: P3, d: P3, ua: Uv, ub: Uv, uc: Uv, ud: Uv, l: &Look) {
        let i = self.n;
        self.push(&[a, b, c, d], &[ua, ub, uc, ud]);
        self.t.extend([i, i + 1, i + 2, i, i + 2, i + 3]);
        let k = self.look(l);
        self.ops.push([0, 4, k]);
        self.m.extend([k, k]);
        self.n += 4;
    }

    #[allow(clippy::too_many_arguments)]
    pub fn tri(&mut self, a: P3, b: P3, c: P3, ua: Uv, ub: Uv, uc: Uv, l: &Look) {
        let i = self.n;
        self.push(&[a, b, c], &[ua, ub, uc]);
        self.t.extend([i, i + 1, i + 2]);
        let k = self.look(l);
        self.ops.push([1, 3, k]);
        self.m.push(k);
        self.n += 3;
    }

    /// Facing up when counter-clockwise seen from above, down when clockwise.
    pub fn poly(&mut self, pts: &[P3], uvs: &[Uv], l: &Look) {
        let xy: Vec<P> = pts.iter().map(|q| (q.0, q.1)).collect();
        let tris: Vec<(usize, usize, usize)> = if geom::area(&xy) < 0.0 {
            let k = xy.len();
            let rev: Vec<P> = xy.iter().rev().copied().collect();
            geom::triangulate(&rev).into_iter().map(|(a, b, c)| (k - 1 - c, k - 1 - b, k - 1 - a)).collect()
        } else {
            geom::triangulate(&xy)
        };
        let i = self.n;
        self.push(pts, uvs);
        let k = self.look(l);
        self.ops.push([2, pts.len(), k]);
        for (a, b, c) in tris {
            self.t.extend([i + a, i + b, i + c]);
            self.m.push(k);
        }
        self.n += pts.len();
    }
}

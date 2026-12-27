//! Source order is shared by affine lookup and the first-hit lift rule.
use super::{
    geom2d::{det, Point, Region, Tri},
    shell,
};
use crate::{
    error::{Code::*, Result},
    fmath::{self, js_max, js_min},
};
pub type Vec3 = [f64; 3];
pub type Matrix = [Vec3; 3];

pub fn triangle(raw: &[f64]) -> Result<Matrix> {
    match *raw {
        [a, b, c, d, e, f, g, h, i] => Ok([[a, b, c], [d, e, f], [g, h, i]]),
        _ => Err(ShellCounts.at(0)),
    }
}
pub struct Source {
    pub xyz: Matrix,
    pub uv: Tri,
    affine: std::cell::OnceCell<Matrix>,
}
impl Source {
    pub fn affine(&self) -> Matrix {
        *self
            .affine
            .get_or_init(|| solve3(self.uv.map(|[u, v]| [u, v, 1.]), self.xyz))
    }
}
pub struct Segment {
    pub n: Point,
    pub r: Point,
    pub o: Point,
    pub d: f64,
    pub phase: f64,
    pub u0: f64,
    pub u1: f64,
    pub v0: f64,
    pub v1: f64,
    pub src: Vec<Source>,
    pub region: Region,
}
impl Segment {
    fn new(input: &shell::Segment) -> Result<Self> {
        let n = input.n;
        let d = input.d;
        let r = [-n[1], n[0]];
        let o = [n[0] * d, n[1] * d];
        let (mut u0, mut v0) = (f64::INFINITY, f64::INFINITY);
        let (mut u1, mut v1) = (f64::NEG_INFINITY, f64::NEG_INFINITY);
        let mut src = Vec::new();
        for raw in input.src.chunks(9) {
            let mut xyz = triangle(raw)?;
            let mut uv = xyz.map(|[x, y, z]| [(x - o[0]) * r[0] + (y - o[1]) * r[1], z]);
            for [u, _] in uv {
                u0 = js_min(u0, u);
                u1 = js_max(u1, u);
            }
            let a = det(uv[0], uv[1], uv[2]);
            if a < 0. {
                uv.reverse();
                xyz.reverse();
            }
            if a.abs() > 1e-9 {
                for [_, _, z] in xyz {
                    v0 = js_min(v0, z);
                    v1 = js_max(v1, z);
                }
                src.push(Source {
                    xyz,
                    uv,
                    affine: Default::default(),
                });
            }
        }
        let region = Region::new(src.iter().map(|s| s.uv));
        Ok(Self {
            n,
            r,
            o,
            d,
            phase: 0.,
            u0,
            u1,
            v0,
            v1,
            src,
            region,
        })
    }
    pub fn world(&self, [u, v, w]: Vec3) -> Vec3 {
        [
            self.o[0] + u * self.r[0] + w * self.n[0],
            self.o[1] + u * self.r[1] + w * self.n[1],
            v,
        ]
    }
    pub fn world_n(&self, [a, b, c]: Vec3) -> Vec3 {
        [
            a * self.r[0] + c * self.n[0],
            a * self.r[1] + c * self.n[1],
            b,
        ]
    }
    fn meets(&self, b: &Self) -> bool {
        let end = |s: &Self, u| [s.o[0] + u * s.r[0], s.o[1] + u * s.r[1]];
        let [x, y] = end(self, self.u1);
        let [u, v] = end(b, b.u0);
        fmath::hypot(x - u, y - v) <= 0.1 && js_min(self.v1, b.v1) > js_max(self.v0, b.v0)
    }
}
pub fn make_segments(inputs: &[shell::Segment]) -> Result<Vec<Segment>> {
    if inputs.len() > 4096 || inputs.iter().map(|s| s.src.len() / 9).sum::<usize>() > 1 << 18 {
        return Err(Budget.at(0));
    }
    let mut segs = inputs
        .iter()
        .map(Segment::new)
        .collect::<Result<Vec<_>>>()?;
    let mut done = vec![false; segs.len()];
    for first in 0..segs.len() {
        let mark = done.get_mut(first).ok_or(Count.at(0))?;
        if *mark {
            continue;
        }
        *mark = true;
        let mut todo = vec![first];
        while let Some(i) = todo.pop() {
            for (j, visited) in done.iter_mut().enumerate() {
                if *visited {
                    continue;
                }
                let a = segs.get(i).ok_or(Count.at(0))?;
                let b = segs.get(j).ok_or(Count.at(0))?;
                let phase = if a.meets(b) {
                    a.phase + a.u1 - b.u0
                } else if b.meets(a) {
                    a.phase + a.u0 - b.u1
                } else {
                    continue;
                };
                segs.get_mut(j).ok_or(Count.at(0))?.phase = phase;
                *visited = true;
                todo.push(j);
            }
        }
    }
    Ok(segs)
}

// Pivot both sides together. The first maximum wins ties. Only the
// first two columns have rows below the diagonal.
fn pivot(a: &mut Matrix, b: &mut Matrix, start: usize, column: fn(&Vec3) -> f64) {
    let mut rows = a.iter().enumerate().skip(start);
    let Some((first, row)) = rows.next() else {
        return;
    };
    let mut best = (first, column(row).abs());
    for (i, row) in rows {
        let value = column(row).abs();
        if value > best.1 {
            best = (i, value);
        }
    }
    a.swap(first, best.0);
    b.swap(first, best.0);
}
fn solve3(mut a: Matrix, mut b: Matrix) -> Matrix {
    pivot(&mut a, &mut b, 0, |r| r[0]);
    let [top, middle, bottom] = &mut a;
    let reciprocal = 1. / top[0];
    for row in [middle, bottom] {
        row[0] *= reciprocal;
        row[1] -= row[0] * top[1];
        row[2] -= row[0] * top[2];
    }
    pivot(&mut a, &mut b, 1, |r| r[1]);
    a[2][1] *= 1. / a[1][1];
    a[2][2] -= a[2][1] * a[1][2];
    let [r0, r1, r2] = &mut b;
    for ((x, y), z) in r0.iter_mut().zip(r1).zip(r2) {
        *y -= a[1][0] * *x;
        *z -= a[2][0] * *x;
        *z -= a[2][1] * *y;
        *z /= a[2][2];
        *x -= a[0][2] * *z;
        *y -= a[1][2] * *z;
        *y /= a[1][1];
        *x -= a[0][1] * *y;
        *x /= a[0][0];
    }
    b
}
pub fn apply([a, b, c]: Matrix, [u, v]: Point) -> Vec3 {
    [
        u * a[0] + v * b[0] + c[0],
        u * a[1] + v * b[1] + c[1],
        u * a[2] + v * b[2] + c[2],
    ]
}

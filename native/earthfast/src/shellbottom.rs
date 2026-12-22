//! shells._close's bottoms that would come up through their piece. A bottom is the lowered outline cut into triangles in
//! plan; along a ribbon whose height sags between two of its stations (a sidewalk on a ramp down to an underpass) such
//! a triangle is a chord tens of metres long, over the ribbon's top by up to 0.55 m, and a car's wheel was held under
//! it (GitHub #1708). ShellSurface finds these; their bottom is then the piece itself, lowered and turned over: under
//! the piece everywhere, whatever its shape.
use std::collections::HashMap;

use numpy::PyReadonlyArray2;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type V3 = [f64; 3];
/// (the mesh vertex each new vertex copies, whether it is lowered, the triangles over the new vertices)
type Bottom = (Vec<usize>, Vec<bool>, Vec<[usize; 3]>);

fn rows3<T: numpy::Element + Copy>(a: &PyReadonlyArray2<T>) -> PyResult<Vec<[T; 3]>> {
    let a = a.as_array();
    if a.ncols() != 3 {
        return Err(PyValueError::new_err("rows of three expected"));
    }
    Ok(a.outer_iter().map(|r| [r[0], r[1], r[2]]).collect())
}
fn triangles(t: &PyReadonlyArray2<i64>, n: usize) -> PyResult<Vec<[usize; 3]>> {
    rows3(t)?
        .into_iter()
        .map(|r| {
            let mut out = [0; 3];
            for (o, v) in out.iter_mut().zip(r) {
                *o = usize::try_from(v)
                    .ok()
                    .filter(|&v| v < n)
                    .ok_or_else(|| PyValueError::new_err("a triangle outside the vertices"))?;
            }
            Ok(out)
        })
        .collect()
}
fn cross2(a: V3, b: V3, c: V3) -> f64 {
    (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
}
/// The height of triangle t's plane at p, where p lies in it in plan.
fn height_in(t: &[V3; 3], p: V3) -> Option<f64> {
    let area = cross2(t[0], t[1], t[2]);
    if area.abs() < 1e-9 {
        return None;
    }
    let w = [
        cross2(t[1], t[2], p) / area,
        cross2(t[2], t[0], p) / area,
        cross2(t[0], t[1], p) / area,
    ];
    (w.iter().all(|&w| w >= -1e-9)).then(|| w[0] * t[0][2] + w[1] * t[1][2] + w[2] * t[2][2])
}
/// How far edge a-b lies over edge c-d where the two cross in plan.
fn over_at_crossing(a: V3, b: V3, c: V3, d: V3) -> Option<f64> {
    let den = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0]);
    if den.abs() < 1e-12 {
        return None;
    }
    let s = ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / den;
    let t = ((c[0] - a[0]) * (b[1] - a[1]) - (c[1] - a[1]) * (b[0] - a[0])) / den;
    ((0. ..=1.).contains(&s) && (0. ..=1.).contains(&t))
        .then(|| a[2] + (b[2] - a[2]) * s - c[2] - (d[2] - c[2]) * t)
}
fn apart(a: &[V3], b: &[V3]) -> bool {
    (0..2).any(|k| {
        let low = |v: &[V3]| v.iter().fold(f64::INFINITY, |m, p| m.min(p[k]));
        let high = |v: &[V3]| v.iter().fold(f64::NEG_INFINITY, |m, p| m.max(p[k]));
        low(a) > high(b) || low(b) > high(a)
    })
}
/// Whether any point of `cap` is higher than `clear` under the surface below or above it. Both are flat triangles, so
/// their distance is the least at a corner of one in the other or where two edges cross.
fn comes_up(cap: &[[V3; 3]], top: &[[V3; 3]], clear: f64) -> bool {
    cap.iter().any(|c| {
        top.iter().any(|t| {
            if apart(c, t) {
                return false;
            }
            t.iter()
                .any(|&p| height_in(c, p).is_some_and(|z| z > p[2] - clear))
                || c.iter()
                    .any(|&p| height_in(t, p).is_some_and(|z| p[2] > z - clear))
                || (0..3).any(|i| {
                    (0..3).any(|j| {
                        over_at_crossing(c[i], c[(i + 1) % 3], t[j], t[(j + 1) % 3])
                            .is_some_and(|over| over > -clear)
                    })
                })
        })
    })
}

/// A mesh's pieces (triangles sharing vertices, welded as shells._weld does).
#[pyclass]
pub(crate) struct ShellSurface {
    p: Vec<V3>,
    t: Vec<[usize; 3]>,
    weld: Vec<usize>,
    /// piece -> its triangles
    pieces: HashMap<usize, Vec<usize>>,
    root: Vec<usize>,
}
impl ShellSurface {
    fn build(p: Vec<V3>, t: Vec<[usize; 3]>, weld_m: f64) -> Self {
        let mut ids: HashMap<[i64; 3], usize> = HashMap::new();
        let weld: Vec<_> = p
            .iter()
            .map(|v| {
                let key = v.map(|x| (x / weld_m).round_ties_even() as i64);
                let n = ids.len();
                *ids.entry(key).or_insert(n)
            })
            .collect();
        let mut root: Vec<usize> = (0..ids.len()).collect();
        fn find(root: &mut [usize], mut i: usize) -> usize {
            while root[i] != i {
                root[i] = root[root[i]];
                i = root[i];
            }
            i
        }
        for f in &t {
            let a = find(&mut root, weld[f[0]]);
            for &v in &f[1..] {
                let b = find(&mut root, weld[v]);
                let a = find(&mut root, a);
                root[a.max(b)] = a.min(b);
            }
        }
        for i in 0..root.len() {
            root[i] = find(&mut root, i);
        }
        let mut pieces: HashMap<usize, Vec<usize>> = HashMap::new();
        for (i, f) in t.iter().enumerate() {
            pieces.entry(root[weld[f[0]]]).or_default().push(i);
        }
        Self {
            p,
            t,
            weld,
            pieces,
            root,
        }
    }
    fn over(&self, piece: usize, cap: &[[V3; 3]], clear: f64) -> bool {
        let top: Vec<_> = self
            .pieces
            .get(&piece)
            .into_iter()
            .flatten()
            .map(|&i| self.t[i].map(|v| self.p[v]))
            .filter(|f| cross2(f[0], f[1], f[2]) > 1e-9)
            .collect();
        comes_up(cap, &top, clear)
    }
    fn lowered(&self, piece: usize, rings: &[Vec<usize>]) -> Bottom {
        let (mut src, mut low, mut tris) = (vec![], vec![], vec![]);
        let mut new: HashMap<usize, usize> = HashMap::new();
        // each opening's skirt: the ring at its height and lowered, two triangles an edge
        for ring in rings {
            let (k, at) = (ring.len(), src.len());
            src.extend(ring.iter().chain(ring).copied());
            low.extend((0..2 * k).map(|i| i >= k));
            for i in 0..k {
                let j = (i + 1) % k;
                tris.push([at + j, at + i, at + k + i]);
                tris.push([at + j, at + k + i, at + k + j]);
                new.entry(self.weld[ring[i]]).or_insert(at + k + i);
            }
        }
        // the bottom: the piece lowered and turned over
        for &i in self.pieces.get(&piece).into_iter().flatten() {
            let [a, b, c] = self.t[i].map(|v| {
                *new.entry(self.weld[v]).or_insert_with(|| {
                    src.push(v);
                    low.push(true);
                    src.len() - 1
                })
            });
            if a != b && b != c && a != c {
                tris.push([a, c, b]);
            }
        }
        (src, low, tris)
    }
}
#[pymethods]
impl ShellSurface {
    #[new]
    fn new(p: PyReadonlyArray2<f64>, t: PyReadonlyArray2<i64>, weld_m: f64) -> PyResult<Self> {
        let p = rows3(&p)?;
        let t = triangles(&t, p.len())?;
        Ok(Self::build(p, t, weld_m))
    }
    /// The piece vertex v belongs to.
    fn piece(&self, v: usize) -> PyResult<usize> {
        self.weld
            .get(v)
            .map(|&w| self.root[w])
            .ok_or_else(|| PyValueError::new_err("a vertex outside the mesh"))
    }
    /// Whether a planned bottom (`cap`: triangles over `q`) comes within `clear` of the piece's top.
    fn comes_up(
        &self,
        piece: usize,
        q: PyReadonlyArray2<f64>,
        cap: PyReadonlyArray2<i64>,
        clear: f64,
    ) -> PyResult<bool> {
        let q = rows3(&q)?;
        let cap: Vec<_> = triangles(&cap, q.len())?
            .into_iter()
            .map(|f| f.map(|v| q[v]))
            .collect();
        Ok(self.over(piece, &cap, clear))
    }
    /// The skirts and the bottom made of the piece itself. rings: its open outlines' vertices, each in its half-edges'
    /// order.
    fn bottom(&self, piece: usize, rings: Vec<Vec<usize>>) -> PyResult<Bottom> {
        if rings.iter().flatten().any(|&v| v >= self.p.len()) {
            return Err(PyValueError::new_err("a ring outside the vertices"));
        }
        Ok(self.lowered(piece, &rings))
    }
}
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ShellSurface>()
}

#[cfg(test)]
mod tests {
    use super::*;
    /// A ribbon along x, 2 m wide, at the given heights every 10 m.
    fn ribbon(z: &[f64]) -> (ShellSurface, Vec<usize>, Vec<V3>) {
        let n = z.len();
        let row = |y: f64| {
            z.iter()
                .enumerate()
                .map(move |(i, &z)| [10. * i as f64, y, z])
                .collect::<Vec<_>>()
        };
        let p = [row(0.), row(2.)].concat();
        let t = (0..n - 1)
            .flat_map(|i| [[i, i + 1, i + 1 + n], [i, i + 1 + n, i + n]])
            .collect();
        let ring: Vec<_> = (0..n).chain((n..2 * n).rev()).collect();
        let low = p.iter().map(|v| [v[0], v[1], v[2] - 0.1]).collect();
        (ShellSurface::build(p, t, 0.001), ring, low)
    }
    fn chord(q: &[V3], n: usize) -> Vec<[V3; 3]> {
        vec![[q[0], q[n - 1], q[2 * n - 1]], [q[0], q[2 * n - 1], q[n]]]
    }
    #[test]
    fn a_bottom_under_its_piece_is_left() {
        for z in [[0., 0., 0.], [0., 1., 0.]] {
            let (s, _, q) = ribbon(&z);
            assert!(!s.over(s.root[0], &chord(&q, 3), 0.02));
        }
    }
    #[test]
    fn a_chord_over_a_sag_gives_the_piece_lowered() {
        let (s, ring, q) = ribbon(&[0., -1., 0.]);
        assert!(s.over(s.root[0], &chord(&q, 3), 0.02));
        let (src, low, tris) = s.lowered(s.root[0], &[ring]);
        assert_eq!(src.len(), low.len());
        assert_eq!(tris.len(), 2 * 6 + 4);
        // every edge of the closed piece is used once each way
        let mut open: HashMap<[usize; 2], i32> = HashMap::new();
        let mut use_edges = |f: [usize; 3], lowered: [bool; 3]| {
            let id = |i: usize| 2 * f[i] + usize::from(lowered[i]);
            for i in 0..3 {
                let (a, b) = (id(i), id((i + 1) % 3));
                *open.entry([a.min(b), a.max(b)]).or_default() += if a < b { 1 } else { -1 };
            }
        };
        for f in &s.t {
            use_edges(*f, [false; 3]);
        }
        for f in &tris {
            use_edges(f.map(|v| src[v]), f.map(|v| low[v]));
        }
        assert!(open.values().all(|&n| n == 0));
    }
}

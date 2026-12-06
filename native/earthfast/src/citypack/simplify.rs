//! GEOS' `TopologyPreservingSimplifier` (shapely `simplify(tol, preserve_topology=True)`) for a polygon: Douglas-Peucker
//! per ring where a section is only flattened when the new segment crosses no other segment of the input or of what has
//! been kept so far, and a ring never drops below 4 points (3 vertices); then the ring's start vertex is tried too
//! (GEOS >= 3.12).
use crate::citypack::geom::P;
use crate::citypack::shape::Poly;

type Seg = (P, P);

fn dist_point_seg(p: P, a: P, b: P) -> f64 {
    crate::citypack::geom::seg_dist(p, a, b)
}

/// JTS `LineIntersector.isInteriorIntersection()`: the segments meet somewhere other than at an end of both.
fn interior_intersection(a: P, b: P, c: P, d: P) -> bool {
    let (r, s) = ((b.0 - a.0, b.1 - a.1), (d.0 - c.0, d.1 - c.1));
    let den = r.0 * s.1 - r.1 * s.0;
    let ca = (c.0 - a.0, c.1 - a.1);
    if den != 0.0 {
        let t = (ca.0 * s.1 - ca.1 * s.0) / den;
        let u = (ca.0 * r.1 - ca.1 * r.0) / den;
        if !(0.0..=1.0).contains(&t) || !(0.0..=1.0).contains(&u) {
            return false;
        }
        return !((t == 0.0 || t == 1.0) && (u == 0.0 || u == 1.0));
    }
    if ca.0 * r.1 - ca.1 * r.0 != 0.0 {
        return false; // parallel, apart
    }
    let l2 = r.0 * r.0 + r.1 * r.1;
    let (tc, td) = ((ca.0 * r.0 + ca.1 * r.1) / l2, ((d.0 - a.0) * r.0 + (d.1 - a.1) * r.1) / l2);
    let (lo, hi) = (tc.min(td).max(0.0), tc.max(td).min(1.0));
    lo < hi
}

struct Simplifier {
    tol: f64,
    input: Vec<(usize, usize, Seg)>, // (ring, segment index, segment) of every input segment
    output: Vec<Seg>,
}

impl Simplifier {
    fn bad(&self, ring: usize, section: (usize, usize), cand: Seg) -> bool {
        if self.output.iter().any(|s| interior_intersection(cand.0, cand.1, s.0, s.1)) {
            return true;
        }
        self.input.iter().any(|(r, i, s)| {
            !(*r == ring && *i >= section.0 && *i < section.1) && interior_intersection(cand.0, cand.1, s.0, s.1)
        })
    }

    fn section(&mut self, ring: usize, pts: &[P], res: &mut Vec<(Seg, usize, usize)>, i: usize, j: usize, depth: usize, min_size: usize) {
        let depth = depth + 1;
        if j - i == 1 {
            let s = (pts[i], pts[j]);
            res.push((s, i, j));
            self.output.push(s);
            return;
        }
        let mut valid = true;
        let size = if res.is_empty() { 0 } else { res.len() + 1 };
        if size < min_size && depth + 1 < min_size {
            valid = false;
        }
        let (mut far, mut maxd) = (i, -1.0);
        for k in (i + 1)..j {
            let d = dist_point_seg(pts[k], pts[i], pts[j]);
            if d > maxd {
                maxd = d;
                far = k;
            }
        }
        if maxd > self.tol {
            valid = false;
        }
        let cand = (pts[i], pts[j]);
        if valid && self.bad(ring, (i, j), cand) {
            valid = false;
        }
        if valid {
            res.push((cand, i, j));
            self.output.push(cand);
            return;
        }
        self.section(ring, pts, res, i, far, depth, min_size);
        self.section(ring, pts, res, far, j, depth, min_size);
    }

    /// One closed ring (first point not repeated) simplified; the output ring has its closing point removed again.
    fn ring(&mut self, ring: usize, ring_pts: &[P]) -> Vec<P> {
        let mut pts = ring_pts.to_vec();
        pts.push(ring_pts[0]);
        let n = pts.len() - 1;
        let mut res: Vec<(Seg, usize, usize)> = Vec::new();
        self.section(ring, &pts, &mut res, 0, n, 0, 4);
        let size = if res.is_empty() { 0 } else { res.len() + 1 };
        if size > 4 {
            let (first, last) = (res[0], res[res.len() - 1]);
            let simp = (last.0 .0, first.0 .1);
            // the two end segments leave the output index, and the input segments they stand for are skipped
            let mut saved = Vec::new();
            for s in [first.0, last.0] {
                if let Some(k) = self.output.iter().position(|o| *o == s) {
                    saved.push(self.output.remove(k));
                }
            }
            let skip = |i: usize| i < first.2 || i >= last.1;
            let bad = self.output.iter().any(|s| interior_intersection(simp.0, simp.1, s.0, s.1))
                || self.input.iter().any(|(r, i, s)| !(*r == ring && skip(*i)) && interior_intersection(simp.0, simp.1, s.0, s.1));
            if dist_point_seg(first.0 .0, simp.0, simp.1) <= self.tol && !bad {
                self.output.push(simp);
                res[0].0 = simp;
                res.pop();
            } else {
                self.output.extend(saved);
            }
        }
        res.iter().map(|s| s.0 .0).collect()
    }
}

/// `Polygon.simplify(tol, preserve_topology=True)`: exterior and holes with the vertices GEOS keeps (the ring starts at
/// the vertex GEOS starts it at).
pub fn simplify_polygon(poly: &Poly, tol: f64) -> Poly {
    let rings: Vec<&Vec<P>> = std::iter::once(&poly.ext).chain(poly.holes.iter()).collect();
    let mut input = Vec::new();
    for (r, ring) in rings.iter().enumerate() {
        let n = ring.len();
        for i in 0..n {
            input.push((r, i, (ring[i], ring[(i + 1) % n])));
        }
    }
    let mut s = Simplifier { tol, input, output: Vec::new() };
    let mut out: Vec<Vec<P>> = rings.iter().enumerate().map(|(r, ring)| s.ring(r, ring)).collect();
    let ext = out.remove(0);
    Poly { ext, holes: out }
}

//! The planar arrangement of one closed curve: nodes it where it crosses or touches itself, finds the faces, gives each
//! face its winding number, and traces the boundary of a chosen set of faces. This is what GEOS does inside
//! `make_valid` (even-odd faces) and `buffer` (faces of positive winding).
//!
//! shortcut: snapping tolerance SNAP on plain f64 (GEOS uses robust predicates and snap-rounding on failure); fine for
//! metre footprints with millimetre coordinates, not for degenerate slivers under 1e-9 m.
use crate::dm::Dm;
use crate::citypack::geom::P;

pub const SNAP: f64 = 1e-9;

pub struct Arrangement {
    pub nodes: Vec<P>,
    crossing: Vec<bool>, // the curve meets itself here (not just two neighbouring segments)
    /// undirected edges (u, v, w): w = net number of curve segments running u -> v (minus those running v -> u)
    edges: Vec<(usize, usize, i32)>,
    out: Vec<Vec<usize>>, // outgoing half-edges per node, counter-clockwise by angle
    pos: Vec<usize>,      // index of a half-edge in its node's list
    next: Vec<usize>,
    pub face: Vec<usize>, // face on the left of each half-edge
    pub area: Vec<f64>,   // signed area of each face (negative: an outer boundary)
    pub winding: Vec<i32>,
}

fn find_node(nodes: &mut Vec<P>, p: P) -> usize {
    if let Some(i) = nodes.iter().position(|q| (q.0 - p.0).abs() <= SNAP && (q.1 - p.1).abs() <= SNAP) {
        return i;
    }
    nodes.push(p);
    nodes.len() - 1
}

impl Arrangement {
    pub fn edge_count(&self) -> usize {
        self.edges.len()
    }
    fn from(&self, h: usize) -> usize {
        let e = self.edges[h >> 1];
        if h & 1 == 0 { e.0 } else { e.1 }
    }
    fn to(&self, h: usize) -> usize {
        self.from(h ^ 1)
    }
    fn weight(&self, h: usize) -> i32 {
        let w = self.edges[h >> 1].2;
        if h & 1 == 0 { w } else { -w }
    }

    /// Node the closed curve `pts` (last joins first) and build faces and winding numbers.
    pub fn new(pts: &[P]) -> Arrangement {
        let n = pts.len();
        let segs: Vec<(P, P)> = (0..n).map(|i| (pts[i], pts[(i + 1) % n])).filter(|s| s.0 != s.1).collect();
        let mut nodes: Vec<P> = Vec::new();
        let mut crossing: Vec<usize> = Vec::new();
        // per segment: split points (parameter along it, node)
        let mut splits: Vec<Vec<(f64, usize)>> = Vec::with_capacity(segs.len());
        for &(a, b) in &segs {
            let (na, nb) = (find_node(&mut nodes, a), find_node(&mut nodes, b));
            splits.push(vec![(0.0, na), (1.0, nb)]);
        }
        for i in 0..segs.len() {
            for j in (i + 1)..segs.len() {
                let (a, b) = segs[i];
                let (c, d) = segs[j];
                let r = (b.0 - a.0, b.1 - a.1);
                let s = (d.0 - c.0, d.1 - c.1);
                let den = r.0 * s.1 - r.1 * s.0;
                let ca = (c.0 - a.0, c.1 - a.1);
                let (lr, ls) = ((r.0 * r.0 + r.1 * r.1).sqrt(), (s.0 * s.0 + s.1 * s.1).sqrt());
                if den.abs() > 1e-12 * lr * ls {
                    let t = (ca.0 * s.1 - ca.1 * s.0) / den;
                    let u = (ca.0 * r.1 - ca.1 * r.0) / den;
                    let (e0, e1) = (SNAP / lr, SNAP / ls);
                    if t >= -e0 && t <= 1.0 + e0 && u >= -e1 && u <= 1.0 + e1 {
                        let (t, u) = (t.clamp(0.0, 1.0), u.clamp(0.0, 1.0));
                        // the point sits on the segment whose end it is, else on segment i
                        let pt = if t == 0.0 { a } else if t == 1.0 { b } else if u == 0.0 { c } else if u == 1.0 { d } else { (a.0 + t * r.0, a.1 + t * r.1) };
                        let nd = find_node(&mut nodes, pt);
                        let neighbours = (j == i + 1 && t == 1.0 && u == 0.0) || (i == 0 && j == segs.len() - 1 && t == 0.0 && u == 1.0);
                        if !neighbours {
                            crossing.push(nd);
                        }
                        splits[i].push((t, nd));
                        splits[j].push((u, nd));
                    }
                } else {
                    // parallel: collinear overlap puts each segment's ends on the other
                    let dist = |p: P, o: P, dir: P, l: f64| ((p.0 - o.0) * dir.1 - (p.1 - o.1) * dir.0).abs() / l;
                    if dist(c, a, r, lr) <= SNAP && dist(d, a, r, lr) <= SNAP {
                        for (q, own) in [(c, false), (d, false), (a, true), (b, true)] {
                            let (o, dir, l2, sidx) = if own { (c, s, ls * ls, j) } else { (a, r, lr * lr, i) };
                            let t = ((q.0 - o.0) * dir.0 + (q.1 - o.1) * dir.1) / l2;
                            if t > 0.0 && t < 1.0 {
                                let nd = find_node(&mut nodes, q);
                                crossing.push(nd);
                                splits[sidx].push((t, nd));
                            }
                        }
                    }
                }
            }
        }
        // pieces of every segment, merged by endpoints with their signed weights
        let mut edges: Vec<(usize, usize, i32)> = Vec::new();
        for sp in splits.iter_mut() {
            sp.sort_by(|x, y| x.0.partial_cmp(&y.0).unwrap());
            for w in sp.windows(2) {
                let (u, v) = (w[0].1, w[1].1);
                if u == v {
                    continue;
                }
                let (lo, hi, sgn) = if u < v { (u, v, 1) } else { (v, u, -1) };
                match edges.iter_mut().find(|e| e.0 == lo && e.1 == hi) {
                    Some(e) => e.2 += sgn,
                    None => edges.push((lo, hi, sgn)),
                }
            }
        }
        let mut flags = vec![false; nodes.len()];
        for c in crossing {
            flags[c] = true;
        }
        let mut g = Arrangement { nodes, crossing: flags, edges, out: vec![], pos: vec![], next: vec![], face: vec![], area: vec![], winding: vec![] };
        g.build();
        g
    }

    fn build(&mut self) {
        let nh = self.edges.len() * 2;
        let mut out = vec![Vec::new(); self.nodes.len()];
        for h in 0..nh {
            out[self.from(h)].push(h);
        }
        let ang = |g: &Arrangement, h: usize| {
            let (a, b) = (g.nodes[g.from(h)], g.nodes[g.to(h)]);
            (b.1 - a.1).datan2(b.0 - a.0)
        };
        for l in out.iter_mut() {
            l.sort_by(|&x, &y| ang(self, x).partial_cmp(&ang(self, y)).unwrap().then(x.cmp(&y)));
        }
        let mut pos = vec![0; nh];
        for l in &out {
            for (k, &h) in l.iter().enumerate() {
                pos[h] = k;
            }
        }
        self.out = out;
        self.pos = pos;
        // next half-edge of a face: at the head, the edge clockwise-next from the twin
        self.next = (0..nh)
            .map(|h| {
                let v = self.to(h);
                let l = &self.out[v];
                l[(self.pos[h ^ 1] + l.len() - 1) % l.len()]
            })
            .collect();
        let mut face = vec![usize::MAX; nh];
        let mut area = Vec::new();
        for h0 in 0..nh {
            if face[h0] != usize::MAX {
                continue;
            }
            let f = area.len();
            let (mut h, mut s) = (h0, 0.0);
            loop {
                face[h] = f;
                let (a, b) = (self.nodes[self.from(h)], self.nodes[self.to(h)]);
                s += a.0 * b.1 - b.0 * a.1;
                h = self.next[h];
                if h == h0 {
                    break;
                }
            }
            area.push(s / 2.0);
        }
        self.face = face;
        self.area = area;
        // winding numbers by flooding across edges from an outer face (the graph of one closed curve is connected)
        let mut wind = vec![i32::MIN; self.area.len()];
        if let Some(f0) = self.area.iter().position(|&a| a <= 0.0) {
            wind[f0] = 0;
            let mut stack = vec![f0];
            let mut by_face: Vec<Vec<usize>> = vec![Vec::new(); self.area.len()];
            for h in 0..nh {
                by_face[self.face[h]].push(h);
            }
            while let Some(f) = stack.pop() {
                for &h in &by_face[f] {
                    let g = self.face[h ^ 1];
                    if wind[g] == i32::MIN {
                        wind[g] = wind[f] - self.weight(h); // left = right + weight
                        stack.push(g);
                    }
                }
            }
        }
        self.winding = wind.into_iter().map(|w| if w == i32::MIN { 0 } else { w }).collect();
    }

    /// Boundary of the union of the faces for which `pick(winding)` holds, as rings (shells counter-clockwise, holes
    /// clockwise) with their signed area. Only bounded faces count.
    pub fn rings(&self, pick: impl Fn(i32) -> bool) -> Vec<(Vec<P>, f64)> {
        let sel = |f: usize| self.area[f] > 0.0 && pick(self.winding[f]);
        let nh = self.edges.len() * 2;
        let is_b = |h: usize| sel(self.face[h]) && !sel(self.face[h ^ 1]);
        let mut seen = vec![false; nh];
        let mut res = Vec::new();
        for h0 in 0..nh {
            if seen[h0] || !is_b(h0) {
                continue;
            }
            let mut ids = Vec::new();
            let mut h = h0;
            loop {
                seen[h] = true;
                ids.push(self.from(h));
                let v = self.to(h);
                let l = &self.out[v];
                let mut k = self.pos[h ^ 1];
                loop {
                    k = (k + l.len() - 1) % l.len();
                    if is_b(l[k]) {
                        break;
                    }
                }
                h = l[k];
                if h == h0 || seen[h] {
                    break;
                }
            }
            // a ring through a node twice (a hole or a second lobe pinched to it) is cut there into its parts
            let mut stack: Vec<usize> = Vec::new();
            let mut parts: Vec<Vec<usize>> = Vec::new();
            for id in ids {
                if let Some(k) = stack.iter().position(|&x| x == id) {
                    let mut part = stack.split_off(k + 1);
                    part.insert(0, id);
                    parts.push(part);
                } else {
                    stack.push(id);
                }
            }
            parts.push(stack);
            for part in parts {
                if part.len() < 3 {
                    continue;
                }
                // GEOS starts a ring at the smallest of its graph nodes (where the curve starts or crosses itself)
                let node_pt = |i: usize| self.nodes[i];
                let start = (0..part.len())
                    .filter(|&k| part[k] == 0 || self.crossing[part[k]])
                    .min_by(|&a, &b| node_pt(part[a]).partial_cmp(&node_pt(part[b])).unwrap())
                    .unwrap_or(0);
                let ring: Vec<P> = (0..part.len()).map(|k| self.nodes[part[(start + k) % part.len()]]).collect();
                let a = crate::citypack::geom::area(&ring);
                res.push((ring, a));
            }
        }
        res
    }
}

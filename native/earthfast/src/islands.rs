//! Short cycles of a road graph (islands._cycles: roundabouts, teardrop islands): a depth-first walk per edge back to
//! its start, ~1.2 s of Python for 8 of Bratislava's road tiles (2026-10-28).

use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap, HashSet, VecDeque};

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// Each short cycle of the graph whose edges are (a[k], b[k], length[k]) once, in islands._cycles' order: per start
/// edge k0 (its b back to its a; a closed edge alone), a stack walk taking each node's edges in index order, at most
/// max_edges edges and max_loop m; a cycle seen before (the same set of edges) left out. (off (c + 1), edge (m),
/// forward (m)): cycle i is edge[off[i]..off[i + 1]], each traversed from its start (forward) or its end.
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn road_cycles<'py>(py: Python<'py>, a: PyReadonlyArray1<'py, i64>, b: PyReadonlyArray1<'py, i64>,
                        length: PyReadonlyArray1<'py, f64>, max_edges: usize, max_loop: f64)
                        -> (Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<bool>>) {
    let (a, b, length) = (a.as_array().to_vec(), b.as_array().to_vec(), length.as_array().to_vec());
    let (off, edge, fwd) = py.detach(|| cycles_of(&a, &b, &length, max_edges, max_loop));
    (off.into_pyarray(py), edge.into_pyarray(py), fwd.into_pyarray(py))
}

/// A node of the way home's search, the nearest first.
struct Near(f64, usize);

impl PartialEq for Near {
    fn eq(&self, o: &Self) -> bool {
        self.cmp(o) == Ordering::Equal
    }
}
impl Eq for Near {}
impl PartialOrd for Near {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl Ord for Near {
    fn cmp(&self, o: &Self) -> Ordering {
        o.0.total_cmp(&self.0).then(o.1.cmp(&self.1))
    }
}

/// road_cycles' cycles. The walk of a start edge goes on only where its start can still be reached: per node the fewest
/// edges back to it, and the least length back to a neighbour of it (the closing edge's own length was never counted).
/// Without them every path of ten roads within 450 m was walked to its end; the cycles and their order are the same.
fn cycles_of(a: &[i64], b: &[i64], length: &[f64], max_edges: usize, max_loop: f64) -> (Vec<i64>, Vec<i64>, Vec<bool>) {
    let n = a.len();
    let mut ids: HashMap<i64, usize> = HashMap::new();
    let mut adj: Vec<Vec<usize>> = Vec::new();
    let mut ends = Vec::with_capacity(n);
    for k in 0..n {
        let mut id = |v: i64| *ids.entry(v).or_insert_with(|| {
            adj.push(Vec::new());
            adj.len() - 1
        });
        let e = (id(a[k]), id(b[k]));
        adj[e.0].push(k);
        adj[e.1].push(k);
        ends.push(e);
    }
    // (lengths a bound can be made of: all of them, but for a caller's odd ones)
    let bound = length.iter().all(|v| v.is_finite() && *v >= 0.0);
    let slack = max_loop + 1e-6 * (1.0 + max_loop.abs());
    let nodes = adj.len();
    let (mut hops, mut home) = (vec![usize::MAX; nodes], vec![f64::INFINITY; nodes]);
    let mut touched: Vec<usize> = Vec::new();
    let mut seen: HashSet<Vec<usize>> = HashSet::new();
    let (mut off, mut edge, mut fwd) = (vec![0i64], Vec::new(), Vec::new());
    let mut cycle: Vec<(usize, bool)> = Vec::new();
    // the paths walked: (the path before, its last edge, forward), the first its start edge
    let mut arena: Vec<(usize, usize, bool)> = Vec::new();
    let mut stack: Vec<(usize, usize, usize, f64)> = Vec::new();     // (node, path, its edges, its length)
    let mut keep = |cycle: &[(usize, bool)]| {
        let mut key: Vec<usize> = cycle.iter().map(|&(k, _)| k).collect();
        key.sort_unstable();
        if seen.insert(key) {
            for &(k, f) in cycle {
                edge.push(k as i64);
                fwd.push(f);
            }
            off.push(edge.len() as i64);
        }
    };
    for k0 in 0..n {
        let (a0, b0) = ends[k0];
        if a0 == b0 {
            keep(&[(k0, true)]);
            continue;
        }
        for v in touched.drain(..) {
            hops[v] = usize::MAX;
            home[v] = f64::INFINITY;
        }
        // the way home from each node, without k0 and never through a0 (a walk ends there)
        let other = |k: usize, v: usize| if ends[k].0 == v { ends[k].1 } else { ends[k].0 };
        let mut queue = VecDeque::new();
        let mut heap = BinaryHeap::new();
        for &k in &adj[a0] {
            let v = other(k, a0);
            if k != k0 && v != a0 && hops[v] == usize::MAX {
                hops[v] = 1;
                home[v] = 0.0;
                touched.push(v);
                queue.push_back(v);
                heap.push(Near(0.0, v));
            }
        }
        while let Some(v) = queue.pop_front() {
            if hops[v] > max_edges {
                continue;
            }
            for &k in &adj[v] {
                let w = other(k, v);
                if k != k0 && w != a0 && hops[w] == usize::MAX {
                    hops[w] = hops[v] + 1;
                    touched.push(w);
                    queue.push_back(w);
                }
            }
        }
        while let Some(Near(d, v)) = heap.pop() {
            if !bound || d > home[v] {
                continue;
            }
            for &k in &adj[v] {
                let (w, dw) = (other(k, v), d + length[k]);
                if k != k0 && w != a0 && hops[w] != usize::MAX && dw < home[w] && dw <= slack {
                    home[w] = dw;
                    heap.push(Near(dw, w));
                }
            }
        }
        // (a path of `len` edges, l m long, at node v: can it still close?)
        let closes = |v: usize, len: usize, l: f64| hops[v] != usize::MAX && len + hops[v] - 1 <= max_edges
            && (!bound || l + home[v] <= slack);
        arena.clear();
        stack.clear();
        arena.push((usize::MAX, k0, true));
        if closes(b0, 1, length[k0]) {
            stack.push((b0, 0, 1, length[k0]));
        }
        while let Some((nd, path, len, l)) = stack.pop() {
            if len > max_edges || l > max_loop {
                continue;
            }
            for &k in &adj[nd] {
                let mut p = path;
                while p != usize::MAX && arena[p].1 != k {
                    p = arena[p].0;
                }
                if p != usize::MAX {
                    continue;
                }
                let f = ends[k].0 == nd;
                let nxt = if f { ends[k].1 } else { ends[k].0 };
                if nxt == a0 {
                    cycle.clear();
                    cycle.push((k, f));
                    let mut p = path;
                    while p != usize::MAX {
                        cycle.push((arena[p].1, arena[p].2));
                        p = arena[p].0;
                    }
                    cycle.reverse();
                    keep(&cycle);
                } else if len < max_edges && closes(nxt, len + 1, l + length[k]) {
                    arena.push((path, k, f));
                    stack.push((nxt, arena.len() - 1, len + 1, l + length[k]));
                }
            }
        }
    }
    (off, edge, fwd)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The walk as it was: every path to its end.
    fn walked(a: &[i64], b: &[i64], length: &[f64], max_edges: usize, max_loop: f64) -> (Vec<i64>, Vec<i64>, Vec<bool>) {
        let n = a.len();
        let mut adj: HashMap<i64, Vec<usize>> = HashMap::new();
        for k in 0..n {
            adj.entry(a[k]).or_default().push(k);
            adj.entry(b[k]).or_default().push(k);
        }
        let mut seen: HashSet<Vec<usize>> = HashSet::new();
        let (mut off, mut edge, mut fwd) = (vec![0i64], Vec::new(), Vec::new());
        for k0 in 0..n {
            let (a0, b0, l0) = (a[k0], b[k0], length[k0]);
            let mut cycles: Vec<Vec<(usize, bool)>> = Vec::new();
            if a0 == b0 {
                cycles.push(vec![(k0, true)]);
            } else {
                let mut stack: Vec<(i64, Vec<(usize, bool)>, f64)> = vec![(b0, vec![(k0, true)], l0)];
                while let Some((nd, path, l)) = stack.pop() {
                    if path.len() > max_edges || l > max_loop {
                        continue;
                    }
                    for &k in &adj[&nd] {
                        if path.iter().any(|&(q, _)| q == k) {
                            continue;
                        }
                        let f = a[k] == nd;
                        let nxt = if f { b[k] } else { a[k] };
                        let mut c = path.clone();
                        c.push((k, f));
                        if nxt == a0 {
                            cycles.push(c);
                        } else if path.len() < max_edges {
                            stack.push((nxt, c, l + length[k]));
                        }
                    }
                }
            }
            for c in cycles {
                let mut key: Vec<usize> = c.iter().map(|&(k, _)| k).collect();
                key.sort_unstable();
                if seen.insert(key) {
                    for (k, f) in c {
                        edge.push(k as i64);
                        fwd.push(f);
                    }
                    off.push(edge.len() as i64);
                }
            }
        }
        (off, edge, fwd)
    }

    #[test]
    fn the_way_home_leaves_no_cycle_out() {
        let mut x = 12345u64;
        let mut r = |m: u64| {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            x % m
        };
        let mut some = 0;
        for round in 0..400 {
            let (nodes, edges) = (3 + r(14), 2 + r(26));
            let (mut a, mut b, mut l) = (vec![], vec![], vec![]);
            for _ in 0..edges {
                // (closed edges, twin edges and the same end twice among them; every fourth graph in whole metres, whose
                // loops can be exactly max_loop long)
                a.push(r(nodes) as i64 * 7 - 5);
                b.push(r(nodes) as i64 * 7 - 5);
                l.push(if round % 4 == 0 { (1 + r(9)) as f64 * 10.0 } else { r(90_000) as f64 / 997.0 });
            }
            let (me, ml) = (1 + r(7) as usize, 40.0 + r(20) as f64 * 10.0);
            let got = cycles_of(&a, &b, &l, me, ml);
            some += got.0.len() - 1;
            assert_eq!(got, walked(&a, &b, &l, me, ml), "round {round}: {me} edges, {ml} m");
        }
        assert!(some > 2000, "{some} cycles");
    }
}

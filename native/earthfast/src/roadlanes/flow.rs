//! A single ordered junction graph serves both ramp correction and lane inference.
#[path = "hash.rs"]
mod hash;
pub(crate) use hash::FxBuild;
use std::{
    collections::{HashMap, HashSet},
    hash::Hash,
};

/// A node of lane_flow: a road end's lon / lat in micro-degrees, rounded.
pub(crate) type NodeKey = (i64, i64);

/// lane_flow's node of a point.
#[inline]
pub(crate) fn node_key(lon: f64, lat: f64) -> NodeKey {
    ((lon * 1e6).round() as i64, (lat * 1e6).round() as i64)
}

/// The least lane count a motorway link's map count is checked from (ramp_lane_rule) ...
pub(crate) const RAMP_RULE_MIN_LANES: f64 = 3.0;
/// ... and by how many lanes it must exceed what its diverge gives.
pub(crate) const RAMP_RULE_EXCESS: f64 = 2.0;

type Edge = (NodeKey, NodeKey, [f64; 4]);

/// One compact range per node. Insert in reverse so each range preserves
/// feature order, including when the two ends belong to the same node.
struct Adj {
    offsets: Vec<usize>,
    roads: Vec<usize>,
}

impl Adj {
    fn new(nodes: usize, destinations: &[usize]) -> Self {
        let mut offsets = vec![0; nodes + 1];
        for &node in destinations {
            offsets[node] += 1;
        }
        for i in 1..=nodes {
            offsets[i] += offsets[i - 1];
        }
        let mut roads = vec![0; destinations.len()];
        for (i, &node) in destinations.iter().enumerate().rev() {
            offsets[node] -= 1;
            roads[offsets[node]] = i;
        }
        Self { offsets, roads }
    }
    fn at(&self, node: usize) -> &[usize] {
        &self.roads[self.offsets[node]..self.offsets[node + 1]]
    }
}

struct Graph {
    tail: Vec<usize>,
    head: Vec<usize>,
    blocked: Vec<bool>,
    incoming: Adj,
    outgoing: Adj,
}

impl Graph {
    fn new(edges: &[Edge], blockers: impl IntoIterator<Item = NodeKey>) -> Self {
        let mut node: HashMap<NodeKey, usize, FxBuild> =
            HashMap::with_capacity_and_hasher(edges.len(), Default::default());
        let mut tail = Vec::with_capacity(edges.len());
        let mut head = Vec::with_capacity(edges.len());
        for &(a, b, row) in edges {
            let len = node.len();
            let u = *node.entry(a).or_insert(len);
            let len = node.len();
            let v = *node.entry(b).or_insert(len);
            let (start, end) = if row[0] > 0. { (u, v) } else { (v, u) };
            tail.push(start);
            head.push(end);
        }
        let nodes = node.len();
        let mut blocked = vec![false; nodes];
        for k in blockers {
            if let Some(&j) = node.get(&k) {
                blocked[j] = true;
            }
        }
        drop(node);
        let incoming = Adj::new(nodes, &head);
        let outgoing = Adj::new(nodes, &tail);
        Self {
            tail,
            head,
            blocked,
            incoming,
            outgoing,
        }
    }

    // A ramp without corroborating width or turn data cannot take more
    // lanes than the arriving mainline can give at a clear diverge.
    fn ramp_lane_rule(&self, edges: &[Edge], cand: &[bool]) -> Vec<f64> {
        if cand.is_empty() {
            return Vec::new();
        }
        let mut out = vec![f64::NAN; edges.len()];
        for (i, &check) in cand.iter().enumerate() {
            let mapped = edges[i].2[1];
            if !check || mapped.is_nan() {
                continue;
            }
            let t = self.tail[i];
            let ins = self.incoming.at(t);
            let outs = self.outgoing.at(t);
            if self.blocked[t]
                || outs.len() < 2
                || ins.is_empty()
                || ins.iter().any(|&j| edges[j].2[2] > 0.5)
            {
                continue;
            }
            let lanes = |&j: &usize| {
                let row = edges[j].2;
                if row[1].is_nan() {
                    row[3]
                } else {
                    row[1]
                }
            };
            let arriving = ins.iter().map(lanes).sum::<f64>();
            let others = outs.iter().filter(|&&j| j != i).map(lanes).sum::<f64>();
            if arriving.is_nan() || others.is_nan() {
                continue;
            }
            let gives = (arriving - others).max(1.);
            if mapped >= RAMP_RULE_MIN_LANES && mapped - gives >= RAMP_RULE_EXCESS {
                out[i] = gives;
            }
        }
        out
    }

    fn infer(&self, i: usize, lanes: &[f64]) -> Option<f64> {
        let (t, h) = (self.tail[i], self.head[i]);
        let (at, bt) = (self.incoming.at(t), self.outgoing.at(t));
        let (ah, bh) = (self.incoming.at(h), self.outgoing.at(h));
        if !self.blocked[t] && bt.len() == 1 {
            if let Some(v) = sum(at, lanes, None) {
                return Some(v);
            }
        }
        if !self.blocked[h] && ah.len() == 1 {
            if let Some(v) = sum(bh, lanes, None) {
                return Some(v);
            }
        }
        // Exclude the current branch only on its own side. A self-loop
        // still contributes to the opposite side at the same junction.
        if !self.blocked[t] && bt.len() > 1 {
            if let (Some(a), Some(b)) = (sum(at, lanes, None), sum(bt, lanes, Some(i))) {
                if a - b >= 1. {
                    return Some(a - b);
                }
            }
        }
        if !self.blocked[h] && ah.len() > 1 {
            if let (Some(a), Some(b)) = (sum(bh, lanes, None), sum(ah, lanes, Some(i))) {
                if a - b >= 1. {
                    return Some(a - b);
                }
            }
        }
        None
    }
}

fn sum(roads: &[usize], lanes: &[f64], skip: Option<usize>) -> Option<f64> {
    if roads.is_empty() {
        return None;
    }
    let mut total = 0.;
    for &j in roads {
        if skip == Some(j) {
            continue;
        }
        if lanes[j].is_nan() {
            return None;
        }
        total += lanes[j];
    }
    Some(total)
}

pub(crate) fn solve(
    edges: &[Edge],
    cand: &[bool],
    blockers: impl IntoIterator<Item = NodeKey>,
    max_lanes: f64,
) -> (Vec<f64>, Vec<f64>) {
    if edges.is_empty() {
        return (Vec::new(), Vec::new());
    }
    let graph = Graph::new(edges, blockers);
    let fixed = graph.ramp_lane_rule(edges, cand);
    let mut lanes = Vec::with_capacity(edges.len());
    #[derive(Clone, Copy, PartialEq)]
    enum State {
        Mapped,
        Unknown,
        Default,
        Improved,
    }
    let mut states = Vec::with_capacity(edges.len());
    for (i, edge) in edges.iter().enumerate() {
        let mut v = fixed.get(i).copied().unwrap_or(f64::NAN);
        if v.is_nan() {
            v = edge.2[1];
        }
        if v.is_nan() && edge.2[2] > 0.5 {
            v = 1.;
        }
        lanes.push(v);
        states.push(if v.is_nan() {
            State::Unknown
        } else {
            State::Mapped
        });
    }
    // First propagate map counts. Only after that phase reaches a fixed
    // point may class defaults help a merge add lanes to another road.
    for phase in 0..2 {
        if phase == 1 {
            for i in 0..edges.len() {
                if lanes[i].is_nan() && !edges[i].2[3].is_nan() {
                    states[i] = State::Default;
                    lanes[i] = edges[i].2[3];
                }
            }
        }
        for _ in 0..16 {
            let mut changed = false;
            for i in 0..edges.len() {
                if !lanes[i].is_nan() && !matches!(states[i], State::Default | State::Improved) {
                    continue;
                }
                let Some(v) = graph.infer(i, &lanes) else {
                    continue;
                };
                if phase == 1 && v <= edges[i].2[3] {
                    continue;
                }
                let v = v.min(max_lanes);
                changed |= lanes[i].is_nan() || (v - lanes[i]).abs() > 0.5;
                lanes[i] = v;
                if states[i] == State::Default {
                    states[i] = State::Improved;
                }
            }
            if !changed {
                break;
            }
        }
    }
    for (v, state) in lanes.iter_mut().zip(states) {
        if matches!(state, State::Mapped | State::Default) {
            *v = f64::NAN;
        }
    }
    (lanes, fixed)
}

/// Signed direction in geometry order, mapped count, link flag and
/// class default. A NaN count or default means missing. A segment with
/// zero direction blocks propagation at both ends. Ramp candidates
/// are motorway links lacking corroborating width or turn data.
pub(crate) struct Input<K> {
    pub id: K,
    pub ends: Option<[f64; 4]>,
    pub attrs: [f64; 4],
    pub ramp: bool,
}

/// All home rows precede neighbours. Keep the first occurrence of an ID,
/// even if it is a blocker or lacks a usable line.
pub(crate) fn cells<K: Eq + Hash>(
    home: usize,
    total: usize,
    rows: impl IntoIterator<Item = Input<K>>,
    max_lanes: f64,
) -> (Vec<f64>, Vec<f64>) {
    let mut seen: HashSet<K, FxBuild> =
        HashSet::with_capacity_and_hasher(total, Default::default());
    let mut edges = Vec::new();
    let mut blockers = Vec::new();
    let mut candidates = Vec::new();
    let mut mine = Vec::new();
    for (r, row) in rows.into_iter().enumerate() {
        if !seen.insert(row.id) {
            continue;
        }
        let Some([x, y, u, v]) = row.ends else {
            continue;
        };
        let (a, b) = (node_key(x, y), node_key(u, v));
        if row.attrs[0] == 0. {
            blockers.extend([a, b]);
        } else {
            if r < home {
                mine.push(r);
            }
            edges.push((a, b, row.attrs));
            candidates.push(row.ramp);
        }
    }
    drop(seen);
    let mut out = vec![f64::NAN; home];
    let mut ramp = vec![f64::NAN; home];
    if !mine.is_empty() {
        let (got, fixed) = solve(&edges, &candidates, blockers, max_lanes);
        for (i, r) in mine.into_iter().enumerate() {
            out[r] = got[i];
            ramp[r] = fixed[i];
        }
    }
    (out, ramp)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn edge(id: &str, a: f64, b: f64, n: f64) -> Input<&str> {
        Input {
            id,
            ends: Some([a, 0., b, 0.]),
            attrs: [1., n, 0., 1.],
            ramp: false,
        }
    }

    #[test]
    fn first_occurrence_wins_even_without_geometry() {
        let first = Input {
            ends: None,
            ..edge("link", -2., 0., 1.)
        };
        let local = edge("target", 0., 1., f64::NAN);
        let halo = edge("feed", -1., 0., 3.);
        let copy = edge("link", -2., 0., 1.);
        let (got, _) = cells(2, 4, [first, local, halo, copy], 8.);
        assert!(got[0].is_nan());
        assert_eq!(got[1], 3.);
    }

    #[test]
    fn ramp_corrections_feed_the_same_graph() {
        let ramp = Input {
            attrs: [1., 3., 1., 2.],
            ramp: true,
            ..edge("exit", 0., 2., 3.)
        };
        let before = edge("in", -1., 0., 3.);
        let continuation = edge("main", 0., 1., 3.);
        let after = edge("after", 2., 3., f64::NAN);
        let (got, fixed) = cells(2, 4, [ramp, after, before, continuation], 8.);
        assert_eq!(fixed[0], 1.);
        assert_eq!(got[1], 1.);
        assert!(got[0].is_nan() && fixed[1].is_nan());
    }

    #[test]
    fn a_branch_cannot_infer_from_itself_or_cross_a_blocker() {
        let ring = edge("loop", 0., 0., f64::NAN);
        let blocked = Input {
            attrs: [0.; 4],
            ..edge("local", 0., 1., 0.)
        };
        let (got, _) = cells(1, 3, [ring, blocked, edge("feed", -1., 0., 3.)], 8.);
        assert!(got[0].is_nan());
    }
}

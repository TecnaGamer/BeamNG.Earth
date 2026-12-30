//! Reassurance sign sites for connected OSM ways and streamed road parts.
//! No route provider, file access or interpreter is needed here.
use std::collections::HashMap;

pub type Point = [f64; 2]; // longitude, latitude
pub type Edge = (i128, Vec<i128>, usize); // way, directed node IDs, route signature

// Only three distinct arms matter. Do not allocate a set at every sample.
#[derive(Default)]
struct Arms {
    first: Option<i128>,
    second: Option<i128>,
    junction: bool,
}
impl Arms {
    fn add(&mut self, n: i128) {
        if self.junction || *self.first.get_or_insert(n) == n {
            return;
        }
        if *self.second.get_or_insert(n) != n {
            self.junction = true;
        }
    }
}

#[derive(Default)]
struct Graph(HashMap<i128, Arms>);
impl Graph {
    fn add(&mut self, nodes: &[i128], skip_repeats: bool) {
        for pair in nodes.windows(2) {
            let (a, b) = (pair[0], pair[1]);
            if skip_repeats && a == b {
                continue;
            }
            self.0.entry(a).or_default().add(b);
            self.0.entry(b).or_default().add(a);
        }
    }

    fn junctions(&self, nodes: impl Iterator<Item = i128>) -> Vec<usize> {
        nodes
            .enumerate()
            .filter_map(|(i, n)| self.0.get(&n)?.junction.then_some(i))
            .collect()
    }
}

/// Join only unambiguous continuations in both directions. Return edge indices
/// and junction positions in the concatenated path (shared endpoint once).
pub fn chains(arms: &[Vec<i128>], edges: &[Edge]) -> Vec<(Vec<usize>, Vec<usize>)> {
    let mut graph = Graph::default();
    for nodes in arms {
        graph.add(nodes, false);
    }
    let mut incoming = HashMap::<_, Vec<usize>>::new();
    let mut outgoing = HashMap::<_, Vec<usize>>::new();
    for (i, (_, nodes, key)) in edges.iter().enumerate() {
        if let (Some(&start), Some(&end)) = (nodes.first(), nodes.last()) {
            outgoing.entry((start, *key)).or_default().push(i);
            incoming.entry((end, *key)).or_default().push(i);
        }
    }
    let only_other = |list: &[usize], way| {
        let mut iter = list.iter().copied().filter(|&i| edges[i].0 != way);
        let first = iter.next()?;
        iter.next().is_none().then_some(first)
    };
    let mut continued = vec![false; edges.len()];
    let next: Vec<_> = edges
        .iter()
        .map(|(way, nodes, key)| {
            let at = (*nodes.last()?, *key);
            let j = only_other(outgoing.get(&at)?, *way)?;
            only_other(incoming.get(&at)?, edges[j].0)?;
            continued[j] = true;
            Some(j)
        })
        .collect();
    let mut seen = vec![false; edges.len()];
    let mut result = Vec::new();
    // Starts in caller order, then any cycles in that same order.
    for first in (0..edges.len())
        .filter(|&i| !continued[i])
        .chain(0..edges.len())
    {
        if seen[first] {
            continue;
        }
        let mut chain = Vec::new();
        let mut current = Some(first);
        while let Some(i) = current {
            if seen[i] {
                break;
            }
            seen[i] = true;
            chain.push(i);
            current = next[i];
        }
        let junctions = graph.junctions(
            chain
                .iter()
                .enumerate()
                .flat_map(|(k, &i)| edges[i].1.iter().copied().skip(usize::from(k != 0))),
        );
        result.push((chain, junctions));
    }
    result
}

/// All arms establish junctions, including links and unnumbered roads.
/// Only named parts enter the subsequent membership query. Keep its order.
pub fn streamed_parts(parts: &[(Option<String>, Vec<Point>)]) -> Vec<(usize, Vec<usize>)> {
    let mut graph = Graph::default();
    let mut seen = HashMap::new();
    for (i, (id, path)) in parts.iter().enumerate() {
        let nodes: Vec<_> = path
            .iter()
            .map(|p| {
                let [x, y] = p.map(|v| (v * 1e7).round_ties_even() as i64);
                ((x as i128) << 64) | (y as u64 as i128)
            })
            .collect();
        graph.add(&nodes, true);
        if let Some(id) = id {
            seen.entry((id, nodes)).or_insert(i);
        }
    }
    let mut kept: Vec<_> = seen
        .into_iter()
        .map(|((_, nodes), i)| (i, graph.junctions(nodes.into_iter())))
        .collect();
    kept.sort_unstable_by_key(|row| row.0);
    kept
}

// Match the eight accumulators and aligned pairwise splits used by the
// float64 latitude mean. Reversing a path can change the last bit.
fn lat_sum(p: &[Point]) -> f64 {
    if p.len() < 8 {
        return p.iter().fold(-0., |s, v| s + v[1]);
    }
    if p.len() > 128 {
        let mid = (p.len() / 2) & !7;
        return lat_sum(&p[..mid]) + lat_sum(&p[mid..]);
    }
    let mut lanes = std::array::from_fn::<_, 8, _>(|i| p[i][1]);
    let mut blocks = p[8..].chunks_exact(8);
    for block in &mut blocks {
        for (lane, v) in lanes.iter_mut().zip(block) {
            *lane += v[1];
        }
    }
    let [a, b, c, d, e, f, g, h] = lanes;
    let sum = ((a + b) + (c + d)) + ((e + f) + (g + h));
    blocks.remainder().iter().fold(sum, |s, v| s + v[1])
}

// NumPy reduces the whole strided column pairwise, also past the 8192
// elements of its ufunc buffer.
fn mean_latitude(path: &[Point]) -> f64 {
    lat_sum(path) / path.len() as f64
}

#[derive(Debug)]
pub struct Site {
    pub event: f64,
    pub segment: usize,
    pub point: Point,
    pub axis: Point,
    pub approach: Vec<Point>,
}

#[derive(Clone, Copy)]
pub enum Source {
    Indexed { spacing: f64 },
    Streamed,
}

fn norm([x, y]: Point) -> f64 {
    (x * x + y * y).sqrt()
}

/// The path and junction offsets are in travel order. Indexed ways project
/// from their first point before differencing. Streamed lines difference
/// geographic coordinates first. These orders give different rounded arcs.
pub fn sites(path: &[Point], junctions: &[usize], source: Source) -> Vec<Site> {
    if path.len() < 2 {
        return vec![];
    }
    let streamed = matches!(source, Source::Streamed);
    if streamed && junctions.first() != Some(&0) {
        return vec![];
    }
    let mean = mean_latitude(path);
    let scale = [111320. * libm::cos(mean.to_radians()), 111320.];
    let delta = |i: usize| std::array::from_fn(|j| (path[i + 1][j] - path[i][j]) * scale[j]);
    let mut arc = Vec::with_capacity(path.len());
    arc.push(0.);
    let mut length = 0.;
    let mut previous = [0., 0.];
    for i in 0..path.len() - 1 {
        let d = if streamed {
            delta(i)
        } else {
            let xy: Point = std::array::from_fn(|j| (path[i + 1][j] - path[0][j]) * scale[j]);
            let diff = [xy[0] - previous[0], xy[1] - previous[1]];
            previous = xy;
            diff
        };
        length += norm(d);
        arc.push(length);
    }
    if length < 145. {
        return vec![];
    }
    let at = |s: f64| {
        let k = arc
            .partition_point(|&a| a <= s)
            .saturating_sub(1)
            .min(path.len() - 2);
        let t = (s - arc[k]) / (arc[k + 1] - arc[k]).max(1e-9);
        let t = if streamed { t } else { t.clamp(0., 1.) };
        let point: Point = std::array::from_fn(|j| path[k][j] * (1. - t) + path[k + 1][j] * t);
        (point, k)
    };
    let mut events = vec![0.];
    events.extend(junctions.iter().filter_map(|&i| arc.get(i).copied()));
    events.dedup();
    let mut result = Vec::new();
    let mut last = None;
    for &event in &events {
        let s = event + 100.;
        if let Source::Indexed { spacing } = source {
            if s >= length - 45. {
                break;
            }
            if last.is_some_and(|prior| s - prior < spacing) {
                continue;
            }
        } else if event != 0. {
            break;
        }
        // Check the two closest junctions. Subtract first, just as for
        // the original strict 45 m exclusion at either boundary.
        let split = events.partition_point(|&d| d < s);
        if events[split.saturating_sub(1)..(split + 1).min(events.len())]
            .iter()
            .any(|d| (s - d).abs() < 45.)
        {
            continue;
        }
        let (point, segment) = at(s);
        let d = delta(segment);
        let size = norm(d).max(1e-9);
        let axis = d.map(|a| a / size);
        let (start, end) = (s - 60., (s + 60.).min(length));
        let mut approach = vec![at(start).0];
        let lo = arc.partition_point(|&a| a <= start);
        // Streamed lines use a fixed 160 m interior mask. On a shorter
        // road the last vertex is also the clamped interpolation endpoint.
        let limit = if streamed { 160. } else { end };
        let hi = arc.partition_point(|&a| a < limit);
        approach.extend_from_slice(&path[lo..hi]);
        approach.push(at(end).0);
        result.push(Site {
            event,
            segment,
            point,
            axis,
            approach,
        });
        last = Some(s);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mean_latitude_of_a_long_path_is_one_pairwise_sum() {
        // Expected bits: NumPy 2.5.4, path[:, 1].sum() and .mean(). Sums of
        // 8192 points added together give a mean of 0x404400106595ccdf.
        let path: Vec<Point> = (0..9000)
            .map(|i| [0., 40. + ((i * 7919 + 19) % 10007) as f64 * 1e-7])
            .collect();
        let back: Vec<Point> = path.iter().rev().copied().collect();
        for p in [&path, &back] {
            assert_eq!(lat_sum(p).to_bits(), 0x4115f912039ad356);
            assert_eq!(mean_latitude(p).to_bits(), 0x404400106595cce1);
        }
    }
    #[test]
    fn branches_terminate_chains_and_cycles_follow_starts() {
        let edges = vec![
            (10, vec![1, 2], 0),
            (11, vec![2, 1], 0),
            (12, vec![4, 5], 1),
            (13, vec![5, 6], 1),
            (14, vec![6, 7], 1),
            (15, vec![6, 8], 1),
        ];
        let arms: Vec<_> = edges.iter().map(|e| e.1.clone()).collect();
        assert_eq!(
            chains(&arms, &edges),
            vec![
                (vec![2, 3], vec![2]),
                (vec![4], vec![0]),
                (vec![5], vec![0]),
                (vec![0, 1], vec![])
            ]
        );
    }
    #[test]
    fn link_arms_count_without_an_extra_lookup() {
        let road = (Some("road".to_string()), vec![[0., 0.], [1., 0.]]);
        let link = (None, vec![[-1., 0.], [0., -0.00000001], [0., 0.], [0., 1.]]);
        assert_eq!(
            streamed_parts(&[road.clone(), road, link]),
            vec![(0, vec![0])]
        );
    }
    #[test]
    fn different_end_clearance_at_exactly_145_metres() {
        let path = [[0., 0.], [0., 145. / 111320.]];
        assert_eq!(sites(&path, &[0], Source::Streamed).len(), 1);
        assert!(sites(&path, &[0], Source::Indexed { spacing: 2400. }).is_empty());
    }
    #[test]
    fn short_streamed_approach_keeps_both_endpoint_entries() {
        let path = [[0., 0.], [0., 145.01 / 111320.]];
        let streamed = sites(&path, &[0], Source::Streamed);
        assert_eq!(&streamed[0].approach[1..], &[path[1], path[1]]);
        let indexed = sites(&path, &[0], Source::Indexed { spacing: 2400. });
        assert_eq!(&indexed[0].approach[1..], &[path[1]]);
    }
    #[test]
    fn approaching_another_junction_and_crossing_way_seams() {
        let path = [
            [0., 0.],
            [0., 100. / 111320.],
            [0., 100. / 111320.],
            [0., 0.01],
        ];
        assert!(sites(&path, &[0, 1], Source::Streamed).is_empty());
        let a = sites(&path, &[0], Source::Streamed);
        assert_eq!(a[0].segment, 2);
        assert_eq!(a[0].axis, [0., 1.]);
        assert_eq!(a[0].approach.len(), 4);
    }
}

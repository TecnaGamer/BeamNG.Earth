//! Geometry for the car's deck guard. The map worker supplies the tagged
//! bridge pieces. This code has no access to the map, clocks or network.
use std::collections::{BTreeMap, BTreeSet, VecDeque};

pub type Point = [f64; 2];
pub type Line = Vec<Point>;
pub type Piece = (String, Line);

#[derive(Debug, PartialEq)]
pub enum Error {
    EmptyPiece,
    NoSegments,
    Nan,
    Infinity,
}

#[derive(Debug, PartialEq)]
pub struct Chain {
    pub points: Line,
    pub abut: u8,
}

// Integer-valued f64 keys need equality only. Canonicalize signed zero
// without narrowing a quantized coordinate to a machine integer.
type Node = [u64; 2];

fn key(x: f64) -> u64 {
    if x == 0.0 {
        0
    } else {
        x.to_bits()
    }
}

fn node(point: Point, quantum: f64) -> Result<Node, Error> {
    let mut out = [0; 2];
    for i in 0..2 {
        let value = point[i] / quantum;
        if value.is_nan() {
            return Err(Error::Nan);
        }
        if value.is_infinite() {
            return Err(Error::Infinity);
        }
        out[i] = key(value.round_ties_even());
    }
    Ok(out)
}

type End = (usize, bool); // piece index, last end

#[derive(Default)]
enum Junction {
    #[default]
    Empty,
    One(End),
    Pair(End, End),
    Fork,
}

impl Junction {
    fn push(&mut self, end: End) {
        *self = match *self {
            Self::Empty => Self::One(end),
            Self::One(first) => Self::Pair(first, end),
            _ => Self::Fork,
        }
    }

    fn other(&self, current: usize) -> Option<End> {
        if let Self::Pair(a, b) = *self {
            Some(if a.0 == current { b } else { a })
        } else {
            None
        }
    }
}

/// Preserve the first piece's direction. Visit its far end first, then
/// grow backwards. At a join keep the point already in the chain.
pub fn chains(mut pieces: Vec<Line>, quantum: f64) -> Result<Vec<Chain>, Error> {
    let mut ends = BTreeMap::<Node, Junction>::new();
    for (k, line) in pieces.iter().enumerate() {
        let first = line.first().ok_or(Error::EmptyPiece)?;
        let last = line[line.len() - 1];
        ends.entry(node(*first, quantum)?)
            .or_default()
            .push((k, false));
        ends.entry(node(last, quantum)?)
            .or_default()
            .push((k, true));
    }
    // All input lines have points. Taking a line marks it visited, including in cycles.
    let mut out = Vec::new();
    for start in 0..pieces.len() {
        if pieces[start].is_empty() {
            continue;
        }
        let mut points = VecDeque::from(std::mem::take(&mut pieces[start]));
        let mut abut = 0;
        for forward in [true, false] {
            let mut current = start;
            loop {
                let point = if forward {
                    points[points.len() - 1]
                } else {
                    points[0]
                };
                let end = &ends[&node(point, quantum)?];
                if matches!(end, Junction::One(_)) {
                    abut |= if forward { 2 } else { 1 };
                }
                let Some((next, reverse)) = end.other(current) else {
                    break;
                };
                if pieces[next].is_empty() {
                    break;
                }
                let line = std::mem::take(&mut pieces[next]);
                for i in 1..line.len() {
                    let p = line[if reverse { line.len() - 1 - i } else { i }];
                    if forward {
                        points.push_back(p);
                    } else {
                        points.push_front(p);
                    }
                }
                current = next;
            }
        }
        out.push(Chain {
            points: points.into(),
            abut,
        });
    }
    Ok(out)
}

/// Distance to the closest point on a segment, including both ends.
pub fn line_dist(line: &[Point], [x, y]: Point) -> Result<f64, Error> {
    if line.len() < 2 {
        return Err(Error::NoSegments);
    }
    let mut best = f64::INFINITY;
    for pair in line.windows(2) {
        let [ax, ay] = pair[0];
        let dx = pair[1][0] - ax;
        let dy = pair[1][1] - ay;
        let len2 = (dx * dx + dy * dy).max(1e-12);
        let t = (((x - ax) * dx + (y - ay) * dy) / len2).clamp(0., 1.);
        let d = libm::hypot(ax + t * dx - x, ay + t * dy - y);
        if d.is_nan() {
            return Ok(d);
        }
        best = best.min(d);
    }
    Ok(best)
}

/// Match np.round(np.linspace(0, len-1, count)), including the order of
/// division and multiplication. None keeps the original array by identity.
pub fn indices(len: usize, count: usize) -> Option<Vec<usize>> {
    if len <= count {
        return None;
    }
    if count == 0 {
        return Some(Vec::new());
    }
    if count == 1 {
        return Some(vec![0]);
    }
    let step = (len - 1) as f64 / (count - 1) as f64;
    let mut ids: Vec<_> = (0..count - 1)
        .map(|i| (i as f64 * step).round_ties_even() as usize)
        .collect();
    ids.push(len - 1);
    Some(ids)
}

// Duplicate records use NumPy's multiply, round, divide. Published
// coordinates use the exact binary value rounded to one decimal place
// (the same fixed formatting as the host's pyjson::round_py).
fn cents(p: Point) -> Node {
    p.map(|x| key((x * 100.).round_ties_even() / 100.))
}

fn tenth(x: f64) -> f64 {
    if !x.is_finite() || x.fract() == 0.0 {
        return x;
    }
    format!("{x:.1}").parse().unwrap_or(x)
}

pub struct Message {
    pub centre: Point,
    pub spans: Vec<Vec<f64>>,
    pub abut: Vec<u8>,
}

pub fn message(
    mut pieces: Vec<Piece>,
    centre: Point,
    radius: f64,
    quantum: f64,
    max_spans: usize,
    max_points: usize,
) -> Result<Message, Error> {
    if pieces.iter().any(|(_, p)| p.is_empty()) {
        return Err(Error::EmptyPiece);
    }
    // Signed zeros compare equal in the source feature order. Keep a
    // total order for malformed coordinates until node reports the error.
    let cmp = |a: f64, b: f64| {
        if a == b {
            std::cmp::Ordering::Equal
        } else {
            a.total_cmp(&b)
        }
    };
    pieces.sort_by(|(a, p), (b, q)| {
        a.cmp(b)
            .then_with(|| cmp(p[0][0], q[0][0]))
            .then_with(|| cmp(p[0][1], q[0][1]))
    });
    let mut seen = BTreeSet::new();
    let mut unique = Vec::new();
    for (id, points) in pieces {
        let record = (
            id,
            cents(points[0]),
            cents(points[points.len() - 1]),
            points.len(),
        );
        if seen.insert(record) {
            unique.push(points);
        }
    }
    drop(seen);
    let mut near = Vec::new();
    for chain in chains(unique, quantum)? {
        let d = line_dist(&chain.points, centre)?;
        if d <= radius {
            near.push((d, chain));
        }
    }
    // Stable sort keeps chain order for equal distances. NaNs failed the radius test.
    near.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
    let mut spans = Vec::with_capacity(near.len().min(max_spans));
    let mut abut = Vec::with_capacity(spans.capacity());
    for (_, chain) in near.into_iter().take(max_spans) {
        let mut span = Vec::with_capacity(2 * chain.points.len().min(max_points));
        if let Some(ids) = indices(chain.points.len(), max_points) {
            for i in ids {
                span.extend(chain.points[i].map(tenth));
            }
        } else {
            for p in chain.points {
                span.extend(p.map(tenth));
            }
        }
        spans.push(span);
        abut.push(chain.abut);
    }
    Ok(Message {
        centre: centre.map(tenth),
        spans,
        abut,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(a: f64, b: f64) -> Line {
        vec![[a, 0.], [b, 0.]]
    }
    fn build(pieces: Vec<Piece>) -> Message {
        message(pieces, [0., 0.], 1200., 0.05, 400, 64).unwrap()
    }

    #[test]
    fn reversed_joins_keep_the_first_pieces_coordinates() {
        let joined = chains(vec![line(2., 4.), line(2.01, 0.), line(6., 4.01)], 0.05).unwrap();
        assert_eq!(
            joined,
            vec![Chain {
                points: vec![[0., 0.], [2., 0.], [4., 0.], [6., 0.]],
                abut: 3
            }]
        );
    }

    #[test]
    fn branches_and_closed_loops_are_not_abutments() {
        let fork = chains(
            vec![line(0., 2.), line(2., 4.), vec![[2., 0.], [2., 3.]]],
            0.05,
        )
        .unwrap();
        assert_eq!(fork.iter().map(|c| c.abut).collect::<Vec<_>>(), [1, 2, 2]);
        let ring = chains(vec![line(1., 2.), line(2., 3.), line(3., 1.)], 0.05).unwrap();
        assert_eq!(ring.len(), 1);
        assert_eq!(ring[0].abut, 0);
        assert_eq!(ring[0].points.len(), 4);
    }

    #[test]
    fn duplicate_endpoints_use_cents_before_joining() {
        let a = vec![[0., 0.], [1., 1.], [2., 0.]];
        let b = vec![[0.005, 0.], [1., 4.], [2., 0.]];
        let msg = build(vec![("same".into(), b), ("same".into(), a)]);
        assert_eq!(msg.spans, vec![vec![0., 0., 1., 1., 2., 0.]]);
        assert_eq!(msg.abut, vec![3]);
    }

    #[test]
    fn ties_use_feature_order_even_at_the_cutoff() {
        let a = ("a".into(), line(-4., -2.));
        let b = ("b".into(), line(2., 4.));
        let m = message(vec![b, a], [0., 0.], 2., 0.05, 1, 64).unwrap();
        assert_eq!(m.spans, vec![vec![-4., 0., -2., 0.]]);
    }

    #[test]
    fn round_the_actual_binary_value_once() {
        assert_eq!(tenth(0.15), 0.1);
        assert_eq!(tenth(0.25), 0.2);
        assert_eq!(tenth(-0.001).to_bits(), (-0.0f64).to_bits());
        assert_eq!(tenth(-0.).to_bits(), (-0.0f64).to_bits());
        assert_eq!(indices(6, 3), Some(vec![0, 2, 5]));
        assert_eq!(indices(8, 3), Some(vec![0, 4, 7]));
        assert_eq!(indices(64, 64), None);
    }

    #[test]
    fn check_the_line_before_thinning() {
        let pts = vec![[0., 5000.], [0., 0.], [5000., 5000.]];
        let m = message(vec![("x".into(), pts)], [0., 0.], 1., 0.05, 1, 2).unwrap();
        assert_eq!(m.spans, vec![vec![0., 5000., 5000., 5000.]]);
        assert_eq!(line_dist(&line(0., 0.), [3., 4.]), Ok(5.));
    }

    #[test]
    fn reject_missing_or_nonfinite_endpoints() {
        assert_eq!(chains(vec![vec![]], 0.05), Err(Error::EmptyPiece));
        assert_eq!(chains(vec![line(f64::NAN, 0.)], 0.05), Err(Error::Nan));
        assert_eq!(
            chains(vec![line(0., f64::INFINITY)], 0.05),
            Err(Error::Infinity)
        );
        assert_eq!(line_dist(&[[0., 0.]], [0., 0.]), Err(Error::NoSegments));
    }
}

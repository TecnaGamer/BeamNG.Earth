//! Which waterways to draw, how to cut their chains at tile edges and
//! the exact node text used for stable piece identifiers.
use std::io::Write;

pub type Point = [f64; 2];
pub type Node = [f64; 5];
type Hypot = fn(f64, f64) -> f64;

pub struct Rules {
    pub subtypes: Vec<String>,
    pub skip: Vec<String>,
}

impl Rules {
    pub fn kind(&self, sub: &str, class: &str) -> Option<&'static str> {
        if self.skip.iter().any(|v| v == class) || !self.subtypes.iter().any(|v| v == sub) {
            return None;
        }
        match sub {
            "canal" if class != "canal" => None,
            "canal" => Some("canal"),
            "river" => Some("river"),
            _ => Some("stream"),
        }
    }
}

pub fn underground(tunnel: &str, location: &str) -> bool {
    !matches!(tunnel.trim().to_lowercase().as_str(), "no" | "")
        || location.trim().to_lowercase() == "underground"
}

pub struct View {
    pub x: f64,
    pub y: f64,
    pub radius: f64,
    pub piece: f64,
}

#[derive(Debug, PartialEq)]
pub struct Span {
    pub x: i64,
    pub y: i64,
    pub start: usize,
    pub end: usize,
}

impl View {
    pub fn nearby(&self, points: &[Point], hypot: Hypot) -> bool {
        points
            .iter()
            .any(|p| !(hypot(p[0] - self.x, p[1] - self.y) > self.radius + self.piece))
    }

    pub fn spans(&self, points: &[Point], wet: &[bool], into: &[bool], hypot: Hypot) -> Vec<Span> {
        // An otherwise submerged node is included if and only if the
        // chain reaches it from dry land. Never extend twice.
        let n = points.len();
        let near: Vec<_> = points
            .iter()
            .map(|p| hypot(p[0] - self.x, p[1] - self.y) <= self.radius + self.piece / 2.)
            .collect();
        let dry = |i: usize| near[i] && !wet[i] && !into[i];
        let keep =
            |i: usize| near[i] && (dry(i) || (i > 0 && dry(i - 1)) || (i + 1 < n && dry(i + 1)));
        let cell = |i: usize| points[i].map(|x| (x / self.piece).floor() as i64);
        let mut i = 0;
        let mut out = Vec::new();
        while i < n {
            if !keep(i) {
                i += 1;
                continue;
            }
            let start = i;
            let [x, y] = cell(i);
            i += 1;
            while i < n && keep(i) && cell(i) == [x, y] {
                i += 1;
            }
            // Include the next piece's first node, never its first edge.
            let end = if i < n && keep(i) { i } else { i - 1 };
            if end > start {
                out.push(Span { x, y, start, end });
            }
        }
        out
    }
}

pub fn message(mut node: Node, round: fn(f64, usize) -> f64) -> Node {
    for (i, v) in node.iter_mut().enumerate() {
        *v = round(*v, if i < 3 { 2 } else { 1 });
    }
    node
}

/// Python's repr of a list of float tuples, rounded to tenths. Terrain
/// values in fixed notation always have exactly one fractional digit;
/// use the shared float formatter outside this range.
pub fn node_text(
    nodes: &[Node],
    round: fn(f64, usize) -> f64,
    repr: fn(&mut Vec<u8>, f64),
) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(nodes.len() * 38);
    bytes.push(b'[');
    for (i, node) in nodes.iter().enumerate() {
        if i > 0 {
            bytes.extend_from_slice(b", ");
        }
        bytes.push(b'(');
        for (j, &v) in node.iter().enumerate() {
            if j > 0 {
                bytes.extend_from_slice(b", ");
            }
            if v.abs() < 1e14 {
                let _ = write!(bytes, "{v:.1}");
            } else if v.is_nan() {
                bytes.extend_from_slice(b"nan");
            } else if v.is_infinite() {
                bytes.extend_from_slice(if v < 0. { b"-inf" } else { b"inf" });
            } else {
                repr(&mut bytes, round(v, 1));
            }
        }
        bytes.push(b')');
    }
    bytes.push(b']');
    bytes
}

#[cfg(test)]
mod tests {
    use super::*;
    fn norm(x: f64, y: f64) -> f64 {
        (x * x + y * y).sqrt()
    }

    #[test]
    fn class_and_location() {
        let rules = Rules {
            subtypes: vec!["stream".into(), "canal".into()],
            skip: vec!["drain".into()],
        };
        assert_eq!(rules.kind("stream", "drain"), None);
        assert_eq!(rules.kind("canal", ""), None);
        assert_eq!(rules.kind("canal", "canal"), Some("canal"));
        assert!(underground("no", " Underground "));
        assert!(!underground(" No ", "bridge"));
    }

    #[test]
    fn one_node_past_the_shore_and_one_at_boundary() {
        let v = View {
            x: 0.,
            y: 0.,
            radius: 1000.,
            piece: 10.,
        };
        let points: Vec<_> = (-4..4).map(|i| [i as f64, 0.]).collect();
        let wet = [true, true, true, false, false, true, true, true];
        let spans = v.spans(&points, &wet, &[false; 8], norm);
        assert_eq!(
            spans,
            [
                Span {
                    x: -1,
                    y: 0,
                    start: 2,
                    end: 4
                },
                Span {
                    x: 0,
                    y: 0,
                    start: 4,
                    end: 5
                }
            ]
        );
    }

    #[test]
    fn fixed_repr_preserves_rounded_negative_zero() {
        let text = node_text(
            &[[0.25, 0.35, -0.01, f64::NAN, f64::NEG_INFINITY]],
            |_, _| panic!(),
            |_, _| panic!(),
        );
        assert_eq!(text, b"[(0.2, 0.3, -0.0, nan, -inf)]");
    }
}

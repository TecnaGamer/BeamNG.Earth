//! Map-only bridge and tunnel classification, with an optional second set
//! of refined ranges for callers that already resolved grade separations.
#[path = "cut.rs"]
mod cut;
#[path = "../../../../earthfast/src/levels/ranges.rs"]
pub(super) mod ranges;
pub(super) use {cut::endpoint, ranges::np_sum};

use ranges::{BRIDGE, TUNNEL};
use std::{
    borrow::Cow,
    collections::{HashMap, HashSet},
};

pub type Point = [f64; 2];
pub type Interval = (f64, f64);
pub type Ring<'a> = &'a [Point];
pub(super) const MIN_PART: f64 = 1e-3;
const PASSAGE_M: f64 = 40.;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Kind {
    Ground,
    Bridge,
    Tunnel,
}

/// Fractions along each ring. Only bridges and tunnels are returned by tags.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Span {
    pub start: f64,
    pub end: f64,
    pub kind: Kind,
}

#[derive(Default, Clone, Copy)]
pub struct Tags<'a> {
    /// (start, end, value). Pass the original decimal level text as it
    /// appears in the source, including the precision of float32 values.
    pub flags: &'a [(f64, f64, &'a str)],
    pub levels: &'a [(f64, f64, &'a str)],
    pub ways: &'a [Interval],
}

impl Tags<'_> {
    pub fn classify(&self, rings: &[Ring<'_>]) -> Vec<Span> {
        let flags: Vec<_> = self
            .flags
            .iter()
            .filter_map(|&(a, b, t)| {
                let k = if t.contains("is_tunnel") {
                    TUNNEL
                } else if t.contains("is_bridge") {
                    BRIDGE
                } else {
                    return None;
                };
                (b > a).then_some((a, b, k))
            })
            .collect();
        let mut levels: Vec<_> = self
            .levels
            .iter()
            .filter_map(|&(a, b, t)| {
                let n = t.trim().parse::<f64>().ok()?;
                let k = if n > 0. {
                    BRIDGE
                } else if n < 0. {
                    TUNNEL
                } else {
                    return None;
                };
                (b > a).then_some((a, b, k))
            })
            .collect();
        if flags.is_empty() && levels.is_empty() {
            return Vec::new();
        }
        let valid;
        let ways = if self.ways.iter().all(|&(a, b)| b > a) {
            self.ways
        } else {
            valid = self
                .ways
                .iter()
                .copied()
                .filter(|&(a, b)| b > a)
                .collect::<Vec<_>>();
            &valid
        };
        ranges::merge(
            flags,
            &mut levels,
            ways,
            || {
                rings
                    .iter()
                    .map(|r| ranges::ring_length(r.len(), |i| r[i]))
                    .sum()
            },
            PASSAGE_M,
        )
        .into_iter()
        .map(|(start, end, k)| Span {
            start,
            end,
            kind: if k == BRIDGE {
                Kind::Bridge
            } else {
                Kind::Tunnel
            },
        })
        .collect()
    }

    pub fn bridges(&self, spans: &[Span]) -> Vec<(f64, f64, f64)> {
        let bridges: Vec<_> = intervals(spans, Kind::Bridge).collect();
        if bridges.is_empty() {
            return Vec::new();
        }
        let rules: Vec<_> = self
            .levels
            .iter()
            .filter_map(|&(a, b, t)| ranges::level_rule(a, b, t))
            .collect();
        ranges::level_spans(&bridges, &rules, MIN_PART)
    }
}

fn intervals(spans: &[Span], kind: Kind) -> impl Iterator<Item = Interval> + '_ {
    spans
        .iter()
        .filter(move |s| s.kind == kind)
        .map(|s| (s.start, s.end))
}

/// The ranges a bridge or tunnel is built for (roads._built_ranges). The road
/// goes on over the others, up to MIN_PART long, on the ground.
fn built(spans: &[Span]) -> Vec<Span> {
    spans
        .iter()
        .copied()
        .filter(|s| s.end - s.start > MIN_PART)
        .collect()
}

/// Complement of the ordered off-ground ranges; very short gaps are omitted.
/// Every given range is cut out, however short: the part keys need this of the
/// raw ranges. Callers that draw the road pass its built ranges.
pub fn ground(spans: &[Span]) -> Vec<Interval> {
    let mut at = 0_f64;
    let mut out = Vec::new();
    for s in spans {
        if s.start - at > MIN_PART {
            out.push((at, s.start));
        }
        at = at.max(s.end);
    }
    if 1. - at > MIN_PART {
        out.push((at, 1.));
    }
    out
}

/// Stream each part to the projector so the temporary points of an entire
/// cell never accumulate. Ordinary roads need no length or cut buffers.
pub(super) fn for_ground(rings: &[Ring<'_>], spans: &[Span], mut visit: impl FnMut(Ring<'_>)) {
    if spans.is_empty() {
        for &ring in rings {
            if ring.len() >= 2 {
                visit(ring);
            }
        }
        return;
    }
    let pieces = ground(&built(spans));
    for &ring in rings {
        for (_, part) in cut::split_indexed(ring, &pieces) {
            visit(&part);
        }
    }
}

#[derive(Debug)]
pub struct Part<'a> {
    pub key: i64,
    pub points: Cow<'a, [Point]>,
}

fn keys(pieces: &[Interval], raw: &[Interval]) -> Vec<i128> {
    let mut seen = HashMap::new();
    pieces
        .iter()
        .map(|&(a, b)| {
            let mut best = 0.;
            let mut base = 2_000_000 + i128::from((a * 1e6).round_ties_even() as i64);
            for &(lo, hi) in raw {
                let overlap = b.min(hi) - a.max(lo);
                if overlap > best {
                    best = overlap;
                    base = i128::from((lo * 1e6).round_ties_even() as i64);
                }
            }
            let count = seen.entry(base).or_insert(0_i128);
            let key = base * 16 + (*count).min(15);
            *count += 1;
            key
        })
        .collect()
}

/// Keys follow the maximum overlap with the original map range, even
/// when inferred grades move a deck's endpoints. Use the same spans for
/// both arguments when only the tags are available. Ranges too short to
/// build are left out of the pieces only, never out of the raw ranges.
pub fn parts<'a>(
    rings: &[Ring<'a>],
    tags: Tags<'_>,
    spans: &[Span],
    raw: &[Span],
    kind: Kind,
) -> Vec<Part<'a>> {
    let pieces = match kind {
        Kind::Ground => ground(&built(spans)),
        Kind::Bridge => tags
            .bridges(spans)
            .into_iter()
            .map(|(a, b, _)| (a, b))
            .collect(),
        Kind::Tunnel => intervals(spans, kind)
            .filter(|&(a, b)| b - a > MIN_PART)
            .collect(),
    };
    if pieces.is_empty() {
        return Vec::new();
    }
    let original = if kind == Kind::Ground {
        ground(raw)
    } else {
        intervals(raw, kind).collect()
    };
    let keys = keys(&pieces, &original);
    let mut use_ordinals = false;
    let mut parts = Vec::new();
    for (r, &ring) in rings.iter().filter(|p| p.len() >= 2).enumerate() {
        for (i, points) in cut::split_indexed(ring, &pieces) {
            parts.push(Part {
                key: i64::try_from(r as i128 * 100_000_000 + keys[i]).unwrap_or_else(|_| {
                    use_ordinals = true;
                    0
                }),
                points,
            });
        }
    }
    if parts.len() > 1 {
        let mut unique = HashSet::with_capacity(parts.len());
        use_ordinals |= parts.iter().any(|p| !unique.insert(p.key));
    }
    if use_ordinals {
        for (i, p) in parts.iter_mut().enumerate() {
            p.key = i as i64;
        }
    }
    parts
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn local_bridge_levels_keep_map_text_and_minimum_gap() {
        let tags = Tags {
            flags: &[(0., 1., "is_bridge")],
            levels: &[(0., 0.5, "1.1"), (0.5, 1., "3.333333")],
            ways: &[],
        };
        let spans = tags.classify(&[]);
        assert_eq!(tags.bridges(&spans), [(0., 0.5, 1.1), (0.5, 1., 3.333333)]);
        let segments = [Span {
            start: MIN_PART,
            end: 0.9,
            kind: Kind::Bridge,
        }];
        assert_eq!(ground(&segments), [(0.9, 1.)]);
    }

    #[test]
    fn a_bridge_too_short_to_build_leaves_no_hole_and_keeps_the_raw_key() {
        let ring: Ring<'_> = &[[0., 0.], [0.05, 0.], [0.1, 0.]];
        let rings = &[ring];
        let bridge = |start, end| Span {
            start,
            end,
            kind: Kind::Bridge,
        };
        let short = [bridge(0.3, 0.3005)];
        // The raw ranges stay cut there: the key is the longer raw piece's.
        assert_eq!(ground(&short), [(0., 0.3), (0.3005, 1.)]);
        let out = parts(rings, Tags::default(), &short, &short, Kind::Ground);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].key, 300_500 * 16);
        assert_eq!(&out[0].points[..], ring);
        assert!(parts(rings, Tags::default(), &short, &short, Kind::Bridge).is_empty());

        let mut drawn = Vec::new();
        for_ground(rings, &short, |part| drawn.push(part.to_vec()));
        assert_eq!(drawn, [ring.to_vec()]);
        // One long enough to build is still cut out.
        let mut count = 0;
        for_ground(rings, &[short[0], bridge(0.7, 0.8)], |_| count += 1);
        assert_eq!(count, 2);
    }

    #[test]
    fn key_uses_raw_overlap_before_disambiguating_splits() {
        assert_eq!(
            keys(&[(0.2, 0.4), (0.5, 0.6), (0.9, 1.)], &[(0.1, 0.8)]),
            [1_600_000, 1_600_001, 46_400_000]
        );
        let rings: &[Ring<'_>] = &[&[], &[[0., 0.], [1., 0.]]];
        let raw = [Span {
            start: 0.,
            end: 1.,
            kind: Kind::Tunnel,
        }];
        let sections: Vec<_> = (0..17)
            .map(|i| Span {
                start: i as f64 / 20.,
                end: (i as f64 + 0.5) / 20.,
                kind: Kind::Tunnel,
            })
            .collect();
        let out = parts(rings, Tags::default(), &sections, &raw, Kind::Tunnel);
        assert_eq!(out.len(), 17);
        assert!(out.iter().enumerate().all(|(i, p)| p.key == i as i64));
    }
}

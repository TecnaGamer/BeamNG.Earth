//! Typed layer inputs to the provisional road spec resolver. Caller provides
//! style names in STYLE order and original flags in source order per feature.
use super::levels::{Span, Tags, MIN_PART};
use std::collections::HashMap;

#[derive(Default)]
pub struct Columns<'a> {
    /// Preserve spelling. For a present column, pass null as "None" except
    /// for names, where either "None" or the empty string means unnamed.
    pub class: Option<&'a [&'a str]>,
    pub subtype: Option<&'a [&'a str]>,
    pub highway: Option<&'a [&'a str]>,
    pub junction: Option<&'a [&'a str]>,
    pub smoothness: Option<&'a [&'a str]>,
    pub name: Option<&'a [&'a str]>,
    pub sidewalk: Option<&'a [&'a str]>,
    pub connector_features: &'a [i64],
}

#[derive(Clone, Copy, Debug)]
pub struct Row {
    pub class: i32,
    pub unbuilt: bool,
    /// Width repair considers all road subtypes, including unbuilt ones.
    pub road: bool,
    /// Ring radii and the aerial surface pass precede cycleway filtering.
    pub eligible_pre: bool,
    pub eligible: bool,
    pub ring: bool,
    pub good: bool,
    pub sides: i8,
}

pub struct Layer {
    pub rows: Vec<Row>,
    /// First appearance codes. -1 indicates unnamed within a present column.
    pub names: Option<Vec<i64>>,
    pub connectors: Option<Vec<i64>>,
}

pub(super) fn strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

pub(super) fn sidewalk(text: &str) -> i8 {
    let s = strip(text);
    if s.eq_ignore_ascii_case("both") {
        0
    } else if s.eq_ignore_ascii_case("left") {
        1
    } else if s.eq_ignore_ascii_case("right") {
        2
    } else if ["no", "none", "separate"]
        .iter()
        .any(|t| s.eq_ignore_ascii_case(t))
    {
        3
    } else {
        -1
    }
}

fn construction(tags: &Tags<'_>) -> bool {
    let mut share = 0.;
    for &(a, b, value) in tags.flags {
        if value.contains("is_under_construction") {
            // An unspecified range covers the entire feature. Overlapping
            // rows contribute independently in original order.
            if b <= a || b.is_nan() || a.is_nan() {
                return true;
            }
            share += b - a;
            if share >= 0.5 {
                return true;
            }
        }
    }
    false
}

impl Columns<'_> {
    pub fn resolve(&self, styles: &[&str], tags: &[Tags<'_>]) -> Result<Layer, &'static str> {
        let n = tags.len();
        for column in [
            self.class,
            self.subtype,
            self.highway,
            self.junction,
            self.smoothness,
            self.name,
            self.sidewalk,
        ]
        .into_iter()
        .flatten()
        {
            if column.len() != n {
                return Err("road attributes must match layer length");
            }
        }
        let mut connectors = None;
        if !self.connector_features.is_empty() {
            let mut counts = vec![0i64; n];
            for &index in self.connector_features {
                let i = usize::try_from(index).map_err(|_| "negative connector row")?;
                if let Some(count) = counts.get_mut(i) {
                    *count += 1;
                }
            }
            connectors = Some(counts);
        }
        // Borrow trimmed keys for this pass. Neither map iteration order nor
        // the lifetime of the map influences the emitted first-seen codes.
        let names = self.name.map(|names| {
            let mut seen = HashMap::new();
            names
                .iter()
                .map(|value| {
                    let name = strip(value);
                    if name.is_empty() || name == "None" {
                        return -1;
                    }
                    let next = seen.len() as i64;
                    *seen.entry(name).or_insert(next)
                })
                .collect()
        });
        let rows = tags
            .iter()
            .enumerate()
            .map(|(i, t)| {
                let class_name = self.class.map_or("unknown", |c| c[i]);
                let class = styles
                    .iter()
                    .position(|&s| s == class_name)
                    .map_or(-1, |k| k as i32);
                let unbuilt = self
                    .highway
                    .is_some_and(|h| matches!(h[i], "construction" | "proposed"))
                    || construction(t);
                let road = self.subtype.is_none_or(|s| s[i] == "road");
                let eligible_pre = class >= 0 && !unbuilt && road;
                let sides = self.sidewalk.map_or(-1, |c| sidewalk(c[i]));
                let eligible = eligible_pre && (class_name != "cycleway" || matches!(sides, 0..=2));
                let ring = self
                    .junction
                    .is_some_and(|j| matches!(j[i], "roundabout" | "circular"));
                let good = self.smoothness.is_some_and(|s| {
                    let value = strip(s[i]);
                    ["excellent", "good", "intermediate"]
                        .iter()
                        .any(|t| value.eq_ignore_ascii_case(t))
                });
                Row {
                    class,
                    road,
                    unbuilt,
                    eligible_pre,
                    eligible,
                    ring,
                    good,
                    sides,
                }
            })
            .collect();
        Ok(Layer {
            rows,
            names,
            connectors,
        })
    }
}

impl Row {
    /// Use the spec resolver's raw off-ground ranges, before clipping or
    /// merging. The caller may have inferred more than the quick map tags.
    pub fn needs_spec(self, raw: &[Span]) -> bool {
        if !self.eligible {
            return false;
        }
        let mut share = 0.;
        for span in raw {
            share += span.end - span.start;
        }
        share <= 1. - MIN_PART || share.is_nan()
    }
}

#[cfg(test)]
mod tests {
    use super::super::levels::Kind;
    use super::*;

    #[test]
    fn ordered_flags_and_names_preserve_layer_semantics() {
        let tags = [
            Tags {
                flags: &[
                    (0., 0.25, "is_under_construction"),
                    (0., 0.25, "is_under_construction"),
                ],
                ..Default::default()
            },
            Tags::default(),
            Tags::default(),
            Tags {
                flags: &[(0.5, 0.5, "is_under_construction")],
                ..Default::default()
            },
        ];
        let layer = Columns {
            class: Some(&["primary", "cycleway", "cycleway", "primary"]),
            sidewalk: Some(&["", "None", " RIGHT ", "separate"]),
            smoothness: Some(&["", "", "\u{1c}Excellent ", ""]),
            name: Some(&[" Main\u{1f}", "None", "Side", "Main"]),
            connector_features: &[0, 2, 2, 10],
            ..Default::default()
        }
        .resolve(&["primary", "cycleway"], &tags)
        .unwrap();
        assert_eq!(layer.names.unwrap(), [0, -1, 1, 0]);
        assert_eq!(layer.connectors.unwrap(), [1, 0, 2, 0]);
        assert!(layer.rows[0].unbuilt && layer.rows[3].unbuilt);
        assert!(layer.rows[1].eligible_pre && !layer.rows[1].eligible);
        assert!(layer.rows[2].eligible && layer.rows[2].good);
    }

    #[test]
    fn raw_spec_limit_is_strict_and_overlaps_count_twice() {
        let layer = Columns::default()
            .resolve(&["unknown"], &[Tags::default()])
            .unwrap();
        assert!(layer.names.is_none() && layer.connectors.is_none());
        let span = |end| Span {
            start: 0.,
            end,
            kind: Kind::Bridge,
        };
        assert!(layer.rows[0].needs_spec(&[span(0.999)]));
        assert!(!layer.rows[0].needs_spec(&[span(0.5), span(0.5)]));
        assert!(Columns {
            class: Some(&[]),
            ..Default::default()
        }
        .resolve(&[], &[Tags::default()])
        .is_err());
        assert!(Columns {
            connector_features: &[-1],
            ..Default::default()
        }
        .resolve(&[], &[])
        .is_err());
    }
}

//! Mapped road materials, aerial overrides, and Swedish OSM precedence.
//! Inputs use the merged OSM surface column and the caller's country mask.
use super::widths::{select, Rule};
use std::{borrow::Cow, convert::Infallible};

// The Python server's own rules. The sets of words are this file's.
#[rustfmt::skip]
#[path = "../../../../earthfast/src/roadnet/words.rs"]
pub(super) mod words;
mod merged;
pub use merged::correct_merged;
pub use words::Kind;
use words::{missing, photo_surface, strip, Host, List, Table, Tokens};

pub(super) fn compensated_sum(values: impl Iterator<Item = f64>) -> f64 {
    let (mut sum, mut correction) = (0_f64, 0_f64);
    for x in values {
        let t = sum + x;
        correction += if sum.abs() >= x.abs() {
            (sum - t) + x
        } else {
            (x - t) + sum
        };
        sum = t;
    }
    if correction.is_finite() {
        sum + correction
    } else {
        sum
    }
}

pub const REGIONAL_CLASSES: [&str; 4] = ["unclassified", "service", "residential", "unknown"];

/// Python's `str.lower` and `sum` in Rust, and the sets of roads.py.
struct Native;

impl Host for Native {
    type Error = Infallible;
    fn lower<'a>(&self, s: &'a str) -> Result<Cow<'a, str>, Infallible> {
        Ok(if !s.is_ascii() {
            s.to_lowercase().into()
        } else if s.bytes().any(|b| b.is_ascii_uppercase()) {
            s.to_ascii_lowercase().into()
        } else {
            s.into()
        })
    }
    fn sum(&self, terms: &[f64]) -> Result<f64, Infallible> {
        Ok(compensated_sum(terms.iter().copied()))
    }
}

impl Table for Native {
    fn list(&self, token: &str) -> Option<List> {
        Some(match token {
            "paved" | "asphalt" | "concrete" | "metal" | "wood" | "tar" | "bitumen" => List::Paved,
            "paving_stones"
            | "sett"
            | "cobblestone"
            | "unhewn_cobblestone"
            | "bricks"
            | "interlocking"
            | "paver"
            | "paver_blocks"
            | "interlocking_pavers"
            | "interlocking_stones"
            | "pavers"
            | "block_pavers"
            | "paving_stone"
            | "stone"
            | "stones"
            | "flagstone"
            | "flagstones"
            | "tiles" => List::Cobble,
            "gravel" | "fine_gravel" | "compacted" | "pebblestone" | "wbm" | "laterite" => {
                List::Gravel
            }
            "unpaved" | "ground" | "dirt" | "earth" | "mud" | "grass" | "grass_paver" | "sand"
            | "soil" | "rock" | "rocky" | "bedrock" | "clay" | "shells" | "woodchips" => {
                List::Unpaved
            }
            _ => return None,
        })
    }
    fn paved(&self, class: Option<&str>) -> bool {
        class != Some("track")
    }
}

/// For what cannot fail here, but can in Python.
fn sure<T>(result: Result<T, Infallible>) -> T {
    result.unwrap_or_else(|never| match never {})
}

fn token(s: &str) -> Cow<'_, str> {
    sure(words::token(&Native, s))
}

pub fn is_unpaved(class: &str, value: &str) -> bool {
    let token = token(value);
    Native.kind_of(Some(class), Some(&token)).unpaved()
}

#[derive(Clone, Copy, Debug)]
pub enum Photo {
    Paved,
    Unpaved,
}

#[derive(Clone, Copy, Debug)]
pub struct Road<'a> {
    pub class: &'a str,
    pub osm: Option<&'a str>,
    pub mapped_lanes: bool,
    pub good: bool,
    pub sweden: bool,
    pub photo: Option<Photo>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Material {
    pub kind: Kind,
    pub token: i32,
}

#[derive(Debug)]
pub struct Row<'a> {
    /// Before aerial overrides. Regional statistics use this value.
    pub mapped: Option<&'a str>,
    pub surface: Material,
    pub regional: bool,
    pub swedish: Option<Material>,
    pub aisle: bool,
}

#[derive(Debug)]
pub struct Layer<'a> {
    pub rows: Vec<Row<'a>>,
    /// First appearance order. Swedish tags extend the initial prefix.
    pub tokens: Vec<Cow<'a, str>>,
    pub mapped_token_count: usize,
}

fn material<'a>(tokens: &mut Tokens<'a>, class: &str, value: Option<&'a str>) -> Material {
    let token = value.map(token);
    Material {
        kind: Native.kind_of(Some(class), token.as_deref()),
        token: token.map_or(-1, |t| tokens.index(t)),
    }
}

/// Reuse one linear rule selector for surface and subclass. No sorting or
/// allocation per road for already normalized ASCII values.
pub fn resolve<'a>(
    roads: &[Road<'a>],
    surface: &[Rule<&'a str>],
    subclass: &[Rule<&str>],
    regional_on: bool,
) -> Result<Layer<'a>, &'static str> {
    let n = roads.len();
    let mut sweden = false;
    let mut rows: Vec<_> = roads
        .iter()
        .map(|road| {
            sweden |= road.sweden;
            let mapped = road.osm.map(strip).filter(|s| !missing(s));
            Row {
                mapped,
                surface: Material {
                    kind: Kind::Paved,
                    token: -1,
                },
                regional: false,
                swedish: None,
                aisle: false,
            }
        })
        .collect();
    let mut scratch = vec![];
    if !surface.is_empty() {
        scratch.resize(n, 0);
        select(&mut scratch, surface, &[], |i, value| {
            rows[i].mapped.get_or_insert(value);
        })?;
    }
    let mut tokens = Tokens::default();
    for (row, r) in rows.iter_mut().zip(roads) {
        let mut value = row.mapped;
        if value.is_none() {
            match r.photo {
                Some(photo) => value = photo_surface(matches!(photo, Photo::Unpaved), r.class),
                None => {
                    row.regional = regional_on
                        && !r.mapped_lanes
                        && !r.good
                        && REGIONAL_CLASSES.contains(&r.class)
                }
            }
        }
        row.surface = material(&mut tokens, r.class, value);
    }
    let mapped_token_count = tokens.list.len();
    if sweden {
        if !subclass.is_empty() {
            scratch.resize(n, 0);
            select(&mut scratch, subclass, &[], |i, value| {
                rows[i].aisle = roads[i].sweden && value == "parking_aisle"
            })?;
        }
        for (row, r) in rows.iter_mut().zip(roads) {
            if r.sweden && r.osm.is_some_and(words::tagged) {
                row.swedish = Some(material(&mut tokens, r.class, r.osm));
            }
        }
    }
    Ok(Layer {
        rows,
        tokens: tokens.list,
        mapped_token_count,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn road(class: &str) -> Road<'_> {
        Road {
            class,
            osm: None,
            photo: None,
            sweden: false,
            mapped_lanes: false,
            good: false,
        }
    }

    #[test]
    fn case_conversion_precedes_delimiters() {
        assert_eq!(token("ΑΣ:Α"), "ασ");
    }
    #[test]
    fn mapped_outranks_photo_and_class_controls_unknowns() {
        let gravel = Road {
            photo: Some(Photo::Unpaved),
            ..road("service")
        };
        let roads = [
            Road {
                osm: Some("  SETT:large;dirt"),
                ..gravel
            },
            gravel,
            Road {
                photo: Some(Photo::Unpaved),
                ..road("track")
            },
            Road {
                photo: Some(Photo::Paved),
                ..road("track")
            },
            road("residential"),
        ];
        let l = resolve(&roads, &[], &[], true).unwrap();
        assert_eq!(l.tokens, ["sett", "gravel", "asphalt"]);
        assert_eq!(l.rows[0].surface.kind, Kind::Cobble);
        assert_eq!(l.rows[1].mapped, None);
        assert_eq!(l.rows[2].surface.kind, Kind::Dirt);
        assert!(l.rows[4].regional);
        assert!(!l.rows[1].regional);
    }

    #[test]
    fn swedish_tag_can_add_a_token_after_all_normal_roads() {
        let roads = [
            Road {
                sweden: true,
                osm: Some(" NaN "),
                ..road("track")
            },
            Road {
                osm: Some("paver"),
                ..road("service")
            },
        ];
        let rule = |value| Rule {
            feature: 0,
            start: 0.,
            end: 1.,
            value,
        };
        let l = resolve(&roads, &[rule("concrete")], &[rule("parking_aisle")], true).unwrap();
        assert_eq!(l.tokens, ["concrete", "paver", "nan"]);
        assert_eq!(l.mapped_token_count, 2);
        assert!(l.rows[0].aisle);
        assert_eq!(l.rows[0].swedish.unwrap().kind, Kind::Dirt);
        assert_eq!(l.rows[0].swedish.unwrap().token, 2);
    }

    #[test]
    fn invalid_rule_index_is_rejected() {
        let r = Rule {
            feature: 1,
            start: 0.,
            end: 1.,
            value: "tar",
        };
        assert!(resolve(&[road("unknown")], &[r], &[], true).is_err());
    }
}

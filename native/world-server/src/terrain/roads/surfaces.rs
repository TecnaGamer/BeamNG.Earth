//! Mapped road materials, aerial overrides, and Swedish OSM precedence.
//! Inputs use the merged OSM surface column and the caller's country mask.
use super::{
    attributes::strip,
    widths::{select, Rule},
};
use std::{borrow::Cow, collections::HashMap};

mod merged;
pub use merged::correct_merged;

fn present(s: &str) -> bool {
    !s.is_empty() && !s.eq_ignore_ascii_case("none") && !s.eq_ignore_ascii_case("nan")
}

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

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i8)]
pub enum Kind {
    Paved,
    Cobble,
    Gravel,
    Dirt,
}

fn token(s: &str) -> Cow<'_, str> {
    let base = strip(s.split([';', ':']).next().unwrap_or_default());
    if base.is_ascii() {
        if !base.bytes().any(|b| b.is_ascii_uppercase()) {
            return Cow::Borrowed(base);
        }
        return Cow::Owned(base.to_ascii_lowercase());
    }
    // Unicode final sigma depends on context even across a colon.
    let lower = s.to_lowercase();
    Cow::Owned(strip(lower.split([';', ':']).next().unwrap_or_default()).to_owned())
}

fn kind(class: &str, token: Option<&str>) -> Kind {
    use Kind::*;
    match token.unwrap_or_default() {
        "paved" | "asphalt" | "concrete" | "metal" | "wood" | "tar" | "bitumen" => Paved,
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
        | "tiles" => Cobble,
        "gravel" | "fine_gravel" | "compacted" | "pebblestone" | "wbm" | "laterite" => Gravel,
        "unpaved" if class != "track" => Gravel,
        "unpaved" | "ground" | "dirt" | "earth" | "mud" | "grass" | "grass_paver" | "sand"
        | "soil" | "rock" | "rocky" | "bedrock" | "clay" | "shells" | "woodchips" => Dirt,
        _ if class == "track" => Dirt,
        _ => Paved,
    }
}

pub fn is_unpaved(class: &str, value: &str) -> bool {
    matches!(kind(class, Some(&token(value))), Kind::Dirt | Kind::Gravel)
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

#[derive(Default)]
struct Tokens<'a>(HashMap<Cow<'a, str>, i32>);
impl<'a> Tokens<'a> {
    fn material(&mut self, class: &str, value: Option<&'a str>) -> Material {
        let t = value.map(token);
        let kind = kind(class, t.as_deref());
        let next = self.0.len() as i32;
        let token = t.map_or(-1, |t| *self.0.entry(t).or_insert(next));
        Material { kind, token }
    }

    fn ordered(self) -> Vec<Cow<'a, str>> {
        let mut out = vec![Cow::Borrowed(""); self.0.len()];
        for (s, i) in self.0 {
            out[i as usize] = s;
        }
        out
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
            let mapped = road.osm.map(strip).filter(|s| present(s));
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
                Some(Photo::Unpaved) if r.class != "track" => value = Some("gravel"),
                Some(Photo::Paved) if r.class == "track" => value = Some("asphalt"),
                None => {
                    row.regional = regional_on
                        && !r.mapped_lanes
                        && !r.good
                        && REGIONAL_CLASSES.contains(&r.class)
                }
                _ => {}
            }
        }
        row.surface = tokens.material(r.class, value);
    }
    let mapped_token_count = tokens.0.len();
    if sweden {
        if !subclass.is_empty() {
            scratch.resize(n, 0);
            select(&mut scratch, subclass, &[], |i, value| {
                rows[i].aisle = roads[i].sweden && value == "parking_aisle"
            })?;
        }
        for (row, r) in rows.iter_mut().zip(roads) {
            // Here the raw OSM tag is compared literally before normalization.
            if r.sweden && !matches!(r.osm, None | Some("" | "None" | "nan")) {
                row.swedish = Some(tokens.material(r.class, r.osm));
            }
        }
    }
    Ok(Layer {
        rows,
        tokens: tokens.ordered(),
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

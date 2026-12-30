//! Values accepted by earthargs.LIGHT, prior to dynamic settings defaults.
use super::{core, lexical::quoted, numeric, schema::Kind, Value};
use std::ffi::OsStr;
use std::path::PathBuf;

pub const IMAGERY_SOURCES: &[&str] = &[
    "usgs",
    "eox2016",
    "naip",
    "naipusda",
    "md6in",
    "bngs2",
    "bngs2fine",
    "bngaer",
    "ct2023",
    "ma2025",
    "dc2025",
    "indiana",
    "ohio",
    "ncarolina",
    "penn",
    "virginia",
    "newyork",
    "newjersey",
    "delaware",
    "vermont",
    "swiss",
    "france",
    "pt_dgt2021",
    "pt_dgt2018",
    "spain",
    "netherlands",
    "luxembourg",
    "austria",
    "it_bolzano",
    "it_pcn",
    "poland",
    "czechia",
    "estonia",
    "flanders",
    "de_bayern",
    "de_nrw",
    "de_bw",
    "de_nds",
    "de_berlin",
    "de_hessen",
    "japan",
    "hongkong",
    "au_nsw",
    "au_tas",
    "ontario",
    "bcortho",
];
pub const IMAGERY_RETIRED: &[&str] = &["eox2023"];
pub const MAX_CAP_GB: f64 = 1e6;

fn choice(raw: &OsStr, choices: &[&str]) -> Result<Value, String> {
    choices
        .iter()
        .find(|&&s| raw == s)
        .map(|s| Value::Text((*s).into()))
        .ok_or_else(|| {
            format!(
                "invalid choice: {} (choose from {})",
                quoted(raw),
                choices.join(", ")
            )
        })
}

fn float(s: &str) -> Option<f64> {
    numeric(s)?.parse().ok()
}

/// Keep retired imagery sources out of an otherwise usable chain.
pub fn imagery(text: &str) -> Option<Option<Vec<String>>> {
    if text.trim().eq_ignore_ascii_case("off") {
        return Some(None);
    }
    let words = text
        .split(',')
        .map(|s| Ok::<_, std::convert::Infallible>(s.trim().to_lowercase()));
    let chain = core::imagery(
        words,
        |s| Ok(s.is_empty() || IMAGERY_RETIRED.contains(&s.as_str())),
        |s| Ok(IMAGERY_SOURCES.contains(&s.as_str())),
    )
    .unwrap();
    chain.ok().map(Some)
}

pub(super) fn int_choices(key: &str, square: i64) -> [i64; 2] {
    match key {
        "cell_counts" => [32, 64],
        "block_sizes" => [1024 / square, 2048 / square],
        _ => unreachable!("missing integer choices for {key}"),
    }
}

pub(super) fn choices(kind: Kind) -> &'static [&'static str] {
    match kind {
        Kind::OnOff => &["on", "off"],
        Kind::OneOf(names) => names,
        Kind::Choices("near_visuals") => &["mesh", "terrain", "detail"],
        Kind::Choices("far_formats") => &["cdae", "dae"],
        Kind::Choices("deshadow_modes") => &["off", "lambert", "full"],
        Kind::Choices("colormatch_modes") => &["off", "s2"],
        _ => unreachable!("missing choices for {kind:?}"),
    }
}

pub(super) fn convert(
    kind: Kind,
    raw: &OsStr,
    square: i64,
    imagery_name: &'static str,
) -> Result<Value, String> {
    let invalid = |what| format!("invalid {what} value: {}", quoted(raw));
    let s = raw.to_str().unwrap_or("");
    match kind {
        Kind::Text => Ok(Value::Path(PathBuf::from(raw))),
        Kind::Integer | Kind::IntChoices(_) => {
            let n: i64 = numeric(s)
                .and_then(|s| s.parse().ok())
                .ok_or_else(|| invalid("int"))?;
            let Kind::IntChoices(key) = kind else {
                return Ok(Value::Integer(n));
            };
            let choices = int_choices(key, square);
            if !choices.contains(&n) {
                return Err(format!(
                    "invalid choice: '{n}' (choose from {}, {})",
                    choices[0], choices[1]
                ));
            }
            Ok(Value::Integer(n))
        }
        Kind::Number | Kind::Memory => float(s).map(Value::Number).ok_or_else(|| invalid("float")),
        Kind::Cap => {
            let n = float(s)
                .ok_or_else(|| format!("could not convert string to float: {}", quoted(raw)))?;
            if !core::cache_cap(n, MAX_CAP_GB) {
                let number = if n.is_nan() {
                    "nan".to_owned()
                } else {
                    format!("{n:?}")
                };
                return Err(format!(
                    "cache cap {number} GB: a number from 0 to 1e+06 (0 = unlimited)"
                ));
            }
            Ok(Value::Number(n))
        }
        Kind::TextureList | Kind::Texture => {
            let pixel = |part: &str| {
                let n: i64 = numeric(part).and_then(|s| s.parse().ok()).ok_or_else(|| {
                    invalid(if kind == Kind::Texture {
                        "parse_tex_px"
                    } else {
                        "parse_tex_list"
                    })
                })?;
                u32::try_from(n)
                    .ok()
                    .filter(|&n| core::texture(n))
                    .ok_or_else(|| {
                        "texture size must be a power of two from 16 to 2048".to_string()
                    })
            };
            if kind == Kind::Texture {
                pixel(s).map(Value::Texture)
            } else {
                s.split(',')
                    .map(pixel)
                    .collect::<Result<Vec<_>, _>>()
                    .map(Value::Textures)
            }
        }
        Kind::Radii => {
            let (a, b) = s
                .split_once(',')
                .and_then(|(a, b)| float(a).zip(float(b)))
                .ok_or_else(|| invalid("parse_radii"))?;
            if !core::radii(a, b) {
                return Err("need 0 <= exact-level radius <= next-level radius".into());
            }
            Ok(Value::Radii(a, b))
        }
        Kind::Imagery => imagery(s)
            .map(Value::Imagery)
            .ok_or_else(|| invalid(imagery_name)),
        Kind::OnOff | Kind::OneOf(_) | Kind::Choices(_) => choice(raw, choices(kind)),
        Kind::Boolean | Kind::Verbose | Kind::Switch => {
            Err(format!("ignored explicit argument {}", quoted(raw)))
        }
    }
}

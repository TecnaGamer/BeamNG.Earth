//! Shared types (the mesher reads these; frozen). Serde shapes match the fixtures'
//! `input` and `design` JSON.
use serde::{Deserialize, Serialize};

pub type Rgb = [f64; 3];

/// (material name, tint 0..1): the tint multiplies the texture. JSON: `["name", [r, g, b]]`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Look(pub String, pub Rgb);

/// What is known about one footprint (the classifier's input). `ring`: tile-local metres, ccw, not closed.
#[derive(Clone, Debug, Deserialize)]
pub struct Building {
    pub ring: Vec<[f64; 2]>,
    pub lat: f64,
    pub lon: f64,
    pub seed: f64,
    #[serde(default)]
    pub cls: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub floors: Option<i64>,
    #[serde(default)]
    pub height: Option<f64>,
    #[serde(default)]
    pub year: Option<i64>,
    #[serde(default)]
    pub front: Option<i64>,
    #[serde(default)]
    pub facade_rgb: Option<Rgb>,
    #[serde(default)]
    pub roof_shape: String,
    #[serde(default)]
    pub material: String,
    #[serde(default, rename = "use")]
    pub use_: String,
    /// The map's facade material, raw (the server's `facade_material`): `citypack_classify` turns it into `material`.
    #[serde(default)]
    pub facade_material: String,
    #[serde(default)]
    pub floors_band: Option<[i64; 2]>,
}

/// A chain store's board on the fascia (pack.json `stores.fascia` of its archetype, plus the store's chain).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Fascia {
    pub store: String,
    pub z0: f64,
    pub z1: f64,
    pub w: f64,
    pub w_m: f64,
}

/// `Design.extras`: tint, continuous, clean (open setup), fascia (chain stores), fronts (from upstream's door planning:
/// an input of the mesher). Signs and `fw_family` are not part of the port.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Extras {
    #[serde(default)]
    pub tint: Option<Rgb>,
    #[serde(default)]
    pub continuous: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub clean: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fascia: Option<Fascia>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fronts: Option<Vec<i64>>,
}

/// What is drawn for one footprint (the classifier's output, the mesher's input).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Design {
    pub archetype: String,
    pub seed: f64,
    pub floors: i64,
    pub floor_h: f64,
    pub ground_h: f64,
    pub roof: String, // "flat" | "gabled" | "hipped"
    pub pitch: f64,   // degrees (0 for flat)
    pub wall: Look,
    pub roof_look: Look,
    pub trim: Look,
    pub ground_band: String,
    pub upper_band: String,
    pub top_band: Option<String>,
    pub side_band: Option<String>,
    pub family: String,
    pub upper_bands: Vec<String>,
    pub side_bands: Option<Vec<String>>,
    pub front: Option<i64>,
    pub cornice: f64,
    pub parapet: f64,
    pub balcony: f64,
    pub setback_top: i64,
    pub extras: Extras,
}

impl Design {
    pub fn height(&self) -> f64 {
        self.ground_h + (self.floors - 1) as f64 * self.floor_h
    }
}

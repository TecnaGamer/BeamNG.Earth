//! The widths of roads: roads.py's class formula (carriageway), a region's measured defaults, link, ring and dual widths.
//! No Python and no NumPy in here: the native server compiles this same file (world-server's terrain/roads/dimensions.rs),
//! with its own table of roads.py's constants. earthfast.RoadRules (specs.rs) fills the table from roads.py's.
use std::collections::HashMap;

// class flags (WidthRules: from the Python's class sets and names)
pub const F_HW: u32 = 1;             // roadlanes.HIGHWAYS
pub const F_PARK: u32 = 2;           // PARKING_CLASSES
pub const F_DUAL: u32 = 4;           // DUAL_CLASSES
pub const F_MTN: u32 = 8;            // MOUNTAIN_CLASSES
pub const F_REG: u32 = 16;           // REGIONAL_CLASSES (lazily: regional_unpaved's)
pub const F_SEG: u32 = 32;           // SE_GRAVEL_CLASSES
pub const F_SENS: u32 = 64;          // SE_NO_STRIPS
pub const F_MOTORWAY: u32 = 128;
pub const F_TRUNK: u32 = 256;
pub const F_TRACK: u32 = 512;
pub const F_SERVICE: u32 = 1024;
pub const F_PRIMARY: u32 = 2048;
pub const F_TERTIARY: u32 = 4096;
pub const F_RCAND: u32 = 8192;       // _rural_connectors' links: trunk, primary, secondary, tertiary
pub const F_RDIV: u32 = 16384;       // ... the divided roads they cross: motorway, trunk, primary

/// Python's max(a, b): a unless b > a.
#[inline]
pub fn pmax(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

/// Python's min(a, b): a unless b < a.
#[inline]
pub fn pmin(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

/// Python's truth of a float (NaN is true).
#[inline]
pub fn truthy(v: f64) -> bool {
    v != 0.0
}

#[derive(Clone)]
pub struct ClassRow {
    pub w: f64,           // STYLE width
    pub ow: f64,          // ONEWAY_STYLE (NaN: none)
    pub lw: f64,          // LANE_W (NaN: LANE_W_DEFAULT)
    pub ua: f64,          // URBAN_ARTERIAL (NaN: none)
    pub es: f64,          // EDGE_STRIP_CLASS_M (NaN: EDGE_STRIP_M)
    pub flags: u32,
}

/// The constants the width rules read (roads.py's), without the class names' order.
pub struct WidthRules {
    pub index: HashMap<String, usize>,
    pub rows: Vec<ClassRow>,
    pub other: ClassRow,            // a class not in STYLE: STYLE["unknown"]'s width, in no set
    pub lane_w_default: f64,
    pub link_shoulder: f64,
    pub link_lane: f64,
    pub link_m: Vec<(i64, f64)>,
    pub shoulder: f64,
    pub shoulder_wide: f64,
    pub shoulder_wide_lanes: f64,
    pub parking: f64,
    pub motorway_rural: f64,
    pub edge_strip: f64,
    pub ring_lane: f64,
    pub ring_extra_lane: f64,
    pub ring_small_r: f64,
    pub ring_small_per: f64,
    pub ring_small_max: f64,
    pub dual_min_median: f64,
    pub dual_min_w: f64,
    pub urban_median: f64,
    pub urban_median_gap: f64,
    pub urban_dual_max_w: f64,
    pub ramp_deg: f64,
    pub deck_oneway: f64,           // ONEWAY_DECK_M (0: no such rule)
    pub deck_tertiary: f64,         // ONEWAY_DECK_TERTIARY_M
}

impl WidthRules {
    pub fn row(&self, c: usize) -> &ClassRow {
        self.rows.get(c).unwrap_or(&self.other)
    }

    pub fn has(&self, c: usize, f: u32) -> bool {
        self.row(c).flags & f != 0
    }

    /// The widest a mapped width can be and still be the carriageway's (roads.width_rejected): factor times its lanes, two
    /// at least on a two-way road, and a shoulder each side. lanes: None where the map has none; a link then has 1 or 2,
    /// a motorway or trunk 2, and any other road no limit.
    pub fn widest(&self, c: usize, lanes: Option<i64>, oneway: bool, link: bool, factor: f64) -> Option<f64> {
        let l = match lanes {
            Some(l) => l,
            None if link => if oneway { 1 } else { 2 },
            None if self.has(c, F_MOTORWAY | F_TRUNK) => 2,
            None => return None,
        };
        let l = if oneway { l } else { l.max(2) } as f64;
        Some(factor * l * self.row(c).lw_or(self.lane_w_default) + 2.0 * self.shoulder)
    }

    /// roads.carriageway (cls: a class index, or rows.len() for one not in STYLE): (width, whether it is rule_width
    /// itself: the caller hands back its own object, an np.float32 stays one).
    #[allow(clippy::too_many_arguments)]
    pub fn cw(&self, c: usize, built: bool, urban: bool, rule_w: Option<f64>, oneway: bool, lanes: Option<f64>, link: bool)
          -> (f64, bool) {
        let r = self.row(c);
        let fl = r.flags;
        let lt = |l: Option<f64>| l.filter(|v| truthy(*v));        // (lanes or ...)
        if built && link && fl & (F_MOTORWAY | F_TRUNK) != 0 {
            let x = lt(lanes).unwrap_or(if oneway { 1.0 } else { 2.0 }) * self.link_lane + 2.0 * self.link_shoulder;
            return match rule_w.filter(|v| truthy(*v)) {
                Some(v) => if x > v { (x, false) } else { (v, true) },
                None => (pmax(0.0, x), false),
            };
        }
        if built && fl & F_MOTORWAY != 0 && oneway {
            let x = lt(lanes).unwrap_or(2.0) * r.lw_or(self.lane_w_default) + 2.0 * self.shoulder;
            return match rule_w.filter(|v| truthy(*v)) {
                Some(v) => if x > v { (x, false) } else { (v, true) },
                None => (pmax(0.0, x), false),
            };
        }
        if let Some(v) = rule_w {
            return (v, true);
        }
        let mut lanes = lanes;
        if lanes.is_none() && fl & (F_MOTORWAY | F_TRUNK) != 0 {
            lanes = Some(2.0);
        }
        let mut w = r.w;
        if oneway && !r.ow.is_nan() {
            w = r.ow;
        }
        let lanes_t = lanes.filter(|v| truthy(*v));
        if let Some(l) = lanes_t {
            w = l * r.lw_or(self.lane_w_default);
        }
        if !built {
            return (w, false);
        }
        if let Some(l) = lanes_t {
            if !urban && oneway && fl & F_MOTORWAY != 0 {
                return (w + 2.0 * (if l >= self.shoulder_wide_lanes { self.shoulder_wide } else { self.shoulder }), false);
            }
        }
        if urban && !oneway && !r.ua.is_nan() && lanes_t.is_none() {
            return (r.ua, false);
        }
        if urban && fl & F_PARK != 0 {
            return (w + (if oneway { 1.0 } else { 2.0 }) * self.parking, false);
        }
        if !urban && fl & F_SERVICE == 0 {
            if oneway && fl & F_MOTORWAY != 0 {
                return (self.motorway_rural + 2.0 * self.shoulder, false);
            }
            return (w + 2.0 * (if r.es.is_nan() { self.edge_strip } else { r.es }), false);
        }
        (w, false)
    }

    /// The least width of a one-way street's bridge (roads.ONEWAY_DECK_*): town streets' classes (PARKING_CLASSES) and primaries alone, and
    /// only where the map gives the bridge no width. Two lanes or more keep theirs. 0 where the rule does not speak.
    pub fn deck_least(&self, c: usize, built: bool, oneway: bool, lanes: Option<i64>, link: bool) -> f64 {
        if !built || !oneway || link || !self.has(c, F_PARK | F_PRIMARY) || lanes.unwrap_or(1) > 1 {
            return 0.0;
        }
        if lanes.is_none() && self.has(c, F_TERTIARY) { self.deck_tertiary.max(self.deck_oneway) } else { self.deck_oneway }
    }

    /// roads._link_width.
    pub fn link_width(&self, lanes: i64) -> f64 {
        for &(k, v) in &self.link_m {
            if k == lanes {
                return v;
            }
        }
        let two = self.link_m.iter().find(|kv| kv.0 == 2).map(|kv| kv.1).unwrap_or(f64::NAN);
        two + ((lanes - 2) as f64) * self.link_lane
    }

    /// roads.ring_width.
    pub fn ring_w(&self, lanes: Option<f64>, radius: Option<f64>) -> f64 {
        let l = match lanes.filter(|v| truthy(*v)) { Some(v) => v.trunc(), None => 1.0 };
        let mut w = self.ring_lane + self.ring_extra_lane * (if l > 1.0 { l } else { 1.0 } - 1.0);
        if let Some(r) = radius.filter(|v| truthy(*v)) {
            if 3.0 <= r && r < self.ring_small_r {
                w += pmin(self.ring_small_max, self.ring_small_per * (self.ring_small_r - r));
            }
        }
        w
    }

    /// roads.dual_cap.
    pub fn cap(&self, gap: f64, w: f64, lanes: Option<f64>, other: Option<f64>) -> f64 {
        let share = match (lanes.filter(|v| truthy(*v)), other.filter(|v| truthy(*v))) {
            (Some(a), Some(b)) => a / (a + b),
            _ => 0.5,
        };
        pmin(w, pmax(2.0 * (gap - self.dual_min_median) * share, self.dual_min_w))
    }

    pub fn class_of(&self, cls: &str) -> usize {
        self.index.get(cls).copied().unwrap_or(self.rows.len())
    }
}

impl ClassRow {
    pub fn lw_or(&self, d: f64) -> f64 {
        if self.lw.is_nan() { d } else { self.lw }
    }
}

/// The flags a class has by its name alone (the others come from the class sets).
pub fn named_flags(cls: &str) -> u32 {
    match cls {
        "motorway" => F_MOTORWAY | F_RDIV,
        "trunk" => F_TRUNK | F_RCAND | F_RDIV,
        "primary" => F_PRIMARY | F_RCAND | F_RDIV,
        "secondary" => F_RCAND,
        "tertiary" => F_TERTIARY | F_RCAND,
        "track" => F_TRACK,
        "service" => F_SERVICE,
        _ => 0,
    }
}

/// roads.WIDTH_REGIONS' default widths: (regions, classes, 5) of [town two-way, town one-way, rural two-way, rural
/// one-way, a winding rural road's at most], NaN where the class formula stands.
pub struct RegionTab {
    pub r: usize,
    pub c: usize,
    pub v: Vec<f64>,
}

impl RegionTab {
    pub fn get(&self, region: i64, c: usize, k: usize) -> f64 {
        let r = region.max(0) as usize;
        if r >= self.r || c >= self.c {
            return f64::NAN;
        }
        self.v[(r * self.c + c) * 5 + k]
    }
}

/// A road's width with the region's measured defaults (roads.WIDTH_TABLE) where the map gives no width: the class
/// formula's w (WidthRules::cw) replaced by the region's default without a lane count; with a mapped lane count in town
/// no parking lanes on top (lanes x LANE_W, the street's default the least). Highways and ramps keep cw's.
#[allow(clippy::too_many_arguments)]
pub fn region_width(rules: &WidthRules, rt: Option<&RegionTab>, region: i64, c: usize, built: bool, urban: bool,
                rule_w: Option<f64>, oneway: bool, lanes: Option<i64>, link: bool, w: f64) -> f64 {
    let Some(rt) = rt else { return w };
    if rule_w.is_some() || !built || link || rules.has(c, F_MOTORWAY | F_TRUNK) {
        return w;
    }
    let k = if urban { if oneway { 1 } else { 0 } } else if oneway { 3 } else { 2 };
    let d = rt.get(region, c, k);
    match lanes.filter(|&v| v != 0) {
        None => if d.is_finite() { d } else { w },
        Some(ln) if urban && rules.has(c, F_PARK) => {
            // (the lanes, and the street's default width up to the lanes with a parking lane each side: a 4-lane
            // street its lanes alone, a 2-lane one its street's width)
            let drive = ln as f64 * rules.row(c).lw_or(rules.lane_w_default);
            let street = if d.is_finite() { d } else { rules.cw(c, built, urban, None, oneway, None, false).0 };
            pmax(drive, street.min(drive + 2.0 * rules.parking))
        }
        _ => w,
    }
}

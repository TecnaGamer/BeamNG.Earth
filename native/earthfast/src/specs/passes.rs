//! What a road is drawn with, one rule after the other: the base spec, the Swedish reading, roundabouts, short links
//! across a divided road, sidewalks, pass and winding roads, and a bridge's or tunnel's own spec.
//! No Python and no NumPy in here: the native server compiles this same file (world-server's terrain/roads/passes.rs).
use super::bends::Line;
use super::np_sum;
use super::width::*;
use std::collections::HashMap;

type P = [f64; 2];

// kinds: roads._KINDS' order
pub const PAVED: i8 = 0;
pub const GRAVEL: i8 = 2;

/// One road's spec as the kernels carry it (roads.Spec's fields; walk is always 2.5 here, france / state / street
/// are the Python's).
#[derive(Clone, Debug, PartialEq)]
pub struct Sp {
    pub width: f64,
    pub w32: bool,              // width is the width rule's np.float32 itself
    pub kind: i8,
    pub urban: bool,
    pub cls: usize,
    pub oneway: bool,
    pub dir: i64,
    pub kmh: Option<f64>,
    pub gap: Option<f64>,
    pub median: Option<f64>,
    pub lanes: Option<i64>,
    pub surf: i32,
    pub link: bool,
    pub sides: i8,
    pub parking: bool,
    pub mountain: bool,
}

pub fn med_truthy(m: Option<f64>) -> bool {
    m.is_some_and(truthy)
}

/// The width rules with the kinds that are built up with a surface (roads.BUILT, by _KINDS' order).
#[derive(Clone, Copy)]
pub struct Rules<'a> {
    pub widths: &'a WidthRules,
    pub built: [bool; 4],
}

impl Rules<'_> {
    pub fn built(&self, k: i8) -> bool {
        k >= 0 && (k as usize) < 4 && self.built[k as usize]
    }
}

/// The width the map gives a road: Overture's rule and OpenStreetMap's (each None: none).
#[derive(Clone, Copy, Default)]
pub struct Mapped {
    pub rule: Option<f64>,
    pub osm: Option<f64>,
}

impl Mapped {
    pub fn any(self) -> bool {
        self.rule.is_some() || self.osm.is_some()
    }

    /// The rule's within 1 to 40 m, else OpenStreetMap's.
    pub fn usable(self) -> Option<f64> {
        self.rule.filter(|v| (1.0..=40.0).contains(v)).or(self.osm)
    }

    /// The rule's whatever it says (an np.float32: flag), else OpenStreetMap's.
    pub fn raw(self) -> (Option<f64>, bool) {
        (self.rule.or(self.osm), self.rule.is_some())
    }
}

/// What a spec starts from.
#[derive(Clone, Copy)]
pub struct Base {
    pub cls: usize,
    pub kind: i8,
    pub surf: i32,
    pub oneway: bool,
    pub dir: i64,
    pub lanes: Option<i64>,
    pub link: bool,
    pub mapped: Mapped,
}

impl Base {
    /// The width the class formula starts from: the map's, a link's by its lanes, None: the class's own.
    fn rule_w(&self, r: &Rules) -> Option<f64> {
        self.mapped.usable().or_else(|| self.link.then(|| {
            r.widths.link_width(self.lanes.filter(|&v| v != 0).unwrap_or(if self.oneway { 1 } else { 2 }))
        }))
    }

    /// (the spec, the width it started from)
    fn spec(&self, r: &Rules, urban: bool) -> (Sp, Option<f64>) {
        let rule_w = self.rule_w(r);
        let (width, _) = r.widths.cw(self.cls, r.built(self.kind), urban, rule_w, self.oneway,
                                     self.lanes.map(|v| v as f64), self.link);
        (Sp { width, w32: false, kind: self.kind, urban, cls: self.cls, oneway: self.oneway, dir: self.dir, kmh: None,
              gap: None, median: None, lanes: self.lanes, surf: self.surf, link: self.link, sides: -1, parking: true,
              mountain: false }, rule_w)
    }

    /// The spec on the ground, with the region's measured default widths (roads.WIDTH_TABLE; None: without them).
    pub fn ground(&self, r: &Rules, urban: bool, region: (Option<&RegionTab>, i64)) -> Sp {
        let (mut sp, rule_w) = self.spec(r, urban);
        sp.width = region_width(r.widths, region.0, region.1, self.cls, r.built(self.kind), urban, rule_w, self.oneway,
                                self.lanes, self.link, sp.width);
        sp
    }

    /// The base spec of a road (no level ranges, rural: _bridge_specs' / _structure_width's), with free: its width
    /// stays when the ground's road is one of a pair. room: a bridge's, not a tunnel's (None): m to a parallel one-way
    /// bridge (inf: none); a one-way street's is deck_least wide at least, but no wider for it than that.
    pub fn structure(&self, r: &Rules, room: Option<f64>) -> (Sp, bool) {
        let (mut sp, rule_w) = self.spec(r, false);
        if let Some(room) = room.filter(|_| rule_w.is_none()) {
            let least = r.widths.deck_least(self.cls, r.built(self.kind), self.oneway, self.lanes, self.link);
            sp.width = sp.width.max(least.min(room));
        }
        (sp, self.oneway || rule_w.is_some())
    }
}

/// The speed a road is drawn for: the rule's if it is one, else OpenStreetMap's (NaN: none).
pub fn speed(rule: Option<f64>, osm: f64) -> Option<f64> {
    rule.filter(|&v| v > 0.0).or_else(|| osm.is_finite().then_some(osm))
}

/// m between a road's junctions (connectors: how many are on it).
pub fn junction_gap(connectors: i64, length: f64) -> Option<f64> {
    (connectors >= 2 && !length.is_nan()).then(|| length / ((connectors - 1) as f64))
}

/// What the Swedish reading asks of a road in Sweden.
#[derive(Clone, Copy)]
pub struct Swedish {
    pub tag: Option<(i8, i32)>,     // kind and token of its OpenStreetMap surface
    pub aisle: bool,
    pub town_kmh: f64,              // SE_TOWN_MAX_KMH
    pub widths_only: bool,
}

/// The tests of a pass road (roads.MOUNTAIN_*, None: off) and of a winding road (roads.WINDING_*, None: off).
#[derive(Clone, Copy)]
pub struct Bends {
    pub pass: Option<Pass>,
    pub winding: Option<Winding>,
    pub max_lanes: f64,             // MOUNTAIN_MAX_LANES, of both
}

#[derive(Clone, Copy)]
pub struct Pass {
    pub switchbacks: f64,
    pub span: f64,
    pub turn: f64,
    pub road: f64,                  // MOUNTAIN_ROAD_M
}

#[derive(Clone, Copy)]
pub struct Winding {
    pub deg_km: f64,
    pub min_m: f64,
    pub step: f64,
}

impl Sp {
    fn lanes_f(&self) -> Option<f64> {
        self.lanes.map(|v| v as f64)
    }

    /// The Swedish reading (roads._swedish_specs) of a road in Sweden.
    pub fn swedish(&mut self, r: &Rules, mapped: Mapped, se: Swedish) {
        let mapped = self.link || mapped.any();
        self.urban = self.urban && !(self.kmh.unwrap_or(0.0) >= se.town_kmh);
        if !se.widths_only && self.surf < 0 {
            if let Some((kind, surf)) = se.tag {
                self.kind = kind;
                self.surf = surf;
            } else if !self.urban && r.widths.has(self.cls, F_SEG) && self.lanes.is_none_or(|v| v == 0) && !mapped
                && !se.aisle {
                self.kind = GRAVEL;
            }
        }
        if !mapped && !r.widths.has(self.cls, F_MOTORWAY) && !r.widths.has(self.cls, F_TRACK) {
            // (its town widths by the rural formula, local streets without the edge strips, whatever its surface)
            (self.width, _) = r.widths.cw(self.cls, !r.widths.has(self.cls, F_SENS), false, None, self.oneway,
                                          self.lanes_f(), false);
            self.w32 = false;
        }
        self.parking = false;
    }

    /// _rings: a road of a roundabout.
    pub fn ring(&mut self, r: &Rules, mapped: Mapped, radius: Option<f64>) {
        if !r.built(self.kind) {
            return;
        }
        self.width = pmax(mapped.usable().unwrap_or(0.0), r.widths.ring_w(self.lanes_f(), radius));
        self.w32 = false;
        self.urban = false;
        self.median = None;
    }

    /// _rural_connectors' width: the raw rule even outside 1 to 40 m.
    pub fn rural(&mut self, r: &Rules, mapped: Mapped) {
        let (raw, is32) = mapped.raw();
        let (w, own) = r.widths.cw(self.cls, r.built(self.kind), false, raw, self.oneway, self.lanes_f(), self.link);
        self.urban = false;
        self.width = w;
        self.w32 = own && is32;
    }

    /// _osm_sidewalks (sides < 0: not told).
    pub fn sidewalks(&mut self, r: &Rules, sides: i8) {
        if r.built(self.kind) && sides >= 0 {
            self.sides = sides;
        }
    }

    /// A pass road (roads._mountain_specs), else a winding rural road (touge, alpine roads without hairpins enough for a
    /// pass road; a one-way mountain road of two lanes, Irohazaka's, too): at most cap wide, the region's winding width
    /// (NaN: none). line(): its first line, only asked for when a test needs it.
    pub fn bends<L: AsRef<[P]>>(&mut self, r: &Rules, b: &Bends, mapped: bool, cap: f64, line: impl FnOnce() -> L) {
        if self.urban || self.kind != PAVED || med_truthy(self.median) || mapped
            || (self.lanes.unwrap_or(0) as f64) > b.max_lanes {
            return;
        }
        let pass = b.pass.filter(|_| r.widths.has(self.cls, F_MTN) && !self.oneway);
        let winding = b.winding.filter(|_| {
            !self.link && !r.widths.has(self.cls, F_MOTORWAY) && cap.is_finite() && cap < self.width
        });
        if pass.is_none() && winding.is_none() {
            return;
        }
        let line = line();
        if line.as_ref().len() < 3 {
            return;
        }
        let mut line = Line::new(line.as_ref());
        if let Some(p) = pass {
            if (line.count(p.span, p.turn) as f64) >= p.switchbacks {
                if p.road < self.width {
                    self.width = p.road;
                    self.w32 = false;
                }
                self.mountain = true;
                return;
            }
        }
        if let Some(w) = winding {
            let (deg_km, len) = line.winding(w.step);
            if len >= w.min_m && deg_km >= w.deg_km {
                self.width = cap;
                self.w32 = false;
            }
        }
    }

    /// A bridge's or tunnel's spec where the ground's road is one of a divided pair: gap to the other, dir the
    /// ground's. free: Base::structure's. ground_w: as wide as its road, whose width the pair's room was shared by (NaN:
    /// not given).
    pub fn divided(&mut self, r: &Rules, free: bool, gap: f64, dir: i64, ground_w: f64) {
        let w = if free { self.width } else {
            r.widths.cw(self.cls, r.built(self.kind), false, None, true, self.lanes_f(), self.link).0
        };
        let cap = r.widths.cap(gap, w, None, None);
        self.width = if ground_w.is_finite() { pmin(w, pmax(ground_w, cap)) } else { cap };
        self.w32 = false;
        self.oneway = true;
        self.dir = dir;
        self.median = Some(gap);
    }

    fn connector(&self, rules: &WidthRules) -> bool {
        self.link && self.urban && rules.has(self.cls, F_RCAND)
    }

    fn rural_divided(&self, rules: &WidthRules) -> bool {
        !self.urban && self.oneway && med_truthy(self.median) && rules.has(self.cls, F_RDIV)
    }
}

const REACH: f64 = 2.5;     // m, a link's end to the divided road's
const CELL: f64 = 4.0;      // wider than REACH: one neighbouring cell each way holds all within reach
const END: usize = usize::MAX;

/// The ends of the rural divided roads: two points in turn of each, so point k is road k / 2's.
pub struct Index {
    scale: f64,
    pub points: Vec<P>,
    pub heads: HashMap<[i32; 2], usize>,        // the last point of each cell; next: the one before it there
    next: Vec<usize>,
}

impl Index {
    pub fn new(points: Vec<P>, candidates: usize) -> Self {
        let lat: Vec<f64> = points.iter().map(|p| p[1]).collect();
        let mean = np_sum(&lat) / lat.len() as f64;
        let mut index = Self { scale: 111320.0 * libm::cos(mean.to_radians()), points, heads: HashMap::new(),
                               next: Vec::new() };
        // (a small layer: looking at all is cheaper than the grid)
        if index.points.len() > 32 && candidates > 8 {
            index.heads.reserve(index.points.len());
            index.next.reserve(index.points.len());
            for (i, &p) in index.points.iter().enumerate() {
                let cell = index.cell(p);
                index.next.push(index.heads.insert(cell, i).unwrap_or(END));
            }
        }
        index
    }

    fn cell(&self, [x, y]: P) -> [i32; 2] {
        [(x * self.scale / CELL).floor() as i32, (y * 110540.0 / CELL).floor() as i32]
    }

    /// The roads that end within REACH of p, until stop.
    fn visit(&self, p: P, mut stop: impl FnMut(usize) -> bool) {
        let mut test = |i: usize| {
            let q = self.points[i];
            let (dx, dy) = ((p[0] - q[0]) * self.scale, (p[1] - q[1]) * 110540.0);
            (dx * dx + dy * dy).sqrt() < REACH && stop(i / 2)
        };
        if self.heads.is_empty() {
            (0..self.points.len()).any(test);
            return;
        }
        let [x, y] = self.cell(p);
        for u in x.saturating_sub(1)..=x.saturating_add(1) {
            for v in y.saturating_sub(1)..=y.saturating_add(1) {
                let Some(mut i) = self.heads.get(&[u, v]).copied() else { continue };
                while i != END {
                    if test(i) {
                        return;
                    }
                    i = self.next[i];
                }
            }
        }
    }

    /// Whether both ends lie at such roads, and at two of them at least.
    pub fn connects(&self, ends: [P; 2]) -> bool {
        let mut first = None;
        let mut multiple = false;
        for p in ends {
            let mut attached = false;
            self.visit(p, |owner| {
                attached = true;
                multiple |= *first.get_or_insert(owner) != owner;
                multiple
            });
            if !attached {
                return false;
            }
        }
        multiple
    }
}

/// _rural_connectors: the links read as in town that join two rural divided roads, no longer than max_m, in order (the
/// caller makes them Sp::rural). sp(i): the spec of road i of n; ends(i): its first and last point; length(i): NaN passes.
pub fn rural_connectors<'a>(rules: &WidthRules, n: usize, sp: impl Fn(usize) -> Option<&'a Sp>,
                            ends: impl Fn(usize) -> Option<[P; 2]>, length: impl Fn(usize) -> f64, max_m: f64)
                            -> Vec<usize> {
    let mut links: Vec<usize> = (0..n).filter(|&i| sp(i).is_some_and(|s| s.connector(rules))).collect();
    links.retain(|&i| !(length(i) > max_m));
    if links.is_empty() {
        return links;
    }
    let points: Vec<P> = (0..n).filter(|&i| sp(i).is_some_and(|s| s.rural_divided(rules))).filter_map(&ends)
        .flatten().collect();
    if points.len() < 4 {
        return Vec::new();
    }
    let index = Index::new(points, links.len());
    links.retain(|&i| ends(i).is_some_and(|e| index.connects(e)));
    links
}

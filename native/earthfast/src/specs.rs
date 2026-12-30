//! roads.road_specs / bridge_specs / tunnel_specs / _structure_width, a layer at a time: what width, surface, town
//! test, direction and lanes each road of a map cell is drawn with (the road-semantics port's step 5,
//! .claude/work/road_semantics_rust_plan.md). The Python made them feature by feature (rule lookups, small numpy arrays,
//! namedtuple replaces: ~5 % of a cold Manhattan road tile's CPU, with the per-feature level-range calls under it);
//! here one call makes a layer's, the heavy parts (the land cover's sample points, the divided-road pairing, the pass
//! roads' bends) without the interpreter lock.
//!
//! Python keeps the glue: the layer's columns made once (roads._spec_inputs: classes, rules' values, OpenStreetMap
//! tags, surface kinds by roads.surface_kind, ring radii), the lazy lane flow / regional surface / land cover (asked
//! back through callbacks only when a road needs them, as the Python did), the opt-in French and European passes, and
//! the Spec namedtuples. The numbers are the Python's bit for bit: numpy's pairwise sums, linspace and interp, libm's
//! cos / hypot, Python's min / max (the first of equals) and round (half to even).

use std::collections::HashMap;

use numpy::ndarray::ArrayView2;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::levels::np_sum;
use crate::roadnet::dualpair;

type P = [f64; 2];

#[allow(dead_code)]     // (winding: the native server's)
mod bends;
mod dual;
mod lanes;
mod passes;
mod town;
mod width;
use bends::switchbacks;
use passes::{Base, Bends, Mapped, Pass, Rules, Sp, Swedish, Winding, GRAVEL};
use width::*;

/// The constants the width rules read (roads.py's), in one object made once per process (roads._road_rules).
#[pyclass(module = "earthfast", frozen)]
pub struct RoadRules {
    names: Vec<String>,
    rules: WidthRules,
}

impl std::ops::Deref for RoadRules {
    type Target = WidthRules;

    fn deref(&self) -> &WidthRules {
        &self.rules
    }
}

fn prm_get(prm: &HashMap<String, f64>, k: &str) -> PyResult<f64> {
    prm.get(k).copied().ok_or_else(|| PyValueError::new_err(format!("RoadRules: no {k}")))
}

/// A layer's columns (roads._spec_inputs) and geometry.
struct Layer<'a> {
    n: usize,
    ll: ArrayView2<'a, f64>,
    co: Vec<usize>,
    ro: Vec<usize>,
    po: Vec<usize>,
    cls: Vec<i32>,          // class index in STYLE, -1 none (any subtype: _ramp_junction reads it)
    elig: Vec<bool>,        // a road (subtype road, class in STYLE, built)
    has_w: Vec<bool>,
    wv: Vec<f64>,
    osm_w: Vec<f64>,
    osm_lanes: Vec<f64>,
    osm_ms: Vec<f64>,
    has_ow: Vec<bool>,
    owv: Vec<f64>,
    has_k: Vec<bool>,
    kv: Vec<f64>,
    ncon: Option<Vec<i64>>,
    lens: Vec<f64>,
    over: Vec<i64>,
    gen: Vec<i64>,
    ring: Vec<bool>,
    radius: Vec<f64>,
    link: Vec<bool>,
    skind: Vec<i8>,
    stok: Vec<i32>,
    reg_pre: Vec<bool>,
    name: Option<Vec<i64>>,
    eu_country: Vec<bool>,
    sides: Vec<i8>,
    sweden: Vec<bool>,
    se_tag: Vec<bool>,
    se_kind: Vec<i8>,
    se_tok: Vec<i32>,
    aisle: Vec<bool>,
    deck_room: Option<Vec<f64>>, // roads._deck_room: m to a parallel one-way bridge (inf: none; None: not told)
    region: Option<Vec<i64>>, // roads.WIDTH_REGIONS' index of the feature's region (None: all 0)
    built: [bool; 4],
}

fn col<'py, T: numpy::Element + Copy>(d: &Bound<'py, PyDict>, k: &str, n: usize) -> PyResult<Vec<T>> {
    let v = d.get_item(k)?.ok_or_else(|| PyValueError::new_err(format!("spec inputs: no {k}")))?;
    let a: PyReadonlyArray1<T> = v.extract().map_err(|e| PyValueError::new_err(format!("spec inputs: {k}: {e}")))?;
    let out = a.as_array().to_vec();
    if out.len() != n {
        return Err(PyValueError::new_err(format!("spec inputs: {k}: {} values for {n} features", out.len())));
    }
    Ok(out)
}

fn opt_col<'py, T: numpy::Element + Copy>(d: &Bound<'py, PyDict>, k: &str, n: usize) -> PyResult<Option<Vec<T>>> {
    match d.get_item(k)? {
        Some(v) if !v.is_none() => col(d, k, n).map(Some),
        _ => Ok(None),
    }
}

impl<'a> Layer<'a> {
    #[allow(clippy::too_many_arguments)]
    fn new(ll: ArrayView2<'a, f64>, co: &PyReadonlyArray1<i64>, ro: &PyReadonlyArray1<i64>,
           po: &PyReadonlyArray1<i64>, d: &Bound<'_, PyDict>, built: [bool; 4]) -> PyResult<Layer<'a>> {
        let us = |a: &PyReadonlyArray1<i64>| a.as_array().iter().map(|&v| v.max(0) as usize).collect::<Vec<_>>();
        let po = us(po);
        let n = po.len().saturating_sub(1);
        if ll.ncols() != 2 && ll.nrows() > 0 {
            return Err(PyValueError::new_err("spec inputs: lonlat (k, 2)"));
        }
        Ok(Layer {
            n, ll, co: us(co), ro: us(ro), po,
            cls: col(d, "cls", n)?, elig: col(d, "elig", n)?, has_w: col(d, "has_w", n)?, wv: col(d, "wv", n)?,
            osm_w: col(d, "osm_w", n)?, osm_lanes: col(d, "osm_lanes", n)?, osm_ms: col(d, "osm_ms", n)?,
            has_ow: col(d, "has_ow", n)?, owv: col(d, "owv", n)?, has_k: col(d, "has_k", n)?, kv: col(d, "kv", n)?,
            ncon: opt_col(d, "ncon", n)?, lens: col(d, "lens", n)?, over: col(d, "over", n)?, gen: col(d, "gen", n)?,
            ring: col(d, "ring", n)?, radius: col(d, "radius", n)?, link: col(d, "link", n)?,
            skind: col(d, "skind", n)?, stok: col(d, "stok", n)?, reg_pre: col(d, "reg_pre", n)?,
            name: opt_col(d, "name", n)?, eu_country: col(d, "eu_country", n)?, sides: col(d, "sides", n)?,
            sweden: col(d, "sweden", n)?, se_tag: col(d, "se_tag", n)?, se_kind: col(d, "se_kind", n)?,
            se_tok: col(d, "se_tok", n)?, aisle: col(d, "aisle", n)?, region: opt_col(d, "region", n)?,
            deck_room: opt_col(d, "deck_room", n)?, built,
        })
    }

    /// The coordinates co[ro[po[i]]]..co[ro[po[i + 1]]] (all of feature i's).
    fn all_pts(&self, i: usize) -> (usize, usize) {
        (self.co[self.ro[self.po[i]]], self.co[self.ro[self.po[i + 1]]])
    }

    fn pt(&self, k: usize) -> P {
        [self.ll[[k, 0]], self.ll[[k, 1]]]
    }

    /// The width the map gives feature i.
    fn mapped(&self, i: usize) -> Mapped {
        Mapped { rule: self.has_w[i].then(|| self.wv[i]), osm: Some(self.osm_w[i]).filter(|v| v.is_finite()) }
    }

    /// _rule_value(width) is not None or _osm(width) is not None.
    fn mapped_w(&self, i: usize) -> bool {
        self.mapped(i).any()
    }

    fn rules<'r>(&self, rules: &'r RoadRules) -> Rules<'r> {
        Rules { widths: &rules.rules, built: self.built }
    }

    /// What feature i's spec starts from, with this lane count.
    fn base(&self, i: usize, lanes: Option<i64>) -> Base {
        Base { cls: self.cls[i] as usize, kind: self.skind[i], surf: self.stok[i], oneway: self.has_ow[i],
               dir: self.dir(i), lanes, link: self.link[i], mapped: self.mapped(i) }
    }

    /// The first and last of all of feature i's points.
    fn ends(&self, i: usize) -> Option<[P; 2]> {
        let (a, b) = self.all_pts(i);
        (b > a).then(|| [self.pt(a), self.pt(b - 1)])
    }

    /// The points of feature i's first part.
    fn first_line(&self, i: usize) -> Vec<P> {
        let p = self.po[i];
        (self.co[self.ro[p]]..self.co[self.ro[p + 1]]).map(|k| self.pt(k)).collect()
    }

    fn dir(&self, i: usize) -> i64 {
        if !self.has_ow[i] { 0 } else if self.owv[i] < 0.0 { -1 } else { 1 }
    }

    fn built(&self, k: i8) -> bool {
        k >= 0 && (k as usize) < 4 && self.built[k as usize]
    }
}

/// The roads of a layer as the lane counts read them.
fn lane_roads(l: &Layer, rules: &RoadRules) -> Vec<lanes::Road> {
    (0..l.n).map(|i| lanes::Road {
        highway: rules.has(l.cls[i].max(0) as usize, F_HW),
        link: l.link[i],
        ring: l.ring[i],
        oneway: l.has_ow[i],
        count: if l.over[i] >= 0 {
            Some(l.over[i])
        } else if l.osm_lanes[i].is_finite() {
            Some(l.osm_lanes[i].trunc() as i64)
        } else if l.gen[i] >= 0 {
            Some(l.gen[i])
        } else {
            None
        },
    }).collect()
}

/// The two ends of feature i's first ring, None where it has no line (or no class).
fn road_ends(l: &Layer, i: usize) -> Option<[P; 2]> {
    let p = l.po[i];
    if l.cls[i] < 0 || l.po[i + 1] <= p || l.ro[p + 1] <= l.ro[p] {
        return None;
    }
    let (a, b) = (l.co[l.ro[p]], l.co[l.ro[p] + 1]);
    if b < a + 2 { None } else { Some([l.pt(a), l.pt(b - 1)]) }
}

/// roads._ramp_junction, per feature (lanes::Ends::junction).
fn ramp_junction(l: &Layer, rules: &RoadRules) -> Vec<bool> {
    let roads = lane_roads(l, rules);
    let at = lanes::Ends::new(&roads, |i| road_ends(l, i), rules.ramp_deg);
    roads.iter().enumerate().map(|(i, &r)| at.junction(i, r)).collect()
}

/// The lane counts of features idx (lanes::lane_counts), the lane flow asked of flow_fn only when one needs it.
fn lane_counts(l: &Layer, rules: &RoadRules, idx: &[usize], flow_fn: &Bound<'_, PyAny>) -> PyResult<Vec<Option<i64>>> {
    lanes::lane_counts(&lane_roads(l, rules), idx, |i| road_ends(l, i), rules.ramp_deg, || {
        let flow: Vec<Option<i64>> = flow_fn.call0()?.extract()?;
        if flow.len() != l.n {
            return Err(PyValueError::new_err("lane flow: one value per feature"));
        }
        Ok(move |i: usize| flow[i])
    })
}

/// The kernels' scalar constants read at each call (roads._spec_prm: tests change some).
struct Prm {
    min_part: f64,
    town: town::Town,
    beside: dual::Beside,
    revamped: Option<Option<[f64; 4]>>,     // dual::Dual's, with the layer's map cell (lon0, lat0, lon1, lat1)
    bends: Bends,
    se_town_kmh: f64,
}

impl Prm {
    fn new(p: &HashMap<String, f64>) -> PyResult<Prm> {
        let g = |k: &str| prm_get(p, k);
        let pass = Pass { switchbacks: g("MOUNTAIN_SWITCHBACKS")?, span: g("MOUNTAIN_SPAN_M")?,
                          turn: g("MOUNTAIN_TURN_DEG")?, road: g("MOUNTAIN_ROAD_M")? };
        let winding = Winding { deg_km: p.get("WINDING_DEG_PER_KM").copied().unwrap_or(f64::INFINITY),
                                min_m: p.get("WINDING_MIN_M").copied().unwrap_or(f64::INFINITY),
                                step: p.get("WINDING_STEP_M").copied().unwrap_or(20.0) };
        Ok(Prm {
            min_part: g("MIN_PART")?, town: town::Town {
                sample_m: g("URBAN_SAMPLE_M")?, share: g("URBAN_SHARE")?, beside_m: g("URBAN_BESIDE_M")?,
                highway_m: g("URBAN_HIGHWAY_BESIDE_M")?, beside_share: g("URBAN_BESIDE_SHARE")?,
                both_share: g("URBAN_BOTH_SHARE")?, street_share: g("REGIONAL_BESIDE_SHARE")?, edge_m: g("EDGE_M")?,
            },
            beside: dual::Beside { gap: (g("DUAL_GAP_M0")?, g("DUAL_GAP_M1")?), share: g("DUAL_SHARE")?,
                                   cos: g("DUAL_COS")? },
            revamped: (p.get("STREET_DUAL_OVERLAP").copied().unwrap_or(0.0) != 0.0).then(|| {
                match ["CELL_LON0", "CELL_LAT0", "CELL_LON1", "CELL_LAT1"].map(|k| p.get(k).copied()) {
                    [Some(a), Some(b), Some(c), Some(d)] => Some([a, b, c, d]),
                    _ => None,
                }
            }),
            bends: Bends {
                pass: (g("MOUNTAIN_ON")? != 0.0).then_some(pass),
                winding: (p.get("WINDING_ON").copied().unwrap_or(0.0) != 0.0).then_some(winding),
                max_lanes: g("MOUNTAIN_MAX_LANES")?,
            },
            se_town_kmh: g("SE_TOWN_MAX_KMH")?,
        })
    }
}

/// The Swedish reading (roads._swedish_specs) of the specs in place.
fn swedish(l: &Layer, rules: &RoadRules, prm: &Prm, out: &mut [Option<Sp>], widths_only: bool) {
    let r = l.rules(rules);
    for (j, sp) in out.iter_mut().enumerate().filter(|&(j, _)| l.sweden[j]) {
        if let Some(sp) = sp {
            let tag = l.se_tag[j].then(|| (l.se_kind[j], l.se_tok[j]));
            sp.swedish(&r, l.mapped(j), Swedish { tag, aisle: l.aisle[j], town_kmh: prm.se_town_kmh, widths_only });
        }
    }
}

/// roads.dual_carriageways on the specs in place: per feature what it changed (dual::Change). both: the built-up land on
/// both sides of a road (missing: it is), for the divided primaries' last step; None: without it.
fn pair(l: &Layer, rules: Rules, prm: &Prm, specs: &mut [Option<Sp>], european: bool, left_hand: bool,
        both: Option<&HashMap<usize, bool>>) -> Vec<u8> {
    let mut changed = vec![0u8; l.n];
    let Some(names) = l.name.as_ref() else { return changed };
    let dual = dual::Dual { rules, beside: prm.beside, left_hand, revamped: prm.revamped };
    let road = |i: usize| dual::Road {
        name: names[i], generated: l.gen[i] > 0, strict: european && l.eu_country[i], mapped: l.mapped(i),
        both_sides: both.and_then(|b| b.get(&i)).copied().unwrap_or(true),
    };
    let pairs = dual.pair(specs, &road, |i| {
        let (a, b) = l.all_pts(i);
        (a..b).map(|k| l.pt(k))
    });
    for p in &pairs {
        changed[p.road] = p.change as u8;
    }
    if both.is_some() {
        dual.one_sided(specs, &pairs, &road);
    }
    changed
}

/// The spec columns handed back (roads._specs_of makes the Spec tuples).
fn spec_cols<'py>(py: Python<'py>, d: &Bound<'py, PyDict>, specs: &[Option<Sp>], names: &[String]) -> PyResult<()> {
    let n = specs.len();
    macro_rules! put {
        ($k:expr, $t:ty, $f:expr, $dflt:expr) => {{
            let v: Vec<$t> = specs.iter().map(|s| s.as_ref().map($f).unwrap_or($dflt)).collect();
            d.set_item($k, v.into_pyarray(py))?;
        }};
    }
    put!("present", bool, |_s: &Sp| true, false);
    put!("width", f64, |s: &Sp| s.width, f64::NAN);
    put!("w32", bool, |s: &Sp| s.w32, false);
    put!("kind", i8, |s: &Sp| s.kind, -1);
    put!("urban", bool, |s: &Sp| s.urban, false);
    put!("cls", i32, |s: &Sp| s.cls as i32, -1);
    put!("oneway", bool, |s: &Sp| s.oneway, false);
    put!("dir", i64, |s: &Sp| s.dir, 0);
    put!("kmh", f64, |s: &Sp| s.kmh.unwrap_or(f64::NAN), f64::NAN);
    put!("gap", f64, |s: &Sp| s.gap.unwrap_or(f64::NAN), f64::NAN);
    put!("median", f64, |s: &Sp| s.median.unwrap_or(f64::NAN), f64::NAN);
    put!("lanes", i64, |s: &Sp| s.lanes.unwrap_or(-1), -1);
    put!("surf", i32, |s: &Sp| s.surf, -1);
    put!("link", bool, |s: &Sp| s.link, false);
    put!("sides", i8, |s: &Sp| s.sides, -1);
    put!("parking", bool, |s: &Sp| s.parking, false);
    put!("mountain", bool, |s: &Sp| s.mountain, false);
    let _ = (n, names);
    Ok(())
}

/// The base spec of a bridge or tunnel (Base::structure). deck: a bridge's, not a tunnel's.
fn base_bridge(l: &Layer, rules: &RoadRules, i: usize, lanes: Option<i64>, deck: bool) -> (Sp, bool) {
    let room = deck.then(|| l.deck_room.as_ref().map_or(f64::INFINITY, |r| r[i]));
    l.base(i, lanes).structure(&l.rules(rules), room)
}

type Geom<'py> = (PyReadonlyArray2<'py, f64>, PyReadonlyArray1<'py, i64>, PyReadonlyArray1<'py, i64>,
                  PyReadonlyArray1<'py, i64>);

fn built_of(b: &[bool]) -> PyResult<[bool; 4]> {
    if b.len() != 4 {
        return Err(PyValueError::new_err("spec kernels: a built flag per kind"));
    }
    Ok([b[0], b[1], b[2], b[3]])
}

#[pymethods]
impl RoadRules {
    /// names: STYLE's classes in order; tab (len(names), 12): width, oneway width, lane width, urban arterial, edge
    /// strip (NaN: none), then 0 / 1 in HIGHWAYS, PARKING_CLASSES, DUAL_CLASSES, MOUNTAIN_CLASSES, REGIONAL_CLASSES,
    /// SE_GRAVEL_CLASSES, SE_NO_STRIPS; other_w: STYLE["unknown"]'s width; prm: the scalars by name; link_m: LINK_M.
    #[new]
    fn new(names: Vec<String>, tab: PyReadonlyArray2<'_, f64>, other_w: f64, prm: HashMap<String, f64>,
           link_m: Vec<(i64, f64)>) -> PyResult<RoadRules> {
        let t = tab.as_array();
        if t.nrows() != names.len() || t.ncols() != 12 {
            return Err(PyValueError::new_err("RoadRules: a row of 12 per class"));
        }
        let mut rows = Vec::with_capacity(names.len());
        for (c, nm) in names.iter().enumerate() {
            let b = |k: usize| t[[c, k]] != 0.0;
            let mut fl = 0u32;
            for (k, f) in [(5, F_HW), (6, F_PARK), (7, F_DUAL), (8, F_MTN), (9, F_REG), (10, F_SEG), (11, F_SENS)] {
                if b(k) {
                    fl |= f;
                }
            }
            fl |= named_flags(nm);
            rows.push(ClassRow { w: t[[c, 0]], ow: t[[c, 1]], lw: t[[c, 2]], ua: t[[c, 3]], es: t[[c, 4]], flags: fl });
        }
        let g = |k: &str| prm_get(&prm, k);
        let rules = WidthRules {
            index: names.iter().enumerate().map(|(k, v)| (v.clone(), k)).collect(), rows,
            other: ClassRow { w: other_w, ow: f64::NAN, lw: f64::NAN, ua: f64::NAN, es: f64::NAN, flags: 0 },
            lane_w_default: g("LANE_W_DEFAULT")?, link_shoulder: g("LINK_SHOULDER_M")?, link_lane: g("LINK_LANE_M")?,
            link_m, shoulder: g("SHOULDER_M")?, shoulder_wide: g("SHOULDER_WIDE_M")?,
            shoulder_wide_lanes: g("SHOULDER_WIDE_LANES")?, parking: g("PARKING_M")?,
            deck_oneway: prm.get("ONEWAY_DECK_M").copied().unwrap_or(0.0),
            deck_tertiary: prm.get("ONEWAY_DECK_TERTIARY_M").copied().unwrap_or(0.0),
            motorway_rural: g("MOTORWAY_RURAL_M")?, edge_strip: g("EDGE_STRIP_M")?, ring_lane: g("RING_LANE_M")?,
            ring_extra_lane: g("RING_EXTRA_LANE_M")?, ring_small_r: g("RING_SMALL_R_M")?,
            ring_small_per: g("RING_SMALL_PER_M")?, ring_small_max: g("RING_SMALL_MAX_M")?,
            dual_min_median: g("DUAL_MIN_MEDIAN_M")?, dual_min_w: g("DUAL_MIN_W")?, urban_median: g("URBAN_MEDIAN_M")?,
            urban_median_gap: g("URBAN_MEDIAN_GAP_M")?, urban_dual_max_w: g("URBAN_DUAL_MAX_W")?,
            ramp_deg: g("RAMP_JOIN_DEG")?,
        };
        Ok(RoadRules { names, rules })
    }

    /// roads.carriageway: (width, whether it is rule_width itself).
    #[pyo3(signature = (cls, built, urban, rule_width, oneway, lanes, link))]
    #[allow(clippy::too_many_arguments)]
    fn carriageway(&self, cls: &str, built: bool, urban: bool, rule_width: Option<f64>, oneway: bool,
                   lanes: Option<f64>, link: bool) -> (f64, bool) {
        self.cw(self.class_of(cls), built, urban, rule_width, oneway, lanes, link)
    }

    /// roads.ring_width.
    #[pyo3(signature = (lanes, radius))]
    fn ring_width(&self, lanes: Option<f64>, radius: Option<f64>) -> f64 {
        self.ring_w(lanes, radius)
    }

    /// roads.dual_cap.
    #[pyo3(signature = (gap, w, lanes, other))]
    fn dual_cap(&self, gap: f64, w: f64, lanes: Option<f64>, other: Option<f64>) -> f64 {
        self.cap(gap, w, lanes, other)
    }

    /// roads.switchbacks of a lon/lat polyline (k, 2).
    fn switchbacks(&self, ll: PyReadonlyArray2<'_, f64>, span: f64, turn: f64) -> usize {
        let a = ll.as_array();
        let pts: Vec<P> = (0..a.nrows()).map(|k| [a[[k, 0]], a[[k, 1]]]).collect();
        switchbacks(&pts, span, turn)
    }

    /// roads._ramp_junction of a layer (cols: roads._spec_inputs').
    fn ramp_junction<'py>(&self, py: Python<'py>, geo: Geom<'py>, cols: Bound<'py, PyDict>, built: Vec<bool>)
                          -> PyResult<Bound<'py, PyArray1<bool>>> {
        let l = Layer::new(geo.0.as_array(), &geo.1, &geo.2, &geo.3, &cols, built_of(&built)?)?;
        Ok(ramp_junction(&l, self).into_pyarray(py))
    }

    /// roads._road_specs up to the opt-in French / European passes, for a layer: geo (lonlat, coord_off, ring_off,
    /// part_off); cols: roads._spec_inputs; raw ranges (off, (m, 2)) for the off-ground test; flow_fn() -> the lane
    /// flow (asked once, when a road needs it); regional_fn() -> regional_unpaved's classes (likewise); urban_fn(lat,
    /// lon) -> bool (None: rural everywhere); prm: roads._spec_prm. Returns a dict of columns (spec_cols, "towns",
    /// "frontage" (n, 2), NaN where not asked).
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (geo, cols, built, raw_off, raw_rng, flow_fn, regional_fn, urban_fn, prm, european, left_hand,
                        region_tab=None))]
    fn road_specs<'py>(&self, py: Python<'py>, geo: Geom<'py>, cols: Bound<'py, PyDict>, built: Vec<bool>,
                       raw_off: PyReadonlyArray1<'py, i64>, raw_rng: PyReadonlyArray2<'py, f64>,
                       flow_fn: Bound<'py, PyAny>, regional_fn: Bound<'py, PyAny>, urban_fn: Option<Bound<'py, PyAny>>,
                       prm: HashMap<String, f64>, european: bool, left_hand: bool,
                       region_tab: Option<numpy::PyReadonlyArray3<'py, f64>>) -> PyResult<Bound<'py, PyDict>> {
        let prm = Prm::new(&prm)?;
        let rtab = match region_tab {
            Some(t) => {
                let a = t.as_array();
                if a.shape()[2] != 5 {
                    return Err(PyValueError::new_err("road_specs: region_tab (regions, classes, 5)"));
                }
                Some(RegionTab { r: a.shape()[0], c: a.shape()[1], v: a.iter().copied().collect() })
            }
            None => None,
        };
        let l = Layer::new(geo.0.as_array(), &geo.1, &geo.2, &geo.3, &cols, built_of(&built)?)?;
        let n = l.n;
        let (ro, rr) = (raw_off.as_array(), raw_rng.as_array());
        if ro.len() != n + 1 {
            return Err(PyValueError::new_err("road_specs: raw ranges per feature"));
        }
        // the roads drawn on the ground at all
        let mut idx = Vec::new();
        for i in 0..n {
            if !l.elig[i] {
                continue;
            }
            let (a, b) = (ro[i] as usize, ro[i + 1] as usize);
            if b > a {
                let mut s = 0.0f64;
                for r in a..b {
                    s += rr[[r, 1]] - rr[[r, 0]];
                }
                if s > 1.0 - prm.min_part {
                    continue;
                }
            }
            idx.push(i);
        }
        let lanes = lane_counts(&l, self, &idx, &flow_fn)?;
        let mut regional = vec![false; n];
        if idx.iter().any(|&i| l.reg_pre[i] && self.has(l.cls[i] as usize, F_REG)) {
            let got: Vec<String> = regional_fn.call0()?.extract()?;
            let set: Vec<usize> = got.iter().map(|c| self.class_of(c)).collect();
            for &i in &idx {
                regional[i] = l.reg_pre[i] && set.contains(&(l.cls[i] as usize));
            }
        }
        let mut out: Vec<Option<Sp>> = vec![None; n];
        let r = l.rules(self);
        // the spec of feature i with this surface, in town or not
        let ground = |i: usize, base: Base, urban: bool| {
            let mut sp = base.ground(&r, urban, (rtab.as_ref(), l.region.as_ref().map_or(0, |v| v[i])));
            sp.kmh = passes::speed(l.has_k[i].then(|| l.kv[i]), l.osm_ms[i]);
            sp.gap = l.ncon.as_ref().and_then(|v| passes::junction_gap(v[i], l.lens[i]));
            sp
        };
        let mut asks: Vec<(usize, Base)> = Vec::new();
        for (t, &i) in idx.iter().enumerate() {
            let mut base = l.base(i, lanes[t]);
            if urban_fn.is_some() && l.built(base.kind) && l.ends(i).is_some() {
                asks.push((i, base));
                continue;
            }
            if regional[i] {
                base.kind = GRAVEL;
            }
            out[i] = Some(ground(i, base, false));
        }
        let mut frontage = vec![[f64::NAN; 2]; n];
        let mut developed_both: HashMap<usize, bool> = HashMap::new();
        if !asks.is_empty() {
            let urban_fn = urban_fn.unwrap();
            let lines: Vec<(usize, usize)> = asks.iter().map(|q| l.all_pts(q.0)).collect();
            // (a motorway's or trunk road's built-up land further out, URBAN_HIGHWAY_BESIDE_M: WorldCover's built-up
            // fringe of a wide rural freeway's own pavement reached the 30 m probes, I-25 at the Colorado / Wyoming line,
            // wyo-backroads' PR #1117)
            let highway: Vec<bool> = asks.iter().map(|q| self.has(q.1.cls, F_MOTORWAY | F_TRUNK)).collect();
            let probes = py.detach(|| {
                let (mut probes, mut ll) = (town::Probes::default(), Vec::new());
                for (&(a, b), &highway) in lines.iter().zip(&highway) {
                    ll.clear();
                    ll.extend((a..b).map(|k| l.pt(k)));
                    probes.road(&prm.town, &ll, highway)?;
                }
                probes.sides(&prm.town, european)?;
                Ok(probes)
            }).map_err(|e: &str| PyValueError::new_err(format!("road_specs: {e}")))?;
            let lat: Vec<f64> = probes.points.iter().map(|p| p[1]).collect();
            let lon: Vec<f64> = probes.points.iter().map(|p| p[0]).collect();
            let got = urban_fn.call1((lat.into_pyarray(py), lon.into_pyarray(py)))?;
            let ua: PyReadonlyArray1<bool> = got.extract()?;
            let u_all = ua.as_array().to_vec();
            let votes = probes.votes(&prm.town, &u_all)
                .map_err(|e| PyValueError::new_err(format!("road_specs: urban_fn: {e}")))?;
            for ((i, mut base), vote) in asks.into_iter().zip(votes) {
                if let Some(edge) = vote.edge {
                    frontage[i] = edge;
                }
                developed_both.insert(i, vote.both);
                // (a village's or subdivision's street: built-up land beside it, roads.REGIONAL_BESIDE_SHARE; a
                // service road keeps the rule: a farm driveway runs through its farmyard's built-up land)
                if regional[i] && !vote.urban && !(vote.street && !self.has(base.cls, F_SERVICE)) {
                    base.kind = GRAVEL;
                }
                out[i] = Some(ground(i, base, vote.urban));
            }
        }
        let towns: Vec<bool> = out.iter().map(|s| s.as_ref().is_some_and(|s| s.urban)).collect();
        let out = py.detach(|| {
            let mut out = out;
            swedish(&l, self, &prm, &mut out, false);
            for i in (0..n).filter(|&i| l.ring[i]) {
                if let Some(sp) = out[i].as_mut() {
                    sp.ring(&r, l.mapped(i), Some(l.radius[i]).filter(|v| !v.is_nan()));
                }
            }
            pair(&l, r, &prm, &mut out, european, left_hand, Some(&developed_both));
            let links = passes::rural_connectors(self, n, |i| out[i].as_ref(), |i| l.ends(i), |i| l.lens[i],
                                                 2.0 * prm.town.beside_m);
            for i in links {
                out[i].as_mut().unwrap().rural(&r, l.mapped(i));
            }
            let bends = Bends { winding: prm.bends.winding.filter(|_| rtab.is_some()), ..prm.bends };
            for (i, sp) in out.iter_mut().enumerate() {
                let Some(sp) = sp else { continue };
                sp.sidewalks(&r, l.sides[i]);
                let cap = rtab.as_ref().map_or(f64::NAN, |t| t.get(l.region.as_ref().map_or(0, |v| v[i]), sp.cls, 4));
                sp.bends(&r, &bends, l.mapped_w(i), cap, || l.first_line(i));
            }
            out
        });
        let d = PyDict::new(py);
        spec_cols(py, &d, &out, &self.names)?;
        d.set_item("towns", towns.into_pyarray(py))?;
        let fl: Vec<f64> = frontage.iter().flat_map(|v| v.iter().copied()).collect();
        d.set_item("frontage", numpy::ndarray::Array2::from_shape_vec((n, 2), fl).unwrap().into_pyarray(py))?;
        Ok(d)
    }

    /// roads._bridge_specs' specs for a layer: want (n,) the features with a range of that kind; gmed / gdir: the
    /// ground specs' median (NaN: none or 0) and dir.
    #[allow(clippy::too_many_arguments)]
    fn bridge_specs<'py>(&self, py: Python<'py>, geo: Geom<'py>, cols: Bound<'py, PyDict>, built: Vec<bool>,
                         want: PyReadonlyArray1<'py, bool>, gmed: PyReadonlyArray1<'py, f64>,
                         gdir: PyReadonlyArray1<'py, i64>, flow_fn: Bound<'py, PyAny>, prm: HashMap<String, f64>)
                         -> PyResult<Bound<'py, PyDict>> {
        let deck = prm.get("TUNNEL").copied().unwrap_or(0.0) == 0.0;
        let prm = Prm::new(&prm)?;
        let l = Layer::new(geo.0.as_array(), &geo.1, &geo.2, &geo.3, &cols, built_of(&built)?)?;
        let n = l.n;
        let (want, gmed, gdir) = (want.as_array(), gmed.as_array(), gdir.as_array());
        if want.len() != n || gmed.len() != n || gdir.len() != n {
            return Err(PyValueError::new_err("bridge_specs: a value per feature"));
        }
        let ground_w: Option<Vec<f64>> = opt_col(&cols, "ground_w", n)?;
        let idx: Vec<usize> = (0..n).filter(|&i| l.elig[i] && want[i]).collect();
        let lanes = lane_counts(&l, self, &idx, &flow_fn)?;
        let mut out: Vec<Option<Sp>> = vec![None; n];
        let mut free = vec![false; n];
        for (t, &i) in idx.iter().enumerate() {
            let (sp, f) = base_bridge(&l, self, i, lanes[t], deck);
            out[i] = Some(sp);
            free[i] = f;
        }
        swedish(&l, self, &prm, &mut out, true);
        for i in 0..n {
            let Some(sp) = out[i].as_mut() else { continue };
            if !gmed[i].is_nan() {
                let ground_w = ground_w.as_ref().map_or(f64::NAN, |g| g[i]);
                sp.divided(&l.rules(self), free[i], gmed[i], gdir[i], ground_w);
            }
        }
        let d = PyDict::new(py);
        spec_cols(py, &d, &out, &self.names)?;
        Ok(d)
    }

    /// roads.width_repair (the road revamp plan's section 2.2 WIDTH repair, its upper side): whether each mapped width
    /// vals[k] of feature feat[k] is no carriageway but a right-of-way / platform: wider than `factor` times its lanes'
    /// width (class lane width, LANE_W_DEFAULT without; a two-way road two lanes at least) and a SHOULDER_M each side.
    /// cls: STYLE class index (-1: not a road of STYLE: never); lanes: the map's count (-1: none); a motorway / trunk
    /// without one has two, a link one (one-way) or two, any other road without a count is not tested (its count is
    /// unknown: a wide multi-lane street keeps its mapped width). NaN / inf values: false. MA Route 2's 30.5 m (a 100 ft
    /// right-of-way) on a two-lane rural trunk (GitHub #901).
    #[allow(clippy::too_many_arguments)]
    fn width_rejects<'py>(&self, py: Python<'py>, cls: PyReadonlyArray1<'py, i32>, oneway: PyReadonlyArray1<'py, bool>,
                          link: PyReadonlyArray1<'py, bool>, lanes: PyReadonlyArray1<'py, i64>,
                          feat: PyReadonlyArray1<'py, i64>, vals: PyReadonlyArray1<'py, f64>, factor: f64)
                          -> PyResult<Bound<'py, PyArray1<bool>>> {
        let (cls, oneway, link, lanes) = (cls.as_array(), oneway.as_array(), link.as_array(), lanes.as_array());
        let (feat, vals) = (feat.as_array(), vals.as_array());
        let n = cls.len();
        if oneway.len() != n || link.len() != n || lanes.len() != n || feat.len() != vals.len() {
            return Err(PyValueError::new_err("width_rejects: one class, oneway, link and lane count per feature, \
                                              a feature per value"));
        }
        let mut out = vec![false; vals.len()];
        for (k, o) in out.iter_mut().enumerate() {
            let (i, v) = (feat[k], vals[k]);
            if i < 0 || (i as usize) >= n || !v.is_finite() {
                continue;
            }
            let i = i as usize;
            if cls[i] < 0 {
                continue;
            }
            let c = cls[i] as usize;
            let given = (lanes[i] > 0).then(|| lanes[i]);
            *o = self.widest(c, given, oneway[i], link[i], factor).is_some_and(|w| v > w);
        }
        Ok(out.into_pyarray(py))
    }

    /// roads._structure_width of features idx (NaN: None); deck (n,): the features the map gives a bridge (deck_least).
    fn structure_widths<'py>(&self, py: Python<'py>, geo: Geom<'py>, cols: Bound<'py, PyDict>, built: Vec<bool>,
                             deck: PyReadonlyArray1<'py, bool>, idx: PyReadonlyArray1<'py, i64>, flow_fn: Bound<'py, PyAny>)
                             -> PyResult<Bound<'py, PyArray1<f64>>> {
        let l = Layer::new(geo.0.as_array(), &geo.1, &geo.2, &geo.3, &cols, built_of(&built)?)?;
        let idx: Vec<usize> = idx.as_array().iter().map(|&v| v as usize).collect();
        let deck = deck.as_array();
        if deck.len() != l.n || idx.iter().any(|&i| i >= l.n) {
            return Err(PyValueError::new_err("structure_widths: a feature out of range"));
        }
        let elig: Vec<usize> = idx.iter().copied().filter(|&i| l.elig[i]).collect();
        let lanes = lane_counts(&l, self, &elig, &flow_fn)?;
        let mut w = HashMap::new();
        for (t, &i) in elig.iter().enumerate() {
            w.insert(i, base_bridge(&l, self, i, lanes[t], deck[i]).0.width);
        }
        Ok(idx.iter().map(|i| w.get(i).copied().unwrap_or(f64::NAN)).collect::<Vec<f64>>().into_pyarray(py))
    }

    /// dual_carriageways on given specs (the Python's public entry: traffic.py, tests): spec columns in (present,
    /// width, kind, urban, cls, oneway, lanes, link, parking, median: as spec_cols'), the changed ones out: (changed,
    /// oneway, dir, width (NaN: kept), median).
    #[allow(clippy::too_many_arguments)]
    fn dual_carriageways<'py>(&self, py: Python<'py>, geo: Geom<'py>, cols: Bound<'py, PyDict>, built: Vec<bool>,
                              specs: Bound<'py, PyDict>, prm: HashMap<String, f64>, european: bool, left_hand: bool)
                              -> PyResult<Bound<'py, PyDict>> {
        let prm = Prm::new(&prm)?;
        let l = Layer::new(geo.0.as_array(), &geo.1, &geo.2, &geo.3, &cols, built_of(&built)?)?;
        let n = l.n;
        let pres: Vec<bool> = col(&specs, "present", n)?;
        let width: Vec<f64> = col(&specs, "width", n)?;
        let kind: Vec<i8> = col(&specs, "kind", n)?;
        let urban: Vec<bool> = col(&specs, "urban", n)?;
        let cls: Vec<i32> = col(&specs, "cls", n)?;
        let oneway: Vec<bool> = col(&specs, "oneway", n)?;
        let lanes: Vec<i64> = col(&specs, "lanes", n)?;
        let link: Vec<bool> = col(&specs, "link", n)?;
        let parking: Vec<bool> = col(&specs, "parking", n)?;
        let median: Vec<f64> = col(&specs, "median", n)?;
        let dir: Vec<i64> = col(&specs, "dir", n)?;
        let mut sp: Vec<Option<Sp>> = (0..n).map(|i| if !pres[i] { None } else {
            Some(Sp { width: width[i], w32: false, kind: kind[i], urban: urban[i],
                      cls: if cls[i] < 0 { self.rows.len() } else { cls[i] as usize }, oneway: oneway[i], dir: dir[i],
                      kmh: None, gap: None, median: if median[i].is_nan() { None } else { Some(median[i]) },
                      lanes: if lanes[i] < 0 { None } else { Some(lanes[i]) }, surf: -1, link: link[i], sides: -1,
                      parking: parking[i], mountain: false })
        }).collect();
        // (w32 marks the widths dual kept: the caller keeps its own object there)
        for s in sp.iter_mut().flatten() {
            s.w32 = true;
        }
        let changed = py.detach(|| pair(&l, l.rules(self), &prm, &mut sp, european, left_hand, None));
        let d = PyDict::new(py);
        d.set_item("changed", changed.into_pyarray(py))?;
        spec_cols(py, &d, &sp, &self.names)?;
        Ok(d)
    }
}

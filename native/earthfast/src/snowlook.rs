//! Snow on the ground photos (winter plan W2, BNE_WINTER; server/snowcover.py is the glue): the block's base photo and
//! every far tile take the same snow term, after their roads and rock, from
//!   - a band table per forcing cell (the snow state the W1 kernel or a debug preset gives: up to 8 rows of (band
//!     elevation m, cover 0..8, depth bin 0..6, age 0..3) per table, linear in elevation between rows), blended
//!     between the four nearest cell centres by the texel's lat / lon;
//!   - the texel's geodetic height (the texture's height grid, frame z, plus the frame's curvature drop at that point)
//!     raised on slopes facing the pole and lowered on slopes facing the sun (ASPECT_M: the white line is lower on the
//!     shaded side), so the snow line is cut by our DEM, not by the weather grid;
//!   - permanent snow above a climatic snowline (snow_ela: by latitude, only where the Koppen map has a polar / alpine
//!     class near the point), in any season;
//!   - nothing on steep ground (STEEP: rock shows), the photo's dark texels (tree crowns, their shadows) keeping most of
//!     their colour (the forest's darker speckle), texels already snow-white left as they are (snowy imagery is not
//!     whitened twice), and partial cover broken into world-anchored patches finer than the texel can show faded out.
//!
//! The cover is evaluated on a coarse grid (about COARSE_M a node) and interpolated; the patch noise and the blend are
//! per texel. Pure: f64 / f32 arithmetic and the crate's deterministic maths only (no platform libm), the same bits on
//! every platform. Off (no SnowLook made) the photos are untouched.

use numpy::ndarray::{s, Array2, Array3, ArrayView2, ArrayView3};
use numpy::{IntoPyArray, PyArray1, PyArray2, PyArray3, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::dm::Dm;

mod check;
mod sheet;
pub use sheet::{near_ice_points, NEAR_ICE_ABI};
pub use check::{snow_water_grids, snowlook_selftest};

/// SnowLook's interface as snowcover.py calls it (fast.SNOWLOOK_ABI; the lake ice branch built more than one 713): 4: its
/// last argument, the ground a lake's woods are told by, is the heights themselves; snow_lakes_in has four answers.
pub const ABI: u32 = 4;

pub const ROWS: usize = 8;          // band rows per table at most (W2's tables)
/// The local weather S1 tables (snowfield.rs, BNE_LOCAL_WEATHER=snowfield): rows on the absolute 150 m grid where
/// the cell has ground, at most this many, each (z m, cover facing the pole 0..8, its depth bin, cover facing the
/// equator, its depth bin, age class, the share of the small and of the wide lakes there frozen 0..8: snowice.rs)
pub const S1_ROWS: usize = 40;
pub const S1_COLS: usize = 8;
/// m: an S1 table's weight fades to nothing this far beyond its first and last rows (its cell's relief: a table
/// never claims snow where its cell has no ground, PLAN_FINAL S-2)
const S1_FADE_M: f64 = 150.0;
/// The slope's shade (snowlook's -(gradient toward the pole) / |n|, the sine of its tilt toward the pole) of the
/// kernel's pole / equator runs (snow.rs radiation_index: a 25-degree slope): sin 25 deg
const S1_SHADE_FULL: f64 = 0.4226;
pub const ROAD_CLASSES: usize = 5;  // plow classes P0..P4: the share of the ground's cover a road keeps, 0..8 ...
pub const ROAD_ZONES: usize = 3;    // ... per zone (W3, snowroad.rs: lanes, wheel tracks, edge)
pub const ROAD_SLOTS: usize = ROAD_CLASSES * ROAD_ZONES; // a road mask texel 1 + zone * 5 + class
/// ... and then the share of still water frozen and snow-covered (lake ice), 0..8: a small lake's and a wide one's
const ICE_SLOT: usize = ROAD_SLOTS;
const ICE_WIDE: usize = ROAD_SLOTS + 1;
const RD: usize = ROAD_SLOTS + 2;
/// A table's counts as snowcover.py packs them: its rows, its road shares, its one lake ice (the W2 tables': the same
/// for every lake; an S1 table's is in its rows, and here is 1 where the satellite maps have a lake in its cell:
/// wide_ice)
const COUNTS: usize = 1 + ROAD_SLOTS + 1;
/// The wide lakes: the water share of 3 x 3 cells (about 1.3 km) from which a lake's ice is the wide lakes' [guess]. JRC's
/// share is 0.96 to 0.98 on open water (Lake Superior, Gull Lake), never 1. The greatest within WIDE_NEAR cells of a texel
/// counts, through water (WaterShare::fade): a wide lake's shore is the lake's, never a rim of the small lakes' ice round
/// water the satellite maps see open. In snowcover.LOOK_VERSION.
const WIDE_LAKE: (f64, f64) = (0.8, 0.92);
/// The first cell whose 3 x 3 are all water is the second past the one the shore cuts.
const WIDE_NEAR: usize = 2;
/// A wide lake's narrow ends and arms: this many cells on from it (2.7 km north to south) through cells with at least this
/// share of water, and the cell past them its shore cuts (WaterShare::arms). A river of the usual 200 m never has it.
const ARM_CELLS: usize = 6;
const ARM_SHARE: f64 = 0.5;
/// ... and how the wide lakes' ice gives way to the small ones' past it: by this share a cell along the water, cells of (at
/// least) that much of it, from where the first cell that is not wholly the wide one's is down to WIDE_LAKE.0 (a dozen
/// cells): the two may be 8 and 0 eighths frozen, and a lake has no straight cut across it.
const WIDE_FADE: f64 = 0.012;
const FADE_SHARE: f64 = 0.1;
/// Enclosed water: cells that touch no other within a box of at most POND_CELLS a side (3.6 km north to south); a river
/// goes on past any such box (WaterShare::enclosed). Cells of (at least this share) touch. By itself it is a pond; the
/// fuller its fullest cell (at least that share), the more of a link counts as none: a brook to the next pond, the
/// narrows between two lakes. (16 rivers' JRC windows: no more of their cells than at the first level, as thin as JRC
/// sees a stream; twice the ponds.) Ice from PACK_LAKE's share in the fullest cell.
const POND_LEVELS: [(f64, f64); 4] = [(0.04, 0.0), (0.1, 0.6), (0.3, 0.82), (0.5, 0.9)];
const POND_CELLS: usize = 8;
/// ... and a whole lake however narrow it is: water enclosed at one of the first WHOLE_LEVELS of these shares within a box
/// of WHOLE_CELLS a side (28 km north to south), if of its cells with at least WHOLE_WET water enough have at least each of
/// these shares: so many twentieths of them. A lake a few hundred metres wide is mostly full cells (Weissensee: half of them half
/// water), a piece JRC cuts off a river is not (the Cher at Tours: 1 of 15). Its 3 x 3 cells alone, at 0.3 to 0.5 water,
/// had such a lake frozen in one cell and open in the next. (44 rivers' JRC windows: 43.0 to 43.8 % of their water still.)
const WHOLE_LEVELS: usize = 2;
const WHOLE_CELLS: usize = 64;
const WHOLE_WET: f64 = 0.2;
const WHOLE_FULL: [(f64, usize); 2] = [(0.5, 9), (0.8, 3)];
/// How far past its own cell a texel's lake is told from, at most: the blend's next cell, the shore's, a whole lake's box and
/// the cell that ends it. snowcover.py reads exactly these past a texture (WATER_PAD).
pub const REACH: usize = 1 + 1 + WHOLE_CELLS;
/// Water that is none of these (a river; a reservoir longer than that box) is still by the mean of its 3 x 3 cells' over
/// the cells within ALONG_CELLS that have at least ALONG_SHARE of water, as it has, and that such cells there join to it:
/// evenly, not in pieces, and never by the water on the other side of a bank.
const ALONG_CELLS: usize = 3;
const ALONG_SHARE: f64 = 0.5;
/// ... and beside a wide lake or its arm it is a bay of it, whatever its fullest cell has: by the cells of (at least) each
/// of these shares, up to ARM_SHARE. (44 rivers' JRC windows: none turns to ice by it, where a reach of two cells round
/// every wide lake froze the Rhine at Cologne and the Danube at Vienna, whose own wide reaches count as lakes.) Within a box
/// of BAY_CELLS a side (7.1 km north to south): the sounds between a lake's islands are longer than a pond, and black
/// pools in its ice when they are none of it. (104 windows of the pack, 8 to 32: from 20 on reaches of rivers turn to ice,
/// up to 16 hardly a cell of them: 43.9 % of 44 rivers' water still, with 8 43.8.)
const BAY_LEVELS: [f64; 4] = [0.1, 0.2, 0.3, 0.4];
const BAY_CELLS: usize = 16;
const PACK_RES: f64 = 1.0 / 250.0;
/// The same share from which the pack's water is a lake at all (still water: its ice is drawn), and wholly so.
const PACK_LAKE: (f64, f64) = (0.3, 0.5);
/// The cell's own share from which its water can be a lake's at all, and wholly so; and how much greener than blue (G - B,
/// 0..1) the photo of a lake is at most, and where no lake is (pack_water) [guess; round 4's look check].
const LAKE_SOME: (f64, f64) = (0.05, 0.1);
const LAKE_GB: (f64, f64) = (0.03, 0.06);
/// The cells' share from which a texel of an open lake or river is water whatever the photo's colour (apply_core: a pale
/// shallow lake, a glacial one): open water has 0.96 to 0.98. (2.6 million texels of finished photos of the Finger Lakes,
/// Minnesota and Temagami against the heights there: what this alone turns to water is 9,777 level texels and no land.)
const PACK_FULL: (f64, f64) = (0.90, 0.96);
/// Wood in a frozen lake's cells (Ground::wood): the ground at least this much (m) above the lowest within WOOD_LOW_M and
/// not as level as water (WOOD_LEVEL, m between the highest and the lowest of the 3 x 3 heights: a lake above a dam), and
/// the photo greener than red (G - R) and hardly bluer than green (G - B, 0..1), and all that over WOOD_SHARE of the block of
/// texels there (Woods; coarse texels: of the texel itself, by the colour the crown rule reads).
/// Told from heights up to WOOD_NODES apart (less and less, the farther), and from none coarser: there a steep shore's
/// height reaches out over the lake. (Lakes are flat to 0.1 to 0.35 m in the DEM, the woods beside
/// them 3 to 20 m up; ten lakes tuned on, six held out.)
const WOOD_RISE: (f64, f64) = (2.0, 4.0);
const WOOD_LOW_M: f64 = 235.0;
const WOOD_LEVEL: (f64, f64) = (0.4, 1.0);
const WOOD_GR: (f64, f64) = (0.02, 0.04);
const WOOD_GB: (f64, f64) = (-0.045, -0.025);
const WOOD_NODES: (f64, f64) = (60.0, 120.0);
const WOOD_SHARE: (f64, f64) = (0.25, 0.75);
/// A wood's blocks: at most this wide (m), of 8 texels or of 4, and no wider than what a far texture has past its tile's edge
/// (imagery.gutter: 8 texels, 4 at 128 px; so that edge cuts none); coarser texels need none, the crown rule's colour is the
/// mean of 5 x 5.
const WOOD_BLOCK_M: f64 = 40.0;
const WOOD_BLOCKS: [usize; 2] = [8, 4];
/// ... and how far a terrain block's photo moves at a time (m), the least of heightmap.GRID_BY_M.
const WOOD_MOVE_M: f64 = 128.0;
/// How white a lake is by its share frozen (snowice.rs: 2, 4, 6, 8 eighths from 2, 5, 10 and 15 cm of ice): a smooth
/// step from 0 to this. The share is a thickness, not an area: from 10 cm the lake is closed and carries the snow
/// that lies beside it (winter Sentinel-2: Gull Lake, Lake Sils as white as the fields); thinner ice stays darker.
const ICE_WHITE: f64 = 0.9;
/// How far into its cell the wide lakes' ice of a cell without a lake on the maps gives way to its neighbour's that has
/// one (wide_ice): not at all from this ratio of their weights up (a sixth of a cell past the edge), wholly at 0.
const LAKE_NEXT: f64 = 0.5;
/// A road's snow by zone (lanes, wheel tracks, edge): older than the ground's (age classes added: traffic's grime;
/// packed grey lanes, brown-grey tracks, the edge's thrown snow a little grey) and the tracks a touch darker still
/// (W3; Minneapolis / Montreal winter street photos: packed residential streets grey-white, their tracks brown)
const ROAD_AGE: [f64; ROAD_ZONES] = [1.5, 3.0, 0.8];
const ROAD_DIM: [f64; ROAD_ZONES] = [1.0, 0.88, 1.0];
pub const N_PARAMS: usize = 88;
const NO_ELA: f64 = 1.0e9;

/// The constants snowcover.py passes (snowcover.PARAMS, in this order; a few slots kept for their place: canopy_sat,
/// canopy_sat_floor, winter_dark, read no more since the evergreen share decides a crown's look).
#[derive(Clone, Copy, Debug)]
#[allow(dead_code)]
pub struct SnowParams {
    aspect_m: f64,              // m the line moves on a slope facing the pole (up) / the sun (down), at shade 1
    steep_tan: (f64, f64),      // slope (tan) where snow starts to slide off, and where none holds
    perm_band: (f64, f64),      // m below / above the climatic snowline over which permanent snow fades in
    patch_m: (f64, f64),        // patch noise scales (m): grass tips, drifts
    patch_w: f64,               // weight of the first scale (the second: 1 - it)
    soft: f64,                  // the patch edge's width in cover units
    gain: f64,                  // cover -> patch threshold: a = (cover * gain - bias - noise) / soft + 0.5
    bias: f64,
    canopy_v: (f64, f64),       // photo value (max channel) below which a green texel is canopy (fully at v0)
    canopy_keep: f64,           // share of its colour a canopy texel keeps under full cover
    canopy_rel: (f64, f64),     // ... or its value against the local mean below which it is (a darker stand)
    canopy_green: (f64, f64),   // green over red (G - R, 0..1) from which a dark texel is a crown, not shade
    canopy_r_m: f64,            // m: the local mean's radius
    canopy_gb: (f64, f64),      // green against blue (G - B): bluer than this is shade or water, not a crown
    canopy_pct: (f64, f64),     // the ground's reference value: at least this share of the texture's this percentile
    water_v: (f64, f64),        // a flat, dark, blue texel is open water (the photo's own: no snow on it, W6 ices it)
    water_slope: (f64, f64),    // ... flat: slope (tan) below which
    canopy_sat: (f64, f64),     // saturation from which a crown keeps all of canopy_keep (a bare, grey crown less) ...
    canopy_sat_floor: f64,      // ... at least this share of it
    treeline_band: f64,         // m: crowns fade out over this band about the climatic treeline (none above it)
    struct_keep: f64,           // share of its colour a textured texel keeps (a town's streets, roofs, yards' trees
                                // and their shadows at 10 m; a forest), where the texel is coarse enough to say
    struct_cv: (f64, f64),      // the texture: the value's coefficient of variation in a 5 x 5 texel window
    struct_texel: (f64, f64),   // m a texel over which the window rules fade in (finer: the photo's own detail)
    winter_dark: f64,           // a kept crown or textured texel darker by this share under full cover (low sun)
    rock_rel: (f64, f64),       // on steep ground a texel this much darker than the ground round it is bare rock
    lake_frac: (f64, f64),      // share of water round a water texel from which it is still water (a lake, not a river)
    lake_r_m: f64,              // m: the radius of that share
    sea_h: (f64, f64),          // m: water below this geodetic height is the sea (it stays open)
    flat: (f64, f64),           // the DEM's water: geodetic height steps (per m) between grid nodes below which the
                                // ground is a water surface (the DEMs' hydro-flattened lakes and rivers) ...
    flat_v: (f64, f64),         // ... where the photo there is no brighter than this (value) ...
    flat_cv: (f64, f64),        // ... and smooth (its window's coefficient of variation, coarse texels)
    montane: (f64, f64, f64),   // m: mid-latitude crowns are evergreen from this height to this one (spruce, fir,
                                // pine forests of the mountains), at most this share
    bare: [f64; 3],             // a leafless crown's colour over snow (sRGB): trunks, twigs and their shadows
    bare_k: f64,                // ... its share of a deciduous crown's texel under full cover (the rest: the snow seen
                                // through)
    ever_dark: f64,             // an evergreen crown darker by this share under full cover (low winter sun)
    open_dark: f64,             // open water darker by this share under full cover (the winter sky it mirrors)
    white_v: (f64, f64),        // photo value above which a neutral texel counts as snow already
    white_sat: f64,             // ... at most this saturation
    shade: (f64, f64, f64),     // the snow's brightness: base + gain * photo luminance, at most max
    colour: [[f64; 3]; 4],      // the snow's colour (sRGB) by age: fresh, settled, old, dirty
    opacity: [f64; 7],          // the snow's opacity by depth bin D0..D6 (a dusting lets the ground show)
    coarse_m: f64,              // m between the cover's grid nodes (at least one texel)
    coarse_max: f64,            // nodes a side at most
    perm_depth: f64,            // depth bin and age of permanent snow
    perm_age: f64,
}

impl SnowParams {
    pub fn from_slice(p: &[f64]) -> PyResult<SnowParams> {
        if p.len() != N_PARAMS {
            return Err(PyValueError::new_err(format!("snow params: {} values, expected {}", p.len(), N_PARAMS)));
        }
        let c = |i: usize| [p[i], p[i + 1], p[i + 2]];
        Ok(SnowParams {
            aspect_m: p[0], steep_tan: (p[1], p[2]), perm_band: (p[3], p[4]), patch_m: (p[5], p[6]), patch_w: p[7],
            soft: p[8].max(1e-6), gain: p[9], bias: p[10], canopy_v: (p[11], p[12]), canopy_keep: p[13],
            white_v: (p[14], p[15]), white_sat: p[16], shade: (p[17], p[18], p[19]),
            colour: [c(20), c(23), c(26), c(29)],
            opacity: [p[32], p[33], p[34], p[35], p[36], p[37], p[38]],
            coarse_m: p[39], coarse_max: p[40].max(2.0), perm_depth: p[41], perm_age: p[42],
            canopy_rel: (p[43], p[44]), canopy_green: (p[45], p[46]), canopy_r_m: p[47],
            canopy_gb: (p[48], p[49]), canopy_pct: (p[50], p[51]), water_v: (p[52], p[53]),
            water_slope: (p[54], p[55]), canopy_sat: (p[56], p[57]), canopy_sat_floor: p[58],
            treeline_band: p[59], struct_keep: p[60], struct_cv: (p[61], p[62]), struct_texel: (p[63], p[64]),
            winter_dark: p[65], rock_rel: (p[66], p[67]), lake_frac: (p[68], p[69]), lake_r_m: p[70],
            sea_h: (p[71], p[72]), flat: (p[73], p[74]), flat_v: (p[75], p[76]), flat_cv: (p[77], p[78]),
            montane: (p[79], p[80], p[81]), bare: [p[82], p[83], p[84]], bare_k: p[85], ever_dark: p[86], open_dark: p[87],
        })
    }
}

/// What the photos (apply_core) and the sheets on the lakes near the car (sheet.rs) both paint by.
impl SnowParams {
    /// even()'s scale.
    fn even_scale(&self) -> f64 {
        1.0 / (self.gain - self.bias).max(1e-6)
    }

    /// The share of the ground a cover hides where no patches are drawn (scale: even_scale()).
    fn even(&self, c: f64, scale: f64) -> f64 {
        ((c * self.gain - self.bias) * scale).clamp(0.0, 1.0)
    }

    /// The snow's colour (sRGB) at an age of 0..3, before its brightness.
    fn snow_colour(&self, age: f64) -> [f64; 3] {
        let ka = (age.floor() as usize).min(2);
        let wa = age - ka as f64;
        [0usize, 1, 2].map(|ch| self.colour[ka][ch] + (self.colour[ka + 1][ch] - self.colour[ka][ch]) * wa)
    }

    /// Its brightness over a photo's luminance (0..1): full on ice.
    fn snow_shade(&self, lum: f64, ice: f64) -> f64 {
        let sh = (self.shade.0 + self.shade.1 * lum).min(self.shade.2);
        sh + (self.shade.2 - sh) * ice
    }
}

/// A frozen lake under its snow (sRGB), the same for every lake: thin snow lets it through, never the summer photo's water
/// (the sheets near the car have no photo: they were 17 levels darker than the photo beside them, Gull Lake 2027-01-01).
/// A pale lake so gets a little darker as it freezes under thin snow: its ice is as any other's.
const ICE_BED: [f64; 3] = [75.0, 86.0, 86.0];
/// How much of it the snow hides before the photo's own colour is all gone from under it (bare ice keeps the photo's).
const ICE_BED_BY: f64 = 0.2;

/// How white a lake is (0..1): by the small lakes' share, the wide ones' in a wide body (wlake: WaterShare.lake), to its shore.
fn ice_white(small: f64, wide: f64, wlake: f64) -> f64 {
    smooth(small + (wide - small) * smooth(wlake, WIDE_LAKE.0, WIDE_LAKE.1), 0.0, ICE_WHITE)
}

/// A photo's luminance weights (r, g, b).
const LUM: (f64, f64, f64) = (0.299, 0.587, 0.114);

/// A raster cell (SnowField.idx) whose state is not known: not loaded yet, or past the field.
const UNKNOWN: i32 = -2;

/// The band tables of the forcing cells round a texture: cell (ci0 + i, cj0 + j) (ci = floor((lon + 180) / res),
/// cj = floor((90 - lat) / res)) uses table idx[j, i] (-1: no snow there; UNKNOWN). An S1 table without any cover is a
/// cell without snow that has a lake on the maps: its wide lakes' ice alone counts.
#[derive(Clone, Debug)]
pub struct SnowField {
    res: f64,
    ci0: i64,
    cj0: i64,
    idx: Array2<i32>,
    tables: Vec<[[f64; 4]; ROWS]>,
    nrows: Vec<usize>,
    road: Vec<[f64; RD]>,
    /// the S1 tables (instead of `tables`: rows of S1_COLS), when the field is one of those
    s1: Option<Vec<Vec<[f64; S1_COLS]>>>,
    /// ... whether the satellite maps have a lake in each one's cell (snowice.rs Lakes.known), and whether it has cover
    lakes: Vec<bool>,
    snowy: Vec<bool>,
}

/// Whose word a wide lake's ice in a cell is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Word {
    /// The satellite maps have a lake in the cell.
    Maps,
    /// They have none: the model's.
    Model,
    /// The cell is not loaded: nobody's yet.
    Nobody,
}

/// The wide lakes' ice between cells: (weight, share, whose word) of each. The model's share must not reach into a lake
/// next door that the maps saw open or frozen: within the square of the cell that knows, and LAKE_NEXT past its edge (the
/// lake's last bays there), only the cells that know count; towards the middle of a cell without a lake its own share
/// comes in, smoothly (a lake too small for the maps). A cell not loaded may have a lake: the model's share keeps out of it
/// alike, and the lake there is drawn open but where a cell that knows reaches. Alike all of them: the plain mean by
/// weight, but no more than a cell that knows has in its own square, whatever the one next to it has: a great lake that
/// stays open goes on past its cell's edges, the small ones that freeze beside it lie within theirs.
fn wide_ice(cells: &[(f64, f64, Word)]) -> f64 {
    let of = |word: Word| cells.iter().filter(|c| c.2 == word)
        .fold((0.0f64, 0.0f64, 0.0f64), |(sum, w, top), c| (sum + c.0 * c.1, w + c.0, top.max(c.0)));
    let ((ks, kw, kt), (os, ow, ot), (_, _, nt)) = (of(Word::Maps), of(Word::Model), of(Word::Nobody));
    // (how much of the one's place the other takes, by the ratio of their weights)
    let gives = |its: f64, other: f64| smooth(1.0 - its / its.max(other), 1.0 - LAKE_NEXT, 1.0);
    let past = |its: f64| smooth(1.0 - its / kt, 0.0, LAKE_NEXT);       // (0 in its square, 1 a sixth of a cell past it)
    let most = cells.iter().filter(|c| c.2 == Word::Maps).fold(1.0f64, |m, c| m.min(c.1 + (1.0 - c.1) * past(c.0)));
    let seen = if kw > 0.0 { (ks / kw).min(most) * (1.0 - gives(kt, nt)) } else { 0.0 };
    let top = kt.max(nt);
    if top <= 0.0 || ow <= 0.0 {
        return if top > 0.0 { seen } else if ow > 0.0 { os / ow } else { 0.0 };
    }
    let own = gives(top, ot);
    seen * (1.0 - own) + os / ow * own
}

/// (cover facing the pole, facing the equator (0..1), their depth bins, age, the small and the wide lakes' ice (0..1))
/// of an S1 table at height h, linear between rows, held past the ends (the weight of a table past its ends: s1_weight).
fn s1_table_at(t: &[[f64; S1_COLS]], h: f64) -> [f64; 7] {
    let row = |r: &[f64; S1_COLS]| [r[1] / 8.0, r[3] / 8.0, r[2], r[4], r[5], r[6] / 8.0, r[7] / 8.0];
    let n = t.len();
    if n == 0 {
        return [0.0; 7];
    }
    if h <= t[0][0] {
        return row(&t[0]);
    }
    for k in 0..n - 1 {
        let (a, b) = (&t[k], &t[k + 1]);
        if h < b[0] {
            let w = if b[0] > a[0] { (h - a[0]) / (b[0] - a[0]) } else { 1.0 };
            let lerp = |x: f64, y: f64| x + (y - x) * w;
            // (depth and age of the snow that is there, as table_at)
            let d = |ca: f64, cb: f64, da: f64, db: f64| if ca <= 0.0 { db } else if cb <= 0.0 { da } else { lerp(da, db) };
            let any_a = a[1] > 0.0 || a[3] > 0.0;
            let any_b = b[1] > 0.0 || b[3] > 0.0;
            let g = if !any_a { b[5] } else if !any_b { a[5] } else { lerp(a[5], b[5]) };
            return [lerp(a[1], b[1]) / 8.0, lerp(a[3], b[3]) / 8.0, d(a[1], b[1], a[2], b[2]), d(a[3], b[3], a[4], b[4]), g,
                    lerp(a[6], b[6]) / 8.0, lerp(a[7], b[7]) / 8.0];
        }
    }
    row(&t[n - 1])
}

/// An S1 table's weight at height h: 1 within its rows, fading to 0 over S1_FADE_M beyond them.
fn s1_weight(t: &[[f64; S1_COLS]], h: f64) -> f64 {
    let (lo, hi) = match (t.first(), t.last()) {
        (Some(a), Some(b)) => (a[0], b[0]),
        _ => return 0.0,
    };
    let out = if h < lo { lo - h } else if h > hi { h - hi } else { 0.0 };
    (1.0 - out / S1_FADE_M).clamp(0.0, 1.0)
}

/// (cover 0..1, depth bin 0..6, age 0..3) of one table at height h.
fn table_at(t: &[[f64; 4]; ROWS], n: usize, h: f64) -> (f64, f64, f64) {
    let row = |r: &[f64; 4]| (r[1] / 8.0, r[2], r[3]);
    if n == 0 {
        return (0.0, 0.0, 0.0);
    }
    if h <= t[0][0] {
        return row(&t[0]);
    }
    for k in 0..n - 1 {
        let (a, b) = (&t[k], &t[k + 1]);
        if h < b[0] {
            let w = if b[0] > a[0] { (h - a[0]) / (b[0] - a[0]) } else { 1.0 };
            // depth and age are those of the snow that is there: a bare row's own say nothing
            let (d, g) = if a[1] <= 0.0 { (b[2], b[3]) } else if b[1] <= 0.0 { (a[2], a[3]) }
                         else { (a[2] + (b[2] - a[2]) * w, a[3] + (b[3] - a[3]) * w) };
            return ((a[1] + (b[1] - a[1]) * w) / 8.0, d, g);
        }
    }
    row(&t[n - 1])
}

impl SnowField {
    pub fn new(res: f64, ci0: i64, cj0: i64, idx: ArrayView2<i32>, tables: ArrayView3<i32>,
               nrows: ArrayView2<i32>) -> PyResult<SnowField> {
        // nrows: (n, COUNTS): the row count, then the table's road shares, then its lake ice (every lake's)
        let n = tables.shape()[0];
        if tables.shape()[2] == S1_COLS {
            return SnowField::new_s1(res, ci0, cj0, idx, tables, nrows);
        }
        if !(res > 0.0) || tables.shape()[1] != ROWS || tables.shape()[2] != 4 || nrows.shape() != [n, COUNTS]
            || idx.is_empty() {
            return Err(PyValueError::new_err("snow field: res > 0, tables (n, 8, 4), counts (n, 17), a cell raster"));
        }
        let mut tabs = Vec::with_capacity(n);
        let mut counts = Vec::with_capacity(n);
        let mut road = Vec::with_capacity(n);
        for t in 0..n {
            let c = nrows[[t, 0]];
            if !(1..=ROWS as i32).contains(&c) {
                return Err(PyValueError::new_err("snow field: 1 to 8 rows a table"));
            }
            let mut tab = [[0.0f64; 4]; ROWS];
            for (r, row) in tab.iter_mut().enumerate().take(c as usize) {
                for (q, v) in row.iter_mut().enumerate() {
                    *v = tables[[t, r, q]] as f64;
                }
                if r > 0 && tables[[t, r, 0]] < tables[[t, r - 1, 0]] {
                    return Err(PyValueError::new_err("snow field: band rows by elevation, lowest first"));
                }
            }
            tabs.push(tab);
            counts.push(c as usize);
            let mut rd = [0.0f64; RD];
            for (k, v) in rd.iter_mut().enumerate().take(ICE_WIDE) {
                *v = (nrows[[t, 1 + k]] as f64 / 8.0).clamp(0.0, 1.0);
            }
            rd[ICE_WIDE] = rd[ICE_SLOT];
            road.push(rd);
        }
        if idx.iter().any(|&i| i >= n as i32) {
            return Err(PyValueError::new_err("snow field: a cell names a table that is not there"));
        }
        Ok(SnowField { res, ci0, cj0, idx: idx.to_owned(), tables: tabs, nrows: counts, road, s1: None, lakes: Vec::new(),
                       snowy: Vec::new() })
    }

    /// An S1 field: tables (n, S1_ROWS or fewer, S1_COLS) on the absolute band grid, counts as `new`'s.
    fn new_s1(res: f64, ci0: i64, cj0: i64, idx: ArrayView2<i32>, tables: ArrayView3<i32>, nrows: ArrayView2<i32>)
              -> PyResult<SnowField> {
        let n = tables.shape()[0];
        let rmax = tables.shape()[1];
        if !(res > 0.0) || rmax > S1_ROWS || nrows.shape() != [n, COUNTS] || idx.is_empty() {
            return Err(PyValueError::new_err("snow field (S1): res > 0, tables (n, <= 40, 8), counts (n, 17), a cell raster"));
        }
        let mut tabs = Vec::with_capacity(n);
        let mut road = Vec::with_capacity(n);
        for t in 0..n {
            let c = nrows[[t, 0]];
            if !(1..=rmax as i32).contains(&c) {
                return Err(PyValueError::new_err("snow field (S1): 1 to 40 rows a table"));
            }
            let mut tab = Vec::with_capacity(c as usize);
            for r in 0..c as usize {
                let mut row = [0.0f64; S1_COLS];
                for (q, v) in row.iter_mut().enumerate() {
                    *v = tables[[t, r, q]] as f64;
                }
                if r > 0 && tables[[t, r, 0]] <= tables[[t, r - 1, 0]] {
                    return Err(PyValueError::new_err("snow field (S1): band rows by elevation, lowest first"));
                }
                tab.push(row);
            }
            tabs.push(tab);
            // (its lake ice is by height: at_s1 reads the rows')
            let mut rd = [0.0f64; RD];
            for (k, v) in rd.iter_mut().enumerate().take(ROAD_SLOTS) {
                *v = (nrows[[t, 1 + k]] as f64 / 8.0).clamp(0.0, 1.0);
            }
            road.push(rd);
        }
        if idx.iter().any(|&i| i >= n as i32) {
            return Err(PyValueError::new_err("snow field: a cell names a table that is not there"));
        }
        // (a lake's table without snow: its cell counts as one without a table, but for the lake)
        let snowy = tabs.iter().enumerate().map(|(t, tab): (usize, &Vec<[f64; S1_COLS]>)| {
            nrows[[t, COUNTS - 1]] <= 0 || tab.iter().any(|r| r[1] > 0.0 || r[3] > 0.0)
        }).collect();
        Ok(SnowField { res, ci0, cj0, idx: idx.to_owned(), tables: Vec::new(), nrows: Vec::new(), road,
                       s1: Some(tabs), lakes: (0..n).map(|t| nrows[[t, COUNTS - 1]] > 0).collect(), snowy })
    }

    /// The S1 field at (lat, lon, h) on a slope of this shade (+ facing the pole): the four nearest cells' tables
    /// blended bilinearly, each weighted by its reach at h (s1_weight; when none reaches h, the bilinear weights
    /// alone: the nearest tables' ends held), the pole and equator columns mixed by the shade (the kernel's runs are a
    /// 25-degree slope each way: flat ground their mean). The lake ice at h goes into the shares' ice slots, the wide
    /// lakes' by wide_ice.
    fn at_s1(&self, tabs: &[Vec<[f64; S1_COLS]>], lat: f64, lon: f64, h: f64, shade: f64)
             -> (f64, f64, f64, [f64; RD]) {
        let (nj, ni) = (self.idx.shape()[0] as i64, self.idx.shape()[1] as i64);
        let u = (lon + 180.0) / self.res - 0.5 - self.ci0 as f64;
        let v = (90.0 - lat) / self.res - 0.5 - self.cj0 as f64;
        let (u0, v0) = (u.floor(), v.floor());
        let (fu, fv) = (u - u0, v - v0);
        let t_aspect = (shade / S1_SHADE_FULL).clamp(-1.0, 1.0);
        let wp = 0.5 + 0.5 * t_aspect;
        let mut picks: Vec<(usize, f64, f64)> = Vec::with_capacity(4);
        let mut wides: Vec<(f64, f64, Word)> = Vec::with_capacity(4);
        for (dj, wv) in [(0i64, 1.0 - fv), (1, fv)] {
            for (di, wu) in [(0i64, 1.0 - fu), (1, fu)] {
                let w = wu * wv;
                if w <= 0.0 {
                    continue;
                }
                let j = (v0 as i64 + dj).clamp(0, nj - 1) as usize;
                let i = (u0 as i64 + di).clamp(0, ni - 1) as usize;
                let t = self.idx[[j, i]];
                if t < 0 {
                    if t == UNKNOWN {
                        wides.push((w, 0.0, Word::Nobody));
                    }
                    continue;
                }
                if !self.snowy[t as usize] {
                    // (a lake lies at its cell's own height: no reach to weigh)
                    wides.push((w, s1_table_at(&tabs[t as usize], h)[6], Word::Maps));
                    continue;
                }
                picks.push((t as usize, w, w * s1_weight(&tabs[t as usize], h)));
            }
        }
        let reach: f64 = picks.iter().map(|p| p.2).sum();
        let (mut c, mut d, mut g) = (0.0, 0.0, 0.0);
        let mut rd = [0.0f64; RD];
        let mut wr = 0.0;
        for &(t, w, wh) in &picks {
            let w = if reach > 0.0 { wh } else { w };
            if w <= 0.0 {
                continue;
            }
            let [cp, ce, dp, de, tg, small, wide] = s1_table_at(&tabs[t], h);
            c += w * (cp * wp + ce * (1.0 - wp));
            d += w * (dp * wp + de * (1.0 - wp));
            g += w * tg;
            for (k, r) in rd.iter_mut().enumerate().take(ROAD_SLOTS) {
                *r += w * self.road[t][k];
            }
            rd[ICE_SLOT] += w * small;
            wides.push((w, wide, if self.lakes[t] { Word::Maps } else { Word::Model }));
            wr += w;
        }
        if wr > 0.0 {
            // (cover, depth, age as the old field's: weights summing to the cells' share present; the road shares
            // normalised)
            let present: f64 = picks.iter().map(|p| p.1).sum();
            let k = present / wr;
            c *= k;
            d *= k;
            g *= k;
            for r in rd.iter_mut() {
                *r /= wr;
            }
            rd[ICE_WIDE] = wide_ice(&wides);
        }
        (c, d, g, rd)
    }

    /// (cover, depth, age, road shares) at (lat, lon, h): the four nearest cells' tables blended bilinearly by the
    /// point's position between their centres (cells outside the raster: the nearest inside).
    fn at(&self, lat: f64, lon: f64, h: f64) -> (f64, f64, f64, [f64; RD]) {
        let (nj, ni) = (self.idx.shape()[0] as i64, self.idx.shape()[1] as i64);
        let u = (lon + 180.0) / self.res - 0.5 - self.ci0 as f64;
        let v = (90.0 - lat) / self.res - 0.5 - self.cj0 as f64;
        let (u0, v0) = (u.floor(), v.floor());
        let (fu, fv) = (u - u0, v - v0);
        let (mut c, mut d, mut g) = (0.0, 0.0, 0.0);
        let mut rd = [0.0f64; RD];
        let mut wr = 0.0;
        for (dj, wv) in [(0i64, 1.0 - fv), (1, fv)] {
            for (di, wu) in [(0i64, 1.0 - fu), (1, fu)] {
                let w = wu * wv;
                if w <= 0.0 {
                    continue;
                }
                let j = (v0 as i64 + dj).clamp(0, nj - 1) as usize;
                let i = (u0 as i64 + di).clamp(0, ni - 1) as usize;
                let t = self.idx[[j, i]];
                if t < 0 {
                    continue;
                }
                let (tc, td, tg) = table_at(&self.tables[t as usize], self.nrows[t as usize], h);
                c += w * tc;
                d += w * td;
                g += w * tg;
                for (k, r) in rd.iter_mut().enumerate() {
                    *r += w * self.road[t as usize][k];
                }
                wr += w;
            }
        }
        if wr > 0.0 {
            for r in rd.iter_mut() {
                *r /= wr;
            }
        }
        (c, d, g, rd)
    }
}

fn smooth(x: f64, a: f64, b: f64) -> f64 {
    let t = if b > a { ((x - a) / (b - a)).clamp(0.0, 1.0) } else if x >= a { 1.0 } else { 0.0 };
    t * t * (3.0 - 2.0 * t)
}

/// Smooth value noise in [0, 1] on the unit lattice (f64 lattice coordinates: world metres in f32 would lose the
/// fine scales far from the frame's origin).
fn vnoise(x: f64, y: f64, seed: i64) -> f64 {
    let h = |ix: i64, iy: i64| -> f64 {
        let mut v = ix.wrapping_mul(73856093) ^ iy.wrapping_mul(19349663) ^ seed.wrapping_mul(83492791);
        v = (v ^ (v >> 13)).wrapping_mul(1274126177);
        ((v ^ (v >> 16)) & 0xFFFF) as f64 / 65535.0
    };
    let (x0, y0) = (x.floor(), y.floor());
    let (mut fx, mut fy) = (x - x0, y - y0);
    fx = fx * fx * (3.0 - 2.0 * fx);
    fy = fy * fy * (3.0 - 2.0 * fy);
    let (ix, iy) = (x0 as i64, y0 as i64);
    let (a, b, c, d) = (h(ix, iy), h(ix + 1, iy), h(ix, iy + 1), h(ix + 1, iy + 1));
    let top = a + (b - a) * fx;
    top + ((c + (d - c) * fx) - top) * fy
}

/// A georeferenced uint8 grid of the winter packs (winterpacks.py: the leaf type's evergreen share, JRC's water share):
/// row 0 at north, column 0 at west, res degrees a cell, value / scale, nodata no data.
#[derive(Clone, Debug)]
pub struct PackGrid {
    v: Array2<u8>,
    north: f64,
    west: f64,
    res: f64,
    scale: f64,
    nodata: Option<u8>,
}

/// The water share pack's grid, and what bodies its water makes (each on the same cells, as shares of water).
#[derive(Clone, Debug)]
pub struct WaterShare {
    grid: PackGrid,
    near: Array2<u8>,       // the 3 x 3 cells' max: water within a cell of here (a river narrower than its cells)
    lake: Array2<u8>,       // the 3 x 3 cells' mean, its greatest within WIDE_NEAR cells of water: a wide lake to its shore; past it fading
    body: Array2<u8>,       // still water: the 3 x 3 cells' mean, a wide lake's arms and bays whatever their width, whole lakes
}

/// The cells of a grid of `size` in the 3 x 3 round q, q too.
fn around(q: (usize, usize), size: (usize, usize)) -> impl Iterator<Item = (usize, usize)> {
    (q.0.saturating_sub(1)..=(q.0 + 1).min(size.0 - 1))
        .flat_map(move |j| (q.1.saturating_sub(1)..=(q.1 + 1).min(size.1 - 1)).map(move |i| (j, i)))
}

/// A grid's cells, its rows one after the other (WaterShare's grids are all made so).
fn flat(a: &Array2<u8>) -> &[u8] {
    a.as_slice().expect("a grid in rows")
}

/// The greatest value within r cells of each (a square of 2 r + 1 a side, cut at the grid's edge).
fn greatest(a: &Array2<u8>, r: usize) -> Array2<u8> {
    let (nj, ni) = a.dim();
    let own = flat(a);
    let more = |to: &mut [u8], from: &[u8]| to.iter_mut().zip(from).for_each(|(x, &y)| *x = (*x).max(y));
    let mut rows = own.to_vec();
    for (to, from) in rows.chunks_exact_mut(ni.max(1)).zip(own.chunks_exact(ni.max(1))) {
        for d in 1..=r.min(ni.saturating_sub(1)) {
            more(to, &from[d..]);
            more(&mut to[d..], from);
        }
    }
    let mut out = rows.clone();
    for d in 1..=r.min(nj.saturating_sub(1)) {
        more(&mut out, &rows[d * ni..]);
        more(&mut out[d * ni..], &rows);
    }
    Array2::from_shape_vec((nj, ni), out).expect("the grid's size")
}

/// The mean of the 3 x 3 cells round each (those there are), rounded.
fn mean3(a: &Array2<u8>) -> Array2<u8> {
    let (nj, ni) = a.dim();
    let own = flat(a);
    let span = |k: usize, n: usize| k.saturating_sub(1)..(k + 2).min(n);
    let mut out = vec![0u8; own.len()];
    let mut sums = vec![0u32; ni + 2];      // (the columns' sums, a column of none at each side)
    for (j, to) in out.chunks_exact_mut(ni.max(1)).enumerate() {
        sums.fill(0);
        for k in span(j, nj) {
            sums[1..=ni].iter_mut().zip(&own[k * ni..(k + 1) * ni]).for_each(|(s, &x)| *s += x as u32);
        }
        let high = span(j, nj).len() as u32;
        for (i, x) in to.iter_mut().enumerate() {
            let n = high * if i > 0 && i + 1 < ni { 3 } else { span(i, ni).len() as u32 };
            *x = ((sums[i] + sums[i + 1] + sums[i + 2] + n / 2) / n) as u8;
        }
    }
    Array2::from_shape_vec((nj, ni), out).expect("the grid's size")
}

/// The least value of a grid of this scale that is at least this share.
fn least(share: f64, scale: f64) -> u8 {
    (share * scale).ceil().clamp(0.0, 255.0) as u8
}

/// 255 in the cells of a grid of this scale with at least this share of water, 0 in the others.
fn water_from(v: &Array2<u8>, share: f64, scale: f64) -> Array2<u8> {
    let from = least(share, scale);
    v.mapv(|x| if x >= from { 255 } else { 0 })
}

/// The greater of the two in each cell.
fn most(mut a: Array2<u8>, b: &Array2<u8>) -> Array2<u8> {
    a.zip_mut_with(b, |x, &y| *x = (*x).max(y));
    a
}

/// The bodies of water in a grid that fit a box and end inside it (WaterShare::bodies).
struct Bodies {
    runs: Vec<(usize, usize, usize)>,   // the cells from .0 to before .1 (the grid's rows one after the other) are body .2's
    sides: Vec<usize>,                  // of each body: its box's longer side
}

/// What goes from one cell to another goes only through water that joins them (carry, along's box, bodies), but for the
/// one cell at a shore, for the blend. Whatever the window or the level: a wide texture's cells are means of k x k of the
/// pack's from the world's first on (snowcover.py), and read by the same rule.
impl WaterShare {
    fn new(grid: PackGrid) -> WaterShare {
        // (no data is the sea past the mapped coast: all water)
        let full = grid.scale.round().clamp(0.0, 254.0) as u8;
        let v = grid.v.iter().map(|&x| if Some(x) == grid.nodata { full } else { x }).collect();
        let v = Array2::from_shape_vec(grid.v.dim(), v).expect("the grid's size");
        let wide = mean3(&v);
        let arms = WaterShare::arms(&v, &wide, grid.scale);
        let held = most(WaterShare::bays(&v, arms, grid.scale), &WaterShare::enclosed(&v, grid.scale));
        let body = most(WaterShare::along(&v, &wide, grid.scale), &WaterShare::shore(&held, &v, grid.scale));
        WaterShare { near: greatest(&v, 1), lake: WaterShare::fade(&v, &wide, grid.scale), body, grid }
    }

    /// The greatest of `got` in the water (`wet`: 255, else 0) beside each cell, its own too.
    fn beside(got: &Array2<u8>, wet: &Array2<u8>) -> Array2<u8> {
        let mut a = got.clone();
        a.zip_mut_with(wet, |x, &w| *x &= w);
        greatest(&a, 1)
    }

    /// `got`, each water cell (wet) given the greatest of the water cells beside it, `less` less a cell and no lower than
    /// `low`, if that is more than its own: for `steps` cells, each step from the one before it.
    fn carry(mut got: Array2<u8>, wet: &Array2<u8>, less: u8, low: u8, steps: usize) -> Array2<u8> {
        let low = low.max(1);
        // (the cells given more by a step: only they have more to give in the next. None: too many to list, ask all)
        let mut given: Option<Vec<(usize, usize)>> = None;
        for _ in 0..steps {
            let mut next = Vec::new();
            match given {
                Some(given) => {
                    let from: Vec<u8> = given.iter().map(|&q| got[q].saturating_sub(less)).collect();
                    for (&q, &x) in given.iter().zip(&from).filter(|(_, &x)| x >= low) {
                        for to in around(q, wet.dim()) {
                            if x > got[to] && wet[to] > 0 {
                                got[to] = x;
                                next.push(to);
                            }
                        }
                    }
                }
                None => {
                    let mut more = WaterShare::beside(&got, wet);
                    more.zip_mut_with(wet, |y, &w| *y = y.saturating_sub(less) & w);
                    more.zip_mut_with(&got, |y, &x| *y = if *y > x && *y >= low { *y } else { 0 });
                    let many = flat(&more).iter().map(|&y| (y > 0) as u32).sum::<u32>() as usize;
                    if many * 8 >= got.len() {
                        got = most(got, &more);
                        continue;
                    }
                    let ni = got.dim().1;
                    next.extend(flat(&more).iter().enumerate().filter(|(_, &y)| y > 0).map(|(k, _)| (k / ni.max(1), k % ni.max(1))));
                    got = most(got, &more);
                }
            }
            if next.is_empty() {
                break;
            }
            given = Some(next);
        }
        got
    }

    /// The wide lakes' share (wide) to their shores, and on from there along the water, WIDE_FADE less a cell, down to
    /// WIDE_LAKE.0 (the 3 x 3 cells' own share elsewhere); and in the cell the shore cuts the water's beside it.
    fn fade(v: &Array2<u8>, wide: &Array2<u8>, scale: f64) -> Array2<u8> {
        let of = |share: f64| (share * scale).round() as u8;
        let wet = water_from(v, FADE_SHARE, scale);
        let got = WaterShare::carry(wide.mapv(|x| x.min(of(WIDE_LAKE.1))), &wet, 0, 1, WIDE_NEAR);
        let got = WaterShare::carry(got, &wet, of(WIDE_FADE).max(1), of(WIDE_LAKE.0), usize::MAX);
        let shore = WaterShare::beside(&got, &wet);
        most(got, &shore)
    }

    /// The 3 x 3 cells' share (wide) of each cell, but of one with at least ALONG_SHARE of water their mean over such cells
    /// within ALONG_CELLS that such cells there join to it (corners touch too), rounded.
    fn along(v: &Array2<u8>, wide: &Array2<u8>, scale: f64) -> Array2<u8> {
        const SIDE: usize = 2 * ALONG_CELLS + 1;        // (a box's rows of 8 bits in 64: at most 7 a side)
        let (nj, ni) = v.dim();
        let from = least(ALONG_SHARE, scale);
        // (sums from the grid's corner: (cells, their shares) north and west of each; and each cell's row of its box)
        let mut sums = Array2::<(u32, u32)>::from_elem((nj + 1, ni + 1), (0, 0));
        let mut bits = Array2::<u8>::zeros((nj, ni));
        for j in 0..nj {
            let mut row = (0, 0);
            for i in 0..ni {
                if v[(j, i)] >= from {
                    row = (row.0 + 1, row.1 + wide[(j, i)] as u32);
                    for k in i.saturating_sub(ALONG_CELLS)..(i + ALONG_CELLS + 1).min(ni) {
                        bits[(j, k)] |= 1 << (i + ALONG_CELLS - k);
                    }
                }
                let up = sums[(j, i + 1)];
                sums[(j + 1, i + 1)] = (up.0 + row.0, up.1 + row.1);
            }
        }
        Array2::from_shape_fn((nj, ni), |(j, i)| {
            if v[(j, i)] < from {
                return wide[(j, i)];
            }
            let (j0, j1) = (j.saturating_sub(ALONG_CELLS), (j + ALONG_CELLS + 1).min(nj));
            let (i0, i1) = (i.saturating_sub(ALONG_CELLS), (i + ALONG_CELLS + 1).min(ni));
            let (a, b, c, d) = (sums[(j1, i1)], sums[(j0, i0)], sums[(j0, i1)], sums[(j1, i0)]);
            let (mut n, mut sum) = (a.0 + b.0 - c.0 - d.0, a.1 + b.1 - c.1 - d.1);
            if n < (SIDE * SIDE) as u32 {
                let all = (j0..j1).fold(0u64, |m, k| m | (bits[(k, i)] as u64) << (8 * (k + ALONG_CELLS - j)));
                let (mut got, mut last) = (1u64 << (8 * ALONG_CELLS + ALONG_CELLS), 0);
                while got != last {
                    last = got;
                    got |= got << 1 | got >> 1;
                    got = (got | got << 8 | got >> 8) & all;
                }
                if got != all {
                    (n, sum) = (got.count_ones(), 0);
                    while got != 0 {
                        let k = got.trailing_zeros() as usize;
                        sum += wide[(j + k / 8 - ALONG_CELLS, i + k % 8 - ALONG_CELLS)] as u32;
                        got &= got - 1;
                    }
                }
            }
            ((2 * sum + n) / (2 * n)) as u8
        })
    }

    /// The share of the wide lake (wide, from WIDE_LAKE on) in it and its narrow ends and arms: ARM_CELLS cells on through
    /// cells of ARM_SHARE water; 0 elsewhere.
    fn arms(v: &Array2<u8>, wide: &Array2<u8>, scale: f64) -> Array2<u8> {
        let from = least(WIDE_LAKE.0, scale);
        WaterShare::carry(wide.mapv(|x| if x >= from { x } else { 0 }), &water_from(v, ARM_SHARE, scale), 0, 1, ARM_CELLS)
    }

    /// The bodies' ice (held, 0 where none is) and that on the cells round them: on water, and on land (less than the
    /// least of POND_LEVELS), but not where the land touches water that no body holds and that joins none beside it
    /// (joined_here): that is a river's bank, whose texels its cell and the river's share.
    fn shore(held: &Array2<u8>, v: &Array2<u8>, scale: f64) -> Array2<u8> {
        let wet = water_from(v, POND_LEVELS[0].0, scale);
        let mut other = wet.clone();
        other.zip_mut_with(held, |x, &h| if h > 0 { *x = 0 });
        let mut bank = greatest(&other, 1);
        bank.zip_mut_with(&wet, |x, &w| *x &= !w);
        let mut out = greatest(held, 1);
        let ni = v.dim().1.max(1);
        for (k, _) in flat(&bank).iter().enumerate().filter(|(_, &b)| b > 0) {
            let q = (k / ni, k % ni);
            if out[q] > 0 && !WaterShare::joined_here(q, held, &wet) {
                out[q] = 0;
            }
        }
        out
    }

    /// Whether all the water (wet) in the 3 x 3 cells round the dry cell q joins, in these cells (corners touch too), to
    /// water of theirs that a body holds: then it is that body's own, however poor its cells are (a sound between a lake's
    /// islands), and no river on the other side of a bank. The 3 x 3 alone: as far as the shore's step reads anyway (REACH).
    fn joined_here(q: (usize, usize), held: &Array2<u8>, wet: &Array2<u8>) -> bool {
        let (mut water, mut got) = (0u16, 0u16);        // (three rows of 4 bits, the last of each none)
        for c in around(q, wet.dim()).filter(|&c| wet[c] > 0) {
            let bit = 1 << (4 * (c.0 + 1 - q.0) + c.1 + 1 - q.1);
            water |= bit;
            got |= if held[c] > 0 { bit } else { 0 };
        }
        let mut last = 0;
        while got != last {
            last = got;
            got |= got << 1 | got >> 1;
            got = (got | got << 4 | got >> 4) & water;
        }
        got == water
    }

    /// The ponds and the whole lakes: the greatest share of each enclosed water of POND_LEVELS, and of WHOLE_LEVELS of them
    /// of each larger one that is mostly full (WHOLE_FULL), on its cells; 0 elsewhere.
    fn enclosed(v: &Array2<u8>, scale: f64) -> Array2<u8> {
        let own = flat(v);
        let mut out = vec![0u8; own.len()];
        let some = least(WHOLE_WET, scale);
        let full_of = WHOLE_FULL.map(|(share, _)| least(share, scale));
        for (k, (share, full)) in POND_LEVELS.into_iter().enumerate() {
            let most = if k < WHOLE_LEVELS { WHOLE_CELLS } else { POND_CELLS };
            let found = WaterShare::bodies(own, v.dim(), least(share, scale), most);
            // (of each body: its greatest share, its cells of WHOLE_WET, those of them of each of WHOLE_FULL)
            let mut have = vec![(0u8, 0usize, [0usize; WHOLE_FULL.len()]); found.sides.len()];
            for &(from, to, b) in &found.runs {
                for &x in &own[from..to] {
                    have[b].0 = have[b].0.max(x);
                    have[b].1 += (x >= some) as usize;
                    have[b].2.iter_mut().zip(full_of).for_each(|(n, t)| *n += (x >= t) as usize);
                }
            }
            for &(from, to, b) in &found.runs {
                let (top, wet, of) = have[b];
                let pond = found.sides[b] <= POND_CELLS && top >= least(full, scale);
                let whole = k < WHOLE_LEVELS && wet > 0 && WHOLE_FULL.iter().zip(of).all(|(&(_, part), n)| 20 * n >= part * wet);
                if pond || whole {
                    out[from..to].iter_mut().for_each(|x| *x = (*x).max(top));
                }
            }
        }
        Array2::from_shape_vec(v.dim(), out).expect("the grid's size")
    }

    /// The wide lakes and their arms (WaterShare::arms) with their bays: the enclosed water of BAY_LEVELS without the lakes'
    /// cells that touches one takes its share.
    fn bays(v: &Array2<u8>, lakes: Array2<u8>, scale: f64) -> Array2<u8> {
        if lakes.iter().all(|&x| x == 0) {
            return lakes;
        }
        let beside = greatest(&lakes, 1).into_raw_vec_and_offset().0;
        let left: Vec<u8> = v.iter().zip(&lakes).map(|(&x, &lake)| if lake == 0 { x } else { 0 }).collect();
        let mut out = flat(&lakes).to_vec();
        for share in BAY_LEVELS {
            let found = WaterShare::bodies(&left, v.dim(), least(share, scale).max(1), BAY_CELLS);
            let mut top = vec![0u8; found.sides.len()];
            found.runs.iter().for_each(|&(from, to, b)| top[b] = beside[from..to].iter().fold(top[b], |m, &x| m.max(x)));
            for &(from, to, b) in &found.runs {
                out[from..to].iter_mut().for_each(|x| *x = (*x).max(top[b]));
            }
        }
        Array2::from_shape_vec(v.dim(), out).expect("the grid's size")
    }

    /// The bodies of cells of at least `least` (corners touch too) that fit a box of `most` cells a side and end inside the
    /// grid. By runs of cells along the rows, not cell by cell: most of a window's water is the sea's or a lake's middle.
    fn bodies(v: &[u8], (nj, ni): (usize, usize), least: u8, most: usize) -> Bodies {
        fn root(of: &mut [usize], mut k: usize) -> usize {
            while of[k] != k {
                of[k] = of[of[k]];
                k = of[k];
            }
            k
        }
        let mut runs: Vec<(usize, usize)> = Vec::new();         // (columns of the grid's rows one after the other)
        let mut of: Vec<usize> = Vec::new();                    // (each run's body: a run of it, the first at last)
        let mut boxes: Vec<[usize; 4]> = Vec::new();            // (row, column) of its least and its greatest cell
        let mut above = 0..0;
        for j in 0..nj {
            let row = &v[j * ni..(j + 1) * ni];
            let first = runs.len();
            let (mut i, mut up) = (0, above.start);
            while let Some(from) = row[i..].iter().position(|&x| x >= least).map(|k| i + k) {
                let to = row[from..].iter().position(|&x| x < least).map_or(ni, |k| from + k);
                let me = runs.len();
                runs.push((j * ni + from, j * ni + to));
                of.push(me);
                boxes.push([j, from, j, to - 1]);
                // (the runs of the row above that touch it: from the column before it to the one after)
                while up < above.end && runs[up].1 + ni < j * ni + from {
                    up += 1;
                }
                let mut k = up;
                while k < above.end && runs[k].0 + ni <= j * ni + to {
                    let (a, b) = (root(&mut of, k), root(&mut of, me));
                    of[a.max(b)] = a.min(b);
                    k += 1;
                }
                i = to;
            }
            above = first..runs.len();
        }
        for k in 0..runs.len() {
            let (r, b) = (root(&mut of, k), boxes[k]);
            let a = &mut boxes[r];
            *a = [a[0].min(b[0]), a[1].min(b[1]), a[2].max(b[2]), a[3].max(b[3])];
        }
        let mut found = Bodies { runs: Vec::new(), sides: Vec::new() };
        let mut names = vec![usize::MAX; runs.len()];
        for (k, &(from, to)) in runs.iter().enumerate() {
            let r = root(&mut of, k);
            let [j0, i0, j1, i1] = boxes[r];
            let side = (j1 - j0).max(i1 - i0) + 1;
            if side > most || j0 == 0 || i0 == 0 || j1 + 1 >= nj || i1 + 1 >= ni {
                continue;
            }
            if names[r] == usize::MAX {
                names[r] = found.sides.len();
                found.sides.push(side);
            }
            found.runs.push((from, to, names[r]));
        }
        found
    }

    /// The nearby share (near) at (lat, lon), bilinear; None outside.
    fn near_at(&self, lat: f64, lon: f64) -> Option<f64> {
        self.grid.blend(&self.near, lat, lon)
    }

    /// The share of the wide lake at or beside (lat, lon) (lake), bilinear; None outside.
    fn lake_at(&self, lat: f64, lon: f64) -> Option<f64> {
        self.grid.blend(&self.lake, lat, lon)
    }

    /// The share of the still water at or beside (lat, lon) (body), bilinear; None outside.
    fn body_at(&self, lat: f64, lon: f64) -> Option<f64> {
        self.grid.blend(&self.body, lat, lon)
    }
}

impl PackGrid {
    /// A grid of this one's cells at (lat, lon), bilinear; None outside.
    fn blend(&self, grid: &Array2<u8>, lat: f64, lon: f64) -> Option<f64> {
        let (nj, ni) = (grid.shape()[0] as i64, grid.shape()[1] as i64);
        let fj = (self.north - lat) / self.res - 0.5;
        let fi = (lon - self.west) / self.res - 0.5;
        if fj < -1.0 || fi < -1.0 || fj > nj as f64 || fi > ni as f64 {
            return None;
        }
        let (j0, i0) = (fj.floor(), fi.floor());
        let (wj, wi) = (fj - j0, fi - i0);
        let mut val = 0.0;
        for (dj, w1) in [(0i64, 1.0 - wj), (1, wj)] {
            for (di, w2) in [(0i64, 1.0 - wi), (1, wi)] {
                let j = (j0 as i64 + dj).clamp(0, nj - 1) as usize;
                let i = (i0 as i64 + di).clamp(0, ni - 1) as usize;
                val += w1 * w2 * grid[[j, i]] as f64 / self.scale;
            }
        }
        Some(val)
    }

    /// (value 0..1 bilinear over the cells with data, share of the four with no data) at (lat, lon); None outside.
    fn at(&self, lat: f64, lon: f64) -> Option<(f64, f64)> {
        let (nj, ni) = (self.v.shape()[0] as i64, self.v.shape()[1] as i64);
        let fj = (self.north - lat) / self.res - 0.5;
        let fi = (lon - self.west) / self.res - 0.5;
        if fj < -1.0 || fi < -1.0 || fj > nj as f64 || fi > ni as f64 {
            return None;
        }
        let (j0, i0) = (fj.floor(), fi.floor());
        let (wj, wi) = (fj - j0, fi - i0);
        let (mut val, mut w, mut nd) = (0.0, 0.0, 0.0);
        for (dj, w1) in [(0i64, 1.0 - wj), (1, wj)] {
            for (di, w2) in [(0i64, 1.0 - wi), (1, wi)] {
                let j = (j0 as i64 + dj).clamp(0, nj - 1) as usize;
                let i = (i0 as i64 + di).clamp(0, ni - 1) as usize;
                let x = self.v[[j, i]];
                if Some(x) == self.nodata {
                    nd += w1 * w2;
                } else {
                    val += w1 * w2 * x as f64 / self.scale;
                    w += w1 * w2;
                }
            }
        }
        Some((if w > 0.0 { val / w } else { f64::NAN }, nd))
    }
}

type PackGridArg<'py> = (PyReadonlyArray2<'py, u8>, f64, f64, f64, f64, i32);

fn pack_grid(a: Option<PackGridArg<'_>>) -> PyResult<Option<PackGrid>> {
    Ok(match a {
        Some((v, north, west, res, scale, nodata)) => {
            let v = v.as_array().to_owned();
            if v.is_empty() || !(res > 0.0) || !(scale > 0.0) {
                return Err(PyValueError::new_err("pack grid: values, res > 0, scale > 0"));
            }
            Some(PackGrid { v, north, west, res, scale, nodata: (0..=255).contains(&nodata).then_some(nodata as u8) })
        }
        None => None,
    })
}

/// The share of evergreen crowns in a Koppen class's forests (climate.py's legend, 1-30): a climate fallback until a
/// leaf-type map (MODIS MCD12C1 / ESA CCI land cover: see snowcover.py) is packed. Tropical and Mediterranean
/// forests evergreen; the oceanic and humid subtropical ones mixed; hot-summer continental (Minneapolis, Chicago,
/// Moscow's south) mostly deciduous; warm-summer continental mixed; subarctic (taiga) and alpine tundra evergreen.
const EVERGREEN: [f64; 31] = [0.5,
    0.9, 0.9, 0.8,              // Af Am Aw
    0.6, 0.6, 0.6, 0.6,         // BWh BWk BSh BSk (junipers, pinyon, pines where trees stand)
    0.8, 0.8, 0.7,              // Csa Csb Csc
    0.5, 0.5, 0.6,              // Cwa Cwb Cwc
    0.35, 0.35, 0.6,            // Cfa Cfb Cfc
    0.6, 0.6, 0.8, 0.85,        // Dsa Dsb Dsc Dsd
    0.2, 0.45, 0.8, 0.85,       // Dwa Dwb Dwc Dwd
    0.2, 0.45, 0.85, 0.85,      // Dfa Dfb Dfc Dfd
    0.8, 0.8];                  // ET EF

/// The evergreen share at each (lat, lon) (the Koppen grid kop at res deg, its four pixels blended; the sea's pixels
/// left out).
#[pyfunction]
pub fn snow_evergreen<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>,
                           kop: PyReadonlyArray2<'py, u8>, res: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (la, lo, k) = (lat.as_array(), lon.as_array(), kop.as_array());
    if la.len() != lo.len() || k.is_empty() || !(res > 0.0) {
        return Err(PyValueError::new_err("snow_evergreen: lat and lon of one length, a Koppen grid, res > 0"));
    }
    let (nj, ni) = (k.shape()[0] as i64, k.shape()[1] as i64);
    let out: Vec<f64> = py.detach(|| la.iter().zip(lo.iter()).map(|(&a, &o)| {
        let fj = (90.0 - a) / res - 0.5;
        let fi = (o + 180.0) / res - 0.5;
        let (j0, i0) = (fj.floor(), fi.floor());
        let (wj, wi) = (fj - j0, fi - i0);
        let (mut e, mut w) = (0.0, 0.0);
        for (dj, w1) in [(0i64, 1.0 - wj), (1, wj)] {
            for (di, w2) in [(0i64, 1.0 - wi), (1, wi)] {
                let j = (j0 as i64 + dj).clamp(0, nj - 1) as usize;
                let i = (i0 as i64 + di).rem_euclid(ni) as usize;
                let c = k[[j, i]] as usize;
                if (1..=30).contains(&c) {
                    e += w1 * w2 * EVERGREEN[c];
                    w += w1 * w2;
                }
            }
        }
        if w > 0.0 { e / w } else { EVERGREEN[0] }
    }).collect());
    Ok(out.into_pyarray(py))
}

/// The climatic snowline (m) at |lat| (deg), before the Koppen gate: the equilibrium line of mountain glaciers,
/// highest in the dry subtropics, near sea level past 75 deg.
const ELA_TABLE: [(f64, f64); 14] = [(0.0, 5000.0), (15.0, 5400.0), (25.0, 5800.0), (32.0, 5400.0), (40.0, 4300.0),
    (45.0, 3200.0), (50.0, 2500.0), (55.0, 1900.0), (60.0, 1400.0), (65.0, 950.0), (70.0, 550.0), (75.0, 250.0),
    (80.0, 50.0), (90.0, 0.0)];
const ELA_E_PEN: f64 = 800.0;       // m higher where the polar / alpine class is only at the edge of the point

/// The climatic treeline (m) by |lat| (deg): no crowns above it (the alpine meadows, scree and rock above it are not
/// forest, however dark the photo).
const TREELINE_TABLE: [(f64, f64); 11] = [(0.0, 3800.0), (20.0, 3900.0), (30.0, 3800.0), (35.0, 3700.0), (40.0, 3500.0),
    (45.0, 2400.0), (50.0, 1800.0), (60.0, 900.0), (66.0, 450.0), (70.0, 150.0), (90.0, 0.0)];

fn treeline_lat(lat: f64) -> f64 {
    let a = lat.abs().min(90.0);
    for k in 0..TREELINE_TABLE.len() - 1 {
        let (l0, z0) = TREELINE_TABLE[k];
        let (l1, z1) = TREELINE_TABLE[k + 1];
        if a <= l1 {
            return z0 + (z1 - z0) * (a - l0) / (l1 - l0);
        }
    }
    0.0
}

fn ela_lat(lat: f64) -> f64 {
    let a = lat.abs().min(90.0);
    for k in 0..ELA_TABLE.len() - 1 {
        let (l0, z0) = ELA_TABLE[k];
        let (l1, z1) = ELA_TABLE[k + 1];
        if a <= l1 {
            return z0 + (z1 - z0) * (a - l0) / (l1 - l0);
        }
    }
    0.0
}

fn e_share(kop: ArrayView2<u8>, res: f64, lat: f64, lon: f64) -> f64 {
    let (nj, ni) = (kop.shape()[0] as i64, kop.shape()[1] as i64);
    let fj = (90.0 - lat) / res - 0.5;
    let fi = (lon + 180.0) / res - 0.5;
    let (j0, i0) = (fj.floor(), fi.floor());
    let (wj, wi) = (fj - j0, fi - i0);
    let mut e = 0.0;
    for (dj, w1) in [(0i64, 1.0 - wj), (1, wj)] {
        for (di, w2) in [(0i64, 1.0 - wi), (1, wi)] {
            let j = (j0 as i64 + dj).clamp(0, nj - 1) as usize;
            let i = (i0 as i64 + di).rem_euclid(ni) as usize;
            if kop[[j, i]] >= 29 {
                e += w1 * w2;
            }
        }
    }
    e
}

/// The climatic snowline (m above the geoid's datum, as the DEM) at each (lat, lon): ELA_TABLE by latitude, raised by
/// up to ELA_E_PEN where the Koppen grid kop (climate.py: 0.1 deg, classes 29 ET / 30 EF polar and alpine) has
/// only a part of the point's four pixels polar, and none (1e9) where it has none: permanent snow only in a polar or
/// alpine climate.
#[pyfunction]
pub fn snow_ela<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>,
                     kop: PyReadonlyArray2<'py, u8>, res: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (la, lo, k) = (lat.as_array(), lon.as_array(), kop.as_array());
    if la.len() != lo.len() || k.is_empty() || !(res > 0.0) {
        return Err(PyValueError::new_err("snow_ela: lat and lon of one length, a Koppen grid, res > 0"));
    }
    let out: Vec<f64> = py.detach(|| la.iter().zip(lo.iter()).map(|(&a, &o)| {
        let e = e_share(k, res, a, o);
        if e > 0.0 { ela_lat(a) + ELA_E_PEN * (1.0 - e) } else { NO_ELA }
    }).collect());
    Ok(out.into_pyarray(py))
}

/// True when any Koppen pixel within one pixel of the box (south, west, north, east) is polar / alpine (29, 30):
/// where snow_ela can be finite, so the permanent snow is in the key of a texture there and nowhere else.
#[pyfunction]
pub fn snow_perm_possible(kop: PyReadonlyArray2<'_, u8>, res: f64, south: f64, west: f64, north: f64, east: f64)
                          -> PyResult<bool> {
    let k = kop.as_array();
    if k.is_empty() || !(res > 0.0) {
        return Err(PyValueError::new_err("snow_perm_possible: a Koppen grid, res > 0"));
    }
    let (nj, ni) = (k.shape()[0] as i64, k.shape()[1] as i64);
    let j0 = (((90.0 - north) / res).floor() as i64 - 1).clamp(0, nj - 1);
    let j1 = (((90.0 - south) / res).floor() as i64 + 1).clamp(0, nj - 1);
    let i0 = ((west + 180.0) / res).floor() as i64 - 1;
    let i1 = (((east + 180.0) / res).floor() as i64 + 1).min(i0 + ni - 1);
    for j in j0..=j1 {
        for i in i0..=i1 {
            if k[[j as usize, i.rem_euclid(ni) as usize]] >= 29 {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

/// Which lakes a texture over a box can have, by the water share pack its look gets (pack: SnowLook's wsh, or None):
/// (any at all when it is drawn without a map mask, a wide one; a mapped one that is not wholly a wide one's, one that is
/// at all). bbox (south, west, north, east) deg; reach: the share of its size a render reads past it. A texture without the
/// first never reads its tables' small lakes' ice, without the second their wide lakes' (apply_core: PACK_LAKE, WIDE_LAKE),
/// whatever its photo. With a map mask any pond may be in it, but a wide lake is still the pack's. The third with the small
/// lakes' ice, or the fourth with the wide lakes', says that a lake of the pack can be frozen in it: only then are the
/// heights for Ground read.
fn lakes_in(pack: Option<&WaterShare>, bbox: (f64, f64, f64, f64), reach: f64) -> (bool, bool, bool, bool) {
    let Some(water) = pack else { return (true, false, false, false) };       // (the photo's own water, small)
    let g = &water.grid;
    let (s, w, n, e) = bbox;
    // (PackGrid.at holds the edge cells for half a cell past them; past that the photo's own water counts)
    let (dy, dx) = (reach * (n - s) - 0.4 * g.res, reach * (e - w) - 0.4 * g.res);
    let (nj, ni) = (g.v.shape()[0] as f64, g.v.shape()[1] as f64);
    let whole = n + dy <= g.north && s - dy >= g.north - nj * g.res && w - dx >= g.west && e + dx <= g.west + ni * g.res;
    // the cells a render blends (PackGrid.blend: two a side of each point)
    let row = |lat: f64| ((g.north - lat) / g.res - 0.5).floor().clamp(0.0, nj - 1.0) as usize;
    let col = |lon: f64| ((lon - g.west) / g.res - 0.5).floor().clamp(0.0, ni - 1.0) as usize;
    let (dy, dx) = (reach * (n - s), reach * (e - w));
    let (j0, j1) = (row(n + dy), (row(s - dy) + 1).min(g.v.shape()[0] - 1));
    let (i0, i1) = (col(w - dx), (col(e + dx) + 1).min(g.v.shape()[1] - 1));
    let of = |a: &Array2<u8>| a.slice(s![j0..=j1, i0..=i1]).to_owned();
    let (v, body, lake) = (of(&g.v), of(&water.body), of(&water.lake));
    // (blends of the cells' values, which rounding may lift a hair above the greatest)
    let over = |x: u8, share: f64| x as f64 / g.scale + 1e-9 > share;
    let mapped = v.iter().any(|&x| Some(x) != g.nodata);        // (none: the open sea, which stays open)
    let still = mapped && body.iter().any(|&x| over(x, PACK_LAKE.0));
    let wide = lake.iter().any(|&x| over(x, WIDE_LAKE.0));
    // (the cells of one blend, and of a texel between two of the look's nodes: those round one cell)
    let drawn = |ice: &dyn Fn(u8) -> bool| still && lake.indexed_iter().any(|(q, _)| {
        let any = |f: &dyn Fn((usize, usize)) -> bool| around(q, v.dim()).any(f);
        any(&|c| over(body[c], PACK_LAKE.0)) && any(&|c| ice(lake[c]))
            && any(&|c| Some(v[c]) != g.nodata) && any(&|c| Some(v[c]) == g.nodata || over(v[c], LAKE_SOME.0))
    });
    (!whole || still, wide, drawn(&|x| !over(x, WIDE_LAKE.1 - 2e-9)), wide && drawn(&|x| over(x, WIDE_LAKE.0)))
}

/// lakes_in for snowcover.py (its key and its re-renders; the pack window as the look gets it).
#[pyfunction]
#[pyo3(signature = (wsh, bbox, reach))]
pub fn snow_lakes_in(wsh: Option<PackGridArg<'_>>, bbox: (f64, f64, f64, f64), reach: f64) -> PyResult<(bool, bool, bool, bool)> {
    Ok(lakes_in(pack_grid(wsh)?.map(WaterShare::new).as_ref(), bbox, reach))
}

/// An S1 field's tables (n, rows, S1_COLS) and counts (n, COUNTS) with their lake ice as one texture reads it: none
/// (small False: it has no lake), without the wide lakes' (wide False), and by height only between the rows at or below
/// `reach`'s first height and at or above its second (m; None: all): a row outside takes the nearest of those, so it
/// neither keys a texture whose lakes never stand there nor makes it again. Between them nothing changes, to the bit.
/// idx: the raster (SnowField.idx): a cell without cover (a table without any, or UNKNOWN) speaks only for the wide lakes'
/// ice, so where that is 0 all round it in every blend it is in, or no snow is, it is a cell without a table (-1).
fn ice_as_read(idx: &mut Array2<i32>, tables: &mut Array3<i32>, counts: &mut Array2<i32>, small: bool, wide: bool,
               reach: Option<(i32, i32)>) {
    let rows = |counts: &Array2<i32>, t: usize| 0..counts[[t, 0]].max(0) as usize;
    let any = |counts: &Array2<i32>, tables: &Array3<i32>, t: usize, cols: &[usize]| {
        rows(counts, t).any(|r| cols.iter().any(|&q| tables[[t, r, q]] > 0))
    };
    // (SnowField.new_s1's: a lake's table without snow is the only one that is no snow's)
    let snowy: Vec<bool> = (0..tables.shape()[0]).map(|t| counts[[t, COUNTS - 1]] <= 0 || any(counts, tables, t, &[1, 3])).collect();
    for t in 0..tables.shape()[0] {
        let n = (counts[[t, 0]].max(0) as usize).min(tables.shape()[1]);
        if !wide {
            counts[[t, COUNTS - 1]] = 0;
        }
        for r in 0..n {
            if !small {
                tables[[t, r, S1_COLS - 2]] = 0;
            }
            if !wide {
                tables[[t, r, S1_COLS - 1]] = 0;
            }
        }
        let Some((lo, hi)) = reach.filter(|_| n > 0) else { continue };
        let first = (0..n).rev().find(|&r| tables[[t, r, 0]] <= lo).unwrap_or(0);
        let last = (0..n).find(|&r| tables[[t, r, 0]] >= hi).unwrap_or(n - 1).max(first);
        for r in 0..n {
            for q in S1_COLS - 2..S1_COLS {
                tables[[t, r, q]] = tables[[t, r.clamp(first, last), q]];
            }
        }
    }
    let iced: Vec<bool> = (0..tables.shape()[0]).map(|t| any(counts, tables, t, &[S1_COLS - 1])).collect();
    let (nj, ni) = (idx.shape()[0], idx.shape()[1]);
    let was = idx.clone();
    let is = |of: &[bool], q: (usize, usize)| usize::try_from(was[q]).is_ok_and(|t| of[t]);
    for (q, x) in idx.indexed_iter_mut() {
        if *x == -1 || is(&snowy, q) {
            continue;
        }
        // (the blends it is in: the squares of four cells' centres, SnowField.at_s1)
        let counts = (q.0.saturating_sub(1)..=q.0).any(|j| (q.1.saturating_sub(1)..=q.1).any(|i| {
            let four = [(j, i), (j, i + 1), (j + 1, i), (j + 1, i + 1)];
            let has = |of: &[bool]| four.iter().any(|&c| c.0 < nj && c.1 < ni && is(of, c));
            has(&snowy) && has(&iced)
        }));
        if !counts {
            *x = -1;
        }
    }
    if !iced.contains(&true) {
        counts.column_mut(COUNTS - 1).fill(0);      // (whose word it is changes nothing)
    }
}

/// ice_as_read for snowcover.py: (idx, tables, counts), new ones.
#[pyfunction]
#[pyo3(signature = (idx, tables, counts, small, wide, reach=None))]
#[allow(clippy::type_complexity)]
pub fn snow_ice_as_read<'py>(py: Python<'py>, idx: PyReadonlyArray2<'py, i32>, tables: PyReadonlyArray3<'py, i32>,
                             counts: PyReadonlyArray2<'py, i32>, small: bool, wide: bool, reach: Option<(i32, i32)>)
                             -> PyResult<(Bound<'py, PyArray2<i32>>, Bound<'py, PyArray3<i32>>, Bound<'py, PyArray2<i32>>)> {
    let (mut i, mut t, mut c) = (idx.as_array().to_owned(), tables.as_array().to_owned(), counts.as_array().to_owned());
    if t.shape()[2] != S1_COLS || c.shape() != [t.shape()[0], COUNTS] {
        return Err(PyValueError::new_err("snow_ice_as_read: S1 tables (n, rows, 8) and their counts (n, 17)"));
    }
    if i.iter().any(|&x| x >= t.shape()[0] as i32) || (0..t.shape()[0]).any(|k| c[[k, 0]] > t.shape()[1] as i32) {
        return Err(PyValueError::new_err("snow_ice_as_read: a cell names a table, or a count rows, that are not there"));
    }
    ice_as_read(&mut i, &mut t, &mut c, small, wide, reach);
    Ok((i.into_pyarray(py), t.into_pyarray(py), c.into_pyarray(py)))
}

/// Bilinear sample of a grid g at fractional (row fy, column fx), clamped inside.
#[inline]
fn bil(g: &ArrayView2<f64>, fy: f64, fx: f64) -> f64 {
    let (ny, nx) = (g.shape()[0], g.shape()[1]);
    let fy = fy.clamp(0.0, (ny - 1) as f64);
    let fx = fx.clamp(0.0, (nx - 1) as f64);
    let (j0, i0) = ((fy.floor() as usize).min(ny.saturating_sub(2)), (fx.floor() as usize).min(nx.saturating_sub(2)));
    let (wy, wx) = (fy - j0 as f64, fx - i0 as f64);
    let (j1, i1) = ((j0 + 1).min(ny - 1), (i0 + 1).min(nx - 1));
    (g[[j0, i0]] * (1.0 - wx) + g[[j0, i1]] * wx) * (1.0 - wy) + (g[[j1, i0]] * (1.0 - wx) + g[[j1, i1]] * wx) * wy
}

/// A texel's water by the water share pack: (how far it is water, how far a frozen lake would cover it, how far its body is
/// still water), 0..1 each. Water where the cell is mostly water (share) and the photo no brighter than water and not lush
/// green (ok: a muddy river is grey-brown in the USGS mosaic), or partly water and the photo dark blue (hue); and in a
/// river narrower than the pack's 445 m cells: water within a cell of here (near), where the photo is smooth (cvar) and
/// darker than the ground round it (rel): the Mississippi through Minneapolis, its cells 0.3-0.5 water.
/// Under ice a lake's green water is white too (algae, a pond the summer photo has as dark as a wood): all that is no
/// brighter than water (dim), its green no more than LAKE_GB above its blue. (Open: open_more.)
/// Still by its body alone (WaterShare.body: the 3 x 3 cells round it, about 1.3 km, so a lake's rim and a reservoir whose
/// level moves are still water, a river 200 m wide is not; a wide lake's arms and bays, ponds), never by the photo; but
/// not where the cell has next to no water itself (LAKE_SOME): what is dark and smooth there is a brook or a wood's shade.
fn pack_water(share: f64, near: f64, body: f64, ph: &WaterPhoto) -> (f64, f64, f64) {
    let ok = ph.dim * (1.0 - smooth(ph.gr, 0.03, 0.08));
    let river = smooth(near, 0.15, 0.35) * ok * (1.0 - smooth(ph.cvar, 0.05, 0.10)) * (1.0 - smooth(ph.rel, 0.85, 1.0));
    let mostly = smooth(share, 0.2, 0.45);
    let water = (mostly * ok).max(ph.hue * smooth(share, 0.05, 0.2)).max(river);
    let lake = water.max(mostly * ph.dim * (1.0 - smooth(ph.gb, LAKE_GB.0, LAKE_GB.1)));
    (water, lake, smooth(body, PACK_LAKE.0, PACK_LAKE.1) * smooth(share, LAKE_SOME.0, LAKE_SOME.1))
}

/// What a texel's photo says of water: no brighter than it (dim), dark blue (hue), G - R, G - B (0..1), the texture (cvar)
/// and the value beside the ground's round it (rel).
struct WaterPhoto {
    dim: f64,
    hue: f64,
    gr: f64,
    gb: f64,
    cvar: f64,
    rel: f64,
}

/// A texel's water as (ice under snow, open water): how far it is water open, and how far (at least that) a frozen lake,
/// by how far its body is still water and that frozen. No part of it is both, and none is left out: what is water and not
/// open is ice. What is neither is land, and takes the snow beside it: so is a wood in the lake's cells once the lake
/// freezes (its `lake` taken off, Ground::wood; as long as the lake is open it is as dark as the water, and drawn as before).
fn water_split(water: f64, lake: f64, still: f64, ice: f64) -> (f64, f64) {
    let frozen = still * ice;
    (lake * frozen, water * (1.0 - frozen))
}

/// What an open lake has of open water past water_split's: its photo's teal or green water (lake), and all of cells that are
/// all water (full: PACK_FULL); apply_core lays it over the finished texel. 0 under full ice, to the bit: a frozen lake is
/// water_split's alone. No heights are asked: a
/// wood as dark as the lake, in its cells, is drawn as the lake while that is open. calm: how far the body is still water by
/// the pack alone, whatever the photo's colour and the ground's height (water_split's still, at most this, has both in it).
fn open_more(water: f64, lake: f64, full: f64, calm: f64, ice: f64) -> f64 {
    let wet = water.max(full);
    (wet - water) * (1.0 - calm * ice) + (lake - wet).max(0.0) * calm * (1.0 - ice)
}

/// Everything a texture's snow needs: its square in the frame, the height grid, the geodetic grid over the square,
/// the band field and the constants. Made by snowcover.look (Python) and handed to finish_far_photo or apply().
#[pyclass(module = "earthfast", frozen)]
pub struct SnowLook {
    area: (f64, f64, f64),          // the texture's square: x0, y0 (south-west), size (frame m)
    origin: (f64, f64),             // the frame's lat0, lon0 (world-anchored noise)
    u: Array2<f64>,                 // heights (frame z) [j north from uy0, i east from ux0]
    gx: Array2<f64>,                // their gradient (dz/dx, dz/dy per m)
    gy: Array2<f64>,
    uarea: (f64, f64, f64),         // ux0, uy0, spacing
    geo: [Array2<f64>; 5],          // lat, lon, zoff (geodetic h - frame z), ela, evergreen share, on G x G nodes
    field: Option<SnowField>,
    p: SnowParams,
    road: Option<Array2<u8>>,       // the texture's plow class per texel (0 none, 1..5 P0..P4), when known
    leaf: Option<PackGrid>,         // the leaf type pack's evergreen share (in place of the climate's where it has data)
    trees: Option<PackGrid>,        // ... and its tree cover (a stand the photo cannot show: a leaf-off photo's forest)
    wsh: Option<WaterShare>,        // the water share pack (JRC GSW: lakes and rivers the photo cannot tell)
    water: Option<Array2<u8>>,      // the mapped water per texel (WATER_*), when known
    ground: Option<Ground>,         // the ground's own heights, for the woods in a lake
}

/// The ground under a texture, told from heights (m above the sea, not the frame's z: that falls away with the distance) at
/// nodes [j north from y0, i east from x0], step m apart, WOOD_LOW_M past all its texels: how far each lies above the lowest
/// round it (above_lowest), and how much that says at this step (0..1).
struct Ground {
    rise: Array2<f64>,
    known: f64,
    x0: f64,
    y0: f64,
    step: f64,
}

impl Ground {
    fn new(h: &Array2<f64>, x0: f64, y0: f64, step: f64) -> Ground {
        let rise = above_lowest(h, ((WOOD_LOW_M / step).round() as usize).max(1));
        Ground { rise, known: 1.0 - smooth(step, WOOD_NODES.0, WOOD_NODES.1), x0, y0, step }
    }

    /// How far the ground at a frame point stands out of the water round it (m).
    fn rise_at(&self, x: f64, y: f64) -> f64 {
        bil(&self.rise.view(), (y - self.y0) / self.step, (x - self.x0) / self.step)
    }

    /// How far a texel of a frozen lake (its frame point, the photo's colour there) is a wood on an island or a shore, 0..1:
    /// in a cell that is part water it is as dark and as smooth in the summer photo as the lake; but it stands out of it, and
    /// it is green.
    fn wood(&self, x: f64, y: f64, (r, g, b): (f64, f64, f64)) -> f64 {
        let green = smooth((g - r) / 255.0, WOOD_GR.0, WOOD_GR.1) * smooth((g - b) / 255.0, WOOD_GB.0, WOOD_GB.1);
        if green <= 0.0 { 0.0 } else { green * smooth(self.rise_at(x, y), WOOD_RISE.0, WOOD_RISE.1) }
    }
}

/// The woods of one texture's frozen lakes: Ground::wood over blocks of k x k texels, blended between the four round a texel.
/// The photo's colour is coarser than its texels (a JPEG's blocks, a clearing of ten metres), and by the texel alone a wood
/// had white squares and its shore a ragged edge. The blocks are counted from the tile's own square, which holds whole ones,
/// and a gutter one more: two neighbours of a level have the same blocks. A photo without a gutter is a terrain block's, which
/// moves by WOOD_MOVE_M: it can end at any line that far apart, and knows no block past its end, so none is blended across
/// such a line in any photo, and a point has the same wood in all that show it.
struct Woods<'a> {
    ground: &'a Ground,
    src: &'a [u8],
    px: usize,
    t: f64,
    west: f64,
    north: f64,
    k: usize,
    first: usize,           // the first whole block's texel, down and across
    n: usize,               // whole blocks a side
    part: usize,            // the blocks a side from one line none is blended across to the next
    mean: Vec<f64>,         // (made when asked for: NaN before)
}

impl<'a> Woods<'a> {
    /// The photo's square (x0, y0, size), and the west end of its tile's own (the same: a photo without a gutter).
    fn new(ground: &'a Ground, src: &'a [u8], px: usize, (x0, y0, size): (f64, f64, f64), own: f64) -> Woods<'a> {
        let t = size / px as f64;
        let gutter = ((own - x0) / t).round().max(0.0) as usize;
        let k = WOOD_BLOCKS.into_iter().find(|&k| k as f64 * t <= WOOD_BLOCK_M && (gutter == 0 || k <= gutter)).unwrap_or(1);
        let n = px.saturating_sub(gutter % k) / k;
        let k = if n == 0 { 1 } else { k };
        let part = WOOD_MOVE_M / (k as f64 * t);
        let part = if gutter == 0 && part >= 1.0 && part.fract() == 0.0 { part as usize } else { n.max(1) };
        let mean = if k > 1 { vec![f64::NAN; n * n] } else { Vec::new() };
        Woods { ground, src, px, t, west: x0, north: y0 + size, k, first: gutter % k, n, part, mean }
    }

    fn block(&mut self, a: usize, b: usize) -> f64 {
        let q = a * self.n + b;
        if self.mean[q].is_nan() {
            let (i0, j0, mut sum) = (self.first + a * self.k, self.first + b * self.k, 0.0);
            for i in i0..i0 + self.k {
                for j in j0..j0 + self.k {
                    let c = &self.src[(i * self.px + j) * 3..][..3];
                    sum += self.ground.wood(self.west + (j as f64 + 0.5) * self.t, self.north - (i as f64 + 0.5) * self.t,
                                            (c[0] as f64, c[1] as f64, c[2] as f64));
                }
            }
            self.mean[q] = sum / (self.k * self.k) as f64;
        }
        self.mean[q]
    }

    /// How far texel (i, j) is a wood, 0..1; own: the colour the crown rule reads there, for texels too coarse for blocks.
    fn at(&mut self, i: usize, j: usize, own: (f64, f64, f64)) -> f64 {
        let g = self.ground;
        if g.known <= 0.0 {
            return 0.0;
        }
        if self.k == 1 {
            return g.known * g.wood(self.west + (j as f64 + 0.5) * self.t, self.north - (i as f64 + 0.5) * self.t, own);
        }
        let node = |q: usize| {
            let from = (q.saturating_sub(self.first) / self.k).min(self.n - 1) / self.part * self.part;
            let to = (from + self.part).min(self.n) - 1;
            let v = ((q as f64 + 0.5 - self.first as f64) / self.k as f64 - 0.5).clamp(from as f64, to as f64);
            let a = v.floor() as usize;
            (a, (a + 1).min(to), v - a as f64)
        };
        let ((a0, a1, fa), (b0, b1, fb)) = (node(i), node(j));
        let north = self.block(a0, b0) * (1.0 - fb) + self.block(a0, b1) * fb;
        let south = self.block(a1, b0) * (1.0 - fb) + self.block(a1, b1) * fb;
        g.known * smooth(north * (1.0 - fa) + south * fa, WOOD_SHARE.0, WOOD_SHARE.1)
    }
}

/// How far each height lies above the lowest within r nodes (a square, cut at the grid's edge); 0 where the ground is as
/// level as water: a lake is no wood for the lower ground beside it.
fn above_lowest(h: &Array2<f64>, r: usize) -> Array2<f64> {
    let (nj, ni) = h.dim();
    let over = |r: usize, best: fn(f64, f64) -> f64, none: f64| {
        let span = |k: usize, n: usize| k.saturating_sub(r)..(k + r + 1).min(n);
        let rows = Array2::from_shape_fn((nj, ni), |(j, i)| span(i, ni).fold(none, |m, k| best(m, h[(j, k)])));
        Array2::from_shape_fn((nj, ni), |(j, i)| span(j, nj).fold(none, |m, k| best(m, rows[(k, i)])))
    };
    let lowest = over(r, f64::min, f64::INFINITY);
    let (near_low, near_high) = (over(1, f64::min, f64::INFINITY), over(1, f64::max, f64::NEG_INFINITY));
    Array2::from_shape_fn((nj, ni), |q| (h[q] - lowest[q]) * smooth(near_high[q] - near_low[q], WOOD_LEVEL.0, WOOD_LEVEL.1))
}

/// The mapped water mask's values (snowcover.water_classes): land, moving water (rivers, canals, streams: open), still
/// water (lakes, ponds, reservoirs: frozen by the tables' ice share), the sea (open).
#[allow(dead_code)]
pub const WATER_LAND: u8 = 0;
pub const WATER_MOVING: u8 = 1;
pub const WATER_STILL: u8 = 2;
pub const WATER_SEA: u8 = 3;

struct Coarse {
    s: usize,
    nk: usize,
    c: Vec<f64>,        // cover (before the slope taper)
    st: Vec<f64>,       // the slope taper (1 flat, 0 a wall)
    h: Vec<f64>,        // geodetic height
    fl: Vec<f64>,       // the largest geodetic height step to a neighbour node, per m (0 on a flattened lake)
    ever: Vec<f64>,     // the evergreen share
    wsh: Vec<f64>,      // the water pack's share (-1: no pack)
    wsea: Vec<f64>,     // the water pack's no-data share (the open sea past the mapped coast)
    wbody: Vec<f64>,    // the water pack's still water (WaterShare.body: a lake or reservoir, not a river)
    trees: Vec<f64>,    // the leaf pack's tree cover (-1: no pack)
    wlake: Vec<f64>,    // the water pack's wide lake at or beside it (WaterShare.lake)
    wnear: Vec<f64>,    // the water pack's nearby share (the 3 x 3 cells' max)
    o: Vec<f64>,        // opacity
    g: Vec<f64>,        // age
    rd: Vec<[f64; RD]>,
    sl: Vec<f64>,       // slope (tan)
    tree: Vec<f64>,     // 1 below the climatic treeline, 0 above
}

struct Pt {
    c: f64,             // cover before the slope taper
    steep: f64,         // the slope taper
    d: f64,
    g: f64,
    rd: [f64; RD],
    slope: f64,
    tree: f64,          // 1 below the climatic treeline, 0 above
    h: f64,
    ever: f64,          // the evergreen share of the crowns there
    wsh: f64,           // the water pack's share there (-1 none)
    wsea: f64,
    wbody: f64,
    trees: f64,
    wlake: f64,
    wnear: f64,
}

impl SnowLook {
    /// (cover, depth, age, road shares) at frame point (x, y).
    fn point(&self, x: f64, y: f64) -> (f64, f64, f64, [f64; RD]) {
        let q = self.point_slope(x, y);
        (q.c * q.steep, q.d, q.g, q.rd)
    }

    /// Everything the photo's grid wants at a frame point, on its height grid.
    fn point_slope(&self, x: f64, y: f64) -> Pt {
        let (ux0, uy0, usp) = self.uarea;
        let (uy, ux) = ((y - uy0) / usp, (x - ux0) / usp);
        let z = bil(&self.u.view(), uy, ux);
        let (dx, dy) = (bil(&self.gx.view(), uy, ux), bil(&self.gy.view(), uy, ux));
        self.point_on(x, y, z, dx, dy)
    }

    /// ... at frame height z on ground of the gradient (dx, dy).
    fn point_on(&self, x: f64, y: f64, z: f64, dx: f64, dy: f64) -> Pt {
        let (x0, y0, size) = self.area;
        let gn = (self.geo[0].shape()[0] - 1) as f64;
        let (fy, fx) = ((y0 + size - y) / size * gn, (x - x0) / size * gn);
        let lat = bil(&self.geo[0].view(), fy, fx);
        let lon = bil(&self.geo[1].view(), fy, fx);
        let zoff = bil(&self.geo[2].view(), fy, fx);
        let ela = bil(&self.geo[3].view(), fy, fx);
        let ever_climate = bil(&self.geo[4].view(), fy, fx);
        let h = z + zoff;
        let tan2 = dx * dx + dy * dy;
        // the slope facing the pole (+1 straight down a 90 deg wall toward it): -(gradient toward the pole) / |n|
        let pole = if lat >= 0.0 { dy } else { -dy };
        let shade = -pole / (1.0 + tan2).sqrt();
        let he = h + self.p.aspect_m * shade;
        let (mut c, mut d, mut g, rd) = match &self.field {
            // (S1's tables carry the aspect themselves: the kernel's own pole / equator runs, not a shift)
            Some(f) => match &f.s1 {
                Some(t) => f.at_s1(t, lat, lon, h, shade),
                None => f.at(lat, lon, he),
            },
            None => (0.0, 0.0, 0.0, [0.0; RD]),
        };
        if ela < NO_ELA * 0.5 {
            let pc = smooth(he, ela - self.p.perm_band.0, ela + self.p.perm_band.1);
            if pc > c {
                g = g + (self.p.perm_age - g) * ((pc - c) / pc.max(1e-9));
                c = pc;
            }
            d = d.max(self.p.perm_depth * pc);
        }
        let steep = 1.0 - smooth(tan2.sqrt(), self.p.steep_tan.0, self.p.steep_tan.1);
        let tl = treeline_lat(lat);
        let tree = 1.0 - smooth(h, tl - 0.5 * self.p.treeline_band, tl + 0.5 * self.p.treeline_band);
        let (m0, m1, mmax) = self.p.montane;
        // (the leaf type pack's share where it has data, else the climate's; the mountains' conifers either way)
        let base = self.leaf.as_ref().and_then(|l| l.at(lat, lon)).map(|(v, _)| v).filter(|v| v.is_finite())
            .unwrap_or(ever_climate);
        let ever = base.max(mmax * smooth(h, m0, m1));
        let (wsh, wsea) = match self.wsh.as_ref().and_then(|w| w.grid.at(lat, lon)) {
            Some((v, nd)) => (if v.is_finite() { v } else { 1.0 }, nd),
            None => (-1.0, 0.0),
        };
        let wbody = self.wsh.as_ref().and_then(|w| w.body_at(lat, lon)).unwrap_or(0.0);
        let trees = self.trees.as_ref().and_then(|t| t.at(lat, lon)).map(|(v, _)| v).filter(|v| v.is_finite())
            .unwrap_or(-1.0);
        let wlake = self.wsh.as_ref().and_then(|w| w.lake_at(lat, lon)).unwrap_or(0.0);
        let wnear = self.wsh.as_ref().and_then(|w| w.near_at(lat, lon)).unwrap_or(0.0);
        Pt { c, steep, d, g, rd, slope: tan2.sqrt(), tree, h, ever, wsh, wsea, wbody, trees, wlake, wnear }
    }

    fn opacity(&self, d: f64) -> f64 {
        let d = d.clamp(0.0, 6.0);
        let k = (d.floor() as usize).min(5);
        let w = d - k as f64;
        self.p.opacity[k] + (self.p.opacity[k + 1] - self.p.opacity[k]) * w
    }

    fn coarse(&self, px: usize) -> Option<Coarse> {
        let (x0, y0, size) = self.area;
        let t = size / px as f64;
        let mut s = ((self.p.coarse_m / t).round() as usize).max(1);
        s = s.max(px.div_ceil(self.p.coarse_max as usize));
        // (the cover follows the height grid: nodes twice as dense as its spacing resolve it; finer is only cost)
        let u_nodes = ((size / self.uarea.2).ceil() as usize).max(1) * 2;
        s = s.max(px.div_ceil(u_nodes.max(16)));
        let nk = (px - 1) / s + 2;
        let n = nk * nk;
        let (mut c, mut o, mut g, mut rd) = (vec![0.0; n], vec![0.0; n], vec![0.0; n], vec![[0.0; RD]; n]);
        let (mut st, mut hh) = (vec![0.0; n], vec![0.0; n]);
        let mut sl = vec![0.0; n];
        let mut tree = vec![0.0; n];
        let mut ever = vec![0.0; n];
        let (mut wsh, mut wsea, mut wbody, mut trees) = (vec![0.0; n], vec![0.0; n], vec![0.0; n], vec![0.0; n]);
        let mut wlake = vec![0.0; n];
        let mut wnear = vec![0.0; n];
        let mut any = false;
        for r in 0..nk {
            let y = y0 + size - ((r * s) as f64 + 0.5) * t;
            for k in 0..nk {
                let x = x0 + ((k * s) as f64 + 0.5) * t;
                let pt = self.point_slope(x, y);
                let q = r * nk + k;
                sl[q] = pt.slope;
                tree[q] = pt.tree;
                ever[q] = pt.ever;
                wsh[q] = pt.wsh;
                wsea[q] = pt.wsea;
                wbody[q] = pt.wbody;
                trees[q] = pt.trees;
                wlake[q] = pt.wlake;
                wnear[q] = pt.wnear;
                c[q] = pt.c;
                st[q] = pt.steep;
                hh[q] = pt.h;
                o[q] = self.opacity(pt.d);
                g[q] = pt.g;
                rd[q] = pt.rd;
                if pt.c > 1e-4 {
                    any = true;
                }
            }
        }
        let sp = (s as f64 * t).max(1e-6);
        let fl: Vec<f64> = (0..n).map(|q| {
            let (r, k) = (q / nk, q % nk);
            let mut m = 0.0f64;
            for dr in -2i64..=2 {
                for dk in -2i64..=2 {
                    let (r2, k2) = (r as i64 + dr, k as i64 + dk);
                    if (dr, dk) != (0, 0) && r2 >= 0 && k2 >= 0 && (r2 as usize) < nk && (k2 as usize) < nk {
                        let d = ((dr * dr + dk * dk) as f64).sqrt();
                        m = m.max((hh[q] - hh[r2 as usize * nk + k2 as usize]).abs() / (sp * d));
                    }
                }
            }
            m
        }).collect();
        any.then_some(Coarse { s, nk, c, st, h: hh, fl, ever, wsh, wsea, wbody, trees, wlake, wnear, o, g, rd, sl, tree })
    }

    /// The photo with its snow (rgb (px, px, 3), row 0 north, covering the square), or None: no snow on it.
    /// road: an optional (px, px) road slot per texel (0 not a road, 1 + zone * 5 + class: P0..P4 by lanes, tracks, edge;
    /// snowroad.rs): the cover there times the table's share for that slot (None: the roads take the ground's cover).
    pub fn apply_core<'a>(&'a self, img: ArrayView3<u8>, road: Option<ArrayView2<'a, u8>>) -> Option<Array3<u8>> {
        let px = img.shape()[0];
        if px < 2 || img.shape()[1] != px || img.shape()[2] != 3 {
            return None;
        }
        // (the look's own road mask when none is given and it is the texture's size)
        let own_road = self.road.as_ref().filter(|r| r.shape() == [px, px]).map(|r| r.view());
        let road = match road { Some(r) => Some(r), None => own_road };
        let wmask = self.water.as_ref().filter(|r| r.shape() == [px, px]).map(|r| r.as_standard_layout().into_owned());
        let wmask = wmask.as_ref().map(|r| r.as_slice().expect("standard layout"));
        let cg = self.coarse(px)?;
        let (x0, y0, size) = self.area;
        let t = size / px as f64;
        let p = &self.p;
        let m_lat = 111320.0;
        let m_lon = m_lat * self.origin.0.to_radians().dcos();
        let (ex0, ny0) = (self.origin.1 * m_lon + x0, self.origin.0 * m_lat + y0 + size);
        // patch noise weights: a scale finer than ~1.5 texels fades to its mean (it would alias)
        let fade = |scale: f64| (1.0 - 1.5 * t / scale).clamp(0.0, 1.0);
        let (w1, w2) = (p.patch_w * fade(p.patch_m.0), (1.0 - p.patch_w) * fade(p.patch_m.1));
        let wn = (w1 + w2).min(1.0);
        let own = img.as_standard_layout();
        let src = own.as_slice().expect("standard layout");
        let inv255 = 1.0 / 255.0;
        // the photo rules' smoothsteps of a channel value or a channel difference, tabled (the same values)
        let by_v = |a: f64, b: f64| -> Vec<f64> { (0..256).map(|v| smooth(v as f64 * inv255, a, b)).collect() };
        let by_d = |a: f64, b: f64| -> Vec<f64> { (0..511).map(|d| smooth((d as f64 - 255.0) * inv255, a, b)).collect() };
        let (t_dark, t_white, t_wv) = (by_v(p.canopy_v.0, p.canopy_v.1), by_v(p.white_v.0, p.white_v.1),
                                       by_v(p.water_v.0, p.water_v.1));
        let (t_wbg, t_wbr) = (by_d(-0.01, 0.02), by_d(0.03, 0.07));
        let water_hue = |r: usize, g: usize, b: usize| if b > r {
            (1.0 - t_wv[r.max(g).max(b)]) * t_wbg[b + 255 - g] * t_wbr[b + 255 - r] } else { 0.0 };
        // the DEM's water (a hydro-flattened surface) where the photo is no brighter than water and not lush green:
        // rivers and lakes whatever their colour in the photo (a muddy river is grey-brown in the USGS mosaic)
        let (t_fv, t_lush) = (by_v(p.flat_v.0, p.flat_v.1), by_d(0.03, 0.08));
        let flat_water = |r: usize, g: usize, b: usize, fl: f64| {
            (1.0 - smooth(fl, p.flat.0, p.flat.1)) * (1.0 - t_fv[r.max(g).max(b)]) * (1.0 - t_lush[g + 255 - r])
        };
        let node_r = |m: f64| ((m / (cg.s as f64 * t)).round() as usize).max(1);
        let (mut vm, wf, hgr, hgb) = local_value(src, px, cg.s, cg.nk, node_r(p.canopy_r_m), node_r(p.lake_r_m),
                                       &|r, g, b, q| water_hue(r, g, b).max(flat_water(r, g, b, cg.fl[q])));
        // the ground's reference brightness: the local mean, at least a share of the texture's own percentile (a forest
        // wider than the local radius is still darker than the open ground of its texture)
        let vref = p.canopy_pct.1 * value_percentile(src, p.canopy_pct.0);
        for v in vm.iter_mut() {
            *v = v.max(vref);
        }
        // the window rules (a coarse texel: 10 m Sentinel-2, 30 m far tiles): the canopy and the texture read from a 5 x 5
        // texel window, not the texel alone (one texel's JPEG block decided a crown and showed as squares)
        let coarse_w = smooth(t, p.struct_texel.0, p.struct_texel.1);
        let win = (coarse_w > 0.0).then(|| window_stats(src, px, 2));
        let mut woods = self.ground.as_ref().filter(|_| wmask.is_none()).map(|g| Woods::new(g, src, px, self.area, self.uarea.0));
        let mut out = src.to_vec();
        let road_own = road.map(|r| r.as_standard_layout().into_owned());
        let road_s = road_own.as_ref().map(|r| r.as_slice().expect("standard layout"));
        let full = (1.0 + p.bias + p.soft * 0.5) / p.gain;     // cover at which every texel is white
        let lin_k = p.even_scale();
        let lw = LUM;
        let s = cg.s;
        let nk = cg.nk;
        let inv_s = 1.0 / s as f64;
        let mut changed = false;
        // the drift scale's noise (smooth at its 20 m) on a grid of its own, a quarter of its scale apart whatever the
        // cover's grid (a block photo and a far tile sample the same world noise: no seam in the patches), interpolated
        let sn = ((p.patch_m.1 * 0.25 / t).floor() as usize).max(1);
        let nn = (px - 1) / sn + 2;
        let n2: Vec<f64> = if w2 > 0.0 {
            (0..nn * nn).map(|q| {
                let (r, k) = (q / nn, q % nn);
                let ex = ex0 + ((k * sn) as f64 + 0.5) * t;
                let ny = ny0 - ((r * sn) as f64 + 0.5) * t;
                vnoise(ex / p.patch_m.1, ny / p.patch_m.1, 12)
            }).collect()
        } else { Vec::new() };
        let inv_sn = 1.0 / sn as f64;
        let mut rn = vec![0.0f64; nn];
        // the coarse fields along this texel row (vertical lerp once a row; horizontal per texel)
        let mut rows = vec![[0.0f64; 19]; nk];      // c, steep, o, g, slope, tree, vm, water share, height, flat,
                                                    // evergreen share, hue G - R, G - B
        let mut rr = vec![[0.0f64; RD]; nk];
        for i in 0..px {
            let (r0, wy) = (i / s, (i % s) as f64 * inv_s);
            let (a0, a1) = (r0 * nk, (r0 + 1) * nk);
            if (0..nk).all(|k| cg.c[a0 + k] <= 1e-4 && cg.c[a1 + k] <= 1e-4) {
                continue;
            }
            let lv = |v: &[f64], k: usize| v[a0 + k] * (1.0 - wy) + v[a1 + k] * wy;
            for k in 0..nk {
                rows[k] = [lv(&cg.c, k), lv(&cg.st, k), lv(&cg.o, k), lv(&cg.g, k), lv(&cg.sl, k), lv(&cg.tree, k),
                           lv(&vm, k), lv(&wf, k), lv(&cg.h, k), lv(&cg.fl, k), lv(&cg.ever, k), lv(&hgr, k),
                           lv(&hgb, k), lv(&cg.wsh, k), lv(&cg.wsea, k), lv(&cg.wbody, k), lv(&cg.trees, k),
                           lv(&cg.wnear, k), lv(&cg.wlake, k)];
                for q in 0..RD {
                    rr[k][q] = cg.rd[a0 + k][q] * (1.0 - wy) + cg.rd[a1 + k][q] * wy;
                }
            }
            let ny = ny0 - (i as f64 + 0.5) * t;
            if w2 > 0.0 {
                let (b0, wn_y) = ((i / sn) * nn, (i % sn) as f64 * inv_sn);
                for k in 0..nn {
                    rn[k] = n2[b0 + k] * (1.0 - wn_y) + n2[b0 + nn + k] * wn_y;
                }
            }
            for j in 0..px {
                let k0 = j / s;
                if cg.c[a0 + k0] <= 1e-4 && cg.c[a0 + k0 + 1] <= 1e-4 && cg.c[a1 + k0] <= 1e-4
                    && cg.c[a1 + k0 + 1] <= 1e-4 {
                    continue;
                }
                let wx = (j % s) as f64 * inv_s;
                let hl = |f: usize| rows[k0][f] + (rows[k0 + 1][f] - rows[k0][f]) * wx;
                let hr = |f: usize| rr[k0][f] + (rr[k0 + 1][f] - rr[k0][f]) * wx;
                let q = (i * px + j) * 3;
                let (ri, gi, bi) = (src[q] as usize, src[q + 1] as usize, src[q + 2] as usize);
                let (r, g, b) = (ri as f64, gi as f64, bi as f64);
                let mxi = ri.max(gi).max(bi);
                let mx = mxi as f64;
                let mn = r.min(g).min(b);
                let v = mx * inv255;
                let sat = if mx > 0.0 { (mx - mn) / mx } else { 0.0 };
                let vml = hl(6).max(1e-3);
                // steep ground: its darker texels are bare rock, the rest (the photo's snow, firn, light scree) white
                // (a smooth fade of the cover by the height grid's slope left soft brown smudges a grid cell wide)
                let rock = 1.0 - smooth(v / vml, p.rock_rel.0, p.rock_rel.1);
                let mut c = hl(0) * (1.0 - (1.0 - hl(1)) * rock);
                let mut road_zone: Option<usize> = None;
                if let Some(rm) = road_s {
                    let k = rm[i * px + j] as usize;
                    if (1..=ROAD_SLOTS).contains(&k) {
                        c *= hr(k - 1);
                        road_zone = Some((k - 1) / ROAD_CLASSES);
                    }
                }
                // partial cover: world-anchored patches where the texel can show them, else an even share (a road's
                // share is the traffic's, even across it: no grass-tip patches)
                let a = if wn <= 0.0 || road_zone.is_some() {
                    p.even(c, lin_k)
                } else if c >= full && wn >= 1.0 {
                    1.0
                } else {
                    let a_lin = p.even(c, lin_k);
                    let ex = ex0 + (j as f64 + 0.5) * t;
                    let mut n = 0.0;
                    if w1 > 0.0 { n += w1 * vnoise(ex / p.patch_m.0, ny / p.patch_m.0, 11); }
                    if w2 > 0.0 {
                        let (kn, wxn) = (j / sn, (j % sn) as f64 * inv_sn);
                        n += w2 * (rn[kn] + (rn[kn + 1] - rn[kn]) * wxn);
                    }
                    let a_noise = ((c * p.gain - p.bias - n / wn) / p.soft + 0.5).clamp(0.0, 1.0);
                    wn * a_noise + (1.0 - wn) * a_lin
                };
                // (a lake's ice has no patches, at no texel size: its share is the even one, as a sheet's near the car, or far
                // tiles of two sizes and the sheets beside them differ: 11 levels at Gull Lake, 2027-01-01)
                let a_ice = p.even(c, lin_k);
                if a <= 0.0 && (a_ice <= 0.0 || ice_white(hr(ICE_SLOT), hr(ICE_WIDE), hl(18)) <= 0.0) {
                    continue;
                }
                // the colour the crown and texture rules read: the texel's own, or at coarse texels its window's
                let (cr, cgg, cb, cv, cvar) = match &win {
                    Some(w) => {
                        let o = i * px + j;
                        let m = |x: f64, y: f32| x + (y as f64 - x) * coarse_w;
                        (m(r, w.r[o]), m(g, w.g[o]), m(b, w.b[o]), m(v, w.v[o]) , w.cv[o] as f64)
                    }
                    None => (r, g, b, v, 0.0),
                };
                let tree = hl(5);
                let ice = || ice_white(hr(ICE_SLOT), hr(ICE_WIDE), hl(18));
                // water first (it wins over a crown): the map's where known; else the photo's dark blue water, or a
                // hydro-flattened DEM surface where the photo is no brighter than water (a lake whatever its colour).
                // Each texel is asked once whether it is water (0..1), and its body whether that is still water, a lake
                // (0..1, the sea's share taken off; calm: by the pack alone, open_more); what is frozen of it is the lake's
                // state alone (water_split)
                let sea_at = |known: f64| known.max(1.0 - smooth(hl(8), p.sea_h.0, p.sea_h.1));
                let hue = || water_hue(ri, gi, bi) * (1.0 - smooth(hl(4), p.water_slope.0, p.water_slope.1));
                let (water, lake, still, calm) = if let Some(wm) = wmask {
                    // the map's water: authoritative where it is known
                    match wm[i * px + j] {
                        WATER_MOVING | WATER_SEA => (1.0, 1.0, 0.0, 0.0),
                        WATER_STILL => (1.0, 1.0, 1.0, 1.0),
                        _ => (0.0, 0.0, 0.0, 0.0),
                    }
                } else if self.wsh.is_some() && hl(13) >= 0.0 {
                    // JRC's water share where the pack is had
                    let ph = WaterPhoto { dim: 1.0 - t_fv[mxi], hue: hue(), gr: (g - r) * inv255, gb: (cgg - cb) * inv255,
                                          cvar, rel: v / vml };
                    let (water, lake, body) = pack_water(hl(13), hl(17), hl(15), &ph);
                    let still = if lake > 0.0 && body > 0.0 { body * (1.0 - sea_at(hl(14))) } else { 0.0 };
                    (water, lake, still, body * (1.0 - hl(14)))
                } else {
                    // (the DEM's water only as part of a wide body: the water share round it, blurred over lake_r_m,
                    // so a quantized plateau a grid node or two wide never shows as a pale rectangle in a forest)
                    let lake = smooth(hl(7), p.lake_frac.0, p.lake_frac.1);
                    let dem = flat_water(ri, gi, bi, hl(9)) * (1.0 - smooth(cvar, p.flat_cv.0, p.flat_cv.1)) * lake;
                    let water = hue().max(dem);
                    // open: the sea (by height) and moving water (a narrow body: a river, a canal)
                    let still = if water > 0.0 && lake > 0.0 { lake * (1.0 - sea_at(0.0)) } else { 0.0 };
                    (water, water, still, still)
                };
                // ice_w: frozen, snow-covered still water, flat and as bright as a field; open_w: open water under a winter
                // sky, darker than the summer photo's
                // (a road over a lake, a bridge or a causeway, is none of its ice: it is drawn as if the lake were open)
                let frozen = if calm > 0.0 && road_zone.is_none() { ice() } else { 0.0 };
                if a <= 0.0 && frozen <= 0.0 {
                    continue;
                }
                // A lake's texel has two looks, as it is open and as it is all frozen, and between them goes evenly with its ice:
                // no step of the snow sees half a state, so the photo's seams and crowns show no more at some ice than at none
                // or full, and no texel darkens as the ice grows unless it is darker frozen.
                let photo = [0usize, 1, 2].map(|ch| src[q + ch] as f64);
                let mut looks = [photo; 2];
                let mut drawn = false;
                for (state, look) in [0.0f64, 1.0].into_iter().zip(looks.iter_mut()) {
                    if state != frozen && !(frozen > 0.0 && frozen < 1.0) {
                        continue;
                    }
                    // (a road is told by the photo's first rule, and so is all water without a snow table; full: only by cells JRC
                    // measured, not the open sea's)
                    let more = if wmask.is_some() || self.wsh.is_none() || road_zone.is_some() || self.field.is_none() { 0.0 } else {
                        let full = smooth(hl(13), PACK_FULL.0, PACK_FULL.1) * (1.0 - hl(14));
                        open_more(water, lake, full, calm, state)
                    };
                    // (a wood in the lake is no part of it)
                    let lake = match &mut woods {
                        Some(woods) if still * state > 0.0 => lake * (1.0 - woods.at(i, j, (cr, cgg, cb))),
                        _ => lake,
                    };
                    let (ice_w, open_w) = water_split(water, lake, still, state);
                    let a = a + (a_ice - a) * ice_w;
                    if a <= 0.0 {
                        continue;       // (this look is the photo's own)
                    }
                    // (and over the map's lake it keeps the photo's own colour, neither white nor as dark as the water)
                    let over_lake = road_zone.is_some() && wmask.is_some_and(|wm| wm[i * px + j] == WATER_STILL);
                    // (how far the further open water lies over all that is drawn below, so that the two open shares add up)
                    let over = if more > 0.0 { (more / (1.0 - open_w).max(1e-9)).min(1.0) } else { 0.0 };
                    let open_w = if over_lake { 0.0 } else { open_w };
                    let is_water = water + (lake - water) * (still * state);
                    let mut keep_mul = if over_lake { 0.0 } else { 1.0 - open_w };
                    // a crown (green, darker than the stand round it or simply dark): an evergreen one keeps most of its
                    // colour (near black under snow); a deciduous one is a bare crown over the snow, a light grey-brown
                    // (the evergreen share: the climate's, the mountains' conifers; snow_evergreen)
                    let mut crown_k = 0.0f64;
                    let mut bare_t = 0.0f64;
                    // (the hue: the texel's own blended with the blurred one round it; the blurred one alone at coarse texels)
                    let hw = 0.5 + 0.5 * coarse_w;
                    let gr = (cgg - cr) * inv255 * (1.0 - hw) + hl(11) * hw;
                    let gb = (cgg - cb) * inv255 * (1.0 - hw) + hl(12) * hw;
                    if gr > p.canopy_green.0 && tree > 0.0 && is_water < 1.0 {
                        let green = smooth(gr, p.canopy_green.0, p.canopy_green.1) * smooth(gb, p.canopy_gb.0, p.canopy_gb.1);
                        if green > 0.0 {
                            let rel = 1.0 - smooth(cv / vml, p.canopy_rel.0, p.canopy_rel.1);
                            let dark = 1.0 - t_dark[((cv * 255.0).round() as usize).min(255)];
                            let canopy = green * smooth(rel.max(dark), 0.15, 0.6) * tree * (1.0 - is_water);
                            let ever = hl(10).clamp(0.0, 1.0);
                            crown_k = canopy * p.canopy_keep * ever;
                            bare_t = canopy * (1.0 - ever) * p.bare_k;
                        }
                    }
                    // a leafless stand in a leaf-off photo (brown or grey, textured, darker than the open ground round it,
                    // at a coarse texel): a bare crown too (a field as dark is smooth, and goes white)
                    if coarse_w > 0.0 && tree > 0.0 && is_water < 1.0 && gb - gr > -0.01 {
                        let stand = smooth(cvar, 0.04, 0.08) * (1.0 - smooth(v / vml, 0.75, 0.97)) * tree * coarse_w
                            * (1.0 - is_water);
                        bare_t = bare_t.max(stand * p.bare_k);
                    }
                    // the leaf pack's tree cover: in a forested cell the darker half of the texels (crowns and their
                    // shadows, a leaf-off photo's brown stand included) are crowns, split by the evergreen share
                    let tc = hl(16);
                    if tc > 0.0 && tree > 0.0 && is_water < 1.0 {
                        let prior = smooth(tc, 0.3, 0.7) * (1.0 - smooth(v / vml, 0.85, 1.1)) * tree * (1.0 - is_water)
                            * (1.0 - t_white[mxi]);
                        let ever = hl(10).clamp(0.0, 1.0);
                        crown_k = crown_k.max(prior * p.canopy_keep * ever);
                        bare_t = bare_t.max(prior * (1.0 - ever) * p.bare_k);
                    }
                    // a textured coarse texel's darker part (a town's streets, alleys, roofs' shaded sides) keeps some of
                    // its colour; smooth ground (yards, parks, fields, ski runs) goes white
                    let mut dark_k = crown_k;
                    if coarse_w > 0.0 && tree > 0.0 {
                        let darker = 1.0 - smooth(v / vml, 0.9, 1.15);
                        dark_k = dark_k.max(p.struct_keep * smooth(cvar, p.struct_cv.0, p.struct_cv.1) * darker * tree
                                            * coarse_w * (1.0 - is_water) * (1.0 - bare_t / p.bare_k.max(1e-6)));
                    }
                    keep_mul *= 1.0 - dark_k;
                    if v > p.white_v.0 {
                        keep_mul *= 1.0 - t_white[mxi] * (1.0 - smooth(sat, p.white_sat, p.white_sat * 2.0));
                    }
                    let amt = a * hl(2) * keep_mul;
                    // (open water in winter: Sentinel-2 shows open rivers near black between white banks, the low sun and
                    // the dark sky they mirror; the summer photo's is grey-brown)
                    let water_dim = 1.0 - p.open_dark * open_w * c.min(1.0);
                    if amt <= 0.0 && water_dim >= 1.0 && over <= 0.0 {
                        continue;       // (the photo's own)
                    }
                    let lum = (lw.0 * r + lw.1 * g + lw.2 * b) * inv255;
                    let age = (hl(3) + road_zone.map_or(0.0, |z| ROAD_AGE[z])).clamp(0.0, 3.0);
                    let colour = p.snow_colour(age);
                    let sh = p.snow_shade(lum, ice_w);
                    let dim = (1.0 - p.ever_dark * crown_k * c.min(1.0)) * water_dim;
                    let sh = sh * road_zone.map_or(1.0, |z| ROAD_DIM[z]);
                    let amt = amt.max(0.0);
                    let bt = bare_t * c.min(1.0);
                    // (a bare stand keeps its texture: crowns and gaps, lighter and darker than the stand's mean)
                    let bare_tex = (v / vml).clamp(0.5, 1.4);
                    let bed = ice_w * smooth(amt, 0.0, ICE_BED_BY);
                    for (ch, part) in look.iter_mut().enumerate() {
                        let snow = colour[ch] * sh;
                        let col = snow + (p.bare[ch] * bare_tex - snow) * bt;
                        let sv = photo[ch];
                        let under = sv + (ICE_BED[ch] - sv) * bed;
                        let mut x = (under + (col - under) * amt) * dim;
                        if over > 0.0 {         // (an open lake's water is never brighter than what it hides)
                            x += ((sv * (1.0 - p.open_dark * c.min(1.0))).min(x) - x) * over;
                        }
                        *part = x;
                    }
                    drawn = true;
                }
                if !drawn {
                    continue;
                }
                for ch in 0..3 {
                    let [open, iced] = [looks[0][ch], looks[1][ch]];
                    let x = if frozen <= 0.0 { open } else if frozen >= 1.0 { iced } else { open + (iced - open) * frozen };
                    out[q + ch] = (x + 0.5).floor().clamp(0.0, 255.0) as u8;
                }
                changed = true;
            }
        }
        let out = Array3::from_shape_vec((px, px, 3), out).expect("sized");
        changed.then_some(out)
    }

    /// Cover (0..255) and depth bin (0..6) at frame points (xs, ys) (the terrain block's samples: surface.py sends
    /// deep-covered ones to the snow layer); the same values the photo's grid gives there.
    pub fn sample_core(&self, xs: &[f64], ys: &[f64]) -> (Vec<u8>, Vec<u8>) {
        let mut cov = Vec::with_capacity(xs.len());
        let mut dep = Vec::with_capacity(xs.len());
        for (&x, &y) in xs.iter().zip(ys) {
            let (c, d, _, _) = self.point(x, y);
            cov.push((c * 255.0 + 0.5).floor().clamp(0.0, 255.0) as u8);
            dep.push(if c > 1e-4 { (d + 0.5).floor().clamp(0.0, 6.0) as u8 } else { 0 });
        }
        (cov, dep)
    }
}

/// Round each coarse node (nk x nk, s texels apart): the photo's mean value (max channel, 0..1) over a box of rv
/// nodes, and its share of water-coloured texels (water(r, g, b): 0..1) over a box of rw nodes (edges clamped).
fn local_value(src: &[u8], px: usize, s: usize, nk: usize, rv: usize, rw: usize,
               water: &dyn Fn(usize, usize, usize, usize) -> f64) -> (Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>) {
    let mut cell = vec![0.0f64; nk * nk];
    let mut wet = vec![0.0f64; nk * nk];
    let mut cgr = vec![0.0f64; nk * nk];       // mean G - R, G - B (0..1): the hue the crown test reads
    let mut cgb = vec![0.0f64; nk * nk];
    let half = s / 2;
    for a in 0..nk {
        let i0 = (a * s).saturating_sub(half).min(px - 1);
        let i1 = (a * s + s - half).clamp(i0 + 1, px);
        for b in 0..nk {
            let j0 = (b * s).saturating_sub(half).min(px - 1);
            let j1 = (b * s + s - half).clamp(j0 + 1, px);
            let mut sum = 0u64;
            let mut w = 0.0f64;
            let (mut sgr, mut sgb) = (0i64, 0i64);
            for i in i0..i1 {
                for j in j0..j1 {
                    let q = (i * px + j) * 3;
                    let (r, g, bb) = (src[q], src[q + 1], src[q + 2]);
                    sum += r.max(g).max(bb) as u64;
                    sgr += g as i64 - r as i64;
                    sgb += g as i64 - bb as i64;
                    w += water(r as usize, g as usize, bb as usize, a * nk + b);
                }
            }
            let n = ((i1 - i0) * (j1 - j0)) as f64;
            cell[a * nk + b] = sum as f64 / (n * 255.0);
            wet[a * nk + b] = w / n;
            cgr[a * nk + b] = sgr as f64 / (n * 255.0);
            cgb[a * nk + b] = sgb as f64 / (n * 255.0);
        }
    }
    // (the hue blurred over a node each way: a source mosaic's JPEG chroma blocks, 8-16 texels, never decide a crown)
    (box_nodes(&cell, nk, rv), box_nodes(&wet, nk, rw), box_nodes(&cgr, nk, 1), box_nodes(&cgb, nk, 1))
}

/// The mean of a box of r nodes each way (edges clamped: the box shrinks), by running sums along rows, then columns.
fn box_nodes(cell: &[f64], nk: usize, r: usize) -> Vec<f64> {
    let mut tmp = vec![0.0f64; nk * nk];
    let mut pre = vec![0.0f64; nk + 1];
    for a in 0..nk {
        for b in 0..nk {
            pre[b + 1] = pre[b] + cell[a * nk + b];
        }
        for b in 0..nk {
            let (b0, b1) = (b.saturating_sub(r), (b + r).min(nk - 1));
            tmp[a * nk + b] = (pre[b1 + 1] - pre[b0]) / (b1 - b0 + 1) as f64;
        }
    }
    let mut out = vec![0.0f64; nk * nk];
    for b in 0..nk {
        for a in 0..nk {
            pre[a + 1] = pre[a] + tmp[a * nk + b];
        }
        for a in 0..nk {
            let (a0, a1) = (a.saturating_sub(r), (a + r).min(nk - 1));
            out[a * nk + b] = (pre[a1 + 1] - pre[a0]) / (a1 - a0 + 1) as f64;
        }
    }
    out
}

/// A texel's (2 r + 1)^2 window (edges clamped: the window shrinks): its mean R, G, B, value (max channel, 0..1) and
/// the value's coefficient of variation, by column sums kept down the rows.
struct Window {
    r: Vec<f32>,
    g: Vec<f32>,
    b: Vec<f32>,
    v: Vec<f32>,
    cv: Vec<f32>,
}

fn window_stats(src: &[u8], px: usize, rad: usize) -> Window {
    let n = px * px;
    let mut w = Window { r: vec![0.0; n], g: vec![0.0; n], b: vec![0.0; n], v: vec![0.0; n], cv: vec![0.0; n] };
    // column sums over the rows i - rad ..= i + rad: r, g, b, v, v^2 (integers)
    let mut col = vec![[0u64; 5]; px];
    let add = |col: &mut Vec<[u64; 5]>, i: usize, sign: bool| {
        for j in 0..px {
            let q = (i * px + j) * 3;
            let (r, g, b) = (src[q] as u64, src[q + 1] as u64, src[q + 2] as u64);
            let v = r.max(g).max(b);
            let e = [r, g, b, v, v * v];
            for k in 0..5 {
                if sign { col[j][k] += e[k] } else { col[j][k] -= e[k] }
            }
        }
    };
    for i in 0..rad.min(px - 1) {
        add(&mut col, i, true);
    }
    for i in 0..px {
        if i + rad < px {
            add(&mut col, i + rad, true);
        }
        if i > rad {
            add(&mut col, i - rad - 1, false);
        }
        let rows = (i + rad).min(px - 1) + 1 - i.saturating_sub(rad);
        // running sums along the row
        let mut run = [0u64; 5];
        for c in col.iter().take(rad.min(px - 1)) {
            for k in 0..5 { run[k] += c[k] }
        }
        for j in 0..px {
            if j + rad < px {
                for k in 0..5 { run[k] += col[j + rad][k] }
            }
            if j > rad {
                for k in 0..5 { run[k] -= col[j - rad - 1][k] }
            }
            let cols = (j + rad).min(px - 1) + 1 - j.saturating_sub(rad);
            let cnt = (rows * cols) as f64;
            let o = i * px + j;
            let (mr, mg, mb, mv) = (run[0] as f64 / cnt, run[1] as f64 / cnt, run[2] as f64 / cnt, run[3] as f64 / cnt);
            let var = (run[4] as f64 / cnt - mv * mv).max(0.0);
            w.r[o] = mr as f32;
            w.g[o] = mg as f32;
            w.b[o] = mb as f32;
            w.v[o] = (mv / 255.0) as f32;
            w.cv[o] = if mv > 1.0 { (var.sqrt() / mv) as f32 } else { 0.0 };
        }
    }
    w
}

/// The q-quantile (0..1) of the photo's value (max channel, 0..1), from its histogram.
fn value_percentile(src: &[u8], q: f64) -> f64 {
    let mut hist = [0u64; 256];
    for px in src.chunks_exact(3) {
        hist[px[0].max(px[1]).max(px[2]) as usize] += 1;
    }
    let n: u64 = hist.iter().sum();
    let want = ((n as f64) * q.clamp(0.0, 1.0)).ceil() as u64;
    let mut acc = 0u64;
    for (v, &h) in hist.iter().enumerate() {
        acc += h;
        if acc >= want.max(1) {
            return v as f64 / 255.0;
        }
    }
    1.0
}

fn gradient(u: &Array2<f64>, sp: f64) -> (Array2<f64>, Array2<f64>) {
    let (ny, nx) = (u.shape()[0], u.shape()[1]);
    let d = |a: usize, n: usize, f: &dyn Fn(usize) -> f64| -> f64 {
        if n < 2 { 0.0 } else if a == 0 { (f(1) - f(0)) / sp } else if a == n - 1 { (f(n - 1) - f(n - 2)) / sp }
        else { (f(a + 1) - f(a - 1)) / (2.0 * sp) }
    };
    let gx = Array2::from_shape_fn((ny, nx), |(j, i)| d(i, nx, &|q| u[[j, q]]));
    let gy = Array2::from_shape_fn((ny, nx), |(j, i)| d(j, ny, &|q| u[[q, i]]));
    (gx, gy)
}

#[pymethods]
impl SnowLook {
    /// area (x0, y0, size): the texture's square (frame m); origin (lat0, lon0): the frame's; u: the height grid
    /// (frame z, [j north, i east]) at uarea (ux0, uy0, spacing); geo (lat, lon, zoff, ela): G x G grids over the
    /// square (row 0 north, corner to corner); field: None or (res, ci0, cj0, idx (nj, ni) int32, tables (n, 8, 4)
    /// int32 (S1's (n, rows, 8)), counts (n, 17) int32: rows, then the road shares of the 15 (zone, class) slots in
    /// eighths, then lake ice (S1's is in its rows)); params: snowcover.PARAMS; road: the texture's road slot per texel (px x px uint8: 0 none, 1 + zone * 5 +
    /// class), or None. ground: (heights, x0, y0, spacing) (Ground), or None: no wood is told from a frozen lake.
    #[new]
    #[pyo3(signature = (area, origin, u, uarea, geo, field, params, road=None, water=None, leaf=None, wsh=None,
                        trees=None, ground=None))]
    #[allow(clippy::type_complexity, clippy::too_many_arguments)]
    fn new(area: (f64, f64, f64), origin: (f64, f64), u: PyReadonlyArray2<'_, f64>, uarea: (f64, f64, f64),
           geo: (PyReadonlyArray2<'_, f64>, PyReadonlyArray2<'_, f64>, PyReadonlyArray2<'_, f64>,
                 PyReadonlyArray2<'_, f64>, PyReadonlyArray2<'_, f64>),
           field: Option<(f64, i64, i64, PyReadonlyArray2<'_, i32>, PyReadonlyArray3<'_, i32>, PyReadonlyArray2<'_, i32>)>,
           params: PyReadonlyArray1<'_, f64>, road: Option<PyReadonlyArray2<'_, u8>>,
           water: Option<PyReadonlyArray2<'_, u8>>, leaf: Option<PackGridArg<'_>>,
           wsh: Option<PackGridArg<'_>>, trees: Option<PackGridArg<'_>>,
           ground: Option<(PyReadonlyArray2<'_, f64>, f64, f64, f64)>) -> PyResult<Self> {
        let p = SnowParams::from_slice(params.as_slice()?)?;
        let u = u.as_array().to_owned();
        let g = [geo.0.as_array().to_owned(), geo.1.as_array().to_owned(), geo.2.as_array().to_owned(),
                 geo.3.as_array().to_owned(), geo.4.as_array().to_owned()];
        if u.shape()[0] < 2 || u.shape()[1] < 2 || !(uarea.2 > 0.0) || !(area.2 > 0.0)
            || g.iter().any(|a| a.shape() != g[0].shape() || a.shape()[0] < 2 || a.shape()[1] < 2) {
            return Err(PyValueError::new_err("SnowLook: a 2 x 2 height grid or larger, spacing > 0, five geo grids alike"));
        }
        let field = match field {
            Some((res, ci0, cj0, idx, tables, counts)) => Some(SnowField::new(res, ci0, cj0, idx.as_array(),
                                                                               tables.as_array(), counts.as_array())?),
            None => None,
        };
        let (gx, gy) = gradient(&u, uarea.2);
        let road = road.map(|r| r.as_array().to_owned());
        let water = water.map(|r| r.as_array().to_owned());
        let (leaf, wsh, trees) = (pack_grid(leaf)?, pack_grid(wsh)?.map(WaterShare::new), pack_grid(trees)?);
        let ground = match ground {
            Some((h, x0, y0, step)) if h.as_array().dim().0 >= 2 && h.as_array().dim().1 >= 2 && step > 0.0 =>
                Some(Ground::new(&h.as_array().to_owned(), x0, y0, step)),
            Some(_) => return Err(PyValueError::new_err("SnowLook: the ground: a 2 x 2 grid of heights or larger, spacing > 0")),
            None => None,
        };
        Ok(SnowLook { area, origin, u, gx, gy, uarea, geo: g, field, p, road, water, leaf, wsh, trees, ground })
    }

    /// The photo with its snow, or None (no texel changed). road: see apply_core.
    #[pyo3(signature = (rgb, road=None))]
    fn apply<'py>(&self, py: Python<'py>, rgb: PyReadonlyArray3<'py, u8>, road: Option<PyReadonlyArray2<'py, u8>>)
                  -> PyResult<Option<Bound<'py, PyArray3<u8>>>> {
        let a = rgb.as_array();
        let rm = road.as_ref().map(|r| r.as_array());
        if a.shape()[0] != a.shape()[1] || a.shape()[2] != 3 || rm.is_some_and(|r| r.shape() != &a.shape()[..2]) {
            return Err(PyValueError::new_err("SnowLook.apply: a square RGB texture, a road mask of its size"));
        }
        let out = py.detach(|| self.apply_core(a, rm));
        Ok(out.map(|o| o.into_pyarray(py)))
    }

    /// (cover uint8 0..255, depth bin uint8) at frame points xs, ys (sample_core).
    fn sample<'py>(&self, py: Python<'py>, xs: PyReadonlyArray1<'py, f64>, ys: PyReadonlyArray1<'py, f64>)
                   -> PyResult<(Bound<'py, PyArray1<u8>>, Bound<'py, PyArray1<u8>>)> {
        let (x, y) = (xs.as_slice()?, ys.as_slice()?);
        if x.len() != y.len() {
            return Err(PyValueError::new_err("SnowLook.sample: xs and ys of one length"));
        }
        let (c, d) = py.detach(|| self.sample_core(x, y));
        Ok((c.into_pyarray(py), d.into_pyarray(py)))
    }

    /// What the lakes' ice is decided by at frame points xs, ys: (n, 6) of the latitude, the longitude, the water share
    /// pack's share, its wide lake's and its still water's there (WaterShare), and how far the ground stands out of the water
    /// round it (m; NaN: not known). For the tests: two textures that share a point have the same.
    fn lake_at<'py>(&self, py: Python<'py>, xs: PyReadonlyArray1<'py, f64>, ys: PyReadonlyArray1<'py, f64>)
                    -> PyResult<Bound<'py, PyArray2<f64>>> {
        let (xs, ys) = (xs.as_slice()?, ys.as_slice()?);
        if xs.len() != ys.len() {
            return Err(PyValueError::new_err("SnowLook.lake_at: xs and ys of one length"));
        }
        let (x0, y0, size) = self.area;
        let gn = (self.geo[0].shape()[0] - 1) as f64;
        Ok(Array2::from_shape_fn((xs.len(), 6), |(k, q)| {
            let (x, y) = (xs[k], ys[k]);
            match q {
                0 | 1 => bil(&self.geo[q].view(), (y0 + size - y) / size * gn, (x - x0) / size * gn),
                5 => self.ground.as_ref().map_or(f64::NAN, |g| g.rise_at(x, y)),
                _ => {
                    let at = self.point_slope(x, y);
                    [at.wsh, at.wlake, at.wbody][q - 2]
                }
            }
        }).into_pyarray(py))
    }

    /// The sheets of ice of lake tiles: (tiles, 4) uint8 of (r, g, b, 255), sRGB, or zeros where the water stays water.
    /// xs, ys, zs: the tiles' points (near_ice_points, per_tile of them each, tile after tile), moving: 1 where one lies in
    /// moving water (sheet.rs).
    fn lake_sheet<'py>(&self, py: Python<'py>, xs: PyReadonlyArray1<'py, f64>, ys: PyReadonlyArray1<'py, f64>,
                       zs: PyReadonlyArray1<'py, f64>, moving: PyReadonlyArray1<'py, u8>, per_tile: usize)
                       -> PyResult<Bound<'py, PyArray2<u8>>> {
        let (xs, ys, zs, moving) = (xs.as_slice()?, ys.as_slice()?, zs.as_slice()?, moving.as_slice()?);
        if per_tile == 0 || xs.len() % per_tile != 0 || [ys.len(), zs.len(), moving.len()].iter().any(|&n| n != xs.len()) {
            return Err(PyValueError::new_err("SnowLook.lake_sheet: xs, ys, zs and moving of one length, per_tile points a tile"));
        }
        let out = py.detach(|| self.lake_sheet_core(xs, ys, zs, moving, per_tile));
        Ok(out.into_pyarray(py))
    }

    /// Any snow on the square at all (the coarse grid of a px texture)?
    fn any(&self, px: usize) -> bool {
        px >= 2 && self.coarse(px).is_some()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RES: f64 = 0.25;
    const CELL: (i64, i64) = (400, 170);        // the raster's north-west cell

    /// A water share pack of these cells.
    fn water(v: Array2<u8>, north: f64, west: f64, res: f64) -> WaterShare {
        WaterShare::new(PackGrid { v, north, west, res, scale: 250.0, nodata: Some(255) })
    }

    /// An S1 field of nj x ni cells, each (the maps know lakes in it, its small lakes' share, its wide lakes'): full snow
    /// at 150 to 450 m.
    fn field(ni: usize, cells: &[(bool, i32, i32)]) -> SnowField {
        let n = cells.len();
        let tables = Array3::from_shape_fn((n, 3, S1_COLS), |(t, r, q)| {
            [150 * (r as i32 + 1), 8, 4, 8, 4, 0, cells[t].1, cells[t].2][q]
        });
        let counts = Array2::from_shape_fn((n, COUNTS), |(t, k)| match k {
            0 => 3,
            k if k == COUNTS - 1 => cells[t].0 as i32,
            _ => 0,
        });
        let idx = Array2::from_shape_fn((n / ni, ni), |(j, i)| (j * ni + i) as i32);
        SnowField::new(RES, CELL.0, CELL.1, idx.view(), tables.view(), counts.view()).unwrap()
    }

    /// (small, wide) at 183 m, x cells east and y cells south of the north-west cell's centre.
    fn ice(f: &SnowField, x: f64, y: f64) -> (f64, f64) {
        let lon = (CELL.0 as f64 + 0.5 + x) * RES - 180.0;
        let lat = 90.0 - (CELL.1 as f64 + 0.5 + y) * RES;
        let rd = f.at_s1(f.s1.as_ref().unwrap(), lat, lon, 183.0, 0.0).3;
        (rd[ICE_SLOT], rd[ICE_WIDE])
    }

    #[test]
    fn a_seen_lake_is_not_iced_by_the_cell_next_door() {
        // hard frost everywhere; a great lake's cell seen open, the shore's cells south and east of it without a lake
        // on the maps: their wide share is the model's
        let f = field(2, &[(true, 8, 0), (false, 8, 6), (false, 8, 6), (false, 8, 6)]);
        assert!(ice(&f, 0.0, 0.22).1 < 1e-9, "a fifth of a cell south of its centre: {:?}", ice(&f, 0.0, 0.22));
        for a in 0..=10 {
            for b in 0..=10 {
                let (x, y) = (a as f64 * 0.05, b as f64 * 0.05);
                let got = ice(&f, x, y);
                assert!((got.0 - 1.0).abs() < 1e-9 && got.1 < 1e-9, "in its own cell, {x} {y}: {got:?}");
            }
        }
        assert!(ice(&f, 0.0, 0.6).1 < 1e-9, "its bay past the cell's edge: {:?}", ice(&f, 0.0, 0.6));
        assert!((ice(&f, 0.0, 1.0).1 - 0.75).abs() < 1e-9, "a lake in the middle of the other cell: the model's");
        // ... and a lake seen frozen is not opened by them
        let f = field(2, &[(true, 0, 6), (false, 0, 0), (false, 0, 0), (false, 0, 0)]);
        for (x, y) in [(0.0, 0.22), (0.3, 0.45), (0.5, 0.5), (0.6, 0.0)] {
            assert!((ice(&f, x, y).1 - 0.75).abs() < 1e-9, "{x} {y}: {:?}", ice(&f, x, y));
        }
    }

    #[test]
    fn an_open_lake_is_not_iced_by_the_frozen_ones_next_door() {
        // a great lake seen open, the inland lakes of the cells west and south of it seen frozen
        let f = field(2, &[(true, 8, 8), (true, 8, 0), (true, 8, 8), (true, 8, 8)]);
        for a in 0..=10 {
            for b in 0..=10 {
                let (x, y) = (1.0 - a as f64 * 0.05, b as f64 * 0.05);
                assert!(ice(&f, x, y).1 < 1e-9, "in its own cell, {x} {y}: {:?}", ice(&f, x, y));
            }
        }
        // ... theirs come in past its edge, without a step, and hold in the middle of their cells
        let line: Vec<f64> = (0..=1000).map(|k| ice(&f, 1.0 - k as f64 / 1000.0, 0.0).1).collect();
        assert!(line.windows(2).all(|w| w[1] >= w[0] - 1e-12 && w[1] - w[0] < 0.02), "{line:?}");
        assert!(line[700] > 0.6 && (line[1000] - 1.0).abs() < 1e-9);
    }

    /// field(), some of its cells without cover: (cell's index in the raster, Some: a lake on the maps, its table bare;
    /// None: not loaded).
    fn bare(mut f: SnowField, cells: &[(usize, Option<()>)]) -> SnowField {
        let ni = f.idx.shape()[1];
        for &(k, lake) in cells {
            match lake {
                Some(()) => {
                    f.snowy[k] = false;
                    for r in f.s1.as_mut().unwrap()[k].iter_mut() {
                        (r[1], r[3]) = (0.0, 0.0);
                    }
                }
                None => f.idx[[k / ni, k % ni]] = UNKNOWN,
            }
        }
        f
    }

    #[test]
    fn a_lakes_cell_without_snow_still_speaks() {
        let cells = [(true, 0, 0), (true, 0, 0), (false, 8, 6), (false, 8, 6)];
        let f = bare(field(2, &cells), &[(0, Some(())), (1, Some(()))]);
        for (x, y) in [(0.0, 0.2), (0.5, 0.45), (0.3, 0.5), (1.0, 0.6)] {
            assert!(ice(&f, x, y).1 < 1e-9, "{x} {y}: {:?}", ice(&f, x, y));
            assert!((ice(&f, x, y).0 - 1.0).abs() < 1e-9, "the small lakes': the cells' that have snow");
        }
        assert!((ice(&f, 0.0, 1.0).1 - 0.75).abs() < 1e-9);
        // ... and its snow, depth and age are those of a field without it
        let mut none = field(2, &cells);
        none.idx.row_mut(0).fill(-1);
        for y in [0.2, 0.5, 0.8] {
            let at = |f: &SnowField| f.at_s1(f.s1.as_ref().unwrap(), 90.0 - (CELL.1 as f64 + 0.5 + y) * RES,
                                             (CELL.0 as f64 + 0.8) * RES - 180.0, 183.0, 0.1);
            let (a, b) = (at(&f), at(&none));
            assert_eq!((a.0, a.1, a.2), (b.0, b.1, b.2));
            assert_eq!(a.3[..ICE_WIDE], b.3[..ICE_WIDE]);
        }
        // seen frozen, beside a mild cell with the snow
        let f = bare(field(2, &[(true, 0, 8), (true, 0, 8), (false, 0, 0), (false, 0, 0)]), &[(0, Some(())), (1, Some(()))]);
        assert!((ice(&f, 0.0, 0.6).1 - 1.0).abs() < 1e-9);
    }

    #[test]
    fn a_cell_not_loaded_is_not_the_models() {
        let f = bare(field(2, &[(false, 8, 6), (false, 8, 6), (false, 8, 6), (false, 8, 6)]), &[(0, None), (1, None)]);
        for (x, y) in [(0.0, 0.2), (0.5, 0.45), (0.3, 0.5), (1.0, 0.6)] {
            assert!(ice(&f, x, y).1 < 1e-9, "{x} {y}: {:?}", ice(&f, x, y));
        }
        assert!((ice(&f, 0.0, 1.0).1 - 0.75).abs() < 1e-9, "its own middle: the model's");
        // a lake seen frozen next to it holds to its edge and a sixth past it
        let f = bare(field(2, &[(true, 8, 8), (false, 8, 6), (true, 8, 8), (false, 8, 6)]), &[(1, None), (3, None)]);
        for x in [0.0, 0.3, 0.5, 0.6] {
            assert!((ice(&f, x, 0.0).1 - 1.0).abs() < 1e-9, "{x}: {:?}", ice(&f, x, 0.0));
        }
        // no step anywhere, whoever is round it
        for mask in 0..81usize {
            let kind = |k: u32| mask / 3usize.pow(k) % 3;
            let cells: Vec<_> = (0..4).map(|k| (kind(k) == 1, 8, 2 * k as i32 + 2)).collect();
            let gone: Vec<_> = (0..4usize).filter(|&k| kind(k as u32) == 2).map(|k| (k, None)).collect();
            if gone.len() == 4 {
                continue;
            }
            let f = bare(field(2, &cells), &gone);
            for line in 0..=4 {
                let y = 0.02 + line as f64 * 0.24;
                let mut last = ice(&f, 0.01, y).1;
                for k in 1..=490 {
                    let v = ice(&f, 0.01 + k as f64 / 500.0, y).1;
                    assert!((v - last).abs() < 0.02, "{mask} {y} {k}: {last} {v}");
                    last = v;
                }
            }
        }
    }

    #[test]
    fn a_cell_without_snow_counts_only_where_it_shows() {
        // a row of six cells, the middle rows of a 3 x 6 raster: tables 0 snowy without ice, 1 snowy with, 2 bare, open
        let tables = Array3::from_shape_fn((3, 2, S1_COLS), |(t, r, q)| {
            let c = if t == 2 { 0 } else { 8 };
            [150 * (r as i32 + 1), c, 4, c, 4, 0, 8, if t == 1 { 6 } else { 0 }][q]
        });
        let counts = Array2::from_shape_fn((3, COUNTS), |(t, k)| if k == 0 { 2 } else { (k == COUNTS - 1 && t == 2) as i32 });
        let read = |row: [i32; 6], wide| {
            let mut idx = Array2::from_shape_fn((1, 6), |(_, i)| row[i]);
            let (mut t, mut c) = (tables.clone(), counts.clone());
            ice_as_read(&mut idx, &mut t, &mut c, true, wide, None);
            (idx.iter().copied().collect::<Vec<_>>(), c[[2, COUNTS - 1]])
        };
        let u = UNKNOWN;
        assert_eq!(read([1, u, u, 0, 2, -1], true), (vec![1, u, -1, 0, -1, -1], 1), "beside the ice alone");
        assert_eq!(read([1, 2, 2, 0, u, 1], true), (vec![1, 2, -1, 0, u, 1], 1));
        assert_eq!(read([1, u, 2, 1, u, 2], false), (vec![1, -1, -1, 1, -1, -1], 0), "no wide lake in the texture");
        assert_eq!(read([0, u, 2, 0, -1, u], true).0, [0, -1, -1, 0, -1, -1], "no ice to keep out");
        assert_eq!(read([u, u, 2, 2, u, u], true).0, [-1; 6], "no snow");
        // no wide ice in any table: whose word it is shows nowhere, and is in no key
        let known = |wide: i32| {
            let mut t = tables.clone();
            t.slice_mut(s![.., .., S1_COLS - 1]).mapv_inplace(|x| x.min(wide));
            let mut c = counts.clone();
            c[[0, COUNTS - 1]] = 1;
            ice_as_read(&mut Array2::from_shape_fn((1, 3), |(_, i)| i as i32), &mut t, &mut c, true, true, None);
            c.column(COUNTS - 1).to_vec()
        };
        assert_eq!((known(8), known(0)), (vec![1, 0, 1], vec![0, 0, 0]));
    }

    #[test]
    fn wide_ice_blends_without_a_step() {
        let cells = [(true, 8, 0), (false, 8, 6), (true, 8, 4), (false, 8, 8)];
        let f = field(2, &cells);
        for line in 0..=8 {
            let y = line as f64 / 8.0;
            let mut last = ice(&f, 0.0, y).1;
            for k in 1..=1000 {
                let v = ice(&f, k as f64 / 1000.0, y).1;
                assert!((v - last).abs() < 0.01, "{y} {k}: {last} {v}");
                last = v;
            }
        }
        // two cells the maps know: between them, and in the open one's square open; none: the model's, as every other share
        let f = field(2, &[(true, 8, 0), (true, 8, 8)]);
        assert!((ice(&f, 0.75, 0.0).1 - 0.75).abs() < 1e-9);
        assert!([0.1, 0.25, 0.5].iter().all(|&x| ice(&f, x, 0.0).1 < 1e-9));
        let f = field(2, &[(false, 8, 0), (false, 8, 8)]);
        assert!((ice(&f, 0.25, 0.0).1 - 0.25).abs() < 1e-9);
    }

    #[test]
    fn rows_out_of_reach_do_not_count() {
        // ten rows, 1,350 to 2,700 m; a texture between 1,510 and 1,790 m reads 1,500 to 1,800
        let table = |ice: &dyn Fn(i32) -> (i32, i32)| Array3::from_shape_fn((1, 10, S1_COLS), |(_, r, q)| {
            let z = 1350 + 150 * r as i32;
            [z, 8, 4, 8, 4, 0, ice(z).0, ice(z).1][q]
        });
        let counts = Array2::from_shape_fn((1, COUNTS), |(_, k)| if k == 0 { 10 } else { (k == COUNTS - 1) as i32 });
        let read = |t: &Array3<i32>, small, wide, reach| {
            let (mut i, mut t, mut c) = (Array2::zeros((1, 1)), t.clone(), counts.clone());
            ice_as_read(&mut i, &mut t, &mut c, small, wide, reach);
            assert_eq!(i, Array2::<i32>::zeros((1, 1)), "a cell with snow keeps its table");
            (t, c)
        };
        let idx = Array2::zeros((1, 1));
        let at = |(t, c): &(Array3<i32>, Array2<i32>), h: f64| {
            let f = SnowField::new(RES, CELL.0, CELL.1, idx.view(), t.view(), c.view()).unwrap();
            f.at_s1(f.s1.as_ref().unwrap(), 47.4, -80.0, h, 0.3)
        };
        let a = table(&|z| (((z - 1350) / 150).min(8), (z - 1350) / 300));
        let b = table(&|z| if z > 1800 { (8, 6) } else { (((z - 1350) / 150).min(8), (z - 1350) / 300) });
        let reach = Some((1510, 1790));
        assert_ne!(a, b);
        assert_eq!(read(&a, true, true, reach), read(&b, true, true, reach), "the heights froze, not the town's lakes");
        for h in 1510..=1790 {
            assert_eq!(at(&read(&a, true, true, reach), h as f64), at(&(a.clone(), counts.clone()), h as f64), "{h} m");
        }
        let c = table(&|z| if z == 1800 { (8, 6) } else { (((z - 1350) / 150).min(8), (z - 1350) / 300) });
        assert_ne!(read(&a, true, true, reach).0, read(&c, true, true, reach).0, "a row it reads");
        assert_eq!(read(&a, true, true, None), (a.clone(), counts.clone()));
        // above or below every row: the end's
        assert!(read(&a, true, true, Some((4000, 4100))).0.slice(numpy::ndarray::s![0, .., 6]).iter().all(|&v| v == 8));
        assert!(read(&a, true, true, Some((0, 100))).0.slice(numpy::ndarray::s![0, .., 6]).iter().all(|&v| v == 0));
        // no lake, no wide lake: the snow's columns stay
        let (t, n) = read(&a, true, false, None);
        assert!((0..10).all(|r| t[[0, r, 7]] == 0 && t[[0, r, 6]] == a[[0, r, 6]] && t[[0, r, 1]] == 8) && n[[0, 16]] == 0);
        assert!((0..10).all(|r| read(&a, false, false, reach).0[[0, r, 6]] == 0));
    }

    #[test]
    fn a_wide_lake_reaches_its_shore() {
        // JRC's shares off a great lake's shore: land, the cell the shore cuts, open water (0.96); and a pond's
        let v = Array2::from_shape_fn((20, 30), |(j, i)| match i {
            14 => 125,
            15.. => 240,
            4 | 5 if (4..6).contains(&j) => 240,
            _ => 0,
        });
        let g = water(v, 46.0, 7.0, PACK_RES);
        let at = |j: f64, i: f64| smooth(g.lake_at(46.0 - (j + 0.5) / 250.0, 7.0 + (i + 0.5) / 250.0).unwrap(),
                                         WIDE_LAKE.0, WIDE_LAKE.1);
        for k in 0..=60 {
            assert_eq!(at(10.0, 14.0 + k as f64 / 4.0), 1.0, "the shore's cell and all the water past it: {k}");
        }
        assert_eq!((at(4.0, 4.0), at(4.5, 4.5), at(10.0, 10.0)), (0.0, 0.0, 0.0), "a pond; the land");
    }

    struct Still {
        still: Array2<u8>,
        lake: Array2<u8>,
    }

    impl Still {
        fn of(v: Array2<u8>) -> Still {
            let g = water(v.clone(), 46.0, 7.0, PACK_RES);
            let wide = Array2::from_shape_fn(v.dim(), |q| {
                let all: Vec<u32> = around(q, v.dim()).map(|c| v[c] as u32).collect();
                ((all.iter().sum::<u32>() + all.len() as u32 / 2) / all.len() as u32) as u8
            });
            let own = WaterShare::along(&v, &wide, 250.0);
            assert!(g.body.iter().zip(&own).all(|(b, w)| b >= w), "a wide body is still water");
            Still { still: Array2::from_shape_fn(v.dim(), |q| if g.body[q] > own[q] { g.body[q] } else { 0 }), lake: g.lake }
        }
    }

    #[test]
    fn still_water_that_is_not_wide() {
        // (the still water that is not wide: arms, bays, ponds and whole lakes, without the 3 x 3 cells' mean of the body's)
        let grid = |put: &dyn Fn(usize, usize) -> u8| Still::of(Array2::from_shape_fn((40, 40), |(j, i)| put(j, i)));
        // a wide lake to column 11, its arm one cell wide to column 24, a river of half its water from there
        let g = grid(&|j, i| match (j, i) {
            (10..=20, 2..=11) => 240,
            (15, 12..=24) => 200,
            (15, 25..) => 100,
            _ => 0,
        });
        assert!((12..=17).all(|i| g.still[[15, i]] == 240 && (g.still[[14, i]] == 240 || i > 15)), "the arm, its shore to its last cells");
        assert!((13..=23).all(|i| g.lake[[15, i]] as usize == 230 - 3 * (i - 13)), "the wide lake's ice, less a cell: {:?}", g.lake.row(15));
        assert!((18..40).all(|i| g.still[[15, i]] == 0 || i == 18), "not on and on");
        // (a river out of a wide lake: its first cell alone)
        let g = grid(&|j, i| match (j, i) { (10..=20, 2..=11) => 240, (15, 12..) => 110, _ => 0 });
        assert!((13..40).all(|i| g.still[[15, i]] == 0));
        // ponds: a cell and a half; a chain of eight cells; one more is a river's; one at the window's edge is not known
        let g = grid(&|j, i| match (j, i) {
            (5, 5) => 200,
            (5, 6) => 60,
            (20, 10..=17) | (30, 10..=18) => 150,
            (0, 30) => 250,
            _ => 0,
        });
        assert_eq!((g.still[[5, 5]], g.still[[5, 6]], g.still[[6, 7]], g.still[[5, 8]]), (200, 200, 200, 0));
        assert!((10..=17).all(|i| g.still[[20, i]] == 150) && g.still[[30, 14]] == 0 && g.still[[0, 30]] == 0);
        assert!(g.lake.iter().all(|&x| x < 200), "none of them a wide lake");
        // a brook to the next pond does not make a pond of open water a river's; two ponds with narrows between them are one
        // lake; a chain of cells none of them full does stay a river
        let g = grid(&|j, i| match (j, i) {
            (10, 10) | (10, 20) => 220,
            (10, 11..=19) | (10, 21..) => 20,
            (20, 5..=8) | (20, 14..=18) => 240,
            (20, 9..=13) => 100,
            (30, 5 | 16 | 27) => 120,
            (30, _) => 20,
            _ => 0,
        });
        assert_eq!((g.still[[10, 10]], g.still[[10, 11]], g.still[[10, 12]], g.still[[10, 20]]), (220, 220, 0, 220));
        assert_eq!((g.still[[20, 6]], g.still[[20, 11]], g.still[[20, 16]]), (240, 240, 240));
        assert!((0..40).all(|i| g.still[[30, i]] == 0));
    }

    #[test]
    fn lakes_by_the_pack() {
        let grid = |v: Array2<u8>| water(v, 46.0, 7.0, PACK_RES);
        let bbox = (45.955, 7.015, 45.985, 7.045);      // (cells 3.75 to 11.25 of 15)
        let set = |put: &[(usize, usize, u8)]| {
            let mut v = Array2::<u8>::zeros((15, 15));
            for &(j, i, x) in put {
                v[[j, i]] = x;
            }
            lakes_in(Some(&grid(v)), bbox, 0.12)
        };
        assert_eq!(set(&[]), (false, false, false, false));
        let river: Vec<_> = (0..15).map(|i| (7, i, if i % 2 == 0 { 200 } else { 60 })).collect();
        assert_eq!(set(&river), (false, false, false, false), "a river: three cells of nine, on past the window");
        assert_eq!(set(&[(7, 5, 250), (7, 6, 200)]), (true, false, true, false), "a pond: the same two cells of nine, and no more");
        assert_eq!(set(&[(7, 5, 70), (7, 6, 60)]), (false, false, false, false), "too little water to be sure");
        assert_eq!(set(&[(1, 1, 250)]), (true, false, false, false), "a pond whose shore the texture's margin reaches, no water of it");
        let corner = grid(Array2::from_shape_fn((15, 15), |q| if q == (1, 1) { 250 } else { 0 }));
        assert_eq!(lakes_in(Some(&corner), bbox, 0.0), (false, false, false, false), "and without the margin it does not");
        assert_eq!(set(&[(7, 5, 250), (7, 6, 250), (7, 7, 250), (8, 6, 250)]), (true, false, true, false), "a lake");
        let wide: Vec<_> = (0..9).map(|k| (6 + k / 3, 6 + k % 3, 250)).collect();
        assert_eq!(set(&wide), (true, true, true, true));
        assert_eq!(set(&(0..9).map(|k| (6 + k / 3, 6 + k % 3, 255)).collect::<Vec<_>>()), (true, true, true, true), "no data");
        assert_eq!(lakes_in(None, bbox, 0.12), (true, false, false, false), "no pack: the photo's own");
        let dry = grid(Array2::zeros((15, 15)));
        assert_eq!(lakes_in(Some(&dry), (45.941, 7.015, 45.985, 7.045), 0.12), (true, false, false, false), "past the pack's window");
        // all of it a wide lake's: the small ones' ice shows nowhere; all of it the open sea: nobody's (nor a wood's heights)
        assert_eq!(lakes_in(Some(&grid(Array2::from_elem((15, 15), 240))), bbox, 0.12), (true, true, false, true));
        assert_eq!(lakes_in(Some(&grid(Array2::from_elem((15, 15), 255))), bbox, 0.12), (false, true, false, false), "the sea");
    }
}

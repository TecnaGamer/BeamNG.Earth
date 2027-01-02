//! grading.grade_points: the ground at points graded under the road plans' segments (the corridor apply: a terrain
//! block's 1024² / 2048² samples, road tiles, far tiles). The per-pair arithmetic is shared by two traversals that pair
//! each point with the same segments in the same order, so their heights are bit for bit the same:
//!
//! - `bucketed` (lib.rs grade_points, the reference): segments outer, the points sorted into BUCKET m squares, each
//!   segment's squares within its reach walked row by row, the points' state in arrays (~180 B per point).
//! - `binned` (grade_points_binned, the default): the segments put once into fine bins over the points (only bins
//!   within each segment's reach of an effect), then each bin's points against its own short list, segment by
//!   segment (the bin's points' distances side by side), two passes per point with its state in a small buffer,
//!   without the GIL. A point is paired with a segment only where the bucketed walk pairs them (its square inside the
//!   segment's squares: the reference's visits, replayed as a test), so the pairs left out are the ones past every
//!   effect (the squares' corners). A 2048² terrain block's grading 2.2-2.8x less CPU (2026-11-11: Roswell NM
//!   2.6 -> 1.1 s, Fells Point 2.4 -> 1.0 s, the Stelvio 0.7 -> 0.35 s), a road tile's ~2x. Since 287 the bins
//!   in runs over par::threads() threads (a point's height comes from its own pairs only, met in the same order on
//!   any thread: the same bits on any number of threads, tests/test_native_threads.py).
//!
//! The reference's squares make a pair's presence depend on the batch (a cutting whose top reaches past its box's
//! reach is seen only by the points whose 32 m square its box touches); binned keeps that, for the same heights.
//! Dropping `Visit::takes` would make the heights batch-independent (with a format bump: they change there).
//!
//! Change the arithmetic in `pair0` / `pair1` / `finish` only: both traversals call them.

use numpy::ndarray::{ArrayView1, ArrayView2};

/// a road's own rid of its rid (grading.PlanPack: a pass road's legs carry their leg in the bits from 44)
pub const LEG_ROAD_MASK: i64 = (1i64 << 44) - 1;
/// a built road's grade rank (grading.GRADE_RANK_BUILT): only these reach past their core over rank_fade (the side
/// road's ease; an unpaved road's rank is below it)
pub const RANK_BUILT: i64 = 100;
/// grade ranks within this of the higher road's take the same side ease (a service road or driveway beside a
/// residential street); a bigger class gap (a residential approach to a primary) keeps the old blend, whose side
/// ease cut that approach to a 67 % step
pub const RANK_SIDE_MAX_DIFF: i64 = 6;
/// the hard hold of a road's own carriageway applies to primary and below; a motorway or trunk keeps the old blend
/// (its split parts' seams are their own road, not a subordinate one, and the seam regression test needs the old
/// smoothness there)
pub const RANK_HOLD_MAX: i64 = 114;
/// a segment's flags (grading.PlanPack's st): a mountain pass road's (Plan.steep: its whole core its carriageway, its
/// sides falling at steep_run) ...
pub const STEEP: u8 = 1;
/// ... and a tunnel's open section (Plan.open_tunnel: the map's tunnel on the ground, where the elevation shows no
/// cover over it). A lower-ranked road crossing it (60 degrees or more, fading out by 30) at a point it is the
/// highest-ranked road of takes the side ease onto its ground, whatever the class gap (RANK_SIDE_MAX_DIFF is for a
/// road's own junction approaches): such a road is mapped over the tunnel, not on its ground, and held to the old
/// blend it stepped down to the section's held carriageway at its edge (Kennedybruecke in Vienna: a bus lane over the
/// open "Unterfahrung" stepped 1.2 m, GitHub #1169).
pub const OPEN_TUNNEL: u8 = 2;
/// ... and any open section of a tunnel, a portal's ramp too (Plan.tunnel_ramp): on its lanes a road mapped over it a
/// wall's height up gives way whole if it is a small street (RAMP_MINOR) and more than RANK_SIDE_MAX_DIFF under the
/// tunnel's rank. Blended half way up to it, a ridge stood across the lanes before the mouth: 3-4 m high under the
/// streets along the Holland Tunnel's ramps. A larger road or a railway over a ramp blends as before: it is a bridge the map leaves
/// out, and giving way it fell 8 to 10 m into the trench (F Street over I-395 in Washington, Porte Maillot in Paris).
/// The small street stays where such a road lies over the ramp too. A small tunnel's own open section gives way on a
/// larger one's lanes from any height over them.
pub const TUNNEL_RAMP: u8 = 8;
/// ... and a tunnel's floor from a mouth inwards (grading.PLAN_TUNNEL_MOUTH: Grader._mouth_plans' plans, which hold no
/// rank). Round a mouth the road's ground ends: a road a level over it there (from sep_from, fully from sep_full) is
/// on the tunnel's cover, its lid or the top of the cutting's wall, so its side ease onto the road's ground stops
/// (pass 1). Within half of t_max of the mouth plan's core, fading out by t_max past it: t_max is a plan's box pad,
/// no pair further out is sure to be met, and a shorter fade left a steeper ramp where a street goes on along the
/// open cut and is eased again (Porte Maillot: the last 4 m alone made a 24 % grade 26 %).
pub const TUNNEL_MOUTH: u8 = 16;
/// m a road lies over another at a tunnel's mouth, at the least, to be the road over that tunnel: the lowest tube
/// (roads.TUNNEL_LOW_H, 3.6 m) and the soil on it (roads.TUNNEL_SOIL_M, 1 m). In part from TUBE_FADE_M less.
const TUBE_UNDER_M: f64 = 4.6;
/// m past its painted edge over which a road beside a cutting under it takes the side ease onto that road's ground again.
const LANES_FADE_M: f64 = 2.0;
/// ... and m under TUBE_UNDER_M over which it begins to keep its lanes level (a street that climbs beside the cutting: no kink).
const LANES_RISE_M: f64 = 2.2;
/// ... where the land itself stands more than this over the road below: a cutting, whole from 1 m more.
const CUT_M: f64 = 0.5;
/// m past wall_cut over a ramp's lanes where a road gives way whole.
const RAMP_FADE_M: f64 = 0.5;

/// m under TUBE_UNDER_M over which that fades in (over_tube).
const TUBE_FADE_M: f64 = 1.0;

/// How much a road dz m over a tunnel's floor lies over that tunnel: whole from TUBE_UNDER_M, not at all from TUBE_FADE_M less.
#[inline(always)]
fn over_tube(dz: f64) -> f64 {
    smooth((dz - TUBE_UNDER_M) / TUBE_FADE_M + 1.0)
}
/// The highest rank that gives way so: an unclassified road's (grading.grade_rank).
const RAMP_MINOR: i64 = RANK_BUILT + 8;
/// the steepest a segment's line is carried on past its end (extrap): steeper than any road's grade; a steeper
/// segment (a step held in a plan over a few cm) is carried on at this
pub const EXTRAP_MAX_GRADE: f64 = 0.35;

/// The scalar knobs (grading's constants, in grade_points' argument order).
#[derive(Clone, Copy)]
pub struct Prm {
    pub extrap: f64, pub lift: f64, pub slope_run: f64, pub t_min: f64, pub t_max: f64, pub steep_run: f64,
    pub steep_t_min: f64, pub blend_r: f64, pub bucket: f64, pub wall_cut: f64, pub wall_t: f64, pub wall_flat: f64,
    pub wall_ahead: f64, pub sep: bool, pub sep_from: f64, pub sep_full: f64, pub core_fade: f64, pub side_fade: f64,
    pub sharp_step: f64, pub yield_ramp: f64, pub rank_fade: f64, pub rank_height_fade: f64, pub abut_under: f64,
}

/// The segments' arrays (grading.PlanPack's, in its order).
pub struct Segs<'a> {
    pub a: ArrayView2<'a, f64>, pub b: ArrayView2<'a, f64>, pub za: ArrayView1<'a, f64>, pub zb: ArrayView1<'a, f64>,
    pub width_delta: Option<ArrayView1<'a, f64>>,
    pub h: ArrayView1<'a, f64>, pub rh: ArrayView1<'a, f64>, pub rid: ArrayView1<'a, i64>, pub rk: ArrayView1<'a, i64>,
    pub abut: ArrayView1<'a, u8>, pub cut: ArrayView2<'a, f64>, pub ba: ArrayView1<'a, f64>,
    pub bb: ArrayView1<'a, f64>, pub steep: ArrayView1<'a, u8>, pub link: ArrayView1<'a, u8>,
    pub abut_d: ArrayView2<'a, f64>,
}

/// One segment as the pairs read it (its arrays' values, and what the reference derived from them per pair: the
/// same expressions, so the same values).
#[derive(Clone, Copy)]
struct Seg {
    ax: f64, ay: f64, abx: f64, aby: f64, l2: f64,
    lox: f64, hix: f64, loy: f64, hiy: f64,     // its box (min / max of its ends)
    len: f64,       // l2.sqrt()
    ext: f64,       // extrap / len
    width_delta: f64, za: f64, zb: f64, h: f64, rh: f64, rid: i64, rk: i64,
    abut: bool, steep: bool, open: bool, ramp: bool, mouth: bool, link: u8, banked: bool, has_cut: bool, cut_reach: f64, ba: f64, bb: f64,
    cut: [f64; 6], da: f64, db: f64, far0: f64, far0_base: f64,
}

/// Distance from the wider endpoint edge to the interpolated edge at t.
#[inline]
pub(crate) fn taper_inset(delta: f64, t: f64) -> f64 {
    if delta == 0.0 { 0.0 } else if delta > 0.0 { delta * (1.0 - t) } else { -delta * t }
}

fn prep(s: &Segs, i: usize, p: &Prm) -> Seg {
    let cut = [s.cut[[i, 0]], s.cut[[i, 1]], s.cut[[i, 2]], s.cut[[i, 3]], s.cut[[i, 4]], s.cut[[i, 5]]];
    let has_cut = cut.iter().any(|v| v.is_finite());
    let r = cut[2].max(cut[5]).max(cut[0]).max(cut[3]);
    let cut_reach = if r.is_finite() { r + 0.5 + 2.0 * p.sharp_step } else { 0.0 };
    let (ax, ay, bx, by) = (s.a[[i, 0]], s.a[[i, 1]], s.b[[i, 0]], s.b[[i, 1]]);
    let (abx, aby) = (bx - ax, by - ay);
    let (h, rh, rk) = (s.h[i], s.rh[i], s.rk[i]);
    // pass 0's farthest effect: a carriageway (rh), an abutment (h), a cutting's band (h + wall_flat) and top
    // (cut_reach: its side and ahead limits), a core (h + core_fade), a higher road's rank influence
    // (h + rank_fade: the side road's ease onto it); a margin for the rounding
    let far0_base = rh.max(h + if has_cut { p.wall_flat.max(0.0) } else { 0.0 }).max(cut_reach)
        .max(h + if p.sep { p.core_fade } else { 0.0 }) + 1e-6;
    let mouth = s.steep[i] & TUNNEL_MOUTH != 0;
    let far0 = far0_base.max(h + if rk >= RANK_BUILT { p.rank_fade } else { 0.0 } + 1e-6)
        .max(if mouth { h + p.t_max + 1e-6 } else { 0.0 });
    let l2 = abx * abx + aby * aby;
    Seg {
        width_delta: s.width_delta.as_ref().map_or(0.0, |d| d[i]),
        ax, ay, abx, aby, l2, lox: ax.min(bx), hix: ax.max(bx), loy: ay.min(by), hiy: ay.max(by), len: l2.sqrt(), ext: p.extrap / l2.sqrt(), za: s.za[i], zb: s.zb[i], h, rh, rid: s.rid[i], rk,
        abut: s.abut[i] != 0, steep: s.steep[i] & STEEP != 0, open: s.steep[i] & OPEN_TUNNEL != 0,
        ramp: s.steep[i] & TUNNEL_RAMP != 0, mouth,
        link: s.link[i], banked: s.ba[i] != 0.0 || s.bb[i] != 0.0,
        has_cut, cut_reach, ba: s.ba[i], bb: s.bb[i], cut, da: s.abut_d[[i, 0]], db: s.abut_d[[i, 1]], far0, far0_base,
    }
}

/// A segment's reach in a pass (the reference's box half widths): pass 0 within the blend's reach too (the Python
/// loop paired the points with a segment once, at h + t_max), and a built road's rank to rank_fade past its core
/// (every point that far, not those a bucket of the batch's grid happened to take in, or the result depended on the
/// batch, test_smooth_road_collision)
fn reach(g: &Seg, pass: usize, p: &Prm) -> f64 {
    if pass == 0 {
        (g.h + if p.sep { p.core_fade } else { 0.0 }).max(g.cut_reach).min(g.h + p.t_max)
            .max(if g.rk >= RANK_BUILT { g.h + p.rank_fade } else { 0.0 })
            .max(if g.mouth { g.h + p.t_max } else { 0.0 })
    } else {
        g.h + p.t_max
    }
}

/// One point's state over its pairs.
#[derive(Clone, Copy)]
pub struct Pt {
    num: f64, den: f64, wmax: f64,
    // two passes: the highest core of a road's last stretch before a bridge (abut) over the point, then the blend
    // without the roads more than wall_cut under it beside them, outside their own cores (#38)
    top: f64,
    // (sep) how much the point is in a core, and that core's height: other roads beside it count less (#92)
    cmax: f64, csum: f64, cz: f64,
    raised: f64,        // (sharp) the cuttings' tops over the point beside them
    bs: f64, beff: f64,
    // the carriageway the point is deepest in (d - rh, most negative) and its height there
    cdeep: f64, carz: f64, carid: i64,
    // the same of the tunnel mouths' plans (TUNNEL_MOUTH) alone, until between() joins the two
    mdeep: f64, mz: f64, mid: i64,
    // how much of the mouth's claim to the point is left where carid's street lies over its tube only in part (between())
    mleft: f64,
    // the direction of carid's road there, whether hid's is a tunnel's open section (TUNNEL_RAMP), and how much carid's street,
    // running along over that section, keeps the point from it (between())
    cdx: f64, cdy: f64, hramp: bool, keeps: f64,
    // the cutting band the point is deepest in (d - its far edge) and its road and height
    bdeep: f64, bz: f64, bid: i64,
    // (rank) the highest-ranked road whose core the point lies in (d - its core half width, negative inside), its
    // road, its surface height there, and how much of its ground it holds (1 across the carriageway, easing to 0
    // over its shoulder: a lower road's ground blends in from the painted edge out): see pass 1. hrank2: the
    // second-highest rank there (equal to hrank when another road of its rank is at the point, so its carriageway
    // is not held over that one's)
    hdeep: f64, hrank: i64, hrank2: i64, hid: i64, hz: f64, hyield: f64, hcar: bool, hdx: f64, hdy: f64, hlat: f64, hrh: f64,
    // (rank) the next deepest other road of that rank: how deep, its road, height, hyield and direction there (pass 1's
    // side ease turns from the one road to the other)
    h2deep: f64, h2id: i64, h2z: f64, h2yield: f64, h2dx: f64, h2dy: f64, h2open: bool,
    // (rank) that road is a tunnel's open section (OPEN_TUNNEL)
    hopen: bool,
    // how near a tunnel's mouth the point lies (TUNNEL_MOUTH): 1 within t_max / 2 of a mouth plan's core, 0 from t_max
    mouth: f64,
    // the highest-ranked tunnel ramp (TUNNEL_RAMP; of equal ones the lowest) whose carriageway holds the point: its
    // floor there (NaN: none). By rank first: a service tunnel a little lower there hid the motorway's
    rampz: f64,
    // ... and its rank
    ramprk: i64,
    // the highest road larger than RAMP_MINOR, or railway, whose core holds the point: its height there (NaN: none)
    largez: f64,
    // the highest rank of a plan leading onto a bridge (abut) whose carriageway holds the point within ARANK_NEAR_M of
    // its abutment, and that plan's height there: a road of no higher rank standing more than ARANK_DZ_M off it does
    // not hold its carriageway whole over it (finish)
    arank: i64,
    az: f64,
    // the approach leading onto a bridge whose carriageway or shoulder the point is deepest in (d - rh), its road, rank,
    // height there and direction (pass 1: no trench of a dug-out road beside it)
    adeep: f64, aid: i64, ark: i64, ahz: f64, adx: f64, ady: f64,
    // the point's distance from hid's line and from aid's (between)
    hd: f64, ad: f64,
    aend: f64,      // m along that approach from the point to the bridge's end
    // each road whose carriageway (its round ends too) reaches the point: the road, how far the point lies past the end
    // of its nearest piece (0: beside it) and whether the road ends there, not at a bridge; and how many roads they are
    ends: [(i64, f64, bool); ENDS_MAX], nends: usize,
    // the built road whose painted edge the point lies least past (every piece of it; negative inside), and how far past the
    // next road's
    side: (i64, f64), side2: f64,
    // (rank) the highest-ranked road that is no tunnel's open section, whatever its id (a ramp and the road before it have one):
    // its rank, how deep (d - its core half width) and how high it is there, and by what it is chosen (ramp_share)
    frank: i64, fdeep: f64, fz: f64, fcost: f64,
}

impl Pt {
    #[inline(always)]
    pub fn new(base: f64) -> Pt {
        Pt {
            num: 0.0, den: 0.0, wmax: 0.0, top: f64::NEG_INFINITY, cmax: 0.0, csum: 0.0, cz: 0.0,
            raised: f64::NEG_INFINITY, bs: base, beff: base, cdeep: 0.0, carz: f64::NAN, carid: -1, bdeep: 0.0,
            mdeep: 0.0, mz: f64::NAN, mid: -1, mleft: 0.0, cdx: 0.0, cdy: 0.0, hramp: false, keeps: 0.0,
            bz: f64::NAN, bid: -1, hdeep: f64::INFINITY, hrank: i64::MIN, hrank2: i64::MIN, hid: -1, hz: f64::NAN,
            h2deep: f64::INFINITY, h2id: -1, h2z: f64::NAN, h2yield: 0.0, h2dx: 0.0, h2dy: 0.0, h2open: false,
            hyield: 0.0, hcar: false, hdx: 0.0, hdy: 0.0, hlat: 0.0, hrh: 0.0, hopen: false, mouth: 0.0, rampz: f64::NAN, ramprk: -1, largez: f64::NAN, arank: i64::MIN, az: f64::NAN,
            adeep: f64::INFINITY, aid: -1, ark: i64::MIN, ahz: f64::NAN, adx: 0.0, ady: 0.0,
            hd: f64::INFINITY, ad: f64::INFINITY, aend: f64::INFINITY, ends: [(-1, 0.0, false); ENDS_MAX], nends: 0,
            side: (-1, f64::INFINITY), side2: f64::INFINITY,
            frank: i64::MIN, fdeep: f64::INFINITY, fz: f64::NAN, fcost: f64::INFINITY,
        }
    }

    /// Between the passes: a cutting's top raises the ground the blend starts from (sharp: any cut among the segments)
    #[inline(always)]
    fn between(&mut self, p: &Prm, sharp: bool) {
        // (a tunnel's floor behind its mouth is no carriageway on the ground where a road lies over the tube: over_tube. Over
        // it in part, the point is either's in that measure: one of them whole was a step of 1.4 m in the lanes at 3.6 m)
        if self.mid >= 0 && (self.mdeep < self.cdeep || self.carz.is_nan()) {
            let on = if self.carid >= 0 { over_tube(self.carz - self.mz) } else { 0.0 };
            if on > 0.0 {
                self.mleft = 1.0 - on;
            } else {
                (self.cdeep, self.carz, self.carid) = (self.mdeep, self.mz, self.mid);
            }
        }
        // (a street along the top of a tunnel's open section, its edge over the section's: a wall between them, each keeps what
        // lies deeper in it)
        if self.hramp && self.hcar && self.carid >= 0 && self.carid != self.hid && self.carid != self.mid {
            let c = (self.cdx * self.hdx + self.cdy * self.hdy).abs();
            self.keeps = over_tube(self.carz - self.hz) * smooth((c - 0.707) / (0.866 - 0.707)) * ramp_share(self, p);
        }
        // (the road the point is held to leads onto a bridge itself and its approach is the nearer part of it: held at
        // the approach's height. The approach's last metres are left out of the highest road's search, so the next piece
        // of the same road held the lanes half its width back toward the bridge at its own line carried on: where the
        // grade changes there, a step of 0.5 m across the lanes 10 m from the bridge, GitHub #511. Not where the two stand
        // further apart: a ramp over its own loop, whose lanes below were raised 4 m, GitHub #1457; nor less than
        // OWN_STEP_M, no step anyone feels, whose edge then lies elsewhere in the lanes: Vienna, Porte Maillot; nor past
        // that piece's own carriageway, Capitol Crossing)
        if self.hid >= 0 && self.aid == self.hid && self.ad < self.hd && (self.ahz - self.hz).abs() <= OWN_APART_M {
            let step = smooth((self.ahz - self.hz).abs() / OWN_STEP_M - 1.0);
            self.hz += (self.ahz - self.hz) * step * smooth(self.hrh + 1.0 - self.hd);
        }
        if sharp {
            self.beff = self.bs.max(self.raised);
        }
    }

    /// The point's height after both passes.
    #[inline(always)]
    fn finish(&self, lift: f64) -> f64 {
        // (a road whose rank is the point's highest, with no equal-ranked road there, holds its own carriageway whole:
        // a subordinate road's carriageway, cutting band or ground may not move it, not even by centimetres; nor
        // over the carriageway of an approach of its rank leading onto a bridge, whose end it would cut off at its
        // own height: the Stonehouse Bridge's deck end 7 m from the gyratory it runs into stepped 1.6 m since
        // the gyratory's pieces count as one road (GitHub #1374))
        let cut_off = self.arank >= self.hrank && (self.hid & LEG_ROAD_MASK) >= PIECES_RID
            && self.az - self.hz > ARANK_DZ_M && self.az - self.hz < ARANK_LEVEL_M;
        if self.hcar && self.hrank > self.hrank2 && !cut_off && self.hrank <= RANK_HOLD_MAX {
            if self.keeps > 0.0 && self.den > 0.0 {
                let own = self.beff + self.wmax * (self.num / self.den - self.beff + lift);
                return self.hz + lift + (own - self.hz - lift) * self.keeps;
            }
            self.hz + lift
        } else if self.den > 0.0 {
            self.beff + self.wmax * (self.num / self.den - self.beff + lift)
        } else {
            self.beff
        }
    }
}

/// Roads whose ends pass 0 follows at one point (Pt.ends); with more carriageways than that over it no end counts.
const ENDS_MAX: usize = 4;
/// m two higher roads on a side road's two sides stand apart where it keeps its own height between them (pair1)
const SIDES_APART_M: f64 = 1.0;
const OVERLAP_YIELD_M: f64 = 1.0;   // m (pass 1's overlap yield)
/// m from its abutment end an approach's carriageway turns another road's hard hold off ...
const ARANK_NEAR_M: f64 = 12.0;
/// ... where the approach stands more than this over that road (a deck end the hold would cut off); elsewhere the hold
/// stands (Vienna's lid junctions, Capitol Crossing, the M1 slip roads: their approaches run at the junction's height
/// over its carriageway, and the blend there made new steps and crests: drivability, batch185)
const ARANK_DZ_M: f64 = 0.3;
/// m a road's approach and the next piece of it stand apart at most where the one goes on into the other (between)
const OWN_APART_M: f64 = 1.0;
/// ... and more than this, whole from twice as much
const OWN_STEP_M: f64 = 0.2;
/// m from its bridge's end a road's lanes are kept from a trench that ends under them (pair1), evenly less over the last
const TRENCH_END_M: f64 = 3.0;
/// ... and less than this: an approach this much over the road is another level, a deck over it (a lid's deck over
/// Vienna's Suedtiroler Platz trench, 4.3 m over the street in it), not a deck end the road's junction cuts off
const ARANK_LEVEL_M: f64 = 2.5;
/// a road planned in pieces that PlanPack counts as one (planset.rs: 2^41 + the root piece): the hard hold an
/// approach turns off is only such a road's, which had no hold where its pieces met before they were one road (PR #1107)
const PIECES_RID: i64 = 1i64 << 41;

#[inline(always)]
fn smooth(v: f64) -> f64 {
    let v = v.clamp(0.0, 1.0);
    v * v * (3.0 - 2.0 * v)
}

/// The point (x, y) against segment g: (qx, qy) from its start, tu its parameter along the line (0 on a segment
/// shorter than 1e-6 m), t that within the segment, d its distance (not hypot: libm's is ~5x dearer, the pairs
/// loop's main cost).
#[inline(always)]
fn dist(g: &Seg, x: f64, y: f64) -> (f64, f64, f64, f64, f64) {
    let (qx, qy) = (x - g.ax, y - g.ay);
    let tu = if g.l2 > 1e-12 { (qx * g.abx + qy * g.aby) / g.l2 } else { 0.0 };
    let t = if g.l2 > 1e-12 { tu.clamp(0.0, 1.0) } else { 0.0 };
    let (ddx, ddy) = (qx - t * g.abx, qy - t * g.aby);
    (qx, qy, tu, t, (ddx * ddx + ddy * ddy).sqrt())
}

/// The points' (qx, qy, tu, t, d) against one segment.
#[derive(Default)]
struct Lanes {
    qx: Vec<f64>, qy: Vec<f64>, tu: Vec<f64>, t: Vec<f64>, d: Vec<f64>,
}

impl Lanes {
    fn resize(&mut self, m: usize) {
        for v in [&mut self.qx, &mut self.qy, &mut self.tu, &mut self.t, &mut self.d] {
            v.resize(m, 0.0);
        }
    }

    /// dist for every point (xs, ys): the same values, lane by lane (the divisions and roots side by side).
    #[inline(always)]
    fn dists(&mut self, g: &Seg, xs: &[f64], ys: &[f64]) {
        let m = xs.len();
        let (xs, ys) = (&xs[..m], &ys[..m]);
        let (qxs, qys, tus, ts, ds) = (&mut self.qx[..m], &mut self.qy[..m], &mut self.tu[..m], &mut self.t[..m],
                                       &mut self.d[..m]);
        if g.l2 > 1e-12 {
            for j in 0..m {
                let (qx, qy) = (xs[j] - g.ax, ys[j] - g.ay);
                let tu = (qx * g.abx + qy * g.aby) / g.l2;
                let t = tu.clamp(0.0, 1.0);
                let (ddx, ddy) = (qx - t * g.abx, qy - t * g.aby);
                qxs[j] = qx;
                qys[j] = qy;
                tus[j] = tu;
                ts[j] = t;
                ds[j] = (ddx * ddx + ddy * ddy).sqrt();
            }
        } else {
            for j in 0..m {
                let (qx, qy) = (xs[j] - g.ax, ys[j] - g.ay);
                let t = 0.0;
                let (ddx, ddy) = (qx - t * g.abx, qy - t * g.aby);
                qxs[j] = qx;
                qys[j] = qy;
                tus[j] = 0.0;
                ts[j] = t;
                ds[j] = (ddx * ddx + ddy * ddy).sqrt();
            }
        }
    }

    /// pre for the points sel (into pr), one after another before their pairs' pass.
    #[inline(always)]
    fn pres<const SIDE: bool>(&self, g: &Seg, p: &Prm, sel: &[usize], pr: &mut Vec<Pre>) {
        pr.clear();
        for &j in sel {
            pr.push(pre::<SIDE>(g, self.qx[j], self.qy[j], self.tu[j], self.t[j], self.d[j], p));
        }
    }
}

/// What a pair's passes read of the point and the segment: qx, qy from its start, t along it, d from it; the segment's
/// target height there, how far past an abutment end it lies, the cutting's (wall, top, top offset) on the point's
/// side; side: off its line, ahead: past its ends.
#[derive(Clone, Copy, Default)]
struct Pre {
    h: f64, rh: f64, qx: f64, qy: f64, d: f64, target: f64, past: f64, cwall: f64, ctop: f64, creach: f64, side: f64, ahead: f64,
}

/// The Pre of the point (qx, qy from the segment's start, tu / t along it, d from it); SIDE: its side and ahead too
/// (pass 1's).
#[inline(always)]
fn pre<const SIDE: bool>(g: &Seg, qx: f64, qy: f64, tu: f64, t: f64, d: f64, p: &Prm) -> Pre {
    // (along the segment from its start: an abutment's and pass 1's)
    let along = if g.l2 > 1e-12 && (SIDE || g.abut) { (qx * g.abx + qy * g.aby) / g.len } else { 0.0 };
    let inset = taper_inset(g.width_delta, t);
    let h = g.h - inset;
    let rh = g.rh - inset;
    let (target, past, cwall, ctop, creach) = target(g, qx, qy, tu, t, along, rh, p);
    // a cut deeper than wall_cut: a retaining wall at the core's edge, the ground right behind it (for a point more
    // beside the segment than ahead of it: ahead, the road's own next segments blend in along it, and cutting those
    // off made a kink on every crest): pass 1
    let (mut side, mut ahead) = (0.0, 0.0);
    if SIDE {
        side = if g.l2 > 1e-12 { (qx * g.aby - qy * g.abx).abs() / g.len } else { d };
        ahead = if g.l2 > 1e-12 { (-along).max(along - g.len).max(0.0) } else { 0.0 };
    }
    Pre { h, rh, qx, qy, d, target, past, cwall, ctop, creach, side, ahead }
}

/// The segment's target height for the point (qx, qy from its start, tu / t along it; along: m from its start along
/// it, where it is longer than 1e-6 m and leads onto a bridge) and how far past an abutment end it lies; then the
/// cutting's (wall, top, top offset) on the point's side.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn target(g: &Seg, qx: f64, qy: f64, tu: f64, t: f64, along: f64, rh: f64, p: &Prm) -> (f64, f64, f64, f64, f64) {
    let mut target = g.za + (g.zb - g.za) * t;
    if g.link != 0 && g.l2 > 1e-12 {
        let e = g.ext;
        let lo = if g.link & 1 != 0 { -e } else { 0.0 };
        let hi = if g.link & 2 != 0 { 1.0 + e } else { 1.0 };
        let tc = tu.clamp(lo, hi);
        target = g.za + (g.zb - g.za) * tc;
        // (carried on past an end at EXTRAP_MAX_GRADE at most: a tunnel section's last 0.14 m segment holding a 5.2 m
        // step from its floor to its graded portal, carried 4 m on, stood the ground 22 m over the road at Porte
        // Maillot and 14 m under it beside, GitHub #1083)
        let slope = (g.zb - g.za) / g.len;
        if slope.abs() > EXTRAP_MAX_GRADE && !(0.0..=1.0).contains(&tc) {
            let (base, over) = if tc > 1.0 { (g.zb, (tc - 1.0) * g.len) } else { (g.za, tc * g.len) };
            target = base + slope.clamp(-EXTRAP_MAX_GRADE, EXTRAP_MAX_GRADE) * over;
        }
    }
    // m past a bridge abutment's end (abut_d: how far along the road it lies from this segment): over the deck
    let mut past = 0.0f64;
    if g.abut && g.l2 > 1e-12 {
        let len = g.len;
        if g.da.is_finite() {
            past = past.max(-along - g.da);
        }
        if g.db.is_finite() {
            past = past.max(along - len - g.db);
        }
    }
    // there falling away at abut_under, not held at the end's height (the core's round end reached half its width
    // back over the deck; a deck climbing to its end stood under that ground: a 35 cm ledge at the I-405's overpass
    // ends, Discord 2026-11-05)
    if p.abut_under > 0.0 {
        target -= past * p.abut_under;
    }
    if g.banked && g.l2 > 1e-12 {    // (a banked curve: tilted across the carriageway, its edge height past)
        let off = ((qy * g.abx - qx * g.aby) / g.len).clamp(-rh, rh);
        target += (g.ba + (g.bb - g.ba) * t) * off;
    }
    let left = (qx * g.aby - qy * g.abx) < 0.0;
    let co = if left { 0 } else { 3 };
    (target, past, g.cut[co], g.cut[co + 1], g.cut[co + 2])
}

/// Pass 0 of one pair: the carriageway, rank, abutment, cutting and core state.
/// (ramps: a tunnel's open section (Seg.ramp) is among the segments listed for the point. Without one Pt.hramp stays false, and
/// Pt.side and frank are read only where it is true (ramp_share, past_side): they are not kept then.)
#[inline(always)]
fn pair0(st: &mut Pt, g: &Seg, q: &Pre, p: &Prm, ramps: bool) {
    let (qx, qy, d) = (q.qx, q.qy, q.d);
    // (the reach test first: nothing below changes a pair past it)
    if d > g.far0 {
        return;
    }
    if d <= q.rh && g.l2 > 1e-12 {
        note_end(st, g, qx, qy);
    }
    if ramps && g.rk >= RANK_BUILT && d - q.rh < LANES_FADE_M {
        note_side(st, g.rid, d - q.rh);
    }
    let (target, past, cwall, ctop, creach) = (q.target, q.past, q.cwall, q.ctop, q.creach);
    if g.mouth {
        let near = 1.0 - smooth((d - q.h - 0.5 * p.t_max) / (0.5 * p.t_max).max(1e-6));
        if near > st.mouth {
            st.mouth = near;
        }
        // (past its other effects' reach: nothing else of it, as before the mouth's own reach)
        if d > g.far0_base {
            return;
        }
    }
    // (a pass road's whole core, its shoulder too: the leg above's fill reached onto the strip between its lanes and
    // its wall and stood there as a jagged fin, 2026-11-01)
    let cr = if g.steep { q.h } else { q.rh };
    // (and none past its abutment end, over the deck, from yield_ramp on: the round end of an approach's carriageway
    // reached over the railway under a short bridge, and the track's bed gave way to it there; GitHub #909)
    let car = past <= p.yield_ramp.max(1e-6);
    if car && g.abut && g.rk >= 0 && d <= q.h && d - q.rh < st.adeep {
        // (its shoulder too: the wall down to the street beside it stands past it, not in its outer lane)
        st.adeep = d - q.rh;
        st.aid = g.rid;
        st.ark = g.rk;
        st.ahz = target;
        st.ad = d;
        st.aend = to_end(g, qx, qy);
        st.adx = g.abx / g.len.max(1e-9);
        st.ady = g.aby / g.len.max(1e-9);
    }
    if g.abut && g.rk >= 0 && car && d <= cr && g.rk > st.arank && g.l2 > 1e-12 {
        // (only there, at the deck's end)
        if to_end(g, qx, qy) <= ARANK_NEAR_M {
            st.arank = g.rk;
            st.az = target;
        }
    }
    if car && g.mouth {
        if d - cr < st.mdeep || (d <= cr && st.mz.is_nan()) {
            (st.mdeep, st.mz, st.mid) = (d - cr, target, g.rid);
        }
    } else if car && (d - cr < st.cdeep || (d <= cr && st.carz.is_nan())) {
        st.cdeep = d - cr;
        st.carz = target;
        st.carid = g.rid;
        (st.cdx, st.cdy) = (g.abx / g.len.max(1e-9), g.aby / g.len.max(1e-9));
    }
    if g.ramp && car && d <= q.rh && (g.rk > st.ramprk || (g.rk == st.ramprk && !(st.rampz <= target))) {
        st.rampz = target;
        st.ramprk = g.rk;
    }
    if !g.ramp && !(0..=RAMP_MINOR).contains(&g.rk) && d <= q.h && !(st.largez >= target) {
        st.largez = target;
    }
    // (rank) the highest-ranked road whose core holds the point (equal ranks: the deeper core); a plan leading onto a
    // bridge (abut) is taken as beside it, not over the point's ground, and a cutting's core ends at its wall (as
    // pass 1's hs / drop: the same ground reaches there)
    let hs0 = if cwall.is_finite() { q.h.min(cwall) } else { q.h };
    let drop0 = cwall.is_finite() && !ctop.is_finite() && d > cwall;
    if ramps && g.rk >= RANK_BUILT && !g.ramp && !g.abut && !drop0 && d - hs0 < p.rank_fade && g.rk >= st.frank {
        let cost = d - hs0 + LOWER_FIRST * target;
        if g.rk > st.frank || cost < st.fcost {
            (st.frank, st.fdeep, st.fz, st.fcost) = (g.rk, d - hs0, target, cost);
        }
    }
    if g.rk >= 0 && !g.abut && !drop0 && d - hs0 < p.rank_fade
        && (g.rk > st.hrank || (g.rk == st.hrank && d - hs0 < st.hdeep)) {
        if g.rk > st.hrank {
            (st.h2deep, st.h2id) = (f64::INFINITY, -1);
        } else if st.hid != g.rid {
            (st.h2deep, st.h2id, st.h2z) = (st.hdeep, st.hid, st.hz);
            (st.h2yield, st.h2dx, st.h2dy, st.h2open) = (st.hyield, st.hdx, st.hdy, st.hopen);
        }
        st.hdeep = d - hs0;
        if g.rk > st.hrank || (st.hid != g.rid && g.rk == st.hrank) {
            st.hrank2 = st.hrank;
        }
        st.hrank = g.rk;
        st.hid = g.rid;
        st.hz = target;
        st.hd = d;
        // (its ground is held across the carriageway; the blend starts at the painted edge, reaches the lower road's
        // full weight its shoulder plus rank_fade out: gentle on the side road too, not a step at the shoulder's edge)
        st.hyield = rank_yield(d, hs0, q.rh, p);
        st.hcar = d <= q.rh;
        st.hopen = g.open;
        st.hramp = g.ramp;
        st.hdx = g.abx / g.len.max(1e-9);       // (its direction there: the side ease below)
        st.hdy = g.aby / g.len.max(1e-9);
        st.hlat = qx * st.hdy - qy * st.hdx;    // (and how far beside its line the point lies, signed: pair1's end_clear)
        st.hrh = q.rh;
    } else if g.rk >= 0 && !g.abut && !drop0 && g.rk == st.hrank && g.rid != st.hid && d - hs0 < p.rank_fade.min(st.h2deep) {
        (st.h2deep, st.h2id, st.h2z, st.h2yield) = (d - hs0, g.rid, target, rank_yield(d, hs0, q.rh, p));
        (st.h2dx, st.h2dy, st.h2open) = (g.abx / g.len.max(1e-9), g.aby / g.len.max(1e-9), g.open);
    }
    // (past the other effects' reach only the rank's own: the rest of pass 0 changes nothing there, and running it
    // for the rank's wider reach cost ~10 % of a city block's grading)
    if d > g.far0_base {
        return;
    }
    if g.abut && d <= q.h && target > st.top {
        st.top = target;
    }
    if g.has_cut && ctop.is_finite() {     // the ground raised to a cutting's top past its wall
        let lab0 = g.l2.max(1e-24).sqrt();
        let al0 = (qx * g.abx + qy * g.aby) / lab0;
        let ahead0 = (-al0).max(al0 - lab0).max(0.0);
        let side0 = (qx * g.aby - qy * g.abx).abs() / lab0;
        let bend = q.h.min(cwall) + p.wall_flat;     // the band behind its wall
        if side0 > q.rh && ahead0 < side0 && d - bend < st.bdeep {
            st.bdeep = d - bend;
            st.bz = target;
            st.bid = g.rid;
        }
        if side0 > cwall && side0 <= creach + 0.5 && ahead0 < p.sharp_step * 2.0 && ctop > st.raised {
            st.raised = ctop;
        }
    }
    if p.sep {
        let cn = 1.0 - smooth((d - q.h) / p.core_fade);
        if cn > 0.0 {
            if cn > st.cmax {
                st.cmax = cn;
            }
            st.csum += cn;
            st.cz += cn * target;
        }
    }
}

/// Pt.ends with the piece g, whose carriageway reaches the point (the same whatever the order of the pieces).
#[inline(always)]
fn note_end(st: &mut Pt, g: &Seg, qx: f64, qy: f64) {
    let along = (qx * g.abx + qy * g.aby) / g.len;
    let ahead = (-along).max(along - g.len).max(0.0);
    let free = !g.abut && g.link & (if along < 0.0 { 1 } else { 2 }) == 0;
    let n = st.nends.min(ENDS_MAX);
    if let Some(e) = st.ends[..n].iter_mut().find(|e| e.0 == g.rid) {
        if ahead < e.1 {
            (e.1, e.2) = (ahead, free);
        } else if ahead == e.1 {
            e.2 &= free;
        }
    } else {
        if n < ENDS_MAX {
            st.ends[n] = (g.rid, ahead, free);
        }
        st.nends = st.nends.max(n) + 1;
    }
}

/// Pt.side and side2 with a piece of the road rid, the point `off` m past its painted edge (the same whatever the order).
#[inline(always)]
fn note_side(st: &mut Pt, rid: i64, off: f64) {
    if rid == st.side.0 {
        st.side.1 = st.side.1.min(off);
    } else if off < st.side.1 {
        (st.side2, st.side) = (st.side.1, (rid, off));
    } else {
        st.side2 = st.side2.min(off);
    }
}

/// m nearer that a road 1 m higher has to be to count as the one before a tunnel's ramp (Pt.fcost): the ramp goes on as the lower.
const LOWER_FIRST: f64 = 2.0;

/// How far the point is beside hid, a tunnel's open section, alone: 0 where the road that goes on from it at its level, no such
/// section, is as near (their joint), 1 where that road no longer reaches the point (Prm.rank_fade). A street along both keeps
/// its lanes level beside the one and slopes down beside the other: switched at the joint, its edge had a step of 2 to 3 m.
#[inline(always)]
fn ramp_share(st: &Pt, p: &Prm) -> f64 {
    if st.frank != st.hrank {
        return 1.0;
    }
    let level = 1.0 - smooth((st.fz - st.hz).abs() - 0.5);
    1.0 - level * (1.0 - smooth((st.fdeep - st.hdeep) / (p.rank_fade - st.hdeep).max(1e-6)))
}

/// m the point lies past the painted edge of the nearest built road but the one of the highest rank there.
#[inline(always)]
fn past_side(st: &Pt) -> f64 {
    if st.side.0 == st.hid { st.side2 } else { st.side.1 }
}

/// m the point lies past the end of the road rid (0: beside one of its pieces, or no end there).
#[inline(always)]
fn past_end(st: &Pt, rid: i64) -> f64 {
    if st.nends > ENDS_MAX {
        return 0.0;
    }
    st.ends[..st.nends].iter().find(|e| e.0 == rid && e.2).map_or(0.0, |e| e.1)
}

/// How far (m) along the approach g the point (qx, qy from its start) lies from its abutment end.
#[inline(always)]
fn to_end(g: &Seg, qx: f64, qy: f64) -> f64 {
    if g.l2 <= 1e-12 { return f64::INFINITY; }
    let along = (qx * g.abx + qy * g.aby) / g.len;
    let mut to = f64::INFINITY;
    if g.da.is_finite() { to = to.min((along + g.da).max(0.0)); }
    if g.db.is_finite() { to = to.min((g.len - along + g.db).max(0.0)); }
    to
}

/// How far a lower road eases onto the higher one's ground d from its line (Pt.hyield): 1 at its painted edge rh, 0 its
/// shoulder (to its core's edge hs) plus rank_fade out.
#[inline(always)]
fn rank_yield(d: f64, hs: f64, rh: f64, p: &Prm) -> f64 {
    1.0 - smooth(((d - rh) / ((hs - rh).max(0.0) + p.rank_fade)).clamp(0.0, 1.0))
}

/// m the abutment nearest the point (its road's whole carriageway there, both edges) stands clear of the carriageway of
/// the road at grade under the point (Pt.hid, taken as straight there); negative inside it.
#[inline(always)]
fn end_clear(st: &Pt, g: &Seg, q: &Pre) -> f64 {
    if g.l2 <= 1e-12 {
        return f64::NEG_INFINITY;
    }
    let t = ((q.qx * g.abx + q.qy * g.aby) / g.l2).clamp(0.0, 1.0);
    let (vx, vy) = (q.qx - t * g.abx, q.qy - t * g.aby);        // (from the road's end to the point)
    let lat = st.hlat - (vx * st.hdy - vy * st.hdx);
    let along = ((g.abx * st.hdx + g.aby * st.hdy) / g.len).abs();
    lat.abs() - q.rh * along - st.hrh
}

/// Pass 1 of one pair: its weight in the blend. far1: past it (d - h) no weight.
#[inline(always)]
fn pair1(st: &mut Pt, g: &Seg, q: &Pre, p: &Prm, far1: f64) {
    let d = q.d;
    // (past every blend's reach: no weight, nothing changes; the box's corners, ~half the pairs)
    if d - q.h > far1 {
        return;
    }
    let (target, cwall, ctop, side, ahead) = (q.target, q.cwall, q.ctop, q.side, q.ahead);
    // (and not far past a road's end: beside a tunnel the approach's last segment flattened a strip 10 m along it, a
    // pit beside the arch, 2026-10-17)
    // (on a cutting's side the core ends at its wall; where the ground falls away there the road ends)
    let hs = if cwall.is_finite() { q.h.min(cwall) } else { q.h };
    let drop = cwall.is_finite() && !ctop.is_finite() && d > cwall;
    let wall = st.beff - target > p.wall_cut && ahead < side && ahead < p.wall_ahead;
    let tt = if wall { p.wall_t }
             else if g.steep { (p.steep_run * (target - st.beff).abs()).clamp(p.steep_t_min, p.t_max) }
             else { (p.slope_run * (target - st.beff).abs()).clamp(p.t_min, p.t_max) };
    // a wall: flat on one terrain step behind it (no slope in front of its face), then up
    let u = ((d - hs - if wall { p.wall_flat } else { 0.0 }) / tt).clamp(0.0, 1.0);
    let w = 1.0 - u * u * (3.0 - 2.0 * u);
    // (another road's carriageway here, at another level: this road gives way past its own carriageway)
    // (a road's own carriageway never gives way: a hairpin's band over the leg above sank its lanes under the terrain,
    // the Stelvio Pass, the user's report 2026-10-21)
    // (a carriageway first: a road's cutting band reaching over another road's carriageway at another level (its
    // "climb" was that road's embankment) does not pull that road's ground; a bridge's abutment sank 2.5 m under the
    // deck into the street below, a wall cars hit, GitHub #108 Meppen)
    // (by how much: fully from wall_cut apart and yield_ramp past its carriageway, none from yield_ramp less and at its
    // edge; giving way at once there stepped a hairpin's lane 27 cm where its other leg crossed wall_cut, the Stelvio,
    // 2026-11-01)
    let ramp = p.yield_ramp.max(1e-6);
    let apart = |dz: f64| smooth((dz.abs() - p.wall_cut + ramp) / ramp);
    // (to the carriageway carid's, its height carz there, the point cdeep past its edge: negative inside)
    let to_lanes = |cdeep: f64, carz: f64, carid: i64| {
        let mut yf = 0.0f64;
        if carid >= 0 && carid != g.rid {
            yf = apart(target - carz);
        }
        // (a cutting's band: another road's alone; a pass road's legs (grading.LEG_RID_SHIFT: the same road) blend over
        // each other's bands, the ground between them a slope: giving way there drew a 5 m step along the band's edge,
        // which notches at every vertex: spikes between a hairpin's legs, the user's report 2026-11-01. On each other's
        // lanes they still give way, above)
        if st.bid >= 0 && st.bid & LEG_ROAD_MASK != g.rid & LEG_ROAD_MASK {
            yf = yf.max(apart(target - st.bz));
        }
        // (two carriageways overlapping in plan at other levels, a wall between them: the point is the road's whose
        // carriageway it lies deeper in. This one gives way from where the point lies yield_ramp deeper in the other's
        // than in its own (cdeep: the deepest's d - rh, negative inside), not only past its own edge: Vienna's S1 east
        // carriageway in its trench rose 1.6 m where a 14 m bank ramp's carriageway reached 1.5 m over its lanes, GitHub
        // #1083, Rautenweg)
        // (only a higher road over a lower one's lanes: a road in its cutting is not raised by a bank road's, the bank
        // road's edge may still come down to it; at most OVERLAP_YIELD_M: only a carriageway's edge strip gives way so, two
        // crossing deep into each other (one that should be a bridge) still blend, a wall across the lanes there was worse,
        // Porte Maillot's Voie AX; none past a road's end, over a deck, whose own rules hold there, GitHub #909)
        let over = if carid >= 0 && carid != g.rid && target > carz && q.past <= 1e-6 {
            (-cdeep).clamp(0.0, OVERLAP_YIELD_M)
        } else {
            0.0
        };
        // (nor is a lower road's carriageway what its round end reaches past where it ends: a trench ending at its tunnel 5 m
        // from the street over it took that street 0.4 m down at its bridge's end, half the trench's width off, GitHub #1753.
        // Of every piece of it that reaches there, or a short last piece leaves the one behind it pulling, #1292; at a bend
        // the road goes on, and beside its other pieces it is a carriageway, #1371. Only right at the bridge's end, where the
        // trench goes on as the tunnel under the deck: further along its side the street's edge has to come down to it, held
        // up there it stood 6 m sheer over it, Porte Maillot)
        let over = if carid >= 0 && carid != g.rid && target < carz && !g.abut && st.aid == carid && st.aend < TRENCH_END_M {
            let past = smooth(past_end(st, g.rid) / ramp) * smooth(TRENCH_END_M - st.aend);
            over.max(((q.rh - d).max(0.0) + ramp) * past)
        } else {
            over
        };
        yf * smooth((d - q.rh + over) / ramp)
    };
    let mut yf = to_lanes(st.cdeep, st.carz, st.carid);
    if st.mleft > 0.0 {
        yf += (to_lanes(st.mdeep, st.mz, st.mid) - yf) * st.mleft;
    }
    // (the floor behind a tunnel's mouth, past the open road's end: a road a tube's height over it runs over the tunnel and
    // keeps its whole carriageway, however deep in the tube's width it lies: the last 4 m before the mouth of a slip road that
    // comes up between two carriageways took half of both streets down, a pit 10 m deep, GitHub #201)
    if g.mouth && st.carid >= 0 && st.carid != g.rid {
        yf = yf.max(over_tube(st.carz - target));
    }
    if st.keeps > 0.0 && g.rid != st.carid {
        yf = yf.max(st.keeps * apart(target - st.carz));
    }
    // (past its own abutment end a road is over the deck: its round end gives way whole to the core of a road at grade
    // lower down, that road's shoulder too, not only its carriageway: the fill under a street's bridge end stood 3 m
    // high on the shoulder of I-70/71 in Columbus, GitHub #1753. Only where the abutment itself stands clear of that
    // road's carriageway: one inside it holds its ground across the lanes, and cut off there it stood as a wall; and
    // not where a third road's carriageway at the bridge's own level holds the point: a street along the deck's end)
    if q.past > 0.0 && st.hid >= 0 && st.hid != g.rid && target > st.hz {
        let free = if st.carid >= 0 && st.carid != g.rid { apart(target - st.carz) } else { 1.0 };
        yf = yf.max(free * apart(target - st.hz) * smooth(q.past / ramp) * smooth(-st.hdeep / ramp)
                    * smooth(end_clear(st, g, q) / ramp));
    }
    // (over a tunnel's ramp: TUNNEL_RAMP. A small tunnel's own open section too, and from any height over it: it is a
    // branch off the larger one's tube, no road over it. A service tunnel mapped off the motorway's, its floor on the
    // hill 9 m over the lanes and coming down through them, stood up to 2.4 m high at Fort Pitt's mouth)
    let lift = if g.ramp { 0.0 } else { p.wall_cut };
    if (0..=RAMP_MINOR).contains(&g.rk) && st.ramprk - g.rk > RANK_SIDE_MAX_DIFF && target - st.rampz > lift
        && !(st.largez - st.rampz > p.wall_cut) {
        yf = yf.max(smooth((target - st.rampz - lift) / RAMP_FADE_M));
    }
    // (a lower-ranked road gives way over a higher-ranked one's ground (grading.grade_rank): a built (paved / cobble)
    // road keeps its own ground where an unpaved dirt road or track runs beside it, and a built side road eases onto
    // a higher built one the same way. On the higher road's carriageway the lower one gives way whole; past its
    // painted edge the lower road's own target is eased onto the higher road's ground over its shoulder plus
    // rank_fade, so the side road ramps gently instead of stepping at the shoulder's edge. Only roads at grade count
    // (an abutment or bridge is not on the point's ground), and a road's own other stretches never give way: hairpins
    // as before)
    let mut tgt = target;
    // hrank starts at i64::MIN. Subtract only for a higher rank and a non-negative road.
    let higher = g.rk >= 0 && st.hrank > g.rk;
    let ranked = higher && (g.rk < RANK_BUILT || st.hrank - g.rk <= RANK_SIDE_MAX_DIFF);
    if higher && (ranked || st.hopen) && !g.abut && st.hid != g.rid {
        // (on the higher road's own carriageway its ground is held whole, whatever the height difference: a dirt path
        // 1-2 m lower beside the asphalt still left a dip in it. Past the painted edge the height fade decides: a road
        // far above or below is not on its ground)
        let ease = |hz: f64, hyield: f64, hdx: f64, hdy: f64| {
            let rf = if st.hcar { 1.0 } else {
                let dz = (target - hz).abs();
                1.0 - smooth((dz - p.wall_cut).max(0.0) / p.rank_height_fade)
            };
            // (past the painted edge only a lower road running beside the higher one eases onto its ground: one leaving it,
            // a side road's mouth, keeps its own plan, which trim_side_mouths already landed on the edge. Eased onto the
            // shoulder too, a dirt road's mouth sat flat, then climbed at twice its grade to its plan: 0.9 g at 45 mph
            // where dirt meets asphalt, Discord 2026-11-06)
            // (an unpaved road only: paved side roads over Vienna's lids stepped 1-3 m without the ease, drivability)
            let align = if st.hcar || g.rk >= RANK_BUILT { 1.0 } else {
                let c = ((g.abx * hdx + g.aby * hdy) / g.len.max(1e-9)).abs();
                smooth((c - 0.5) / (0.866 - 0.5))
            };
            // (a tunnel's open section only: a road crossing it, mapped over the tunnel, eases onto it whatever the class
            // gap; one running beside it, a street along the top of its trench, keeps its own ground: a residential street
            // over the A23's cover beside its portal stepped 1.2 m at the cover's edge, eased down to the open section)
            let cross = if ranked { 1.0 } else {
                let c = ((g.abx * hdx + g.aby * hdy) / g.len.max(1e-9)).abs();
                1.0 - smooth((c - 0.5) / (0.866 - 0.5))
            };
            // (and none round a tunnel's mouth (TUNNEL_MOUTH) for a road a level over the higher road, from sep_from up,
            // fully from sep_full: there it stands on the tunnel's cover or on the top of the cutting's wall, not on the
            // road's ground, which ends at the mouth. The mouth's own plan holds no rank for that, but the open road's
            // rank reaches rank_fade round its end and from beside the cut: a primary street over the Harbor Tunnel's lid,
            // 7 m over I-895, sagged up to 1.9 m in its two outer lanes for 38 m, eased a third of the way down. A road
            // under sep_from up, a slip road or a track joining at the mouth, eases as before (from wall_cut a track's
            // step at Casagranda's portal grew from 0.45 to 0.73 m); on the higher road's own carriageway as before)
            // (nor for the road at the mouth itself onto one a level over it, which runs on over the tunnel: where that one's
            // shoulder reached over the lanes just before the mouth, a strip of them as wide as the shoulder was eased a
            // quarter of the way up to it, a bank 1.1 to 1.5 m high across the outer lane, GitHub #450)
            // (that one only where it crosses, from 45 degrees on, none within 30, and high enough for a tube under it,
            // TUBE_UNDER_M: one that runs along beside the trench, or lies lower, is no road over the tunnel, and the trench's
            // side under its edge fell away up to 1.9 m, Madrid's Plaza de Castilla. Malaga's ramp crosses at 48 degrees)
            // (and a built road that runs along the open ramp of a covered tunnel (TUNNEL_RAMP), in full where it is high enough over
            // it for a tube and fading in from LANES_RISE_M less, within 30 degrees, none from 45 degrees on, keeps its own painted lanes along the whole ramp, not only near the
            // mouth: two streets beside a slip road that comes up between them leaned up to 3.7 m down to it, GitHub #201. One
            // lower over the ramp slopes down to it as before: no wall there where their edges meet. Only in a cutting, the land
            // itself higher than the ramp. Every piece of the street by how far the point lies past the street's own edge, not
            // that piece's: the pieces a little further off took the lanes down in waves of 0.3 m. Not beside any other road: on
            // a hillside or along a motorway's cutting the edge between two roads the map draws too near each other moved into
            // the lanes, Riva and Vienna in tests/drivability.py; nor beside an underpass open all along, Kennedybruecke)
            let covered = if st.hcar { 0.0 } else if target >= hz {
                let c = ((g.abx * hdx + g.aby * hdy) / g.len.max(1e-9)).abs();
                let lanes = if g.rk < RANK_BUILT || !st.hramp || st.hopen { 0.0 } else {
                    smooth((c - 0.707) / (0.866 - 0.707)) * (1.0 - smooth(past_side(st) / LANES_FADE_M))
                        * smooth((target - hz - TUBE_UNDER_M) / LANES_RISE_M + 1.0) * smooth(st.bs - hz - CUT_M) * ramp_share(st, p)
                };
                lanes.max(st.mouth * smooth((target - hz - p.sep_from) / (p.sep_full - p.sep_from).max(1e-6)))
            } else {
                let c = ((g.abx * hdx + g.aby * hdy) / g.len.max(1e-9)).abs();
                st.mouth * over_tube(hz - target) * (1.0 - smooth((c - 0.707) / (0.866 - 0.707)))
            };
            hyield * rf * align * cross * (1.0 - covered)
        };
        let raise = ease(st.hz, st.hyield, st.hdx, st.hdy);
        if st.hcar {
            yf = yf.max(raise * if g.rid == st.carid { 1.0 - st.keeps } else { 1.0 });
        } else if ranked && !st.hopen && !st.h2open && st.h2id >= 0 && st.h2id != g.rid && st.h2yield > 0.0 {
            // (between two higher roads: by how near each is, whole the one whose painted edge the point comes to. Onto
            // the nearer one alone the side road's ground jumped where they are equally near: a slip road between the two
            // ends of a trunk road's junction 2 m apart in height had a step of 1.4 m across it, Bran, GitHub #1681)
            // (each by what is left of its ease too: one on another level, up on its embankment or down in its cut, has no
            // say, and the nearer one's ease stays whole)
            let r2 = ease(st.h2z, st.h2yield, st.h2dx, st.h2dy);
            let near = |y: f64, r: f64| r / (1.0 - y).max(1e-9);
            let (n1, n2) = (near(st.hyield, raise), near(st.h2yield, r2));
            let sum = (n1 + n2).max(1e-12);
            // (and where both claim it at heights SIDES_APART_M apart the side road keeps its own, which leads from one to
            // the other)
            let both = 4.0 * n1 * n2 / (sum * sum);     // (1 where they are equally near)
            let own = 1.0 - both * smooth((st.hz - st.h2z).abs() / SIDES_APART_M);
            tgt = target + own * ((st.hz - target) * raise * n1 + (st.h2z - target) * r2 * n2) / sum;
        } else {
            tgt = target + (st.hz - target) * raise;
        }
    }
    // (a motorway or trunk mapped on the ground over a tunnel's open section, no cover in the elevation: the hard hold
    // is not for its rank (RANK_HOLD_MAX), and a farm track's shallow underpass pulled I-35's lanes near Des Moines
    // 1.2 m down onto its floor, GitHub #1722. The section gives way to the road over it across that road's
    // carriageway, easing back in over its shoulder; one beside it, not crossing, blends as before)
    if g.open && !st.hopen && st.hid != g.rid && st.hrank > g.rk && st.hrank > RANK_HOLD_MAX {
        let c = ((g.abx * st.hdx + g.aby * st.hdy) / g.len.max(1e-9)).abs();
        yf = yf.max(st.hyield * (1.0 - smooth((c - 0.5) / (0.866 - 0.5))));
    }
    // (a road dug out under a bridge, its rank kept below 0 as grading.dug_rank's -2 - rank, keeps out of the carriageway of the higher-ranked road it runs
    // along: a frontage road beside a trunk road, dipped with the street under the trunk's bridge, took the ground 2-7 m
    // down in the trunk's outer lane right behind the deck's end. Within 15 degrees of that road, fading out by 30: one
    // that crosses under it has its own lanes there; GitHub #1707)
    if !g.open && !st.hopen && g.rk <= -2 {
        let own = -2 - g.rk;
        let len = g.len.max(1e-9);
        let along = |dx: f64, dy: f64| smooth((((g.abx * dx + g.aby * dy) / len).abs() - 0.866) / (0.966 - 0.866));
        if st.hcar && st.hid != g.rid && st.hrank > own && st.carid == st.hid && target < st.hz {
            yf = yf.max(apart(target - st.hz) * along(st.hdx, st.hdy));
        }
        if st.aid >= 0 && st.aid != g.rid && st.ark > own && (st.carid == st.aid || st.cdeep >= 0.0) && target < st.ahz {
            yf = yf.max(apart(target - st.ahz) * along(st.adx, st.ady));
        }
    }
    // (nor does a built road that runs along an approach and lies lower take the lanes of the approach that the point lies
    // deeper in: two carriageways 9.4 m apart whose widths lie over each other, the one coming down from its bridge had
    // its inner lane 0.65 m under the deck's end, GitHub #1371. Whole at the deck's end, evenly less up to ARANK_NEAR_M
    // before it: given up over the last 6 m of those, it left a hump of 0.3 m in the street there, Perth, #514. Not one
    // that leads onto a bridge there itself, each has its own deck to meet, Prague's trunk road, unless the point is held
    // to it: Manila's other carriageway, down from its own bridge; nor one more than its
    // shoulder beside the point, Vienna's Breitenleer Strasse)
    if !g.open && (!g.abut || st.hid == g.rid) && !st.hopen && g.rk >= RANK_BUILT && st.aid >= 0 && st.aid != g.rid && st.aend < ARANK_NEAR_M && target < st.ahz {
        let c = ((g.abx * st.adx + g.aby * st.ady) / g.len.max(1e-9)).abs();
        let far = st.aend / ARANK_NEAR_M;       // (far / (2 - far): two roads of one weight, the height then changes evenly)
        yf = yf.max(smooth((c - 0.866) / (0.966 - 0.866)) * smooth((st.ahz - target - ARANK_DZ_M) / ramp)
                    * smooth(0.5 * (d - q.rh - st.adeep)) * smooth(-st.adeep / ramp) * smooth(1.0 - (d - q.rh))
                    * (1.0 - far / (2.0 - far)));
    }
    if w > 0.0 && !drop && yf < 1.0 && !(d > hs && ahead < side && target < st.top - p.wall_cut) {
        let w = w * (1.0 - yf);
        let r = d / p.blend_r;
        let mut wb = w / (1.0 + r * r);
        if p.sep {
            let rf = st.cz / st.csum.max(1e-12);
            let f = st.cmax * smooth(((target - rf).abs() - p.sep_from) / (p.sep_full - p.sep_from))
                * smooth((d - hs) / p.core_fade) * smooth((side - ahead) / p.side_fade);
            wb *= 1.0 - f;
        }
        st.num += wb * tgt;
        st.den += wb;
        if w > st.wmax {
            st.wmax = w;
        }
    }
}

/// pass 1's reach past the core: a pair with d - h past this has u >= 1 (its core hs <= h, its ramp tt <= t_max, a
/// wall's flat and ramp wall_flat + wall_t), so w = 0: skipped (a margin for the rounding)
#[inline(always)]
fn far1(p: &Prm) -> f64 {
    p.t_max.max(p.wall_flat + p.wall_t) + 1e-6
}

/// The points' box as the reference takes it (f64::min / max: NaN coordinates passed over).
fn bounds(px: &ArrayView1<f64>, py: &ArrayView1<f64>) -> (f64, f64, f64, f64) {
    let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for i in 0..px.len() {
        x0 = x0.min(px[i]); x1 = x1.max(px[i]);
        y0 = y0.min(py[i]); y1 = y1.max(py[i]);
    }
    (x0, y0, x1, y1)
}

/// The reference traversal (lib.rs grade_points): segments outer, then bucket rows, then the points sorted by bucket
/// (stable), the state per point in an array. `keep`: the segments taken part (None: all).
pub fn bucketed(px: ArrayView1<f64>, py: ArrayView1<f64>, base: ArrayView1<f64>, s: &Segs, p: &Prm,
                keep: Option<&[bool]>) -> Vec<f64> {
    let n = px.len();
    let mut out: Vec<f64> = base.iter().copied().collect();
    if n == 0 {
        return out;
    }
    // the segments taking part, in their order
    let segs: Vec<Seg> = (0..s.h.len()).filter(|&i| keep.map_or(true, |k| k[i])).map(|i| prep(s, i, p)).collect();
    let sharp = segs.iter().any(|g| g.has_cut);
    let ramps = segs.iter().any(|g| g.ramp);
    let (x0, y0, x1, y1) = bounds(&px, &py);
    let bucket = p.bucket;
    let bxs: Vec<i64> = (0..n).map(|i| ((px[i] - x0) / bucket).floor() as i64).collect();
    let bys: Vec<i64> = (0..n).map(|i| ((py[i] - y0) / bucket).floor() as i64).collect();
    let nbx = bxs.iter().copied().max().unwrap() + 1;
    let keys: Vec<i64> = (0..n).map(|i| bys[i] * nbx + bxs[i]).collect();
    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by_key(|&i| keys[i]);                    // stable, as argsort(kind="stable")
    let sk: Vec<i64> = order.iter().map(|&i| keys[i]).collect();
    // the points and their state in that order (the pairs loop reads them in runs)
    let xs: Vec<f64> = order.iter().map(|&i| px[i]).collect();
    let ys: Vec<f64> = order.iter().map(|&i| py[i]).collect();
    let mut st: Vec<Pt> = order.iter().map(|&i| Pt::new(base[i])).collect();
    let f1 = far1(p);
    for pass in 0..2 {
        if pass == 1 {
            for q in st.iter_mut() {
                q.between(p, sharp);
            }
        }
        for g in segs.iter() {
            let r = reach(g, pass, p);
            let (lo_x, hi_x, lo_y, hi_y) = seg_box(g, r);
            if hi_x < x0 || lo_x > x1 || hi_y < y0 || lo_y > y1 {
                continue;
            }
            let cx0 = 0i64.max(((lo_x - x0) / bucket).floor() as i64);
            let cx1 = (nbx - 1).min(((hi_x - x0) / bucket).floor() as i64);
            let cy0 = 0i64.max(((lo_y - y0) / bucket).floor() as i64);
            let cy1 = ((hi_y - y0) / bucket).floor() as i64;
            for row in cy0..=cy1 {
                let i0 = sk.partition_point(|&k| k < row * nbx + cx0);
                let i1 = sk.partition_point(|&k| k <= row * nbx + cx1);
                for idx in i0..i1.max(i0) {
                    let (qx, qy, tu, t, d) = dist(g, xs[idx], ys[idx]);
                    // (the reach tests before the pair's target, banking and cutting lookups)
                    if pass == 0 {
                        if d > g.far0 {
                            continue;
                        }
                        pair0(&mut st[idx], g, &pre::<false>(g, qx, qy, tu, t, d, p), p, ramps);
                    } else {
                        if d - g.h > f1 {
                            continue;
                        }
                        pair1(&mut st[idx], g, &pre::<true>(g, qx, qy, tu, t, d, p), p, f1);
                    }
                }
            }
        }
    }
    for j in 0..n {
        out[order[j]] = st[j].finish(p.lift);
    }
    out
}

/// A segment's box grown by r (from its ends, as the reference: min / max of a and b).
#[inline(always)]
fn seg_box(g: &Seg, r: f64) -> (f64, f64, f64, f64) {
    (g.lox - r, g.hix + r, g.loy - r, g.hiy + r)
}

/// The reference's visit of one segment in one pass: the bucket squares (cx0..=cx1, cy0..=cy1) whose points it pairs
/// with (NONE where it skips the segment: no square).
#[derive(Clone, Copy)]
struct Visit {
    cx0: i64, cx1: i64, cy0: i64, cy1: i64,
}

impl Visit {
    const NONE: Visit = Visit { cx0: 1, cx1: 0, cy0: 1, cy1: 0 };

    #[inline(always)]
    fn takes(&self, bx: i64, by: i64) -> bool {
        bx >= self.cx0 && bx <= self.cx1 && by >= self.cy0 && by <= self.cy1
    }

    fn some(&self) -> bool {
        self.cx0 <= self.cx1 && self.cy0 <= self.cy1
    }
}

/// m the fine bins' reach is grown by past a segment's and its squares' edges: far over the rounding (a point whose
/// computed distance is within reach lies within ~1e-12 m of it)
const BIN_MARGIN_M: f64 = 1e-3;

/// grading.grade_points by fine bins (see the module doc): the same heights as `bucketed`, bit for bit. bin_m: the
/// fine bins' size (m; grown where the points are sparse, at most ~2 bins per point).
pub fn binned(px: ArrayView1<f64>, py: ArrayView1<f64>, base: ArrayView1<f64>, s: &Segs, p: &Prm,
              keep: Option<&[bool]>, bin_m: f64) -> Vec<f64> {
    // (compiled for AVX2 too, picked where the CPU has it: the distances 4 lanes wide and floor() inline. The same
    // IEEE operations either way, so the same heights; no FMA: Rust never fuses a multiply and an add on its own)
    #[cfg(target_arch = "x86_64")]
    {
        if std::env::var_os("BNE_GRADE_NO_AVX2").is_none() && is_x86_feature_detected!("avx2") {
            return unsafe { binned_avx2(px, py, base, s, p, keep, bin_m) };
        }
    }
    binned_impl(px, py, base, s, p, keep, bin_m, false)
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn binned_avx2(px: ArrayView1<f64>, py: ArrayView1<f64>, base: ArrayView1<f64>, s: &Segs, p: &Prm,
                      keep: Option<&[bool]>, bin_m: f64) -> Vec<f64> {
    binned_impl(px, py, base, s, p, keep, bin_m, true)
}

#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn binned_impl(px: ArrayView1<f64>, py: ArrayView1<f64>, base: ArrayView1<f64>, s: &Segs, p: &Prm,
               keep: Option<&[bool]>, bin_m: f64, avx2: bool) -> Vec<f64> {
    let n = px.len();
    let mut out: Vec<f64> = base.iter().copied().collect();
    if n == 0 {
        return out;
    }
    // the segments taking part, in their order (a road tile's few of a whole plan set's)
    let segs: Vec<Seg> = (0..s.h.len()).filter(|&i| keep.map_or(true, |k| k[i])).map(|i| prep(s, i, p)).collect();
    let ns = segs.len();
    let sharp = segs.iter().any(|g| g.has_cut);
    let (x0, y0, x1, y1) = bounds(&px, &py);
    let bucket = p.bucket;
    let f1 = far1(p);
    let pxv = px.as_slice().map_or_else(|| px.to_vec().into(), std::borrow::Cow::Borrowed);
    let pyv = py.as_slice().map_or_else(|| py.to_vec().into(), std::borrow::Cow::Borrowed);
    let (px, py) = (&pxv[..n], &pyv[..n]);
    // each point's bucket square, as the reference sorts it (a NaN coordinate: square 0, as its cast)
    let mut bxs: Vec<i64> = vec![0; n];
    let mut bys: Vec<i64> = vec![0; n];
    for i in 0..n {
        bxs[i] = ((px[i] - x0) / bucket).floor() as i64;
        bys[i] = ((py[i] - y0) / bucket).floor() as i64;
    }
    let nbx = bxs.iter().copied().max().unwrap() + 1;
    // each segment's visit per pass (the reference's squares; NONE: the segments it skips)
    let mut visits: [Vec<Visit>; 2] = [Vec::with_capacity(ns), Vec::with_capacity(ns)];
    for pass in 0..2 {
        for g in segs.iter() {
            let r = reach(g, pass, p);
            let (lo_x, hi_x, lo_y, hi_y) = seg_box(g, r);
            if hi_x < x0 || lo_x > x1 || hi_y < y0 || lo_y > y1 {
                visits[pass].push(Visit::NONE);
                continue;
            }
            let cx0 = 0i64.max(((lo_x - x0) / bucket).floor() as i64);
            let cx1 = (nbx - 1).min(((hi_x - x0) / bucket).floor() as i64);
            let cy0 = 0i64.max(((lo_y - y0) / bucket).floor() as i64);
            let cy1 = ((hi_y - y0) / bucket).floor() as i64;
            let v = Visit { cx0, cx1, cy0, cy1 };
            visits[pass].push(if v.some() { v } else { Visit::NONE });
        }
    }
    // the fine bins over the points' box (at most ~2 per point plus a few: a sparse batch's grown)
    let (wx, wy) = ((x1 - x0).max(0.0), (y1 - y0).max(0.0));
    if !(wx.is_finite() && wy.is_finite()) {      // (an infinite coordinate: the reference's walk)
        return bucketed(ArrayView1::from(px), ArrayView1::from(py), base, s, p, keep);
    }
    let mut fb = bin_m.max(0.5);
    let cap = (2 * n + 64) as f64;
    while ((wx / fb).floor() + 1.0) * ((wy / fb).floor() + 1.0) > cap {
        fb *= 1.5;
    }
    let fnx = (wx / fb).floor() as usize + 1;
    let fny = (wy / fb).floor() as usize + 1;
    let nb = fnx * fny;
    // the points by bin (counting sort; a NaN or out of range coordinate clamped: such a point pairs with nothing
    // anyway, see below)
    let mut pstart = vec![0u32; nb + 1];
    let mut pb: Vec<u32> = vec![0; n];
    for i in 0..n {
        let ix = ((px[i] - x0) / fb).floor();
        let iy = ((py[i] - y0) / fb).floor();
        let ix = if ix.is_finite() { (ix.max(0.0) as usize).min(fnx - 1) } else { 0 };
        let iy = if iy.is_finite() { (iy.max(0.0) as usize).min(fny - 1) } else { 0 };
        pb[i] = (iy * fnx + ix) as u32;
    }
    for &b in &pb {
        pstart[b as usize + 1] += 1;
    }
    for k in 0..nb {
        pstart[k + 1] += pstart[k];
    }
    let mut fill = pstart.clone();
    let mut porder = vec![0u32; n];
    for i in 0..n {
        let b = pb[i] as usize;
        porder[fill[b] as usize] = i as u32;
        fill[b] += 1;
    }
    drop(pb);
    // each pass's segments per bin, in segment order: every bin a segment's effect can reach (pass 0: far0, pass 1:
    // h + far1) within its visit's squares, its distance from the bin's centre within that plus the bin's half
    // diagonal (and a margin for the rounding)
    let half_diag = fb * std::f64::consts::FRAC_1_SQRT_2;
    let mut lists: Vec<(Vec<u32>, Vec<u32>)> = Vec::with_capacity(2);
    let threads = crate::par::threads_for(n, BIN_POINTS_PER_THREAD);
    // (the segments in runs over the threads, each run's (bin, segment) pairs in segment order, the runs joined in
    // their order: the serial loop's list)
    let nparts = if threads > 1 { (threads * 4).min(ns.max(1)) } else { 1 };
    let mut found: Vec<(u32, u32)> = Vec::new();
    let mut outs: Vec<Vec<(u32, u32)>> = (0..nparts).map(|_| Vec::new()).collect();
    for pass in 0..2 {
        found.clear();
        let seg_bins = |si: usize, found: &mut Vec<(u32, u32)>| {
            let g = &segs[si];
            let v = visits[pass][si];
            if !v.some() {
                return;
            }
            let r = if pass == 0 { g.far0 } else { g.h + f1 };
            let (lo_x, hi_x, lo_y, hi_y) = seg_box(g, r + BIN_MARGIN_M);
            // (and within the visit's squares)
            let lo_x = lo_x.max(x0 + v.cx0 as f64 * bucket - BIN_MARGIN_M);
            let hi_x = hi_x.min(x0 + (v.cx1 + 1) as f64 * bucket + BIN_MARGIN_M);
            let lo_y = lo_y.max(y0 + v.cy0 as f64 * bucket - BIN_MARGIN_M);
            let hi_y = hi_y.min(y0 + (v.cy1 + 1) as f64 * bucket + BIN_MARGIN_M);
            if !(lo_x <= hi_x && lo_y <= hi_y) {
                return;
            }
            let bx0 = ((lo_x - x0) / fb).floor().max(0.0) as usize;
            let bx1 = (((hi_x - x0) / fb).floor().max(0.0) as usize).min(fnx - 1);
            let by0 = ((lo_y - y0) / fb).floor().max(0.0) as usize;
            let by1 = (((hi_y - y0) / fb).floor().max(0.0) as usize).min(fny - 1);
            if bx0 > bx1 || by0 > by1 {
                return;
            }
            let lim = r + half_diag + BIN_MARGIN_M;
            for by in by0..=by1 {
                let cy = y0 + (by as f64 + 0.5) * fb;
                for bx in bx0..=bx1 {
                    let b = by * fnx + bx;
                    if pstart[b + 1] == pstart[b] {
                        continue;
                    }
                    let cx = x0 + (bx as f64 + 0.5) * fb;
                    if dist(g, cx, cy).4 <= lim {
                        found.push((b as u32, si as u32));
                    }
                }
            }
        };
        if nparts <= 1 {
            for si in 0..ns {
                seg_bins(si, &mut found);
            }
        } else {
            let per = ns.div_ceil(nparts);
            let parts: Vec<(usize, &mut Vec<(u32, u32)>)> = outs.iter_mut().enumerate().collect();
            crate::par::run_parts(parts, threads, |(k, out)| {
                out.clear();
                for si in (k * per).min(ns)..((k + 1) * per).min(ns) {
                    seg_bins(si, out);
                }
            });
            for o in outs.iter() {
                found.extend_from_slice(o);
            }
        }
        // (by bin, stable: each bin's segments in their order)
        let mut start = vec![0u32; nb + 1];
        for &(b, _) in &found {
            start[b as usize + 1] += 1;
        }
        for k in 0..nb {
            start[k + 1] += start[k];
        }
        let mut items = vec![0u32; found.len()];
        let mut at = start.clone();
        for &(b, si) in &found {
            items[at[b as usize] as usize] = si;
            at[b as usize] += 1;
        }
        lists.push((start, items));
    }
    drop(found);
    drop(outs);
    // each bin's points against its lists, segment by segment (each point still meets its segments in their order,
    // the bin's points' state in a small buffer: the pairs of one segment and the bin's points are independent, so
    // their divisions and roots overlap): pass 0, then pass 1. The bins in runs over up to par::threads() threads
    // (each point's height from its own pairs only, in the same order: the same bits on any number of threads), the
    // heights in the points' bin order, then put in place
    let c = BinCtx { segs: &segs, visits: &visits, lists: &lists, pstart: &pstart, porder: &porder, px, py,
                     bxs: &bxs, bys: &bys, base: base.view(), p, sharp, f1 };
    let mut res = vec![0f64; n];
    if threads <= 1 {
        bins_part(&c, 0, nb, &mut res, avx2);
    } else {
        // (runs of bins of about equal points, several per thread: the bins' costs differ with the roads near them)
        let want = (threads * 8).min(nb);
        let per = n.div_ceil(want).max(1);
        let mut parts: Vec<(usize, usize, &mut [f64])> = Vec::with_capacity(want + 1);
        let mut rest: &mut [f64] = &mut res;
        let mut b0 = 0usize;
        while b0 < nb {
            let mut b1 = b0 + 1;
            while b1 < nb && ((pstart[b1] - pstart[b0]) as usize) < per {
                b1 += 1;
            }
            let len = (pstart[b1] - pstart[b0]) as usize;
            let (head, tail) = std::mem::take(&mut rest).split_at_mut(len);
            parts.push((b0, b1, head));
            rest = tail;
            b0 = b1;
        }
        crate::par::run_parts(parts, threads, |(b0, b1, r)| bins_part(&c, b0, b1, r, avx2));
    }
    for (k, &i) in porder.iter().enumerate() {
        out[i as usize] = res[k];
    }
    out
}

/// grade_points_binned's points per thread at least (a road tile's few thousand on the calling thread; a block's 1 M
/// over par::threads()).
const BIN_POINTS_PER_THREAD: usize = 16384;

/// What the bins' pairs read (binned_impl's tables).
struct BinCtx<'a> {
    segs: &'a [Seg],
    visits: &'a [Vec<Visit>; 2],
    lists: &'a [(Vec<u32>, Vec<u32>)],
    pstart: &'a [u32],
    porder: &'a [u32],
    px: &'a [f64],
    py: &'a [f64],
    bxs: &'a [i64],
    bys: &'a [i64],
    base: ArrayView1<'a, f64>,
    p: &'a Prm,
    sharp: bool,
    f1: f64,
}

/// The heights of the points of bins b0..b1 (res: theirs, in porder's order from pstart[b0]).
fn bins_part(c: &BinCtx, b0: usize, b1: usize, res: &mut [f64], avx2: bool) {
    #[cfg(target_arch = "x86_64")]
    {
        if avx2 {
            return unsafe { bins_part_avx2(c, b0, b1, res) };
        }
    }
    let _ = avx2;
    bins_part_impl(c, b0, b1, res)
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn bins_part_avx2(c: &BinCtx, b0: usize, b1: usize, res: &mut [f64]) {
    bins_part_impl(c, b0, b1, res)
}

#[inline(always)]
fn bins_part_impl(c: &BinCtx, b0: usize, b1: usize, res: &mut [f64]) {
    let (segs, visits, pstart, porder, px, py, bxs, bys, base, p, sharp, f1) =
        (c.segs, c.visits, c.pstart, c.porder, c.px, c.py, c.bxs, c.bys, &c.base, c.p, c.sharp, c.f1);
    let (s0, i0) = (&c.lists[0].0, &c.lists[0].1);
    let (s1, i1) = (&c.lists[1].0, &c.lists[1].1);
    let r0 = pstart[b0] as usize;
    let (mut xs, mut ys, mut bxv, mut byv, mut idv) = (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new());
    let mut sts: Vec<Pt> = Vec::new();
    let mut ln = Lanes::default();
    let mut sel: Vec<usize> = Vec::new();
    let mut pr: Vec<Pre> = Vec::new();
    for b in b0..b1 {
        let (pa, pz) = (pstart[b] as usize, pstart[b + 1] as usize);
        if pa == pz {
            continue;
        }
        xs.clear(); ys.clear(); bxv.clear(); byv.clear(); idv.clear(); sts.clear();
        let (mut qx0, mut qx1, mut qy0, mut qy1) = (i64::MAX, i64::MIN, i64::MAX, i64::MIN);
        for (k, &pi) in porder[pa..pz].iter().enumerate() {
            let i = pi as usize;
            let (x, y) = (px[i], py[i]);
            // (a NaN coordinate: no pair changes the reference's state, as no comparison holds; its bin's lists may
            // not hold every segment its square 0 meets, so it is left without pairs)
            if !(x.is_finite() && y.is_finite()) {
                let mut st = Pt::new(base[i]);
                st.between(p, sharp);
                res[pa + k - r0] = st.finish(p.lift);
                continue;
            }
            xs.push(x); ys.push(y); idv.push(pa + k - r0);
            bxv.push(bxs[i]); byv.push(bys[i]);
            qx0 = qx0.min(bxs[i]); qx1 = qx1.max(bxs[i]); qy0 = qy0.min(bys[i]); qy1 = qy1.max(bys[i]);
            sts.push(Pt::new(base[i]));
        }
        let m = xs.len();
        ln.resize(m);
        let ramps = i0[s0[b] as usize..s0[b + 1] as usize].iter().any(|&si| segs[si as usize].ramp);
        for pass in 0..2 {
            let l = if pass == 0 { &i0[s0[b] as usize..s0[b + 1] as usize] } else { &i1[s1[b] as usize..s1[b + 1] as usize] };
            for &si in l {
                let si = si as usize;
                let v = &visits[pass][si];
                let g = &segs[si];
                // (the bin's points' squares all inside the segment's: no test per point; none: no pairs)
                let all = qx0 >= v.cx0 && qx1 <= v.cx1 && qy0 >= v.cy0 && qy1 <= v.cy1;
                if !all && (qx1 < v.cx0 || qx0 > v.cx1 || qy1 < v.cy0 || qy0 > v.cy1) {
                    continue;
                }
                // every point's (qx, qy, t, d) at once (dist's arithmetic, IEEE in each lane: the same values, the
                // divisions and roots side by side instead of one pair's after another's), then the pairs within the
                // pass's reach (the pairs' own first test: those past it change nothing)
                ln.dists(g, &xs, &ys);
                let dds = &ln.d;
                sel.clear();
                if pass == 0 {
                    for j in 0..m {
                        if !(dds[j] > g.far0) && (all || v.takes(bxv[j], byv[j])) {
                            sel.push(j);
                        }
                    }
                    ln.pres::<false>(g, p, &sel, &mut pr);
                    for (k, &j) in sel.iter().enumerate() {
                        pair0(&mut sts[j], g, &pr[k], p, ramps);
                    }
                } else {
                    for j in 0..m {
                        if !(dds[j] - g.h > f1) && (all || v.takes(bxv[j], byv[j])) {
                            sel.push(j);
                        }
                    }
                    ln.pres::<true>(g, p, &sel, &mut pr);
                    for (k, &j) in sel.iter().enumerate() {
                        pair1(&mut sts[j], g, &pr[k], p, f1);
                    }
                }
            }
            if pass == 0 {
                for st in sts.iter_mut() {
                    st.between(p, sharp);
                }
            }
        }
        for j in 0..m {
            res[idv[j]] = sts[j].finish(p.lift);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::{arr1, arr2, Array1, Array2};

    /// grading.py's settings (2026-12-22).
    fn prm() -> Prm {
        Prm { extrap: 4.0, lift: 0.0, slope_run: 2.0, t_min: 5.0, t_max: 12.0, steep_run: 0.5, steep_t_min: 1.5, blend_r: 4.0,
              bucket: 32.0, wall_cut: 2.0, wall_t: 0.8, wall_flat: 1.0, wall_ahead: 2.5, sep: true, sep_from: 2.0,
              sep_full: 4.0, core_fade: 2.0, side_fade: 2.0, sharp_step: 1.0, yield_ramp: 0.5, rank_fade: 8.0,
              rank_height_fade: 8.0, abut_under: 0.08 }
    }

    /// A motorway along y (0 m, 8 m of carriageway and 3 m of shoulder each side) and a street 5.5 m up from the
    /// east, its bridge starting at x = 12.8: the ground at the points along the street's line. low_z: the motorway's.
    fn ground(xs: &[f64], low_z: f64) -> Vec<f64> {
        let nan = f64::NAN;
        let (a, b) = (arr2(&[[0.0, -100.0], [60.0, 0.0]]), arr2(&[[0.0, 100.0], [12.8, 0.0]]));
        let z = arr1(&[low_z, 5.5]);
        let (h, rh) = (arr1(&[11.0, 6.7]), arr1(&[8.0, 4.9]));
        let (rid, rk) = (arr1(&[0i64, 1]), arr1(&[7i64, 5]));
        let (abut, zero, flat) = (arr1(&[0u8, 1]), arr1(&[0u8, 0]), arr1(&[0.0, 0.0]));
        let cut = arr2(&[[nan; 6], [nan; 6]]);
        let abut_d = arr2(&[[nan, nan], [nan, 0.0]]);
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: abut.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: zero.view(), link: zero.view(), abut_d: abut_d.view() };
        let (px, py, base) = (arr1(xs), arr1(&vec![0.0; xs.len()]), arr1(&vec![low_z; xs.len()]));
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
        assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
        got
    }

    #[test]
    fn a_bridge_end_leaves_the_shoulder_under_it_clear() {
        let z = ground(&[0.0, 7.9, 8.7, 9.5, 10.4, 20.0], 0.0);
        assert!(z[..5].iter().all(|v| v.abs() < 0.05), "{z:?}");
        assert!((z[5] - 5.5).abs() < 0.05, "{z:?}");       // (the street's own approach stays up)
        // a road at the street's own level is no road under a bridge: nothing gives way
        let z = ground(&[8.7, 10.4], 5.5);
        assert!(z.iter().all(|v| (v - 5.5).abs() < 0.3), "{z:?}");
    }

    /// A motorway (0 m, 7.4 m of carriageway and 3 m of shoulder each side) along y crossing a farm track's tunnel part
    /// 2 m under it, open all along or not: the ground along the motorway's line, off metres beside it.
    fn over_track(open: bool, off: f64) -> Vec<f64> {
        let nan = f64::NAN;
        let (a, b) = (arr2(&[[0.0, -100.0], [-100.0, 0.0]]), arr2(&[[0.0, 100.0], [100.0, 0.0]]));
        let z = arr1(&[0.0, -2.0]);
        let (h, rh) = (arr1(&[10.4, 2.5]), arr1(&[7.4, 2.0]));
        let (rid, rk) = (arr1(&[0i64, 1]), arr1(&[RANK_HOLD_MAX + 1, RANK_BUILT + 1]));
        let (zero, flat) = (arr1(&[0u8, 0]), arr1(&[0.0, 0.0]));
        let st = arr1(&[0u8, if open { OPEN_TUNNEL } else { 0 }]);
        let (cut, abut_d) = (arr2(&[[nan; 6], [nan; 6]]), arr2(&[[nan, nan], [nan, nan]]));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
        let ys: Vec<f64> = (0..41).map(|i| i as f64 - 20.0).collect();
        let (px, py, base) = (arr1(&[off; 41]), arr1(&ys), arr1(&[0.0; 41]));
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
        assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
        got
    }

    #[test]
    fn an_open_tunnel_gives_way_under_a_motorway() {
        let low = |z: &[f64]| z.iter().fold(0.0f64, |m, v| m.min(*v));
        assert!(low(&over_track(false, 0.0)) < -0.5);       // (the dip this fixes)
        for off in [-7.0, 0.0, 7.0] {
            assert!(low(&over_track(true, off)) > -0.01, "the lanes keep their height {off} m from the middle");
        }
        assert!(low(&over_track(true, 25.0)) < -1.9, "the track keeps its own beside the motorway");
    }

    /// (#1707) A trunk road (0 m) up to its bridge's end at y = 0 and a road dug out 6 m under it, its line at the
    /// angle whose tangent is slant to the trunk road's, x0 m beside its end: the ground at (x, y). rank: the dug
    /// road's own (grading.dug_rank), None: no such road.
    fn beside_a_dug_road(rank: Option<i64>, slant: f64, x0: f64, x: f64, y: f64) -> f64 {
        use numpy::ndarray::s as sl;
        let nan = f64::NAN;
        let n = if rank.is_some() { 2 } else { 1 };
        let (a, b) = (arr2(&[[0.0, -100.0], [x0 - 90.0 * slant, -90.0]]), arr2(&[[0.0, 0.0], [x0 + 90.0 * slant, 90.0]]));
        let z = arr1(&[0.0, -6.0]);
        let (h, rh) = (arr1(&[10.4, 3.5]), arr1(&[7.4, 2.5]));
        let (rid, rk) = (arr1(&[0i64, 1]), arr1(&[RANK_BUILT + 13, -2 - rank.unwrap_or(0)]));
        let (zero, flat) = (arr1(&[0u8, 0]), arr1(&[0.0, 0.0]));
        let abut = arr1(&[1u8, 0]);
        let (cut, abut_d) = (arr2(&[[nan; 6], [nan; 6]]), arr2(&[[nan, 0.0], [nan, nan]]));
        let s = Segs { a: a.slice(sl![..n, ..]), b: b.slice(sl![..n, ..]), za: z.slice(sl![..n]), zb: z.slice(sl![..n]), width_delta: None,
                       h: h.slice(sl![..n]), rh: rh.slice(sl![..n]), rid: rid.slice(sl![..n]), rk: rk.slice(sl![..n]), abut: abut.slice(sl![..n]),
                       cut: cut.slice(sl![..n, ..]), ba: flat.slice(sl![..n]), bb: flat.slice(sl![..n]), steep: zero.slice(sl![..n]),
                       link: zero.slice(sl![..n]), abut_d: abut_d.slice(sl![..n, ..]) };
        let (px, py, base) = (arr1(&[x]), arr1(&[y]), arr1(&[0.0]));
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        assert!(got.iter().zip(&binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0)).all(|(u, v)| u.to_bits() == v.to_bits()));
        got[0]
    }

    #[test]
    fn a_dug_out_frontage_road_keeps_out_of_the_trunk_road_it_runs_along() {
        let (low, same) = (RANK_BUILT + 3, RANK_BUILT + 13);
        for (x, y) in [(5.5, -8.0), (4.5, -8.0), (5.5, -4.0), (5.2, -14.0)] {
            assert!(beside_a_dug_road(None, 0.05, 7.5, x, y).abs() < 0.35);
            let z = beside_a_dug_road(Some(low), 0.05, 7.5, x, y);
            assert!(z > -0.35, "the outer lane keeps its ground at {x}, {y}: {z}");
            // (a road of the trunk's own class beside it, and one that crosses under its bridge: as before)
            assert!(beside_a_dug_road(Some(same), 0.05, 7.5, x, y) < z - 0.3, "{x}, {y}");
        }
        assert!(beside_a_dug_road(Some(low), 0.05, 7.5, 8.0, -10.0) < -4.0, "the frontage road keeps its own lanes");
        let (cross, was) = (beside_a_dug_road(Some(low), 2.0, 7.5, 5.5, -4.0), beside_a_dug_road(Some(same), 2.0, 7.5, 5.5, -4.0));
        assert!(cross == was && cross < -1.0, "a crossing road keeps its ground: {cross} {was}");
    }

    /// (#511) A street 13 m wide down from a bridge's end at y = 0 (27 m), 6 or 10 % to y = 12 and level from there on, in
    /// pieces of 4 m, the ones within 14 m of the end marked as its approach: the ground along its line. What is left off
    /// that line is under 0.25 m (OWN_STEP_M), the same at both slopes; without the rule it was 0.39 m at 6 %.
    #[test]
    fn a_street_keeps_its_slope_down_from_a_bridge() {
        let nan = f64::NAN;
        let n = 10;
        for slope in [0.06, 0.10] {
        let zat = |y: f64| 27.0 - slope * y.min(12.0);
        let a = Array2::from_shape_fn((n, 2), |(i, k)| if k == 1 { 4.0 * i as f64 } else { 0.0 });
        let b = Array2::from_shape_fn((n, 2), |(i, k)| if k == 1 { 4.0 * (i + 1) as f64 } else { 0.0 });
        let (za, zb) = (Array1::from_shape_fn(n, |i| zat(4.0 * i as f64)), Array1::from_shape_fn(n, |i| zat(4.0 * (i + 1) as f64)));
        let (h, rh, flat) = (Array1::from_elem(n, 9.6), Array1::from_elem(n, 6.5), Array1::from_elem(n, 0.0));
        let (rid, rk) = (Array1::from_elem(n, 5i64), Array1::from_elem(n, 112i64));
        let abut = Array1::from_shape_fn(n, |i| u8::from(4 * i < 12));
        let zero = Array1::from_elem(n, 0u8);
        let link = Array1::from_shape_fn(n, |i| if i == 0 { 2u8 } else { 3 });
        let abut_d = Array2::from_shape_fn((n, 2), |(i, k)| if k == 0 && 4 * i < 12 { 4.0 * i as f64 } else { nan });
        let cut = Array2::from_elem((n, 6), nan);
        let s = Segs { a: a.view(), b: b.view(), za: za.view(), zb: zb.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: abut.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: zero.view(), link: link.view(), abut_d: abut_d.view() };
        for x in [-5.0, 0.0, 5.0] {
            let ys: Vec<f64> = (0..57).map(|i| 0.5 + 0.5 * i as f64).collect();
            let (px, py, base) = (Array1::from_elem(ys.len(), x), Array1::from_vec(ys.clone()), Array1::from_elem(ys.len(), 24.0));
            let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
            let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
            assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
            for (y, z) in ys.iter().zip(&got) { assert!((z - zat(*y)).abs() < 0.25, "{x} {y}: {z} not {}", zat(*y)); }
            for w in got.windows(2) { assert!((w[1] - w[0]).abs() < 0.2, "{x}: {got:?}"); }
        }
        }
    }

    /// Two roads of one class (carriageway 7 m and shoulder 1 m each side), a line each with its height, whether it leads
    /// onto a bridge at its end b, and whether it goes on before / after: the ground at the points.
    fn two(lines: [([f64; 2], [f64; 2], f64, bool, u8); 2], rks: [i64; 2], base: f64, pts: &[[f64; 2]]) -> Vec<f64> {
        two_flagged(lines, rks, [0, 0], base, pts)
    }

    /// The same with the two roads' flags (Segs.steep).
    fn two_flagged(lines: [([f64; 2], [f64; 2], f64, bool, u8); 2], rks: [i64; 2], flags: [u8; 2], base: f64, pts: &[[f64; 2]]) -> Vec<f64> {
        let nan = f64::NAN;
        let a = arr2(&[lines[0].0, lines[1].0]);
        let b = arr2(&[lines[0].1, lines[1].1]);
        let z = arr1(&[lines[0].2, lines[1].2]);
        let (h, rh, flat) = (arr1(&[8.0, 8.0]), arr1(&[7.0, 7.0]), arr1(&[0.0, 0.0]));
        let (rid, rk) = (arr1(&[1i64, 2]), arr1(&rks));
        let abut = arr1(&[u8::from(lines[0].3), u8::from(lines[1].3)]);
        let link = arr1(&[lines[0].4, lines[1].4]);
        let flags = arr1(&flags);
        let abut_d = arr2(&[[nan, if lines[0].3 { 0.0 } else { nan }], [nan, if lines[1].3 { 0.0 } else { nan }]]);
        let cut = arr2(&[[nan; 6], [nan; 6]]);
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: abut.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: flags.view(), link: link.view(), abut_d: abut_d.view() };
        let px = Array1::from_iter(pts.iter().map(|p| p[0]));
        let py = Array1::from_iter(pts.iter().map(|p| p[1]));
        let base = Array1::from_elem(pts.len(), base);
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
        assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
        got
    }

    /// (#1371) A carriageway leading onto its bridge at y = 0 and the opposite one 9.4 m beside it, 1.8 m lower.
    #[test]
    fn a_lower_carriageway_leaves_the_lanes_at_a_bridge_end() {
        let rk = [RANK_BUILT + 18; 2];
        let beside = |lead: bool, dx: f64, pts: &[[f64; 2]]| {
            two([([0.0, -60.0], [0.0, 0.0], 2.0, lead, 1), ([9.4 - 60.0 * dx, -60.0], [9.4 + 60.0 * dx, 60.0], 0.2, false, 3)], rk, 0.0, pts)
        };
        let lane = [[2.4, -1.0], [3.4, -1.0], [3.4, -3.0], [3.4, -5.0], [3.4, -7.0], [3.4, -9.0], [3.4, -11.0], [3.4, -13.0]];
        let z = beside(true, 0.0, &lane);
        assert!(z[0] > 1.95 && z[1] > 1.95, "{z:?}");
        // (#514: and comes to that height evenly over the 12 m before it, no hump where the rule ends)
        let step: Vec<f64> = z[1..].windows(2).map(|w| w[0] - w[1]).collect();
        assert!(step.iter().all(|v| *v > 0.0 && *v < 0.15), "{step:?}");
        assert!(beside(true, 0.0, &[[9.4, -1.0]])[0] < 0.45, "the lower one keeps its own lanes");
        // (away from a bridge as before: their ground runs over into each other's)
        let far = beside(true, 0.0, &[[3.4, -13.0]])[0];
        assert!(far == beside(false, 0.0, &[[3.4, -13.0]])[0] && far < 1.7, "{far}");
        // (and a road crossing it at 45 degrees has its say)
        assert!(beside(true, 1.0, &[[2.4, -7.0]])[0] < 1.7);
    }

    /// (#1753) A street (0 m) onto its bridge at x = 0 and a trench 8 m under it that ends at its tunnel 4 m from the
    /// street's middle: past its end the trench has no carriageway; one that goes on there does.
    #[test]
    fn a_trench_ends_where_its_tunnel_starts() {
        let run = |from: f64, pts: &[[f64; 2]]| two([([60.0, 0.0], [0.0, 0.0], 0.0, true, 1), ([-3.0, from], [-3.0, 60.0], -8.0, false, 2)],
                                                    [RANK_BUILT + 10, -1], 0.0, pts);
        let lanes = [[2.0, 0.0], [1.0, 1.0], [0.5, 0.0], [2.0, -3.0]];
        let z = run(4.0, &lanes);
        assert!(z.iter().all(|v| v.abs() < 0.02), "{z:?}");
        assert!(run(-60.0, &lanes[..1])[0] < -0.1, "{:?}", run(-60.0, &lanes));
        assert!(run(4.0, &[[-3.0, 12.0]])[0] < -7.5, "the trench keeps its floor");
    }

    /// The ground at PTS by pieces (a, b, height, road, link), roads of 8 m (7 m to the painted edge) of one rank.
    fn pieces(l: &[([f64; 2], [f64; 2], f64, i64, u8)], pts: &[[f64; 2]]) -> Vec<f64> {
        let n = l.len();
        let a = Array2::from_shape_fn((n, 2), |(i, k)| l[i].0[k]);
        let b = Array2::from_shape_fn((n, 2), |(i, k)| l[i].1[k]);
        let col = |v: f64| Array1::from_elem(n, v);
        let (z, h, rh, flat) = (Array1::from_shape_fn(n, |i| l[i].2), col(8.0), col(7.0), col(0.0));
        let (rid, rk) = (Array1::from_shape_fn(n, |i| l[i].3), Array1::from_elem(n, RANK_BUILT + 10));
        let (zero, link) = (Array1::from_elem(n, 0u8), Array1::from_shape_fn(n, |i| l[i].4));
        let (cut, abut_d) = (Array2::from_elem((n, 6), f64::NAN), Array2::from_elem((n, 2), f64::NAN));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: zero.view(), link: link.view(), abut_d: abut_d.view() };
        let (px, py) = (Array1::from_iter(pts.iter().map(|v| v[0])), Array1::from_iter(pts.iter().map(|v| v[1])));
        let base = Array1::zeros(pts.len());
        bucketed(px.view(), py.view(), base.view(), &s, &prm(), None).to_vec()
    }

    /// (#1292) A trench whose last piece is 0.1 m long ends for the lanes above like one that ends in a long piece.
    #[test]
    fn a_short_last_piece_ends_a_trench_too() {
        let street = ([60.0, 0.0], [-60.0, 0.0], 0.0, 1, 0u8);
        let pts = [[-3.0, 0.0], [-2.0, 1.0], [0.0, -1.0]];
        let z = pieces(&[street, ([-3.0, 4.0], [-3.0, 4.1], -5.0, 2, 2), ([-3.0, 4.1], [-3.0, 60.0], -5.0, 2, 1)], &pts);
        assert!(z.iter().all(|v| v.abs() < 0.02), "{z:?}");
    }

    /// (#1371) Two carriageways side by side at two heights: the lower one's pieces further along are no end of it, the
    /// ground between them is not lifted there.
    #[test]
    fn a_road_in_pieces_has_no_ends_between_them() {
        let upper = ([-60.0, 9.0], [60.0, 9.0], 2.4, 1, 0u8);
        let lower: Vec<_> = (0..30).map(|i| {
            let x = -60.0 + 4.0 * i as f64;
            ([x, 0.0], [x + 4.0, 0.0], 0.0, 2, if i == 0 { 2u8 } else if i == 29 { 1 } else { 3 })
        }).collect();
        let pts = [[0.5, 2.5], [1.0, 3.5], [2.0, 4.0], [1.5, 4.4], [2.0, 4.8], [3.0, 5.2], [1.0, 6.0]];
        let all: Vec<_> = lower.into_iter().chain([upper]).collect();
        let (z, whole) = (pieces(&all, &pts), pieces(&[([-60.0, 0.0], [60.0, 0.0], 0.0, 2, 0), upper], &pts));
        assert!(z.iter().zip(&whole).all(|(a, b)| *a < b + 0.05), "{z:?} {whole:?}");
        assert!(z[4] < 1.0, "1.3 where each piece counted as an end: {z:?}");
        let turned: Vec<_> = all[..30].iter().rev().copied().chain([upper]).collect();
        assert_eq!(z, pieces(&turned, &pts), "the order of the pieces");
    }

    /// (#1457) One road that passes under its own approach, 5 m lower: its lanes there stay down.
    #[test]
    fn a_loop_under_its_own_approach_keeps_its_height() {
        let nan = f64::NAN;
        let (a, b) = (arr2(&[[-60.0, 0.0], [0.0, -60.0]]), arr2(&[[0.0, 0.0], [0.0, 60.0]]));
        let z = arr1(&[5.0, 0.0]);
        let (h, rh, flat) = (arr1(&[8.0, 8.0]), arr1(&[7.0, 7.0]), arr1(&[0.0, 0.0]));
        let (rid, rk) = (arr1(&[1i64, 1]), arr1(&[RANK_BUILT + 10; 2]));
        let (abut, zero) = (arr1(&[1u8, 0]), arr1(&[0u8, 0]));
        let (cut, abut_d) = (arr2(&[[nan; 6], [nan; 6]]), arr2(&[[nan, 0.0], [nan, nan]]));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: abut.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: zero.view(), link: zero.view(), abut_d: abut_d.view() };
        let (px, py, base) = (arr1(&[-2.0, -4.0]), arr1(&[1.0, 0.5]), arr1(&[0.0, 0.0]));
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        assert!(got.iter().all(|v| *v == 0.0), "{got:?}");
    }

    /// (#1681, Bran) A slip road (rank 112, 1 m) along +y, two pieces of a trunk road 9 m to its right: up to y = 0 at
    /// 0 m, from there at 2 m. The ground along the slip road's middle goes from the one to the other with no step, and
    /// at a piece's painted edge it is that piece's.
    #[test]
    fn a_slip_road_turns_from_one_higher_road_to_the_other() {
        let nan = f64::NAN;
        let a = arr2(&[[0.0, -60.0], [9.0, -60.0], [9.0, 0.5]]);
        let b = arr2(&[[0.0, 60.0], [9.0, -0.5], [9.0, 60.0]]);
        let z = arr1(&[1.0, 0.0, 2.0]);
        let (h, rh, flat) = (arr1(&[4.5, 5.0, 5.0]), arr1(&[3.5, 4.0, 4.0]), arr1(&[0.0; 3]));
        let (rid, rk) = (arr1(&[1i64, 2, 3]), arr1(&[RANK_BUILT + 12, RANK_BUILT + 16, RANK_BUILT + 16]));
        let zero = arr1(&[0u8; 3]);
        let (cut, abut_d) = (arr2(&[[nan; 6]; 3]), arr2(&[[nan; 2]; 3]));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: zero.view(), link: zero.view(), abut_d: abut_d.view() };
        let at = |x: f64, ys: &[f64]| {
            let (px, py) = (arr1(&vec![x; ys.len()]), arr1(ys));
            let base = arr1(&vec![1.0; ys.len()]);
            let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
            let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
            assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
            got
        };
        let ys: Vec<f64> = (-80..=80).map(|i| 0.25 * i as f64).collect();
        for x in [0.0, 1.5, 3.0] {
            let z = at(x, &ys);
            assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() < 0.2), "{x}: {z:?}");
            assert!(z[0] < 0.9 && z[160] > 1.1, "{x}: beside one piece alone it leans to it: {} {}", z[0], z[160]);
        }
        let edge = at(4.99, &[-20.0, 20.0]);
        assert!(edge[0].abs() < 0.02 && (edge[1] - 2.0).abs() < 0.02, "{edge:?}");
        // (a second higher road on another level on the other side: 9 m off the side road's height 4 % of its ease is left)
        let aside = |z2: Option<f64>, open: bool| {
            let a = arr2(&[[0.0, -60.0], [9.0, -60.0], [-9.0, -60.0]]);
            let b = arr2(&[[0.0, 60.0], [9.0, 60.0], [-9.0, 60.0]]);
            let z = arr1(&[1.0, 0.0, z2.unwrap_or(0.0)]);
            let n = if z2.is_some() { 3 } else { 2 };
            let c = |v: &numpy::ndarray::Array1<f64>| v.slice(numpy::ndarray::s![..n]).to_owned();
            let (a, b, z, h, rh, flat) = (a.slice(numpy::ndarray::s![..n, ..]).to_owned(), b.slice(numpy::ndarray::s![..n, ..]).to_owned(),
                                          c(&z), c(&h), c(&rh), c(&flat));
            let (zero, cut, abut_d) = (numpy::ndarray::Array1::from_elem(n, 0u8), numpy::ndarray::Array2::from_elem((n, 6), nan), numpy::ndarray::Array2::from_elem((n, 2), nan));
            let (rid, rk) = (rid.slice(numpy::ndarray::s![..n]).to_owned(), rk.slice(numpy::ndarray::s![..n]).to_owned());
            let st = numpy::ndarray::Array1::from_shape_fn(n, |i| if open && i == 2 { OPEN_TUNNEL } else { 0 });
            let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(),
                           rh: rh.view(), rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(),
                           ba: flat.view(), bb: flat.view(), steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
            let (px, py, base) = (arr1(&[0.0, 1.0, 2.0]), arr1(&[0.0; 3]), arr1(&[1.0; 3]));
            bucketed(px.view(), py.view(), base.view(), &s, &prm(), None)
        };
        let alone = aside(None, false);
        // (an ease ends at wall_cut + rank_height_fade, 10 m of height difference: past it nothing is left of the second's)
        for (z2, most) in [(-9.5, 1e-9), (11.5, 1e-9), (-8.0, 0.1), (10.0, 0.1)] {
            let got = aside(Some(z2), false);
            assert!(got.iter().zip(&alone).all(|(a, b)| (a - b).abs() < most), "{z2}: {got:?} {alone:?}");
        }
        // (a tunnel's open section as the second one: nothing of its height, nearer the other)
        let (road, cut) = (aside(Some(2.0), false), aside(Some(2.0), true));
        assert!(road[1] > alone[1] + 0.05 && (cut[1] - alone[1]).abs() < 1e-9 && (cut[2] - alone[2]).abs() < 1e-9,
                "{road:?} {cut:?} {alone:?}");
    }

    /// A motorway's open cut (0 m, rank 118) along +y to a tunnel's mouth at (0, 0), the tunnel's floor 4 m on from it
    /// (no rank; flagged TUNNEL_MOUTH or not) and a street (rank 114) up m over the motorway along it, 16 m to its
    /// left: the ground off m right of the street's middle line, y m past the mouth.
    fn beside_a_mouth(flag: bool, up: f64, off: f64, y: f64) -> f64 {
        let nan = f64::NAN;
        let (a, b) = (arr2(&[[0.0, -200.0], [0.0, 0.0], [-16.0, -200.0]]), arr2(&[[0.0, 0.0], [0.0, 4.0], [-16.0, 200.0]]));
        let z = arr1(&[0.0, 0.0, up]);
        let (h, rh) = (arr1(&[7.6, 7.6, 10.6]), arr1(&[6.6, 7.6, 7.6]));
        let (rid, rk) = (arr1(&[0i64, 1, 2]), arr1(&[RANK_HOLD_MAX + 4, -1, RANK_HOLD_MAX]));
        let (zero, flat) = (arr1(&[0u8, 0, 0]), arr1(&[0.0, 0.0, 0.0]));
        let st = arr1(&[0u8, if flag { TUNNEL_MOUTH } else { 0 }, 0]);
        let (cut, abut_d) = (arr2(&[[nan; 6], [nan; 6], [nan; 6]]), arr2(&[[nan, nan], [nan, nan], [nan, nan]]));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
        let (px, py, base) = (arr1(&[-16.0 + off]), arr1(&[y]), arr1(&[up]));
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
        assert!(got[0].to_bits() == bins[0].to_bits(), "{flag} {up} {off} {y}");
        got[0]
    }

    #[test]
    fn a_street_at_a_tunnels_mouth_takes_no_side_ease_onto_the_road_below() {
        // (the street over the Harbor Tunnel's lid, 7 m over I-895: its two outer lanes up to 1.9 m down for 38 m)
        let mut sag = 0.0f64;
        for i in 0..7 {
            let y = -4.0 + 2.0 * i as f64;
            for off in [0.0, 3.0, 6.0, 7.5] {
                let z = beside_a_mouth(true, 7.0, off, y);
                assert!(z > 6.95, "{off} {y}: {z}");
                sag = sag.max(7.0 - beside_a_mouth(false, 7.0, off, y));
            }
        }
        assert!(sag > 1.3, "without the mouth the open road's rank eases the street down: {sag}");
        // (past the mouth's reach along the open cut as before, and in between never lower than before)
        for off in [3.0, 6.0, 7.5] {
            assert!(beside_a_mouth(true, 7.0, off, -30.0).to_bits() == beside_a_mouth(false, 7.0, off, -30.0).to_bits());
            for i in 0..12 {
                let y = -28.0 + 2.0 * i as f64;
                assert!(beside_a_mouth(true, 7.0, off, y) >= beside_a_mouth(false, 7.0, off, y), "{off} {y}");
            }
        }
        assert!(beside_a_mouth(true, 7.0, 6.0, -30.0) < 6.0);
        // (a road at the motorway's level beside it, under sep_from up, eases onto it as before; a level up, sep_full,
        // it keeps its height)
        for up in [0.0, 0.8, 1.4, 2.0] {
            for off in [3.0, 6.0, 7.5] {
                assert!(beside_a_mouth(true, up, off, 0.0).to_bits() == beside_a_mouth(false, up, off, 0.0).to_bits(), "{up} {off}");
            }
        }
        assert!(beside_a_mouth(true, 4.0, 6.0, 0.0) > 3.95 && beside_a_mouth(false, 4.0, 6.0, 0.0) < 3.0);
    }

    /// A street (0 m, rank 112) along -y to its tunnel's mouth at (0, 0), the tunnel's floor on from it, and a motorway up
    /// m over it that crosses over the tunnel, its ground ending at its shoulder's edge (a wall there, no top): the
    /// ground at the points. flag: the floor flagged TUNNEL_MOUTH.
    fn under_a_shoulder(flag: bool, up: f64, pts: &[[f64; 2]]) -> Vec<f64> {
        under_a_crossing(flag, up, 90.0, pts)
    }

    /// The same with the motorway at deg degrees to the street, its edge as far past the mouth on the street's line.
    fn under_a_crossing(flag: bool, up: f64, deg: f64, pts: &[[f64; 2]]) -> Vec<f64> {
        let nan = f64::NAN;
        let (dx, dy) = crate::dm::Dm::dsin_cos(deg.to_radians());
        let y = 6.7 / dx - 1.2;
        let (a, b) = (arr2(&[[0.0, -60.0], [0.0, 0.0], [-60.0 * dx, y - 60.0 * dy]]),
                      arr2(&[[0.0, 0.0], [0.0, 4.0], [60.0 * dx, y + 60.0 * dy]]));
        let z = arr1(&[0.0, 0.0, up]);
        let (h, rh) = (arr1(&[9.0, 7.0, 7.7]), arr1(&[4.0, 7.0, 6.7]));
        let (rid, rk) = (arr1(&[0i64, 1, 2]), arr1(&[RANK_HOLD_MAX - 2, -1, RANK_HOLD_MAX + 4]));
        let (zero, flat) = (arr1(&[0u8, 0, 0]), arr1(&[0.0, 0.0, 0.0]));
        let st = arr1(&[0u8, if flag { TUNNEL_MOUTH } else { 0 }, 0]);
        let cut = arr2(&[[nan; 6], [nan; 6], [7.7, nan, nan, 7.7, nan, nan]]);
        let abut_d = arr2(&[[nan, nan], [nan, nan], [nan, nan]]);
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
        let px = Array1::from_iter(pts.iter().map(|p| p[0]));
        let py = Array1::from_iter(pts.iter().map(|p| p[1]));
        let base = Array1::zeros(pts.len());
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
        assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
        got.to_vec()
    }

    /// (#450) The shoulder of a motorway over a tunnel, 6.7 to 7.7 m from its line, raises no bank across the lanes before
    /// the mouth.
    #[test]
    fn a_road_over_a_tunnel_raises_no_bank_before_the_mouth() {
        // (up to the motorway's own painted edge, y = -1.2)
        let lanes: Vec<[f64; 2]> = (0..30).flat_map(|i| (0..5).map(move |j| [f64::from(j) * 1.9 - 3.8, f64::from(i) * -0.25 - 1.25])).collect();
        let top = |z: Vec<f64>| z.into_iter().fold(0.0f64, f64::max);
        let was = top(under_a_shoulder(false, 7.0, &lanes));
        assert!(was > 1.0, "without the mouth the shoulder pulls the lanes up: {was}");
        let now = top(under_a_shoulder(true, 7.0, &lanes));
        assert!(now < 0.05, "{now}");
        // (one at the road's own level, up to sep_from over it, has its say as before; and one too low over it for a tube
        // under it: no road over the tunnel, a street the trench comes up through, Madrid)
        for up in [0.5, 2.0, 2.9, TUBE_UNDER_M - TUBE_FADE_M] {
            assert!(under_a_shoulder(true, up, &lanes) == under_a_shoulder(false, up, &lanes), "{up}");
        }
        // (from TUBE_UNDER_M it is a road over the tunnel whole, and between the two in part: no jump)
        for up in [TUBE_UNDER_M, 5.1, 5.6] {
            let (was, now) = (top(under_a_shoulder(false, up, &lanes)), top(under_a_shoulder(true, up, &lanes)));
            assert!(was > 0.5 && now < 0.05, "{up}: {was} {now}");
        }
        let mut last = top(under_a_shoulder(true, 3.6, &lanes));
        for i in 1..=20 {
            let now = top(under_a_shoulder(true, 3.6 + 0.05 * f64::from(i), &lanes));
            assert!((now - last).abs() < 0.15, "a step at {i}: {last} {now}");
            last = now;
        }
    }

    /// (#450) The same where the motorway crosses at a slant, as at Malaga (48 degrees, 7 m up): none before its painted edge.
    #[test]
    fn a_road_over_a_tunnel_at_a_slant_raises_no_bank_either() {
        let (dx, dy) = crate::dm::Dm::dsin_cos(48f64.to_radians());
        let off = |p: &[f64; 2]| (p[0] * dy - (p[1] - (6.7 / dx - 1.2)) * dx).abs();
        let lanes: Vec<[f64; 2]> = (0..16).flat_map(|i| (0..5).map(move |j| [f64::from(j) * 1.9 - 3.8, f64::from(i) * -0.25 - 1.25]))
            .filter(|p| off(p) > 6.75).collect();
        let top = |z: Vec<f64>| z.into_iter().fold(0.0f64, f64::max);
        let was = top(under_a_crossing(false, 7.0, 48.0, &lanes));
        assert!(was > 1.0, "without the mouth the shoulder pulls the lanes up: {was}");
        let now = top(under_a_crossing(true, 7.0, 48.0, &lanes));
        assert!(now < 0.05, "{now}");
    }

    /// The same road before its mouth, and a street up m over it that runs along beside the trench, not over the tunnel: its
    /// edge comes down to the trench as it does without the mouth (Madrid: 0.5 m more of a wall at the street's edge).
    #[test]
    fn a_street_beside_the_trench_keeps_its_slope_down_to_it() {
        let nan = f64::NAN;
        let ground = |flag: bool, up: f64| {
            let (a, b) = (arr2(&[[0.0, -60.0], [0.0, 0.0], [-14.0, -60.0]]), arr2(&[[0.0, 0.0], [0.0, 4.0], [-14.0, 60.0]]));
            let z = arr1(&[0.0, 0.0, up]);
            let (h, rh) = (arr1(&[9.0, 7.0, 7.7]), arr1(&[4.0, 7.0, 6.7]));
            let (rid, rk) = (arr1(&[0i64, 1, 2]), arr1(&[RANK_HOLD_MAX - 2, -1, RANK_HOLD_MAX + 4]));
            let (zero, flat) = (arr1(&[0u8, 0, 0]), arr1(&[0.0, 0.0, 0.0]));
            let st = arr1(&[0u8, if flag { TUNNEL_MOUTH } else { 0 }, 0]);
            let (cut, abut_d) = (arr2(&[[nan; 6], [nan; 6], [nan; 6]]), arr2(&[[nan, nan], [nan, nan], [nan, nan]]));
            let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                           rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                           steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
            let pts: Vec<[f64; 2]> = (0..30).flat_map(|i| (0..12).map(move |j| [f64::from(j) - 11.0, f64::from(i) * -0.5])).collect();
            let px = Array1::from_iter(pts.iter().map(|p| p[0]));
            let py = Array1::from_iter(pts.iter().map(|p| p[1]));
            let base = Array1::zeros(pts.len());
            bucketed(px.view(), py.view(), base.view(), &s, &prm(), None).to_vec()
        };
        assert!(ground(false, 5.0).iter().any(|z| *z > 0.5 && *z < 4.5), "nothing of the slope is looked at");
        for up in [3.0, 5.0, 7.0] {
            assert!(ground(true, up) == ground(false, up), "{up}");
        }
    }

    /// Heights along x = -12..12 at y of a tunnel's road up the y axis (its floor at 0, half 4, shoulder to 7): its open section
    /// to y = 0, the mouth's plan 4 m on; and a street up m over it along deg degrees to it, its line through (x0, y0), half 4.
    fn slip_road(up: f64, deg: f64, at: [f64; 2], y: f64) -> Vec<f64> {
        let nan = f64::NAN;
        let (dx, dy) = crate::dm::Dm::dsin_cos(deg.to_radians());
        let (a, b) = (arr2(&[[0.0, -60.0], [0.0, 0.0], [at[0] - 60.0 * dx, at[1] - 60.0 * dy]]),
                      arr2(&[[0.0, 0.0], [0.0, 4.0], [at[0] + 60.0 * dx, at[1] + 60.0 * dy]]));
        let z = arr1(&[0.0, 0.0, up]);
        let (h, rh) = (arr1(&[7.0, 7.0, 7.0]), arr1(&[4.0, 4.0, 4.0]));
        let (rid, rk) = (arr1(&[0i64, 1, 2]), arr1(&[RANK_HOLD_MAX + 4, -1, RANK_HOLD_MAX - 2]));
        let (zero, flat) = (arr1(&[0u8, 0, 0]), arr1(&[0.0, 0.0, 0.0]));
        let st = arr1(&[TUNNEL_RAMP, TUNNEL_MOUTH, 0]);
        let (cut, abut_d) = (arr2(&[[nan; 6], [nan; 6], [nan; 6]]), arr2(&[[nan, nan], [nan, nan], [nan, nan]]));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
        let px = Array1::from_iter((-24..=24).map(|i| f64::from(i) * 0.5));
        let py = Array1::from_elem(px.len(), y);
        let base = Array1::from_elem(px.len(), up);
        let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
        let bins = binned(px.view(), py.view(), base.view(), &s, &prm(), None, 8.0);
        assert!(got.iter().zip(&bins).all(|(u, v)| u.to_bits() == v.to_bits()));
        got.to_vec()
    }

    /// (#201) The floor behind a tunnel's mouth takes nothing off the lanes of a street that crosses over the tube there.
    #[test]
    fn a_street_over_the_mouths_floor_keeps_its_carriageway() {
        for up in [TUBE_UNDER_M, 7.0, 12.0] {
            for y in [5.0, 5.5, 6.5, 7.5, 9.0] {
                let z = slip_road(up, 90.0, [0.0, 8.5], y);
                assert!(z.iter().all(|z| (z - up).abs() < 0.05), "{up} {y}: {z:?}");
            }
        }
    }

    /// A street that rises over the mouth's floor: the ground changes evenly all the way from a road beside it to one over the
    /// tunnel, at any angle; one of the two whole was a step of 1.4 m at 3.6 m.
    #[test]
    fn a_street_rising_over_the_mouths_floor_makes_no_step() {
        for deg in [0.0, 40.0, 60.0, 90.0] {
            for y in [-3.0, 1.0, 3.5, 6.0] {
                let mut last = slip_road(3.0, deg, [7.0, 2.0], y);
                for i in 1..=125 {
                    let up = 3.0 + 0.02 * f64::from(i);
                    let z = slip_road(up, deg, [7.0, 2.0], y);
                    for (k, (a, b)) in last.iter().zip(&z).enumerate() {
                        assert!((a - b).abs() < 0.25, "{deg} {y} {up} #{k}: {a} {b}");
                    }
                    last = z;
                }
            }
        }
    }

    /// (#1083) A street in short pieces along a tunnel's ramp is level in its lanes: no waves where one piece ends and the next begins.
    #[test]
    fn a_street_of_short_pieces_along_a_cutting_makes_no_waves() {
        let nan = f64::NAN;
        let k = 21;
        let (mut a, mut b) = (Array2::zeros((k, 2)), Array2::zeros((k, 2)));
        for i in 0..k {
            let y = 4.0 * i as f64 - 40.0;
            let at = |j: f64| if i == 0 { [0.0, -60.0 + 120.0 * j] } else { [-13.5, y - 4.0 + 4.0 * j] };
            a.row_mut(i).assign(&arr1(&at(0.0)));
            b.row_mut(i).assign(&arr1(&at(1.0)));
        }
        let of = |m: f64, s: f64| Array1::from_iter((0..k).map(|i| if i == 0 { m } else { s }));
        let (z, h, rh) = (of(0.0, 5.1), of(6.0, 7.3), of(5.0, 4.3));
        let rid = Array1::from_iter((0..k).map(|i| i64::from(i > 0)));
        let rk = Array1::from_iter((0..k).map(|i| if i == 0 { RANK_HOLD_MAX + 4 } else { RANK_HOLD_MAX }));
        let (zero, flat) = (Array1::<u8>::zeros(k), Array1::<f64>::zeros(k));
        let st = Array1::from_iter((0..k).map(|i| if i == 0 { TUNNEL_RAMP } else { 0 }));
        let (cut, abut_d) = (Array2::from_elem((k, 6), nan), Array2::from_elem((k, 2), nan));
        let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                       rid: rid.view(), rk: rk.view(), abut: zero.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                       steep: st.view(), link: zero.view(), abut_d: abut_d.view() };
        for off in [-3.4, 0.0, 3.4] {
            let px = Array1::from_elem(33, -13.5 + off);
            let py = Array1::from_iter((-16..=16).map(|i| f64::from(i) * 0.5));
            let base = Array1::from_elem(33, 5.1);
            let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
            assert!(got.iter().all(|z| (z - 5.1).abs() < 0.02), "{off}: {got:?}");
        }
    }

    /// Where the ramp begins, at its joint with the road before it, the street's edge goes over from the one rule to the other
    /// without a step, and keeps its level beside the rest of the ramp.
    #[test]
    fn a_street_s_edge_has_no_step_where_the_ramp_begins() {
        // (the ramp and the road before it have one id where they go straight on, grading.PlanPack)
        for (second, up) in [(1i64, 3.0), (1, 3.6), (1, 4.6), (1, 7.0), (2, 3.6), (2, 7.0)] {
            for x in [5.5, 8.5, 10.0, 12.0] {
                let n = 401;
                let (px, py) = (Array1::from_elem(n, x), Array1::from_iter((0..n).map(|i| -20.0 + 0.1 * i as f64)));
                let nan = f64::NAN;
                let (a, b) = (arr2(&[[0.0, -90.0], [0.0, 0.0], [16.0, -90.0]]), arr2(&[[0.0, 0.0], [0.0, 90.0], [16.0, 90.0]]));
                let (z, h, rh, flat) = (arr1(&[0.0, 0.0, up]), arr1(&[8.0; 3]), arr1(&[7.0, 7.0, 7.0]), arr1(&[0.0; 3]));
                let (rid, rk) = (arr1(&[1i64, second, 3]), arr1(&[RANK_HOLD_MAX + 4, RANK_HOLD_MAX + 4, RANK_HOLD_MAX - 2]));
                let (abut, link, flags) = (arr1(&[0u8; 3]), arr1(&[2u8, 1, 3]), arr1(&[0, TUNNEL_RAMP, 0]));
                let (cut, abut_d) = (Array2::from_elem((3, 6), nan), Array2::from_elem((3, 2), nan));
                let s = Segs { a: a.view(), b: b.view(), za: z.view(), zb: z.view(), width_delta: None, h: h.view(), rh: rh.view(),
                               rid: rid.view(), rk: rk.view(), abut: abut.view(), cut: cut.view(), ba: flat.view(), bb: flat.view(),
                               steep: flags.view(), link: link.view(), abut_d: abut_d.view() };
                let base = Array1::from_elem(n, up);
                let got = bucketed(px.view(), py.view(), base.view(), &s, &prm(), None);
                let most = got.windows(2).map(|w| (w[1] - w[0]).abs()).fold(0.0, f64::max);
                assert!(most < 0.12, "{up} {x}: {most}");
                assert!(up < 4.6 || x < 9.0 || (got[n - 1] - up).abs() < 0.01, "{up} {x}: {}", got[n - 1]);
            }
        }
    }

    /// A street along a tunnel's ramp keeps its edge only where the land is higher than the ramp, not on a bank of its own, and
    /// beside no other road: its edge slopes down there as it did.
    #[test]
    fn a_street_on_a_bank_or_beside_another_road_is_as_it_was() {
        let run = |flag: u8, base: f64| two_flagged([([0.0, -60.0], [0.0, 60.0], 0.0, false, 0), ([16.0, -60.0], [16.0, 60.0], 7.0, false, 0)],
                                                    [RANK_HOLD_MAX + 4, RANK_HOLD_MAX - 2], [flag, 0], base, &[[10.0, 0.0]])[0];
        assert!(run(TUNNEL_RAMP, 7.0) > 6.9, "{}", run(TUNNEL_RAMP, 7.0));
        for (flag, base) in [(TUNNEL_RAMP, 0.0), (0, 7.0), (0, 0.0), (TUNNEL_RAMP | OPEN_TUNNEL, 7.0)] {
            assert!(run(flag, base) < 6.0, "{flag} {base}: {}", run(flag, base));
        }
    }

    /// (#201) A street along the top of a tunnel's open section, its edge 1 m over the section's: each keeps what lies deeper
    /// in it, with the wall between them.
    #[test]
    fn a_street_beside_the_open_section_keeps_its_lanes() {
        let z = slip_road(7.0, 0.0, [7.0, 0.0], -20.0);
        let at = |x: f64| z[((x + 12.0) * 2.0) as usize];
        for x in [-3.0, 0.0, 2.5] {
            assert!(at(x).abs() < 0.3, "the open section's floor at {x}: {}", at(x));
        }
        for x in [4.0, 4.5, 5.0, 7.0, 10.5] {
            assert!((at(x) - 7.0).abs() < 0.3, "the street at {x}: {}", at(x));
        }
    }
}

//! The rules behind levelrules.rs (its notes tell what they are and how they were checked), without Python: the native
//! server compiles this same file (world-server's terrain/roads/decks.rs).
use std::collections::HashMap;
use std::sync::Mutex;

use crate::dm::Dm;
use super::meet::{deck_gaps_round, ends_near_core, fill_gaps, np_interp, seg_hits_core, tunnel_reach_core};
use super::ranges::{cmp_r, level_spans, np_sum, BRIDGE, R, TUNNEL};

const GROUND: i8 = 3;
const KY: f64 = 111320.0;
/// m: a road met within this of an end of a bridge's stretch is the road joined to it there (the junction at the
/// bridge's end node: the same map point), not a road under the bridge (make_reach). The crossing's place along the
/// bridge and the stretch's end are both sums of hypot()s, the same number only to the last bit, and which side of
/// the end it fell on depended on the C library's hypot (glibc 2.35's and 2.44's differ in the last bit): at
/// Vienna's S1 / Rautenweg a ramp's bridge (203 m, a road joined at its end) took that road for a crossing on
/// Ubuntu 22.04 and reached 1.6 m further back and 18.8 m past its end, not on the PC: other decks there, the
/// release workflow's test_drivability failing on GitHub's runner while the PC's gate passed (2026-11-12). On
/// every system some did by the same chance (Porte Maillot: two bridges of six with a road joined at their end,
/// one of them its own road going on at 3.6 degrees: a 30 m longer deck); a road joined at the start never did
/// (its place is exactly 0). A micrometre: a million times the rounding of a km-long line's metres, far under the
/// map's ~1 cm coordinate step.
const END_EPS_M: f64 = 1e-6;
/// m: points of two roads' lines this near are the same map point, where the roads are joined (Prm.end_node). The map
/// writes a junction into both lines; read from two tiles its copies lay up to 0.13 mm apart (Vienna).
const NODE_EPS_M: f64 = 0.01;
/// m: two roads' points this near each other are one node of the map (Layer::tunnel_goes_on)
const JOINT_M: f64 = 0.05;
/// m: a tunnel this long, from a joint in the lanes of a road along it, with a ramp beside it (Layer::ramp_joint) ...
const RAMP_PIECE_M: [f64; 2] = [40.0, 150.0];
/// ... whose carriageway reaches this many m over its own ...
const RAMP_OVER_M: f64 = 3.0;
/// ... but is nowhere on top of it: its line this share of the tunnel's half width off, or more ...
const RAMP_OFF: f64 = 0.5;
/// ... in line with it (within 20 degrees) ...
const RAMP_COS: f64 = 0.94;
/// ... for this many metres ...
const RAMP_MIN_M: f64 = 40.0;
/// ... and this share of its length
const RAMP_SHARE: f64 = 0.5;
/// m from a tunnel's end within which a bridge that ends over its lanes goes on past them (Layer::past_tunnels): farther in
/// the hill carries it. (Up to 60 m in, a flyover at Porte Maillot went on over a tunnel 24 to 32 m inside and came out 4 m
/// above the measured deck, and the roundabout behind it with it)
const PORTAL_NEAR_M: f64 = 20.0;
/// m a bridge goes on so at most: past two tunnels side by side, and its corners clear of the second (at Porte Maillot 34 m: at
/// Prm.skew_max, 30 m, one corner hung over the lanes)
const PAST_MAX_M: f64 = 40.0;
/// Sine of the least angle (30 degrees) at which the road leaves a tunnel passed for the bridge to go on until its corners are
/// clear of it; half of it while a corner is over that tunnel's lanes
const AWAY_SIN: f64 = 0.5;
/// m: a bridge narrower than this, one car wide (a service road's), ends where the map ends it (Layer::past_tunnels). (One at
/// Porte Maillot gained nothing by going on, and took the street behind it up 1.7 m, a ledge at the next bridge's end)
const ONE_CAR_M: f64 = 4.5;
/// m past the two roads' half widths within which a tunnel that leaves the bridge's road is joined to it at the bridge's end
const JOINED_M: f64 = 2.0;
/// How many joined pieces of tunnel to_portal follows to a portal
const TUNNEL_PIECES: usize = 6;
/// How many short tunnel pieces in a row tunnel_goes_on follows, to see whether one stays a tunnel
const SHORT_DEEP: usize = 3;

pub type P = [f64; 2];

/// Python's max(a, b): a unless b > a.
fn pmax(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

/// Python's min(a, b): a unless b < a.
fn pmin(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

/// numpy's minimum / maximum (NaN wins).
fn nmin(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() { f64::NAN } else if b < a { b } else { a }
}

fn nmax(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() { f64::NAN } else if b > a { b } else { a }
}

/// np.mean of a polyline's latitudes.
fn mean_lat(r: &[P]) -> f64 {
    let v: Vec<f64> = r.iter().map(|p| p[1]).collect();
    np_sum(&v) / r.len() as f64
}

/// m per degree of longitude along lon / lat polyline r as sub_polyline measures it (at its mean latitude): its level
/// ranges' fractions. At its first point instead, a 15 km motorway's crossing came 8.7 m along from where its deck was
/// cut (the A4 at Glaireuse, #1020).
fn ring_kx(r: &[P]) -> f64 {
    111320.0 * mean_lat(r).to_radians().dcos()
}

/// np.r_[0, np.cumsum(np.dhypot(*np.diff(m, axis=0).T))].
fn arcs(m: &[P]) -> Vec<f64> {
    let mut s = vec![0.0f64; m.len().max(1)];
    for k in 1..m.len() {
        s[k] = s[k - 1] + (m[k][0] - m[k - 1][0]).dhypot(m[k][1] - m[k - 1][1]);
    }
    s
}

/// float(np.dhypot(*np.diff(m, axis=0).T).sum()).
fn length_np(m: &[P]) -> f64 {
    let seg: Vec<f64> = (1..m.len()).map(|k| (m[k][0] - m[k - 1][0]).dhypot(m[k][1] - m[k - 1][1])).collect();
    np_sum(&seg)
}

/// float(np.dhypot(*(np.diff(ring, axis=0) * [kx, ky]).T).sum()).
fn length_scaled(r: &[P], kx: f64, ky: f64) -> f64 {
    let seg: Vec<f64> = (1..r.len())
        .map(|k| ((r[k][0] - r[k - 1][0]) * kx).dhypot((r[k][1] - r[k - 1][1]) * ky)).collect();
    np_sum(&seg)
}

/// (ring - ring[0]) * [kx, ky] of points (or of ring itself with o = ring[0]).
fn to_m(r: &[P], o: P, kx: f64, ky: f64) -> Vec<P> {
    r.iter().map(|p| [(p[0] - o[0]) * kx, (p[1] - o[1]) * ky]).collect()
}

fn interp2(x: f64, s: &[f64], xs: &[f64], ys: &[f64]) -> P {
    [np_interp(x, s, xs), np_interp(x, s, ys)]
}

fn cols(r: &[P]) -> (Vec<f64>, Vec<f64>) {
    (r.iter().map(|p| p[0]).collect(), r.iter().map(|p| p[1]).collect())
}

/// roads.sub_polyline: the part of lon / lat polyline r (>= 2 points) between fractions a < b of its length.
pub fn sub_polyline(r: &[P], a: f64, b: f64) -> Vec<P> {
    let c = mean_lat(r).to_radians().dcos();
    let mut s = vec![0.0f64; r.len()];
    for v in 1..r.len() {
        s[v] = s[v - 1] + ((r[v][0] - r[v - 1][0]) * c).dhypot(r[v][1] - r[v - 1][1]);
    }
    let tot = s[r.len() - 1];
    if tot <= 0.0 {
        return vec![r[0]];
    }
    let (sa, sb) = (a * tot, b * tot);
    let (xs, ys) = cols(r);
    let mut out = vec![interp2(sa, &s, &xs, &ys)];
    for v in 0..r.len() {
        if s[v] > sa && s[v] < sb {
            out.push(r[v]);
        }
    }
    out.push(interp2(sb, &s, &xs, &ys));
    out
}

/// roads.ground_ranges: the on-ground (start, end) fractions of a feature with ranges rngs.
pub fn ground_pieces(rngs: &[R], min_part: f64) -> Vec<(f64, f64)> {
    let (mut pieces, mut at) = (Vec::new(), 0.0f64);
    for &(a, b, _) in rngs {
        if a - at > min_part {
            pieces.push((at, a));
        }
        at = pmax(at, b);
    }
    if 1.0 - at > min_part {
        pieces.push((at, 1.0));
    }
    pieces
}

/// The pieces (a, b) of each ring of 2 points or more, in order: the ring itself for (0, 1), else sub_polyline.
fn cut_rings(rings: &[&[P]], pieces: &[(f64, f64)], keep_short: bool) -> Vec<Vec<P>> {
    let mut out = Vec::new();
    for r in rings {
        for &(a, b) in pieces {
            let p = if a == 0.0 && b == 1.0 { r.to_vec() } else { sub_polyline(r, a, b) };
            if keep_short || p.len() >= 2 {
                out.push(p);
            }
        }
    }
    out
}

/// roads._seg_dist(p, gm[:-1], gm[1:]).min(): numpy's numbers (NaN wins).
fn seg_dist_min(p: &[P], g: &[P]) -> f64 {
    let mut best = f64::INFINITY;
    let mut first = true;
    for q in p {
        for w in g.windows(2) {
            let (a, b) = (w[0], w[1]);
            let ab = [b[0] - a[0], b[1] - a[1]];
            let l2 = nmax(ab[0] * ab[0] + ab[1] * ab[1], 1e-12);
            let t = ((q[0] - a[0]) * ab[0] + (q[1] - a[1]) * ab[1]) / l2;
            let t = if t.is_nan() { t } else { pmin(pmax(t, 0.0), 1.0) };
            let d = (q[0] - (a[0] + t * ab[0])).dhypot(q[1] - (a[1] + t * ab[1]));
            best = if first { d } else { nmin(best, d) };
            first = false;
        }
    }
    best
}

/// How far p is from line g, and the way g goes where it is nearest.
fn nearest_way(p: P, g: &[P]) -> (f64, P) {
    let (mut best, mut way) = (f64::INFINITY, [0.0, 0.0]);
    for w in g.windows(2) {
        let ab = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let l2 = pmax(ab[0] * ab[0] + ab[1] * ab[1], 1e-12);
        let t = pmin(pmax(((p[0] - w[0][0]) * ab[0] + (p[1] - w[0][1]) * ab[1]) / l2, 0.0), 1.0);
        let d = (p[0] - (w[0][0] + t * ab[0])).dhypot(p[1] - (w[0][1] + t * ab[1]));
        if d < best {
            (best, way) = (d, [ab[0] / l2.sqrt(), ab[1] / l2.sqrt()]);
        }
    }
    (best, way)
}

/// roads._ring_fraction: the fraction of lon / lat polyline r's length (sub_polyline's metric) at its point nearest p.
fn ring_fraction(r: &[P], p: P) -> f64 {
    let c = mean_lat(r).to_radians().dcos();
    let q: Vec<P> = r.iter().map(|v| [v[0] * c, v[1] * 1.0]).collect();
    let pp = [p[0] * c, p[1] * 1.0];
    let n = q.len().saturating_sub(1);
    let (mut l2, mut t, mut d) = (vec![0.0f64; n], vec![0.0f64; n], vec![0.0f64; n]);
    for k in 0..n {
        let (a, b) = (q[k], q[k + 1]);
        let ab = [b[0] - a[0], b[1] - a[1]];
        l2[k] = nmax(ab[0] * ab[0] + ab[1] * ab[1], 1e-30);
        let tk = ((pp[0] - a[0]) * ab[0] + (pp[1] - a[1]) * ab[1]) / l2[k];
        t[k] = if tk.is_nan() { tk } else { pmin(pmax(tk, 0.0), 1.0) };
        d[k] = (a[0] + t[k] * ab[0] - pp[0]).dhypot(a[1] + t[k] * ab[1] - pp[1]);
    }
    // (np.argmin: the first minimum, the first NaN if any)
    let mut k = 0usize;
    for j in 0..n {
        if d[j].is_nan() {
            k = j;
            break;
        }
        if d[j] < d[k] {
            k = j;
        }
    }
    let seg: Vec<f64> = l2.iter().map(|v| v.sqrt()).collect();
    let mut s = vec![0.0f64; n + 1];
    for j in 0..n {
        s[j + 1] = s[j] + seg[j];
    }
    (s[k] + t[k] * seg[k]) / pmax(s[n], 1e-30)
}

/// Sorted ranges joined where one starts within 1e-9 of the last's end (kind: join(last kind, its kind)).
fn join_sorted(mut all: Vec<R>, join: impl Fn(i8, i8) -> i8) -> Vec<R> {
    all.sort_by(cmp_r);
    let mut out: Vec<R> = Vec::with_capacity(all.len());
    for (a, b, k) in all {
        if let Some(last) = out.last_mut() {
            if a <= last.1 + 1e-9 {
                *last = (last.0, pmax(last.1, b), join(last.2, k));
                continue;
            }
        }
        out.push((a, b, k));
    }
    out
}

/// The rules' constants (roads._level_prm).
pub struct Prm {
    skew_on: bool,
    skew_margin: f64,
    skew_slope: f64,
    skew_max: f64,
    skew_min_sin: f64,
    skew_join: f64,
    gap_on: bool,
    gap_deck: f64,
    gap_junction: f64,
    gap_join: f64,
    portal_deck: f64,
    min_part: f64,
    tunnel: [f64; 7],
    lidar_on: bool,
    /// m from a bridge range's end within which a road crossing at a point of both lines (NODE_EPS_M) is joined there,
    /// not under the bridge; 0: only at the very end (END_EPS_M). roads._mapped_rows sets it.
    end_node: f64,
    /// Joints beside a ramp stay portals (Layer::ramp_joint), in a cell of these bounds (lon0, lat0, lon1, lat1; NaN: not
    /// known). None (fewer parameters): no such rule, and spec is a mask, not the roads' classes.
    ramps: Option<[f64; 4]>,
}

impl Prm {
    pub fn new(p: &[f64]) -> Result<Prm, String> {
        if p.len() < 20 {
            return Err("level_rules: 20 parameters".into());
        }
        let mut tunnel = [0.0f64; 7];
        tunnel.copy_from_slice(&p[12..19]);
        Ok(Prm {
            skew_on: p[0] != 0.0, skew_margin: p[1], skew_slope: p[2], skew_max: p[3], skew_min_sin: p[4],
            skew_join: p[5],
            gap_on: p[6] != 0.0, gap_deck: p[7], gap_junction: p[8], gap_join: p[9], portal_deck: p[10],
            min_part: p[11], tunnel, lidar_on: p[19] != 0.0, end_node: p.get(20).copied().unwrap_or(0.0),
            ramps: p.get(21..25).map(|b| [b[0], b[1], b[2], b[3]]),
        })
    }
}

/// A layer's geometry: lonlat (k, 2) and its offsets (mapgeom.Features).
pub struct Geo {
    pub ll: Vec<P>,
    pub co: Vec<usize>,
    pub ro: Vec<usize>,
    pub po: Vec<usize>,
}

impl Geo {
    pub fn n(&self) -> usize {
        self.po.len().saturating_sub(1)
    }

    /// feats.parts(i)'s rings of 2 points or more, in order.
    fn rings(&self, i: usize) -> Vec<&[P]> {
        let mut out = Vec::new();
        for p in self.po[i]..self.po[i + 1] {
            for r in self.ro[p]..self.ro[p + 1] {
                let (a, b) = (self.co[r], self.co[r + 1]);
                if b >= a + 2 {
                    out.push(&self.ll[a..b]);
                }
            }
        }
        out
    }

    /// roads._feature_boxes: (lon0, lat0, lon1, lat1) per feature, NaN without coordinates.
    fn boxes(&self) -> Vec<[f64; 4]> {
        (0..self.n()).map(|i| {
            let (a, b) = (self.co[self.ro[self.po[i]]], self.co[self.ro[self.po[i + 1]]]);
            if b <= a {
                return [f64::NAN; 4];
            }
            let mut r = [self.ll[a][0], self.ll[a][1], self.ll[a][0], self.ll[a][1]];
            for p in &self.ll[a + 1..b] {
                r = [nmin(r[0], p[0]), nmin(r[1], p[1]), nmax(r[2], p[0]), nmax(r[3], p[1])];
            }
            r
        }).collect()
    }

    /// roads._first_ring_ends: the first part's first ring's two ends (NaN: fewer than 2 points), and whether it has
    /// a part with a ring shorter than that (_near_bridge_ends' exact test).
    fn first_ends(&self) -> (Vec<[f64; 4]>, Vec<bool>) {
        let n = self.n();
        let (mut ends, mut short) = (vec![[f64::NAN; 4]; n], vec![false; n]);
        for i in 0..n {
            if self.po[i + 1] <= self.po[i] {
                continue;
            }
            let r = self.ro[self.po[i]];
            let (a, b) = (self.co[r], self.co[r + 1]);
            if b >= a + 2 {
                ends[i] = [self.ll[a][0], self.ll[a][1], self.ll[b - 1][0], self.ll[b - 1][1]];
            } else {
                short[i] = true;
            }
        }
        (ends, short)
    }
}

/// The bridge features (raw ranges with a bridge, a ring of 2 points or more) and their first such ring's ends.
fn bridge_ends(geo: &Geo, raw: &[Vec<R>]) -> (Vec<usize>, Vec<[P; 2]>) {
    let (mut idx, mut ends) = (Vec::new(), Vec::new());
    for (b, rr) in raw.iter().enumerate() {
        if !rr.iter().any(|r| r.2 == BRIDGE) {
            continue;
        }
        if let Some(r) = geo.rings(b).first() {
            idx.push(b);
            ends.push([r[0], r[r.len() - 1]]);
        }
    }
    (idx, ends)
}

/// roads._near_bridge_ends: per feature, may an end of its first ring lie within 0.75 m of a bridge feature's end (a
/// box test in lon / lat, 2 m: ends_near; a first ring shorter than 2 points: yes)? None: no pre-check (past 89 deg).
fn near_ends(geo: &Geo, raw: &[Vec<R>]) -> Option<Vec<bool>> {
    let (_, bends) = bridge_ends(geo, raw);
    let (ends, short) = geo.first_ends();
    let lats: Vec<f64> = ends.iter().flat_map(|e| [e[1].abs(), e[3].abs()]).collect();
    // (np.nanmax(np.abs(lat)) where any is finite, else 0)
    let lat = if lats.iter().any(|v| v.is_finite()) {
        lats.iter().filter(|v| !v.is_nan()).fold(f64::NEG_INFINITY, |m, &v| if v > m { v } else { m })
    } else {
        0.0
    };
    if !lat.is_finite() || lat > 89.0 {
        return None;
    }
    let ty = 2.0 / 111320.0;
    let tx = ty / pmax(pmin(lat + 0.1, 89.0).to_radians().dcos(), 1e-3);
    let pts: Vec<P> = ends.iter().flat_map(|e| [[e[0], e[1]], [e[2], e[3]]]).collect();
    let tgt: Vec<P> = bends.iter().flat_map(|e| [e[0], e[1]]).collect();
    let m = ends_near_core(&pts, &tgt, tx, ty);
    Some((0..geo.n()).map(|i| m[2 * i] || m[2 * i + 1] || short[i]).collect())
}

#[derive(Clone)]
struct Reach {
    ranges: Vec<R>,
    over: [f64; 2],
}

/// The roads' widths per feature: spec / spec_w: road_specs (1 and its width where a feature has one); sk / sw:
/// _structure_width (0 not made, 1 None, 2 sw).
pub struct Widths<'a> {
    pub spec: &'a [u8],
    pub spec_w: &'a [f64],
    pub sk: &'a [u8],
    pub sw: &'a [f64],
}

/// One call's view of a layer: its geometry, every feature's raw ranges, the road specs' and structure widths.
struct Layer<'a> {
    geo: &'a Geo,
    raw: &'a [Vec<R>],
    near: Option<&'a [bool]>,
    road: &'a Widths<'a>,
    prm: &'a Prm,
    boxes: &'a [[f64; 4]],
    ends: &'a [[f64; 4]],
    bidx: &'a [usize],
    bends: &'a [[P; 2]],
    reach: &'a mut HashMap<usize, Reach>,
}

/// The bridges of reach and the tunnels of rngs (both sorted) as one sorted list, the bridges cut back to the tunnels.
fn beside_tunnels(reach: &[R], rngs: &[R]) -> Vec<R> {
    let mut out: Vec<R> = rngs.iter().filter(|r| r.2 != BRIDGE).copied().collect();
    let tunnels = out.len();
    for &(mut a, mut b, k) in reach.iter().filter(|r| r.2 == BRIDGE) {
        for t in &out[..tunnels] {
            if t.0 <= a && t.1 > a {
                a = t.1;
            } else if t.0 > a && t.0 < b {
                b = t.0;
            }
        }
        if b > a {
            out.push((a, b, k));
        }
    }
    out.sort_by(|x, y| x.0.total_cmp(&y.0));
    out
}

/// roads._portals_elsewhere: a road's ranges after the tunnel rule in its own cell (got; base: as they were before it)
/// with the portals that lie in another cell where the rule put them there (theirs, theirs_base: that cell's copy's, as
/// fractions of this one's length; within: per theirs_base range, do its two ends lie in that cell). A cell's rule knows
/// the roads and tracks over a portal only where they are in the cell: I-895's, at home 3 km from the Harbor Tunnel's north
/// mouths, did not see Keith Avenue there. tol: two ends this near (a fraction) are one. A portal either cell carries
/// out goes with the one that carries it further; one that lies in the other cell is moved into the tunnel as there.
/// Kinds as LevelLayer.rules. Pure.
pub fn tunnel_ends_elsewhere(base: Vec<R>, got: Vec<R>, theirs_base: Vec<R>, theirs: Vec<R>, within: Vec<(bool, bool)>,
                             tol: f64) -> Result<Vec<R>, String> {
    if within.len() != theirs_base.len() {
        return Err("tunnel_ends_elsewhere: array sizes differ".into());
    }
    let over = |of: &R, rs: &[R]| {
        rs.iter().filter(|r| r.2 == TUNNEL && r.0 < of.1 && r.1 > of.0).copied()
            .max_by(|x, y| (x.1.min(of.1) - x.0.max(of.0)).total_cmp(&(y.1.min(of.1) - y.0.max(of.0))))
    };
    let mut out: Vec<R> = got.iter().filter(|r| r.2 != TUNNEL).copied().collect();
    let mut tun: Vec<R> = Vec::new();
    for b in base.iter().filter(|r| r.2 == TUNNEL) {
        // (its piece here; none: left out here for the lanes beside it)
        let Some(mut now) = over(b, &got) else {
            // (but one up to the road's own end that lies in the other cell whole: the tunnel it goes on in there, and so
            // whether that end is a portal at all, is that cell's to know)
            let whole = theirs_base.iter().zip(&within).find(|(t, w)| {
                t.2 == TUNNEL && w.0 && w.1 && (t.0 - b.0).abs() <= tol && (t.1 - b.1).abs() <= tol
                    && (b.0 <= 1e-9 || b.1 >= 1.0 - 1e-9)
            });
            if let Some(r) = whole.and_then(|(t, _)| over(t, &theirs)) {
                let lo = tun.last().map_or(r.0, |p: &R| r.0.max(p.1));
                if r.1 > lo {
                    tun.push((lo.max(0.0), r.1.min(1.0), TUNNEL));
                }
            }
            continue;
        };
        for (t, inside) in theirs_base.iter().zip(&within).filter(|(t, _)| t.2 == TUNNEL) {
            let Some(moved) = over(t, &theirs) else { continue };
            if inside.0 && (t.0 - b.0).abs() <= tol && (moved.0 - t.0).abs() > 1e-12 {
                now.0 = if (now.0 - b.0).abs() <= tol * 1e-3 { moved.0 } else { now.0.min(moved.0) };
            }
            if inside.1 && (t.1 - b.1).abs() <= tol && (moved.1 - t.1).abs() > 1e-12 {
                now.1 = if (now.1 - b.1).abs() <= tol * 1e-3 { moved.1 } else { now.1.max(moved.1) };
            }
        }
        // (up to the tunnel before it, which goes first)
        if let Some(prev) = tun.last() {
            now.0 = now.0.max(prev.1);
        }
        if now.1 > now.0 {
            tun.push((now.0.max(0.0), now.1.min(1.0), TUNNEL));
        }
    }
    let bridges = std::mem::take(&mut out);
    Ok(beside_tunnels(&bridges, &tun))
}

impl<'a> Layer<'a> {
    /// roads._structure_width(feats, i), as the caller gave it (sk: 0 not given, 1 None, 2 sw[i]).
    fn structure(&self, i: usize) -> Result<Option<f64>, String> {
        match self.road.sk[i] {
            2 => Ok(Some(self.road.sw[i])),
            1 => Ok(None),
            _ => Err(format!("level rules: no structure width for feature {i}")),
        }
    }

    /// roads._raw_ground_parts(feats, j): j's on-ground pieces from its raw ranges.
    fn raw_ground(&self, j: usize) -> Vec<Vec<P>> {
        let pieces = ground_pieces(&self.raw[j], self.prm.min_part);
        cut_rings(&self.geo.rings(j), &pieces, true)
    }

    /// roads._bridge_reach(feats, i), remembered.
    fn bridge_reach(&mut self, i: usize) -> Result<Reach, String> {
        if let Some(r) = self.reach.get(&i) {
            return Ok(r.clone());
        }
        let got = self.make_reach(i)?;
        self.reach.insert(i, got.clone());
        Ok(got)
    }

    fn make_reach(&self, i: usize) -> Result<Reach, String> {
        let p = self.prm;
        let rngs = self.raw[i].clone();
        let base = Reach { ranges: rngs.clone(), over: [0.0, 0.0] };
        let up_w = if self.road.spec[i] != 0 { Some(self.road.spec_w[i]) } else { self.structure(i)? };
        let rings = self.geo.rings(i);
        let up_w = match up_w {
            Some(w) if !rings.is_empty() && rngs.iter().any(|r| r.2 == BRIDGE) => w,
            _ => return Ok(base),
        };
        let ring = rings[0];
        let (kx, ky) = (ring_kx(ring), KY);
        let m = to_m(ring, ring[0], kx, ky);
        let sm = arcs(&m);
        let l = sm[sm.len() - 1];
        if l <= 0.0 {
            return Ok(base);
        }
        let (mx, my) = cols(&m);
        let (mut out, mut over): (Vec<R>, [f64; 2]) = (Vec::new(), [0.0, 0.0]);
        for (n, &(a, b, k)) in rngs.iter().enumerate() {
            let (mut a, mut b) = (a, b);
            if k == BRIDGE {
                let (a0, b0) = (a, b);
                let (mut lo_m, mut hi_m) = (a0 * l, b0 * l);
                // (only the bridge's own stretch: a crossing counts under it; a 3 km segment's whole line and every
                // road near it cost a rail-yard tile seconds, 2026-10-25)
                let mut sub = vec![interp2(lo_m, &sm, &mx, &my)];
                for v in 0..m.len() {
                    if sm[v] > lo_m && sm[v] < hi_m {
                        sub.push(m[v]);
                    }
                }
                sub.push(interp2(hi_m, &sm, &mx, &my));
                let (mut lo, mut hi) = (sub[0], sub[0]);
                for q in &sub[1..] {
                    lo = [nmin(lo[0], q[0]), nmin(lo[1], q[1])];
                    hi = [nmax(hi[0], q[0]), nmax(hi[1], q[1])];
                }
                let pad = 1.0;
                let blo = [(lo[0] - pad) / kx + ring[0][0], (lo[1] - pad) / ky + ring[0][1]];
                let bhi = [(hi[0] + pad) / kx + ring[0][0], (hi[1] + pad) / ky + ring[0][1]];
                let (mut gl, mut gs, mut gj) = (Vec::new(), vec![0usize], Vec::new());
                for (j, bx) in self.boxes.iter().enumerate() {
                    if !(bx[0] <= bhi[0] && bx[2] >= blo[0] && bx[1] <= bhi[1] && bx[3] >= blo[1]) {
                        continue;
                    }
                    if j == i || self.road.spec[j] == 0 {
                        continue;
                    }
                    for g in self.raw_ground(j) {
                        gl.extend(to_m(&g, ring[0], kx, ky));
                        gs.push(gl.len());
                        gj.push(j);
                    }
                }
                let (lo0, hi0) = (lo_m, hi_m);
                if !gj.is_empty() {
                    for (g, sc, sin) in seg_hits_core(&sub, &gl, &gs) {
                        let sc = sc + lo0;
                        if !(lo0 + END_EPS_M < sc && sc < hi0 - END_EPS_M) {
                            continue;               // (at the stretch's end: joined there, END_EPS_M)
                        }
                        let j = gj[g];
                        if (sc - lo0 <= p.end_node || hi0 - sc <= p.end_node) && self.node_near(j, &m, &sm, sc, ring[0], kx, ky) {
                            continue;               // (joined just inside the end, Prm.end_node)
                        }
                        let sin = pmax(sin, p.skew_min_sin);
                        let cos = pmax(0.0, 1.0 - sin * sin).sqrt();
                        let h = (self.road.spec_w[j] / 2.0 + p.skew_margin + p.skew_slope) / sin + (up_w / 2.0) * cos / sin;
                        lo_m = pmin(lo_m, pmax(a0 * l - p.skew_max, sc - h));
                        hi_m = pmax(hi_m, pmin(b0 * l + p.skew_max, sc + h));
                    }
                }
                for (end, at) in [(0usize, a0 * l), (1, b0 * l)] {
                    let far = self.past_tunnels(i, &m, end, at, ring[0], kx, ky, up_w);
                    // (past the road's end on into the one it goes on as, though the map's range ends short of that end)
                    let past = if end == 0 { far - at } else { at + far - l };
                    if past > 0.0 && far > 0.0 && !rngs.iter().any(|r| if end == 0 { r.1 <= a0 && r.0 < a0 } else { r.0 >= b0 && r.1 > b0 }) {
                        over[end] = pmax(over[end], past);
                    }
                    lo_m = if end == 0 { pmin(lo_m, at - far) } else { lo_m };
                    hi_m = if end == 1 { pmax(hi_m, at + far) } else { hi_m };
                }
                // (never into a neighbouring range; past the feature's ends: "over")
                let prev = out.last().map(|r| r.1).unwrap_or(0.0);
                let nxt = if n + 1 < rngs.len() { rngs[n + 1].0 } else { 1.0 };
                if lo_m < 0.0 && a0 <= 1e-9 {
                    over[0] = pmax(over[0], -lo_m);
                }
                if hi_m > l && b0 >= 1.0 - 1e-9 {
                    over[1] = pmax(over[1], hi_m - l);
                }
                a = pmax(pmax(lo_m / l, prev), 0.0);
                b = pmin(pmin(hi_m / l, nxt), 1.0);
            }
            out.push((a, b, k));
        }
        Ok(Reach { ranges: out, over })
    }

    /// How many m a bridge of road i (line m, m from o; its width up_w) goes on past its end (1: the last, 0: the first) at
    /// arc at, when it ends over the lanes of a tunnel within PORTAL_NEAR_M of one of the tunnel's portals: to the far side
    /// of it, and of the next one it then ends over, PAST_MAX_M at most; else 0. There is no wall for a bridge to end on
    /// in a tunnel's lanes: where such a tunnel lies open (the lidar has no roof over it) the street behind the bridge stood
    /// on a mound in it, 8 m high. Past its own end the road goes on as the one joined to it (goes_on). Not over a tunnel that the road is joined to
    /// there (one map point: they are at one height), nor one that runs along it (under Prm.skew_min_sin).
    #[allow(clippy::too_many_arguments)]
    fn past_tunnels(&self, i: usize, m: &[P], end: usize, at: f64, o: P, kx: f64, ky: f64, up_w: f64) -> f64 {
        if up_w < ONE_CAR_M {
            return 0.0;
        }
        let p = self.prm;
        // (the road from PAST_MAX_M before the bridge's end outward, to PAST_MAX_M and the bridge's width past its own)
        let whole: Vec<P> = if end == 1 { m.to_vec() } else { m.iter().rev().copied().collect() };
        let s = arcs(&whole);
        let l = s[s.len() - 1];
        let from = pmin(pmax(if end == 1 { at } else { l - at }, 0.0), l);     // (a range may end past its road's own end)
        let back = pmin(from, PAST_MAX_M);
        let (xs, ys) = cols(&whole);
        let mut line = vec![interp2(from - back, &s, &xs, &ys)];
        line.extend((0..whole.len()).filter(|&v| s[v] > from - back + 1e-6).map(|v| whole[v]));
        let n = whole.len();
        let long = PAST_MAX_M + up_w;
        // (its last two points: of its own or of the road it goes on as)
        let (mut a, mut b) = (whole[n - 2], whole[n - 1]);
        if s[n - 1] - from < long {
            for q in self.goes_on(i, a, b, o, kx, ky) {
                (a, b) = (b, q);
                line.push(q);
            }
        }
        let dl = pmax((b[0] - a[0]).dhypot(b[1] - a[1]), 1e-9);
        line.push([b[0] + (b[0] - a[0]) / dl * long, b[1] + (b[1] - a[1]) / dl * long]);
        let start = interp2(from, &s, &xs, &ys);
        let pad = [(long + 1.0) / kx, (long + 1.0) / ky];
        let c = [start[0] / kx + o[0], start[1] / ky + o[1]];
        let mut tubes: Vec<(f64, Vec<P>)> = Vec::new();        // (half width, its line within PORTAL_NEAR_M of its portals)
        for (j, bx) in self.boxes.iter().enumerate() {
            if j == i || !(bx[0] <= c[0] + pad[0] && bx[2] >= c[0] - pad[0] && bx[1] <= c[1] + pad[1] && bx[3] >= c[1] - pad[1])
                || !self.raw[j].iter().any(|r| r.2 == TUNNEL) {
                continue;
            }
            // (a tunnel from end to end has no width as a road on the ground)
            let half = match (self.road.spec[j], self.road.sk[j]) {
                (0, 2) => self.road.sw[j] / 2.0,
                (0, _) => continue,
                _ => self.road.spec_w[j] / 2.0,
            };
            // (too far off for the bridge to come over it at all: most of a dense city's)
            let rings_m: Vec<Vec<P>> = self.geo.rings(j).iter().map(|r| to_m(r, o, kx, ky)).collect();
            if !rings_m.iter().any(|r| r.len() > 1 && seg_dist_min(&[start], r) < PAST_MAX_M + half) {
                continue;
            }
            // (joined: within the two roads' widths of the bridge's end. The underpass's own road may meet this one farther on)
            let by = half + up_w / 2.0 + JOINED_M;
            let joined = (0..n).filter(|&v| (s[v] - from).abs() <= by).any(|v| rings_m.iter()
                .any(|r| r.iter().any(|q| (q[0] - whole[v][0]).dhypot(q[1] - whole[v][1]) <= JOINT_M)));
            if joined {
                continue;
            }
            for r in self.raw[j].iter().filter(|r| r.2 == TUNNEL) {
                let parts = cut_rings(&self.geo.rings(j), &[(r.0, r.1)], false);
                let last = parts.len().saturating_sub(1);
                for (n, g) in parts.iter().enumerate() {
                    let g = to_m(g, o, kx, ky);
                    let sg = arcs(&g);
                    let lg = sg[sg.len() - 1];
                    let (gx, gy) = cols(&g);
                    let part = |u: f64, v: f64| {
                        let mut q = vec![interp2(u, &sg, &gx, &gy)];
                        q.extend((0..g.len()).filter(|&k| sg[k] > u && sg[k] < v).map(|k| g[k]));
                        q.push(interp2(v, &sg, &gx, &gy));
                        q
                    };
                    let near = |e: bool, own: bool| {
                        PORTAL_NEAR_M - if own { self.to_portal(j, e, PORTAL_NEAR_M, kx, ky, TUNNEL_PIECES) } else { 0.0 }
                    };
                    let (u, v) = (near(false, n == 0 && r.0 <= 1e-9), near(true, n == last && r.1 >= 1.0 - 1e-9));
                    if u + v >= lg && (u > 0.0 || v > 0.0) {
                        tubes.push((half, part(0.0, lg)));
                        continue;
                    }
                    if u > 0.0 {
                        tubes.push((half, part(0.0, pmin(u, lg))));
                    }
                    if v > 0.0 {
                        tubes.push((half, part(pmax(lg - v, 0.0), lg)));
                    }
                }
            }
        }
        let sl = arcs(&line);
        let (lx, ly) = cols(&line);
        let (mut far, mut passed) = (0.0f64, Vec::new());
        loop {
            // (all those that the bridge's end, as it is now, stands over: the farthest of their sides, whatever their order)
            let q = interp2(back + far, &sl, &lx, &ly);
            let (on, rest): (Vec<_>, Vec<_>) = tubes.into_iter().partition(|(half, tube)| seg_dist_min(&[q], tube) < *half);
            if on.is_empty() {
                return far;
            }
            let was = far;
            for (half, tube) in &on {
                let wide = (half + up_w / 2.0) / p.skew_min_sin;
                for (_, sc, sin) in seg_hits_core(&line, tube, &[0, tube.len()]) {
                    let sc = sc - back;
                    if sin >= p.skew_min_sin && -wide <= sc && sc <= was + 2.0 * half / p.skew_min_sin {
                        let cos = pmax(0.0, 1.0 - sin * sin).sqrt();
                        far = pmax(far, sc + (half + p.skew_margin + p.skew_slope) / sin + (up_w / 2.0) * cos / sin);
                    }
                }
            }
            // (that is for a straight road: where it turns past the tunnel, on until both corners of its end stand clear of
            // the cuttings passed too. One had a corner 7 m over the lanes, a hole between deck and road. Only as far as
            // that takes it away from them: along a road beside the underpass the bridge went on 20 m for nothing)
            let clear = p.skew_margin + p.skew_slope / 2.0;
            passed.extend(on);
            while far > was && far < PAST_MAX_M {
                let (q, r) = (interp2(back + far, &sl, &lx, &ly), interp2(back + far - 1.0, &sl, &lx, &ly));
                let d = [q[0] - r[0], q[1] - r[1]];
                let u = up_w / 2.0 / pmax(d[0].dhypot(d[1]), 1e-9);
                let corners = [[q[0] - d[1] * u, q[1] + d[0] * u], [q[0] + d[1] * u, q[1] - d[0] * u]];
                let next = interp2(back + far + 0.5, &sl, &lx, &ly);
                // (a corner still over the lanes themselves: on at half that angle too)
                if !passed.iter().any(|(half, tube)| {
                    let near = seg_dist_min(&corners, tube);
                    near < half + clear && seg_dist_min(&[next], tube) - seg_dist_min(&[q], tube)
                        >= 0.5 * if near < *half { AWAY_SIN / 2.0 } else { AWAY_SIN }
                }) {
                    break;
                }
                far += 0.5;
            }
            far = pmin(PAST_MAX_M, far);
            tubes = rest;
        }
    }

    /// The points after b, its end, of the road that road i (its last stretch a to b, m from o) goes on as there: the drawn
    /// road with an end at b that turns least, by less than a right angle; none where there is no such road.
    fn goes_on(&self, i: usize, a: P, b: P, o: P, kx: f64, ky: f64) -> Vec<P> {
        let d = [b[0] - a[0], b[1] - a[1]];
        let c = [b[0] / kx + o[0], b[1] / ky + o[1]];
        let (mut best, mut out) = (0.0f64, Vec::new());
        for (j, bx) in self.boxes.iter().enumerate() {
            if j == i || self.road.spec[j] == 0 || !(bx[0] <= c[0] + JOINT_M / kx && bx[2] >= c[0] - JOINT_M / kx
                && bx[1] <= c[1] + JOINT_M / ky && bx[3] >= c[1] - JOINT_M / ky) {
                continue;
            }
            for g in self.geo.rings(j).iter().filter(|g| g.len() > 1) {
                let mut g = to_m(g, o, kx, ky);
                for _ in 0..2 {
                    let u = [g[1][0] - g[0][0], g[1][1] - g[0][1]];
                    let cos = (d[0] * u[0] + d[1] * u[1]) / pmax(d[0].dhypot(d[1]) * u[0].dhypot(u[1]), 1e-9);
                    if (g[0][0] - b[0]).dhypot(g[0][1] - b[1]) <= JOINT_M && cos > best {
                        (best, out) = (cos, g[1..].to_vec());
                    }
                    g.reverse();
                }
            }
        }
        out
    }

    /// m from tunnel j's end (its last point, else its first) to the next portal, on through the tunnels that the map joins
    /// to it there, `pieces` at most; `most` where there is none as near, or the tunnel goes on out of this cell.
    fn to_portal(&self, j: usize, last: bool, most: f64, kx: f64, ky: f64, pieces: usize) -> f64 {
        let rings = self.geo.rings(j);
        let Some(&e) = (if last { rings.last().and_then(|r| r.last()) } else { rings.first().and_then(|r| r.first()) }) else {
            return most;
        };
        // (no other line of the map at it: cut off at the cell's border)
        let met = (0..self.boxes.len()).any(|k| {
            let bx = self.boxes[k];
            k != j && bx[0] <= e[0] + JOINT_M / kx && bx[2] >= e[0] - JOINT_M / kx && bx[1] <= e[1] + JOINT_M / ky
                && bx[3] >= e[1] - JOINT_M / ky && self.geo.rings(k).iter()
                    .any(|r| r.iter().any(|q| ((q[0] - e[0]) * kx).dhypot((q[1] - e[1]) * ky) <= JOINT_M))
        });
        if !met {
            return most;
        }
        if !self.tunnel_goes_on(j, e, kx, ky, 0) {
            return 0.0;
        }
        let mut best = most;
        for (k, by_last) in self.ending_at(e, kx, ky) {
            if k == j || pieces == 0 {
                continue;
            }
            let long: f64 = self.geo.rings(k).iter().map(|r| {
                let a = arcs(&to_m(r, e, kx, ky));
                a[a.len() - 1]
            }).sum();
            // (its tunnel's other end: on its line a portal, at the line's end as here)
            let r = self.raw[k].iter().filter(|r| r.2 == TUNNEL).find(|r| if by_last { r.1 >= 1.0 - 1e-9 } else { r.0 <= 1e-9 });
            let Some(r) = r else { continue };
            let len = long * (r.1 - r.0);
            if len < best {
                let through = if by_last { r.0 <= 1e-9 } else { r.1 >= 1.0 - 1e-9 };
                best = pmin(best, len + if through { self.to_portal(k, !by_last, best - len, kx, ky, pieces - 1) } else { 0.0 });
            }
        }
        best
    }

    /// Whether feature j's line has a map point (NODE_EPS_M) of the line m (m from o; arcs sm) within Prm.end_node of
    /// the place at along it.
    fn node_near(&self, j: usize, m: &[P], sm: &[f64], at: f64, o: P, kx: f64, ky: f64) -> bool {
        let nodes: Vec<P> = (0..m.len()).filter(|&v| (sm[v] - at).abs() <= self.prm.end_node).map(|v| m[v]).collect();
        !nodes.is_empty() && self.geo.rings(j).iter().any(|r| to_m(r, o, kx, ky).iter().any(|q| nodes.iter().any(|n| {
            let (dx, dy) = (q[0] - n[0], q[1] - n[1]);
            dx * dx + dy * dy <= NODE_EPS_M * NODE_EPS_M
        })))
    }

    /// Feature j's own ends (lon, lat) where the map has a tunnel up to them.
    fn tunnel_ends(&self, j: usize) -> Vec<P> {
        let rings = self.geo.rings(j);
        let mut out = Vec::new();
        for &(a, b, k) in &self.raw[j] {
            if k == TUNNEL && a <= 1e-9 {
                out.extend(rings.first().and_then(|r| r.first()).copied());
            }
            if k == TUNNEL && b >= 1.0 - 1e-9 {
                out.extend(rings.last().and_then(|r| r.last()).copied());
            }
        }
        out
    }

    /// Whether the road of point p, feature i's end, goes on in a tunnel there and nowhere on the ground: another
    /// feature's tunnel ends at p, and no drawn road is on the ground at it (one that ends or has a node there). Such an
    /// end is no portal: the map only parts the tunnel there (a fork, a change of its tags). A tunnel that these same
    /// rules drop (tunnel_reach) is ground there; deep: how many such short pieces in a row are looked at.
    fn tunnel_goes_on(&self, i: usize, p: P, kx: f64, ky: f64, deep: usize) -> bool {
        let mut any = false;
        for (j, bx) in self.boxes.iter().enumerate() {
            let hit = bx[0] <= p[0] + JOINT_M / kx && bx[2] >= p[0] - JOINT_M / kx && bx[1] <= p[1] + JOINT_M / ky
                && bx[3] >= p[1] - JOINT_M / ky;
            if !hit || j == i {
                continue;
            }
            if self.tunnel_ends(j).iter().any(|e| ((e[0] - p[0]) * kx).dhypot((e[1] - p[1]) * ky) <= JOINT_M) {
                if deep > 0 && !self.tunnel_stays(j, p, kx, ky, deep - 1) {
                    if self.road.spec[j] > 0 {
                        return false;
                    }
                    continue;
                }
                any = true;
                continue;
            }
            if self.road.spec[j] > 0 && self.geo.rings(j).iter()
                .any(|r| r.iter().any(|q| ((q[0] - p[0]) * kx).dhypot((q[1] - p[1]) * ky) <= JOINT_M)) {
                return false;
            }
        }
        any
    }

    /// Whether the joint of two tunnels at p (tunnel_goes_on) stays a portal, moved out of the lanes over it as any other
    /// (Prm.ramps). In a dense city centre the map draws a tunnel's last piece and the ramp beside it into each other, and their
    /// joint into the road that ramp leaves: held inside the hill there, the piece kept its roof to its end, and the ground
    /// over that stood 4 m high across the ramp. So where the joint lies in the lanes of a road ALONG the tunnel and a ramp
    /// of its class runs beside it: not under a street across it, nor by a road on top of it or of another class (a town's
    /// street over its side). Nor where a tunnel ending there is one from end to end that goes on in the next at its other
    /// end (joint_past): that joint, held inside the hill, left it between the two, and its ground in the road along it.
    fn ramp_joint(&self, p: P, kx: f64, ky: f64) -> bool {
        if self.prm.ramps.is_none() {
            return false;
        }
        let here = self.ending_at(p, kx, ky);
        here.iter().any(|&(i, last)| self.ramp_beside(i, last, kx, ky)) && !here.iter().any(|&(i, last)| self.joint_past(i, last, kx, ky))
    }

    /// (feature, whether by its last point) of the tunnels that the map ends at p.
    fn ending_at(&self, p: P, kx: f64, ky: f64) -> Vec<(usize, bool)> {
        let mut out = Vec::new();
        for (j, bx) in self.boxes.iter().enumerate() {
            if !(bx[0] <= p[0] + JOINT_M / kx && bx[2] >= p[0] - JOINT_M / kx && bx[1] <= p[1] + JOINT_M / ky
                && bx[3] >= p[1] - JOINT_M / ky) {
                continue;
            }
            let rings = self.geo.rings(j);
            let at = |e: Option<&P>| e.is_some_and(|e| ((e[0] - p[0]) * kx).dhypot((e[1] - p[1]) * ky) <= JOINT_M);
            let has = |end: fn(&R) -> bool| self.raw[j].iter().any(|r| r.2 == TUNNEL && end(r));
            if has(|r| r.0 <= 1e-9) && at(rings.first().and_then(|r| r.first())) {
                out.push((j, false));
            }
            if has(|r| r.1 >= 1.0 - 1e-9) && at(rings.last().and_then(|r| r.last())) {
                out.push((j, true));
            }
        }
        out
    }

    /// Whether road i, with a tunnel up to its last point (else its first), is in one from end to end and has a joint at its
    /// other end too, or may have: that end out of this cell, whose neighbour alone knows the tunnel there (ramp_joint).
    fn joint_past(&self, i: usize, last: bool, kx: f64, ky: f64) -> bool {
        let has = |end: fn(&R) -> bool| self.raw[i].iter().any(|r| r.2 == TUNNEL && end(r));
        let rings = self.geo.rings(i);
        let end = if last { rings.first().and_then(|r| r.first()) } else { rings.last().and_then(|r| r.last()) };
        let (Some(&e), true, true) = (end, has(|r| r.0 <= 1e-9), has(|r| r.1 >= 1.0 - 1e-9)) else {
            return false;
        };
        let c = self.prm.ramps.unwrap_or([f64::NAN; 4]);
        let out = c[0].is_finite() && !(c[0] < e[0] && e[0] < c[2] && c[1] < e[1] && e[1] < c[3]);
        out || self.ending_at(e, kx, ky).iter().any(|&(j, _)| j != i)
    }

    /// Whether road i's tunnel up to its last point (else its first), a piece RAMP_PIECE_M long that ends before the road's
    /// other end, has that end in the lanes of a road along it, and a ramp beside it (ramp_joint).
    fn ramp_beside(&self, i: usize, last: bool, kx: f64, ky: f64) -> bool {
        let rings = self.geo.rings(i);
        let Some(&ring) = rings.first() else { return false };
        if self.road.spec[i] == 0 {
            return false;
        }
        let m = to_m(ring, ring[0], kx, ky);
        let sm = arcs(&m);
        let l = sm[sm.len() - 1];
        let (mx, my) = cols(&m);
        let half = self.road.spec_w[i] / 2.0;
        self.raw[i].iter().filter(|r| r.2 == TUNNEL && (r.0 <= 1e-9) != last && (r.1 >= 1.0 - 1e-9) == last).any(|r| {
            let long = (r.1 - r.0) * l;
            if !(RAMP_PIECE_M[0] <= long && long <= RAMP_PIECE_M[1]) {
                return false;
            }
            // (every metre of the piece from its end on, and the way it goes there)
            let n = (long - 0.5).ceil() as usize;
            let at = |k: f64| if last { r.1 * l - k } else { r.0 * l + k };
            let pts: Vec<(P, P)> = (0..n).map(|k| {
                let k = k as f64 + 0.5;
                let (a, b) = (interp2(at(pmax(k - 1.0, 0.0)), &sm, &mx, &my), interp2(at(pmin(k + 1.0, long)), &sm, &mx, &my));
                let d = pmax((b[0] - a[0]).dhypot(b[1] - a[1]), 1e-9);
                (interp2(at(k), &sm, &mx, &my), [(b[0] - a[0]) / d, (b[1] - a[1]) / d])
            }).collect();
            let pad = half + 40.0;
            let (mut lo, mut hi) = (pts[0].0, pts[0].0);
            for (q, _) in &pts {
                lo = [pmin(lo[0], q[0]), pmin(lo[1], q[1])];
                hi = [pmax(hi[0], q[0]), pmax(hi[1], q[1])];
            }
            let lo = [(lo[0] - pad) / kx + ring[0][0], (lo[1] - pad) / ky + ring[0][1]];
            let hi = [(hi[0] + pad) / kx + ring[0][0], (hi[1] + pad) / ky + ring[0][1]];
            let (mut joint, mut ramp) = (false, false);
            for (j, bx) in self.boxes.iter().enumerate() {
                if j == i || self.road.spec[j] != self.road.spec[i]
                    || !(bx[0] <= hi[0] && bx[2] >= lo[0] && bx[1] <= hi[1] && bx[3] >= lo[1]) {
                    continue;
                }
                let hw = self.road.spec_w[j] / 2.0;
                // (its stretches in a tunnel are no road beside this one, its bridges are)
                let tubes: Vec<R> = self.raw[j].iter().filter(|r| r.2 == TUNNEL).copied().collect();
                for g in cut_rings(&self.geo.rings(j), &ground_pieces(&tubes, 0.0), false) {
                    let g = to_m(&g, ring[0], kx, ky);
                    let (mut on, mut least) = (0usize, f64::INFINITY);
                    for (k, (q, d)) in pts.iter().enumerate() {
                        let (off, w) = nearest_way(*q, &g);
                        if (w[0] * d[0] + w[1] * d[1]).abs() <= RAMP_COS {
                            continue;
                        }
                        joint |= k == 0 && off < hw;
                        if off < half + hw - RAMP_OVER_M {
                            on += 1;
                            least = pmin(least, off);
                        }
                    }
                    ramp |= on as f64 >= pmax(RAMP_MIN_M, RAMP_SHARE * n as f64) && least >= RAMP_OFF * half;
                }
            }
            joint && ramp
        })
    }

    /// Does feature j's tunnel that the map ends at p still end there after tunnel_reach (tunnel_goes_on)?
    fn tunnel_stays(&self, j: usize, p: P, kx: f64, ky: f64, deep: usize) -> bool {
        let rings = self.geo.rings(j);
        let at = |e: Option<&P>| e.is_some_and(|e| ((e[0] - p[0]) * kx).dhypot((e[1] - p[1]) * ky) <= JOINT_M);
        let ends = (at(rings.first().and_then(|r| r.first())), at(rings.last().and_then(|r| r.last())));
        self.tunnel_reach_at(j, self.raw[j].to_vec(), deep).iter()
            .any(|&(a, b, k)| k == TUNNEL && (ends.0 && a <= 1e-9 || ends.1 && b >= 1.0 - 1e-9))
    }

    /// roads._tunnel_reach(feats, i, rngs).
    fn tunnel_reach(&self, i: usize, rngs: Vec<R>) -> Vec<R> {
        self.tunnel_reach_at(i, rngs, SHORT_DEEP)
    }

    /// tunnel_reach, with tunnel_goes_on looking `deep` pieces far.
    fn tunnel_reach_at(&self, i: usize, rngs: Vec<R>, deep: usize) -> Vec<R> {
        let rings = self.geo.rings(i);
        if self.road.spec[i] == 0 || rings.is_empty() {
            return rngs;
        }
        let ring = rings[0];
        let (kx, ky) = (ring_kx(ring), KY);
        let m = to_m(ring, ring[0], kx, ky);
        let sm = arcs(&m);
        let l = sm[sm.len() - 1];
        if l <= 0.0 {
            return rngs;
        }
        let (mx, my) = cols(&m);
        let tun: Vec<usize> = (0..rngs.len()).filter(|&n| rngs[n].2 == TUNNEL).collect();
        let t = &self.prm.tunnel;
        let pd = t[2] + t[3] + 1.0;
        let pad = [pd / kx, pd / ky];
        let mut near = vec![false; self.boxes.len()];
        let mut ports: Vec<P> = Vec::new();         // (the portals in m from ring[0]; the roads near them only)
        for &n in &tun {
            for f in [rngs[n].0, rngs[n].1] {
                let pm = interp2(f * l, &sm, &mx, &my);
                ports.push(pm);
                let q = [pm[0] / kx + ring[0][0], pm[1] / ky + ring[0][1]];
                for (j, bx) in self.boxes.iter().enumerate() {
                    near[j] |= bx[0] <= q[0] + pad[0] && bx[2] >= q[0] - pad[0] && bx[1] <= q[1] + pad[1]
                        && bx[3] >= q[1] - pad[1];
                }
            }
        }
        let (mut gl, mut gs, mut hw) = (Vec::new(), vec![0usize], Vec::new());
        for j in 0..near.len() {
            if !near[j] || j == i || self.road.spec[j] == 0 {
                continue;
            }
            // a road going into the same tunnel beside this one (both mapped tunnel up to one node, or up to the next
            // tunnel's start): the two merge there, neither stands in the other's lanes. A last piece of 8 m before the
            // Northbridge Tunnel (Perth) was dropped for the lanes beside it, and the 1.6 km tunnel behind it had its
            // portal on the lid
            if self.tunnel_ends(j).iter().any(|e| {
                let e = to_m(&[*e], ring[0], kx, ky)[0];
                ports.iter().any(|p| (p[0] - e[0]).dhypot(p[1] - e[1]) < t[4])
            }) {
                continue;
            }
            for g in self.raw_ground(j) {
                let g = to_m(&g, ring[0], kx, ky);
                // a road ending at a portal is the tunnel road's own approach going on (a junction there), neither a
                // road crossing over the portal nor one running alongside it (the I-280 underpass at Millbrae)
                if !ports.is_empty() {
                    let ends = [g[0], g[g.len() - 1]];
                    let mut dmin = f64::INFINITY;
                    let mut first = true;
                    for pp in &ports {
                        for e in &ends {
                            let d = (pp[0] - e[0]).dhypot(pp[1] - e[1]);
                            dmin = if first { d } else { nmin(dmin, d) };
                            first = false;
                        }
                    }
                    if dmin < t[4] {
                        continue;
                    }
                }
                gl.extend(g);
                gs.push(gl.len());
                hw.push(self.road.spec_w[j] / 2.0);
            }
        }
        if hw.is_empty() {
            return rngs;
        }
        let ranges: Vec<[f64; 2]> = tun.iter().map(|&n| [rngs[n].0 * l, rngs[n].1 * l]).collect();
        let on: Vec<[bool; 2]> = tun.iter().map(|&n| {
            let on = |p: P| self.tunnel_goes_on(i, p, kx, ky, deep) && !self.ramp_joint(p, kx, ky);
            [rngs[n].0 <= 1e-9 && on(ring[0]), rngs[n].1 >= 1.0 - 1e-9 && on(ring[ring.len() - 1])]
        }).collect();
        let got = tunnel_reach_core(&m, &sm, &ranges, &gl, &gs, &hw, t, self.road.spec_w[i] / 2.0, &on);
        let mut out = rngs;
        for (q, &n) in tun.iter().enumerate() {
            let prev = if n > 0 { out[n - 1].1 } else { 0.0 };
            let nxt = if n + 1 < out.len() { out[n + 1].0 } else { 1.0 };
            out[n] = (pmax(got[q][0] / l, prev), pmin(got[q][1] / l, nxt), TUNNEL);
        }
        out.retain(|r| r.1 > r.0);      // (a tunnel left shorter than nothing: ground)
        out
    }

    /// roads._skew_decks(feats, i, rngs).
    fn skew_decks(&mut self, i: usize, rngs: Vec<R>) -> Result<Vec<R>, String> {
        let mut rngs = rngs;
        if rngs.iter().any(|r| r.2 == TUNNEL) {
            rngs = self.tunnel_reach(i, rngs);
        }
        if !self.prm.skew_on {
            return Ok(rngs);
        }
        if rngs.iter().any(|r| r.2 == BRIDGE) {
            // (its bridges lengthened, up to its tunnels as tunnel_reach left them: taken with its raw tunnels, a road
            // with a bridge anywhere lost what its portals were moved, Baltimore's I-895 at the Harbor Tunnel)
            rngs = beside_tunnels(&self.bridge_reach(i)?.ranges, &rngs);
        }
        if self.bidx.is_empty() {
            return Ok(rngs);
        }
        if let Some(near) = self.near {
            if !near[i] {
                return Ok(rngs);                    // (no end of it near a bridge's end: nothing joins it)
            }
        }
        let rings = self.geo.rings(i);
        if rings.is_empty() {
            return Ok(rngs);
        }
        let ring = rings[0];
        let (kx, ky) = (ring_kx(ring), KY);
        let tol = self.prm.skew_join;
        let mut add: Vec<R> = Vec::new();
        let mut l: Option<f64> = None;
        for (end, p) in [(0usize, ring[0]), (1, ring[ring.len() - 1])] {
            if rngs.iter().any(|r| if end == 0 { r.0 <= 1e-9 } else { r.1 >= 1.0 - 1e-9 }) {
                continue;                           // off the ground at that end already
            }
            let mut best = 0.0f64;
            for r in 0..self.bidx.len() {
                for e2 in 0..2 {
                    let q = self.bends[r][e2];
                    let d = ((q[0] - p[0]) * kx).dhypot((q[1] - p[1]) * ky);
                    let b = self.bidx[r];
                    if d < tol && b != i {
                        best = pmax(best, self.bridge_reach(b)?.over[e2]);
                    }
                }
            }
            if best > 0.0 {
                let len = *l.get_or_insert_with(|| length_scaled(ring, kx, ky));
                if len <= 0.0 {
                    break;
                }
                let f = pmin(best, pmax(self.prm.skew_max, PAST_MAX_M)) / len;       // (each part of it capped already: make_reach)
                // (up to this road's own first tunnel from that end, which stays as it is)
                let tunnels = rngs.iter().filter(|r| r.2 == TUNNEL);
                let (a, b) = if end == 0 {
                    (0.0, tunnels.fold(pmin(f, 1.0), |b, t| pmin(b, t.0)))
                } else {
                    (tunnels.fold(pmax(1.0 - f, 0.0), |a, t| pmax(a, t.1)), 1.0)
                };
                if b > a {
                    add.push((a, b, BRIDGE));
                }
            }
        }
        if add.is_empty() {
            return Ok(rngs);
        }
        // (joined with the bridges already there, never with a tunnel: that made the road a tunnel from the bridge's end on)
        let (tunnels, mut bridges): (Vec<R>, Vec<R>) = rngs.into_iter().partition(|r| r.2 == TUNNEL);
        bridges.extend(add);
        let mut out = join_sorted(bridges, |_, _| BRIDGE);
        out.extend(tunnels);
        out.sort_by(cmp_r);
        Ok(out)
    }

    /// roads._portal_decks(feats, i, rngs).
    fn portal_decks(&self, i: usize, rngs: Vec<R>) -> Vec<R> {
        let rings = self.geo.rings(i);
        if rings.is_empty() || rngs.len() < 2 {
            return rngs;
        }
        let ring = rings[0];
        let (kx, ky) = (ring_kx(ring), KY);
        let l = length_scaled(ring, kx, ky);
        if l <= 0.0 {
            return rngs;
        }
        let mut out = rngs;
        for n in 0..out.len() - 1 {
            let ((a0, b0, k0), (a1, b1, k1)) = (out[n], out[n + 1]);
            let pair = (k0 == TUNNEL && k1 == BRIDGE) || (k0 == BRIDGE && k1 == TUNNEL);
            if !pair || !(0.0 < (a1 - b0) * l && (a1 - b0) * l <= self.prm.portal_deck) {
                continue;
            }
            let gap = sub_polyline(ring, b0, a1);
            let pd = self.prm.gap_junction + 1.0;
            let pad = [pd / kx, pd / ky];
            let (mut lo, mut hi) = (gap[0], gap[0]);
            for q in &gap[1..] {
                lo = [nmin(lo[0], q[0]), nmin(lo[1], q[1])];
                hi = [nmax(hi[0], q[0]), nmax(hi[1], q[1])];
            }
            let (lo, hi) = ([lo[0] - pad[0], lo[1] - pad[1]], [hi[0] + pad[0], hi[1] + pad[1]]);
            let gm = to_m(&gap, ring[0], kx, ky);
            let mut pe: Vec<P> = Vec::new();
            for (j, bx) in self.boxes.iter().enumerate() {
                let hit = bx[0] <= hi[0] && bx[2] >= lo[0] && bx[1] <= hi[1] && bx[3] >= lo[1] && self.road.spec[j] > 0;
                if !hit || j == i {
                    continue;
                }
                let e = self.ends[j];
                for q in [[e[0], e[1]], [e[2], e[3]]] {
                    if q[0].is_finite() && q[1].is_finite() {
                        pe.push([(q[0] - ring[0][0]) * kx, (q[1] - ring[0][1]) * ky]);
                    }
                }
            }
            if !pe.is_empty() && seg_dist_min(&pe, &gm) <= self.prm.gap_junction {
                continue;                           // (another road meets it: a junction on the ground)
            }
            if k0 == BRIDGE {
                out[n] = (a0, a1, BRIDGE);
            } else {
                out[n + 1] = (b0, b1, BRIDGE);
            }
        }
        out
    }

    /// roads._deck_gaps(feats, i, rngs).
    fn deck_gaps(&self, i: usize, rngs: Vec<R>) -> Result<Vec<R>, String> {
        if !self.prm.gap_on {
            return Ok(rngs);
        }
        let has = |k: i8| rngs.iter().any(|r| r.2 == k);
        if has(TUNNEL) {
            return Ok(if has(BRIDGE) { self.portal_decks(i, rngs) } else { rngs });
        }
        if !has(BRIDGE) {
            if let Some(near) = self.near {
                if !near[i] {
                    return Ok(rngs);                // (no bridge of its own, none ending at it)
                }
            }
        }
        if self.structure(i)?.is_none() {
            return Ok(rngs);                        // (railways: their own pieces)
        }
        let rings = self.geo.rings(i);
        if rings.is_empty() {
            return Ok(rngs);
        }
        let ring = rings[0];
        let (kx, ky) = (ring_kx(ring), KY);
        let m = to_m(ring, ring[0], kx, ky);
        let l = length_np(&m);
        if l <= 0.0 {
            return Ok(rngs);
        }
        let (hits, others) = deck_gaps_round(ring, self.ends, self.boxes, self.road.spec, i as i64, kx, ky,
                                             self.prm.gap_join, self.prm.gap_junction + 1.0);
        let mut end_deck = [false; 2];
        for e in 0..2 {
            let (j, k) = (hits[2 * e], hits[2 * e + 1]);
            end_deck[e] = j >= 0 && self.raw[j as usize].iter()
                .any(|r| r.2 == BRIDGE && if k == 0 { r.0 <= 1e-6 } else { r.1 >= 1.0 - 1e-6 });
        }
        let bridges: Vec<[f64; 2]> = rngs.iter().filter(|r| r.2 == BRIDGE).map(|r| [r.0 * l, r.1 * l]).collect();
        let got = fill_gaps(&m, &bridges, end_deck, &others, self.prm.gap_deck, self.prm.gap_junction);
        // (np.allclose's test, rtol 1e-5 / atol 1e-8, on these few numbers)
        let same = got.len() == bridges.len() && got.iter().zip(&bridges).all(|(g, r)| {
            g.iter().zip(r).all(|(&x, &y)| x == y || (y.is_finite() && (x - y).abs() <= 1e-8 + 1e-5 * y.abs()))
        });
        if same || got.is_empty() {
            return Ok(rngs);
        }
        let f = |v: f64| pmin(pmax(v / l, 0.0), 1.0);
        let mut out: Vec<R> = got.iter().map(|g| (f(g[0]), f(g[1]), BRIDGE)).collect();
        if got[0][0] <= 1e-6 {
            out[0].0 = 0.0;
        }
        let last = out.len() - 1;
        if got[last][1] >= l - 1e-6 {
            out[last].1 = 1.0;
        }
        Ok(out)
    }

    /// roads._lidar_gaps(feats, i, rngs): rngs with the lidar's elevated stretches (lon / lat from, to) made bridge.
    fn lidar_gaps(&self, i: usize, rngs: Vec<R>, got: &[[P; 2]]) -> Vec<R> {
        if !self.prm.lidar_on || rngs.iter().any(|r| r.2 == TUNNEL) || got.is_empty() {
            return rngs;
        }
        let rings = self.geo.rings(i);
        if rings.is_empty() {
            return rngs;
        }
        let mut all = rngs;
        for ab in got {
            let (mut fa, mut fb) = (ring_fraction(rings[0], ab[0]), ring_fraction(rings[0], ab[1]));
            if fb < fa {
                std::mem::swap(&mut fa, &mut fb);
            }
            if fb - fa > self.prm.min_part {
                all.push((if fa < 1e-4 { 0.0 } else { fa }, if fb > 1.0 - 1e-4 { 1.0 } else { fb }, BRIDGE));
            }
        }
        join_sorted(all, |_, _| BRIDGE)
    }
}

pub const STEP_SKEW: i64 = 1;
pub const STEP_LIDAR: i64 = 2;
pub const STEP_GAPS: i64 = 4;
pub const STEP_PORTAL: i64 = 8;


/// A road layer as roads.level_ranges' rules read it (LevelLayer).
pub struct Level {
    pub geo: Geo,
    raw: Vec<Vec<R>>,
    pub near: Option<Vec<bool>>,
    boxes: Vec<[f64; 4]>,
    ends: Vec<[f64; 4]>,
    bidx: Vec<usize>,
    bends: Vec<[P; 2]>,
    reach: Mutex<HashMap<usize, Reach>>,        // (roads._bridge_reach's memo: one per layer, as it was)
}

impl Level {
    /// raw: every feature's raw_level_ranges.
    pub fn new(geo: Geo, raw: Vec<Vec<R>>) -> Level {
        let near = near_ends(&geo, &raw);
        let (bidx, bends) = bridge_ends(&geo, &raw);
        let (ends, _) = geo.first_ends();
        let boxes = geo.boxes();
        Level { geo, raw, near, boxes, ends, bidx, bends, reach: Mutex::new(HashMap::new()) }
    }

    /// Features tgt's level ranges after the steps (bits, in their order) from their ranges tin; lid: each target's lidar
    /// stretches, or empty.
    pub fn rules(&self, road: &Widths, tgt: &[usize], tin: Vec<Vec<R>>, lid: &[Vec<[P; 2]>], steps: i64, prm: &Prm)
                 -> Result<Vec<Vec<R>>, String> {
        let mut reach = self.reach.lock().unwrap_or_else(|e| e.into_inner());
        let mut layer = Layer {
            geo: &self.geo, raw: &self.raw, near: self.near.as_deref(), road, prm, boxes: &self.boxes, ends: &self.ends,
            bidx: &self.bidx, bends: &self.bends, reach: &mut reach,
        };
        let mut out = Vec::with_capacity(tgt.len());
        for (t, (&i, mut r)) in tgt.iter().zip(tin).enumerate() {
            if steps & STEP_SKEW != 0 {
                r = layer.skew_decks(i, r)?;
            }
            if steps & STEP_LIDAR != 0 {
                r = layer.lidar_gaps(i, r, lid.get(t).map_or(&[], |l| l));
            }
            if steps & STEP_GAPS != 0 {
                r = layer.deck_gaps(i, r)?;
            }
            if steps & STEP_PORTAL != 0 {
                r = layer.portal_decks(i, r);
            }
            out.push(r);
        }
        Ok(out)
    }

    /// LevelLayer.lidar_lines' (feature, line, half width); levels: each feature's level rule rows; prm: [MIN_PART, m
    /// round a bridge piece's end, m along the line].
    pub fn lidar_lines(&self, rule: &[Vec<R>], have: &[u8], sk: &[u8], sw: &[f64], levels: &[Vec<(f64, f64, f64)>],
                       prm: [f64; 3]) -> Result<Vec<(usize, Vec<P>, f64)>, String> {
        let geo = &self.geo;
        let n = geo.n();
        let [min_part, touch, reach] = prm;
        let mut ends: Vec<P> = Vec::new();
        for i in 0..n {
            if have[i] == 0 {
                continue;
            }
            let br: Vec<(f64, f64)> = rule[i].iter().filter(|r| r.2 == BRIDGE).map(|r| (r.0, r.1)).collect();
            let pieces: Vec<(f64, f64)> = level_spans(&br, &levels[i], min_part).iter().map(|s| (s.0, s.1)).collect();
            for r in cut_rings(&geo.rings(i), &pieces, false) {
                ends.push(r[0]);
                ends.push(r[r.len() - 1]);
            }
        }
        let mut out = Vec::new();
        if ends.is_empty() {
            return Ok(out);
        }
        for i in 0..n {
            if have[i] == 0 || rule[i].iter().any(|r| r.2 == TUNNEL) {
                continue;
            }
            let w = match sk[i] {
                2 => sw[i],
                1 => continue,
                _ => return Err(format!("lidar_lines: no structure width for feature {i}")),
            };
            for r in cut_rings(&geo.rings(i), &ground_pieces(&rule[i], min_part), false) {
                let (kx, ky) = (111320.0 * r[0][1].to_radians().dcos(), KY);
                for at in [0usize, r.len() - 1] {
                    let p = r[at];
                    if !ends.iter().any(|e| ((e[0] - p[0]) * kx).dhypot((e[1] - p[1]) * ky) < touch) {
                        continue;
                    }
                    let mut line: Vec<P> = if at == 0 { r.clone() } else { r.iter().rev().copied().collect() };
                    let s = arcs(&to_m(&line, line[0], kx, ky));
                    if s[s.len() - 1] > reach {
                        let (xs, ys) = cols(&line);
                        let cut = interp2(reach, &s, &xs, &ys);
                        line = (0..line.len()).filter(|&v| s[v] < reach).map(|v| line[v]).collect();
                        line.push(cut);
                    }
                    out.push((i, line, pmax(2.5, w / 2.0)));
                }
            }
        }
        Ok(out)
    }
}

/// roads._level_ranges' merge for one feature: the map's ranges (tags) with the grade separations' (extra: bridge, or
/// ground: an underpass, its tunnel made ground; others left out) where no range of the map's is.
pub fn with_extras(tags: Vec<R>, extra: &[R]) -> Vec<R> {
    let mut out = tags;
    for &(a, b, _) in extra.iter().filter(|r| r.2 == GROUND) {
        let mut cut = Vec::with_capacity(out.len());
        for &(fa, fb, k) in &out {
            if k != TUNNEL || fb <= a || fa >= b {
                cut.push((fa, fb, k));
                continue;
            }
            if fa < a - 1e-5 {
                cut.push((fa, a, k));
            }
            if fb > b + 1e-5 {
                cut.push((b, fb, k));
            }
        }
        out = cut;
    }
    let mut add = Vec::new();
    for &(a0, b, _) in extra.iter().filter(|r| r.2 == BRIDGE) {
        let mut a = a0;
        for &(fa, fb, _) in &out {
            if fb <= a || fa >= b {
                continue;
            }
            if fa > a {
                add.push((a, fa, BRIDGE));
            }
            a = pmax(a, fb);
            if a >= b {
                break;
            }
        }
        if b - a > 1e-5 {
            add.push((a, b, BRIDGE));
        }
    }
    out.extend(add);
    out.sort_by(cmp_r);
    // (touching ranges of a kind joined: the map's fractions are float32s)
    let mut merged: Vec<R> = Vec::with_capacity(out.len());
    for (a, b, k) in out {
        if let Some(last) = merged.last_mut() {
            if k == last.2 && a <= last.1 + 1e-5 {
                *last = (last.0, pmax(last.1, b), k);
                continue;
            }
        }
        merged.push((a, b, k));
    }
    merged
}

#[cfg(test)]
mod elsewhere_tests {
    use super::*;

    #[test]
    fn a_portal_is_moved_as_in_the_cell_it_lies_in() {
        let base = vec![(0.02, 0.05, BRIDGE), (0.3, 0.8, TUNNEL), (0.82, 0.9, TUNNEL)];
        let theirs = vec![(0.3, 0.81, TUNNEL), (0.815, 0.92, TUNNEL)];
        let run = |got: &[R], within: &[(bool, bool)]| {
            tunnel_ends_elsewhere(base.clone(), got.to_vec(), base[1..].to_vec(), theirs.clone(), within.to_vec(), 1e-4).unwrap()
        };
        let all = [(true, true), (true, true)];
        assert_eq!(run(&base, &all), vec![base[0], theirs[0], theirs[1]]);
        // an end outside that cell stays; one carried further here too
        assert_eq!(run(&base, &[(true, false), (true, true)]), vec![base[0], base[1], theirs[1]]);
        let far = [base[0], (0.3, 0.812, TUNNEL), base[2]];
        assert_eq!(run(&far, &all)[1], far[1]);
        // carried out over each other: they meet
        let meet = [base[0], (0.3, 0.818, TUNNEL), base[2]];
        assert_eq!(run(&meet, &all)[1..], [(0.3, 0.818, TUNNEL), (0.818, 0.92, TUNNEL)]);
        // joined there: one tunnel here too
        let one = tunnel_ends_elsewhere(base.clone(), base.clone(), base[1..].to_vec(), vec![(0.3, 0.92, TUNNEL)], all.to_vec(), 1e-4);
        assert_eq!(one.unwrap(), vec![base[0], (0.3, 0.92, TUNNEL)]);
        // one left out here stays out
        assert_eq!(run(&base[..2], &all), vec![base[0], theirs[0]]);
        // (but not one up to the road's own end, all of it in that cell: the tunnel it goes on in there is not known here)
        let own = vec![(0.775, 1.0, TUNNEL)];
        let last = |theirs: &[R], within: (bool, bool)| {
            tunnel_ends_elsewhere(own.clone(), vec![], own.clone(), theirs.to_vec(), vec![within], 1e-4).unwrap()
        };
        assert_eq!(last(&own, (true, true)), own);
        assert_eq!(last(&[(0.79, 1.0, TUNNEL)], (true, true)), vec![(0.79, 1.0, TUNNEL)]);
        assert!(last(&own, (false, true)).is_empty() && last(&[], (true, true)).is_empty());
    }

    #[test]
    fn a_bridge_ends_at_the_tunnel_beside_it() {
        let got = beside_tunnels(&[(0.1, 0.35, BRIDGE), (0.5, 0.6, BRIDGE)], &[(0.3, 0.55, TUNNEL)]);
        assert_eq!(got, vec![(0.1, 0.3, BRIDGE), (0.3, 0.55, TUNNEL), (0.55, 0.6, BRIDGE)]);
    }
}

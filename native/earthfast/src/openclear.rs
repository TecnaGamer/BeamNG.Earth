//! grading: the lanes of a road in a cut, clear of the ground kept over a roofed tunnel beside it.
//!
//! The ground over a covered tunnel stays ungraded some metres past its road (grading.TUNNEL_KEEP_M). Where two bores run
//! side by side and one is still in the open beside the other's roof, that strip reached into the open one's lanes and
//! stood there as a wall (Freiburg's Schuetzenalleetunnel, 4-6 m over the road before its mouths; GitHub #1744, #534).
//! Comparisons, IEEE products and sums only: the same on every machine.
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray1, PyReadwriteArray2};
use pyo3::prelude::*;

use crate::pointgrid::{Box4, PointGrid};

/// One road's segment as graded: its ends, their heights, its carriageway's half width, and that with a tunnel road's shoulder
/// (wide: where its tube's side stands).
pub struct Seg {
    pub a: [f64; 2],
    pub b: [f64; 2],
    pub za: f64,
    pub zb: f64,
    pub half: f64,
    pub wide: f64,
}

/// The roofed tunnel at a point: its floor's height and the nearest point of its line (none near: floor -inf); top, crest:
/// the floor of the highest tunnel there and the nearest point of that one's line.
#[derive(Clone, Copy)]
pub struct Under {
    pub floor: f64,
    pub top: f64,
    pub foot: [f64; 2],
    pub crest: [f64; 2],
}

/// One piece of a roofed tunnel's line: its start, its way to the next vertex and its length, the part of it that is
/// roofed (from, to: 0..1), the roofed road's half width and the floor's height at its two ends (NaN: unknown).
pub struct Roof {
    a: [f64; 2],
    d: [f64; 2],
    len: f64,
    from: f64,
    to: f64,
    half: f64,
    za: f64,
    zb: f64,
}

/// The roofed pieces of a tunnel's line (x, y, floor), keep_in inside its ends as over_line takes them, into out.
pub fn roofs_of(out: &mut Vec<Roof>, line: &[[f64; 3]], half: f64, keep_in: f64) {
    let seg: Vec<([f64; 2], f64)> = line.windows(2).map(|w| {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        (d, (d[0] * d[0] + d[1] * d[1]).max(1e-12).sqrt())
    }).collect();
    let total = seg.iter().fold(0.0, |s, g| s + g.1);
    let mut at = 0.0;
    for (w, &(d, len)) in line.windows(2).zip(&seg) {
        let (from, to) = (((keep_in - at) / len).max(0.0), ((total - keep_in - at) / len).min(1.0));
        if from < to {
            out.push(Roof { a: [w[0][0], w[0][1]], d, len, from, to, half, za: w[0][2], zb: w[1][2] });
        }
        at += len;
    }
}

impl Roof {
    /// Is road segment g, `past` m longer at each end, mapped over this tunnel? At its level (BESIDE_M) where its carriageway
    /// reaches the tunnel's core (BESIDE_CORE_M, less what the lines may be off); else where its carriageway (and clear past it) reaches over the roofed road at all:
    /// the roof's edge holds the side of a tunnel over it, and a higher road stands on it.
    fn under_road(&self, g: &Seg, past: f64, clear: f64) -> bool {
        if self.beside(g) {
            self.meets(g, past, g.half, BESIDE_CORE_M - LINE_M)
        } else {
            self.meets(g, past, g.half + clear, self.half)
        }
    }

    /// Does the road segment (past m longer at each end, wide m to either side) meet the roofed piece, half m to either
    /// side? Two rectangles meet unless they lie apart along a side of one of them.
    fn meets(&self, g: &Seg, past: f64, wide: f64, half: f64) -> bool {
        let d = [g.b[0] - g.a[0], g.b[1] - g.a[1]];
        let (len, mid) = ((d[0] * d[0] + d[1] * d[1]).max(1e-12).sqrt(), 0.5 * (self.from + self.to));
        let (u, v) = ([d[0] / len, d[1] / len], [self.d[0] / self.len, self.d[1] / self.len]);
        let (along, own) = (0.5 * len + past, 0.5 * self.len * (self.to - self.from));
        let c = [self.a[0] + mid * self.d[0] - g.a[0] - 0.5 * d[0], self.a[1] + mid * self.d[1] - g.a[1] - 0.5 * d[1]];
        let dot = |p: [f64; 2], q: [f64; 2]| p[0] * q[0] + p[1] * q[1];
        [u, [-u[1], u[0]], v, [-v[1], v[0]]].iter().all(|&w| {
            let reach = along * dot(u, w).abs() + wide * dot([-u[1], u[0]], w).abs()
                + own * dot(v, w).abs() + half * dot([-v[1], v[0]], w).abs();
            dot(c, w).abs() <= reach
        })
    }

    /// Does the road segment lie at this tunnel's level at both its ends (the floor at the piece's nearest point)?
    fn beside(&self, g: &Seg) -> bool {
        [(g.a, g.za), (g.b, g.zb)].iter().all(|&(f, z)| {
            let u = ((f[0] - self.a[0]) * self.d[0] + (f[1] - self.a[1]) * self.d[1]) / (self.len * self.len);
            let floor = self.za + u.clamp(0.0, 1.0) * (self.zb - self.za);
            z <= floor + BESIDE_M && z >= floor - LOWER_NEAR_M
        })
    }
}

/// A road no higher than this over the tunnel's floor lies beside the tunnel, whatever the ground's height: a street over
/// it stands on its roof. (Not a road whose line lies in the tunnel's own width: it shares the tunnel's place on the map.)
const BESIDE_M: f64 = 2.5;
/// (m the map's lines may be off for that)
const LINE_M: f64 = 0.5;
/// ... and no higher than this: its lanes are cleared over the tunnel's own roof as well (the map draws the two nearer than
/// they are wide), WIDE_M past them (the terrain's squares slope down from the next point kept), but for CORE_M either side
/// of the tunnel's line, and only where the road's whole half width fits beside BESIDE_CORE_M of it. Lines two half widths
/// apart or more are not nearer than they are wide: the roof's edge there is the portal's own ground (GitHub #84).
const LEVEL_M: f64 = 0.3;
/// ... nor deeper under it than this: beside a road well below the tunnel the roof's edge holds the tunnel's own side
/// (Paris's Porte Maillot, 2.6 m: a drop of 5 m at the edge of the road).
const LOWER_M: f64 = 1.0;
/// ... but to here for the points nearer to the road's line than to the tunnel's.
const LOWER_NEAR_M: f64 = 2.0;
/// ... and to here for those of them past the roofed road. (Between a tunnel's two pieces, 14 m apart, its open lanes 2.5 m
/// under the next tunnel's floor were cleared by the pieces' own ends, and in the middle a wall 8 m high and 2 m long
/// stood half across them: the Battery underpass, New York.)
const LOWER_OFF_M: f64 = 3.0;
const WIDE_M: f64 = 1.0;
const CORE_M: f64 = 3.0;
const BESIDE_CORE_M: f64 = 2.0;
/// A road this far over the floor of every tunnel under it has the tube (roadmesh.TUNNEL_H, 6.8 m) and its soil (0.6 m) between
/// them: its cut takes nothing off the tube's roof, so its whole carriageway is graded, however much lower than the ground it
/// lies. (A track cut into the hillside 140 m over the Galleria Casagranda: walls of 6 m stood across it wherever the rules
/// below changed; streets 6 to 14 m over a tunnel in a dense city centre: the bare ground over it stood up to 1.9 m high
/// across their lanes.)
const ROOFED_M: f64 = 7.4;
/// ... and beside the tube, where there is no roof, as far as its side wall is high.
const BESIDE_ROOF_M: f64 = 5.0;
/// ... both of the graded ground too, which lies no further than this below that road (between its own and another street's
/// height where the two overlap): not where a tunnel's mouth beside it has dug its lanes away (a slip road's that comes up
/// between two streets, GitHub #201).
const ROAD_OFF_M: f64 = 1.5;
/// ... but wherever the ground is graded to, this far over them (the tube and its soil are in no mouth's way there).
const DEEP_M: f64 = 15.0;
/// A road lower than that and at least this far over the tunnels is a street over them as well: the ground kept in its lanes
/// reaches no higher than the roof needs (ROOFED_M, BESIDE_ROOF_M). (Kept whole, it ended in a step across the lanes where the
/// street had climbed those last centimetres.)
const STREET_M: f64 = 3.6;
/// ... in full from this much higher on.
const STREET_FADE_M: f64 = 1.0;

/// keep (per point: the ground over a tunnel stays there, base) without the points on the carriageway (+ clear) of a
/// road more than drop under the ground. Kept all the same: a point on another road within drop of the ground or over
/// it (a street over the tunnel), a point over the roofed road itself (roof), and every point of a segment whose own
/// carriageway reaches over the roofed road (roofs: one road mapped over the other: half its width would be a cliff; for
/// the points past the segment's end, whose carriageway would so far past it: the hill beside a road's own portal). That is
/// told by the segment and the tunnels' lines alone (Roof::under_road): told by whichever of the call's points lay over the
/// roof, the ground differed by up to 50 m between a large call and a small one, so from tile to tile. A road at
/// the level of the tunnel (under, BESIDE_M) is beside it at any depth: where the ground falls to such a road, a ridge a
/// metre wide and up to 2.5 m high stood across the lanes (Baltimore's Harbor Tunnel). Returns, per point, how high the ground
/// kept there may stand (STREET_M; infinite: as high as it is). Pure.
#[allow(clippy::too_many_arguments)]
pub fn clear_lanes(keep: &mut [bool], pts: &[[f64; 2]], base: &[f64], out: &[f64], roof: &[bool], tubes: &[bool], under_: &[Under], roofs: &[Roof], segs: &[Seg], clear: f64, drop: f64) -> Vec<f64> {
    let mut lid = vec![f64::NEG_INFINITY; pts.len()];     // (of several roads the highest)
    let mut idx: Vec<usize> = (0..pts.len()).filter(|&i| keep[i] && pts[i][0].is_finite() && pts[i][1].is_finite()).collect();
    idx.sort_by(|&p, &q| pts[p][0].total_cmp(&pts[q][0]).then(p.cmp(&q)));
    let east: Vec<f64> = idx.iter().map(|&i| pts[i][0]).collect();
    let (mut low, mut high) = (vec![false; pts.len()], vec![false; pts.len()]);
    let (mut level, mut free) = (vec![false; pts.len()], vec![false; pts.len()]);
    for g in segs {
        let narrow = g.half + clear;
        let r = narrow + WIDE_M;
        let d = [g.b[0] - g.a[0], g.b[1] - g.a[1]];
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        let from = east.partition_point(|&v| v < g.a[0].min(g.b[0]) - r);
        let to = east.partition_point(|&v| v <= g.a[0].max(g.b[0]) + r);
        let (n0, n1) = (g.a[1].min(g.b[1]) - r, g.a[1].max(g.b[1]) + r);
        let mut over = [None::<bool>; 2];      // (over a roofed road: the segment, and with its ends; asked once a point needs it)
        for &i in &idx[from..to.max(from)] {
            let p = pts[i];
            if !(p[1] >= n0 && p[1] <= n1) {
                continue;
            }
            let along = ((p[0] - g.a[0]) * d[0] + (p[1] - g.a[1]) * d[1]) / l2;
            let u = along.clamp(0.0, 1.0);
            let (x, y) = (p[0] - g.a[0] - u * d[0], p[1] - g.a[1] - u * d[1]);
            let off = (x * x + y * y).sqrt();
            if off > r {
                continue;
            }
            let (z, tube) = (g.za + u * (g.zb - g.za), under_[i]);
            let from = |t: [f64; 2], q: [f64; 2]| ((q[0] - t[0]) * (q[0] - t[0]) + (q[1] - t[1]) * (q[1] - t[1])).sqrt();
            let apart = from(tube.foot, [p[0] - x, p[1] - y]);
            let beside = apart >= g.half - LINE_M;
            // (at the level of the tunnel whose floor and nearest point these are)
            let at_level = |floor: f64, t: [f64; 2]| {
                let (apart, own) = (from(t, [p[0] - x, p[1] - y]), from(t, p));
                let lower = if own <= off { LOWER_M } else if roof[i] { LOWER_NEAR_M } else { LOWER_OFF_M };
                z <= floor + LEVEL_M && z >= floor - lower && own >= CORE_M
                    && apart >= g.half + BESIDE_CORE_M && apart < 2.0 * g.wide + clear
            };
            if tube.top.is_finite() && off <= narrow {
                let (own, near) = (z.min(out[i]), out[i] >= z - ROAD_OFF_M);      // (out NaN: not known, not near)
                let covered = tube.top + if tubes[i] { ROOFED_M } else { BESIDE_ROOF_M };
                if near && own >= covered || own >= tube.top + DEEP_M {
                    free[i] = true;
                    continue;
                }
                // (where its lanes are dug away: as high as the road itself)
                let (stands, to) = if near { (own, covered.max(out[i])) } else { (z, covered.max(z)) };
                let over = (stands - tube.top - STREET_M) / STREET_FADE_M;
                if over >= 0.0 && out[i].is_finite() {
                    lid[i] = lid[i].max(to + (1.0 - over.min(1.0)) * (base[i] - to).max(0.0));
                }
            }
            // (of two tunnels there either one, both about the road's level: where a lane leaves its own tunnel beside
            // another, its own portal's strip stood in it as a fin 5 m high and 1 m wide)
            if z < base[i] && (at_level(tube.floor, tube.foot)
                               || z <= tube.floor + BESIDE_M && at_level(tube.top, tube.crest)) {
                level[i] = true;
                continue;
            }
            if off > narrow {
                continue;
            }
            if z >= base[i] - drop && !(beside && (tube.floor - LOWER_M..=tube.floor + BESIDE_M).contains(&z)) {
                high[i] = true;
            } else if !roof[i] {
                let past = along != u;
                low[i] |= !*over[past as usize].get_or_insert_with(|| {
                    roofs.iter().any(|t| t.under_road(g, if past { narrow } else { 0.0 }, clear))
                });
            }
        }
    }
    for i in idx {
        if free[i] || (low[i] || level[i]) && !high[i] {
            keep[i] = false;
        }
    }
    lid.iter_mut().filter(|z| !z.is_finite()).for_each(|z| *z = f64::INFINITY);
    lid
}

/// clear_lanes on keep in place. e, n, base, out (the ground as graded), roof (over the roofed road), tubes (over its tube, walls and all): per point; a, b, za, zb, half, wide: per graded segment (PlanPack's; Seg); lines:
/// the roofed tunnels near any of those segments that can reach a point, [(its line (k, 3): x, y, its floor or NaN, the
/// roofed road's half width)], roofed from keep_in inside their ends (over_tunnel's keep_in). Returns clear_lanes' heights.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_clear_lanes<'py>(py: Python<'py>, mut keep: PyReadwriteArray1<'_, bool>, e: PyReadonlyArray1<'_, f64>, n: PyReadonlyArray1<'_, f64>,
                          base: PyReadonlyArray1<'_, f64>, out: PyReadonlyArray1<'_, f64>, roof: PyReadonlyArray1<'_, bool>, tubes: PyReadonlyArray1<'_, bool>, floor: PyReadonlyArray1<'_, f64>, top: PyReadonlyArray1<'_, f64>,
                          foot: PyReadonlyArray2<'_, f64>, crest: PyReadonlyArray2<'_, f64>, a: PyReadonlyArray2<'_, f64>,
                          b: PyReadonlyArray2<'_, f64>, za: PyReadonlyArray1<'_, f64>, zb: PyReadonlyArray1<'_, f64>,
                          half: PyReadonlyArray1<'_, f64>, wide: PyReadonlyArray1<'_, f64>, lines: Vec<(PyReadonlyArray2<'_, f64>, f64)>, keep_in: f64,
                          clear: f64, drop: f64) -> Bound<'py, PyArray1<f64>> {
    let pts: Vec<[f64; 2]> = e.as_array().iter().zip(n.as_array()).map(|(&x, &y)| [x, y]).collect();
    let (base, out): (Vec<f64>, Vec<f64>) = (base.as_array().to_vec(), out.as_array().to_vec());
    let (roof, tubes): (Vec<bool>, Vec<bool>) = (roof.as_array().to_vec(), tubes.as_array().to_vec());
    let under: Vec<Under> = floor.as_array().iter().zip(top.as_array()).zip(foot.as_array().rows()).zip(crest.as_array().rows())
        .map(|(((&floor, &top), f), c)| Under { floor, top, foot: [f[0], f[1]], crest: [c[0], c[1]] }).collect();
    let (a, b) = (a.as_array(), b.as_array());
    let (za, zb, half, wide) = (za.as_array(), zb.as_array(), half.as_array(), wide.as_array());
    let segs: Vec<Seg> = (0..za.len()).map(|k| Seg { a: [a[[k, 0]], a[[k, 1]]], b: [b[[k, 0]], b[[k, 1]]], za: za[k],
                                                     zb: zb[k], half: half[k], wide: wide[k] }).collect();
    let mut roofs = Vec::new();
    for (line, half) in &lines {
        let line: Vec<[f64; 3]> = line.as_array().rows().into_iter().map(|p| [p[0], p[1], p[2]]).collect();
        roofs_of(&mut roofs, &line, *half, keep_in);
    }
    let keep = keep.as_slice_mut().unwrap();
    crate::release(py, pts.len() * segs.len().max(1), || clear_lanes(keep, &pts, &base, &out, &roof, &tubes, &under, &roofs, &segs, clear, drop)).into_pyarray(py)
}

/// The box round a line's points (k, ..), wider by r. (No finite point: no box holds anything.)
fn line_box<const W: usize>(line: &[[f64; W]], r: f64) -> Box4 {
    line.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY], |b, p| {
        [b[0].min(p[0] - r), b[1].min(p[1] - r), b[2].max(p[0] + r), b[3].max(p[1] + r)]
    })
}

/// mask: the points (e, n) over the line xy within hw of it, along it from keep_in inside its ends (points in mask
/// already stay). A point is in when any segment takes it: the same mask in any order. Pure.
pub fn over_line(mask: &mut [bool], e: &[f64], n: &[f64], xy: &[[f64; 2]], hw: f64, keep_in: f64) {
    if xy.len() < 2 {
        return;
    }
    let Some(grid) = PointGrid::new(e, n, line_box(xy, hw)) else { return };
    let seg: Vec<([f64; 2], f64, f64)> = xy.windows(2).map(|w| {
        let d = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        (d, l2, l2.sqrt())
    }).collect();
    let total = seg.iter().fold(0.0, |s, g| s + g.2);
    let mut from = 0.0;
    for (w, &(d, l2, len)) in xy.windows(2).zip(&seg) {
        let (a, b) = (w[0], w[1]);
        let [lo_e, lo_n] = [a[0].min(b[0]) - hw, a[1].min(b[1]) - hw];
        let [hi_e, hi_n] = [a[0].max(b[0]) + hw, a[1].max(b[1]) + hw];
        grid.near([lo_e, lo_n, hi_e, hi_n], |i| {
            let (x, y) = (e[i], n[i]);
            if mask[i] || x < lo_e || x > hi_e || y < lo_n || y > hi_n {
                return;
            }
            let t = ((x - a[0]) * d[0] + (y - a[1]) * d[1]) / l2;
            if !(t > 0.0 && t < 1.0) {
                return;
            }
            let s = from + t * len;
            if !(s > keep_in && s < total - keep_in) {
                return;
            }
            mask[i] = ((x - a[0]) * d[1] - (y - a[1]) * d[0]).abs() / len <= hw;
        });
        from += len;
    }
}

/// (m past a tunnel's half width the points asked of the grid reach: the rounding of a segment's foot, 1e-9 m, is far
/// under it; each point's own distance decides)
const GRID_PAD_M: f64 = 1.0;

/// Into floor and foot (per point e, n; Under) the roofed tunnel l (its floor's line) for the points within hw of it,
/// none past its ends (the road's own tunnel ahead of it is not beside it): the lower floor where two lie there, the
/// first one where they are as low. Along the line the nearest segment, the first of two as near. Pure.
pub fn floor_under(floor: &mut [f64], foot: &mut [[f64; 2]], e: &[f64], n: &[f64], l: &[[f64; 3]], hw: f64) {
    let Some(grid) = PointGrid::new(e, n, line_box(l, hw + GRID_PAD_M)) else { return };
    let mut slot = vec![u32::MAX; e.len()];
    let mut best: Vec<(usize, f64, f64, [f64; 2])> = Vec::new();     // (the point, its distance squared, floor, foot)
    for k in 1..l.len() {
        let (a, d) = (l[k - 1], [l[k][0] - l[k - 1][0], l[k][1] - l[k - 1][1]]);
        let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
        let (x0, x1) = (a[0].min(a[0] + d[0]) - hw, a[0].max(a[0] + d[0]) + hw);
        let (y0, y1) = (a[1].min(l[k][1]) - hw - GRID_PAD_M, a[1].max(l[k][1]) + hw + GRID_PAD_M);
        grid.near([x0, y0, x1, y1], |i| {
            if !(e[i] >= x0 && e[i] <= x1) {
                return;
            }
            let u = ((e[i] - a[0]) * d[0] + (n[i] - a[1]) * d[1]) / l2;
            if k == 1 && u < 0.0 || k + 1 == l.len() && u > 1.0 {
                return;
            }
            let u = u.clamp(0.0, 1.0);
            let (x, y) = (e[i] - a[0] - u * d[0], n[i] - a[1] - u * d[1]);
            let q = x * x + y * y;
            if !(q <= hw * hw) {
                return;
            }
            if slot[i] == u32::MAX {
                slot[i] = best.len() as u32;
                best.push((i, f64::INFINITY, 0.0, [0.0; 2]));
            }
            let b = &mut best[slot[i] as usize];
            if q < b.1 {
                *b = (i, q, a[2] + u * (l[k][2] - a[2]), [a[0] + u * d[0], a[1] + u * d[1]]);
            }
        });
    }
    for (i, q, z, at) in best {
        if q.is_finite() && (floor[i] == f64::NEG_INFINITY || z < floor[i]) {
            (floor[i], foot[i]) = (z, at);
        }
    }
}

/// over_line for one covered tunnel, or an UNGRADED road's carriageway (keep_in 0), into mask in place.
#[pyfunction]
pub fn over_tunnel(py: Python<'_>, mut mask: PyReadwriteArray1<'_, bool>, e: PyReadonlyArray1<'_, f64>, n: PyReadonlyArray1<'_, f64>,
                   xy: PyReadonlyArray2<'_, f64>, hw: f64, keep_in: f64) -> PyResult<()> {
    let line: Vec<[f64; 2]> = xy.as_array().rows().into_iter().map(|p| [p[0], p[1]]).collect();
    let (mask, e, n) = (mask.as_slice_mut()?, e.as_slice()?, n.as_slice()?);
    crate::release(py, e.len(), || over_line(mask, e, n, &line, hw, keep_in));
    Ok(())
}

/// over_tunnel of each of the lines xy[off[i]..off[i + 1]] with its half width hw[i], into mask in place: the points are
/// taken over once and the GIL let go once for all of them.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn over_tunnels(py: Python<'_>, mut mask: PyReadwriteArray1<'_, bool>, e: PyReadonlyArray1<'_, f64>, n: PyReadonlyArray1<'_, f64>,
                    off: PyReadonlyArray1<'_, i64>, xy: PyReadonlyArray2<'_, f64>, hw: PyReadonlyArray1<'_, f64>, keep_in: f64) -> PyResult<()> {
    let (mask, e, n, xy) = (mask.as_slice_mut()?, e.as_slice()?, n.as_slice()?, xy.as_array());
    let (off, hw) = (off.as_slice()?, hw.as_slice()?);
    if off.len() != hw.len() + 1 || off[0] < 0 || off.windows(2).any(|w| w[0] > w[1]) || off[off.len() - 1] as usize > xy.nrows()
        || xy.ncols() < 2 || e.len() != n.len() || mask.len() != e.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("over_tunnels: inconsistent lines"));
    }
    let pts: Vec<[f64; 2]> = xy.rows().into_iter().map(|p| [p[0], p[1]]).collect();
    crate::release(py, e.len() * hw.len(), || {
        for (w, &h) in off.windows(2).zip(hw) {
            over_line(mask, e, n, &pts[w[0] as usize..w[1] as usize], h, keep_in);
        }
    });
    Ok(())
}

/// floor_under for one roofed tunnel xyz, into floor and foot (k, 2) in place.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tunnel_floor_under(py: Python<'_>, mut floor: PyReadwriteArray1<'_, f64>, mut foot: PyReadwriteArray2<'_, f64>, e: PyReadonlyArray1<'_, f64>,
                          n: PyReadonlyArray1<'_, f64>, xyz: PyReadonlyArray2<'_, f64>, hw: f64) -> PyResult<()> {
    let line: Vec<[f64; 3]> = xyz.as_array().rows().into_iter().map(|p| [p[0], p[1], p[2]]).collect();
    let (floor, e, n) = (floor.as_slice_mut()?, e.as_slice()?, n.as_slice()?);
    let (foot, _) = foot.as_slice_mut()?.as_chunks_mut::<2>();
    crate::release(py, e.len(), || floor_under(floor, foot, e, n, &line, hw));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(segs: &[Seg]) -> Vec<(f64, bool)> {
        run_at(segs, f64::NEG_INFINITY, 10.0)
    }

    /// Points across x = 50 at y = -12..12 under ground at `ground` m, all kept; a roofed road along y = 8 (half 4).
    fn run_at(segs: &[Seg], floor: f64, ground: f64) -> Vec<(f64, bool)> {
        run_on(segs, floor, ground, f64::NAN)
    }

    /// ... own: the ground as graded.
    fn run_on(segs: &[Seg], floor: f64, ground: f64, own: f64) -> Vec<(f64, bool)> {
        let pts: Vec<[f64; 2]> = (-12..=12).map(|y| [50.0, y as f64]).collect();
        let mut keep = vec![true; pts.len()];
        let roof: Vec<bool> = pts.iter().map(|p| (p[1] - 8.0).abs() <= 4.5).collect();
        let under: Vec<Under> = pts.iter().map(|p| Under { floor, top: floor, foot: [p[0], 8.0], crest: [p[0], 8.0] }).collect();
        let mut roofs = Vec::new();
        roofs_of(&mut roofs, &[[-20.0, 8.0, floor], [120.0, 8.0, floor]], 4.5, 3.0);
        clear_lanes(&mut keep, &pts, &vec![ground; pts.len()], &vec![own; pts.len()], &roof, &roof, &under, &roofs, segs, 0.5, 2.0);
        pts.iter().zip(keep).map(|(p, k)| (p[1], k)).collect()
    }

    fn road(y: f64, z: f64) -> Seg {
        Seg { a: [0.0, y], b: [100.0, y], za: z, zb: z, half: 4.0, wide: 4.0 }
    }

    /// A street along a tunnel, lower than the bare ground: graded where the tube has room under it, kept where it has not.
    #[test]
    fn a_street_with_room_under_it_for_the_tube_is_graded_over_it() {
        // (the tunnel's floor at 0 along y = 8, its roof to y = 3.5; the ground at 10)
        let on = |z: f64, own: f64| run_on(&[road(6.0, z)], 0.0, 10.0, own).into_iter().filter(|q| (2.0..=10.0).contains(&q.0)).map(|q| q.1).collect::<Vec<_>>();
        let kept = |z: f64| on(z, z);
        assert_eq!(kept(7.5), [false; 9]);
        // (dug away there by something else)
        assert_eq!(on(7.5, 5.9), [true; 9]);
        assert_eq!(on(9.5, 7.6), [true; 9]);
        assert_eq!(on(9.0, 7.6), [false; 9]);
        // (not enough for the roof: only the lane beside the tube's wall)
        assert_eq!(kept(7.0), [false, false, true, true, true, true, true, true, true]);
        assert_eq!(kept(4.9), [true; 9]);
    }

    #[test]
    fn a_lane_leaving_its_own_tunnel_beside_another_at_its_level_has_no_fin() {
        // (the lane along y = 0, half 6, comes out of a tunnel that ends at x = 50 and a little lower; another roofed road
        // along y = 9. The strip kept beside the lane's own tunnel is told by that one's line, below the other's)
        let pts: Vec<[f64; 2]> = (1..=6).map(|y| [50.0, y as f64]).collect();
        let kept = |other: f64, floor: f64| {
            let under: Vec<Under> = pts.iter().map(|p| Under { floor, top: other, foot: [50.0, 0.0], crest: [p[0], 9.0] }).collect();
            let mut roofs = Vec::new();
            roofs_of(&mut roofs, &[[0.0, 0.0, floor], [52.0, 0.0, floor]], 6.5, 1.0);
            roofs_of(&mut roofs, &[[0.0, 9.0, other], [100.0, 9.0, other]], 6.5, 1.0);
            let mut keep = vec![true; pts.len()];
            let lane = [Seg { a: [50.0, 0.0], b: [100.0, 0.0], za: 4.0, zb: 4.0, half: 6.0, wide: 6.0 }];
            clear_lanes(&mut keep, &pts, &[10.0; 6], &[f64::NAN; 6], &[false; 6], &[false; 6], &under, &roofs, &lane, 0.5, 2.0);
            keep.iter().filter(|&&k| k).count()
        };
        assert_eq!(kept(4.1, 3.8), 0);
        assert_eq!(kept(7.2, 3.8), 6);          // the other tunnel higher (over LOWER_OFF_M): its side is held
        assert_eq!(kept(4.1, 1.0), 6);          // a tunnel far below the lane keeps the ground over it
    }

    #[test]
    fn a_lane_some_way_under_the_tunnel_beside_it_is_clear_past_that_ones_road() {
        // (the lane along y = 0, half 5.6; a roofed road along y = 10.5, half 4.65, `up` m over it)
        let pts: Vec<[f64; 2]> = (0..=9).map(|y| [50.0, y as f64]).collect();
        let kept = |up: f64| {
            let roof: Vec<bool> = pts.iter().map(|p| 10.5 - p[1] <= 5.15).collect();
            let under: Vec<Under> = pts.iter().map(|p| Under { floor: up, top: up, foot: [p[0], 10.5], crest: [p[0], 10.5] }).collect();
            let mut roofs = Vec::new();
            roofs_of(&mut roofs, &[[0.0, 10.5, up], [100.0, 10.5, up]], 5.15, 3.0);
            let mut keep = vec![true; pts.len()];
            clear_lanes(&mut keep, &pts, &[6.0; 10], &[f64::NAN; 10], &roof, &roof, &under, &roofs, &[Seg { a: [0.0, 0.0], b: [100.0, 0.0], za: 0.0, zb: 0.0, half: 5.6, wide: 5.6 }], 0.5, 2.0);
            pts.iter().zip(&keep).filter(|(_, &k)| k).map(|(p, _)| p[1] as i64).collect::<Vec<_>>()
        };
        assert_eq!(kept(2.4), [6, 7, 8, 9]);
        assert_eq!(kept(0.5), [8, 9]);
        assert_eq!(kept(3.4).len(), 10);        // (well below it: that tunnel's side is held)
    }

    #[test]
    fn an_open_road_beside_a_roof_keeps_its_lanes() {
        for (y, k) in run(&[road(-2.0, 4.0)]) {
            assert_eq!(k, (y + 2.0).abs() > 4.5, "{y}");
        }
    }

    #[test]
    fn a_street_over_it_keeps_its_ground() {
        let street = Seg { a: [50.0, -50.0], b: [50.0, 50.0], za: 10.0, zb: 10.0, half: 3.0, wide: 3.0 };
        assert!(run(&[road(-2.0, 4.0), street]).iter().all(|v| v.1));
    }

    #[test]
    fn a_road_reaching_over_the_roofed_one_is_left() {
        assert!(run(&[road(1.0, 4.0)]).iter().all(|v| v.1));
        // (at the tunnel's level, 2 m over its floor, only one over the tunnel's core: their edges alone drawn into
        // each other, all but the roof itself is cleared)
        assert!(run_at(&[road(5.0, 4.0)], 2.0, 10.0).iter().all(|v| v.1));
        for (y, k) in run_at(&[road(1.0, 4.0)], 2.0, 10.0) {
            assert_eq!(k, !(-3.5..3.5).contains(&y), "{y}");
        }
    }

    /// A road up to its own portal: its lanes clear to it, the hill beside the tube behind it stays, whatever reaches round
    /// the segment's end.
    #[test]
    fn the_hill_beside_a_roads_own_portal_stays() {
        let g = Seg { a: [10.0, 8.0], b: [40.0, 8.0], za: 4.0, zb: 4.0, half: 6.0, wide: 6.0 };
        let mut roofs = Vec::new();
        roofs_of(&mut roofs, &[[40.0, 8.0, 4.0], [120.0, 8.0, 4.0]], 4.5, 3.0);
        let pts = [[39.0, 13.0], [43.5, 13.0], [43.5, 3.0]];
        let mut keep = [true; 3];
        clear_lanes(&mut keep, &pts, &[30.0; 3], &[f64::NAN; 3], &[false; 3], &[false; 3], &[Under { floor: 4.0, top: 4.0, foot: [43.5, 8.0], crest: [43.5, 8.0] }; 3], &roofs,
                    &[g], 0.5, 2.0);
        assert_eq!(keep, [false, true, true]);
    }

    /// Prague (GitHub #2202): the strip kept beside another bore stood in a road's last metres before its own portal, that
    /// road's roof ahead taken for one it reaches over. Told by the lines: cleared up to the portal, the tunnel itself kept.
    #[test]
    fn a_roads_own_tunnel_ahead_does_not_hold_the_strip_before_its_mouth() {
        let pts: Vec<[f64; 2]> = [59.0, 61.0].iter().flat_map(|&x| (-6..=6).map(move |y| [x, y as f64])).collect();
        let roof: Vec<bool> = pts.iter().map(|p| p[0] > 60.0 && p[1].abs() <= 4.5).collect();
        let kept = |floor: f64, segs: &[Seg]| {
            let under: Vec<Under> = pts.iter().map(|p| {
                let z = if p[0] > 60.0 { floor } else { f64::NEG_INFINITY };
                Under { floor: z, top: z, foot: [p[0], 0.0], crest: [p[0], 0.0] }
            }).collect();
            let mut roofs = Vec::new();
            roofs_of(&mut roofs, &[[60.0, 0.0, floor], [160.0, 0.0, floor]], 4.5, 3.0);
            let mut keep = vec![true; pts.len()];
            clear_lanes(&mut keep, &pts, &vec![10.0; pts.len()], &vec![f64::NAN; pts.len()], &roof, &roof, &under, &roofs, segs, 0.5, 2.0);
            keep
        };
        let to = |x0: f64, x1: f64| Seg { a: [x0, 0.0], b: [x1, 0.0], za: 4.0, zb: 4.0, half: 4.0, wide: 4.0 };
        for segs in [vec![to(40.0, 60.0)], vec![to(40.0, 60.0), to(60.0, 62.0)]] {
            for (p, k) in pts.iter().zip(kept(4.0, &segs)) {
                assert!(k == (p[1].abs() > 4.5) || p[0] > 60.0 && k, "{p:?} {k}");
            }
        }
    }

    #[test]
    fn a_road_near_the_ground_is_left() {
        assert!(run(&[road(-2.0, 9.0)]).iter().all(|v| v.1));
    }

    #[test]
    fn a_road_at_the_tunnels_level_is_clear_at_any_depth() {
        // (1.5 m under the ground: too near it for a road of unknown depth, clear beside a tunnel at its level, and
        // over a tunnel 6 m under it a street)
        assert!(run_at(&[road(-2.0, 4.0)], f64::NEG_INFINITY, 5.5).iter().all(|v| v.1));
        assert!(run_at(&[road(-2.0, 4.0)], -2.0, 5.5).iter().all(|v| v.1));
        for (y, k) in run_at(&[road(-2.0, 4.0)], 4.0, 5.5) {
            assert_eq!(k, (y + 2.0).abs() > 4.5, "{y}");
        }
        for (y, k) in run_at(&[road(-2.0, 4.0)], 2.0, 5.5) {
            assert_eq!(k, (y + 2.0).abs() > 4.5, "{y}");
        }
    }

    /// A tunnel's open lanes, 11 m from the tunnel beside them at their level, whose wide shoulders overlap it: the low ground kept
    /// over that one stood in them as a crest 3 m long and 1.7 m high.
    #[test]
    fn a_tunnels_open_lanes_are_clear_as_far_as_their_shoulders_reach() {
        let pts: Vec<[f64; 2]> = (1..=5).map(|y| [50.0, f64::from(y)]).collect();
        let kept = |wide: f64| {
            let under = vec![Under { floor: 0.1, top: 0.1, foot: [50.0, 11.5], crest: [50.0, 11.5] }; 5];
            let mut roofs = Vec::new();
            roofs_of(&mut roofs, &[[0.0, 11.5, 0.1], [100.0, 11.5, 0.1]], 10.0, 3.0);
            let mut keep = vec![true; 5];
            let lane = [Seg { a: [0.0, 0.0], b: [100.0, 0.0], za: 0.0, zb: 0.0, half: 5.3, wide }];
            clear_lanes(&mut keep, &pts, &[1.7; 5], &[f64::NAN; 5], &[true; 5], &[true; 5], &under, &roofs, &lane, 0.5, 2.0);
            keep.iter().filter(|&&k| k).count()
        };
        assert_eq!((kept(6.2), kept(5.3)), (0, 5));
    }

    /// A road far over the tunnel under it is graded across its whole carriageway, over the roof and near the ground too; one
    /// tunnel nearer under it and it is not.
    #[test]
    fn a_road_far_over_a_tunnel_is_graded_whole() {
        for (y, k) in run_at(&[road(6.0, 4.0)], -100.0, 5.0) {
            assert_eq!(k, (y - 6.0).abs() > 4.5, "{y}");
        }
        assert!(run_at(&[road(6.0, 4.0)], -6.0, 5.0).iter().all(|v| v.1));
    }

    /// ... also where another road's ground lies lower than its own plan.
    #[test]
    fn a_road_far_over_a_tunnel_needs_no_ground_of_its_own() {
        for own in [99.0, 98.0, 90.0] {
            assert!(run_on(&[road(8.0, 100.0)], 0.0, 103.0, own).iter().all(|q| q.1 == ((q.0 - 8.0).abs() > 4.5)), "{own}");
        }
    }

    /// A street climbing along a tunnel: what is kept in its lanes falls to the street's own level without a step.
    #[test]
    fn the_ground_kept_in_a_streets_lanes_runs_out_without_a_step() {
        let street = [Seg { a: [0.0, 0.0], b: [100.0, 0.0], za: 5.4, zb: 9.4, half: 4.0, wide: 4.0 }];
        let mut roofs = Vec::new();
        roofs_of(&mut roofs, &[[-20.0, 0.0, 0.0], [120.0, 0.0, 0.0]], 4.5, 3.0);
        let pts: Vec<[f64; 2]> = (0..=100).map(|x| [x as f64, 0.0]).collect();
        let out: Vec<f64> = pts.iter().map(|p| 5.4 + 0.04 * p[0]).collect();
        let base: Vec<f64> = out.iter().map(|z| z + 1.9).collect();
        let under: Vec<Under> = pts.iter().map(|p| Under { floor: 0.0, top: 0.0, foot: *p, crest: *p }).collect();
        let (mut keep, on) = (vec![true; pts.len()], vec![true; pts.len()]);
        let lid = clear_lanes(&mut keep, &pts, &base, &out, &on, &on, &under, &roofs, &street, 0.5, 2.0);
        let z: Vec<f64> = (0..pts.len()).map(|i| if keep[i] { base[i].min(lid[i]) } else { out[i] }).collect();
        assert!(keep[10] && !keep[90]);
        assert!(z.windows(2).all(|w| (w[1] - w[0]).abs() < 0.05), "{z:?}");
        assert!(z.iter().zip(&base).all(|(z, b)| *z >= b.min(ROOFED_M) - 1e-9));
        // (from a cutting up, under a hill; and where its lanes are dug away: its own height, not the hill's)
        let run = |za: f64, zb: f64, land: f64, dug: f64| {
            let g = [Seg { a: [0.0, 0.0], b: [100.0, 0.0], za, zb, half: 4.0, wide: 4.0 }];
            let plan = |p: &[f64; 2]| za + (zb - za) * p[0] / 100.0;
            let out: Vec<f64> = pts.iter().map(|p| plan(p) - dug * p[0] / 100.0).collect();
            let mut keep = on.clone();
            let lid = clear_lanes(&mut keep, &pts, &[land; 101], &out, &on, &on, &under, &roofs, &g, 0.5, 2.0);
            (0..101).map(|i| if keep[i] { lid[i].min(land) } else { out[i] }).collect::<Vec<f64>>()
        };
        let up = run(2.0, 6.0, 12.0, 0.0);
        assert!(up[0] == 12.0 && up[100] == ROOFED_M && up.windows(2).all(|w| (w[1] - w[0]).abs() < 0.25), "{up:?}");
        let dug = run(9.0, 9.0, 12.0, 3.0);
        assert!(dug[40] == 9.0 - 1.2 && dug[60] == 9.0, "{dug:?}");
    }

    /// Every point asked alone, and among others up to all of them, has the one answer.
    #[test]
    fn a_point_has_one_answer_whatever_is_asked_with_it() {
        let floor = 4.0;
        // a tunnel roofed from x = 40 on, a road beside it that comes to lie over it, and one that crosses over it
        let mut roofs = Vec::new();
        roofs_of(&mut roofs, &[[40.0, 8.0, floor], [120.0, 8.0, floor]], 4.5, 3.0);
        let bent = |z: f64| Seg { a: [0.0, -4.0], b: [100.0, 6.0], za: z, zb: z, half: 4.0, wide: 4.0 };
        let mut lcg = 7u64;
        let mut rnd = || {
            lcg = lcg.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (lcg >> 11) as f64 / (1u64 << 53) as f64
        };
        let pts: Vec<[f64; 2]> = (0..3000).map(|_| [rnd() * 120.0 - 10.0, rnd() * 34.0 - 12.0]).collect();
        let mut cleared = 0;
        for z in [2.5, 4.0, 6.0, 9.0] {
            let ask = |segs: &[Seg], idx: &[usize]| -> Vec<bool> {
                let q: Vec<[f64; 2]> = idx.iter().map(|&i| pts[i]).collect();
                let on = |p: &[f64; 2], hw: f64| p[0] > 43.0 && p[0] < 117.0 && (p[1] - 8.0).abs() <= hw;
                let mut keep: Vec<bool> = q.iter().map(|p| on(p, 9.0)).collect();
                let roof: Vec<bool> = q.iter().map(|p| on(p, 4.5)).collect();
                let under: Vec<Under> = q.iter().map(|p| if p[0] >= 40.0 { Under { floor, top: floor, foot: [p[0], 8.0], crest: [p[0], 8.0] } } else {
                    Under { floor: f64::NEG_INFINITY, top: f64::NEG_INFINITY, foot: [0.0; 2], crest: [0.0; 2] } }).collect();
                clear_lanes(&mut keep, &q, &vec![10.0; q.len()], &vec![f64::NAN; q.len()], &roof, &roof, &under, &roofs, segs, 0.5, 2.0);
                keep
            };
            let all: Vec<usize> = (0..pts.len()).collect();
            let whole = ask(&[bent(z)], &all);
            cleared += whole.iter().zip(&pts).filter(|(k, p)| !**k && p[0] > 43.0 && p[0] < 117.0 && (p[1] - 8.0).abs() <= 9.0).count();
            for size in [1, 7, 400] {
                let parts: Vec<bool> = all.chunks(size).flat_map(|c| ask(&[bent(z)], c)).collect();
                assert_eq!(whole, parts, "{z} by {size}");
            }
            let back: Vec<usize> = all.iter().rev().copied().collect();
            assert_eq!(whole, ask(&[bent(z)], &back).into_iter().rev().collect::<Vec<_>>());
        }
        assert!(cleared > 100, "{cleared}");
    }

    #[test]
    fn two_roads_nearer_than_they_are_wide() {
        // (7 m apart: the open one's lanes clear over the roof's edge; 5 m: one over the other, left)
        for (y, k) in run_at(&[road(1.0, 4.0)], 4.0, 10.0) {
            assert_eq!(k, !(-4.5..=5.0).contains(&y), "{y}");
        }
        assert!(run_at(&[road(3.0, 4.0)], 4.0, 10.0).iter().all(|v| v.1));
        // (the open one 2.5 m under the tunnel: the roof keeps its edge)
        assert!(run_at(&[road(1.0, 4.0)], 6.5, 10.0).iter().all(|v| v.1 || v.0 < 4.0));
        // (1.5 m under it: only the points nearer to the open one's line)
        for (y, k) in run_at(&[road(1.0, 4.0)], 5.5, 10.0) {
            assert_eq!(k, !(-4.5..4.5).contains(&y), "{y}");
        }
        // (9 m apart: each has its width, and the roof keeps its edge)
        for (y, k) in run_at(&[road(-1.0, 4.0)], 4.0, 10.0) {
            assert_eq!(k, (y + 1.0).abs() > 4.5, "{y}");
        }
    }

    /// over_line's plain answer: every point against every segment.
    fn plain_over(mask: &mut [bool], e: &[f64], n: &[f64], xy: &[[f64; 2]], hw: f64, keep_in: f64) {
        let mut sj = vec![0.0f64; xy.len()];
        for j in 1..xy.len() {
            let (dx, dy) = (xy[j][0] - xy[j - 1][0], xy[j][1] - xy[j - 1][1]);
            sj[j] = sj[j - 1] + (dx * dx + dy * dy).max(1e-12).sqrt();
        }
        for i in 0..e.len() {
            for j in 1..xy.len() {
                let (a, b) = (xy[j - 1], xy[j]);
                let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
                let l2 = (dx * dx + dy * dy).max(1e-12);
                let boxed = e[i] >= a[0].min(b[0]) - hw && e[i] <= a[0].max(b[0]) + hw
                    && n[i] >= a[1].min(b[1]) - hw && n[i] <= a[1].max(b[1]) + hw;
                let t = ((e[i] - a[0]) * dx + (n[i] - a[1]) * dy) / l2;
                let s = sj[j - 1] + t * l2.sqrt();
                let off = ((e[i] - a[0]) * dy - (n[i] - a[1]) * dx).abs() / l2.sqrt();
                mask[i] |= boxed && t > 0.0 && t < 1.0 && s > keep_in && s < sj[xy.len() - 1] - keep_in && off <= hw;
            }
        }
    }

    /// floor_under's plain answer: every point against every segment (the kernel up to earthfast 710).
    fn plain_floor(floor: &mut [f64], foot: &mut [[f64; 2]], e: &[f64], n: &[f64], l: &[[f64; 3]], hw: f64) {
        for i in 0..e.len() {
            let mut b = (f64::INFINITY, 0.0, [0.0; 2]);
            for k in 1..l.len() {
                let (a, d) = (l[k - 1], [l[k][0] - l[k - 1][0], l[k][1] - l[k - 1][1]]);
                let l2 = (d[0] * d[0] + d[1] * d[1]).max(1e-12);
                if !(e[i] >= a[0].min(a[0] + d[0]) - hw && e[i] <= a[0].max(a[0] + d[0]) + hw) {
                    continue;
                }
                let u = ((e[i] - a[0]) * d[0] + (n[i] - a[1]) * d[1]) / l2;
                if k == 1 && u < 0.0 || k + 1 == l.len() && u > 1.0 {
                    continue;
                }
                let u = u.clamp(0.0, 1.0);
                let (x, y) = (e[i] - a[0] - u * d[0], n[i] - a[1] - u * d[1]);
                let q = x * x + y * y;
                if q <= hw * hw && q < b.0 {
                    b = (q, a[2] + u * (l[k][2] - a[2]), [a[0] + u * d[0], a[1] + u * d[1]]);
                }
            }
            if b.0.is_finite() && (floor[i] == f64::NEG_INFINITY || b.1 < floor[i]) {
                (floor[i], foot[i]) = (b.1, b.2);
            }
        }
    }

    #[test]
    fn the_binned_answers_are_the_plain_ones() {
        let mut seed = 7u64;
        let mut rnd = || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 33) as f64 / (1u64 << 31) as f64
        };
        let (mut hits, mut floors) = (0, 0);
        for round in 0..60 {
            // a terrain block's rows (turned a little), a road's samples in no order, points all in one place; on and
            // beside the bins' and boxes' edges by whole metres; some not finite
            let (at, turn) = ([-9000.0, 3500.0], if round % 2 == 0 { 0.0 } else { 0.013 });
            let mut p: Vec<[f64; 2]> = match round % 3 {
                0 => (0..80 * 80).map(|k| { let (c, r) = ((k % 80) as f64, (k / 80) as f64); [at[0] + c - turn * r, at[1] + r + turn * c] }).collect(),
                1 => (0..3000).map(|_| [at[0] + 90.0 * rnd() - 5.0, at[1] + 90.0 * rnd() - 5.0]).collect(),
                _ => vec![[at[0] + 40.0, at[1] + 40.0]; 5],
            };
            p.extend([[f64::NAN, at[1]], [at[0], f64::NAN], [f64::INFINITY, at[1]], [at[0], f64::NEG_INFINITY]]);
            let (e, n): (Vec<f64>, Vec<f64>) = p.iter().map(|q| (q[0], q[1])).unzip();
            let (mut mask, mut floor, mut foot) = (vec![false; p.len()], vec![f64::NEG_INFINITY; p.len()], vec![[0.0; 2]; p.len()]);
            let (mut mask2, mut floor2, mut foot2) = (mask.clone(), floor.clone(), foot.clone());
            for tunnel in 0..6 {
                // (through the block, one corner of it, or past it; vertices on whole metres, one twice; one point alone)
                let far = if tunnel == 5 { 4000.0 } else { 0.0 };
                let mut q = [at[0] + far + (120.0 * rnd()).floor() - 20.0, at[1] + (120.0 * rnd()).floor() - 20.0, 3.0];
                let d = [(9.0 * rnd()).floor() - 4.0, (9.0 * rnd()).floor() - 4.0];
                let mut l = vec![q];
                for k in 0..(if tunnel == 4 { 0 } else { 25 }) {
                    if k != 7 {
                        q = [q[0] + d[0] + (3.0 * rnd()).floor() - 1.0, q[1] + d[1] + (3.0 * rnd()).floor() - 1.0, q[2] + rnd() - 0.5];
                    }
                    l.push(q);
                }
                let xy: Vec<[f64; 2]> = l.iter().map(|q| [q[0], q[1]]).collect();
                let (hw, keep_in) = ([5.0, 10.1, 12.0][tunnel % 3], [0.0, 3.0][tunnel % 2]);
                over_line(&mut mask, &e, &n, &xy, hw, keep_in);
                plain_over(&mut mask2, &e, &n, &xy, hw, keep_in);
                assert_eq!(mask, mask2, "round {round} tunnel {tunnel}");
                floor_under(&mut floor, &mut foot, &e, &n, &l, hw);
                plain_floor(&mut floor2, &mut foot2, &e, &n, &l, hw);
                let bits = |f: &[f64], g: &[[f64; 2]]| f.iter().zip(g).map(|(a, b)| [a.to_bits(), b[0].to_bits(), b[1].to_bits()]).collect::<Vec<_>>();
                assert_eq!(bits(&floor, &foot), bits(&floor2, &foot2), "round {round} tunnel {tunnel}");
            }
            hits += mask.iter().filter(|&&m| m).count();
            floors += floor.iter().filter(|f| f.is_finite()).count();
        }
        assert!(hits > 10000 && floors > 10000, "{hits} {floors}");
    }
}

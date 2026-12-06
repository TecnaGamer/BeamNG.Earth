//! The building mesher: walls floor by floor (one quad per wall per floor, a band of a texture sheet
//! over a whole number of bays), flat lids and parapets, the setback penthouse, cornices, balconies and the rooftop box.
//! Pitched roofs are in `roof.rs`. Same float operations in the same order as the Python engine it was ported from.
use super::roof::{boxlike, roof_tan};
use super::sink::{Sink, Uv, P3};
use crate::citypack::geom::{self, P};
use crate::citypack::hash::{h01, Key};
use crate::citypack::model::{Design, Look};
use crate::citypack::pick::floor_variants;
use crate::citypack::shape;
use crate::citypack::tables::Atlas;

pub const LODS: [&str; 3] = ["full", "lite", "collision"];
pub const FRONT_COS: f64 = 0.5; // cos 60 deg: edges facing within this of the front edge's direction are facades
pub const SETBACK_COS: f64 = 0.7; // a penthouse edge within ~45 deg of a facade edge's direction is a facade
pub const SHORT_WALL_M: f64 = 1.5; // walls shorter than this are plain wall
pub const SOFFIT_DROP_M: f64 = 0.03; // m the eaves' underside sits under the roof plane
pub const SETBACK_M: f64 = 2.5; // m the set-back top floor stands in from the walls
pub const SETBACK_MIN_M2: f64 = 16.0; // smaller insets: no setback
pub const TERRACE_PARAPET_M: f64 = 1.1; // m: the parapet round a setback's terrace at most
pub const PARAPET_T: f64 = 0.2; // m thickness of a parapet
pub const BALCONY_SLAB_M: f64 = 0.18;
pub const BALCONY_FRONT_M: f64 = 0.25;
pub const BALCONY_CHEEK_M: f64 = 1.0;
pub const BALCONY_MIN_WALL_M: f64 = 3.0;
pub const ROOFTOP_MIN_FLOORS: i64 = 6;
pub const BAY_OFFSET: bool = true;

const UV0: Uv = (0.0, 0.0);

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Plain,
    Facade,
    Side,
}

#[derive(Clone, Copy, PartialEq)]
enum Role {
    Ground,
    Upper,
    Top,
}

/// (z0, z1, role, floor)
type Level = (f64, f64, Role, usize);

fn some(s: &Option<String>) -> Option<&str> {
    s.as_deref().filter(|s| !s.is_empty())
}

/// The bands a Design asks for: `many` when it starts with `first`, else (first,) alone, () for no band.
fn variants(first: Option<&str>, many: Option<&[String]>) -> Vec<String> {
    match first {
        None | Some("") => vec![],
        Some(f) => match many {
            Some(m) if !m.is_empty() && m[0] == f => m.to_vec(),
            _ => vec![f.to_string()],
        },
    }
}

/// A planar convex face wound to face `out`.
pub(crate) fn face(s: &mut Sink, pts: &[P3], uvs: &[Uv], look: &Look, out: P3) {
    let ((ax, ay, az), (bx, by, bz), (cx, cy, cz)) = (pts[0], pts[1], pts[2]);
    let (ux, uy, uz, vx, vy, vz) = (bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az);
    let (mut p, mut u) = (pts.to_vec(), uvs.to_vec());
    if (uy * vz - uz * vy) * out.0 + (uz * vx - ux * vz) * out.1 + (ux * vy - uy * vx) * out.2 < 0.0 {
        p.reverse();
        u.reverse();
    }
    if p.len() == 4 {
        s.quad(p[0], p[1], p[2], p[3], u[0], u[1], u[2], u[3], look);
    } else {
        for j in 1..p.len() - 1 {
            s.tri(p[0], p[j], p[j + 1], u[0], u[j], u[j + 1], look);
        }
    }
}

/// The passed ring's edges as (midpoint, outward normal) or None (zero length), its own winding read.
fn orig_edges(q: &[P]) -> Vec<Option<(f64, f64, P)>> {
    let n = q.len();
    if n < 2 {
        return vec![];
    }
    let ccw = geom::area(q) >= 0.0;
    (0..n)
        .map(|i| {
            let (a, b) = (q[i], q[(i + 1) % n]);
            let (dx, dy) = (b.0 - a.0, b.1 - a.1);
            let l = geom::hypot(dx, dy);
            if !(l > 1e-9) || !l.is_finite() {
                return None;
            }
            let nrm = if ccw { (dy / l, -dx / l) } else { (-dy / l, dx / l) };
            Some(((a.0 + b.0) / 2.0, (a.1 + b.1) / 2.0, nrm))
        })
        .collect()
}

pub(crate) struct Draw<'a> {
    pub(crate) s: &'a mut Sink,
    pub(crate) d: &'a Design,
    pub(crate) at: &'a Atlas,
    pub(crate) full: bool,
    pub(crate) base: f64,
    bottom: f64,
    tint: [f64; 3],
    pub(crate) wall: Look,
    pub(crate) wall_m: (f64, f64),
    floors: i64,
    gh: f64,
    fh: f64,
    ups: Vec<String>,
    sides: Vec<String>,
    up_of: Vec<usize>,
    side_of: Vec<usize>,
    offset: bool,
}

impl<'a> Draw<'a> {
    fn new(s: &'a mut Sink, d: &'a Design, at: &'a Atlas, base_z: f64, bottom_z: f64, lod: &str) -> Draw<'a> {
        let floors = d.floors.max(1);
        let ups = variants(Some(d.upper_band.as_str()), Some(&d.upper_bands));
        let sides = variants(some(&d.side_band), d.side_bands.as_deref());
        let up_of = floor_variants(d.seed, ups.len(), floors as usize, "floor", 1);
        let side_of = floor_variants(d.seed, sides.len(), floors as usize, "side floor", 0);
        Draw {
            s,
            d,
            at,
            full: lod == "full",
            base: base_z,
            bottom: bottom_z.min(base_z),
            tint: d.extras.tint.unwrap_or(d.wall.1),
            wall: d.wall.clone(),
            wall_m: at.tile_m(&d.wall.0),
            floors,
            gh: d.ground_h,
            fh: d.floor_h,
            ups,
            sides,
            up_of,
            side_of,
            offset: BAY_OFFSET && !d.upper_bands.is_empty(),
        }
    }

    // ------------------------------------------------------------------ walls

    #[allow(clippy::too_many_arguments)]
    fn plain(&mut self, a: P, b: P, l: f64, s0: f64, z0: f64, z1: f64) {
        if z1 - z0 < 1e-3 {
            return;
        }
        let (mu, mv) = self.wall_m;
        let (vb, vt) = ((z0 - self.base) / mv, (z1 - self.base) / mv);
        self.s.quad(
            (a.0, a.1, z0), (b.0, b.1, z0), (b.0, b.1, z1), (a.0, a.1, z1),
            (s0 / mu, vb), ((s0 + l) / mu, vb), ((s0 + l) / mu, vt), (s0 / mu, vt), &self.wall,
        );
    }

    /// One quad of band `name` (a whole number of bays, from bay int(h * bays) on when the offset is on), or of tile
    /// material "@name" (whole repeats).
    #[allow(clippy::too_many_arguments)]
    fn banded(&mut self, a: P, b: P, l: f64, z0: f64, z1: f64, name: &str, h: f64) {
        if let Some(mat) = name.strip_prefix('@') {
            let (mu, mv) = self.at.tile_m(mat);
            let (nu, nv) = ((l / mu).round_ties_even().max(1.0), ((z1 - z0) / mv).round_ties_even().max(1.0));
            let look = Look(mat.to_string(), self.tint);
            self.s.quad((a.0, a.1, z0), (b.0, b.1, z0), (b.0, b.1, z1), (a.0, a.1, z1), (0.0, 0.0), (nu, 0.0), (nu, nv), (0.0, nv), &look);
            return;
        }
        let bd = self.at.band(name);
        let n = (l / bd.bay_m()).round_ties_even().max(1.0);
        let k = if self.offset { ((h * bd.bays as f64) as i64).min(bd.bays - 1) } else { 0 };
        let (u0, u1) = (k as f64 / bd.bays as f64, (k as f64 + n) / bd.bays as f64);
        let (vb, vt) = bd.v();
        let look = Look(bd.material.clone(), self.tint);
        self.s.quad((a.0, a.1, z0), (b.0, b.1, z0), (b.0, b.1, z1), (a.0, a.1, z1), (u0, vb), (u1, vb), (u1, vt), (u0, vt), &look);
    }

    /// levels: (z0, z1, role, floor); edge: the wall's key in the bay offset hash.
    #[allow(clippy::too_many_arguments)]
    fn wall_edge(&mut self, a: P, b: P, l: f64, s0: f64, kind: Kind, levels: &[Level], z_lo: f64, z_top: f64, z_par: f64, edge: &[Key]) {
        if kind == Kind::Plain {
            self.plain(a, b, l, s0, z_lo, z_par);
            return;
        }
        let d = self.d;
        let sd = d.seed;
        let keyed = |first: &str| -> f64 {
            let mut k = vec![Key::S(first)];
            k.extend_from_slice(edge);
            h01(sd, &k)
        };
        let hb = if self.offset { keyed("bay") } else { 0.0 };
        let (names, hs): (Vec<String>, Vec<f64>) = if kind == Kind::Facade {
            levels
                .iter()
                .map(|&(_, _, r, f)| {
                    let up = || self.ups[self.up_of[f]].clone();
                    let nm = match r {
                        Role::Ground => d.ground_band.clone(),
                        Role::Upper => up(),
                        Role::Top => some(&d.top_band).map(str::to_string).unwrap_or_else(up),
                    };
                    let h = if r == Role::Ground && self.offset { keyed("bay ground") } else { hb };
                    (nm, h)
                })
                .unzip()
        } else {
            levels.iter().map(|&(_, _, _, f)| (self.sides[self.side_of[f]].clone(), hb)).unzip()
        };
        self.plain(a, b, l, s0, z_lo, levels[0].0);
        let mut i = 0;
        while i < levels.len() {
            let (z0, mut z1) = (levels[i].0, levels[i].1);
            let (nm, h) = (&names[i], hs[i]);
            if nm.starts_with('@') {
                // a tile: one quad over the consecutive floors of it
                while i + 1 < levels.len() && names[i + 1] == *nm {
                    i += 1;
                    z1 = levels[i].1;
                }
            }
            self.banded(a, b, l, z0, z1, nm, h);
            i += 1;
        }
        self.plain(a, b, l, s0, z_top, z_par);
    }

    fn kinds(&self, p: &[P], facade: &[bool]) -> Vec<Kind> {
        let cont = self.d.extras.continuous;
        let n = p.len();
        (0..n)
            .map(|j| {
                let l = geom::edge_frame(p[j], p[(j + 1) % n]).0;
                if l < SHORT_WALL_M {
                    Kind::Plain
                } else if facade[j] {
                    Kind::Facade
                } else if cont || self.sides.is_empty() {
                    Kind::Plain
                } else {
                    Kind::Side
                }
            })
            .collect()
    }

    #[allow(clippy::too_many_arguments)]
    fn body(&mut self, p: &[P], kinds: &[Kind], levels: &[Level], z_lo: f64, z_top: f64, z_par: f64, ring_key: Option<&str>) {
        let n = p.len();
        let mut s0 = 0.0;
        for j in 0..n {
            let (a, b) = (p[j], p[(j + 1) % n]);
            let l = geom::edge_frame(a, b).0;
            let edge: Vec<Key> = ring_key.map(Key::S).into_iter().chain([Key::I(j as i64)]).collect();
            self.wall_edge(a, b, l, s0, kinds[j], levels, z_lo, z_top, z_par, &edge);
            s0 += l;
        }
    }

    // ------------------------------------------------------------------ flat roofs

    fn lid(&mut self, p: &[P], z: f64) {
        let look = self.d.roof_look.clone();
        let (mu, mv) = self.at.tile_m(&look.0);
        let pts: Vec<P3> = p.iter().map(|q| (q.0, q.1, z)).collect();
        let uvs: Vec<Uv> = p.iter().map(|q| (q.0 / mu, q.1 / mv)).collect();
        self.s.poly(&pts, &uvs, &look);
    }

    /// The parapet's inner faces (PARAPET_T in from the walls) and its cap.
    fn parapet_inside(&mut self, p: &[P], z0: f64, z1: f64) {
        if z1 - z0 < 1e-3 {
            return;
        }
        let q = geom::offset(p, -PARAPET_T);
        let (mu, mv) = self.wall_m;
        let n = p.len();
        let (vb, vt) = ((z0 - self.base) / mv, (z1 - self.base) / mv);
        let w = self.wall.clone();
        for j in 0..n {
            let (a, b, ia, ib) = (p[j], p[(j + 1) % n], q[j], q[(j + 1) % n]);
            let l = geom::edge_frame(ia, ib).0;
            if l < 1e-3 {
                continue;
            }
            self.s.quad((ib.0, ib.1, z0), (ia.0, ia.1, z0), (ia.0, ia.1, z1), (ib.0, ib.1, z1), (0.0, vb), (l / mu, vb), (l / mu, vt), (0.0, vt), &w);
            let lo = geom::edge_frame(a, b).0;
            self.s.quad(
                (ia.0, ia.1, z1), (a.0, a.1, z1), (b.0, b.1, z1), (ib.0, ib.1, z1),
                (0.0, 0.0), (0.0, PARAPET_T / mv), (lo / mu, PARAPET_T / mv), (l / mu, 0.0), &w,
            );
        }
    }

    /// A lift overrun / water tank on a tall flat roof: placed and sized by hash, kept inside the roof.
    fn rooftop_box(&mut self, p: &[P], z: f64) {
        let sd = self.d.seed;
        let (c, u, hl, hw) = geom::oriented_box(p);
        let v = (-u.1, u.0);
        let hk = |k: &str| h01(sd, &[Key::S(k)]);
        let hx = 1.1 + 0.8 * hk("rooftop hx");
        let hy = 1.3 + 0.9 * hk("rooftop hy");
        let hz = 2.3 + 1.2 * hk("rooftop h");
        let (fx, fy) = ((hk("rooftop x") - 0.5) * 0.8, (hk("rooftop y") - 0.5) * 0.8);
        let room = shape::rooftop_room(p, PARAPET_T + 0.4);
        if room.is_empty() {
            return;
        }
        for (cx, cy) in [(c.0 + u.0 * fx * hl + v.0 * fy * hw, c.1 + u.1 * fx * hl + v.1 * fy * hw), c] {
            let k: Vec<P> = [(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)]
                .iter()
                .map(|&(sx, sy)| (cx + u.0 * sx * hx + v.0 * sy * hy, cy + u.1 * sx * hx + v.1 * sy * hy))
                .collect();
            if shape::contains_quad(&room, &k) {
                let w = self.wall.clone();
                self.cube(&k, z - 0.05, z + hz, &w);
                return;
            }
        }
    }

    /// Four sides and a top on the counter-clockwise quad k.
    fn cube(&mut self, k: &[P], z0: f64, z1: f64, look: &Look) {
        let (mu, mv) = self.at.tile_m(&look.0);
        for i in 0..4 {
            let (a, b) = (k[i], k[(i + 1) % 4]);
            let l = geom::edge_frame(a, b).0;
            self.s.quad(
                (a.0, a.1, z0), (b.0, b.1, z0), (b.0, b.1, z1), (a.0, a.1, z1),
                (0.0, 0.0), (l / mu, 0.0), (l / mu, (z1 - z0) / mv), (0.0, (z1 - z0) / mv), look,
            );
        }
        let t = |i: usize| (k[i].0 / mu, k[i].1 / mv);
        let p = |i: usize| (k[i].0, k[i].1, z1);
        self.s.quad(p(0), p(1), p(2), p(3), t(0), t(1), t(2), t(3), look);
    }

    // ------------------------------------------------------------------ details

    /// A projecting moulding o m out along the facade edges from z0 to z1: front, top, underside, end caps.
    fn strip(&mut self, p: &[P], facade: &[bool], z0: f64, z1: f64, o: f64, look: &Look) {
        let n = p.len();
        let mu = self.at.tile_m(&look.0).0;
        let fr: Vec<(f64, P, P)> = (0..n).map(|j| geom::edge_frame(p[j], p[(j + 1) % n])).collect();
        for j in 0..n {
            if !facade[j] {
                continue;
            }
            let (l, dj, nj) = fr[j];
            if l < 0.3 {
                continue;
            }
            let (a, b) = (p[j], p[(j + 1) % n]);
            let (jp, jn) = ((j + n - 1) % n, (j + 1) % n);
            let join_a = facade[jp] && fr[jp].0 >= 0.3;
            let join_b = facade[jn] && fr[jn].0 >= 0.3;
            let ma = if join_a { geom::miter(fr[jp].2, nj, geom::MITER_LIMIT) } else { nj };
            let mb = if join_b { geom::miter(nj, fr[jn].2, geom::MITER_LIMIT) } else { nj };
            let aa = (a.0 + ma.0 * o, a.1 + ma.1 * o);
            let bb = (b.0 + mb.0 * o, b.1 + mb.1 * o);
            let lf = geom::hypot(bb.0 - aa.0, bb.1 - aa.1);
            let (ua, ub) = (0.0, lf / mu);
            self.s.quad((aa.0, aa.1, z0), (bb.0, bb.1, z0), (bb.0, bb.1, z1), (aa.0, aa.1, z1), (ua, 0.0), (ub, 0.0), (ub, 1.0), (ua, 1.0), look);
            self.s.quad((a.0, a.1, z1), (aa.0, aa.1, z1), (bb.0, bb.1, z1), (b.0, b.1, z1), (ua, 0.9), (ua, 1.0), (ub, 1.0), (ub, 0.9), look);
            self.s.quad((a.0, a.1, z0), (b.0, b.1, z0), (bb.0, bb.1, z0), (aa.0, aa.1, z0), (ua, 0.0), (ub, 0.0), (ub, 0.1), (ua, 0.1), look);
            let cap_uv = [(0.0, 0.0), (0.1, 0.0), (0.1, 1.0), (0.0, 1.0)];
            if !join_a {
                face(self.s, &[(a.0, a.1, z0), (aa.0, aa.1, z0), (aa.0, aa.1, z1), (a.0, a.1, z1)], &cap_uv, look, (-dj.0, -dj.1, 0.0));
            }
            if !join_b {
                face(self.s, &[(b.0, b.1, z0), (bb.0, bb.1, z0), (bb.0, bb.1, z1), (b.0, b.1, z1)], &cap_uv, look, (dj.0, dj.1, 0.0));
            }
        }
    }

    /// A slab, a low front and two side cheeks per facade wall per floor level in zs.
    fn balconies(&mut self, p: &[P], facade: &[bool], zs: &[f64]) {
        let dd = self.d.balcony;
        let n = p.len();
        let fr: Vec<(f64, P, P)> = (0..n).map(|j| geom::edge_frame(p[j], p[(j + 1) % n])).collect();
        let (mu, mv) = self.wall_m;
        let look = self.wall.clone();
        // concave corner at this end: keep clear of the other wall's balconies
        let inset = |kp: P, kn: P| if kp.0 * kn.1 - kp.1 * kn.0 > 0.0 { 0.3 } else { dd + 0.3 };
        for j in 0..n {
            let (l, dj, nj) = fr[j];
            if !facade[j] || l < BALCONY_MIN_WALL_M {
                continue;
            }
            let a = p[j];
            let s0 = inset(fr[(j + n - 1) % n].1, dj);
            let s1 = l - inset(dj, fr[(j + 1) % n].1);
            if s1 - s0 < 2.0 {
                continue;
            }
            let p0 = (a.0 + dj.0 * s0, a.1 + dj.1 * s0);
            let p1 = (a.0 + dj.0 * s1, a.1 + dj.1 * s1);
            let q0 = (p0.0 + nj.0 * dd, p0.1 + nj.1 * dd);
            let q1 = (p1.0 + nj.0 * dd, p1.1 + nj.1 * dd);
            let w = (s1 - s0) / mu;
            for &z in zs {
                let (zt, zb) = (z, z - BALCONY_SLAB_M);
                let (zf, zc) = (zt + BALCONY_FRONT_M, zt + BALCONY_CHEEK_M);
                self.s.quad((p0.0, p0.1, zt), (q0.0, q0.1, zt), (q1.0, q1.1, zt), (p1.0, p1.1, zt), (0.0, 0.0), (0.0, dd / mv), (w, dd / mv), (w, 0.0), &look);
                self.s.quad((p0.0, p0.1, zb), (p1.0, p1.1, zb), (q1.0, q1.1, zb), (q0.0, q0.1, zb), (0.0, 0.0), (w, 0.0), (w, dd / mv), (0.0, dd / mv), &look);
                self.s.quad(
                    (q0.0, q0.1, zb), (q1.0, q1.1, zb), (q1.0, q1.1, zf), (q0.0, q0.1, zf),
                    (0.0, 0.0), (w, 0.0), (w, (zf - zb) / mv), (0.0, (zf - zb) / mv), &look,
                );
                let cu = [(0.0, 0.0), (dd / mu, 0.0), (dd / mu, (zc - zb) / mv), (0.0, (zc - zb) / mv)];
                for (pp, qq) in [(p0, q0), (p1, q1)] {
                    let pts = [(pp.0, pp.1, zb), (qq.0, qq.1, zb), (qq.0, qq.1, zc), (pp.0, pp.1, zc)];
                    face(self.s, &pts, &cu, &look, (dj.0, dj.1, 0.0));
                    face(self.s, &pts, &cu, &look, (-dj.0, -dj.1, 0.0));
                }
            }
        }
    }
}

/// Which edges of p are facades, and the front (main entrance) edge.
fn facade_mask(ring_in: &[P], p: &[P], d: &Design, boxed: bool) -> (Vec<bool>, usize) {
    let n = p.len();
    let fr: Vec<(f64, P, P)> = (0..n).map(|j| geom::edge_frame(p[j], p[(j + 1) % n])).collect();
    let orig = orig_edges(ring_in);
    let mapped = |k: Option<i64>| -> Option<usize> {
        let k = k?;
        if k < 0 || k as usize >= orig.len() {
            return None;
        }
        let (mx, my, nrm) = orig[k as usize]?;
        let (mut best, mut bj): (Option<f64>, Option<usize>) = (None, None);
        for j in 0..n {
            let dot = nrm.0 * fr[j].2 .0 + nrm.1 * fr[j].2 .1;
            let score = if boxed { -dot } else { geom::seg_dist((mx, my), p[j], p[(j + 1) % n]) + 2.0 * (1.0 - dot) };
            if best.map_or(true, |b| score < b - 1e-12) {
                best = Some(score);
                bj = Some(j);
            }
        }
        bj
    };
    let mut front = mapped(d.front);
    if let Some(fronts) = d.extras.fronts.as_ref().filter(|f| !f.is_empty()) {
        let mut js: Vec<usize> = fronts.iter().filter_map(|&k| mapped(Some(k))).collect();
        js.sort_unstable();
        js.dedup();
        if !js.is_empty() {
            let mask: Vec<bool> = (0..n).map(|j| js.contains(&j)).collect();
            if front.map_or(true, |f| !mask[f]) {
                // max() keeps the first of equal lengths, in sorted order
                let mut f = js[0];
                for &j in &js[1..] {
                    if fr[j].0 > fr[f].0 {
                        f = j;
                    }
                }
                front = Some(f);
            }
            return (mask, front.unwrap());
        }
    }
    let front = front.unwrap_or_else(|| {
        let mut f = 0;
        for j in 1..n {
            if fr[j].0 > fr[f].0 {
                f = j;
            }
        }
        f
    });
    let fnrm = fr[front].2;
    ((0..n).map(|j| fr[j].2 .0 * fnrm.0 + fr[j].2 .1 * fnrm.1 >= FRONT_COS).collect(), front)
}

/// Draw one building into the sink. ring: footprint, metres; base_z: the ground floor's level; bottom_z: where the walls
/// start; lod: "full", "lite" (no small boxes) or "collision" (a quad per wall and a flat lid). An undrawable
/// ring draws nothing. shortcut: signs (`extras["signs"]`) are not ported, the fixtures have none.
pub fn draw(sink: &mut Sink, at: &Atlas, ring: &[P], d: &Design, base_z: f64, bottom_z: f64, lod: &str) {
    assert!(LODS.contains(&lod), "lod must be one of {LODS:?}, not {lod:?}");
    let Some(mut p) = geom::clean(ring) else { return };
    let mut g = Draw::new(sink, d, at, base_z, bottom_z, lod);
    let roof = if (d.roof == "gabled" || d.roof == "hipped") && boxlike(&p) { d.roof.as_str() } else { "flat" };
    let flat = roof == "flat";
    let mut bx = None;
    if !flat {
        let b = geom::oriented_box(&p);
        p = geom::box_ring(b.0, b.1, b.2, b.3);
        bx = Some(b);
    }
    let z_roof = g.base + g.gh + (g.floors - 1) as f64 * g.fh;

    if lod == "collision" {
        let n = p.len();
        let w = g.wall.clone();
        for j in 0..n {
            let (a, b) = (p[j], p[(j + 1) % n]);
            g.s.quad((a.0, a.1, g.bottom), (b.0, b.1, g.bottom), (b.0, b.1, z_roof), (a.0, a.1, z_roof), UV0, UV0, UV0, UV0, &w);
        }
        let pts: Vec<P3> = p.iter().map(|q| (q.0, q.1, z_roof)).collect();
        g.s.poly(&pts, &vec![UV0; n], &w);
        return;
    }

    let (mut facade, front) = facade_mask(ring, &p, d, bx.is_some());
    let cont = d.extras.continuous;
    if let Some((c, u, hl, hw)) = bx {
        if cont && front % 2 == 1 {
            // a continuous row: the ridge along the street (eaves to the street, the gables on the party walls)
            let b = (c, (-u.1, u.0), hw, hl);
            p = geom::box_ring(b.0, b.1, b.2, b.3);
            bx = Some(b);
            facade = facade_mask(ring, &p, d, true).0;
        }
    }
    let kinds = g.kinds(&p, &facade);
    let pent = if d.setback_top != 0 && flat && g.floors >= 2 { shape::setback_ring(&p, SETBACK_M, SETBACK_MIN_M2) } else { None };
    let nb = g.floors - pent.is_some() as i64;
    let mut levels: Vec<Level> = vec![(g.base, g.base + g.gh, Role::Ground, 0)];
    for k in 1..nb {
        let z0 = g.base + g.gh + (k - 1) as f64 * g.fh;
        let role = if k == g.floors - 1 && some(&d.top_band).is_some() { Role::Top } else { Role::Upper };
        levels.push((z0, z0 + g.fh, role, k as usize));
    }
    let z_main = levels[levels.len() - 1].1;
    let parapet = if flat { d.parapet.max(0.0) } else { 0.0 };
    let rim = if pent.is_some() { parapet.min(TERRACE_PARAPET_M) } else { parapet };
    g.body(&p, &kinds, &levels, g.bottom, z_main, z_main + rim, None);

    if flat {
        g.lid(&p, z_main);
        if g.full {
            g.parapet_inside(&p, z_main, z_main + rim);
        }
    } else {
        let (c, u, hl, hw) = bx.unwrap();
        g.pitched(c, u, hl, hw, z_main, roof, !cont);
    }

    let (mut top_ring, mut z_top) = (p.clone(), z_main);
    if let Some(pent) = pent {
        let n = p.len();
        let fns: Vec<P> = (0..n).filter(|&j| facade[j]).map(|j| geom::edge_frame(p[j], p[(j + 1) % n]).2).collect();
        let m = pent.len();
        let pf: Vec<bool> = (0..m)
            .map(|j| {
                let nj = geom::edge_frame(pent[j], pent[(j + 1) % m]).2;
                fns.iter().any(|f| nj.0 * f.0 + nj.1 * f.1 >= SETBACK_COS)
            })
            .collect();
        let z1 = z_main + g.fh;
        let pk = g.kinds(&pent, &pf);
        g.body(&pent, &pk, &[(z_main, z1, Role::Top, (g.floors - 1) as usize)], z_main, z1, z1 + parapet, Some("setback"));
        g.lid(&pent, z1);
        if g.full {
            g.parapet_inside(&pent, z1, z1 + parapet);
        }
        top_ring = pent;
        z_top = z1;
    }

    if !g.full {
        return;
    }
    let trim = d.trim.clone();
    if d.cornice > 0.0 {
        let o = d.cornice;
        let h = (o * 0.8).min(0.5).max(0.2);
        let mut z1 = z_main;
        if !flat {
            // under the eaves: clear of the roof plane over it
            z1 = z_main - o * roof_tan(d, bx.unwrap().3) - 0.02;
        }
        g.strip(&p, &facade, z1 - h, z1, o, &trim);
        if some(&d.top_band).is_some() && g.floors >= 2 {
            let zs = g.base + g.gh;
            g.strip(&p, &facade, zs - 0.06, zs + 0.14, (o * 0.35).max(0.08), &trim);
        }
    }
    if d.balcony > 0.0 && nb >= 2 {
        let zs: Vec<f64> = levels[1..].iter().map(|lv| lv.0).collect();
        g.balconies(&p, &facade, &zs);
    }
    if flat && g.floors >= ROOFTOP_MIN_FLOORS {
        g.rooftop_box(&top_ring, z_top);
    }
}

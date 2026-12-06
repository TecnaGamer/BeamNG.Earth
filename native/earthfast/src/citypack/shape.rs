//! The three polygon operations of the mesher as GEOS (shapely) does them (the repair of a ring, the rooftop box's
//! room and the setback storey's ring):
//!   * `make_valid_largest`  = `max(make_valid(Polygon(p)) polygons, key=area)`
//!   * `inset`               = `Polygon(p).buffer(-d, join_style="mitre", mitre_limit=..)`
//!   * `contains_quad`       = `room.contains(Polygon(k))`
//! Rings come in shapely's order, without the closing point: a rebuilt shell clockwise, a hole counter-clockwise, each
//! starting where GEOS starts it (a ring GEOS leaves alone, `make_valid` of a valid ring, keeps the input's order).
use crate::dm::Dm;
use crate::citypack::arrange::Arrangement;
use crate::citypack::geom::{area, hypot, P};

/// The ring turned around, keeping its first vertex first.
fn flip(r: Vec<P>) -> Vec<P> {
    let mut out = Vec::with_capacity(r.len());
    out.push(r[0]);
    out.extend(r[1..].iter().rev());
    out
}

#[derive(Clone, Debug, PartialEq)]
pub struct Poly {
    pub ext: Vec<P>,
    pub holes: Vec<Vec<P>>,
}

impl Poly {
    /// Area with the holes taken out (shapely `Polygon.area`).
    pub fn area(&self) -> f64 {
        area(&self.ext).abs() - self.holes.iter().map(|h| area(h).abs()).sum::<f64>()
    }
}

fn point_in_ring(pt: P, ring: &[P]) -> bool {
    let n = ring.len();
    let mut inside = false;
    for i in 0..n {
        let (a, b) = (ring[i], ring[(i + 1) % n]);
        if (a.1 > pt.1) != (b.1 > pt.1) && pt.0 < a.0 + (pt.1 - a.1) / (b.1 - a.1) * (b.0 - a.0) {
            inside = !inside;
        }
    }
    inside
}

fn on_segment(pt: P, a: P, b: P) -> bool {
    let cr = (b.0 - a.0) * (pt.1 - a.1) - (b.1 - a.1) * (pt.0 - a.0);
    cr == 0.0 && pt.0 >= a.0.min(b.0) && pt.0 <= a.0.max(b.0) && pt.1 >= a.1.min(b.1) && pt.1 <= a.1.max(b.1)
}

fn on_ring(pt: P, ring: &[P]) -> bool {
    let n = ring.len();
    (0..n).any(|i| on_segment(pt, ring[i], ring[(i + 1) % n]))
}

/// Faces of `pts` assembled into polygons: shells with the holes that lie inside them.
fn polys_from_rings(rings: Vec<(Vec<P>, f64)>) -> Vec<Poly> {
    let mut polys: Vec<Poly> = Vec::new();
    let mut holes: Vec<Vec<P>> = Vec::new();
    for (r, a) in rings {
        if a > 0.0 {
            polys.push(Poly { ext: flip(r), holes: vec![] });
        } else if a < 0.0 {
            holes.push(flip(r));
        }
    }
    for h in holes {
        // a point of the hole's own boundary may touch the shell: test the midpoint of its first edge
        let m = ((h[0].0 + h[1].0) / 2.0, (h[0].1 + h[1].1) / 2.0);
        let best = polys
            .iter()
            .enumerate()
            .filter(|(_, p)| point_in_ring(m, &p.ext) || on_ring(m, &p.ext))
            .min_by(|a, b| area(&a.1.ext).abs().partial_cmp(&area(&b.1.ext).abs()).unwrap())
            .map(|(i, _)| i);
        if let Some(i) = best {
            polys[i].holes.push(h);
        }
    }
    polys
}

/// `make_valid(Polygon(p))`, the polygon of largest area (the first on a tie); the ring itself when it is valid.
/// None when nothing with an area is left.
pub fn make_valid_largest(p: &[P]) -> Option<Poly> {
    let g = Arrangement::new(p);
    if g.nodes.len() == p.len() && g.edge_count() == p.len() {
        return Some(Poly { ext: p.to_vec(), holes: vec![] });
    }
    let polys = polys_from_rings(g.rings(|w| w & 1 != 0));
    let mut best: Option<Poly> = None;
    for q in polys {
        if best.as_ref().map_or(true, |b| q.area() > b.area()) {
            best = Some(q);
        }
    }
    best
}

fn ang_norm(mut a: f64) -> f64 {
    use std::f64::consts::PI;
    while a > PI {
        a -= 2.0 * PI;
    }
    while a <= -PI {
        a += 2.0 * PI;
    }
    a
}

/// The raw offset curve GEOS builds for a counter-clockwise ring moved `d` inward (side LEFT), mitre joins limited to
/// `limit` times d (clipped, not bevelled: JTS `addLimitedMitreJoin`).
fn inset_curve(p: &[P], d: f64, limit: f64) -> Vec<P> {
    let n = p.len();
    let mut pts: Vec<P> = Vec::new();
    let min_vertex = d * 1e-6;
    let add = |pts: &mut Vec<P>, q: P| {
        if let Some(l) = pts.last() {
            if hypot(q.0 - l.0, q.1 - l.1) < min_vertex {
                return;
            }
        }
        pts.push(q);
    };
    let off = |a: P, b: P| -> (P, P) {
        let (dx, dy) = (b.0 - a.0, b.1 - a.1);
        let len = hypot(dx, dy);
        let (ux, uy) = (d * dx / len, d * dy / len);
        ((a.0 - uy, a.1 + ux), (b.0 - uy, b.1 + ux))
    };
    for i in 0..n {
        let (s0, s1, s2) = (p[(i + n - 1) % n], p[i], p[(i + 1) % n]);
        if s1 == s2 {
            continue;
        }
        let (o0, o1) = (off(s0, s1), off(s1, s2));
        let orient = (s1.0 - s0.0) * (s2.1 - s0.1) - (s1.1 - s0.1) * (s2.0 - s0.0);
        if orient == 0.0 {
            if (s1.0 - s0.0) * (s2.0 - s1.0) + (s1.1 - s0.1) * (s2.1 - s1.1) < 0.0 {
                add(&mut pts, o0.1);
                add(&mut pts, o1.0);
            }
        } else if orient < 0.0 {
            // outside turn (a reflex corner of the footprint): mitre join
            if hypot(o0.1 .0 - o1.0 .0, o0.1 .1 - o1.0 .1) < d * 1e-3 {
                let longer0 = hypot(s1.0 - s0.0, s1.1 - s0.1) > hypot(s2.0 - s1.0, s2.1 - s1.1);
                add(&mut pts, if longer0 { o0.1 } else { o1.0 });
                continue;
            }
            let (r, s) = ((o0.1 .0 - o0.0 .0, o0.1 .1 - o0.0 .1), (o1.1 .0 - o1.0 .0, o1.1 .1 - o1.0 .1));
            let den = r.0 * s.1 - r.1 * s.0;
            let mut within = false;
            if den != 0.0 {
                let t = ((o1.0 .0 - o0.0 .0) * s.1 - (o1.0 .1 - o0.0 .1) * s.0) / den;
                let ip = (o0.0 .0 + t * r.0, o0.0 .1 + t * r.1);
                if hypot(ip.0 - s1.0, ip.1 - s1.1) / d <= limit {
                    add(&mut pts, ip);
                    within = true;
                }
            }
            if !within {
                // limited mitre: the corner clipped square to the bisector at limit * d from the vertex
                let ang0 = (s0.1 - s1.1).datan2(s0.0 - s1.0);
                let a1 = ang0;
                let a2 = (s2.1 - s1.1).datan2(s2.0 - s1.0);
                let diff = ang_norm(a2 - a1);
                let half = diff / 2.0;
                let mid = ang_norm(ang0 + half);
                let mmid = ang_norm(mid + std::f64::consts::PI);
                let md = limit * d;
                let h = half.abs();
                let hl = d / h.dcos() - md * h.dtan(); // where the two offset lines cross the cut
                let bm = (s1.0 + md * mmid.dcos(), s1.1 + md * mmid.dsin());
                let (dx, dy) = (bm.0 - s1.0, bm.1 - s1.1);
                let len = hypot(dx, dy);
                let (ux, uy) = (hl * dx / len, hl * dy / len);
                let left = (bm.0 - uy, bm.1 + ux);
                let right = (bm.0 + uy, bm.1 - ux);
                add(&mut pts, left);
                add(&mut pts, right);
            }
        } else {
            // inside turn: the offset segments' intersection when they meet, else a loop through the corner
            match seg_intersection(o0.0, o0.1, o1.0, o1.1) {
                Some(ip) => add(&mut pts, ip),
                None => {
                    if hypot(o0.1 .0 - o1.0 .0, o0.1 .1 - o1.0 .1) < d * 1e-3 {
                        add(&mut pts, o0.1);
                    } else {
                        add(&mut pts, o0.1);
                        add(&mut pts, ((o0.1 .0 + s1.0) / 2.0, (o0.1 .1 + s1.1) / 2.0));
                        add(&mut pts, ((o1.0 .0 + s1.0) / 2.0, (o1.0 .1 + s1.1) / 2.0));
                        add(&mut pts, o1.0);
                    }
                }
            }
        }
    }
    pts
}

/// Intersection point of segments ab and cd, if they meet.
fn seg_intersection(a: P, b: P, c: P, d: P) -> Option<P> {
    let (r, s) = ((b.0 - a.0, b.1 - a.1), (d.0 - c.0, d.1 - c.1));
    let den = r.0 * s.1 - r.1 * s.0;
    if den == 0.0 {
        return None;
    }
    let t = ((c.0 - a.0) * s.1 - (c.1 - a.1) * s.0) / den;
    let u = ((c.0 - a.0) * r.1 - (c.1 - a.1) * r.0) / den;
    if (0.0..=1.0).contains(&t) && (0.0..=1.0).contains(&u) {
        Some((a.0 + t * r.0, a.1 + t * r.1))
    } else {
        None
    }
}

/// GEOS `isErodedCompletely` for a ring moved inward by d (the envelope test; the incircle test for a triangle).
fn eroded_completely(p: &[P], d: f64) -> bool {
    if p.len() < 3 {
        return true;
    }
    if p.len() == 3 {
        let (a, b, c) = (p[0], p[1], p[2]);
        let (la, lb, lc) = (hypot(b.0 - c.0, b.1 - c.1), hypot(a.0 - c.0, a.1 - c.1), hypot(a.0 - b.0, a.1 - b.1));
        let sum = la + lb + lc;
        let ic = ((la * a.0 + lb * b.0 + lc * c.0) / sum, (la * a.1 + lb * b.1 + lc * c.1) / sum);
        return crate::citypack::geom::seg_dist(ic, a, b) < d;
    }
    let (mut x0, mut x1, mut y0, mut y1) = (f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY);
    for q in p {
        x0 = x0.min(q.0);
        x1 = x1.max(q.0);
        y0 = y0.min(q.1);
        y1 = y1.max(q.1);
    }
    2.0 * d > (x1 - x0).min(y1 - y0)
}

/// GEOS `isRingCurveInverted`: a small ring whose sides all cross over (an offset a little beyond where the polygon
/// disappears) leaves a curve of the right orientation but inside out; every vertex is then nearer than d to the ring.
fn curve_inverted(p: &[P], d: f64, curve: &[P]) -> bool {
    let m = p.len() + 1; // GEOS counts the closing point
    if m <= 3 || m >= 9 {
        return false;
    }
    let max = curve.iter().map(|&q| (0..p.len()).map(|i| crate::citypack::geom::seg_dist(q, p[i], p[(i + 1) % p.len()])).fold(f64::INFINITY, f64::min)).fold(0.0, f64::max);
    max < 0.99 * d
}

/// `Polygon(p).buffer(-d, join_style="mitre", mitre_limit=limit)` for a counter-clockwise, hole-less ring `p`
/// without repeated points: the parts left, empty when the ring is eroded away. Where GEOS splits the polygon in
/// two this gives two parts (shapely a MultiPolygon). shortcut: the input simplifier GEOS runs first (tolerance
/// 0.01 d) is skipped, it only touches vertices closer than 0.01 d to a neighbour line, which `geom::clean` removes
/// (0.05 m); fine for cleaned rings, run `clean` first.
pub fn inset(p: &[P], d: f64, limit: f64) -> Vec<Poly> {
    if p.len() < 3 || eroded_completely(p, d) {
        return vec![];
    }
    let curve = inset_curve(p, d, limit);
    if curve.len() < 3 {
        return vec![];
    }
    if curve_inverted(p, d, &curve) {
        return vec![];
    }
    let g = Arrangement::new(&curve);
    polys_from_rings(g.rings(|w| w > 0)).into_iter().filter(|q| q.area() > 0.0).collect()
}

/// Whether the quad `k` (any ring) lies inside one of `room`'s polygons, boundary contact allowed (shapely
/// `room.contains(Polygon(k))`). shortcut: tests the corners, proper crossings of the boundary and holes inside the
/// quad, not a quad edge that only grazes the boundary from outside; fine for the convex quads of rooftop boxes.
pub fn contains_quad(room: &[Poly], k: &[P]) -> bool {
    room.iter().any(|poly| {
        let inside = |q: P| (point_in_ring(q, &poly.ext) || on_ring(q, &poly.ext)) && !poly.holes.iter().any(|h| point_in_ring(q, h) && !on_ring(q, h));
        if !k.iter().all(|&q| inside(q)) {
            return false;
        }
        let n = k.len();
        for ring in std::iter::once(&poly.ext).chain(poly.holes.iter()) {
            let m = ring.len();
            for i in 0..n {
                for j in 0..m {
                    if crate::citypack::geom::cross_segments(k[i], k[(i + 1) % n], ring[j], ring[(j + 1) % m]) {
                        return false;
                    }
                }
            }
        }
        !poly.holes.iter().any(|h| h.iter().any(|&q| point_in_ring(q, k) && !on_ring(q, k)))
    })
}

/// The setback storey's ring: the footprint moved in by `setback_m` (mitre limit 3), cleaned; None when the
/// inset is empty, in several parts, or under `min_m2`. `p` is a cleaned ring.
pub fn setback_ring(p: &[P], setback_m: f64, min_m2: f64) -> Option<Vec<P>> {
    let g = inset(p, setback_m, 3.0);
    if g.len() != 1 || g[0].area() < min_m2 {
        return None;
    }
    let mut ring = g[0].ext.clone();
    ring.push(ring[0]); // shapely's exterior.coords repeats the first point
    crate::citypack::geom::clean(&ring)
}

/// The room a rooftop box may stand in: `Polygon(p).buffer(-t, join_style="mitre")`, mitre
/// limit 5 (shapely's default). Empty: no box.
pub fn rooftop_room(p: &[P], t: f64) -> Vec<Poly> {
    inset(p, t, 5.0)
}

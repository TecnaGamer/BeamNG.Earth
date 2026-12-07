//! Pitched roofs: `drawn_roof`, `roof_tan`, `boxlike` and `Draw::pitched`.
use crate::dm::Dm;
use super::building::{face, Draw, SOFFIT_DROP_M};
use super::sink::P3;
use crate::citypack::geom::{self, P};
use crate::citypack::model::{Design, Look};

pub const BOX_FILL: f64 = 0.8; // a pitched roof needs a footprint filling this share of its oriented box
pub const MIN_PITCHED_HW: f64 = 1.0; // m: half width under which a pitched roof is not drawn
pub const EAVE_M: f64 = 0.35; // m the eaves (and gabled verges) overhang the walls
pub const MAX_RISE_M: f64 = 4.0; // m: a pitched roof's ridge over its eaves at most

/// The slope of a pitched roof of half width hw: the design's pitch, lowered so the rise stays under MAX_RISE_M.
pub fn roof_tan(d: &Design, hw: f64) -> f64 {
    let pitch = if d.pitch != 0.0 { d.pitch } else { 20.0 };
    let t = pitch.min(60.0).max(1.0).to_radians().dtan();
    t.min(MAX_RISE_M / hw.max(0.1))
}

pub fn boxlike(p: &[P]) -> bool {
    let (_, _, hl, hw) = geom::oriented_box(p);
    hw >= MIN_PITCHED_HW && geom::area(p) >= BOX_FILL * 4.0 * hl * hw
}

/// The roof `draw` really draws on this ring: design.roof, or "flat" when a pitched roof is asked for on a footprint
/// that is not box-like (or not drawable).
pub fn drawn_roof(ring: &[P], d: &Design) -> &'static str {
    let pitched = match d.roof.as_str() {
        "gabled" => "gabled",
        "hipped" => "hipped",
        _ => return "flat",
    };
    match geom::clean(ring) {
        Some(p) if boxlike(&p) => pitched,
        _ => "flat",
    }
}

impl Draw<'_> {
    /// A gabled or hipped roof on the box (ridge along u); verge: the gables overhang the end walls.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn pitched(&mut self, c: P, u: P, hl: f64, hw: f64, z_e: f64, shape: &str, verge: bool) {
        let d = self.d;
        let hipped = shape == "hipped";
        let t = roof_tan(d, hw);
        let cos = t.datan().dcos();
        let e = EAVE_M;
        let (l, w) = (hl + if verge || hipped { e } else { 0.0 }, hw + e);
        let (zl, zr) = (z_e - e * t, z_e + hw * t);
        let v = (-u.1, u.0);
        let rm = Look(d.roof_look.0.clone(), d.roof_look.1);
        let (mu, mv) = self.at.tile_m(&rm.0);
        let (wu, wv) = self.wall_m;
        let pt = |s: f64, tt: f64, z: f64, dz: f64| -> P3 { (c.0 + u.0 * s + v.0 * tt, c.1 + u.1 * s + v.1 * tt, z - dz) };

        let mut facets: Vec<(Vec<P3>, Vec<(f64, f64)>)> = vec![];
        if !hipped {
            for sg in [-1.0, 1.0] {
                let stz = vec![(-l, sg * w, zl), (l, sg * w, zl), (l, 0.0, zr), (-l, 0.0, zr)];
                let uv = stz.iter().map(|q| (q.0 / mu, (w - q.1.abs()) / cos / mv)).collect();
                facets.push((stz, uv));
            }
            for sg in [-1.0, 1.0] {
                // the gables, in the wall look
                let pts = [pt(sg * hl, -hw, z_e, 0.0), pt(sg * hl, hw, z_e, 0.0), pt(sg * hl, 0.0, zr, 0.0)];
                let uv = [(0.0, (z_e - self.base) / wv), (2.0 * hw / wu, (z_e - self.base) / wv), (hw / wu, (zr - self.base) / wv)];
                let wall = self.wall.clone();
                face(self.s, &pts, &uv, &wall, (u.0 * sg, u.1 * sg, 0.0));
            }
        } else {
            let r = (l - w).max(0.0);
            for sg in [-1.0, 1.0] {
                let mut stz = vec![(-l, sg * w, zl), (l, sg * w, zl), (r, 0.0, zr), (-r, 0.0, zr)];
                if r < 0.01 {
                    stz.truncate(3);
                    stz[2] = (0.0, 0.0, zr);
                }
                let uv = stz.iter().map(|q| (q.0 / mu, (w - q.1.abs()) / cos / mv)).collect();
                facets.push((stz, uv));
            }
            for sg in [-1.0, 1.0] {
                let stz = vec![(sg * l, -w, zl), (sg * l, w, zl), (sg * r, 0.0, zr)];
                let uv = stz.iter().map(|q| (q.1 / mu, (l - q.0.abs()) / cos / mv)).collect();
                facets.push((stz, uv));
            }
        }
        for (stz, uv) in &facets {
            let pts: Vec<P3> = stz.iter().map(|q| pt(q.0, q.1, q.2, 0.0)).collect();
            face(self.s, &pts, uv, &rm, (0.0, 0.0, 1.0));
        }
        if !self.full {
            return;
        }
        // the eaves' underside: only the overhang outside the walls, so nothing faces into the house
        let mut soffits: Vec<Vec<P3>> = vec![];
        for sg in [-1.0, 1.0] {
            let hx = if hipped { hl } else { l };
            soffits.push(vec![(-l, sg * w, zl), (l, sg * w, zl), (hx, sg * hw, z_e), (-hx, sg * hw, z_e)]);
            if hipped {
                soffits.push(vec![(sg * l, -w, zl), (sg * l, w, zl), (sg * hl, hw, z_e), (sg * hl, -hw, z_e)]);
            } else if l - hl > 1e-6 {
                for tg in [-1.0, 1.0] {
                    soffits.push(vec![(sg * hl, tg * hw, z_e), (sg * l, tg * hw, z_e), (sg * l, 0.0, zr), (sg * hl, 0.0, zr)]);
                }
            }
        }
        let wall = self.wall.clone();
        for stz in &soffits {
            let pts: Vec<P3> = stz.iter().map(|q| pt(q.0, q.1, q.2, SOFFIT_DROP_M)).collect();
            let uv: Vec<(f64, f64)> = stz.iter().map(|q| (q.0 / wu, q.1 / wv)).collect();
            face(self.s, &pts, &uv, &wall, (0.0, 0.0, -1.0));
        }
    }
}

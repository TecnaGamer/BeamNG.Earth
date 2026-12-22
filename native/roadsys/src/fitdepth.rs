//! The depth a structure is drawn with, fitted to the room under it.
//!
//! A structure's depth comes from its span (server/roadsys.py structure_depth: span / 22, up to 4 m; a deck truss 8 m).
//! The profile's floors take that depth, but a floor gives way where a deck is measured (lidar) or where the grades
//! cannot open it: the deck then stands lower than clearance + depth, and the whole depth drawn under it hung into the
//! road below (Cincinnati I-75: decks 7.7 m over the road, as measured, with 2.2-4.2 m left under 4 m girders). The
//! road's height is the better known of the two, so the depth gives way: at every crossing and along floor, and at the
//! matching points of a crossing's face, a structure is at most the solved height between the two roads less the lower
//! road's clearance (its sign, country and class: net::clearance_at), and over a railway line less the line's.
//!
//! Only ever thinner, never under MIN_M, and one depth for a whole structure interval (the deck builder draws a part
//! at one depth). Pure: + - * / and comparisons, crossings in net order.
use crate::geom::*;
use crate::net::{self, Net, SUP_STRUCT, SUP_TUNNEL};
use crate::prof::{self, Profiles};

/// m: the thinnest structure drawn (a short slab: structure_depth's least).
pub const MIN_M: f64 = 0.6;
/// m the two roads stand apart at least for one to be over the other (less: decks side by side at one height, or a road
/// whose ground is the deck's own: nothing to fit under).
pub const APART_MIN_M: f64 = 2.0;
/// m: fitted depths are whole steps of this (rounded down), so squares solving a crossing to within a millimetre agree.
pub const STEP_M: f64 = 0.05;
/// m less room than the depth before it is fitted (a floor met to the solver's slack keeps the structure's own depth).
const SLACK_M: f64 = 0.06;

/// The structure's own depth, as the floors take it (net::deck_under less its margin).
pub fn own(u: &net::Sup) -> f64 { net::deck_under(*u) - net::LEVEL_MARGIN_M }

/// depth where `room` m lie between a deck's road and the clearance under it.
fn fit(depth: f64, room: f64) -> f64 {
    if !(room < depth - SLACK_M) { return depth; }
    let v = ((room / STEP_M + 1e-6).floor() * STEP_M).max(MIN_M);
    if v < depth { v } else { depth }
}

/// Per stroke, per support interval (Stroke::sup's order): the drawn depth (0: not a structure). g_of: the ground at
/// points (the railway lines'). owns: whether a crossing at a point counts here (a square's own ground: in the margin
/// round it the lower road may be cut off or its floor unmet, and the square beside answers for it).
pub fn depths(net: &Net, pr: &Profiles, g_of: &dyn Fn(&[P2]) -> Vec<f64>, owns: &dyn Fn(P2) -> bool) -> Vec<Vec<f64>> {
    let mut out: Vec<Vec<f64>> = net.strokes.iter()
        .map(|st| st.sup.iter().map(|u| if u.kind == SUP_STRUCT { own(u) } else { 0.0 }).collect()).collect();
    let at = |si: usize, s: f64| net.strokes[si].sup.iter().position(|u| u.kind == SUP_STRUCT && s >= u.s0 && s <= u.s1);
    let mut take = |si: usize, s: f64, apart: f64, clear: f64| {
        if !(apart >= APART_MIN_M) { return; }
        if let Some(i) = at(si, s) { out[si][i] = fit(out[si][i], apart - clear - net::LEVEL_MARGIN_M); }
    };
    let debug = std::env::var("ROADSYS_DEBUG_FIT").is_ok();     // (stderr only: every crossing, what holds it)
    for c in &net.crossings {
        let (up, us, lo, ls) = if c.upper == c.a { (c.a, c.sa, c.b, c.sb) } else { (c.b, c.sb, c.a, c.sa) };
        if !owns(c.p) || pr.z[up].is_empty() || pr.z[lo].is_empty() || net.strokes[lo].support_at(ls).kind == SUP_TUNNEL { continue; }
        let clear = net::clearance_at(net, lo, ls);
        if debug {
            let kn = |v: &Vec<Vec<f64>>, si: usize, s: f64| v[si].get((s / pr.h[si]).round() as usize).copied().unwrap_or(f64::NAN);
            let id = |si: usize, s: f64| net.strokes[si].parts.iter().find(|p| s >= p.s0 && s <= p.s1).map(|p| net.segs[net.edges[p.edge].seg].fid.clone()).unwrap_or_default();
            eprintln!("fit up {} s {:.0}/{:.0} z {:.2} g {:.2} ob {:.2} | lo {} cls {} s {:.0}/{:.0} z {:.2} g {:.2} sup {} | apart {:.2} clear {:.2} own {:.2} floor {:.2} along {} at {:?}",
                      id(up, us), us, net.strokes[up].len(), pr.at(up, us), kn(&pr.g, up, us), kn(&pr.ob, up, us), id(lo, ls), net.strokes[lo].cls, ls, net.strokes[lo].len(), pr.at(lo, ls), kn(&pr.g, lo, ls),
                      net.strokes[lo].support_at(ls).kind, pr.at(up, us) - pr.at(lo, ls), clear, own(&net.strokes[up].support_at(us)), c.floor, c.along, c.p);
        }
        take(up, us, pr.at(up, us) - pr.at(lo, ls), clear);
        if c.along { continue; }
        let (du, dl, cos) = prof::face_reach(net, up, us, lo, ls);
        for (xu, xl) in prof::face_pairs(us, ls, du, dl, cos, (0.0, net.strokes[up].len()), (0.0, net.strokes[lo].len())) {
            take(up, xu, pr.at(up, xu) - pr.at(lo, xl), clear);
        }
    }
    let rf: Vec<&net::RailFloor> = net.rail_floors.iter().filter(|r| owns(r.p) && !pr.z[r.si].is_empty()).collect();
    if !rf.is_empty() {
        let g = g_of(&rf.iter().map(|r| r.p).collect::<Vec<_>>());
        for (r, &gz) in rf.iter().zip(&g) {
            if !gz.is_finite() { continue; }
            let clear = r.floor - net::deck_under(net.strokes[r.si].support_at(r.s));
            take(r.si, r.s, pr.at(r.si, r.s) - gz, clear);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_depth_only_ever_gives_way_to_the_room_under_it() {
        assert_eq!(fit(4.0, 9.0), 4.0, "room to spare");
        assert_eq!(fit(4.0, 3.96), 4.0, "a floor met within the solver's slack");
        assert!((fit(4.0, 2.72) - 2.7).abs() < 1e-9, "whole steps, rounded down");
        assert_eq!(fit(4.0, 0.2), MIN_M);
        assert_eq!(fit(4.0, -3.0), MIN_M);
        assert_eq!(fit(0.5, 0.1), 0.5, "never thicker than its own");
    }
}

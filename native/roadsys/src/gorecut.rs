//! (BNE_ROADSYS=surface) A structure's outer shoulder drawn in where it would hang over the lanes of a road running
//! along beside it, too low for that road's traffic: a ramp's deck climbing away from its motorway, whose mapped lines
//! lie closer than the two roads are wide (GitHub #1785: 2 m of a ramp's deck and its parapet, 2.7 m over the
//! motorway's right lane). Only the shoulder gives way, never a lane, and near the structure's own ends only where
//! the road beside is well under it (END_DZ_M): else the hand-over and the approach have the road's whole width.
//!
//! Set on the net of the deck builder alone (Stroke.area's outer shoulder extras, the stations its knots need), after
//! its heights are known; the strips the deck builder widens to the map's paved width end at the same edge (Cuts). IEEE + - * / only, strokes and stations in order.
use crate::geom::*;
use crate::net::{Net, K_SHOULDER, SUP_GROUND, SUP_STRUCT};
use crate::{deck, prof};
use std::collections::BTreeMap;

/// m between the stations looked at (the same on a stroke whichever tile asks)
const STEP_M: f64 = 2.0;
/// m of shoulder kept beside the outer lane
const KEEP_M: f64 = 0.3;
/// m between the parapet's outer face and the road beside
const GAP_M: f64 = 0.1;
/// m the deck's top lies over the road beside: under the first the two are one road's level (a merge), over the second
/// that road has its headroom under any slab
const DZ_M: (f64, f64) = (0.5, 6.0);
/// |cos| from which two roads run along each other (25 degrees)
const PAR_COS: f64 = 0.9063077870366499;
/// the drawn-in edge moves at most SLOPE per m along the road; it starts END_M from the structure's ends, by END_SLOPE
const SLOPE: f64 = 0.1;
const END_M: f64 = 4.0;
const END_SLOPE: f64 = 0.25;
/// m over the road beside from which a structure's end is drawn in too: the approach has no shoulder there to meet
/// either, its ground falls to that road (GitHub #1752: 4 m, the deck's first 12 m over the lane beside)
const END_DZ_M: f64 = 1.5;

/// Per stroke drawn in, the outermost its slab's top may reach left and right of its line at each station (every STEP_M).
#[derive(Default)]
pub struct Cuts(BTreeMap<usize, Vec<[f64; 2]>>);

impl Cuts {
    pub fn len(&self) -> usize { self.0.len() }
    pub fn is_empty(&self) -> bool { self.0.is_empty() }
    /// The most stroke si may reach on a side (0 left, 1 right) at station s.
    pub fn half(&self, si: usize, s: f64, side: usize) -> f64 {
        let Some(c) = self.0.get(&si) else { return f64::INFINITY };
        let x = clampf(s / STEP_M, 0.0, (c.len() - 1) as f64);
        let i = (x.floor() as usize).min(c.len() - 1);
        let j = (i + 1).min(c.len() - 1);
        c[i][side] + (c[j][side] - c[i][side]) * (x - i as f64)
    }
}

/// The road's outer edges left and right of its line at s: its own rows' or, where the deck builder widens past them,
/// the map's paved half width.
fn outer(net: &Net, si: usize, s: f64, off: &[f64]) -> [f64; 2] {
    let st = &net.strokes[si];
    let part = st.parts.iter().find(|p| s >= p.s0 - 1e-6 && s <= p.s1 + 1e-6).unwrap_or(&st.parts[0]);
    let half = net.segs[net.edges[part.edge].seg].pave * 0.5;
    [off[0].max(half), (-off[off.len() - 1]).max(half)]
}

/// Draws them in.
pub fn draw_in(net: &mut Net, pr: &prof::Profiles, need: &[bool], near: [f64; 4], g_of: &dyn Fn(&[P2]) -> Vec<f64>) -> Cuts {
    struct Ask { si: usize, i: usize, side: usize, pull: f64, z: f64, q: P2 }
    let boxes: Vec<[f64; 4]> = net.strokes.iter().map(|st| st.line.p.iter().fold(
        [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
        |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])])).collect();
    let (mut asks, mut off, mut oth): (Vec<Ask>, Vec<f64>, Vec<f64>) = (Vec::new(), Vec::new(), Vec::new());
    for (si, st) in net.strokes.iter().enumerate() {
        if st.absorbed || !need[si] || pr.z[si].is_empty() || !st.area.is_empty() || st.slots.is_empty() { continue; }
        if !st.sup.iter().any(|u| u.kind == SUP_STRUCT) { continue; }
        let n = (st.len() / STEP_M).floor() as usize;
        for i in 0..=n {
            let s = i as f64 * STEP_M;
            if st.support_at(s).kind != SUP_STRUCT { continue; }
            let (p, t) = st.line.at(s);
            if p[0] < near[0] || p[1] < near[1] || p[0] > near[2] || p[1] > near[3] { continue; }
            if st.dense.iter().any(|&(a, b)| s >= a && s <= b) { continue; }
            st.offsets(s, &mut off);
            let nrm = [-t[1], t[0]];
            let z = pr.at(si, s);
            let edges = outer(net, si, s, &off);
            for side in 0..2 {
                let (sg, edge) = (if side == 0 { 1.0 } else { -1.0 }, edges[side]);
                for (sj, ot) in net.strokes.iter().enumerate() {
                    if sj == si || ot.absorbed || ot.slots.is_empty() { continue; }
                    let (b, r) = (boxes[sj], edge.max(0.0) + 30.0);
                    if p[0] < b[0] - r || p[0] > b[2] + r || p[1] < b[1] - r || p[1] > b[3] + r { continue; }
                    let (so, d) = ot.line.project(p, 0.0, ot.len());
                    if so <= 0.0 || so >= ot.len() || ot.support_at(so).kind != SUP_GROUND { continue; }
                    let (po, to) = ot.line.at(so);
                    if absf(dot(to, t)) < PAR_COS { continue; }
                    let v = sub(p, po);
                    if dot(scale(v, -sg), nrm) <= 0.0 { continue; }        // (it lies on the other side)
                    ot.offsets(so, &mut oth);
                    let left = v[1] * to[0] - v[0] * to[1] > 0.0;          // (this road left of that one's line)
                    let half = if left { oth[0] } else { -oth[oth.len() - 1] };
                    let room = absf(d) - half;                             // (from this line to that road's edge)
                    if !(room > 0.0) { continue; }                         // (one over the other: no gore)
                    let pull = edge + deck::STRIP_W + GAP_M - room;
                    if !(pull > 0.0) { continue; }
                    let u = if absf(d) > 0.0 { half * 0.5 / absf(d) } else { 0.0 };
                    asks.push(Ask { si, i, side, pull, z, q: add(po, scale(v, u)) });
                }
            }
        }
    }
    let mut cuts = Cuts::default();
    if asks.is_empty() { return cuts; }
    let gz = g_of(&asks.iter().map(|a| a.q).collect::<Vec<_>>());
    let mut at = 0;
    while at < asks.len() {
        let si = asks[at].si;
        let end = at + asks[at..].iter().take_while(|a| a.si == si).count();
        let st = &net.strokes[si];
        let n = (st.len() / STEP_M).floor() as usize;
        let mut pulls = vec![[0.0f64; 2]; n + 1];
        let mut over = vec![[false; 2]; n + 1];                            // (drawn in, and END_DZ_M over that road)
        for (a, g) in asks[at..end].iter().zip(&gz[at..end]) {
            let dz = a.z - g;
            if dz > DZ_M.0 && dz < DZ_M.1 { let p = &mut pulls[a.i][a.side]; *p = p.max(a.pull); over[a.i][a.side] |= dz >= END_DZ_M; }
        }
        at = end;
        if pulls.iter().all(|p| p[0] == 0.0 && p[1] == 0.0) { continue; }
        for side in 0..2 {
            for i in 1..=n { pulls[i][side] = pulls[i][side].max(pulls[i - 1][side] - SLOPE * STEP_M); }
            for i in (0..n).rev() { pulls[i][side] = pulls[i][side].max(pulls[i + 1][side] - SLOPE * STEP_M); }
        }
        // (at most the shoulder less KEEP_M, nothing near an end or a skewed end row's span)
        for (i, p) in pulls.iter_mut().enumerate() {
            let s = i as f64 * STEP_M;
            st.offsets(s, &mut off);
            let w: Vec<f64> = off.windows(2).map(|w| w[0] - w[1]).collect();
            let half = off[0].max(-off[off.len() - 1]);
            // per side: m from the nearest end that keeps its whole width (one drawn in at its first station does not)
            let mut lim = [0.0f64; 2];
            if let Some(u) = st.sup.iter().find(|u| u.kind == SUP_STRUCT && s >= u.s0 && s <= u.s1) {
                let ends = [(u.s0, (u.s0 / STEP_M).ceil() as usize), (u.s1, (u.s1 / STEP_M).floor() as usize)];
                for (side, l) in lim.iter_mut().enumerate() {
                    *l = f64::INFINITY;
                    for &(e, k) in &ends {
                        if over[k.min(n)][side] { continue; }
                        *l = l.min(absf(s - e) - END_M);
                        for &(b, sk) in &st.skews { if absf(b - e) < 1.0 { *l = l.min(absf(s - b) - absf(sk) * half - END_M); } }
                    }
                }
            }
            let lim = [(lim[0] * END_SLOPE).max(0.0), (lim[1] * END_SLOPE).max(0.0)];
            let edges = outer(net, si, s, &off);
            let first = (0..w.len()).find(|&k| w[k] > 1e-6);
            let last = (0..w.len()).rev().find(|&k| w[k] > 1e-6);
            for (side, k) in [first, last].into_iter().enumerate() {
                // (what lies outside the outer lane: its shoulder's row, and the map's width past the rows)
                let past = edges[side] - if side == 0 { off[0] } else { -off[off.len() - 1] };
                let sh = k.filter(|&k| st.slots[k].kind == K_SHOULDER).map(|k| w[k]).unwrap_or(0.0);
                p[side] = p[side].min((sh + past - KEEP_M).max(0.0)).min(lim[side]);
            }
        }
        if pulls.iter().all(|p| p[0] <= 0.05 && p[1] <= 0.05) { continue; }
        let (mut knots, mut rows, mut most) = (Vec::new(), Vec::new(), Vec::new());
        for (i, p) in pulls.iter().enumerate() {
            let s = i as f64 * STEP_M;
            st.offsets(s, &mut off);
            let edges = outer(net, si, s, &off);
            let e = [edges[0] - p[0], edges[1] - p[1]];
            knots.push((s, [1.0, (e[0] - off[0]).min(0.0), (e[1] + off[off.len() - 1]).min(0.0), 0.0, 1.0]));
            if p[0] > 0.0 || p[1] > 0.0 { rows.push(s); }
            most.push(e);
        }
        let st = &mut net.strokes[si];
        st.area = knots;
        st.stations.extend(rows);
        cuts.0.insert(si, most);
    }
    cuts
}

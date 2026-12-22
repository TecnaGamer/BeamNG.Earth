//! Which surface a car on a ground or bridge lane drives on, where several lie over each other (audit.rs, 11). The
//! terrain alone is wrong where a deck lies in the road over a farm track's or a stream's passage under it (the terrain
//! there is the passage's floor: GitHub #1722, #1688 and #1292 read as 7 m trenches across a motorway), and the highest
//! deck alone where another bridge crosses over the lane's own (GitHub #1599). So the surface is followed along the
//! lane: of all the ways through each cell's candidates, the one that climbs and falls least, a car leaving the ground
//! for a deck, or a deck for the ground, only where the two meet.

/// A height a lane may be driven at in a cell: the terrain, or a colliding deck's top.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Cand { pub z: f64, pub deck: bool }

const FREE_GRADE: f64 = 0.2;        // a climb or fall up to this costs nothing (no level road wins over a graded one)
const MEET_M: f64 = 0.5;            // m the ground and a deck may lie apart where a car goes from one onto the other
const APART: f64 = 1000.0;          // the cost of going from one to the other elsewhere (taken only where no way is left)
const ON_DECK: f64 = 0.01;          // a cell on a deck where the lane is a ground lane: the ground, all else the same
const DECK_END: f64 = 1.0;          // and a row that begins or ends on one (cut there by the tile's edge)

/// The candidate driven at in each cell of one row (one lane offset, its cells in order, gap_m[i] from cell i - 1; the
/// first's is not read): an index per cell, None where a cell has none (the way goes on after it as from a row's
/// start). ground: the lane is a ground road's. Ties: the highest. Pure.
pub fn follow(cells: &[Vec<Cand>], gap_m: &[f64], ground: bool) -> Vec<Option<usize>> {
    let mut out = vec![None; cells.len()];
    let mut a = 0;
    while a < cells.len() {
        if cells[a].is_empty() { a += 1; continue; }
        let mut b = a;
        while b < cells.len() && !cells[b].is_empty() { b += 1; }
        run(&cells[a..b], &gap_m[a..b], ground, &mut out[a..b]);
        a = b;
    }
    out
}

fn run(cells: &[Vec<Cand>], gap_m: &[f64], ground: bool, out: &mut [Option<usize>]) {
    let own = |c: &Cand| if ground && c.deck { ON_DECK } else { 0.0 };
    let end = |c: &Cand| if ground && c.deck { DECK_END } else { 0.0 };
    let less = |ca: f64, za: f64, cb: f64, zb: f64| ca < cb || (ca == cb && za > zb);
    let mut cost: Vec<Vec<f64>> = Vec::with_capacity(cells.len());
    let mut from: Vec<Vec<usize>> = vec![vec![0; cells[0].len()]];
    cost.push(cells[0].iter().map(|c| own(c) + end(c)).collect());
    for i in 1..cells.len() {
        let (mut cs, mut fs) = (Vec::new(), Vec::new());
        for c in &cells[i] {
            let (mut best, mut at) = (f64::INFINITY, 0);
            for (k, p) in cells[i - 1].iter().enumerate() {
                let dz = (c.z - p.z).abs();
                let mut v = cost[i - 1][k] + (dz - FREE_GRADE * gap_m[i]).max(0.0);
                if c.deck != p.deck && dz > MEET_M { v += APART; }
                if less(v, p.z, best, cells[i - 1][at].z) { best = v; at = k; }
            }
            cs.push(best + own(c));
            fs.push(at);
        }
        cost.push(cs);
        from.push(fs);
    }
    let n = cells.len() - 1;
    let total = |k: usize| cost[n][k] + end(&cells[n][k]);
    let mut k = (1..cells[n].len()).fold(0, |m, k| if less(total(k), cells[n][k].z, total(m), cells[n][m].z) { k } else { m });
    for i in (0..=n).rev() {
        out[i] = Some(k);
        k = from[i][k];
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const G: fn(f64) -> Cand = |z| Cand { z, deck: false };
    const D: fn(f64) -> Cand = |z| Cand { z, deck: true };

    fn z(cells: &[Vec<Cand>], ground: bool) -> Vec<f64> {
        follow(cells, &vec![2.0; cells.len()], ground).iter().zip(cells).map(|(k, c)| k.map_or(f64::NAN, |k| c[k].z)).collect()
    }

    #[test]
    fn a_ground_lane_runs_on_the_lid_over_a_passage() {
        let cells = vec![vec![G(10.0)], vec![G(9.6), D(10.1)], vec![G(3.0), D(10.1)], vec![G(3.0), D(10.2)], vec![G(8.0), D(10.2)], vec![G(10.3)]];
        assert_eq!(z(&cells, true), [10.0, 10.1, 10.1, 10.2, 10.2, 10.3]);
        assert_eq!(z(&cells[2..], true), [10.1, 10.2, 10.2, 10.3], "cut by the tile's edge on the lid");
    }

    #[test]
    fn a_ground_lane_stays_under_a_bridge_it_does_not_meet() {
        let mut cells: Vec<Vec<Cand>> = (0..9).map(|i| vec![G(10.0 - 0.5 * f64::from(4 - (i - 4i32).abs()))]).collect();
        for c in &mut cells[2..7] { c.push(D(15.0)); }
        assert!(z(&cells, true).iter().all(|&v| v <= 10.0));
        assert!(z(&cells[2..7], true).iter().all(|&v| v <= 10.0), "under it all along");
        let slab: Vec<Vec<Cand>> = (0..5).map(|_| vec![G(10.0), D(10.3)]).collect();
        assert_eq!(z(&slab, true), [10.0; 5]);
    }

    #[test]
    fn a_bridge_lane_stays_on_its_own_deck() {
        let cells = vec![vec![D(47.5)], vec![D(47.5), D(62.0)], vec![D(47.6), D(62.0)], vec![D(47.6)], vec![], vec![D(47.7), D(71.0)]];
        let got = z(&cells, false);
        assert_eq!(got[..4], [47.5, 47.5, 47.6, 47.6]);
        assert!(got[4].is_nan());
        assert_eq!(got[5], 71.0, "nothing to tell them apart: the highest, as before");
    }
}

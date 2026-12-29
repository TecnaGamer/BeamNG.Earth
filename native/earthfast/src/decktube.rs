//! A bridge right over a tunnel's roof (D Street over the 3rd Street Tunnel's north mouth in Washington,
//! 38.89486,-77.01409): the deck's slab and girders are as deep as its span asks, 2.2 m under a 60 m one, and hung
//! through the roof into the lanes. How much room there is between the deck's road and the tubes under it.

use crate::dm::Dm;
use numpy::PyReadonlyArray2;
use pyo3::prelude::*;

const STEP_M: f64 = 1.0;

/// The least height of the deck's road over the tubes' ceilings where it runs over them, m, or None (over none, or
/// always more than `reach` over or not over them at all: another level). deck (k, 3): its line; half: its half width;
/// tubes (m, 7): [ax, ay, az, bx, by, bz, half width], a and b on the ceiling.
fn room(deck: &[[f64; 3]], half: f64, tubes: &[[f64; 7]], reach: f64) -> Option<f64> {
    let mut best: Option<f64> = None;
    for w in deck.windows(2) {
        let (a, b) = (w[0], w[1]);
        let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
        let l = dx.dhypot(dy);
        if l < 1e-6 {
            continue;
        }
        let (ux, uy) = (dx / l, dy / l);
        let near: Vec<&[f64; 7]> = tubes
            .iter()
            .filter(|t| {
                let r = half + t[6] + STEP_M;
                t[0].min(t[3]) - r <= a[0].max(b[0]) && t[0].max(t[3]) + r >= a[0].min(b[0])
                    && t[1].min(t[4]) - r <= a[1].max(b[1]) && t[1].max(t[4]) + r >= a[1].min(b[1])
            })
            .collect();
        if near.is_empty() {
            continue;
        }
        let n = (l / STEP_M).ceil().max(1.0) as usize;
        let m = (2.0 * half / STEP_M).ceil().max(1.0) as usize;
        for i in 0..=n {
            let f = i as f64 / n as f64;
            let z = a[2] + f * (b[2] - a[2]);
            for j in 0..=m {
                let o = half * (2.0 * j as f64 / m as f64 - 1.0);
                let (x, y) = (a[0] + f * dx - uy * o, a[1] + f * dy + ux * o);
                for t in &near {
                    let (ex, ey) = (t[3] - t[0], t[4] - t[1]);
                    let q = ex * ex + ey * ey;
                    if q < 1e-9 {
                        continue;
                    }
                    let s = ((x - t[0]) * ex + (y - t[1]) * ey) / q;
                    if !(0.0..=1.0).contains(&s) || (x - t[0] - s * ex).dhypot(y - t[1] - s * ey) > t[6] {
                        continue;
                    }
                    let g = z - (t[2] + s * (t[5] - t[2]));
                    if g > 0.0 && g < reach && best.map_or(true, |v| g < v) {
                        best = Some(g);
                    }
                }
            }
        }
    }
    best
}

#[pyfunction]
pub fn deck_tube_room(deck: PyReadonlyArray2<f64>, half: f64, tubes: PyReadonlyArray2<f64>, reach: f64) -> Option<f64> {
    let d: Vec<[f64; 3]> = deck.as_array().rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect();
    let t: Vec<[f64; 7]> =
        tubes.as_array().rows().into_iter().map(|r| [r[0], r[1], r[2], r[3], r[4], r[5], r[6]]).collect();
    room(&d, half, &t, reach)
}

#[cfg(test)]
mod tests {
    use super::*;

    const DECK: [[f64; 3]; 2] = [[-30.0, 0.0, 10.0], [30.0, 0.0, 10.0]];

    #[test]
    fn the_room_over_a_crossing_tube() {
        // (its ceiling climbs from 8.0 to 9.0 m over 100 m: the deck's far edge, 5 m past the middle, sees 8.55)
        let got = room(&DECK, 5.0, &[[0.0, -50.0, 8.0, 0.0, 50.0, 9.0, 7.0]], 2.2).unwrap();
        assert!((got - 1.45).abs() < 1e-9, "{got}");
    }

    #[test]
    fn a_tube_beside_far_under_or_over_is_none() {
        assert!(room(&DECK, 5.0, &[[50.0, -50.0, 8.5, 50.0, 50.0, 8.5, 7.0]], 2.2).is_none());
        assert!(room(&DECK, 5.0, &[[0.0, -50.0, 4.0, 0.0, 50.0, 4.0, 7.0]], 2.2).is_none());
        assert!(room(&DECK, 5.0, &[[0.0, -50.0, 14.0, 0.0, 50.0, 14.0, 7.0]], 2.2).is_none());
        // it ends before the deck
        assert!(room(&DECK, 5.0, &[[0.0, -50.0, 8.5, 0.0, -9.0, 8.5, 7.0]], 2.2).is_none());
    }
}

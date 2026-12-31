//! A divided road's two carriageways, paired along the stretch where they really run side by side (specs/dual.rs, behind
//! STREET_DUAL_OVERLAP: the Revamped roads). The pairing it replaces there compared a road with one other whole line at a
//! time and read their gap at the road's own vertices: the next piece of the same carriageway, joined at its end, passed
//! as the other carriageway a median of 0-3 m away, and a five-lane freeway was built 3.5 m wide for that piece. Also a
//! town carriageway of more lanes than fit URBAN_DUAL_MAX_W was cut to it, and the room between two centre lines was
//! halved whatever their lane counts.
//!
//! Here each sample of a road looks for the nearest line strictly alongside it (never past a line's end), on each side
//! apart, over all pieces of the other carriageway together; the gap is the samples' median.
//!
//! Pure: + - * / and sqrt, the samples and lines in their given order. The native server compiles this same file
//! (world-server's terrain/roads/pairing.rs).
use crate::dm::Dm;

pub const SAMPLE_M: f64 = 10.0;

/// A road's other carriageway: its side (+1 left of the road's direction, -1 right), the median gap between the centre
/// lines (m) and the line most of the samples found beside them.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Pair {
    pub side: f64,
    pub gap: f64,
    pub other: usize,
}

type Box4 = [f64; 4];

fn bounds(l: &[[f64; 2]]) -> Box4 {
    l.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY],
                  |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])])
}

/// The lines' bounding boxes, for pair().
pub fn boxes(lines: &[Vec<[f64; 2]>]) -> Vec<Box4> {
    lines.iter().map(|l| bounds(l)).collect()
}

/// (point, unit direction) every SAMPLE_M or so along a line, both ends included; none for a line under 1 m.
fn samples(l: &[[f64; 2]]) -> Vec<([f64; 2], [f64; 2])> {
    let len: Vec<f64> = l.windows(2).map(|w| (w[1][0] - w[0][0]).dhypot(w[1][1] - w[0][1])).collect();
    let total: f64 = len.iter().sum();
    if !(total >= 1.0) {
        return Vec::new();
    }
    let n = ((total / SAMPLE_M).floor() as usize + 1).max(2);
    let mut out = Vec::with_capacity(n);
    let (mut k, mut s0) = (0usize, 0.0);
    for i in 0..n {
        let t = total * i as f64 / (n - 1) as f64;
        while k + 1 < len.len() && (s0 + len[k] < t || len[k] <= 0.0) {
            s0 += len[k];
            k += 1;
        }
        let m = len[k].max(1e-9);
        let d = [(l[k + 1][0] - l[k][0]) / m, (l[k + 1][1] - l[k][1]) / m];
        let u = (t - s0).clamp(0.0, m);
        out.push(([l[k][0] + d[0] * u, l[k][1] + d[1] * u], d));
    }
    out
}

/// The nearest point of line l to p: (distance, the vector to it, the segment's unit direction); None where that is past
/// one of the line's ends (the line is ahead of or behind p, not beside it).
fn alongside(l: &[[f64; 2]], p: [f64; 2]) -> Option<(f64, [f64; 2], [f64; 2])> {
    let last = l.len().checked_sub(2)?;
    let mut best: Option<(f64, [f64; 2], [f64; 2], bool)> = None;
    for (j, w) in l.windows(2).enumerate() {
        let e = [w[1][0] - w[0][0], w[1][1] - w[0][1]];
        let l2 = e[0] * e[0] + e[1] * e[1];
        if !(l2 > 1e-12) {
            continue;
        }
        let u = ((p[0] - w[0][0]) * e[0] + (p[1] - w[0][1]) * e[1]) / l2;
        let c = u.clamp(0.0, 1.0);
        let v = [w[0][0] + e[0] * c - p[0], w[0][1] + e[1] * c - p[1]];
        let d = v[0].dhypot(v[1]);
        if best.is_none_or(|b| d < b.0) {
            let m = l2.sqrt();
            best = Some((d, v, [e[0] / m, e[1] / m], (j == 0 && u < 0.0) || (j == last && u > 1.0)));
        }
    }
    best.filter(|b| !b.3).map(|b| (b.0, b.1, b.2))
}

/// Line i's other carriageway among lines (one road name and class, metres): on one side of it, over at least `share` of
/// its samples, some line runs alongside gap.0 to gap.1 m away and parallel within `cos`; the nearer side where both have
/// one. use_line(j) false: line j is no candidate. inside: the box (the map cell's) every line near is known in: a road
/// that runs on out of it is read there alone, where its other side cannot be missing (all of it where none of it is in):
/// the M62 at Milnrow was 12.3 m wide in one cell and 18 m in the next, its other side known beside half of it there.
pub fn pair(lines: &[Vec<[f64; 2]>], boxes: &[Box4], i: usize, gap: (f64, f64), cos: f64, share: f64,
            inside: Option<Box4>, use_line: impl Fn(usize) -> bool) -> Option<Pair> {
    let mut at = samples(&lines[i]);
    if let Some(c) = inside {
        let within = |p: &[f64; 2]| p[0] >= c[0] && p[0] <= c[2] && p[1] >= c[1] && p[1] <= c[3];
        if at.iter().any(|(p, _)| within(p)) {
            at.retain(|(p, _)| within(p));
        }
    }
    if at.is_empty() {
        return None;
    }
    let b = boxes[i];
    let near: Vec<usize> = (0..lines.len()).filter(|&j| {
        let c = boxes[j];
        j != i && c[0] <= b[2] + gap.1 && c[2] >= b[0] - gap.1 && c[1] <= b[3] + gap.1 && c[3] >= b[1] - gap.1
            && use_line(j)
    }).collect();
    let mut found: [Vec<(f64, usize)>; 2] = [Vec::new(), Vec::new()];
    for &(p, d) in &at {
        let mut best: [Option<(f64, usize)>; 2] = [None, None];
        for &j in &near {
            let Some((dist, v, e)) = alongside(&lines[j], p) else { continue };
            if !(dist >= gap.0 && dist <= gap.1) || (d[0] * e[0] + d[1] * e[1]).abs() < cos {
                continue;
            }
            let s = if d[0] * v[1] - d[1] * v[0] > 0.0 { 0 } else { 1 };
            if best[s].is_none_or(|b| dist < b.0) {
                best[s] = Some((dist, j));
            }
        }
        for s in 0..2 {
            found[s].extend(best[s]);
        }
    }
    let mut out: Option<Pair> = None;
    for (s, side) in [(0usize, 1.0), (1, -1.0)] {
        let f = &mut found[s];
        if f.is_empty() || (f.len() as f64) < share * at.len() as f64 {
            continue;
        }
        f.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
        let m = f.len() / 2;
        let g = if f.len() % 2 == 1 { f[m].0 } else { (f[m - 1].0 + f[m].0) / 2.0 };
        // (the line most samples found; the first of the layer where two tie)
        let mut ids: Vec<usize> = f.iter().map(|x| x.1).collect();
        ids.sort_unstable();
        let mut other = (0usize, ids[0]);
        for run in ids.chunk_by(|a, b| a == b) {
            if run.len() > other.0 {
                other = (run.len(), run[0]);
            }
        }
        if out.is_none_or(|o| g < o.gap) {
            out = Some(Pair { side, gap: g, other: other.1 });
        }
    }
    out
}

/// m a lane keeps where the room between two centre lines allows it with LANE_MEDIAN_M of median left (a hair over
/// markings.MIN_LANE_M, under which roads.lane_layout draws a lane less).
const LANE_KEEP_M: f64 = 2.76;
const LANE_MEDIAN_M: f64 = 0.2;

/// What the widths of a pair are shared by: the least median between the carriageways, the least width of one, the median
/// and the most width a town's carriageway is widened to.
#[derive(Clone, Copy, Debug)]
pub struct Room {
    pub min_median: f64,
    pub min_w: f64,
    pub town_median: f64,
    pub town_max_w: f64,
}

/// A carriageway's width w beside another of width ow whose centre line is `gap` m away: its own where both fit; else the
/// room between them shared by their lane counts (half each where one is unknown), a side that needs less than its share
/// leaving the rest to the other. Where that would leave less than LANE_KEEP_M a lane, the median gives way first, down
/// to LANE_MEDIAN_M, then the lanes of the side that has more. town: widened towards a narrow town median, up to town_max_w, never narrowed by it.
pub fn width(r: &Room, gap: f64, w: f64, lanes: Option<i64>, ow: f64, olanes: Option<i64>, town: bool) -> f64 {
    let room = 2.0 * (gap - r.min_median);
    let mut w = w;
    if town {
        w = w.max((gap - r.town_median).min(r.town_max_w).min(room - ow));
    }
    if w + ow <= room {
        return w;
    }
    let share = match (lanes.filter(|&v| v > 0), olanes.filter(|&v| v > 0)) {
        (Some(mut a), Some(mut b)) => {
            // (more lanes than fit even so: the side with more loses them first, both where they are level)
            while 2.0 * (gap - LANE_MEDIAN_M) < LANE_KEEP_M * (a + b) as f64 && a.max(b) > 1 {
                let top = a.max(b);
                (a, b) = (if a == top { a - 1 } else { a }, if b == top { b - 1 } else { b });
            }
            let n = (a + b) as f64;
            if room < LANE_KEEP_M * n && 2.0 * (gap - LANE_MEDIAN_M) >= LANE_KEEP_M * n {
                return w.min((LANE_KEEP_M * a as f64).max(r.min_w));
            }
            a as f64 / n
        }
        _ => 0.5,
    };
    w.min((room * share).max(room - ow).max(r.min_w))
}

/// The width of a carriageway sized against one that was itself sized against a third (a long merged segment beside
/// several short ones: Portici's four-lane A3 and the three-lane piece beside its end): what the other's final width ow
/// leaves of the room, but not under LANE_KEEP_M a lane.
pub fn yielded(r: &Room, gap: f64, w: f64, lanes: Option<i64>, ow: f64) -> f64 {
    let keep = (LANE_KEEP_M * lanes.unwrap_or(1).max(1) as f64).max(r.min_w);
    w.min((2.0 * (gap - r.min_median) - ow).max(keep))
}

#[cfg(test)]
mod tests {
    use super::*;

    const COS: f64 = 0.9063;

    fn run(lines: &[Vec<[f64; 2]>], i: usize) -> Option<Pair> {
        pair(lines, &boxes(lines), i, (4.0, 45.0), COS, 0.6, None, |_| true)
    }

    #[test]
    fn the_next_piece_of_a_road_is_not_its_other_carriageway() {
        // the road, bent at its end so the next piece lies a little aside, that piece, and the real other carriageway
        let l = vec![vec![[-20.0, -8.0], [10.0, 18.0], [14.0, 21.0]], vec![[14.0, 21.0], [46.0, 50.0]]];
        assert_eq!(run(&l, 0), None);
        let mut l = l;
        l.push(vec![[55.0, 39.0], [-29.0, -34.0]]);
        let p = run(&l, 0).unwrap();
        assert_eq!((p.side, p.other), (-1.0, 2));
        assert!((p.gap - 15.0).abs() < 2.5, "{p:?}");
    }

    #[test]
    fn the_other_carriageway_in_pieces_is_one() {
        let mut l = vec![vec![[0.0, 0.0], [120.0, 0.0]]];
        for k in 0..4 {
            l.push(vec![[30.0 * (k + 1) as f64, 14.0], [30.0 * k as f64, 14.0]]);
        }
        let p = run(&l, 0).unwrap();
        assert_eq!(p.side, 1.0);
        assert!((p.gap - 14.0).abs() < 1e-9);
    }

    #[test]
    fn the_nearer_side_wins_and_a_short_neighbour_does_not() {
        let l = vec![vec![[0.0, 0.0], [100.0, 0.0]], vec![[0.0, 20.0], [100.0, 20.0]], vec![[0.0, -9.0], [100.0, -9.0]],
                     vec![[0.0, 6.0], [30.0, 6.0]]];
        assert_eq!(run(&l, 0).unwrap(), Pair { side: -1.0, gap: 9.0, other: 2 });
    }

    #[test]
    fn a_road_is_read_where_the_lines_beside_it_are_known() {
        // (the other carriageway's pieces past x = 100 are in the next cell's layer alone)
        let l = vec![vec![[0.0, 0.0], [400.0, 0.0]], vec![[0.0, 14.0], [120.0, 14.0]]];
        let b = boxes(&l);
        let at = |c| pair(&l, &b, 0, (4.0, 45.0), COS, 0.6, c, |_| true).map(|p| (p.side, p.gap, p.other));
        assert_eq!(at(None), None);
        assert_eq!(at(Some([-50.0, -50.0, 100.0, 50.0])), Some((1.0, 14.0, 1)));
        assert_eq!(at(Some([200.0, -50.0, 500.0, 50.0])), None);
        assert_eq!(at(Some([-50.0, 100.0, 100.0, 200.0])), None);        // (none of it in the cell: all of it)
    }

    #[test]
    fn degenerate_lines() {
        for l in [vec![vec![], vec![[0.0, 5.0]]], vec![vec![[1.0, 1.0], [1.0, 1.0]], vec![[0.0, 5.0], [0.0, 5.0]]],
                  vec![vec![[0.0, 0.0], [0.0, 0.0], [50.0, 0.0]], vec![[0.0, 5.0], [0.0, 5.0]]]] {
            assert_eq!(run(&l, 0), None);
        }
    }

    const R: Room = Room { min_median: 0.6, min_w: 3.5, town_median: 1.5, town_max_w: 12.0 };

    #[test]
    fn widths_keep_their_lanes_where_there_is_room() {
        // a seven-lane town freeway 23 m from the other side: 12 m before
        assert_eq!(width(&R, 25.0, 26.0, Some(6), 18.0, Some(4), true), 26.0);
        // a two-lane town street with a narrow median: out to it, as before
        assert_eq!(width(&R, 12.0, 6.6, Some(2), 6.6, Some(2), true), 10.5);
        // two lanes beside one, 5.3 m between their centre lines: by their lanes, and never under min_w
        let (a, b) = (width(&R, 5.3, 8.0, Some(2), 6.0, Some(1), false), width(&R, 5.3, 6.0, Some(1), 8.0, Some(2), false));
        assert!((a - 9.4 * 2.0 / 3.0).abs() < 1e-9 && b == 3.5, "{a} {b}");
        // three lanes and two, 7.2 m apart: 2.64 m a lane with the whole median, so a little of it goes
        assert!((width(&R, 7.2, 12.0, Some(3), 8.0, Some(2), false) - 8.28).abs() < 1e-9);
        assert!((width(&R, 7.2, 8.0, Some(2), 12.0, Some(3), false) - 5.52).abs() < 1e-9);
        // two lanes and three mapped where four fit (E6 at Vist, GitHub #507): two each
        for (l, o) in [(2, 3), (3, 2)] {
            let w = width(&R, 6.28, 3.5 * l as f64, Some(l), 3.5 * o as f64, Some(o), false);
            assert!((w - 5.68).abs() < 1e-9, "{l}: {w}");
        }
        // beside one that keeps 16.9 m of the 26.4 between them: the rest, its lanes' least width, or as it was
        assert!((yielded(&R, 13.8, 11.3, Some(3), 16.9) - 9.5).abs() < 1e-9);
        assert!((yielded(&R, 13.8, 11.3, Some(3), 21.0) - 8.28).abs() < 1e-9);
        assert_eq!(yielded(&R, 13.8, 11.3, Some(3), 12.0), 11.3);
        // the other needs less than its half
        assert!((width(&R, 9.0, 14.0, None, 5.0, None, false) - 11.8).abs() < 1e-9);
        assert!((width(&R, 9.0, 14.0, None, 14.0, None, false) - 8.4).abs() < 1e-9);
    }
}

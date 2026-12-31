//! The two carriageways of a divided road: which road runs beside which, the median between them, and the width each
//! keeps. A road can have another nearest partner than the one that chose it, so all of a group's partners are found
//! before any road changes.
//! No Python and no NumPy in here: the native server compiles this same file (world-server's terrain/roads/pairing.rs).
use super::dualpair::{self, Room};
use super::np_sum;
use super::passes::{med_truthy, Mapped, Rules, Sp};
use super::width::*;

type P = [f64; 2];

/// When a road runs beside another: roads.DUAL_GAP_M, DUAL_SHARE and DUAL_COS.
#[derive(Clone, Copy)]
pub struct Beside {
    pub gap: (f64, f64),    // m between the centre lines
    pub share: f64,         // of the road's samples
    pub cos: f64,
}

/// What the pairing asks of a road.
#[derive(Clone, Copy)]
pub struct Road {
    pub name: i64,          // < 0: none
    pub generated: bool,    // the server set its lanes: it stays two-way
    pub strict: bool,       // a tertiary road in Europe is paired only where both are one-way
    pub mapped: Mapped,
    pub both_sides: bool,   // built-up land on both sides of it
}

#[derive(Clone, Copy)]
pub struct Dual<'a> {
    pub rules: Rules<'a>,
    pub beside: Beside,
    pub left_hand: bool,
    /// The Revamped roads (roads._spec_prm's STREET_DUAL_OVERLAP), with the map cell the pairs are looked for in.
    pub revamped: Option<Option<[f64; 4]>>,
}

/// A road's other carriageway: its side (+1 left of the road's direction, -1 right), the gap between the centre lines,
/// its number, width and lanes before the pairing.
#[derive(Clone, Copy)]
pub struct Partner {
    side: f64,
    gap: f64,
    index: usize,
    width: f64,
    lanes: Option<i64>,
}

/// A road that has a partner and what became of it.
pub struct Paired {
    pub road: usize,
    pub change: Change,
    divided: bool,          // its width shares the room with the partner's; false: only kept off it, or left as it is
    partner: Partner,
}

/// What the pairing changed of a road, by roads.dual_carriageways' numbers.
#[derive(Clone, Copy, PartialEq)]
pub enum Change {
    Nothing = 0,
    Width = 1,
    Median = 2,             // and its width: it was a one-way road
    OneWay = 3,             // and all of these
}

fn delta(a: P, b: P) -> P {
    [b[0] - a[0], b[1] - a[1]]
}

fn square(d: P) -> f64 {
    d[0] * d[0] + d[1] * d[1]
}

fn at(p: P, d: P, t: f64) -> P {
    [p[0] + d[0] * t, p[1] + d[1] * t]
}

const BLOCK: usize = 16;

/// A line, with the bounds of each run of BLOCK segments where it is a long one.
struct Target<'a> {
    points: &'a [P],
    boxes: Vec<[f64; 4]>,
    reach: f64,
}

impl<'a> Target<'a> {
    fn new(points: &'a [P], reach: f64) -> Self {
        let mut boxes = Vec::new();
        if points.len() > BLOCK + 1 {
            boxes.reserve_exact((points.len() - 1).div_ceil(BLOCK));
            for start in (0..points.len() - 1).step_by(BLOCK) {
                let [x, y] = points[start];
                let mut b = [x, y, x, y];
                for w in points[start..(start + BLOCK + 1).min(points.len())].windows(2) {
                    // (the end as visit computes it too: its last bit can differ from the point's)
                    for p in [at(w[0], delta(w[0], w[1]), 1.0), w[1]] {
                        b = [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])];
                    }
                }
                boxes.push(b);
            }
        }
        Self { points, boxes, reach }
    }

    /// f(a segment, its length squared, the vector from q to its nearest point), in the line's order. near: segments
    /// farther than reach may be left out.
    fn visit(&self, q: P, near: bool, mut f: impl FnMut(P, f64, P)) {
        let mut scan = |points: &[P]| {
            for w in points.windows(2) {
                let d = delta(w[0], w[1]);
                let l2 = square(d).max(1e-12);
                let o = delta(w[0], q);
                f(d, l2, delta(q, at(w[0], d, ((o[0] * d[0] + o[1] * d[1]) / l2).clamp(0.0, 1.0))));
            }
        };
        if !near || self.boxes.is_empty() {
            return scan(self.points);
        }
        for (k, b) in self.boxes.iter().enumerate() {
            if b[0] - q[0] > self.reach || q[0] - b[2] > self.reach || b[1] - q[1] > self.reach || q[1] - b[3] > self.reach {
                continue;
            }
            let start = k * BLOCK;
            scan(&self.points[start..(start + BLOCK + 1).min(self.points.len())]);
        }
    }

    /// The side of q this line is on (+1 left of direction dir, -1 right); None: not beside it there.
    fn side(&self, q: P, dir: P, r: &Beside) -> Option<f64> {
        let (mut best, mut seg, mut seg2, mut to) = (f64::INFINITY, [0.0; 2], 0.0, [0.0; 2]);
        self.visit(q, true, |d, l2, v| {
            if v[0].abs() > self.reach || v[1].abs() > self.reach {
                return;
            }
            // (hypot, as np.hypot: ties at a shared vertex pick the same segment, the first)
            let dist = libm::hypot(v[0], v[1]);
            if dist < best {
                (best, seg, seg2, to) = (dist, d, l2, v);
            }
        });
        let m = seg2.sqrt();
        if !(best >= r.gap.0 && best <= r.gap.1) || (dir[0] * (seg[0] / m) + dir[1] * (seg[1] / m)).abs() < r.cos {
            return None;
        }
        let c = dir[0] * to[1] - dir[1] * to[0];
        Some(if c > 0.0 { 1.0 } else if c < 0.0 { -1.0 } else { 0.0 })
    }

    fn distance(&self, q: P, near: bool) -> f64 {
        let mut best = f64::INFINITY;
        self.visit(q, near, |_, _, v| best = best.min(square(v)));
        best.sqrt()
    }

    /// The median distance from a's points to this line where it is beside them, else from all of them.
    fn gap(&self, a: &[P]) -> f64 {
        let mut d: Vec<f64> = a.iter().map(|&p| self.distance(p, true)).filter(|&v| v <= self.reach).collect();
        if d.is_empty() {
            d.extend(a.iter().map(|&p| self.distance(p, false)));
        }
        let n = d.len();
        let (lower, middle, _) = d.select_nth_unstable_by(n / 2, f64::total_cmp);
        if n % 2 == 1 { *middle } else { (lower.iter().copied().fold(0.0, f64::max) + *middle) / 2.0 }
    }
}

/// (side, gap) of line b as road a's other carriageway, None where it is none: beside it at enough of a's samples, one
/// every 10 m or so. Points in metres.
pub fn measure(a: &[P], b: &[P], r: &Beside) -> Option<(f64, f64)> {
    if a.len() < 2 || b.len() < 2 {
        return None;
    }
    let total = a.windows(2).fold(0.0, |s, w| s + square(delta(w[0], w[1])).sqrt());
    if total < 1.0 || !total.is_finite() {
        return None;
    }
    let n = ((total / 10.0).floor() as usize).checked_add(1)?.max(2);
    let step = total / (n - 1) as f64;
    let target = Target::new(b, r.gap.1);
    let (mut count, mut sum) = (0usize, 0.0);
    // the segment a sample is on: of two that meet there, or after a point given twice, the later one
    let (mut j, mut start) = (0, 0.0);
    let mut d = delta(a[0], a[1]);
    let mut len = square(d).sqrt();
    for i in 0..n {
        let t = if i == n - 1 { total } else { i as f64 * step };
        while j + 2 < a.len() && start + len <= t {
            start += len;
            j += 1;
            d = delta(a[j], a[j + 1]);
            len = square(d).sqrt();
        }
        let q = if t >= total { a[a.len() - 1] } else { at(a[j], d, if len > 0.0 { (t - start) / len } else { 0.0 }) };
        let m = len.max(1e-9);
        if let Some(side) = target.side(q, [d[0] / m, d[1] / m], r) {
            count += 1;
            sum += side;
        } else if (count + n - 1 - i) as f64 / (n as f64) < r.share {
            return None;        // (too few even if all the others are)
        }
    }
    let side = sum / count as f64;
    (count as f64 / n as f64 >= r.share && side.abs() > 0.5).then(|| (side, target.gap(a)))
}

/// A group's line: its road, its points in the group's xy, its bounds and the nearest partner so far.
struct Line {
    road: usize,
    points: std::ops::Range<usize>,
    strict: bool,
    oneway: bool,
    min: P,
    max: P,
    best: Option<(f64, usize, f64)>,        // (side, road, gap)
}

impl Line {
    fn consider(&mut self, other: &Self, xy: &[P], r: &Beside) {
        if self.strict && !(self.oneway && other.oneway) {
            return;
        }
        let Some((side, gap)) = measure(&xy[self.points.clone()], &xy[other.points.clone()], r) else { return };
        // (of two as near the first of the layer, in whatever order they come here)
        if self.best.is_none_or(|(_, road, g)| gap < g || (gap == g && other.road < road)) {
            self.best = Some((side, other.road, gap));
        }
    }
}

/// Each line's nearest partner: the lines sorted along the group's longer side, so that only those near are compared.
fn nearest(lines: &mut [Line], xy: &[P], r: &Beside) {
    let reach = r.gap.1 + 1.0;      // (a metre more than needed, for rounding)
    let far = |k: usize| xy.iter().fold(0.0f64, |m, p| m.max(p[k].abs()));
    let along = usize::from(far(1) > far(0));
    let across = 1 - along;
    lines.sort_unstable_by(|a, b| a.min[along].total_cmp(&b.min[along]));
    for k in 0..lines.len() {
        let (a, rest) = lines[k..].split_first_mut().unwrap();
        for b in rest {
            if b.min[along] - a.max[along] > reach {
                break;
            }
            if b.min[across] - a.max[across] > reach || a.min[across] - b.max[across] > reach {
                continue;
            }
            a.consider(b, xy, r);
            b.consider(a, xy, r);
        }
    }
}

impl Dual<'_> {
    fn room(&self) -> Room {
        let w = self.rules.widths;
        Room { min_median: w.dual_min_median, min_w: w.dual_min_w, town_median: w.urban_median,
               town_max_w: w.urban_dual_max_w }
    }

    /// A carriageway's width beside its partner (true: w itself, its type kept).
    fn width(&self, sp: &Sp, w: f64, mapped: Mapped, p: &Partner) -> (f64, bool) {
        if mapped.any() {
            return (w, true);
        }
        let r = self.rules.widths;
        let town = sp.urban && sp.parking && p.gap <= r.urban_median_gap;
        if self.revamped.is_some() {
            let got = dualpair::width(&self.room(), p.gap, w, sp.lanes, p.width, p.lanes, town);
            return (got, got == w);
        }
        // np.clip(gap - URBAN_MEDIAN_M, w, URBAN_DUAL_MAX_W)
        let w = if town { pmin(pmax(w, p.gap - r.urban_median), r.urban_dual_max_w) } else { w };
        (r.cap(p.gap, w, None, None), false)
    }

    /// The class's width of a road made one-way.
    fn one_way(&self, sp: &Sp) -> f64 {
        self.rules.widths.cw(sp.cls, self.rules.built(sp.kind), sp.urban, None, true, sp.lanes.map(|v| v as f64), sp.link).0
    }

    /// A road beside its partner: what changed, and whether they divide a road (else two nameless ones only kept off each
    /// other, or a road that stays as it is).
    fn adjust(&self, sp: &mut Sp, road: &Road, p: &Partner) -> (Change, bool) {
        if road.name < 0 && !(self.revamped.is_some() && self.rules.widths.has(sp.cls, F_MOTORWAY)) {
            if (sp.width + p.width) / 2.0 + self.rules.widths.dual_min_median > p.gap {
                let lanes = |n: Option<i64>| n.map(|v| v as f64);
                sp.width = self.rules.widths.cap(p.gap, sp.width, lanes(sp.lanes), lanes(p.lanes));
                sp.w32 = false;
                return (Change::Width, false);
            }
            return (Change::Nothing, false);
        }
        let mut change = Change::Median;
        if !sp.oneway {
            if road.generated {
                return (Change::Nothing, false);
            }
            change = Change::OneWay;
            sp.oneway = true;
            sp.dir = if (p.side > 0.0) != self.left_hand { 1 } else { -1 };
            if sp.parking && !road.mapped.any() {
                sp.width = self.one_way(sp);
                sp.w32 = false;
            }
        }
        let keep = self.fit(sp, road, p);
        if road.name < 0 {
            return (if keep { Change::Nothing } else { Change::Width }, true);
        }
        sp.median = Some(p.gap);
        (change, true)
    }

    /// The spec's width beside its partner; whether it stayed.
    fn fit(&self, sp: &mut Sp, road: &Road, p: &Partner) -> bool {
        let (w, keep) = self.width(sp, sp.width, road.mapped, p);
        sp.width = w;
        sp.w32 &= keep;
        keep
    }

    /// roads.dual_carriageways on the specs in place. road(i): of a spec of a class in F_DUAL; line(i): its points
    /// (degrees).
    pub fn pair<L: Iterator<Item = P>>(&self, specs: &mut [Option<Sp>], road: &impl Fn(usize) -> Road,
                                       line: impl Fn(usize) -> L) -> Vec<Paired> {
        let r = self.rules.widths;
        let mut ids: Vec<(i64, usize, usize)> = specs.iter().enumerate().filter_map(|(i, sp)| {
            let sp = sp.as_ref().filter(|sp| r.has(sp.cls, F_DUAL))?;
            let name = road(i).name.max(-1);
            // (a motorway with a number and no name too, where the pairing tells its next piece from its other side: the
            // E6 at Vestby, GitHub #1252, 18 m wide each with 13 m between the centre lines)
            let nameless = || sp.oneway && !sp.link && (self.revamped.is_some() || !r.has(sp.cls, F_MOTORWAY));
            (name >= 0 || nameless()).then_some((name, sp.cls, i))
        }).collect();
        ids.sort_unstable();
        let mut pairs: Vec<Paired> = Vec::new();
        for group in ids.chunk_by(|a, b| (a.0, a.1) == (b.0, b.1)).filter(|g| g.len() > 1) {
            for (i, partner) in self.group(group, specs, road, &line) {
                let (change, divided) = self.adjust(specs[i].as_mut().unwrap(), &road(i), &partner);
                pairs.push(Paired { road: i, change, divided, partner });
            }
        }
        if self.revamped.is_some() {
            self.yielded(specs, &pairs, road);
        }
        pairs
    }

    /// The divided primaries built up on one side only, after the pairing: rural.
    pub fn one_sided(&self, specs: &mut [Option<Sp>], pairs: &[Paired], road: &impl Fn(usize) -> Road) {
        for p in pairs.iter().filter(|p| p.divided) {
            let (sp, road) = (specs[p.road].as_mut().unwrap(), road(p.road));
            if self.rules.widths.has(sp.cls, F_PRIMARY) && med_truthy(sp.median) && sp.urban && !road.both_sides {
                sp.rural(&self.rules, road.mapped);
                self.fit(sp, &road, &p.partner);
            }
        }
    }

    /// The roads of one name and class that have a partner among them.
    fn group<L: Iterator<Item = P>>(&self, ids: &[(i64, usize, usize)], specs: &[Option<Sp>],
                                    road: &impl Fn(usize) -> Road, line: &impl Fn(usize) -> L) -> Vec<(usize, Partner)> {
        let spec = |i: usize| specs[i].as_ref().unwrap();
        // in metres from the group's first point, at the group's mean latitude
        let mut xy: Vec<P> = Vec::new();
        let ranges: Vec<_> = ids.iter().map(|&(_, _, i)| {
            let start = xy.len();
            xy.extend(line(i));
            start..xy.len()
        }).collect();
        let Some(&origin) = xy.first() else { return Vec::new() };
        let lat: Vec<f64> = xy.iter().map(|p| p[1]).collect();
        let mean = np_sum(&lat) / lat.len() as f64;
        let m = [111320.0 * libm::cos(mean.to_radians()), 110540.0];
        let metres = |p: P| [(p[0] - origin[0]) * m[0], (p[1] - origin[1]) * m[1]];
        for p in &mut xy {
            *p = metres(*p);
        }
        let strict = |i: usize| self.rules.widths.has(spec(i).cls, F_TERTIARY) && road(i).strict;
        let mut found: Vec<(usize, Partner)> = Vec::new();
        let mut add = |i: usize, (side, index, gap): (f64, usize, f64)| {
            let other = spec(index);
            found.push((i, Partner { side, gap, index, width: self.own_width(other, &road(index)), lanes: other.lanes }));
        };
        if let Some(cell) = self.revamped {
            let points: Vec<Vec<P>> = ranges.into_iter().map(|r| xy[r].to_vec()).collect();
            let boxes = dualpair::boxes(&points);
            let inside = cell.map(|c| {
                let (a, b) = (metres([c[0], c[1]]), metres([c[2], c[3]]));
                [a[0], a[1], b[0], b[1]]
            });
            for (k, &(_, _, i)) in ids.iter().enumerate() {
                let strict = strict(i);
                let pair = dualpair::pair(&points, &boxes, k, self.beside.gap, self.beside.cos, self.beside.share, inside,
                                          |t| !strict || (spec(i).oneway && spec(ids[t].2).oneway));
                if let Some(p) = pair {
                    add(i, (p.side, ids[p.other].2, p.gap));
                }
            }
            return found;
        }
        let mut lines: Vec<Line> = ids.iter().zip(ranges).filter(|(_, r)| r.len() > 1).map(|(&(_, _, i), points)| {
            let bound = |f: fn(f64, f64) -> f64, k: usize| xy[points.clone()].iter().map(|p| p[k]).reduce(f).unwrap();
            Line { road: i, strict: strict(i), oneway: spec(i).oneway, min: [bound(f64::min, 0), bound(f64::min, 1)],
                   max: [bound(f64::max, 0), bound(f64::max, 1)], best: None, points }
        }).collect();
        nearest(&mut lines, &xy, &self.beside);
        for l in &lines {
            if let Some(best) = l.best {
                add(l.road, best);
            }
        }
        found
    }

    /// A partner's width: its own before the pairing. For the Revamped roads as adjust makes it, one-way.
    fn own_width(&self, sp: &Sp, road: &Road) -> f64 {
        if self.revamped.is_none() || sp.oneway || road.name < 0 || road.generated || !sp.parking || road.mapped.any() {
            return sp.width;
        }
        self.one_way(sp)
    }

    /// The roads whose partner has another partner: dualpair::yielded.
    fn yielded(&self, specs: &mut [Option<Sp>], pairs: &[Paired], road: &impl Fn(usize) -> Road) {
        let mut of = vec![usize::MAX; specs.len()];
        for p in pairs.iter().filter(|p| p.divided) {
            of[p.road] = p.partner.index;
        }
        let sized: Vec<f64> = pairs.iter().map(|p| specs[p.partner.index].as_ref().unwrap().width).collect();
        for (p, other) in pairs.iter().zip(sized) {
            if !p.divided || of[p.partner.index] == p.road || road(p.road).mapped.any() {
                continue;
            }
            let sp = specs[p.road].as_mut().unwrap();
            let w = dualpair::yielded(&self.room(), p.partner.gap, sp.width, sp.lanes, other);
            if w < sp.width {
                sp.width = w;
                sp.w32 = false;
            }
        }
    }
}

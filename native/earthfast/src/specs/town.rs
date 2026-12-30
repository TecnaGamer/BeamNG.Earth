//! The town test of roads.road_specs: a road is in town where the land along its centreline and beside it is built up.
//! No Python and no NumPy in here: the native server compiles this same file (world-server's terrain/roads/urban.rs).
use super::np_sum;

type P = [f64; 2];              // lon, lat

/// roads.py's constants of the test (_spec_prm).
#[derive(Clone, Copy)]
pub struct Town {
    pub sample_m: f64,          // URBAN_SAMPLE_M
    pub share: f64,             // URBAN_SHARE
    pub beside_m: f64,          // URBAN_BESIDE_M
    pub highway_m: f64,         // URBAN_HIGHWAY_BESIDE_M
    pub beside_share: f64,      // URBAN_BESIDE_SHARE
    pub both_share: f64,        // URBAN_BOTH_SHARE
    pub street_share: f64,      // REGIONAL_BESIDE_SHARE
    pub edge_m: f64,            // SPEC_EDGE_M
}

/// The points whose land cover is asked for: all roads' samples, then as many left and right of them; for European
/// roads also left and right at the street's edge.
#[derive(Default)]
pub struct Probes {
    pub points: Vec<P>,
    roads: Vec<(usize, bool)>,  // samples, whether a motorway or trunk road
    dist: Vec<f64>,
}

/// What the land cover says of one road.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Vote {
    pub urban: bool,
    pub both: bool,             // built up on both sides
    pub street: bool,           // of a village or subdivision: some built-up land beside it
    pub edge: Option<[f64; 2]>, // built-up shares left and right of a European street
}

impl Probes {
    /// The next road's samples (roads._urban_samples): at most town.sample_m apart, both ends kept. An empty line has none.
    pub fn road(&mut self, town: &Town, line: &[P], highway: bool) -> Result<(), &'static str> {
        let start = self.points.len();
        self.sample(line, town.sample_m)?;
        self.roads.push((self.points.len() - start, highway));
        Ok(())
    }

    fn sample(&mut self, ll: &[P], step_m: f64) -> Result<(), &'static str> {
        let Some((&first, &last)) = ll.first().zip(ll.last()) else { return Ok(()) };
        if ll.len() < 2 {
            self.points.push(first);
            return Ok(());
        }
        let (mut mn, mut mx) = (first[1], first[1]);
        for p in ll {
            if p[1] < mn || mn.is_nan() { mn = p[1] }
            if p[1] > mx || mx.is_nan() { mx = p[1] }
        }
        let sx = lon_m(0.5 * (mn + mx));
        self.dist.clear();
        self.dist.push(0.0);
        let mut total = 0.0f64;
        for w in ll.windows(2) {
            let (dx, dy) = ((w[1][0] - w[0][0]) * sx, (w[1][1] - w[0][1]) * LAT_M);
            total += (dx * dx + dy * dy).sqrt();
            self.dist.push(total);
        }
        if total < 1e-8 {
            self.points.push(first);
            return Ok(());
        }
        let count = ((total / step_m).ceil() as usize).wrapping_add(1).max(2);
        self.points.try_reserve(count).map_err(|_| "a road with too many town samples")?;
        let step = total / ((count - 1) as f64);
        let mut j = 0;
        for k in 0..count {
            let s = if k == count - 1 { total } else { (k as f64) * step };
            // np.interp, the samples ascending
            self.points.push(if s.is_nan() {
                [s, s]
            } else if s < self.dist[ll.len() - 1] {
                while self.dist[j + 1] <= s {
                    j += 1;
                }
                let at = |c: usize| between(s, self.dist[j], self.dist[j + 1], ll[j][c], ll[j + 1][c]);
                [at(0), at(1)]
            } else {
                last
            });
        }
        Ok(())
    }

    /// The points beside the samples (roads._beside), after the last road; frontage: the street's edges too.
    pub fn sides(&mut self, town: &Town, frontage: bool) -> Result<(), &'static str> {
        let n = self.points.len();
        let size = n.checked_mul(if frontage { 5 } else { 3 }).ok_or("too many town samples")?;
        self.points.try_reserve_exact(size - n).map_err(|_| "too many town samples")?;
        self.points.resize(size, [0.0; 2]);
        let mut start = 0;
        for &(count, highway) in &self.roads {
            let reach = if highway { town.highway_m } else { town.beside_m };
            beside(&mut self.points, n, start..start + count, &[reach, town.edge_m][..if frontage { 2 } else { 1 }],
                   &mut self.dist);
            start += count;
        }
        Ok(())
    }

    /// The roads' votes in turn, from one built-up flag per point.
    pub fn votes<'a>(&'a self, town: &'a Town, flags: &'a [bool]) -> Result<impl Iterator<Item = Vote> + 'a, &'static str> {
        if flags.len() != self.points.len() {
            return Err("one value per point");
        }
        let n = self.roads.iter().map(|r| r.0).sum();
        let mut start = 0;
        Ok(self.roads.iter().map(move |&(count, highway)| {
            start += count;
            town.vote(flags, n, start - count..start, highway)
        }))
    }
}

impl Town {
    /// flags: the n samples', then the sides'; at: the road's own samples.
    pub fn vote(&self, flags: &[bool], n: usize, at: std::ops::Range<usize>, highway: bool) -> Vote {
        let side = |k: usize| &flags[k * n + at.start..k * n + at.end];
        let share = |k: usize| k as f64 / at.len() as f64;
        let count = |v: &[bool]| share(v.iter().filter(|&&b| b).count());
        let (mut either, mut both) = (0, 0);
        for (&l, &r) in side(1).iter().zip(side(2)) {
            either += usize::from(l || r);
            both += usize::from(l && r);
        }
        let by = share(either);
        let both = share(both) >= self.both_share;
        Vote {
            // (a motorway's or trunk road's built-up land on both sides: WorldCover's built-up fringe of a wide rural
            // freeway's own pavement)
            urban: count(side(0)) >= self.share && by >= self.beside_share && (!highway || both),
            both,
            street: by >= self.street_share,
            edge: if flags.len() > 3 * n { Some([count(side(3)), count(side(4))]) } else { None },
        }
    }
}

const LAT_M: f64 = 110540.0;

fn lon_m(lat: f64) -> f64 {
    111320.0 * libm::cos(lat.to_radians())
}

/// np.interp between two points, x0 <= s < x1.
fn between(s: f64, x0: f64, x1: f64, f0: f64, f1: f64) -> f64 {
    if s == x0 {
        return f0;
    }
    let slope = (f1 - f0) / (x1 - x0);
    let mut r = slope * (s - x0) + f0;
    if r.is_nan() {
        r = slope * (s - x1) + f1;
        if r.is_nan() && f0 == f1 {
            r = f0;
        }
    }
    r
}

/// The points d m left and right of the samples at, for each d in ds, written n points further on each.
fn beside(points: &mut [P], n: usize, at: std::ops::Range<usize>, ds: &[f64], lat: &mut Vec<f64>) {
    let c = at.len();
    if c < 2 {
        for k in 1..=2 * ds.len() {
            points.copy_within(at.clone(), k * n + at.start);
        }
        return;
    }
    lat.clear();
    lat.extend(points[at.clone()].iter().map(|p| p[1]));
    let mx = lon_m(np_sum(lat) / (c as f64));
    let m = |p: P| [p[0] * mx, p[1] * LAT_M];
    for j in at.clone() {
        // np.gradient
        let (a, b) = (j.max(at.start + 1) - 1, (j + 1).min(at.end - 1));
        let (p, q) = (m(points[a]), m(points[b]));
        let w = if b - a == 1 { 1.0 } else { 2.0 };
        let t = [(q[0] - p[0]) / w, (q[1] - p[1]) / w];
        let h = libm::hypot(t[0], t[1]);
        let h = if h <= 1e-9 { 1e-9 } else { h };
        let t = [t[0] / h, t[1] / h];
        let p = points[j];
        for (k, d) in ds.iter().enumerate() {
            let off = [(-t[1] * d) / mx, (t[0] * d) / LAT_M];
            points[(2 * k + 1) * n + j] = [p[0] + off[0], p[1] + off[1]];
            points[(2 * k + 2) * n + j] = [p[0] - off[0], p[1] - off[1]];
        }
    }
}

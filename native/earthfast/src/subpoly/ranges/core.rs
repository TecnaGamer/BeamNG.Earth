//! Remap a segment's level ranges to another copy of the same line. The
//! per-ring scale and operation order match roads' original NumPy projection.
use crate::dm::{interp1, Dm};

const M: f64 = 111320.0;

// Decoded road cells are f64. For single-precision callers keep the original
// array arithmetic, including rounding the cumulative distance at each step.
macro_rules! precision {
    ($single:expr, $t:ident, $body:block) => {{
        if $single {
            type $t = f32;
            $body
        } else {
            type $t = f64;
            $body
        }
    }};
}

pub struct Metric {
    lon: Vec<f64>,
    lat: Vec<f64>,
    xy: Vec<[f64; 2]>,
    arc: Vec<f64>,
    cos: f64,
    single: bool,
}

#[derive(Debug)]
pub struct NoSegments;

impl Metric {
    pub fn new(lon: Vec<f64>, lat: Vec<f64>, cos: f64, single: bool) -> Self {
        let mut xy = Vec::with_capacity(lon.len());
        let mut arc = Vec::with_capacity(lon.len());
        precision!(single, T, {
            let mut total = 0.0 as T;
            let mut prev = [0.0 as T; 2];
            for (&x, &y) in lon.iter().zip(&lat) {
                let p = [x as T * (cos * M) as T, y as T * M as T];
                if !xy.is_empty() {
                    total += ((p[0] - prev[0]) as f64).dhypot((p[1] - prev[1]) as f64) as T;
                }
                prev = p;
                xy.push([p[0] as f64, p[1] as f64]);
                arc.push(total as f64);
            }
        });
        Self {
            lon,
            lat,
            xy,
            arc,
            cos,
            single,
        }
    }

    pub fn length(&self) -> Result<f64, NoSegments> {
        self.arc.last().copied().ok_or(NoSegments)
    }

    pub fn point(&self, f: f64) -> Result<[f64; 2], NoSegments> {
        let end = self.length()?;
        let station = precision!(self.single, T, { (f as T * end as T) as f64 });
        Ok([
            interp1(station, &self.arc, &self.lon),
            interp1(station, &self.arc, &self.lat),
        ])
    }

    /// One scan, no temporary vectors per endpoint. Equal distances retain
    /// the first segment. Like argmin, a first NaN wins over any finite value.
    pub fn project(&self, point: [f64; 2]) -> Result<(f64, f64), NoSegments> {
        if self.xy.len() < 2 {
            return Err(NoSegments);
        }
        precision!(self.single, T, {
            // The point uses (lon * cos) * M, unlike the ring's lon * (cos * M).
            let px = (point[0] * self.cos * M) as T;
            let py = (point[1] * M) as T;
            let mut best = T::INFINITY;
            let mut k = 0;
            let mut t_best = 0.0;
            for (i, pair) in self.xy.windows(2).enumerate() {
                let [x, y] = pair[0].map(|v| v as T);
                let dx = pair[1][0] as T - x;
                let dy = pair[1][1] as T - y;
                let len2 = (dx * dx + dy * dy).max(1e-12);
                let t = (((px - x) * dx + (py - y) * dy) / len2).clamp(0.0, 1.0);
                let ex = x + t * dx - px;
                let ey = y + t * dy - py;
                let d2 = ex * ex + ey * ey;
                if i == 0 || d2 < best || d2.is_nan() {
                    k = i;
                    best = d2;
                    t_best = t;
                    if best.is_nan() {
                        break;
                    }
                }
            }
            let s = self.arc[k] as T;
            let end = self.arc[self.arc.len() - 1] as T;
            let fraction =
                (s + t_best * (self.arc[k + 1] as T - s)) / if end < 1e-9 { 1e-9 } else { end };
            Ok(((best as f64).sqrt(), fraction as f64))
        })
    }

    fn vertex(&self, i: usize) -> [f64; 2] {
        [self.lon[i], self.lat[i]]
    }
}

pub struct Mapping<'a> {
    home: &'a Metric,
    mine: &'a Metric,
    tol: f64,
    start: f64,
    stop: f64,
    on_start: bool,
    on_stop: bool,
}

pub enum Range {
    Original,
    Drop,
    Keep(f64, f64),
}

impl<'a> Mapping<'a> {
    /// Each end of the shorter extent must lie on the other copy. A
    /// disconnected or reversed line leaves the entire source list unchanged.
    pub fn new(home: &'a Metric, mine: &'a Metric, tol: f64) -> Result<Option<Self>, NoSegments> {
        if mine.lon.is_empty() {
            return Err(NoSegments);
        }
        let (a, h0) = home.project(mine.vertex(0))?;
        let (b, h1) = home.project(mine.vertex(mine.lon.len() - 1))?;
        let on_start = a <= tol;
        let on_stop = b <= tol;
        if (!on_start && mine.project(home.vertex(0))?.0 > tol)
            || (!on_stop && mine.project(home.vertex(home.lon.len() - 1))?.0 > tol)
        {
            return Ok(None);
        }
        let start = if on_start { h0 } else { 0. };
        let stop = if on_stop { h1 } else { 1. };
        if stop <= start {
            return Ok(None);
        }
        Ok(Some(Self {
            home,
            mine,
            tol,
            start,
            stop,
            on_start,
            on_stop,
        }))
    }

    pub fn remap(&self, a: f64, b: f64) -> Result<Range, NoSegments> {
        if b <= self.start || a >= self.stop {
            return Ok(Range::Drop);
        }
        let start = if self.on_start && a <= self.start {
            0.
        } else {
            let (d, f) = self.mine.project(self.home.point(a)?)?;
            if d > self.tol {
                return Ok(Range::Original);
            }
            f
        };
        let stop = if self.on_stop && b >= self.stop {
            1.
        } else {
            let (d, f) = self.mine.project(self.home.point(b)?)?;
            if d > self.tol {
                return Ok(Range::Original);
            }
            f
        };
        Ok(if stop > start {
            Range::Keep(start, stop)
        } else {
            Range::Drop
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn line(x: &[f64]) -> Metric {
        Metric::new(x.to_vec(), vec![0.; x.len()], 1., false)
    }

    #[test]
    fn clips_and_drops_outside_copy() {
        let home = line(&[0., 4.]);
        let mine = line(&[1., 3.]);
        let map = Mapping::new(&home, &mine, 0.).unwrap().unwrap();
        assert!(matches!(map.remap(0., 0.25), Ok(Range::Drop)));
        assert!(matches!(map.remap(0., 0.5), Ok(Range::Keep(0., 0.5))));
        assert!(matches!(map.remap(0.5, 1.), Ok(Range::Keep(0.5, 1.))));
    }

    #[test]
    fn repeated_and_reversed_segments() {
        let line_a = line(&[0., 1., 1., 0.]);
        assert_eq!(line_a.project([0.5, 0.]).unwrap(), (0., 0.25));
        assert!(Mapping::new(&line(&[0., 1.]), &line(&[1., 0.]), 0.)
            .unwrap()
            .is_none());
        assert!(line(&[1.]).project([1., 1.]).is_err());
    }
}

//! Clearance of a tunnel end against the ground roads crossing its tube.
//! Input is lon/lat. Each end has its own local metre frame.
use crate::dm::Dm;
use crate::levels::np_sum;

pub type P = [f64; 2];
const M: f64 = 111320.;

pub fn length(ring: &[P]) -> f64 {
    let kx = M * ring[0][1].to_radians().dcos();
    let steps: Vec<_> = ring
        .windows(2)
        .map(|p| ((p[1][0] - p[0][0]) * kx).dhypot((p[1][1] - p[0][1]) * M))
        .collect();
    np_sum(&steps)
}

fn sub(a: P, b: P) -> P {
    [a[0] - b[0], a[1] - b[1]]
}
fn det(a: P, b: P) -> f64 {
    a[0] * b[1] - a[1] * b[0]
}

/// No Cartesian product arrays. A nonparallel contact at a vertex counts.
pub fn crosses(a: &[P], b: &[P]) -> bool {
    a.windows(2).any(|pa| {
        let r = sub(pa[1], pa[0]);
        b.windows(2).any(|pb| {
            let s = sub(pb[1], pb[0]);
            let den = det(r, s);
            if den.abs() <= 1e-12 {
                return false;
            }
            let w = sub(pb[0], pa[0]);
            (0.0..=1.0).contains(&(det(w, s) / den)) && (0.0..=1.0).contains(&(det(w, r) / den))
        })
    })
}

pub struct Settings {
    pub join: f64,
    pub clear: f64,
    pub max_extension: f64,
    pub grade: f64,
}

struct Segment {
    a: P,
    d: P,
    len2: f64,
}

struct Crossing {
    segments: Vec<Segment>,
    needs: [f64; 3],
}

impl Crossing {
    fn distance(&self, p: P) -> f64 {
        let mut best = f64::INFINITY;
        for seg in &self.segments {
            let Segment { a, d, len2 } = *seg;
            let q = sub(p, a);
            let t = ((q[0] * d[0] + q[1] * d[1]) / len2).clamp(0., 1.);
            let z = (a[0] + t * d[0] - p[0]).dhypot(a[1] + t * d[1] - p[1]);
            if z.is_nan() {
                return z;
            }
            best = best.min(z);
        }
        best
    }
}

pub struct Portal {
    origin: P,
    kx: f64,
    line: Vec<P>,
    outward: P,
    side: P,
    reach: f64,
    crossings: Vec<Crossing>,
}

impl Portal {
    pub fn at(ring: &[P], start: bool, half: f64, cfg: &Settings) -> Option<Self> {
        let origin = if start { *ring.first()? } else { *ring.last()? };
        let kx = M * origin[1].to_radians().dcos();
        let line: Vec<_> = ring
            .iter()
            .map(|p| [(p[0] - origin[0]) * kx, (p[1] - origin[1]) * M])
            .collect();
        // Walk inward to the first vertex at least 3 m from this end by
        // station. For a short line use its far end, as searchsorted does.
        let at = |i: usize| line[if start { i } else { line.len() - 1 - i }];
        let mut distance = 0.;
        let mut q = at(0);
        for j in 1..line.len() {
            let next = at(j);
            distance += (next[0] - q[0]).dhypot(next[1] - q[1]);
            q = next;
            if distance >= 3. || distance.is_nan() {
                break;
            }
        }
        if distance < 1. {
            return None;
        }
        let norm = q[0].dhypot(q[1]).max(1e-9);
        let outward = [-q[0] / norm, -q[1] / norm];
        let side = [-outward[1] * half, outward[0] * half];
        let reach = (half + cfg.max_extension + 40.) / M;
        Some(Self {
            origin,
            kx,
            line,
            outward,
            side,
            reach,
            crossings: Vec::new(),
        })
    }

    pub fn near(&self, [minx, maxx, miny, maxy]: [f64; 4]) -> bool {
        let [x, y] = self.origin;
        miny <= y + self.reach
            && maxy >= y - self.reach
            && (minx - x) * self.kx / M <= self.reach
            && (x - maxx) * self.kx / M <= self.reach
    }

    pub fn consider(&mut self, mut road: Vec<P>, half: f64, cfg: &Settings) {
        for p in &mut road {
            *p = [
                (p[0] - self.origin[0]) * self.kx,
                (p[1] - self.origin[1]) * M,
            ];
        }
        if !crosses(&self.line, &road) {
            return;
        }
        // Prepare the projection once for all extension distances and all
        // three clearance samples (centre and both edges of the frame).
        let segments = road
            .windows(2)
            .map(|w| {
                let d = sub(w[1], w[0]);
                Segment {
                    a: w[0],
                    d,
                    len2: (d[0] * d[0] + d[1] * d[1]).max(1e-9),
                }
            })
            .collect();
        let crossing = Crossing {
            segments,
            needs: [half + cfg.grade, half + cfg.clear, half + cfg.clear],
        };
        if crossing.distance([0., 0.]) < cfg.join {
            return;
        }
        self.crossings.push(crossing);
    }

    fn clear(&self, centre: P) -> bool {
        let [x, y] = centre;
        let [a, b] = self.side;
        let points = [centre, [x + a, y + b], [x - a, y - b]];
        !self.crossings.iter().any(|r| {
            points
                .iter()
                .zip(r.needs)
                .any(|(&p, need)| r.distance(p) < need)
        })
    }

    /// Extend by the first whole metre that clears the frame. Add points at
    /// most four metres apart. If it never clears, leave this end untouched.
    pub fn extend(&self, ring: &mut Vec<P>, start: bool, cfg: &Settings) -> bool {
        if self.clear([0., 0.]) {
            return false;
        }
        let mut ext = 1.;
        while ext < cfg.max_extension + 1e-6 {
            let d = [self.outward[0] * ext, self.outward[1] * ext];
            if self.clear(d) {
                let n = (ext / 4.).ceil() as usize;
                let add = (1..=n).map(|i| {
                    let f = i as f64 / n as f64;
                    [
                        d[0] * f / self.kx + self.origin[0],
                        d[1] * f / M + self.origin[1],
                    ]
                });
                if start {
                    ring.splice(0..0, add.rev());
                } else {
                    ring.extend(add);
                }
                return true;
            }
            ext += 1.;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const CFG: Settings = Settings {
        join: 1.5,
        clear: 1.,
        max_extension: 25.,
        grade: 12.,
    };

    #[test]
    fn crossing_threshold_and_contacts() {
        let a = [[0., 0.], [1., 0.]];
        assert!(crosses(&a, &[[1., 0.], [1., 1.]]));
        assert!(!crosses(&a, &a));
        assert!(!crosses(&a, &[[0., 0.], [1., 1e-12]]));
    }
    #[test]
    fn extension_is_bounded_and_evenly_sampled() {
        let mut ring = vec![[0., -40. / M], [0., 7. / M]];
        let mut p = Portal::at(&ring, false, 4., &CFG).unwrap();
        p.consider(vec![[-50. / M, 0.], [50. / M, 0.]], 4., &CFG);
        assert!(p.extend(&mut ring, false, &CFG));
        let end = ring.last().unwrap()[1] * M;
        assert!((16.0..=17.0).contains(&end));
        assert!(ring[1..].windows(2).all(|w| (w[1][1] - w[0][1]) * M <= 4.));
    }
    #[test]
    fn joined_and_too_short_stay_put() {
        let mut tube = vec![[0., -40. / M], [0., 1. / M]];
        let mut p = Portal::at(&tube, false, 5., &CFG).unwrap();
        p.consider(vec![[-10. / M, 0.], [10. / M, 0.]], 8., &CFG);
        assert!(!p.extend(&mut tube, false, &CFG));
        assert!(Portal::at(&tube[..1], true, 5., &CFG).is_none());
    }
}

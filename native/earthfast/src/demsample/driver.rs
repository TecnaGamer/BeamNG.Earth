//! Traversal state for one sample. A suspended group owns its points and
//! partial result. No tile, Python reference or array borrow crosses a fetch.
use super::{plan, Cfg, Plan, PlanErr, MAX_DEPTH};

type Group = (Vec<usize>, Vec<f64>, Vec<f64>);
type Key = (i64, i64, i64);

enum Parent {
    Split {
        out: Vec<f64>,
        current: Vec<usize>,
        rest: std::vec::IntoIter<Group>,
    },
    Mixed {
        out: Vec<f64>,
        valid: Vec<bool>,
    },
}

pub(super) struct Mosaic {
    pub fx: Vec<f64>,
    pub fy: Vec<f64>,
    pub nx: usize,
    pub read: Vec<bool>,
    pub out: Vec<f64>,
    pub count: usize,
}

pub(super) struct Caps {
    pub valid: Vec<bool>,
    // The root re-reads the caller's coordinates after polar sampling.
    pub group: Option<(Vec<f64>, Vec<f64>)>,
}

pub(super) enum Request {
    Tiles(Mosaic, Vec<Key>),
    Polar(Caps, Vec<f64>, Vec<f64>),
    Done(Vec<f64>),
}

#[derive(Default)]
pub(super) struct Traversal {
    parents: Vec<Parent>,
    depth: u32,
}

impl Traversal {
    pub fn sample(&mut self, cfg: &Cfg, lat: Vec<f64>, lon: Vec<f64>) -> Result<Request, PlanErr> {
        if lat.iter().all(|v| v.abs() < cfg.from_lat) {
            return self.inside(cfg, lat, lon);
        }
        let valid: Vec<_> = lat.iter().map(|v| v.abs() < cfg.from_lat).collect();
        let outside = |values: &[f64]| {
            values
                .iter()
                .zip(&valid)
                .filter_map(|(&v, &keep)| (!keep).then_some(v))
                .collect()
        };
        let args = (outside(&lat), outside(&lon));
        let group = (self.depth != 0).then_some((lat, lon));
        Ok(Request::Polar(Caps { valid, group }, args.0, args.1))
    }

    pub fn mixed(
        &mut self,
        cfg: &Cfg,
        valid: Vec<bool>,
        out: Vec<f64>,
        lat: Vec<f64>,
        lon: Vec<f64>,
    ) -> Result<Request, PlanErr> {
        // Compact the original buffers without reclassifying caller mutations.
        let compact = |mut values: Vec<f64>| {
            let mut mask = valid.iter();
            values.retain(|_| *mask.next().unwrap());
            values
        };
        let (lat, lon) = (compact(lat), compact(lon));
        self.parents.push(Parent::Mixed { out, valid });
        self.inside(cfg, lat, lon)
    }

    fn inside(&mut self, cfg: &Cfg, lat: Vec<f64>, lon: Vec<f64>) -> Result<Request, PlanErr> {
        if lat.is_empty() {
            return self.complete(cfg, lat);
        }
        let next = plan(cfg, &lat, &lon)?;
        drop(lon);
        match next {
            Plan::Box {
                fx,
                fy,
                tx0,
                ty0,
                nx,
                ny,
                read,
            } => {
                let mut keys = Vec::new();
                let n = 1i64 << cfg.zoom;
                for row in 0..ny {
                    for col in 0..nx {
                        if read[(row * nx + col) as usize] {
                            keys.push((cfg.zoom as i64, (tx0 + col).rem_euclid(n), ty0 + row));
                        }
                    }
                }
                let mosaic = Mosaic {
                    fx,
                    fy,
                    nx: nx as usize,
                    read,
                    out: lat,
                    count: keys.len(),
                };
                Ok(Request::Tiles(mosaic, keys))
            }
            Plan::Split(groups) => {
                if self.depth >= MAX_DEPTH {
                    return Err(PlanErr::Depth);
                }
                self.depth += 1;
                let mut rest = groups.into_iter();
                let (current, la, lo) = rest.next().ok_or(PlanErr::Fill)?;
                self.parents.push(Parent::Split {
                    out: lat,
                    current,
                    rest,
                });
                self.sample(cfg, la, lo)
            }
        }
    }

    /// The most points one step of `complete` works on: the next group's, or those of the results it fills before.
    pub fn next_points(&self) -> usize {
        let mut most = 0;
        for parent in self.parents.iter().rev() {
            match parent {
                Parent::Mixed { out, .. } => most = most.max(out.len()),
                Parent::Split { out, rest, .. } => match rest.as_slice().first() {
                    Some((points, _, _)) => return most.max(points.len()),
                    None => most = most.max(out.len()),
                },
            }
        }
        most
    }

    pub fn complete(&mut self, cfg: &Cfg, mut heights: Vec<f64>) -> Result<Request, PlanErr> {
        while let Some(parent) = self.parents.pop() {
            match parent {
                Parent::Mixed { mut out, valid } => {
                    let mut src = heights.into_iter();
                    for (slot, keep) in out.iter_mut().zip(valid) {
                        if keep {
                            *slot = src.next().unwrap();
                        }
                    }
                    heights = out;
                }
                Parent::Split {
                    mut out,
                    current,
                    mut rest,
                } => {
                    for (i, h) in current.into_iter().zip(heights) {
                        out[i] = h;
                    }
                    if let Some((current, la, lo)) = rest.next() {
                        self.parents.push(Parent::Split { out, current, rest });
                        return self.sample(cfg, la, lo);
                    }
                    self.depth -= 1;
                    heights = out;
                }
            }
        }
        Ok(Request::Done(heights))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_reassembles_in_input_order_and_drops_finished_groups() {
        let cfg = Cfg {
            zoom: 8,
            tile: 8,
            from_lat: 84.9,
            max_tiles: 9,
            sparse_min: 16,
            sparse_ratio: 4,
            sparse_group: 2,
        };
        let mut s = Traversal::default();
        let mut req = s.sample(&cfg, vec![20.; 3], vec![30., -30., 30.]).unwrap();
        let mut batch = 0;
        loop {
            match req {
                Request::Tiles(m, keys) => {
                    assert_eq!(m.count, keys.len());
                    batch += 1;
                    // (after the first group the second's two points; after the last the whole result's three)
                    assert_eq!(s.next_points(), if batch == 1 { 2 } else { 3 });
                    req = s.complete(&cfg, vec![batch as f64; m.out.len()]).unwrap();
                }
                Request::Done(out) => {
                    assert_eq!(out, [2., 1., 2.]);
                    assert!(s.parents.is_empty());
                    assert_eq!(s.depth, 0);
                    assert_eq!(s.next_points(), 0);
                    break;
                }
                _ => panic!("unexpected polar request"),
            }
        }
    }
}

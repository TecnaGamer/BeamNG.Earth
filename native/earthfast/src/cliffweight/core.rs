//! Distant rock weights on the original height lattice, including simplified tiles.
#[derive(Debug, PartialEq)]
pub enum Error {
    Shape,
    Index {
        index: i64,
        axis: usize,
        size: usize,
    },
}

pub struct Mesh<'a> {
    pub planar: &'a [[f64; 2]],
    pub up: &'a [f64],
}

pub enum Rises<'a> {
    Single(&'a [f32]),
    Double(&'a [f64]),
}

pub struct Apron {
    pub mask: Vec<bool>,
    pub radius: usize,
    pub sigma: f64,
}

fn index(x: f64, n: usize, axis: usize) -> Result<usize, Error> {
    let v = (x * (n - 1) as f64).round_ties_even();
    bounded(v, n, axis)
}
fn bounded(v: f64, n: usize, axis: usize) -> Result<usize, Error> {
    let i = if v.is_finite() && v < i64::MAX as f64 {
        v as i64
    } else {
        i64::MIN
    };
    let j = if i < 0 { n as i64 + i } else { i };
    if j < 0 || j as usize >= n {
        return Err(Error::Index {
            index: i,
            axis,
            size: n,
        });
    }
    Ok(j as usize)
}

fn cell([x, y]: [f64; 2], n: usize) -> Result<(usize, usize), Error> {
    let row = index(y, n, 0)?;
    Ok((row, index(x, n, 1)?))
}

/// Whether planar coordinates and vertical normals arrived as binary32.
#[derive(Default, Clone, Copy)]
pub struct Precision {
    pub planar: bool,
    pub up: bool,
}
impl Precision {
    fn cell(self, xy: [f64; 2], n: usize) -> Result<(usize, usize), Error> {
        if self.planar {
            let scaled = xy.map(|v| (v as f32 * (n - 1) as f32).round_ties_even() as f64);
            Ok((bounded(scaled[1], n, 0)?, bounded(scaled[0], n, 1)?))
        } else {
            cell(xy, n)
        }
    }
    fn ramp(self, up: f64, limit: f64, width: f64) -> f64 {
        if self.up {
            ((limit as f32 - up as f32) / width as f32).clamp(0., 1.) as f64
        } else {
            ((limit - up) / width).clamp(0., 1.)
        }
    }
}

impl Mesh<'_> {
    fn check(&self, n: usize) -> Result<usize, Error> {
        if n < 2 || self.up.len() != self.planar.len() {
            return Err(Error::Shape);
        }
        n.checked_mul(n)
            .filter(|&count| count <= isize::MAX as usize)
            .ok_or(Error::Shape)
    }

    /// Hand the mask back to the caller for dilation and cancellable blur.
    pub fn apron(&self, n: usize, step: f64) -> Result<Apron, Error> {
        self.apron_typed(n, step, Precision::default())
    }
    pub fn apron_typed(&self, n: usize, step: f64, precision: Precision) -> Result<Apron, Error> {
        let count = self.check(n)?;
        if !step.is_finite() || step <= 0. {
            return Err(Error::Shape);
        }
        let mut mask = Vec::new();
        mask.try_reserve_exact(count).map_err(|_| Error::Shape)?;
        mask.resize(count, false);
        for (&xy, &up) in self.planar.iter().zip(self.up) {
            if up < if precision.up { 0.38_f32 as f64 } else { 0.38 } {
                let (y, x) = precision.cell(xy, n)?;
                mask[y * n + x] = true;
            }
        }
        Ok(Apron {
            mask,
            radius: (22. / step).round_ties_even().max(1.) as usize,
            sigma: (12. / step).max(1.),
        })
    }

    pub fn wall(&self, n: usize, size: f64, field: &[f32]) -> Result<Vec<f64>, Error> {
        self.wall_typed(n, size, field, Precision::default())
    }
    pub fn wall_typed(
        &self,
        n: usize,
        size: f64,
        field: &[f32],
        precision: Precision,
    ) -> Result<Vec<f64>, Error> {
        if self.check(n)? != field.len() {
            return Err(Error::Shape);
        }
        self.planar
            .iter()
            .zip(self.up)
            .map(|(&xy, &up)| {
                let (y, x) = precision.cell(xy, n)?;
                // The blur and coverage are single precision until the slope floor.
                let coverage = ((field[y * n + x] - 0.045) / 0.82).clamp(0., 1.) as f64;
                let floor = precision.ramp(up, 0.66, 0.16);
                let coverage = if coverage < floor { floor } else { coverage };
                let [u, v] = xy;
                let blend = if precision.planar {
                    let (u, v) = (u as f32, v as f32);
                    (u.min(1. - u).min(v.min(1. - v)) * size as f32 / 22.).clamp(0., 1.) as f64
                } else {
                    (u.min(1. - u).min(v.min(1. - v)) * size / 22.).clamp(0., 1.)
                };
                let wall = precision.ramp(up, 0.89, 0.39);
                let lip = precision.ramp(up, 0.99, 0.22);
                if precision.up {
                    // The coverage difference is evaluated before multiplying by the edge blend.
                    let delta = coverage as f32 - wall as f32;
                    if precision.planar {
                        return Ok(((wall as f32 + blend as f32 * delta) * lip as f32) as f64);
                    }
                    return Ok((wall + blend * f64::from(delta)) * lip);
                }
                Ok((wall + blend * (coverage - wall)) * lip)
            })
            .collect()
    }

    /// Gather incident rises directly. No padded field or grid of maxima.
    pub fn ledge(&self, m: usize, step: f64, rise: Rises<'_>) -> Result<Option<Vec<f64>>, Error> {
        self.ledge_typed(m, step, rise, Precision::default())
    }
    pub fn ledge_typed(
        &self,
        m: usize,
        step: f64,
        rise: Rises<'_>,
        precision: Precision,
    ) -> Result<Option<Vec<f64>>, Error> {
        match rise {
            Rises::Single(data) => self.gather(m, step, data, true, precision),
            Rises::Double(data) => self.gather(m, step, data, false, precision),
        }
    }

    fn gather<T: Copy + Into<f64>>(
        &self,
        m: usize,
        step: f64,
        rise: &[T],
        single: bool,
        precision: Precision,
    ) -> Result<Option<Vec<f64>>, Error> {
        let n = m.checked_add(1).ok_or(Error::Shape)?;
        self.check(n)?;
        if m * m != rise.len() {
            return Err(Error::Shape);
        }
        let threshold = 3. * step * step;
        let threshold = if single {
            threshold as f32 as f64
        } else {
            threshold
        };
        if rise
            .iter()
            .filter(|&&v| v.into() >= threshold)
            .take(8)
            .count()
            < 8
        {
            return Ok(None);
        }
        let mut result = Vec::with_capacity(self.up.len());
        for (&xy, &up) in self.planar.iter().zip(self.up) {
            let (y, x) = precision.cell(xy, n)?;
            // Squared rises are nonnegative. At an edge, repeating the last
            // incident value has the same maximum as including the zero pad.
            let top = y.saturating_sub(1) * m;
            let bottom = y.min(m - 1) * m;
            let left = x.saturating_sub(1);
            let right = x.min(m - 1);
            let a = rise[top + left].into();
            let b = rise[bottom + left].into();
            let c = rise[top + right].into();
            let d = rise[bottom + right].into();
            let peak = if a.is_nan() || b.is_nan() || c.is_nan() || d.is_nan() {
                [a, b, c, d]
                    .into_iter()
                    .find(|v| v.is_nan())
                    .unwrap_or(f64::NAN)
            } else {
                a.max(b).max(c.max(d))
            };
            // Match the source grid through sqrt and the corner ramp.
            let ramp = if single {
                let corner = step as f32 / ((step * step) as f32 + peak as f32).sqrt();
                ((0.61 - corner) / 0.11).clamp(0., 1.) as f64
            } else {
                let corner = step / (step * step + peak).sqrt();
                ((0.61 - corner) / 0.11).clamp(0., 1.)
            };
            let lip = precision.ramp(up, 0.99, 0.21);
            result.push(if single && precision.up {
                (lip as f32 * ramp as f32) as f64
            } else {
                lip * ramp
            });
        }
        Ok(Some(result))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn nearest_even_and_negative() {
        assert_eq!(cell([0.125, 0.375], 5), Ok((2, 0)));
        assert_eq!(cell([-0.25, 1.], 5), Ok((4, 4)));
        assert_eq!(
            cell([1.5, 0.], 5),
            Err(Error::Index {
                index: 6,
                axis: 1,
                size: 5
            })
        );
    }
    #[test]
    fn shared_border_ignores_apron() {
        let mesh = Mesh {
            planar: &[[0., 0.5], [0.5, 0.5]],
            up: &[0.72, 0.72],
        };
        let a = mesh.wall(3, 44., &[0.; 9]).unwrap();
        let b = mesh.wall(3, 44., &[1.; 9]).unwrap();
        assert_eq!(a[0], b[0]);
        assert_eq!((a[1], b[1]), (0., 1.));
    }
    #[test]
    fn strict_core_and_even_radius() {
        let mesh = Mesh {
            planar: &[[0., 0.], [1., 1.]],
            up: &[0.38, 0.37],
        };
        let a = mesh.apron(2, 8.8).unwrap();
        assert_eq!(a.mask, [false, false, false, true]);
        assert_eq!(a.radius, 2);
    }
    #[test]
    fn count_before_sampling() {
        let mesh = Mesh {
            planar: &[[0., 0.]],
            up: &[0.45],
        };
        let mut grid = [3_f32; 9];
        grid[0] = 0.;
        grid[1] = 0.;
        assert_eq!(mesh.ledge(3, 1., Rises::Single(&grid)), Ok(None));
        grid[1] = 3.;
        assert_eq!(mesh.ledge(3, 1., Rises::Single(&grid)), Ok(Some(vec![0.])));
    }
    #[test]
    fn missing_corner_propagates() {
        let mesh = Mesh {
            planar: &[[0.5, 0.5], [1., 1.]],
            up: &[0.45, 0.45],
        };
        let mut grid = [9_f64; 16];
        grid[5] = f64::NAN;
        let w = mesh.ledge(4, 1., Rises::Double(&grid)).unwrap().unwrap();
        assert!(w[0].is_nan());
        assert_eq!(w[1], 1.);
        assert_eq!(mesh.wall(2, 10., &[0.; 3]), Err(Error::Shape));
    }
}

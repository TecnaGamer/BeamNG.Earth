//! Far vehicles need small collision meshes. On Windows building collision for
//! a single large mesh stalls the game, so share fixed cells between islands.
pub type Bounds = (f64, f64, f64, f64);
pub const STEP: f64 = 8.;
pub const SNAP: f64 = 128.;
pub const MAX_SIDE: f64 = 1280.;
pub const PIECE: f64 = 128.;
pub const MATERIAL: &str = "bngEarthFar_v3";

pub fn snap((x0, y0, x1, y1): Bounds) -> Bounds {
    fn axis(lo: f64, hi: f64) -> (f64, f64) {
        let mid = (lo + hi) / 2.;
        let half = ((hi - lo) / 2.).min(MAX_SIDE / 2.);
        (
            ((mid - half) / SNAP).floor() * SNAP,
            ((mid + half) / SNAP).ceil() * SNAP,
        )
    }
    let (x0, x1) = axis(x0, x1);
    let (y0, y1) = axis(y0, y1);
    (x0, y0, x1, y1)
}

#[derive(Debug)]
pub enum Error {
    Division,
    Nan,
    Infinite,
    TooLarge,
}

fn rounded(a: f64, step: f64) -> Result<f64, Error> {
    if step == 0. {
        return Err(Error::Division);
    }
    let v = (a / step).round_ties_even();
    if v.is_nan() {
        return Err(Error::Nan);
    }
    if !v.is_finite() {
        return Err(Error::Infinite);
    }
    Ok(v)
}

// Match linspace, including the exact endpoint and subnormal spacing.
fn axis(lo: f64, hi: f64, spacing: f64) -> Result<Vec<f64>, Error> {
    let count = rounded(hi - lo, spacing)?.max(1.) as usize;
    let n = count.checked_add(1).ok_or(Error::TooLarge)?;
    let mut values = Vec::new();
    values.try_reserve_exact(n).map_err(|_| Error::TooLarge)?;
    let delta = (hi - lo) / count as f64;
    for i in 0..count {
        let offset = if delta == 0. {
            i as f64 / count as f64 * (hi - lo)
        } else {
            i as f64 * delta
        };
        values.push(offset + lo);
    }
    values.push(hi);
    Ok(values)
}

pub struct Grid {
    pub x: Vec<f64>,
    pub y: Vec<f64>,
}
impl Grid {
    pub fn new((x0, y0, x1, y1): Bounds, step: f64) -> Result<Self, Error> {
        Ok(Self {
            x: axis(x0, x1, step)?,
            y: axis(y0, y1, step)?,
        })
    }
    pub fn pieces(&self) -> impl Iterator<Item = Bounds> + '_ {
        self.y
            .windows(2)
            .flat_map(|y| self.x.windows(2).map(move |x| (x[0], y[0], x[1], y[1])))
    }
    pub fn points(&self) -> Result<(Vec<f64>, Vec<f64>), Error> {
        let n = self
            .x
            .len()
            .checked_mul(self.y.len())
            .ok_or(Error::TooLarge)?;
        let (mut x, mut y) = (Vec::new(), Vec::new());
        x.try_reserve_exact(n).map_err(|_| Error::TooLarge)?;
        y.try_reserve_exact(n).map_err(|_| Error::TooLarge)?;
        for &row in &self.y {
            x.extend_from_slice(&self.x);
            y.resize(x.len(), row);
        }
        Ok((x, y))
    }
}

pub fn cell(x: f64, y: f64, side: f64) -> Result<String, Error> {
    fn name(v: f64) -> String {
        if v < 0. {
            format!("m{:.0}", -v)
        } else if v == 0. {
            "0".into()
        } else {
            format!("{v:.0}")
        }
    }
    Ok(format!(
        "{}_{}",
        name(rounded(x, side)?),
        name(rounded(y, side)?)
    ))
}

pub struct Tile {
    pub path: String,
    pub area: Bounds,
    pub done: bool,
}
impl Tile {
    pub fn centre(&self) -> (f64, f64) {
        let (x, y, u, v) = self.area;
        ((x + u) / 2., (y + v) / 2.)
    }
    pub fn window(&self, area: Bounds, step: f64) -> (usize, usize, usize, usize) {
        let (x, y, u, v) = self.area;
        let ix = |a: f64, b: f64| ((a - b) / step).round_ties_even() as usize;
        (
            ix(x, area.0),
            ix(y, area.1),
            ix(u, area.0) + 1,
            ix(v, area.1) + 1,
        )
    }
}
pub fn plan(area: Bounds, prefix: &str, exists: impl Fn(&str) -> bool) -> Result<Vec<Tile>, Error> {
    Grid::new(area, PIECE)?
        .pieces()
        .map(|bounds| {
            let path = format!("{prefix}_{}.cdae", cell(bounds.0, bounds.1, PIECE)?);
            Ok(Tile {
                done: exists(&path),
                path,
                area: bounds,
            })
        })
        .collect()
}
pub fn triangles(step: f64, count: usize) -> Result<u128, Error> {
    let n = rounded(PIECE, step)?.abs() as u128;
    n.checked_mul(n)
        .and_then(|v| v.checked_mul(2 * count as u128))
        .ok_or(Error::TooLarge)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cell_ties_and_row_order() {
        assert_eq!(cell(-64., -192., PIECE).unwrap(), "0_m2");
        let b = snap((-121., -100., 123., 120.));
        let tiles = plan(b, "p", |p| p.ends_with("_0_0.cdae")).unwrap();
        assert_eq!(tiles[0].path, "p_m1_m1.cdae");
        assert_eq!(tiles[1].centre(), (64., -64.));
        assert!(tiles[3].done);
        assert_eq!(tiles[3].window(b, STEP), (16, 16, 33, 33));
        assert_eq!(triangles(STEP, tiles.len()).unwrap(), 2048);
    }
    #[test]
    fn endpoints_and_flat_query() {
        let g = Grid::new((1., 3., 9., 7.), 4.).unwrap();
        assert_eq!(
            g.points().unwrap(),
            (vec![1., 5., 9., 1., 5., 9.], vec![3., 3., 3., 7., 7., 7.])
        );
        assert!(matches!(axis(0., 1., 0.), Err(Error::Division)));
        assert!(matches!(axis(f64::NAN, 1., 1.), Err(Error::Nan)));
    }
}

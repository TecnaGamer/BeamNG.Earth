//! Per-vertex lighting and terrain clearance for detailed rock walls.
use std::ops::{Add, Mul, Sub};

pub trait Height:
    Copy + Into<f64> + From<f32> + Add<Output = Self> + Sub<Output = Self> + Mul<Output = Self>
{
    fn sag(a: Self, b: Self) -> Self;
}
macro_rules! height {
    ($t:ty) => {
        impl Height for $t {
            fn sag(a: Self, b: Self) -> Self {
                if a.is_nan() || b.is_nan() {
                    0.0
                } else {
                    a.abs().max(b.abs()).min(Self::MAX)
                }
            }
        }
    };
}
height!(f32);
height!(f64);

pub struct Halo<'a, T> {
    data: &'a [T],
    stride: usize,
    width: usize,
    rows: usize,
}

pub struct Shading {
    pub steps: Vec<f64>,
    pub normals: Vec<[f64; 3]>,
}

fn finite(x: f64) -> f64 {
    if x.is_nan() {
        0.0
    } else {
        x.clamp(-f64::MAX, f64::MAX)
    }
}

impl<'a, T: Height> Halo<'a, T> {
    /// Two samples beyond each edge, including the diagonals.
    pub fn new(data: &'a [T], width: usize) -> Option<Self> {
        let stride = width.checked_add(4)?;
        if width < 2 || !data.len().is_multiple_of(stride) {
            return None;
        }
        let rows = (data.len() / stride).checked_sub(4)?;
        (rows >= 2).then_some(Self {
            data,
            stride,
            width,
            rows,
        })
    }

    fn locate(&self, id: i64) -> Option<(usize, usize)> {
        let id = usize::try_from(id).ok()?;
        let (y, x) = (id / self.width, id % self.width);
        (y < self.rows).then(|| ((y + 2) * self.stride + x + 2, y * (self.width + 1) + x))
    }

    pub fn shading(&self, ids: &[i64], lat: &[f64], zoom: u32) -> Option<Shading> {
        if ids.len() != lat.len() {
            return None;
        }
        let span = std::f64::consts::TAU * 6378137.0 / (1u64.checked_shl(zoom)? as f64);
        let (h, w) = (self.data, self.stride);
        let mut steps = Vec::with_capacity(ids.len());
        let mut normals = Vec::with_capacity(ids.len());
        for (&id, &latitude) in ids.iter().zip(lat) {
            let (c, _) = self.locate(id)?;
            // Evaluate the scale at the shared vertex so both tiles agree.
            let step = span * libm::cos(latitude.to_radians()) / (self.width - 1) as f64;
            let x = finite(-((h[c + 1] - h[c - 1]).into() / (2.0 * step)));
            let y = finite(-((h[c + w] - h[c - w]).into() / (2.0 * step)));
            let len = (x * x + y * y + 1.0).sqrt();
            steps.push(step);
            normals.push([x / len, y / len, 1.0 / len]);
        }
        Some(Shading { steps, normals })
    }

    /// Use the largest squared rise of the four incident cells, even across a seam.
    pub fn clearance(
        &self,
        ids: &[i64],
        z: &[T],
        rise: &[f64],
        steps: &[f64],
        normals: &[[f64; 3]],
        (solid, start, range): (f64, f64, f64),
    ) -> Option<(Vec<f64>, Vec<T>)> {
        let n = ids.len();
        if z.len() != n
            || steps.len() != n
            || normals.len() != n
            || rise.len() != (self.rows + 1) * (self.width + 1)
        {
            return None;
        }
        let (h, w, s) = (self.data, self.stride, self.width + 1);
        let mut clearance = Vec::with_capacity(n);
        let mut sag = Vec::with_capacity(n);
        for k in 0..n {
            let (c, r) = self.locate(ids[k])?;
            let peak = rise[r]
                .max(rise[r + s])
                .max(rise[r + 1])
                .max(rise[r + s + 1]);
            let step = steps[k];
            let up = normals[k][2];
            let corner = step / (step * step + peak).sqrt();
            let mut value = up + ((1.0 - up) * 5.0).clamp(0.0, 0.8) * (corner - up);
            // Keep the source precision through both second differences and sag.
            let across = h[c + 1] + h[c - 1] - T::from(2.0) * z[k];
            let along = h[c + w] + h[c - w] - T::from(2.0) * z[k];
            sag.push(T::sag(across, along));
            if value > solid {
                // The shading normal can look level on a ridge, even two cells wide.
                let wide = h[c + 2] + h[c - 2] + h[c + 2 * w] + h[c - 2 * w] - T::from(4.0) * z[k];
                let narrow = (across + along).into();
                let broad = (T::from(0.5) * wide).into();
                let bend = if narrow.is_nan() || broad.is_nan() {
                    f64::NAN
                } else {
                    narrow.min(broad) / step
                };
                let ridge = finite(((-start - bend) / range).clamp(0.0, 1.0));
                value = value.min(1.0 - ridge * (1.0 - solid));
            }
            clearance.push(value);
        }
        Some((clearance, sag))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const RULE: (f64, f64, f64) = (0.97, 0.3, 0.3);
    #[test]
    fn flat_wall() {
        let h = Halo::new(&[0f32; 36], 2).unwrap();
        let a = h.shading(&[0, 3], &[0., 60.], 17).unwrap();
        assert!(a.steps[1] < a.steps[0]);
        assert_eq!(a.normals, [[0., 0., 1.]; 2]);
    }
    #[test]
    fn double_shoulder() {
        let mut v = [2f32; 36];
        v[12] = 0.;
        let h = Halo::new(&v, 2).unwrap();
        assert_eq!(
            h.clearance(&[0], &[2.], &[0.; 9], &[1.], &[[0., 0., 1.]], RULE)
                .unwrap(),
            (vec![0.97], vec![0.])
        );
    }
    #[test]
    fn missing_neighbor() {
        let mut v = [2f64; 36];
        v[15] = f64::NAN;
        let h = Halo::new(&v, 2).unwrap();
        let a = h.shading(&[0], &[0.], 17).unwrap();
        assert_eq!(a.normals, [[0., 0., 1.]]);
        assert_eq!(
            h.clearance(&[0], &[2.], &[0.; 9], &[1.], &a.normals, RULE)
                .unwrap(),
            (vec![1.], vec![0.])
        );
    }
    #[test]
    fn peak_across_edge() {
        let h = Halo::new(&[0f64; 36], 2).unwrap();
        let mut rise = [0.; 9];
        rise[0] = 3.;
        rise[4] = f64::NAN;
        let (v, _) = h
            .clearance(&[0], &[0.], &rise, &[1.], &[[0., 0., 0.75]], RULE)
            .unwrap();
        assert_eq!(v, [0.55]);
    }
    #[test]
    fn malformed_grid() {
        assert!(Halo::new(&[0f32; 35], 2).is_none());
        let h = Halo::new(&[0f64; 36], 2).unwrap();
        for id in [-1, 4, i64::MAX] {
            assert!(h.shading(&[id], &[0.], 17).is_none());
        }
        assert!(h.shading(&[0], &[], 17).is_none());
        assert!(h.shading(&[], &[], 64).is_none());
        assert!(h.clearance(&[], &[], &[0.; 8], &[], &[], RULE).is_none());
    }
}

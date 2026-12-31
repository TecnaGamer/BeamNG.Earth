//! Shared vertex indexing and geographic bedding for near and distant rock faces.

#[derive(Debug, PartialEq)]
pub enum Error {
    Empty,
    Negative,
    Dimensions,
    TooLarge,
}

#[derive(Debug, PartialEq)]
pub struct Remap {
    pub used: Vec<i64>,
    pub indices: Vec<i32>,
}

/// Ascending source IDs and a compact index for each original corner.
/// Dense grid IDs take a single pass over a table. Bound the table by the
/// corner count so a few remote vertices cannot allocate the whole grid.
pub fn compact(ids: &[i64]) -> Result<Remap, Error> {
    let &max = ids.iter().max().ok_or(Error::Empty)?;
    if ids.iter().any(|&i| i < 0) {
        return Err(Error::Negative);
    }
    if ids.len() > i32::MAX as usize {
        return Err(Error::TooLarge);
    }
    let mut used = Vec::new();
    let indices = if max as u64 <= (ids.len() as u64) * 4 {
        let mut lut = vec![-1; max as usize + 1];
        for &id in ids {
            lut[id as usize] = 0;
        }
        for (i, key) in lut.iter_mut().enumerate() {
            if *key == 0 {
                *key = used.len() as i32;
                used.push(i as i64);
            }
        }
        ids.iter().map(|&id| lut[id as usize]).collect()
    } else {
        used.extend_from_slice(ids);
        used.sort_unstable();
        used.dedup();
        ids.iter()
            .map(|id| used.binary_search(id).unwrap() as i32)
            .collect()
    };
    Ok(Remap { used, indices })
}

pub struct Charts {
    pub vertices: Vec<i64>,
    pub faces: Vec<i32>,
    pub uv: Vec<[f64; 2]>,
}

pub struct Surface<'a> {
    pub lat: &'a [f64],
    pub lon: &'a [f64],
    pub height: &'a [f64],
    pub offset: &'a [[f64; 3]],
    pub repeat: f64,
    pub height_is_f32: bool,
}

impl Surface<'_> {
    // Use fixed horizontal scales so that adjacent tiles agree in phase.
    // Include normal displacement in the uphill projection at a bend.
    fn bedding(&self, i: usize, chart: usize) -> [f64; 2] {
        let (along, across, scale, shift) = if chart % 2 == 1 {
            (self.lat[i], self.lon[i], 0.34, self.offset[i][0])
        } else {
            (self.lon[i], self.lat[i], 0.47, self.offset[i][1])
        };
        let along = along * 111320.;
        let across = across * 111320. * scale + 0.47 * shift;
        // NumPy evaluates the height term before adding the float64 position.
        // Only that product uses the DEM precision. Displacement below is f64.
        let shift_u = if self.height_is_f32 {
            f64::from(0.14_f32 * self.height[i] as f32)
        } else {
            0.14 * self.height[i]
        };
        let u = (along + shift_u) / self.repeat;
        let uphill = if chart < 2 { across } else { -across };
        let v = (0.94 * (self.height[i] + self.offset[i][2]) + uphill - 0.09 * along) / self.repeat;
        let a = along / self.repeat;
        [
            u + 0.23 * libm::sin(1.63 * a) + 0.048 * libm::sin(3.2 * a + 0.47 * v),
            v + 0.064 * libm::sin(1.53 * a + 0.63 * v) + 0.032 * libm::sin(4.3 * a - 0.21 * v),
        ]
    }

    /// Disconnected walls may choose different axes. Give opposing faces
    /// separate charts, summing normals in their original precision.
    pub fn chart<T>(
        &self,
        tris: &[[i64; 3]],
        axes: &[bool],
        normals: &[[T; 3]],
    ) -> Result<Charts, Error>
    where
        T: Copy + std::ops::Add<Output = T> + Into<f64>,
    {
        let n = self.lat.len();
        if [
            self.lon.len(),
            self.height.len(),
            self.offset.len(),
            normals.len(),
        ] != [n; 4]
            || axes.len() != tris.len()
        {
            return Err(Error::Dimensions);
        }
        let mut keys = Vec::with_capacity(3 * tris.len());
        for (&tri, &axis) in tris.iter().zip(axes) {
            if tri.iter().any(|&i| i < 0 || i as u64 >= n as u64) {
                return Err(Error::Dimensions);
            }
            let dim = usize::from(!axis);
            let [a, b, c] = tri.map(|i| normals[i as usize][dim]);
            let chart = i64::from(axis) + 2 * i64::from(Into::<f64>::into(a + b + c) > 0.);
            keys.extend(tri.map(|v| 4 * v + chart));
        }
        let Remap { mut used, indices } = compact(&keys)?;
        let mut origins = [[f64::INFINITY; 2]; 4];
        let mut uv = Vec::with_capacity(used.len());
        for &key in &used {
            let chart = (key % 4) as usize;
            let point = self.bedding((key / 4) as usize, chart);
            for (min, x) in origins[chart].iter_mut().zip(point) {
                if x.is_nan() || x <= *min {
                    *min = x;
                }
            }
            uv.push(point);
        }
        // Shift by whole repeats before the mesh writer rounds to float32.
        let origins = origins.map(|pair| pair.map(f64::floor));
        for (key, point) in used.iter_mut().zip(&mut uv) {
            let base = origins[(*key % 4) as usize];
            point[0] -= base[0];
            point[1] -= base[1];
            *key /= 4;
        }
        Ok(Charts {
            vertices: used,
            faces: indices,
            uv,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn duplicate_corners_keep_order() {
        let out = compact(&[5, 0, 5, 2, 0]).unwrap();
        assert_eq!(out.used, [0, 2, 5]);
        assert_eq!(out.indices, [2, 0, 2, 1, 0]);
    }
    #[test]
    fn sparse_ids_bound_allocation() {
        let out = compact(&[i64::MAX, 42, 42]).unwrap();
        assert_eq!(out.used, [42, i64::MAX]);
        assert_eq!(out.indices, [1, 0, 0]);
    }
    #[test]
    fn rejects_invalid_ids() {
        assert_eq!(compact(&[]), Err(Error::Empty));
        assert_eq!(compact(&[3, -1]), Err(Error::Negative));
    }
    fn plane() -> Surface<'static> {
        Surface {
            height_is_f32: false,
            lat: &[0.; 4],
            lon: &[0.; 4],
            height: &[0.; 4],
            offset: &[[0.; 3]; 4],
            repeat: 168.,
        }
    }
    #[test]
    fn opposing_faces_split_two_shared_vertices() {
        let mut normals = [[0_f32; 3]; 4];
        normals[3][1] = 1.;
        let out = plane()
            .chart(&[[0, 1, 2], [1, 2, 3]], &[false, false], &normals)
            .unwrap();
        assert_eq!(out.vertices, [0, 1, 1, 2, 2, 3]);
        assert_eq!(out.faces, [0, 1, 3, 2, 4, 5]);
        assert_eq!(out.uv, [[0.; 2]; 6]);
    }
    #[test]
    fn checks_vertices_and_axis_count() {
        let normals = [[0_f64; 3]; 4];
        assert!(plane().chart(&[[0, 1, 4]], &[true], &normals).is_err());
        assert!(plane().chart(&[[0, 1, 2]], &[], &normals).is_err());
    }
}

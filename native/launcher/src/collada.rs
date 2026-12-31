//! Indexed COLLADA geometry shared by stock and Agent Traffic models.
//! Keep one small fan description per polygon instead of expanding every
//! input column (including unused UV sets) into a second index table.
#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Polygons,
    Triangles,
    Layout,
    Index {
        value: i64,
        axis: usize,
        size: usize,
    },
}

pub fn channels(fields: &[(Option<String>, bool)]) -> [Option<usize>; 3] {
    ["VERTEX", "NORMAL", "TEXCOORD"].map(|key| {
        fields
            .iter()
            .position(|(semantic, primary)| *primary && semantic.as_deref() == Some(key))
    })
}

fn index(value: i64, size: usize, axis: usize) -> Result<usize, Error> {
    let resolved = if value < 0 {
        size.checked_sub(value.unsigned_abs() as usize)
    } else {
        Some(value as usize)
    };
    resolved
        .filter(|&i| i < size)
        .ok_or(Error::Index { value, axis, size })
}

pub struct Source<'a> {
    pub offset: i64,
    pub values: &'a [f64],
    pub stride: usize,
}

pub struct Faces {
    rows: usize,
    corners: usize,
    polygons: Option<Vec<u8>>,
}

impl Faces {
    pub fn new(count: usize, rows: usize, sizes: Option<&[i64]>) -> Result<Self, Error> {
        let Some(sizes) = sizes else {
            if count.checked_mul(3) != Some(rows) {
                return Err(Error::Triangles);
            }
            return Ok(Self {
                rows,
                corners: rows,
                polygons: None,
            });
        };
        if sizes.len() != count {
            return Err(Error::Polygons);
        }
        let mut total = 0usize;
        for &size in sizes {
            if !(3..=64).contains(&size) {
                return Err(Error::Polygons);
            }
            total = total.checked_add(size as usize).ok_or(Error::Polygons)?;
        }
        if total != rows {
            return Err(Error::Polygons);
        }
        let corners = (rows - 2 * count).checked_mul(3).ok_or(Error::Polygons)?;
        Ok(Self {
            rows,
            corners,
            polygons: Some(sizes.iter().map(|&v| v as u8).collect()),
        })
    }

    /// Return row-major attribute values and their actual component count.
    /// Short accessors stay short so the transform can diagnose bad shapes.
    pub fn gather(
        &self,
        table: &[i32],
        stride: usize,
        width: usize,
        source: Option<Source<'_>>,
    ) -> Result<(Vec<f64>, usize), Error> {
        if stride == 0
            || self.rows.checked_mul(stride) != Some(table.len())
            || !matches!(width, 2 | 3)
        {
            return Err(Error::Layout);
        }
        let cols = source.as_ref().map_or(width, |s| width.min(s.stride));
        let len = self.corners.checked_mul(cols).ok_or(Error::Layout)?;
        let mut out = Vec::new();
        out.try_reserve_exact(len).map_err(|_| Error::Layout)?;
        let Some(source) = source else {
            out.resize(len, 0.);
            return Ok((out, cols));
        };
        if source.stride == 0 || !source.values.len().is_multiple_of(source.stride) {
            return Err(Error::Layout);
        }
        let column = index(source.offset, stride, 1)?;
        let size = source.values.len() / source.stride;
        let mut emit = |row: usize| -> Result<(), Error> {
            let value = table[row * stride + column];
            let start = index(i64::from(value), size, 0)? * source.stride;
            out.extend_from_slice(&source.values[start..start + cols]);
            Ok(())
        };
        if let Some(sizes) = &self.polygons {
            let mut start = 0;
            for &n in sizes {
                let end = start + usize::from(n);
                for edge in start + 1..end - 1 {
                    emit(start)?;
                    emit(edge)?;
                    emit(edge + 1)?;
                }
                start = end;
            }
        } else {
            for row in 0..self.rows {
                emit(row)?;
            }
        }
        Ok((out, cols))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn seams_and_fan_restart() {
        let plan = Faces::new(2, 7, Some(&[4, 3])).unwrap();
        let table = [9, 0, 9, -2, 9, 2, 9, 0, 9, -1, 9, 0, 9, 1];
        let src = Source {
            offset: -1,
            values: &[-0., 1., 9., 2., 3., 9., 4., 5., 9.],
            stride: 3,
        };
        let (uv, cols) = plan.gather(&table, 2, 2, Some(src)).unwrap();
        assert_eq!(cols, 2);
        assert_eq!(
            uv,
            [0., 1., 2., 3., 4., 5., 0., 1., 4., 5., 0., 1., 4., 5., 0., 1., 2., 3.]
        );
        assert!(uv[6].is_sign_negative());
        assert_eq!(plan.gather(&table, 2, 3, None).unwrap(), (vec![0.; 27], 3));
    }
    #[test]
    fn invalid_inputs() {
        assert!(matches!(
            Faces::new(usize::MAX, 0, None),
            Err(Error::Triangles)
        ));
        for sizes in [&[2, 5], &[65, 3], &[4, 4]] {
            assert!(matches!(
                Faces::new(2, 7, Some(sizes)),
                Err(Error::Polygons)
            ));
        }
        let p = Faces::new(1, 3, None).unwrap();
        assert_eq!(p.gather(&[], 1, 3, None), Err(Error::Layout));
        let src = Source {
            offset: 0,
            stride: 1,
            values: &[1.],
        };
        assert_eq!(
            p.gather(&[0, -2, 2], 1, 2, Some(src)),
            Err(Error::Index {
                value: -2,
                axis: 0,
                size: 1
            })
        );
    }
    #[test]
    fn primary_sets_only() {
        let uv = Some("TEXCOORD".to_owned());
        assert_eq!(
            channels(&[
                (uv.clone(), false),
                (uv.clone(), true),
                (uv, true),
                (None, true)
            ]),
            [None, None, Some(1)]
        );
    }
}

//! Update south-first terrain material IDs from a north-first photo or a
//! coarse winter sample grid. The caller owns the private working layer.
#[derive(Clone, Copy)]
pub struct Photo {
    pub ids: [u8; 4], // lawn, dirt, snow, loose
    pub green: i32,
    pub bright: f64,
    pub grey: i32,
}

/// Keep the photo at its original precision and sample only pixels used by
/// lawn and snow cells. The row/column centres share one index table.
pub fn apply_photo(
    layer: &mut [u8],
    n: usize,
    local: &[u8],
    hole: u8,
    rules: Photo,
    shape: [usize; 3],
    pixel: impl Fn(usize, usize, usize) -> i32,
) -> Result<usize, &'static str> {
    let [lawn, dirt, snow, loose] = rules.ids;
    let [px, width, channels] = shape;
    if px == 0 || channels < 3 {
        return Err("expected a nonempty RGB terrain photo");
    }
    let centres: Vec<_> = (0..n)
        .map(|i| (((i as f64 + 0.5) * px as f64 / n as f64) as usize).min(px - 1))
        .collect();
    if centres.last().is_some_and(|&x| x >= width) {
        return Err("terrain photo is too narrow");
    }
    let mut changed = 0;
    for (line, &row) in layer.chunks_exact_mut(n).zip(centres.iter().rev()) {
        for (material, &col) in line.iter_mut().zip(&centres) {
            if *material == lawn && local[dirt as usize] != hole {
                let exg = pixel(row, col, 1)
                    .wrapping_mul(2)
                    .wrapping_sub(pixel(row, col, 0))
                    .wrapping_sub(pixel(row, col, 2));
                if exg <= rules.green {
                    *material = dirt;
                    changed += 1;
                }
            } else if *material == snow && local[loose as usize] != hole {
                let (mut lo, mut hi, mut sum) = (i32::MAX, i32::MIN, 0.);
                for c in 0..channels {
                    let value = pixel(row, col, c);
                    lo = lo.min(value);
                    hi = hi.max(value);
                    sum += value as f64;
                }
                if !(sum / channels as f64 >= rules.bright && hi.wrapping_sub(lo) <= rules.grey) {
                    *material = loose;
                    changed += 1;
                }
            }
        }
    }
    Ok(changed)
}

pub fn snow_points(n: usize, step: usize, origin: (f64, f64, f64)) -> (Vec<f64>, Vec<f64>) {
    let (x0, y0, square) = origin;
    let width = n.div_ceil(step);
    let mut xs = Vec::with_capacity(width * width);
    let mut ys = Vec::with_capacity(width * width);
    for row in (0..n).step_by(step) {
        let y = y0 + (row as f64 + 0.5) * square;
        for col in (0..n).step_by(step) {
            xs.push(x0 + (col as f64 + 0.5) * square);
            ys.push(y);
        }
    }
    (xs, ys)
}

pub struct Winter {
    pub land: [bool; 256],
    pub snow: u8,
    pub step: usize,
    pub min_cover: f64,
    pub min_depth: f64,
}

impl Winter {
    /// Fill only deep cells' eligible terrain, without repeated full-size
    /// boolean grids. Record exactly the masks touched, in material order.
    pub fn apply<T: Copy + Into<f64>>(
        &self,
        layer: &mut [u8],
        n: usize,
        cover: &[T],
        depth: &[T],
    ) -> Result<(usize, Vec<u8>), &'static str> {
        let w = n.div_ceil(self.step);
        if cover.len() != w * w || depth.len() != w * w {
            return Err("invalid snow sample count");
        }
        let mut count = 0;
        let mut touched = [false; 256];
        for i in 0..w * w {
            if !(cover[i].into() >= self.min_cover && depth[i].into() >= self.min_depth) {
                continue;
            }
            let y = (i / w) * self.step;
            let x = (i % w) * self.step;
            for row in y..y.saturating_add(self.step).min(n) {
                let at = row * n + x;
                for material in &mut layer[at..at + (n - x).min(self.step)] {
                    if self.land[*material as usize] {
                        touched[*material as usize] = true;
                        *material = self.snow;
                        count += 1;
                    }
                }
            }
        }
        touched[self.snow as usize] = count != 0;
        Ok((
            count,
            (0..=255u8).filter(|&m| touched[m as usize]).collect(),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const RULES: Photo = Photo {
        ids: [8, 15, 5, 3],
        green: 10,
        bright: 165.,
        grey: 40,
    };

    #[test]
    fn north_photo_to_south_terrain_and_thresholds() {
        let pixels = [
            [[40, 46, 40], [145, 165, 185]],
            [[40, 45, 40], [144, 165, 186]],
        ];
        let mut lay = [8, 5, 8, 5];
        let changed = apply_photo(&mut lay, 2, &[0; 256], 255, RULES, [2, 2, 3], |y, x, k| {
            pixels[y][x][k]
        })
        .unwrap();
        assert_eq!(changed, 2);
        assert_eq!(lay, [15, 3, 8, 5]);
    }

    #[test]
    fn no_replacement_or_holes_never_sample_the_photo() {
        let mut lay = [8, 5, 0, 255];
        let changed = apply_photo(
            &mut lay,
            2,
            &[255; 256],
            255,
            RULES,
            [2, 2, 3],
            |_, _, _| panic!(),
        )
        .unwrap();
        assert_eq!(changed, 0);
        assert_eq!(lay, [8, 5, 0, 255]);
    }

    #[test]
    fn partial_coarse_cells_respect_roads_and_report_touched_masks_only() {
        let mut rules = Winter {
            land: [false; 256],
            snow: 5,
            step: 2,
            min_cover: 230.,
            min_depth: 3.,
        };
        rules.land[1] = true;
        rules.land[15] = true;
        let mut lay = [15, 0, 1, 255, 1, 15, 1, 1, 15];
        assert_eq!(
            snow_points(3, 2, (-1., 2., 0.5)),
            (vec![-0.75, 0.25, -0.75, 0.25], vec![2.25, 2.25, 3.25, 3.25])
        );
        let changed = rules
            .apply(&mut lay, 3, &[230u8, 229, 255, 255], &[3, 5, 2, 4])
            .unwrap();
        assert_eq!(changed, (3, vec![1, 5, 15]));
        assert_eq!(lay, [5, 0, 1, 255, 5, 15, 1, 1, 5]);
    }
}

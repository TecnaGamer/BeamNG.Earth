//! Canopy height model (CHM) to crown candidates. All coordinates are raster
//! indices, increasing to the east and south, including the window's halo.

pub struct Window {
    pub x: Vec<f64>,
    pub y: Vec<f64>,
    pub cols: Vec<bool>,
    pub rows: Vec<bool>,
}

pub fn window(
    (n, m): (usize, usize),
    (x0, y0, dx, dy): (f64, f64, f64, f64),
    (west, south, east, north): (f64, f64, f64, f64),
) -> Option<Window> {
    let x: Vec<_> = (0..m).map(|i| x0 + (i as f64 + 0.5) * dx).collect();
    let y: Vec<_> = (0..n).map(|j| y0 - (j as f64 + 0.5) * dy).collect();
    let cols: Vec<_> = x.iter().map(|&v| v >= west && v < east).collect();
    let rows: Vec<_> = y.iter().map(|&v| v > south && v <= north).collect();
    (cols.contains(&true) && rows.contains(&true)).then_some(Window { x, y, cols, rows })
}

// Three padded scanlines suffice. Preserve the nine float32 additions in
// row-major order, including repeated edge pixels, before dividing.
fn smooth<T: Copy + PartialEq + Into<f32>>(src: &[T], w: usize, nodata: Option<T>) -> Vec<f32> {
    let mut lines = [vec![0f32; w + 2], vec![0f32; w + 2], vec![0f32; w + 2]];
    let fill = |row: &mut [f32], start: usize| {
        for (d, &s) in row[1..=w].iter_mut().zip(&src[start..start + w]) {
            *d = if Some(s) == nodata { 0. } else { s.into() };
        }
        row[0] = row[1];
        row[w + 1] = row[w];
    };
    fill(&mut lines[1], 0);
    fill(&mut lines[2], 0);
    let mut hs = vec![0.; src.len()];
    for (j, out) in hs.chunks_exact_mut(w).enumerate() {
        lines.rotate_left(1);
        fill(&mut lines[2], ((j + 1) * w).min(src.len() - w));
        let [a, b, c] = &lines;
        for (((dst, u), v), z) in out
            .iter_mut()
            .zip(a.windows(3))
            .zip(b.windows(3))
            .zip(c.windows(3))
        {
            // (from 0., as Python's sum(): nine -0.0 give +0.0)
            *dst = (0. + u[0] + u[1] + u[2] + v[0] + v[1] + v[2] + z[0] + z[1] + z[2]) / 9.;
        }
    }
    hs
}

// Half-width by absolute row offset for di² + dj² <= r² + r.
fn disc(radius: usize) -> Vec<usize> {
    (0..=radius)
        .map(|dj| (radius * radius + radius - dj * dj).isqrt())
        .collect()
}

fn peak<const HAS_NAN: bool>(h: &[f32], w: usize, j: usize, i: usize, spans: &[usize]) -> bool {
    let v = h[j * w + i];
    // Reject ordinary slopes before walking wider spans.
    let p = j * w + i;
    if !HAS_NAN && ((i > 0 && h[p - 1] > v) || (i + 1 < w && h[p + 1] > v)) {
        return false;
    }
    let r = spans.len() - 1;
    // A taller neighbour anywhere in the disc wins, even across the
    // window boundary or on an otherwise excluded pixel. Ties survive.
    for row in j.saturating_sub(r)..=(j + r).min(h.len() / w - 1) {
        let d = spans[row.abs_diff(j)];
        let start = row * w + i.saturating_sub(d);
        let mut end = row * w + (i + d + 1).min(w);
        if HAS_NAN {
            // Floating-point fixtures can contain NaNs. Match disc_max's
            // van Herk spans. A NaN seeding the left suffix hides both
            // halves, one seeding the right prefix hides just that half.
            let k = 2 * d + 1;
            let left_end = (i / k + 1) * k - 1 - d;
            if left_end < w && h[row * w + left_end].is_nan() {
                continue;
            }
            if i % k != 0 && left_end + 1 < w && h[row * w + left_end + 1].is_nan() {
                end = row * w + left_end + 1;
            }
        }
        if h[start..end].iter().any(|&other| other > v) {
            return false;
        }
    }
    true
}

pub struct Masks<'a> {
    pub rows: &'a [bool],
    pub cols: &'a [bool],
    pub blocked: &'a [bool],
    pub deck: &'a [bool],
    pub road: &'a [bool],
    pub curb: &'a [bool],
    pub push: &'a [f32],
}

pub struct Tops {
    pub heights: Vec<f32>,
    pub rows: Vec<i64>,
    pub cols: Vec<i64>,
}

impl Masks<'_> {
    // Overhanging street crowns may move to a verge, even inside the
    // wider road corridor. A deck never supplies or receives a tree.
    fn verge(&self, j: usize, i: usize) -> Option<usize> {
        let w = self.cols.len();
        let n = self.rows.len();
        let p = j * w + i;
        let col = (i as f64 + self.push[p] as f64).round_ties_even();
        let row = (j as f64 + self.push[w * n + p] as f64).round_ties_even();
        if !(0.0..w as f64).contains(&col) || !(0.0..n as f64).contains(&row) {
            return None;
        }
        let q = row as usize * w + col as usize;
        (!self.blocked[q] && !self.deck[q] && !self.curb[q]).then_some(q)
    }

    pub fn candidates<T: Copy + PartialEq + Into<f32>>(
        &self,
        src: &[T],
        nodata: Option<T>,
        scale: f64,
        bush: f32,
        tree: f32,
    ) -> Result<Tops, &'static str> {
        let w = self.cols.len();
        let n = self.rows.len();
        let size = src.len();
        if size == 0
            || n.checked_mul(w) != Some(size)
            || [self.blocked, self.deck, self.road, self.curb]
                .iter()
                .any(|a| a.len() != size)
            || self.push.len() / 2 < size
        {
            return Err("inconsistent canopy grid dimensions");
        }
        // Mercator scaling clamps latitude to 85 degrees (scale < 9).
        if !(0.0..=9.).contains(&scale) {
            return Err("invalid canopy scale");
        }
        let spans = [1., 2., 3., 4.].map(|r| disc(((r * scale).round_ties_even() as usize).max(1)));
        let mut heights = smooth(src, w, nodata);
        // Whole flat patches, especially high-latitude crowns, can otherwise
        // require searching thousands of neighbours for every tied maximum.
        let highest = heights.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        if highest < bush {
            return Ok(Tops {
                heights,
                rows: Vec::new(),
                cols: Vec::new(),
            });
        }
        let has_nan = heights.iter().any(|v| v.is_nan());
        let mut tops = vec![false; size];
        let mut moved = Vec::new();
        for (j, &in_row) in self.rows.iter().enumerate() {
            if !in_row {
                continue;
            }
            for (i, &in_col) in self.cols.iter().enumerate() {
                let p = j * w + i;
                let v = heights[p];
                if !in_col || !(bush..1e9).contains(&v) || self.blocked[p] || self.deck[p] {
                    continue;
                }
                let band = if v < tree {
                    0
                } else if v < 8. {
                    1
                } else if v < 15. {
                    2
                } else {
                    3
                };
                if v < highest {
                    let spans = &spans[band];
                    let tallest = if has_nan {
                        peak::<true>(&heights, w, j, i, spans)
                    } else {
                        peak::<false>(&heights, w, j, i, spans)
                    };
                    if !tallest {
                        continue;
                    }
                }
                if !self.road[p] {
                    tops[p] = true;
                } else if let Some(q) = self.verge(j, i) {
                    moved.push((q, if heights[q] < v { v } else { heights[q] }));
                    tops[q] = self.rows[q / w] && self.cols[q % w];
                }
            }
        }
        // The original indexed assignment gathers both operands before
        // scattering. A collision takes the last row-major write (not the
        // tallest), and even a move into the halo updates the scatter grid.
        for (q, v) in moved {
            heights[q] = v;
        }
        let count = tops.iter().filter(|&&v| v).count();
        let mut rows = Vec::with_capacity(count);
        let mut cols = Vec::with_capacity(count);
        for (p, found) in tops.into_iter().enumerate() {
            if found {
                rows.push((p / w) as i64);
                cols.push((p % w) as i64);
            }
        }
        Ok(Tops {
            heights,
            rows,
            cols,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn half_open_centres_include_north_and_west() {
        let geo = (0., 3., 1., 1.);
        let w = window((3, 3), geo, (0.5, 0.5, 2.5, 2.5)).unwrap();
        assert_eq!(w.x, [0.5, 1.5, 2.5]);
        assert_eq!(w.y, [2.5, 1.5, 0.5]);
        assert_eq!(w.rows, [true, true, false]);
        assert_eq!(w.cols, w.rows);
        assert!(window((3, 3), geo, (3., 0., 4., 4.)).is_none());
    }

    #[test]
    fn nodata_zeroes_before_padded_mean() {
        assert_eq!(smooth(&[255u8, 9, 0, 0], 2, Some(255)), [2., 4., 1., 2.]);
        assert_eq!(smooth(&[1.25f32], 1, None), [1.25]);
    }

    #[test]
    fn disc_uses_integer_fringe_and_ties() {
        let mut h = [8.; 25];
        let spans = disc(2);
        assert_eq!(spans, [2, 2, 1]);
        h[0] = 10.;
        assert!(peak::<false>(&h, 5, 2, 2, &spans));
        h[1] = 9.;
        assert!(!peak::<false>(&h, 5, 2, 2, &spans));
        assert_eq!(disc(35)[35], 5);
    }

    #[test]
    fn floating_disc_matches_van_herk_nan_endpoints() {
        let spans = disc(1);
        let h = [0., f32::NAN, 3., 9., 1.];
        assert!(!peak::<false>(&h, 5, 0, 2, &spans));
        assert!(peak::<true>(&h, 5, 0, 2, &spans));
    }

    fn street(cols: &[bool; 9], deck: &[bool; 9], curb: &[bool; 9]) -> Tops {
        let mut push = [0.; 18];
        push[0] = 3.5;
        push[8] = -3.5;
        Masks {
            rows: &[true],
            cols,
            blocked: &[false; 9],
            deck,
            road: &[true; 9],
            curb,
            push: &push,
        }
        .candidates(&[15u8, 0, 0, 0, 0, 0, 0, 0, 9], None, 1., 1., 3.)
        .unwrap()
    }

    #[test]
    fn coincident_verge_moves_take_last_source_not_highest() {
        let out = street(&[true; 9], &[false; 9], &[false; 9]);
        assert_eq!(out.rows, [0]);
        assert_eq!(out.cols, [4]);
        assert_eq!(out.heights[4], 6.);
        let mut crop = [true; 9];
        crop[4] = false;
        let out = street(&crop, &[false; 9], &[false; 9]);
        assert!(out.rows.is_empty());
        assert_eq!(out.heights[4], 6.);
    }

    #[test]
    fn decks_stop_sources_and_destinations_and_curb_stops_landings() {
        let mut deck = [false; 9];
        deck[8] = true;
        assert_eq!(street(&[true; 9], &deck, &[false; 9]).heights[4], 10.);
        deck[4] = true;
        assert!(street(&[true; 9], &deck, &[false; 9]).rows.is_empty());
        assert!(street(&[true; 9], &[false; 9], &deck).rows.is_empty());
    }
}

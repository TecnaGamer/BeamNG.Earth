//! Polygon water masks, exact erosion bands and elevation summaries.
//! Pixel (x, y) is sampled at (x + 0.5, y + 0.5).
pub type Point = (f64, f64);

struct Edge {
    start: usize,
    end: usize,
    x: f64,
    y: f64,
    slope: f64,
    left: usize,
    right: usize,
}

fn first(center: f64, limit: usize) -> usize {
    ((center - 0.5).ceil() as usize).min(limit)
}

/// One part is the XOR of all its rings. Separate parts and prior
/// polygons are a union. Keep the exact crossing expression and half-open
/// y interval of contains_points, without building a point grid.
pub fn rasterise(water: &mut [bool], width: usize, rings: &[Vec<Point>]) {
    if water.is_empty() {
        return;
    }
    let height = water.len() / width;
    let mut edges = Vec::new();
    for ring in rings {
        if ring.len() < 3 {
            continue;
        }
        let xmin = ring.iter().map(|p| p.0).fold(f64::INFINITY, f64::min);
        let xmax = ring.iter().map(|p| p.0).fold(f64::NEG_INFINITY, f64::max);
        let left = first(xmin, width);
        // contains_points also clips to the ring's inclusive x bounds.
        let right = (((xmax - 0.5).floor() + 1.) as usize).min(width);
        if left >= right {
            continue;
        }
        for i in 0..ring.len() {
            let (x, y) = ring[i];
            let (x1, y1) = ring[(i + 1) % ring.len()];
            let start = first(y.min(y1), height);
            let end = first(y.max(y1), height);
            if start < end {
                edges.push(Edge {
                    start,
                    end,
                    x,
                    y,
                    slope: (x1 - x) / (y1 - y),
                    left,
                    right,
                })
            }
        }
    }
    if edges.is_empty() {
        return;
    }
    edges.sort_unstable_by_key(|e| e.start);
    let mut active = Vec::<&Edge>::new();
    let mut crossings = Vec::new();
    let mut cursor = 0;
    for row in edges[0].start..height {
        active.retain(|e| row < e.end);
        while cursor < edges.len() && edges[cursor].start == row {
            active.push(&edges[cursor]);
            cursor += 1;
        }
        if active.is_empty() && cursor == edges.len() {
            break;
        }
        crossings.clear();
        for e in &active {
            let x = e.x + (row as f64 + 0.5 - e.y) * e.slope;
            crossings.push(first(x, width).clamp(e.left, e.right));
        }
        crossings.sort_unstable();
        for pair in crossings.chunks_exact(2) {
            water[row * width + pair[0]..row * width + pair[1]].fill(true)
        }
    }
}

/// One bit per pixel. The shore_steps neighbourhood uses the four
/// cardinal neighbours on odd steps, adding diagonals on even steps.
/// No bits outside the actual raster can seed an erosion.
#[derive(Clone)]
struct Bits {
    stride: usize,
    width: usize,
    words: Vec<u64>,
}

impl Bits {
    fn new(mask: &[bool], width: usize) -> Self {
        let stride = width.div_ceil(64);
        let mut words = Vec::with_capacity(mask.len() / width * stride);
        for row in mask.chunks_exact(width) {
            for part in row.chunks(64) {
                let mut word = 0;
                for (b, &v) in part.iter().enumerate() {
                    word |= (v as u64) << b;
                }
                words.push(word);
            }
        }
        Self {
            stride,
            width,
            words,
        }
    }

    fn count(&self) -> usize {
        self.words.iter().map(|v| v.count_ones() as usize).sum()
    }

    fn subtract(&mut self, other: &Self) {
        for (w, o) in self.words.iter_mut().zip(&other.words) {
            *w &= !o
        }
    }

    fn trim(&mut self) {
        let keep = u64::MAX >> ((64 - self.width % 64) % 64);
        for row in self.words.chunks_exact_mut(self.stride) {
            row[self.stride - 1] &= keep
        }
    }

    fn invert(&mut self) {
        for w in &mut self.words {
            *w = !*w
        }
        self.trim()
    }

    fn grow(&mut self, steps: std::ops::RangeInclusive<usize>) {
        let s = self.stride;
        let mut next = vec![0; self.words.len()];
        for step in steps {
            let vertical = |i: usize| {
                let up = if i >= s { self.words[i - s] } else { 0 };
                let down = if i + s < self.words.len() {
                    self.words[i + s]
                } else {
                    0
                };
                self.words[i] | up | down
            };
            let horizontal = |i: usize| {
                if step % 2 == 0 {
                    vertical(i)
                } else {
                    self.words[i]
                }
            };
            for (i, v) in next.iter_mut().enumerate() {
                let h = horizontal(i);
                *v = vertical(i) | (h << 1) | (h >> 1);
                if i % s > 0 {
                    *v |= horizontal(i - 1) >> 63
                }
                if i % s + 1 < s {
                    *v |= horizontal(i + 1) << 63
                }
            }
            std::mem::swap(&mut next, &mut self.words);
            self.trim()
        }
    }

    /// Select exactly np.linspace(0, count - 1, limit).astype(int)
    /// in row-major order, without storing all the occupied coordinates.
    fn samples(&self, minimum: usize, limit: usize) -> Vec<(usize, usize)> {
        let count = self.count();
        if count < minimum || count == 0 || limit == 0 {
            return Vec::new();
        }
        let n = count.min(limit);
        let step = (count - 1) as f64 / (n - 1).max(1) as f64;
        let mut points = Vec::with_capacity(n);
        let (mut next, mut rank) = (0, 0);
        for (i, &word) in self.words.iter().enumerate() {
            let mut bits = word;
            let end = rank + word.count_ones() as usize;
            while next < end {
                for _ in rank..next {
                    bits &= bits - 1
                }
                let x = (i % self.stride) * 64 + bits.trailing_zeros() as usize;
                points.push((x, i / self.stride));
                if points.len() == n {
                    return points;
                }
                bits &= bits - 1;
                rank = next + 1;
                next = if points.len() + 1 == n {
                    count - 1
                } else {
                    (points.len() as f64 * step) as usize
                };
            }
            rank = end;
        }
        points
    }
}

pub enum Area {
    Tagged,
    Lake { minimum: usize },
    Shore { inner: usize, outer: usize },
}

pub fn sample_pixels(
    mask: &[bool],
    width: usize,
    wet: Option<&[bool]>,
    area: Area,
    limit: usize,
) -> Vec<(usize, usize)> {
    if mask.is_empty() {
        return Vec::new();
    }
    let mut pixels = Bits::new(mask, width);
    match area {
        Area::Tagged => pixels.samples(1, limit),
        Area::Lake { minimum } => {
            if pixels.count() < minimum {
                return Vec::new();
            }
            // An inner lake pixel survives the first two erosion steps.
            let mut inner = pixels.clone();
            inner.invert();
            inner.grow(1..=2);
            inner.invert();
            if inner.count() >= 20 {
                inner.samples(1, limit)
            } else {
                pixels.samples(1, limit)
            }
        }
        Area::Shore { inner, outer } => {
            if !pixels.words.iter().any(|&x| x != 0) {
                return Vec::new();
            }
            pixels.grow(1..=inner - 1);
            let excluded = pixels.clone();
            pixels.grow(inner..=outer);
            pixels.subtract(&excluded);
            if let Some(wet) = wet {
                pixels.subtract(&Bits::new(wet, width))
            }
            pixels.samples(20, limit)
        }
    }
}

fn percentile(sorted: &[f64], q: f64) -> f64 {
    let pos = (sorted.len() - 1) as f64 * q;
    let i = pos as usize;
    let t = pos.fract();
    let a = sorted[i];
    let b = sorted[(i + 1).min(sorted.len() - 1)];
    // Match the linear interpolation order at both ends.
    if t < 0.5 {
        a + (b - a) * t
    } else {
        b - (b - a) * (1. - t)
    }
}

pub fn lake(mut v: Vec<f64>, flat: f64) -> Option<f64> {
    if v.is_empty() || v.iter().any(|x| x.is_nan()) {
        return Some(f64::NAN);
    }
    v.sort_unstable_by(f64::total_cmp);
    if percentile(&v, 0.9) - percentile(&v, 0.1) > flat {
        return None;
    }
    Some(percentile(&v, 0.5))
}

pub fn shore(mut v: Vec<f64>, pct: f64) -> Option<f64> {
    v.retain(|x| x.is_finite());
    if v.len() < 20 {
        return None;
    }
    v.sort_unstable_by(f64::total_cmp);
    Some(percentile(&v, pct / 100.))
}

pub fn tagged(mut v: Vec<f64>, maximum: f64) -> bool {
    v.retain(|x| x.is_finite());
    if v.is_empty() {
        return true;
    }
    let n = v.len();
    let (lower, mid, _) = v.select_nth_unstable_by(n / 2, f64::total_cmp);
    let median = if n % 2 == 0 {
        (lower.iter().copied().reduce(f64::max).unwrap() + *mid) / 2.
    } else {
        *mid
    };
    median <= maximum
}

pub fn lake_level(surface: f64, shore: Option<f64>, drop: f64, q: f64) -> f64 {
    let level = match shore {
        Some(s) if s - drop < surface => s - drop,
        _ => surface,
    };
    let rounded = (level / q).round_ties_even();
    if rounded == 0. {
        0.
    } else {
        rounded * q
    }
}

pub struct Rules {
    pub sea: Vec<String>,
    pub tags: Vec<String>,
    pub lakes: Vec<String>,
    pub lake_skip: Vec<String>,
    pub rivers: Vec<String>,
    pub river_skip: Vec<String>,
}

#[derive(Default)]
pub struct Rows {
    pub sea: Vec<i64>,
    pub lakes: Vec<i64>,
    pub rivers: Vec<i64>,
}

impl Rules {
    #[allow(clippy::too_many_arguments)]
    pub fn classify(
        &self,
        rows: &mut Rows,
        index: i64,
        subtype: &str,
        class: &str,
        tags: &str,
        name: &str,
        inland: bool,
    ) {
        let matches = |choices: &[String], value: &str| choices.iter().any(|s| s == value);
        if matches(&self.sea, subtype)
            || (!tags.is_empty() && {
                let compact = tags.replace(' ', "");
                self.tags.iter().any(|t| compact.contains(t))
            })
        {
            rows.sea.push(index);
        }
        if !inland {
            return;
        }
        if matches(&self.rivers, subtype) && !matches(&self.river_skip, class) {
            rows.rivers.push(index)
        }
        if matches(&self.lakes, subtype)
            && !matches(&self.lake_skip, class)
            && !name.to_lowercase().contains("fountain")
        {
            rows.lakes.push(index)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn rect(a: f64, b: f64, c: f64, d: f64) -> Vec<Point> {
        vec![(a, b), (a, d), (c, d), (c, b)]
    }

    #[test]
    fn sample_centres_keep_top_and_left_exclude_bottom_and_right() {
        let mut m = [false; 20];
        rasterise(&mut m, 5, &[rect(0.5, 0.5, 3.5, 2.5)]);
        assert_eq!(
            m,
            [
                true, true, true, false, false, true, true, true, false, false, false, false,
                false, false, false, false, false, false, false, false
            ]
        );
    }

    #[test]
    fn holes_clip_to_raster_and_parts_only_add_water() {
        let mut m = [false; 16];
        let outer = rect(-100., -100., 900., 900.);
        let inner = rect(1., 1., 3., 3.);
        rasterise(&mut m, 4, &[outer, inner.clone()]);
        assert_eq!(m.iter().filter(|&&v| v).count(), 12);
        assert!(!m[5] && !m[6] && !m[9] && !m[10]);
        rasterise(&mut m, 4, &[inner]);
        assert!(m.into_iter().all(|x| x))
    }

    #[test]
    fn crossing_slopes_follow_strict_greater_than() {
        let mut m = [false; 16];
        rasterise(&mut m, 4, &[vec![(0., 0.), (4., 4.), (0., 4.), (0., 0.)]]);
        for y in 0..4 {
            for x in 0..4 {
                assert_eq!(m[y * 4 + x], x < y)
            }
        }
    }

    #[test]
    fn subsample_is_row_major_across_word_boundaries() {
        let a = sample_pixels(&[true; 130], 65, None, Area::Tagged, 5);
        assert_eq!(a, vec![(0, 0), (32, 0), (64, 0), (31, 1), (64, 1)]);
        let b = sample_pixels(&[true; 130], 65, None, Area::Lake { minimum: 1 }, 5);
        assert_eq!(a, b);
    }

    #[test]
    fn shore_crosses_a_word_boundary_but_never_wraps_rows() {
        let mut m = [false; 65 * 11];
        m[65 * 5 + 63] = true;
        let mut wet = m;
        wet[65 * 5 + 60] = true;
        let points = sample_pixels(&m, 65, Some(&wet), Area::Shore { inner: 2, outer: 5 }, 4000);
        assert!(points.contains(&(64, 3)));
        assert!(!points.contains(&(64, 5)));
        assert!(!points.contains(&(60, 5)));
        assert!(points.iter().all(|&(x, _)| x >= 58))
    }

    #[test]
    fn elevation_thresholds_and_ties() {
        assert!(tagged(vec![f64::NAN, 14., 16.], 15.));
        assert!(!tagged(vec![f64::INFINITY, 15., 16.], 15.));
        assert_eq!(shore(vec![1.; 19], 25.), None);
        assert_eq!(shore((0..20).map(|x| x as f64).collect(), 25.), Some(4.75));
        assert_eq!(lake(vec![0., 10.], 1.5), None);
        assert_eq!(lake_level(2.25, None, 0.3, 0.5), 2.);
        assert_eq!(lake_level(6., Some(4.), 0.5, 0.5), 3.5);
    }
}

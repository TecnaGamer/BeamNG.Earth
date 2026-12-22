//! Building-wall bucket index. Each 16 m bucket owns a contiguous range
//! of original segment IDs, including both ends of each segment's box.

const CELL: f64 = 16.;
// Each axis occupies 31 bits of a dev wall key.
const LIMIT: i32 = 1 << 30;
// A 256 by 256 bucket box covers 4 km per side, more than a zoom-14 cell.
const MAX_BOX: u64 = 1 << 16;
/// By default allow 16 MiB of segment IDs, plus the bucket directory.
pub const DEFAULT_REFERENCES: u32 = 1 << 22;
/// Callers may retry with a larger explicit limit for a dense cell.
pub const OVER_BUDGET: &str = "wall index exceeds the segment reference budget";

type Bucket = [i32; 2];

#[derive(Clone, Copy, Debug)]
struct Rect {
    lo: Bucket,
    hi: Bucket,
}

impl Rect {
    fn of(segment: &[f32; 4]) -> Self {
        // Promote before dividing, including negative subnormal coordinates.
        let [x, y, u, v] = segment.map(|p| (f64::from(p) / CELL).floor() as i32);
        Self {
            lo: [x.min(u), y.min(v)],
            hi: [x.max(u), y.max(v)],
        }
    }

    fn area(self) -> u64 {
        let size = |i: usize| (i64::from(self.hi[i]) - i64::from(self.lo[i]) + 1) as u64;
        size(0) * size(1)
    }

    fn buckets(self) -> impl Iterator<Item = Bucket> {
        (self.lo[1]..=self.hi[1]).flat_map(move |y| (self.lo[0]..=self.hi[0]).map(move |x| [x, y]))
    }

    fn contains(self, [x, y]: Bucket) -> bool {
        (self.lo[0]..=self.hi[0]).contains(&x) && (self.lo[1]..=self.hi[1]).contains(&y)
    }
}

/// Dense cells use direct lookup. A few widely separated walls must
/// never cause allocation proportional to the empty space between them.
#[derive(Debug)]
enum Grid {
    Dense(Rect),
    Sparse(Vec<Bucket>),
}

impl Grid {
    fn slot(&self, p: Bucket) -> Option<usize> {
        match self {
            Self::Dense(r) => r.contains(p).then(|| {
                let width = (r.hi[0] - r.lo[0] + 1) as usize;
                (p[1] - r.lo[1]) as usize * width + (p[0] - r.lo[0]) as usize
            }),
            Self::Sparse(keys) => keys.binary_search(&p).ok(),
        }
    }
}

fn zeros(len: usize) -> Result<Vec<u32>, &'static str> {
    let mut v = Vec::new();
    v.try_reserve_exact(len)
        .map_err(|_| "wall index allocation failed")?;
    v.resize(len, 0);
    Ok(v)
}

#[derive(Debug)]
pub struct Index {
    grid: Grid,
    offsets: Vec<u32>,
    ids: Vec<u32>,
}

impl Index {
    pub fn build(segments: &[[f32; 4]]) -> Result<Self, &'static str> {
        Self::build_with_limit(segments, DEFAULT_REFERENCES)
    }

    /// Limit the total number of (segment, bucket) references. Returns
    /// OVER_BUDGET before allocation and never returns a partial index.
    pub fn build_with_limit(segments: &[[f32; 4]], max_refs: u32) -> Result<Self, &'static str> {
        if segments.is_empty() {
            return Ok(Self {
                grid: Grid::Sparse(Vec::new()),
                offsets: Vec::new(),
                ids: Vec::new(),
            });
        }
        if segments.len() > max_refs as usize {
            return Err(OVER_BUDGET);
        }
        // Validate every expansion before allocating or entering a bucket
        // loop. The packed-key bounds keep both rectangle spans within u32.
        let mut all = Rect {
            lo: [LIMIT; 2],
            hi: [-LIMIT; 2],
        };
        let mut refs = 0u64;
        for segment in segments {
            if !segment.iter().all(|v| v.is_finite()) {
                return Err("non-finite wall coordinate");
            }
            let r = Rect::of(segment);
            for i in 0..2 {
                if r.lo[i] < -LIMIT || r.hi[i] >= LIMIT {
                    return Err("wall bucket out of range");
                }
                all.lo[i] = all.lo[i].min(r.lo[i]);
                all.hi[i] = all.hi[i].max(r.hi[i]);
            }
            let area = r.area();
            if area > MAX_BOX {
                return Err("wall segment covers too many buckets");
            }
            refs += area;
            if refs > u64::from(max_refs) {
                return Err(OVER_BUDGET);
            }
        }

        // One dense offset takes a third of the space of a sparse key
        // and offset. Cap dense grids at 1 MiB of offsets plus a sentinel.
        let refs = refs as usize;
        let area = all.area();
        let (grid, slots) = if area <= 3 * refs as u64 && area <= 1 << 18 {
            (Grid::Dense(all), area as usize)
        } else {
            let mut keys = Vec::new();
            keys.try_reserve_exact(refs)
                .map_err(|_| "wall key allocation failed")?;
            for segment in segments {
                keys.extend(Rect::of(segment).buckets());
            }
            keys.sort_unstable();
            keys.dedup();
            keys.shrink_to_fit();
            let len = keys.len();
            (Grid::Sparse(keys), len)
        };
        let mut offsets = zeros(slots.checked_add(1).ok_or("wall bucket count overflow")?)?;
        for segment in segments {
            for p in Rect::of(segment).buckets() {
                offsets[grid.slot(p).unwrap()] += 1;
            }
        }
        // Turn counts into exclusive ends. Filling backwards restores
        // each start offset without needing a second array of cursors.
        let mut end = 0;
        for count in &mut offsets {
            end += *count;
            *count = end;
        }
        let mut ids = zeros(refs)?;
        for (id, segment) in segments.iter().enumerate().rev() {
            for p in Rect::of(segment).buckets() {
                let offset = &mut offsets[grid.slot(p).unwrap()];
                *offset -= 1;
                ids[*offset as usize] = id as u32;
            }
        }
        Ok(Self { grid, offsets, ids })
    }

    pub(super) fn owned_bytes(&self) -> usize {
        let sparse = match &self.grid {
            Grid::Dense(_) => 0,
            Grid::Sparse(keys) => keys.capacity() * std::mem::size_of::<Bucket>(),
        };
        sparse + (self.offsets.capacity() + self.ids.capacity()) * std::mem::size_of::<u32>()
    }

    pub fn is_empty(&self) -> bool {
        self.ids.is_empty()
    }

    pub fn bucket(&self, x: i64, y: i64) -> &[u32] {
        let (Ok(x), Ok(y)) = (i32::try_from(x), i32::try_from(y)) else {
            return &[];
        };
        let Some(i) = self.grid.slot([x, y]) else {
            return &[];
        };
        &self.ids[self.offsets[i] as usize..self.offsets[i + 1] as usize]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn boxes_are_inclusive_and_preserve_segment_order() {
        let tiny = -f32::from_bits(1);
        let rows = [
            [16., 16., -1., -1.],
            [tiny, 0., tiny, 0.],
            [0., 0., 0., 0.],
            [16., 0., -16., 0.],
        ];
        let index = Index::build(&rows).unwrap();
        assert!(matches!(index.grid, Grid::Dense(_)));
        assert_eq!(index.bucket(-1, 0), &[0, 1, 3]);
        assert_eq!(index.bucket(0, 0), &[0, 2, 3]);
        assert_eq!(index.bucket(1, 0), &[0, 3]);
        assert_eq!(index.bucket(-1, 1), &[0]);
        assert!(index.bucket(2, 1).is_empty());
    }

    #[test]
    fn reference_budget_is_explicit_and_retryable() {
        let rows = [[0., 0., 16., 16.], [4., 4., 12., 12.]];
        assert_eq!(Index::build_with_limit(&rows, 4).unwrap_err(), OVER_BUDGET);
        let index = Index::build_with_limit(&rows, 5).unwrap();
        assert_eq!(index.bucket(0, 0), &[0, 1]);
    }

    #[test]
    fn sparse_cells_do_not_fill_the_gaps() {
        let index = Index::build(&[[-3200.; 4], [16000.; 4], [-3200.; 4]]).unwrap();
        assert!(matches!(index.grid, Grid::Sparse(_)));
        assert!(!index.is_empty());
        assert_eq!(index.bucket(-200, -200), &[0, 2]);
        assert_eq!(index.bucket(1000, 1000), &[1]);
        assert!(index.bucket(i64::MIN, i64::MAX).is_empty());
        assert!(index.bucket(0, 0).is_empty());
        let empty = Index::build(&[]).unwrap();
        assert!(empty.is_empty());
        assert!(empty.bucket(0, 0).is_empty());
    }

    #[test]
    fn malformed_and_excessive_boxes_fail_before_expansion() {
        for v in [f32::INFINITY, f32::NAN, -f32::MAX, f32::MAX] {
            assert!(Index::build(&[[0., 0., 0., v]]).is_err());
        }
        assert!(Index::build(&[[0., 0., 100000., 100000.]]).is_err());
        assert!(Index::build(&[[0., 0., 4080., 4080.]; 65]).is_err());
    }
}

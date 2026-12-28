//! Which tiles a piece of ground needs. The one promise: every source height
//! lies within the tolerance of the ground a reader draws, where it draws a
//! bilinear patch between the posts of the finest tile it has. A tile that
//! this does not need is not made.
use crate::{decode, encode, quarter, Edge, Error, Head, Result, MAX_K};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Copy, Debug)]
pub struct Plan {
    /// Tiles have 2^k cells a side.
    pub k: u8,
    /// Levels below the first one.
    pub levels: u8,
    /// First-level tiles in x and y.
    pub roots: (usize, usize),
    /// Corrections are multiples of so many millimetres.
    pub step: u16,
    /// Each coarser spacing has half the step of the next, so many times.
    pub finer: u8,
    /// Millimetres. At least half a step.
    pub tolerance: u32,
}

impl Plan {
    /// Posts of the source in x and y.
    pub fn posts(&self) -> (usize, usize) {
        let root = 1usize << (self.k + self.levels);
        (self.roots.0 * root + 1, self.roots.1 * root + 1)
    }

    fn check(&self) -> Result<()> {
        let bad = !(1..=MAX_K).contains(&self.k)
            || self.levels > 16
            || self.roots.0 == 0
            || self.roots.1 == 0
            || self.roots.0.max(self.roots.1) > 1 << 12
            || self.step == 0
            || self.finer > 15
            || self.tolerance > 1 << 24
            || self.tolerance * 2 < u32::from(self.step);
        if bad {
            return Err(Error::Header);
        }
        Ok(())
    }
}

/// Level, then column and row on that level.
pub type Key = (u8, usize, usize);

/// Can the quarter be left as its parent's patch? `gap` is the spacing of
/// `posts` in source posts.
fn good(
    plan: &Plan,
    src: &[i32],
    posts: &[i32],
    side: usize,
    gap: usize,
    x0: usize,
    y0: usize,
) -> bool {
    let width = plan.posts().0;
    let (g, limit) = (gap as i64, i64::from(plan.tolerance) * (gap * gap) as i64);
    let cells = side - 1;
    (0..=cells * gap).all(|y| {
        let j = (y / gap).min(cells - 1);
        let b = (y - j * gap) as i64;
        let row = &src[(y0 + y) * width + x0..][..=cells * gap];
        row.iter().enumerate().all(|(x, &true_height)| {
            let i = (x / gap).min(cells - 1);
            let a = (x - i * gap) as i64;
            let at = |i: usize, j: usize| i64::from(posts[j * side + i]);
            let top = at(i, j) * (g - a) + at(i + 1, j) * a;
            let low = at(i, j + 1) * (g - a) + at(i + 1, j + 1) * a;
            (top * (g - b) + low * b - i64::from(true_height) * g * g).abs() <= limit
        })
    })
}

/// The tiles of a piece of ground, by key. `src` holds millimetres row by row,
/// at the spacing of the last level.
pub fn build(plan: &Plan, src: &[i32]) -> Result<BTreeMap<Key, Vec<u8>>> {
    plan.check()?;
    let (width, height) = plan.posts();
    if src.len() != width * height {
        return Err(Error::Size);
    }
    let cells = 1usize << plan.k;
    let mut out = BTreeMap::new();
    let mut wanted: BTreeMap<(usize, usize), Option<Vec<i32>>> = BTreeMap::new();
    for y in 0..plan.roots.1 {
        for x in 0..plan.roots.0 {
            wanted.insert((x, y), None);
        }
    }
    for level in 0..=plan.levels {
        let gap = 1usize << (plan.levels - level);
        let above = plan.finer.min(plan.levels - level);
        let step = (plan.step >> above).max(1);
        let across = (plan.roots.0 << level, plan.roots.1 << level);
        let here: BTreeSet<_> = wanted.keys().copied().collect();
        let mut next = BTreeMap::new();
        for ((x, y), base) in std::mem::take(&mut wanted) {
            let (x0, y0) = (x * cells * gap, y * cells * gap);
            let own: Vec<i32> = (0..=cells)
                .flat_map(|j| (0..=cells).map(move |i| (i, j)))
                .map(|(i, j)| src[(y0 + j * gap) * width + x0 + i * gap])
                .collect();
            // Beyond the piece nothing is known, so the edge keeps its detail.
            let edge = |there: bool, x: usize, y: usize| {
                if there && !here.contains(&(x, y)) {
                    Edge::Locked
                } else {
                    Edge::Step(step)
                }
            };
            let head = Head {
                k: plan.k,
                start: if level == 0 { 0 } else { plan.k - 1 },
                child: level > 0,
                restate: false,
                step,
                finer: plan.finer - above,
                edges: [
                    edge(y > 0, x, y.wrapping_sub(1)),
                    edge(y + 1 < across.1, x, y + 1),
                    edge(x > 0, x.wrapping_sub(1), y),
                    edge(x + 1 < across.0, x + 1, y),
                ],
            };
            let (bytes, posts) = encode(&head, &own, base.as_deref())?;
            out.insert((level, x, y), bytes);
            if level == plan.levels {
                continue;
            }
            for (i, j) in [(0, 0), (1, 0), (0, 1), (1, 1)] {
                let part = quarter(&posts, plan.k, i, j)?;
                let half = cells / 2 * gap;
                if !good(
                    plan,
                    src,
                    &part,
                    cells / 2 + 1,
                    gap,
                    x0 + i * half,
                    y0 + j * half,
                ) {
                    next.insert((2 * x + i, 2 * y + j), Some(part));
                }
            }
        }
        wanted = next;
    }
    Ok(out)
}

/// The ground a reader draws, at every post of the last level, in whole
/// millimetres. A quarter without a tile is its parent's patch.
pub fn surface(plan: &Plan, tiles: &BTreeMap<Key, Vec<u8>>) -> Result<Vec<i32>> {
    plan.check()?;
    let (width, height) = plan.posts();
    let cells = 1usize << plan.k;
    let mut out = vec![0; width * height];
    let mut above: BTreeMap<(usize, usize), Vec<i32>> = BTreeMap::new();
    let mut seen = 0;
    for level in 0..=plan.levels {
        let g = 1usize << (plan.levels - level);
        let mut here = BTreeMap::new();
        for (&(_, x, y), bytes) in tiles.range((level, 0, 0)..=(level, usize::MAX, usize::MAX)) {
            if x >= plan.roots.0 << level || y >= plan.roots.1 << level {
                return Err(Error::Size);
            }
            let base = match level {
                0 => None,
                _ => {
                    let parent = above.get(&(x / 2, y / 2)).ok_or(Error::Base)?;
                    Some(quarter(parent, plan.k, x % 2, y % 2)?)
                }
            };
            let (head, posts) = decode(bytes, base.as_deref())?;
            if head.k != plan.k
                || head.child != (level > 0)
                || (head.child && head.start != plan.k - 1)
            {
                return Err(Error::Header);
            }
            for j in 0..=cells * g {
                let (row, b) = (
                    (j / g).min(cells - 1),
                    (j - (j / g).min(cells - 1) * g) as i64,
                );
                let to = &mut out[(y * cells * g + j) * width + x * cells * g..][..=cells * g];
                for (i, post) in to.iter_mut().enumerate() {
                    let col = (i / g).min(cells - 1);
                    let (a, g) = ((i - col * g) as i64, g as i64);
                    let at = |c: usize, r: usize| i64::from(posts[r * (cells + 1) + c]);
                    let top = at(col, row) * (g - a) + at(col + 1, row) * a;
                    let low = at(col, row + 1) * (g - a) + at(col + 1, row + 1) * a;
                    let sum = top * (g - b) + low * b;
                    *post = (2 * sum + g * g).div_euclid(2 * g * g) as i32;
                }
            }
            seen += 1;
            here.insert((x, y), posts);
        }
        above = here;
    }
    for y in 0..plan.roots.1 {
        for x in 0..plan.roots.0 {
            if !tiles.contains_key(&(0, x, y)) {
                return Err(Error::Base);
            }
        }
    }
    if seen != tiles.len() {
        return Err(Error::Size);
    }
    Ok(out)
}

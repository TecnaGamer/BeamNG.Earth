use crate::{
    coder::{Bits, Model, Reader, Writer, HALF},
    Error::*,
    Result,
};

pub const MAX_K: u8 = 8;
/// Below 2^24, so that f32 holds every height exactly.
pub const MAX_HEIGHT: i32 = (1 << 24) - 1;
const VERSION: u8 = 1;
const CHILD: u8 = 1;
const RESTATE: u8 = 2;
const HEAD: usize = 14;
const CORNERS: usize = 16;

/// How one edge is stored.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Edge {
    /// The straight line between the parent's posts: the neighbour has no
    /// tile here, and its drawn edge is that line.
    Locked,
    /// Corrected, in steps of so many millimetres.
    Step(u16),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Head {
    /// 2^k cells a side.
    pub k: u8,
    /// Starts from 2^start cells a side: 0 without a parent.
    pub start: u8,
    pub child: bool,
    /// The parent's posts are corrected too: another source, or finer steps.
    pub restate: bool,
    /// Corrections of the last halving are multiples of so many millimetres.
    pub step: u16,
    /// Each coarser halving has half the step of the next, so many times.
    pub finer: u8,
    /// Row 0, last row, column 0, last column.
    pub edges: [Edge; 4],
}

impl Head {
    pub fn check(&self) -> Result<()> {
        let start = if self.child { 1..self.k } else { 0..1 };
        let bad = self.k == 0
            || self.k > MAX_K
            || !start.contains(&self.start)
            || (self.restate && !self.child)
            || self.step == 0
            || self.finer > 15
            || self.edges.contains(&Edge::Step(0));
        if bad {
            return Err(Header);
        }
        Ok(())
    }

    fn write(&self) -> Vec<u8> {
        let flags =
            (u8::from(self.child) * CHILD) | (u8::from(self.restate) * RESTATE) | (self.finer << 4);
        let mut out = vec![VERSION, self.k, self.start, flags];
        out.extend(self.step.to_le_bytes());
        for e in self.edges {
            let v = match e {
                Edge::Locked => 0,
                Edge::Step(v) => v,
            };
            out.extend(v.to_le_bytes());
        }
        out
    }

    pub fn read(b: &[u8]) -> Result<Self> {
        let b = b.get(..HEAD).ok_or(Short)?;
        let half = |i: usize| u16::from_le_bytes([b[i], b[i + 1]]);
        let edge = |i: usize| match half(6 + 2 * i) {
            0 => Edge::Locked,
            v => Edge::Step(v),
        };
        let head = Head {
            k: b[1],
            start: b[2],
            child: b[3] & CHILD != 0,
            restate: b[3] & RESTATE != 0,
            step: half(4),
            finer: b[3] >> 4,
            edges: [edge(0), edge(1), edge(2), edge(3)],
        };
        if b[0] != VERSION || b[3] & 0b1100 != 0 {
            return Err(Header);
        }
        head.check()?;
        Ok(head)
    }

    /// The step where posts are `s` cells apart, and whether the halving
    /// before had a smaller one.
    fn at(&self, step: u16, s: i32) -> (u16, bool) {
        let depth = s.trailing_zeros();
        let shift = depth.min(u32::from(self.finer));
        ((step >> shift).max(1), depth < u32::from(self.finer))
    }

    fn edge(&self, edge: Edge, s: i32) -> Edge {
        match edge {
            Edge::Locked => Edge::Locked,
            Edge::Step(step) => Edge::Step(self.at(step, s).0),
        }
    }

    /// The four corners are stored as they are.
    fn corners(&self) -> bool {
        !self.child || self.restate
    }
}

const UNARY: usize = 14;
const LEVELS: usize = 12;
const KINDS: usize = 4;
#[derive(Clone, Copy)]
enum Kind {
    Edge = 0,
    Centre = 1,
    Middle = 2,
    Parent = 3,
}

struct Tile<'a, B> {
    bits: B,
    models: Vec<Model>,
    /// The true heights, when writing.
    src: Option<&'a [i32]>,
    n: i32,
    h: Vec<i32>,
    /// Size of each post's correction, in steps.
    miss: Vec<i32>,
}

impl<B: Bits> Tile<'_, B> {
    fn at(&self, x: i32, y: i32) -> usize {
        (y * (self.n + 1) + x) as usize
    }
    fn height(&self, x: i32, y: i32) -> i32 {
        self.h[self.at(x, y)]
    }
    fn inside(&self, x: i32, y: i32) -> bool {
        (0..=self.n).contains(&x) && (0..=self.n).contains(&y)
    }
    fn miss(&self, x: i32, y: i32) -> i32 {
        self.miss[self.at(x, y)]
    }

    /// Codes the correction of one post. `rough` is the expected size of the
    /// correction in sixteenths of a step.
    fn post(
        &mut self,
        x: i32,
        y: i32,
        guess: i32,
        rough: i32,
        kind: Kind,
        step: u16,
    ) -> Result<()> {
        let step = i32::from(step);
        let at = self.at(x, y);
        // The guess is not rounded to a multiple of the step: a gentle slope
        // would become a staircase.
        let d = self
            .src
            .map_or(0, |s| (s[at] - guess + step / 2).div_euclid(step));
        let level = [0, 3, 7, 12, 18, 28, 44, 72, 120, 220, 440]
            .iter()
            .filter(|&&t| rough > t)
            .count();
        let first = (kind as usize * LEVELS + level) * UNARY;
        let want = d.unsigned_abs();
        let mut size = 0u32;
        while size < UNARY as u32 {
            let m = &mut self.models[first + size as usize];
            if !self.bits.learned(m, want > size) {
                break;
            }
            size += 1;
        }
        if size == UNARY as u32 {
            size += self.long(want.saturating_sub(size))?;
        }
        let minus = size > 0 && self.bits.bit(HALF, d < 0);
        let d = if minus { -(size as i32) } else { size as i32 };
        let v = i64::from(guess) + i64::from(d) * i64::from(step);
        if v.abs() > i64::from(MAX_HEIGHT) {
            return Err(Range);
        }
        self.h[at] = v as i32;
        self.miss[at] = size as i32;
        Ok(())
    }

    /// Exponential Golomb code of a value from 0.
    fn long(&mut self, v: u32) -> Result<u32> {
        let want = 31 - (v + 1).leading_zeros();
        let mut len = 0;
        while self.bits.bit(HALF, len < want) {
            len += 1;
            if len > 25 {
                return Err(Range);
            }
        }
        let mut out = 1u32;
        for i in (0..len).rev() {
            out = out << 1 | u32::from(self.bits.bit(HALF, (v + 1) >> i & 1 != 0));
        }
        Ok(out - 1)
    }

    /// The post between four in line, spaced 2 s apart. A curve through them,
    /// or through three of them next to an edge.
    fn line(&self, x: i32, y: i32, dx: i32, dy: i32) -> i32 {
        let near = |k: i32| self.height(x + k * dx, y + k * dy);
        let (b, c) = (near(-1), near(1));
        match (
            self.inside(x - 3 * dx, y - 3 * dy),
            self.inside(x + 3 * dx, y + 3 * dy),
        ) {
            (true, true) => (9 * (b + c) - near(-3) - near(3) + 8) >> 4,
            (true, false) => (6 * b + 3 * c - near(-3) + 4) >> 3,
            (false, true) => (3 * b + 6 * c - near(3) + 4) >> 3,
            (false, false) => (b + c + 1) >> 1,
        }
    }

    /// Mean size of the corrections already known around a post, in
    /// sixteenths, or none.
    fn around(&self, posts: [(i32, i32, i32); 3]) -> Option<i32> {
        let (mut sum, mut all) = (0, 0);
        for (x, y, w) in posts {
            if self.inside(x, y) {
                sum += self.miss(x, y).min(1 << 20) * w;
                all += w;
            }
        }
        (all > 0).then(|| sum * 16 / all)
    }

    /// Edges use nothing but their own posts, so both sides agree.
    fn edge(&mut self, i: usize, first: i32, by: i32, half: i32, edge: Edge) -> Result<()> {
        for a in (first..self.n).step_by(by as usize) {
            let place = |a: i32| [(a, 0), (a, self.n), (0, a), (self.n, a)][i];
            let (x, y) = place(a);
            let guess = if half == 0 {
                self.height(x, y)
            } else {
                let (p, q) = (place(a - half), place(a + half));
                (self.height(p.0, p.1) + self.height(q.0, q.1) + 1) >> 1
            };
            match edge {
                Edge::Step(step) => self.post(x, y, guess, 8, Kind::Edge, step)?,
                Edge::Locked => {
                    let at = self.at(x, y);
                    self.h[at] = guess;
                }
            }
        }
        Ok(())
    }

    fn parents(&mut self, head: &Head, w: i32) -> Result<()> {
        let step = head.at(head.step, w).0;
        for (i, &e) in head.edges.iter().enumerate() {
            self.edge(i, w, w, 0, head.edge(e, w))?;
        }
        for y in (w..self.n).step_by(w as usize) {
            for x in (w..self.n).step_by(w as usize) {
                // Posts of the parent that lie ahead have no correction yet.
                let rough = self
                    .around([(x - w, y, 3), (x, y - w, 3), (x + w, y - w, 2)])
                    .unwrap_or(16);
                self.post(x, y, self.height(x, y), rough, Kind::Parent, step)?;
            }
        }
        Ok(())
    }

    /// Halves the spacing from `w` to `s`.
    fn refine(&mut self, head: &Head, w: i32) -> Result<()> {
        let (n, s) = (self.n, w / 2);
        let (step, was_finer) = head.at(head.step, s);
        for (i, &e) in head.edges.iter().enumerate() {
            self.edge(i, s, w, s, head.edge(e, s))?;
        }
        let apart = |a: i32, b: i32| ((a - b).abs() * 8 / i32::from(step)).min(1 << 20);
        for y in (s..n).step_by(w as usize) {
            for x in (s..n).step_by(w as usize) {
                let (a, b) = (self.line(x, y, s, s), self.line(x, y, s, -s));
                let up = [(-s, -s), (s, -s), (-s, s), (s, s)];
                let coarse: i32 = up
                    .iter()
                    .map(|&(i, j)| self.miss(x + i, y + j).min(1 << 20))
                    .sum::<i32>()
                    * if was_finer { 1 } else { 2 };
                let rough = match self.around([(x - w, y, 3), (x, y - w, 3), (x + w, y - w, 2)]) {
                    Some(same) => (same * 3 + coarse + apart(a, b) * 2) / 6,
                    None => (coarse + apart(a, b)) / 2,
                };
                self.post(x, y, (a + b + 1) >> 1, rough, Kind::Centre, step)?;
            }
        }
        for y in (s..n).step_by(s as usize) {
            // Between two parents' posts on even rows, between two centres on odd ones.
            let even = y % w == 0;
            for x in (if even { s } else { w }..n).step_by(w as usize) {
                let (a, b) = (self.line(x, y, s, 0), self.line(x, y, 0, s));
                let (i, j) = if even { (0, s) } else { (s, 0) };
                let centre = (self.miss(x - i, y - j).min(1 << 20)
                    + self.miss(x + i, y + j).min(1 << 20))
                    * 8;
                let rough = match self.around([(x - s, y - s, 3), (x, y - w, 2), (x + s, y - s, 3)])
                {
                    Some(same) => (same + centre + apart(a, b)) / 3,
                    None => (centre + apart(a, b)) / 2,
                };
                self.post(x, y, (a + b + 1) >> 1, rough, Kind::Middle, step)?;
            }
        }
        Ok(())
    }
}

fn run<'a, B: Bits>(
    bits: B,
    head: &Head,
    base: &[i32],
    corners: Option<[i32; 4]>,
    src: Option<&'a [i32]>,
) -> Result<Tile<'a, B>> {
    let n = 1i32 << head.k;
    let posts = ((n + 1) * (n + 1)) as usize;
    let mut t = Tile {
        bits,
        models: vec![Model::NEW; KINDS * LEVELS * UNARY],
        src,
        n,
        h: vec![0; posts],
        miss: vec![0; posts],
    };
    let mut w = n >> head.start;
    let side = (1usize << head.start) + 1;
    if head.child {
        for (i, &v) in base.iter().enumerate() {
            let at = t.at((i % side) as i32 * w, (i / side) as i32 * w);
            t.h[at] = v;
        }
    }
    if let Some(c) = corners {
        for (v, (x, y)) in c.into_iter().zip([(0, 0), (n, 0), (0, n), (n, n)]) {
            let at = t.at(x, y);
            t.h[at] = v;
        }
    }
    if head.restate {
        t.parents(head, w)?;
    }
    while w > 1 {
        t.refine(head, w)?;
        w /= 2;
    }
    Ok(t)
}

fn check_base(head: &Head, base: Option<&[i32]>) -> Result<()> {
    let side = (1usize << head.start) + 1;
    match base {
        None if !head.child => Ok(()),
        Some(b) if head.child && b.len() == side * side => in_range(b),
        _ => Err(Base),
    }
}

fn in_range(h: &[i32]) -> Result<()> {
    if h.iter().any(|v| !(-MAX_HEIGHT..=MAX_HEIGHT).contains(v)) {
        return Err(Range);
    }
    Ok(())
}

/// Heights in millimetres, row by row. A child needs its parent's posts, see
/// [`crate::quarter`].
pub fn decode(data: &[u8], base: Option<&[i32]>) -> Result<(Head, Vec<i32>)> {
    let head = Head::read(data)?;
    check_base(&head, base)?;
    let mut rest = &data[HEAD..];
    let mut corners = None;
    if head.corners() {
        let b = rest.get(..CORNERS).ok_or(Short)?;
        let c = [0, 4, 8, 12].map(|i| i32::from_le_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]]));
        in_range(&c)?;
        corners = Some(c);
        rest = &rest[CORNERS..];
    }
    let t = run(Reader::new(rest), &head, base.unwrap_or(&[]), corners, None)?;
    if !t.bits.whole() {
        return Err(Tail);
    }
    Ok((head, t.h))
}

/// The bytes of a tile, and the heights a reader gets from them.
pub fn encode(head: &Head, src: &[i32], base: Option<&[i32]>) -> Result<(Vec<u8>, Vec<i32>)> {
    head.check()?;
    check_base(head, base)?;
    let n = 1usize << head.k;
    if src.len() != (n + 1) * (n + 1) {
        return Err(Size);
    }
    in_range(src)?;
    let mut out = head.write();
    let mut corners = None;
    if head.corners() {
        let c = [src[0], src[n], src[n * (n + 1)], src[(n + 1) * (n + 1) - 1]];
        c.iter().for_each(|v| out.extend(v.to_le_bytes()));
        corners = Some(c);
    }
    let t = run(Writer::new(), head, base.unwrap_or(&[]), corners, Some(src))?;
    out.extend(t.bits.finish());
    Ok((out, t.h))
}

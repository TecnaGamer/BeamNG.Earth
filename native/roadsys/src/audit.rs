//! M0 audit (bridgerewrite/DESIGN.md section 10): the design's drivability checks on any built road scene, today's
//! output (tools/widecorpus/checks.py hands each geotile's emitted meshes, its physics terrain block and the source
//! map's lines) and the shadow product alike. One pass over in-lane sample cells (0.5 m) of the mapped lanes:
//!
//! - `double_owner`: two colliders, or a collider and the terrain, within 5 cm at a lane point (D2);
//! - `envelope_intrusion`: a collider other than the drivable surface inside the drivable envelope (every lane point
//!   plus 4.5 m above it); overhead structure parts (deck / tunnel / rail parts at least 1 m up) count apart as
//!   `envelope_overhead` (low clearance) (D2, D4);
//! - `opening_blocked`: a lower lane point under a structure whose opening is under 2.5 m (fill, wall, a deck lying
//!   on the road) (D4);
//! - `pier_in_face`: a tall steep structure face (pier, abutment, wall) inside a lower lane face or within 1.5 m (D16);
//! - `parapet_in_cw_m`: barrier / parapet walls crossing a lane at its own level, in metres of lane cells (D8);
//! - `handover_lip`: the step between a colliding top's free edge and the surface it hands over to (the terrain, or
//!   another collider at a joint) where a lane crosses it (D1);
//! - clearance under structures against the floors (`clearance_short`: under the floor of the class of the lane below
//!   (4.25 m; 4.0 m for the classes "service" and "track") to the lowest overhead part; ground lanes only);
//!   `clearance_excess`: road to road over 7.6 m, the ski-ramp side) (D3, D4);
//! - `tcracks` (a vertex of another piece strictly inside a free edge, in lanes), `folds` (down-facing triangles on
//!   an up-facing road surface in lanes), zero-area triangles, the longest triangle edge (D6, D7);
//! - `lane_step`: a ledge or a kink in the drivable surface itself, on the lane cells' own lattice: the second
//!   difference |z(i - 1) - 2 z(i) + z(i + 1)| of the drivable height along the line and across it over STEP (a
//!   steady grade or crossfall has none). The hand-over lip sees a step only where a surface lies within 15 cm of a
//!   free edge; two floors 1.5 m apart under one lane (a tunnel's two carriageways) were no lip at all.
//! - `envelope_intrusion_terrain`: the physics ground inside a deck's or a tunnel lane's clearance; `tunnel_roofless`:
//!   a tunnel lane with no vault over it (a road under the hill without its tube).
//!
//! ROADSYS_AUDIT_DUMP lists the flagged cells on stderr (EN, DO, CS, PI, lip, STEP, TE, RF lines); ROADSYS_AUDIT_SAMPLES
//! every lane cell (`SA line station across x y level z`, z NaN in a hole).
//!
//! Input (little-endian), written by checks.py's `audit_input`:
//!   "RSAUDIT1"; quad: 8 x f64 (x0 y0 .. x3 y3);
//!   terrain: u32 n, i64 ox, i64 oy, n*n f32 heights (row-major y, x), n*n u8 hole flags;
//!   u32 entries; each: u8 kind (KIND_*), u8 collides, u32 triangles, per triangle u8 flags (FLAG_*) + 9 x f64
//!     (CCW seen from above for an upward face);
//!   u32 lines; each: u8 level (0 ground, 1 bridge, 2 tunnel), f64 width, u32 points, points x 2 f64;
//!   then optional sections, each at most once, in either order (checks.py writes NEAR first: an auditor from before
//!   10 reads NEAR right after the lines and stops there):
//!   (9) "NEAR", u32 triangles, each: u32 entry (the neighbour tile's own numbering), u8 kind, 9 x f64: the
//!   colliding upward tops of the resident tiles round this one (only the hand-over lip reads them: a slab cut by the
//!   tile's edge goes on in the next tile);
//!   (10) "CLS1", u32 lines (= the lines above), each u8 length + the road class's bytes (the clearance floor by the
//!   class of the lane under a structure; an input without it: every lane 4.25 m).
//! Output: a JSON object of metrics (numbers only), stable key order.
use crate::lanetrack::Cand;
use std::collections::BTreeMap;

pub const KIND_ROAD: u8 = 0;
pub const KIND_WALK: u8 = 1;
pub const KIND_WALKCOL: u8 = 2;
pub const KIND_DECK: u8 = 3;
pub const KIND_TUNNEL: u8 = 4;
pub const KIND_BARRIER: u8 = 5;
pub const KIND_BUSCOL: u8 = 6;
pub const KIND_RAIL: u8 = 7;
pub const KIND_RAILCOL: u8 = 8;
pub const KIND_OTHER: u8 = 9;

pub const FLAG_DECK_TOP: u8 = 1;
pub const FLAG_DECK_SIDE: u8 = 2;
pub const FLAG_CURB: u8 = 4;
pub const FLAG_MARK: u8 = 8;

const CELL: f64 = 0.5;          // lane sample cells
const MARGIN: f64 = 0.5;        // lane interior: the mapped half width less this
const GRID: f64 = 2.0;          // triangle buckets
const OWN: f64 = 0.05;          // double owner / own surface tolerance
const ENVELOPE: f64 = 4.5;
const PIER_NEAR: f64 = 1.5;
const STEP: f64 = 0.05;         // m: a lane cell's second difference over this is a ledge or a kink
const ROOF_MAX: f64 = 12.0;     // m: a tunnel lane's vault this far over its floor at most (else it has none)
const TRACK_JUMP: f64 = 0.6;    // m: a tunnel lane's floor from one cell to the next along it, at most (else seeded again)

#[derive(Clone)]
pub struct Terrain { pub n: usize, pub ox: i64, pub oy: i64, pub z: Vec<f32>, pub hole: Vec<u8> }

impl Terrain {
    /// checks.Terrain.sample: Torque's alternating diagonals by lattice parity; NaN in a hole or outside.
    pub fn at(&self, x: f64, y: f64) -> f64 {
        let n = self.n;
        if n < 2 { return f64::NAN; }
        let lx = x - self.ox as f64;
        let ly = y - self.oy as f64;
        let (fx, fy) = (lx.floor(), ly.floor());
        if !(fx >= 0.0 && fy >= 0.0 && fx < (n - 1) as f64 && fy < (n - 1) as f64) { return f64::NAN; }
        let (ix, iy) = (fx as usize, fy as usize);
        if self.hole[iy * n + ix] != 0 { return f64::NAN; }
        let (u, v) = (lx - fx, ly - fy);
        let g = |x: usize, y: usize| self.z[y * n + x] as f64;
        let (a, b, c, d) = (g(ix, iy), g(ix + 1, iy), g(ix, iy + 1), g(ix + 1, iy + 1));
        let odd = ((ix as i64 + iy as i64 + self.ox + self.oy).rem_euclid(2)) == 1;
        if odd {
            if u + v <= 1.0 { a + u * (b - a) + v * (c - a) } else { d + (1.0 - u) * (c - d) + (1.0 - v) * (b - d) }
        } else if v > u { a + v * (c - a) + u * (d - c) } else { a + u * (b - a) + v * (d - b) }
    }
}

#[derive(Clone, Copy)]
pub struct Tri { pub p: [[f64; 3]; 3], pub entry: u32, pub kind: u8, pub collides: bool, pub flags: u8, pub cls: u8 }

pub const UP: u8 = 0;
pub const DOWN: u8 = 1;
pub const STEEP: u8 = 2;
pub const FLAT0: u8 = 3;     // zero area

pub struct Line { pub level: u8, pub width: f64, pub xy: Vec<[f64; 2]>, pub cls: String }

/// The clearance floor (m) a structure over a lane of the road class must keep (the audit's `clearance_short`): the
/// class of the road UNDER the structure decides (the lane being driven, not the deck's own road). The user's decision
/// (2026-12-02): 4.0 m for service and track roads (their approved design floors, 2025-11-24), 4.25 m for everything
/// else. Only the exact class strings lower the floor: no case folding, no `_link` stripping (a "service_link" is not
/// a class), and a missing or unknown class keeps 4.25 m. A ramp the map data calls "service" takes 4.0 m: such cells
/// (gap in [4.0, 4.25)) are counted as `clearance_relieved_cells`, never dropped silently.
pub const CLEARANCE_FLOOR_DEFAULT_M: f64 = 4.25;
pub const CLEARANCE_FLOORS_M: &[(&str, f64)] = &[("service", 4.0), ("track", 4.0)];
pub fn clearance_floor(cls: &str) -> f64 {
    CLEARANCE_FLOORS_M.iter().find(|(k, _)| *k == cls).map_or(CLEARANCE_FLOOR_DEFAULT_M, |(_, v)| *v)
}

pub struct Scene { pub quad: [[f64; 2]; 4], pub terrain: Terrain, pub tris: Vec<Tri>, pub lines: Vec<Line>,
                  /// (9) the neighbour tiles' colliding tops (the input's NEAR section): the hand-over lip's only
                  pub near: Vec<Tri> }

struct Rd<'a> { b: &'a [u8], i: usize }
impl Rd<'_> {
    fn take(&mut self, n: usize) -> Result<&[u8], String> {
        if n > self.left() { return Err("audit input: truncated".into()); }
        let s = &self.b[self.i..self.i + n];
        self.i += n;
        Ok(s)
    }
    /// The bytes not read yet.
    fn left(&self) -> usize { self.b.len() - self.i }
    /// A declared count of records of at least `min` bytes each: refused at once when they cannot fit in the bytes
    /// left (so no allocation is ever sized from a count the input cannot back).
    fn count(&mut self, min: usize) -> Result<usize, String> {
        let n = self.u32()? as usize;
        if n > self.left() / min { return Err("audit input: truncated (a count past the input's end)".into()); }
        Ok(n)
    }
    fn u8(&mut self) -> Result<u8, String> { Ok(self.take(1)?[0]) }
    fn u32(&mut self) -> Result<u32, String> { Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap())) }
    fn i64(&mut self) -> Result<i64, String> { Ok(i64::from_le_bytes(self.take(8)?.try_into().unwrap())) }
    fn f64(&mut self) -> Result<f64, String> { Ok(f64::from_le_bytes(self.take(8)?.try_into().unwrap())) }
    fn f32(&mut self) -> Result<f32, String> { Ok(f32::from_le_bytes(self.take(4)?.try_into().unwrap())) }
}

pub fn classify(p: &[[f64; 3]; 3]) -> u8 {
    let (ux, uy, uz) = (p[1][0] - p[0][0], p[1][1] - p[0][1], p[1][2] - p[0][2]);
    let (vx, vy, vz) = (p[2][0] - p[0][0], p[2][1] - p[0][1], p[2][2] - p[0][2]);
    let n = [uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx];
    let l = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
    if !(l > 1e-9) { return FLAT0; }
    if n[2] > 0.45 * l { UP } else if n[2] < -0.7 * l { DOWN } else { STEEP }
}

/// The input's bounds (a malformed input is refused with an error, never allowed to abort or hang the process): the
/// terrain's origin in metres either way, a line's length along it, and the lane sample loop's iterations (samples:
/// stations x places across, on the segments near the quad), which sizes the audit's per-cell memory. The largest of
/// 9211 real inputs (2026-12-02) needed 193k sample iterations, lines at most 30 m wide and 11 km from the origin.
/// BUCKET_ENTRIES_MAX bounds the grids (bucket_entries: the triangle Grids' and the LaneMask's entries, counted before
/// any is allocated): the largest of 9216 real inputs (2026-12-02: ~/bnge-tests tunnelcorpus, roadsys, widecorpus and
/// the review caches' audit.bin) needs 693k (tun-fortmchenry-e g8dR, 137k triangles; the median 155k): the cap is 11x
/// that. Crafted inputs just under the cap with every entry in a cell of its own (narrow tops, wide tops, wide lanes)
/// peaked at 0.8-1.0 GB resident in the whole audit (real tiles share cells: 24-76 MB for the two largest).
/// Within these bounds a crafted input can still be slow, not unbounded: some checks visit every triangle listed in a
/// cell for every sample there (quadratic in the triangles stacked over one place). The caps bound memory, not time: a crafted input under them
/// (say 1.6M 2 m lines stacked on one cell plus 2.6M tiny colliding deck tops: ~1e7 samples x 2.6M ray tests) can
/// still take hours. The audit is for our own generated files, not for untrusted ones.
const ORIGIN_MAX: i64 = 1 << 40;
const LINE_LEN_MAX: f64 = 1e8;
const SAMPLE_WORK_MAX: f64 = 1e7;
const BUCKET_ENTRIES_MAX: i128 = 8_000_000;
const TRI_BYTES: usize = 1 + 72;            // flags + 9 f64
const NEAR_BYTES: usize = 4 + 1 + 72;       // entry + kind + 9 f64
const LINE_BYTES: usize = 1 + 8 + 4;        // level + width + points (none)

pub fn parse(b: &[u8]) -> Result<Scene, String> {
    let mut r = Rd { b, i: 0 };
    if r.take(8)? != b"RSAUDIT1" { return Err("audit input: bad magic".into()); }
    let mut quad = [[0.0; 2]; 4];
    for q in quad.iter_mut() { q[0] = r.f64()?; q[1] = r.f64()?; }
    if quad.iter().any(|q| !q[0].is_finite() || !q[1].is_finite()) { return Err("audit input: non-finite quad".into()); }
    let n = r.u32()? as usize;
    let (ox, oy) = (r.i64()?, r.i64()?);
    if n > 20000 { return Err("audit input: terrain too large".into()); }
    if ox.unsigned_abs() > ORIGIN_MAX as u64 || oy.unsigned_abs() > ORIGIN_MAX as u64 { return Err("audit input: terrain origin out of range".into()); }
    if r.left() < n * n * 5 { return Err("audit input: truncated".into()); }
    let mut z = Vec::with_capacity(n * n);
    for _ in 0..n * n { z.push(r.f32()?); }
    let hole = r.take(n * n)?.to_vec();
    let terrain = Terrain { n, ox, oy, z, hole };
    let ne = r.count(2 + 4)?;
    let mut tris = Vec::new();
    for e in 0..ne {
        let kind = r.u8()?;
        let collides = r.u8()? != 0;
        let nt = r.count(TRI_BYTES)?;
        for _ in 0..nt {
            let flags = r.u8()?;
            let mut p = [[0.0; 3]; 3];
            for v in p.iter_mut() { for c in v.iter_mut() { *c = r.f64()?; } }
            if p.iter().any(|v| v.iter().any(|c| !c.is_finite())) { return Err("audit input: non-finite vertex".into()); }
            let cls = classify(&p);
            tris.push(Tri { p, entry: e as u32, kind, collides, flags, cls });
        }
    }
    let nl = r.count(LINE_BYTES)?;
    let mut lines = Vec::with_capacity(nl);
    for _ in 0..nl {
        let level = r.u8()?;
        let width = r.f64()?;
        let np = r.count(16)?;
        let mut xy = Vec::with_capacity(np);
        for _ in 0..np { let x = r.f64()?; let y = r.f64()?; xy.push([x, y]); }
        if !width.is_finite() || xy.iter().any(|p| !p[0].is_finite() || !p[1].is_finite()) {
            return Err("audit input: non-finite line".into());
        }
        lines.push(Line { level, width, xy, cls: String::new() });
    }
    if sample_work(&quad, &lines)? > SAMPLE_WORK_MAX { return Err("audit input: lanes too long or too wide for the tile".into()); }
    // the optional sections (the header): NEAR (9) and CLS1 (10), each at most once, in either order; anything else
    // after them is left unread as before
    let mut near = Vec::new();
    let (mut seen_near, mut seen_cls) = (false, false);
    while r.b.len() >= r.i + 4 {
        let tag = &r.b[r.i..r.i + 4];
        if tag == b"NEAR" {
            if seen_near { return Err("audit input: NEAR twice".into()); }
            seen_near = true;
            r.take(4)?;
            let nn = r.count(NEAR_BYTES)?;
            for _ in 0..nn {
                let e = r.u32()?;
                let kind = r.u8()?;
                let mut p = [[0.0; 3]; 3];
                for v in p.iter_mut() { for c in v.iter_mut() { *c = r.f64()?; } }
                if p.iter().any(|v| v.iter().any(|c| !c.is_finite())) { return Err("audit input: non-finite vertex".into()); }
                near.push(Tri { p, entry: NEAR_ENTRY.saturating_add(e), kind, collides: true, flags: 0, cls: classify(&p) });
            }
        } else if tag == b"CLS1" {
            if seen_cls { return Err("audit input: CLS1 twice".into()); }
            seen_cls = true;
            r.take(4)?;
            let n = r.count(1)?;
            if n != nl { return Err("audit input: CLS1 count differs from the lines".into()); }
            for l in lines.iter_mut() {
                let k = r.u8()? as usize;
                l.cls = String::from_utf8_lossy(r.take(k)?).into_owned();
            }
        } else {
            break;
        }
    }
    // (the grids' bucket entries: every triangle up to TRI_SPAN_MAX cells in up to 8 grids, every lane segment up to
    // SEG_SPAN_MAX; a few hundred kilobytes of wide triangles or of a wide lane's repeated points asked for gigabytes)
    let need = bucket_entries(&tris, &lines, &near);
    if need > BUCKET_ENTRIES_MAX {
        return Err(format!("audit input: triangles or lanes too wide for the tile ({} grid bucket entries, at most {})", need, BUCKET_ENTRIES_MAX));
    }
    Ok(Scene { quad, terrain, tris, lines, near })
}

fn cross2(a: [f64; 2], b: [f64; 2]) -> f64 { a[0] * b[1] - a[1] * b[0] }

fn in_quad(q: &[[f64; 2]; 4], p: [f64; 2]) -> bool {
    let mut pos = true;
    let mut neg = true;
    for k in 0..4 {
        let (a, b) = (q[k], q[(k + 1) % 4]);
        let t = cross2([b[0] - a[0], b[1] - a[1]], [p[0] - a[0], p[1] - a[1]]);
        if t < 0.0 { pos = false; }
        if t > 0.0 { neg = false; }
    }
    pos || neg
}

/// z of triangle t's plane at (x, y) when (x, y) lies inside its XY projection.
fn ray(t: &Tri, x: f64, y: f64) -> Option<f64> {
    let p = &t.p;
    let d = (p[1][0] - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (p[1][1] - p[0][1]);
    if d.abs() < 1e-12 { return None; }
    let w1 = ((x - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (y - p[0][1])) / d;
    let w2 = ((p[1][0] - p[0][0]) * (y - p[0][1]) - (x - p[0][0]) * (p[1][1] - p[0][1])) / d;
    let e = -1e-9;
    if w1 < e || w2 < e || w1 + w2 > 1.0 - e { return None; }
    Some(p[0][2] + w1 * (p[1][2] - p[0][2]) + w2 * (p[2][2] - p[0][2]))
}

/// The z range of triangle t clipped to the square [x0, x1] x [y0, y1] (exact: Sutherland-Hodgman in 3D).
fn clip_z(t: &Tri, x0: f64, y0: f64, x1: f64, y1: f64) -> Option<(f64, f64)> {
    let mut poly: Vec<[f64; 3]> = t.p.to_vec();
    let mut tmp: Vec<[f64; 3]> = Vec::with_capacity(8);
    for (axis, c, keep_ge) in [(0usize, x0, true), (0, x1, false), (1, y0, true), (1, y1, false)] {
        tmp.clear();
        let n = poly.len();
        for i in 0..n {
            let (a, b) = (poly[i], poly[(i + 1) % n]);
            let ia = if keep_ge { a[axis] >= c } else { a[axis] <= c };
            let ib = if keep_ge { b[axis] >= c } else { b[axis] <= c };
            if ia { tmp.push(a); }
            if ia != ib {
                let u = (c - a[axis]) / (b[axis] - a[axis]);
                tmp.push([a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u, a[2] + (b[2] - a[2]) * u]);
            }
        }
        std::mem::swap(&mut poly, &mut tmp);
        if poly.is_empty() { return None; }
    }
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for v in &poly { if v[2] < lo { lo = v[2]; } if v[2] > hi { hi = v[2]; } }
    Some((lo, hi))
}

/// The cells of the span i0..=i1 x j0..=j1, None when over `max` (exact for any i64 bounds: no overflow). An empty
/// span (i1 < i0 or j1 < j0: a lane of negative width shrinks its box) has 0 cells, never a negative count.
fn span_cells(i0: i64, i1: i64, j0: i64, j1: i64, max: i128) -> Option<i128> {
    let (ni, nj) = (i1 as i128 - i0 as i128 + 1, j1 as i128 - j0 as i128 + 1);
    if ni <= 0 || nj <= 0 { return Some(0); }
    if ni > max || nj > max || ni * nj > max { None } else { Some(ni * nj) }
}

/// Is the cell span i0..=i1 x j0..=j1 over `max` cells?
fn span_over(i0: i64, i1: i64, j0: i64, j1: i64, max: i128) -> bool { span_cells(i0, i1, j0, j1, max).is_none() }

const TRI_SPAN_MAX: i128 = 40000;   // 2 m cells: a triangle spanning more is left out of a Grid (counted as long below)
const SEG_SPAN_MAX: i128 = 20000;   // 8 m cells: a lane segment spanning more is left out of the LaneMask

/// A triangle's Grid cells (its XY box in GRID buckets) and their count, None when over TRI_SPAN_MAX.
fn tri_span(t: &Tri) -> Option<((i64, i64, i64, i64), i128)> {
    let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for v in &t.p { x0 = x0.min(v[0]); y0 = y0.min(v[1]); x1 = x1.max(v[0]); y1 = y1.max(v[1]); }
    let (i0, i1) = ((x0 / GRID).floor() as i64, (x1 / GRID).floor() as i64);
    let (j0, j1) = ((y0 / GRID).floor() as i64, (y1 / GRID).floor() as i64);
    span_cells(i0, i1, j0, j1, TRI_SPAN_MAX).map(|n| ((i0, i1, j0, j1), n))
}

/// A lane segment's LaneMask cells (its box grown by the half width, 8 m buckets) and their count; None for a
/// segment LaneMask::inside never matches (under 1e-6 m: its own test) or one over SEG_SPAN_MAX.
fn seg_span(l: &Line, j: usize) -> Option<((i64, i64, i64, i64), i128)> {
    let (a, b) = (l.xy[j], l.xy[j + 1]);
    let ab = [b[0] - a[0], b[1] - a[1]];
    if ab[0] * ab[0] + ab[1] * ab[1] < 1e-12 { return None; }
    let r = l.width / 2.0;
    let (x0, x1) = (a[0].min(b[0]) - r, a[0].max(b[0]) + r);
    let (y0, y1) = (a[1].min(b[1]) - r, a[1].max(b[1]) + r);
    let (i0, i1) = ((x0 / 8.0).floor() as i64, (x1 / 8.0).floor() as i64);
    let (j0, j1) = ((y0 / 8.0).floor() as i64, (y1 / 8.0).floor() as i64);
    span_cells(i0, i1, j0, j1, SEG_SPAN_MAX).map(|n| ((i0, i1, j0, j1), n))
}

// The audit's triangle grids (audit; tunaudit's two): what each keeps. bucket_entries counts the same.
fn keep_col_flat(t: &Tri) -> bool { t.collides && (t.cls == UP || t.cls == DOWN) }
fn keep_col_steep(t: &Tri) -> bool { t.collides && t.cls == STEEP }
fn keep_deck_top(t: &Tri) -> bool { t.kind == KIND_DECK && t.flags & FLAG_DECK_TOP != 0 && t.cls == UP }
fn keep_floors(t: &Tri) -> bool {
    (t.kind == KIND_DECK && t.flags & FLAG_DECK_SIDE != 0 || t.kind == KIND_TUNNEL || t.kind == KIND_ROAD) && t.cls == UP
}
fn keep_vaults(t: &Tri) -> bool { t.kind == KIND_TUNNEL && t.cls == DOWN }
fn keep_near_flat(t: &Tri) -> bool { t.cls == UP }
const TRI_GRIDS: [fn(&Tri) -> bool; 7] = [keep_col_flat, keep_col_steep, keep_deck_top, keep_floors, keep_vaults,
                                          crate::tunaudit::is_flat, crate::tunaudit::is_steep];

/// The bucket entries the audit's grids will hold for an input (every Grid's kept triangles' cells, the NEAR grid's,
/// and the LaneMask's segments' cells), counted before anything is allocated (i128: no overflow). parse refuses an
/// input past BUCKET_ENTRIES_MAX.
pub fn bucket_entries(tris: &[Tri], lines: &[Line], near: &[Tri]) -> i128 {
    // (every term is a count: saturating, and a negative one is refused as the largest count, never subtracted)
    let mut n: i128 = 0;
    let mut add = |c: i128| { n = if c < 0 { i128::MAX } else { n.saturating_add(c) }; };
    for t in tris {
        let k = TRI_GRIDS.iter().filter(|keep| keep(t)).count() as i128;
        if k > 0 { if let Some((_, _, c)) = tri_place(t) { add(k.saturating_mul(c)); } }
    }
    for t in near { if keep_near_flat(t) { if let Some((_, _, c)) = tri_place(t) { add(c); } } }
    for l in lines { for j in 0..l.xy.len().saturating_sub(1) { if let Some((_, c)) = seg_span(l, j) { add(c); } } }
    n
}

/// Triangle buckets: a triangle is in every GRID cell of its XY box. A narrow one (box up to WIDE_MIN cells) is
/// listed in each of those cells; a wide one (a deck's 400 m side) once per COARSE x COARSE block of cells its box
/// meets, with its box, and a query keeps it where the box holds the queried cell: the same triangles in the same
/// (ascending) order as listing it in every cell, at most a few thousand entries per triangle instead of 40000 (the
/// bucket budget, bucket_entries).
pub(crate) struct Grid {
    cells: BTreeMap<(i64, i64), Vec<u32>>,
    blocks: BTreeMap<(i64, i64), Vec<u32>>,     // indices into wide
    wide: Vec<(u32, [i64; 4])>,                 // (triangle, its box i0 i1 j0 j1)
}
const WIDE_MIN: i128 = 64;
const COARSE: i64 = 16;

/// Where a triangle goes in a Grid and how many entries it takes: None (left out: over TRI_SPAN_MAX), its box with
/// wide = false (listed in each cell) or true (once per COARSE block).
fn tri_place(t: &Tri) -> Option<([i64; 4], bool, i128)> {
    let ((i0, i1, j0, j1), n) = tri_span(t)?;
    if n <= WIDE_MIN { return Some(([i0, i1, j0, j1], false, n)); }
    let (b0, b1, c0, c1) = (i0.div_euclid(COARSE), i1.div_euclid(COARSE), j0.div_euclid(COARSE), j1.div_euclid(COARSE));
    Some(([i0, i1, j0, j1], true, (b1 as i128 - b0 as i128 + 1) * (c1 as i128 - c0 as i128 + 1)))
}

impl Grid {
    fn new(tris: &[Tri], keep: impl Fn(&Tri) -> bool) -> Grid {
        let mut g = Grid { cells: BTreeMap::new(), blocks: BTreeMap::new(), wide: Vec::new() };
        for (k, t) in tris.iter().enumerate() {
            if !keep(t) { continue; }
            let Some((bx, wide, _)) = tri_place(t) else { continue };
            let [i0, i1, j0, j1] = bx;
            if wide {
                let w = g.wide.len() as u32;
                g.wide.push((k as u32, bx));
                for bi in i0.div_euclid(COARSE)..=i1.div_euclid(COARSE) {
                    for bj in j0.div_euclid(COARSE)..=j1.div_euclid(COARSE) { g.blocks.entry((bi, bj)).or_default().push(w); }
                }
            } else {
                for i in i0..=i1 { for j in j0..=j1 { g.cells.entry((i, j)).or_default().push(k as u32); } }
            }
        }
        g
    }
    /// The triangles whose box holds (x, y)'s cell, ascending.
    fn at(&self, x: f64, y: f64) -> std::borrow::Cow<'_, [u32]> {
        let (i, j) = ((x / GRID).floor() as i64, (y / GRID).floor() as i64);
        let narrow = self.cells.get(&(i, j)).map(|v| v.as_slice()).unwrap_or(&[]);
        let Some(ws) = self.blocks.get(&(i.div_euclid(COARSE), j.div_euclid(COARSE))) else { return narrow.into() };
        let hits: Vec<u32> = ws.iter().map(|&w| self.wide[w as usize])
            .filter(|(_, b)| b[0] <= i && i <= b[1] && b[2] <= j && j <= b[3]).map(|(k, _)| k).collect();
        if hits.is_empty() { return narrow.into(); }
        let mut hit = hits.iter().copied().peekable();
        // (two ascending lists, no triangle in both: merged)
        let mut out = Vec::with_capacity(narrow.len() + hits.len());
        let mut a = narrow.iter().copied().peekable();
        loop {
            match (a.peek(), hit.peek()) {
                (Some(&p), Some(&q)) => { if p < q { out.push(p); a.next(); } else { out.push(q); hit.next(); } }
                (Some(_), None) => { out.extend(a); break; }
                (None, Some(_)) => { out.extend(hit); break; }
                (None, None) => break,
            }
        }
        out.into()
    }
    /// Triangle ids of every cell meeting the square (deduplicated, ascending).
    fn around(&self, x0: f64, y0: f64, x1: f64, y1: f64, out: &mut Vec<u32>) {
        out.clear();
        let (i0, i1) = ((x0 / GRID).floor() as i64, (x1 / GRID).floor() as i64);
        let (j0, j1) = ((y0 / GRID).floor() as i64, (y1 / GRID).floor() as i64);
        for i in i0..=i1 {
            for j in j0..=j1 {
                if let Some(v) = self.cells.get(&(i, j)) { out.extend_from_slice(v); }
            }
        }
        if !self.wide.is_empty() {
            for bi in i0.div_euclid(COARSE)..=i1.div_euclid(COARSE) {
                for bj in j0.div_euclid(COARSE)..=j1.div_euclid(COARSE) {
                    let Some(ws) = self.blocks.get(&(bi, bj)) else { continue };
                    for &w in ws {
                        let (k, b) = self.wide[w as usize];
                        if b[0] <= i1 && i0 <= b[1] && b[2] <= j1 && j0 <= b[3] { out.push(k); }
                    }
                }
            }
        }
        out.sort_unstable();
        out.dedup();
    }
}

/// A lane sample cell: centre, level, the line it belongs to, its station along the line (0.5 m steps from the
/// line's start) and its place across it (0.5 m steps from the centre line, left positive).
struct Sample { x: f64, y: f64, level: u8, line: u32, station: i64, across: i64 }

/// The lane sample loop's iterations (samples, below) at most, as f64 (no overflow): per line, the segments near the
/// quad, (their length / CELL + 2) stations x the places across. An error for a line longer than LINE_LEN_MAX along
/// it (its stations, counted from its start, would stop advancing in f64).
fn sample_work(q: &[[f64; 2]; 4], lines: &[Line]) -> Result<f64, String> {
    let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
    for p in q { for k in 0..2 { lo[k] = lo[k].min(p[k]); hi[k] = hi[k].max(p[k]); } }
    let mut work = 0.0;
    for l in lines {
        let h = l.width / 2.0 - MARGIN;
        let nlat = if h < CELL / 2.0 { 0.0 } else { ((h - CELL / 2.0) / CELL).floor() };
        let mut dist = 0.0;
        for j in 0..l.xy.len().saturating_sub(1) {
            let (a, b) = (l.xy[j], l.xy[j + 1]);
            let seg = ((b[0] - a[0]) * (b[0] - a[0]) + (b[1] - a[1]) * (b[1] - a[1])).sqrt();
            dist += seg;
            if !(dist <= LINE_LEN_MAX) { return Err("audit input: a line too long".into()); }
            if seg < 1e-3 { continue; }
            let near = a[0].max(b[0]) >= lo[0] - 20.0 && a[0].min(b[0]) <= hi[0] + 20.0
                && a[1].max(b[1]) >= lo[1] - 20.0 && a[1].min(b[1]) <= hi[1] + 20.0;
            if near { work += (seg / CELL + 2.0) * (2.0 * nlat + 1.0); }
        }
    }
    Ok(work)
}

fn samples(sc: &Scene) -> Vec<Sample> {
    let q = &sc.quad;
    let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
    for p in q { for k in 0..2 { lo[k] = lo[k].min(p[k]); hi[k] = hi[k].max(p[k]); } }
    let mut out = Vec::new();
    for (li, l) in sc.lines.iter().enumerate() {
        let h = l.width / 2.0 - MARGIN;
        let nlat = if h < CELL / 2.0 { 0 } else { ((h - CELL / 2.0) / CELL).floor() as i64 };
        let mut dist = 0.0;
        for j in 0..l.xy.len().saturating_sub(1) {
            let (a, b) = (l.xy[j], l.xy[j + 1]);
            let seg = ((b[0] - a[0]) * (b[0] - a[0]) + (b[1] - a[1]) * (b[1] - a[1])).sqrt();
            let d0 = dist;
            dist += seg;
            if seg < 1e-3 { continue; }
            let near = a[0].max(b[0]) >= lo[0] - 20.0 && a[0].min(b[0]) <= hi[0] + 20.0
                && a[1].max(b[1]) >= lo[1] - 20.0 && a[1].min(b[1]) <= hi[1] + 20.0;
            if !near { continue; }
            let t = [(b[0] - a[0]) / seg, (b[1] - a[1]) / seg];
            let nrm = [-t[1], t[0]];
            // stations on the line's own 0.5 m grid (from its start), so a bend does not shift them
            let mut s = (d0 / CELL).ceil() * CELL + CELL / 2.0;
            if s - CELL >= d0 { s -= CELL; }
            while s < dist {
                let u = s - d0;
                let c = [a[0] + t[0] * u, a[1] + t[1] * u];
                for k in -nlat..=nlat {
                    let o = k as f64 * CELL;
                    let p = [c[0] + nrm[0] * o, c[1] + nrm[1] * o];
                    if in_quad(q, p) {
                        let station = ((s - CELL / 2.0) / CELL).round() as i64;
                        out.push(Sample { x: p[0], y: p[1], level: l.level, line: li as u32, station, across: k });
                    }
                }
                s += CELL;
            }
        }
    }
    out
}

/// In-lane test for points (edge samples): within the mapped half width less 0.3 m of a line, any level. 8 m buckets of
/// (line, segment) (u32: the input's counts are u32).
struct LaneMask { cells: BTreeMap<(i64, i64), Vec<(u32, u32)>> }

impl LaneMask {
    fn new(lines: &[Line]) -> LaneMask {
        let mut cells: BTreeMap<(i64, i64), Vec<(u32, u32)>> = BTreeMap::new();
        for (li, l) in lines.iter().enumerate() {
            for j in 0..l.xy.len().saturating_sub(1) {
                let Some(((i0, i1, j0, j1), _)) = seg_span(l, j) else { continue };
                for i in i0..=i1 { for jj in j0..=j1 { cells.entry((i, jj)).or_default().push((li as u32, j as u32)); } }
            }
        }
        LaneMask { cells }
    }
    fn inside(&self, lines: &[Line], x: f64, y: f64, margin: f64) -> bool {
        let Some(v) = self.cells.get(&((x / 8.0).floor() as i64, (y / 8.0).floor() as i64)) else { return false };
        for &(li, j) in v {
            let (li, j) = (li as usize, j as usize);
            let l = &lines[li];
            let (a, b) = (l.xy[j], l.xy[j + 1]);
            let ab = [b[0] - a[0], b[1] - a[1]];
            let l2 = ab[0] * ab[0] + ab[1] * ab[1];
            if l2 < 1e-12 { continue; }
            let u = ((x - a[0]) * ab[0] + (y - a[1]) * ab[1]) / l2;
            if !(0.0..=1.0).contains(&u) { continue; }
            let d = cross2(ab, [x - a[0], y - a[1]]).abs() / l2.sqrt();
            if d <= l.width / 2.0 - margin { return true; }
        }
        false
    }
}

fn pct(v: &mut [f64], q: f64) -> f64 {
    if v.is_empty() { return 0.0; }
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let k = ((v.len() as f64 - 1.0) * q).round() as usize;
    v[k.min(v.len() - 1)]
}

fn qkey(v: [f64; 3]) -> (i64, i64, i64) {
    ((v[0] * 1000.0).round() as i64, (v[1] * 1000.0).round() as i64, (v[2] * 1000.0).round() as i64)
}

#[derive(Default)]
pub struct Metrics { pub m: BTreeMap<&'static str, f64> }

/// The audit's measuring rules: raised whenever a metric's meaning changes (2: tunnel lanes ride their traced floor,
/// terrain counts as a floor). tools/widecorpus compare.py refuses to pair results of two versions.
/// 3: the tunnel checks (tunaudit.rs; new keys only, the others as in 2).
/// 4: a tunnel lane's drawn road surface is a floor candidate, and a row on the terrain over a tube takes the roofed
///    floor under it again (a row seeded where the tube's slab is clipped by the tile's edge took the terrain over the
///    tube and followed it: Moscow's Garden Ring roofless along 0.25 mi).
/// 5: a tunnel lane never rides a roof: a row on a tunnel's own structure or the ground lying on or over the vault of a
///    roofed floor under it takes that floor (a buried box's roof slab under another tube's vault read as the lane,
///    terrain in the envelope over it: Fort McHenry's box mouths, 2026-11-26). Only such cells move (t1f cmpaudit.py).
/// 6: a hand-over lip is one at a lane's own level only: a lane cell within LIP_NEAR_XY of the edge driven within
///    LIP_LEVEL of its height (the lane mask is flat: a railway's bed 5-20 cm over the ground 6 m above Fort McHenry's
///    east box lanes counted 180-450 lips there, 2026-11-26). Only handover_lip_* move.
/// 7 (proposed, 2026-11-27: the user's OK pending): new keys only, tunnel_mouth_jump_* (tunaudit.rs: the drivable height
///    traced through a mouth, its second difference there: the mouth step counts a floor's own grade as a step); every
///    other key as in 6.
/// 8 (t1j, 2026-11-28: the coordinator's "an audit rule that flags any gap in a drivable floor"): a new key only,
///    tunnel_floor_crack_points (tunaudit.rs floor_cracks); every other key as in 7.
/// 9 (t1k, 2026-11-28): the hand-over lip sees the surface a free edge hands over to on both sides of the tile's and
///    the entry's own seams: the neighbour tiles' colliding tops (the input's NEAR section) and, for a deck's top, the
///    entry's own other tops of its kind (not across a steep face of its own), LIP_OUT outside the edge, are candidates too (a slab cut by the tile's edge, or one going on past a
///    T seam of its own mesh, measured the terrain under it: 96-120 mm at Fort McHenry's east mouth where the two
///    slabs met within 1-14 mm). Only handover_lip_* move.
/// 10 (tq240, 2026-12-02): the clearance floor is the class's of the ground lane under the structure (clearance_floor:
///    4.0 m for "service" and "track" lanes, the input's CLS1 section; 4.25 m for every other or no class), inside
///    9's under-structure guard: `clearance_short_cells` the ground lanes' (as in 9 for 4.25 m lanes). New keys only
///    clearance_short_cells_lowfloor / clearance_relieved_cells: the 4.0 m lanes' cells short, and those only the
///    lower floor clears (gap in [4.0, 4.25)). Every other key as in 9 (an input without CLS1 gives 9's bytes but
///    audit_version). Bridge and tunnel lanes are not scored by class: still blind, a bridge lane's drive height is
///    the highest deck top at its cell, so the lower deck of a stack (a ramp under a flyover, a double-deck bridge) is
///    read on the upper deck there and its clearance (like its other checks) is not measured on its own deck.
/// 11: a ground or bridge lane's drive height is followed along it (lanetrack.rs): a ground lane on a deck lying in the
///    road over a passage under it is driven on that deck, not on the passage's floor, and a bridge lane on its own deck,
///    not on another over it. Every count on such lanes moves; the lower deck of a stack is measured on itself now.
pub const AUDIT_VERSION: f64 = 11.0;
const LIP_OUT: f64 = 0.02;      // m outside a free edge the surface it hands over to is looked for in its own entry (9)
const NEAR_ENTRY: u32 = 1 << 30;    // the neighbour tiles' entries are numbered from here (9)
const LIP_NEAR_XY: f64 = 1.0;   // m round a free edge's sample its lane cells are looked for (the cells stop 0.5 m in)
const LIP_LEVEL: f64 = 1.0;     // m: a lane cell driven within this of the edge's height is at its level

/// The indices i in 0..n whose key(i) lies in [lo, hi], key monotone in i (either way): one interval, half-open
/// (binary searches: key is called O(log n) times).
fn mono_range(n: usize, key: impl Fn(usize) -> i64, lo: i64, hi: i64) -> (usize, usize) {
    if n == 0 { return (0, 0); }
    let first = |pred: &dyn Fn(i64) -> bool| {
        let (mut a, mut b) = (0usize, n);
        while a < b { let m = a + (b - a) / 2; if pred(key(m)) { b = m } else { a = m + 1 } }
        a
    };
    if key(0) <= key(n - 1) { (first(&|k| k >= lo), first(&|k| k > hi)) } else { (first(&|k| k <= hi), first(&|k| k < lo)) }
}

/// (6) Is a free edge's sample (x, y, its height z) at a lane's own level: a lane cell (lane_z: drivable heights by
/// 0.5 m bucket) within LIP_NEAR_XY driven within LIP_LEVEL of z.
fn lane_level(lane_z: &BTreeMap<(i64, i64), Vec<f64>>, x: f64, y: f64, z: f64) -> bool {
    let r = (LIP_NEAR_XY / CELL).ceil() as i64;
    let (bx, by) = ((x / CELL).floor() as i64, (y / CELL).floor() as i64);
    for i in -r..=r {
        for j in -r..=r {
            let (Some(kx), Some(ky)) = (bx.checked_add(i), by.checked_add(j)) else { continue };
            if let Some(v) = lane_z.get(&(kx, ky)) {
                if v.iter().any(|&h| (h - z).abs() <= LIP_LEVEL) { return true; }
            }
        }
    }
    false
}

impl Metrics {
    pub(crate) fn add(&mut self, k: &'static str, v: f64) { *self.m.entry(k).or_insert(0.0) += v; }
    pub(crate) fn max(&mut self, k: &'static str, v: f64) { let e = self.m.entry(k).or_insert(0.0); if v > *e { *e = v; } }
    pub fn json(&self) -> String {
        let mut s = String::from("{");
        for (i, (k, v)) in self.m.iter().enumerate() {
            if i > 0 { s.push(','); }
            let v = if v.is_finite() { *v } else { 0.0 };
            s.push_str(&format!("\"{}\":{}", k, fmt(v)));
        }
        s.push('}');
        s
    }
}

fn fmt(v: f64) -> String {
    if v == v.trunc() && v.abs() < 1e15 { format!("{}", v as i64) } else { format!("{:.6}", v) }
}

/// One located cell of the audit (tools/roadscan, the corridor scanner): what ROADSYS_AUDIT_DUMP prints, as data.
/// `code`: "SA" (every lane cell: z = drive height or NaN in a hole, v = the terrain's, kind = what was driven on:
/// 0 terrain, else 1 + the entry kind), "HOLE", "DO", "EN" (mask: the kinds), "TE", "RF", "CS" (v = the gap), "PI",
/// "PARAPET", "STEP" (v = the second difference, kind 1 along / 2 across), "DROP" (v = mm: the nearest surface off a
/// lane's free edge however far, roadscan's edge_drop), "LIP" (v = mm, kind = the top's kind,
/// mask 1 = to the terrain), "HO", "HE", "MOUTH" (v = the step, m), "MOUTHHOLE". Collected only inside
/// `audit_findings`; the metrics are the same either way.
#[derive(Clone, Copy, Debug)]
pub struct Finding {
    pub code: &'static str,
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub v: f64,
    pub line: u32,
    pub station: i64,
    pub across: i64,
    pub level: u8,
    pub kind: u8,
    pub mask: u32,
}

impl Finding {
    pub fn at(code: &'static str, x: f64, y: f64) -> Finding {
        Finding { code, x, y, z: f64::NAN, v: f64::NAN, line: u32::MAX, station: 0, across: 0, level: 0, kind: 0, mask: 0 }
    }
}

thread_local! {
    static SINK: std::cell::RefCell<Option<Vec<Finding>>> = const { std::cell::RefCell::new(None) };
}

/// Findings are being collected on this thread (audit_findings).
pub fn collecting() -> bool { SINK.with(|s| s.borrow().is_some()) }

pub(crate) fn note(f: Finding) {
    SINK.with(|s| if let Some(v) = s.borrow_mut().as_mut() { v.push(f) });
}

/// The audit of one scene and its located cells (deterministic: the audit's own order).
pub fn audit_findings(sc: &Scene) -> (Metrics, Vec<Finding>) {
    SINK.with(|s| *s.borrow_mut() = Some(Vec::new()));
    let m = audit(sc);
    let f = SINK.with(|s| s.borrow_mut().take().unwrap_or_default());
    (m, f)
}

/// z of triangle t's plane at (x, y) inside its XY projection (the audit's vertical ray).
pub fn ray_z(t: &Tri, x: f64, y: f64) -> Option<f64> { ray(t, x, y) }

/// A tunnel lane's floor per sample (NaN for the other levels, and in a hole), traced as a car drives it: per cell
/// the floor candidates (deck tops, floor faces, the ground), along each row of cells (one line, one across offset,
/// its stations in order) the one nearest the previous cell's within TRACK_JUMP; a row's start, or a cell after a gap,
/// takes the lowest candidate with a vault 1 m to ROOF_MAX over it, else the lowest; a row on a tunnel's structure or
/// the ground over a roofed floor's vault takes the highest such floor under it (5). As the highest floor at each cell
/// alone, the lane ran on a low arch's stone top, on a bridge over the hill and on a passage crossing 22 m over the
/// bore; as the lowest, it would take a railway tunnel 13 m under it (the Milchbucktunnel, 2026-11-23).
fn tunnel_floors(sc: &Scene, ss: &[Sample], deck_top: &Grid, floors: &Grid, vaults: &Grid) -> Vec<f64> {
    let tris = &sc.tris;
    let track_dump = std::env::var("ROADSYS_AUDIT_TRACK").is_ok();
    let mut out = vec![f64::NAN; ss.len()];
    let mut rows: BTreeMap<(u32, i64), Vec<(i64, usize)>> = BTreeMap::new();
    for (i, s) in ss.iter().enumerate() {
        if s.level == 2 { rows.entry((s.line, s.across)).or_default().push((s.station, i)); }
    }
    for (_, mut row) in rows {
        row.sort();
        let mut prev = f64::NAN;
        let mut last_station: Option<i64> = None;
        for (station, i) in row {
            let s = &ss[i];
            let (x, y) = (s.x, s.y);
            // (each candidate with whether it is a tunnel's own structure or the ground: not a drawn road surface)
            let mut cands: Vec<f64> = Vec::new();
            let mut bare: Vec<bool> = Vec::new();
            for &k in deck_top.at(x, y).iter().chain(floors.at(x, y).iter()) {
                let t = &tris[k as usize];
                if let Some(z) = ray(t, x, y) { cands.push(z); bare.push(t.kind == KIND_TUNNEL); }
            }
            let zt = sc.terrain.at(x, y);
            if zt.is_finite() { cands.push(zt); bare.push(true); }
            if last_station.map_or(true, |l| station - l > 2) { prev = f64::NAN; }   // (a gap in the row: seeded again)
            last_station = Some(station);
            if cands.is_empty() { prev = f64::NAN; continue; }
            let mut near: Option<(f64, bool)> = if prev.is_finite() {
                (0..cands.len()).min_by(|&a, &b| (cands[a] - prev).abs().total_cmp(&(cands[b] - prev).abs()))
                    .map(|j| (cands[j], bare[j])).filter(|c| (c.0 - prev).abs() <= TRACK_JUMP)
            } else { None };
            let vs: Vec<f64> = vaults.at(x, y).iter().filter_map(|&k| ray(&tris[k as usize], x, y)).collect();
            let roofed = cands.iter().copied().filter(|&c| vs.iter().any(|&v| v >= c + 1.0 && v <= c + ROOF_MAX))
                .fold(f64::NAN, f64::min);
            // (4: a row tracking a surface with no vault over it (the terrain over a tube whose floor it lost at a gap
            // between two drawn sections or a tile's edge, the tube's cover rising to the ground at a mouth) takes the
            // roofed floor under it: a car on the lane is in the tube, not on the hill over it)
            if let Some((nz, _)) = near {
                let nz_roofed = vs.iter().any(|&v| v >= nz + 1.0 && v <= nz + ROOF_MAX);
                if !nz_roofed && roofed.is_finite() && roofed < nz { near = None; }
            }
            // (5: a row tracking a tunnel's own structure or the ground lying on or over the vault of a roofed floor
            // under it (a buried box's roof slab, its top, the ground on it, with another tube's vault over them: Fort
            // McHenry's and the Harbor Tunnel's box mouths, 2026-11-26) takes that floor, the highest such under it: a
            // car on the lane is in the box, not on its roof. A drawn road surface over another's vault (a double
            // deck) stays)
            if let Some((nz, true)) = near {
                let under = cands.iter().copied()
                    .filter(|&c| c < nz - 1.0 && vs.iter().any(|&v| v >= c + 1.0 && v <= c + ROOF_MAX && v <= nz + OWN))
                    .fold(f64::NAN, f64::max);
                if under.is_finite() { near = Some((under, false)); }
            }
            let near = near.map(|c| c.0);
            let z = near.unwrap_or_else(|| {
                if roofed.is_finite() { roofed } else { cands.iter().copied().fold(f64::NAN, f64::min) }
            });
            if track_dump {
                eprintln!("TR {} {} {} {:.3} {:.3} z {:.3} prev {:.3} cands {:?} vaults {:?}", s.line, station, s.across, x, y, z,
                          prev, cands.iter().map(|c| (c * 1000.0).round() / 1000.0).collect::<Vec<_>>(),
                          vs.iter().map(|c| (c * 1000.0).round() / 1000.0).collect::<Vec<_>>());
            }
            out[i] = z;
            prev = z;
        }
    }
    out
}

/// A ground or bridge lane's surface per sample (NaN for tunnel lanes and in a hole), followed along each row of cells
/// (lanetrack.rs): the terrain (in a hole of it every colliding top) and the deck tops over it, or the deck tops.
fn lane_surfaces(sc: &Scene, ss: &[Sample], deck_top: &Grid, col_flat: &Grid) -> Vec<f64> {
    let tris = &sc.tris;
    let mut out = vec![f64::NAN; ss.len()];
    let mut rows: BTreeMap<(u32, i64), Vec<(i64, usize)>> = BTreeMap::new();
    for (i, s) in ss.iter().enumerate() {
        if s.level < 2 { rows.entry((s.line, s.across)).or_default().push((s.station, i)); }
    }
    for (_, mut row) in rows {
        row.sort();
        let ground = ss[row[0].1].level == 0;
        // (a gap in the row, the tile's edge or a bend: an empty cell between, a new start)
        let (mut at, mut cells, mut gap): (Vec<usize>, Vec<Vec<Cand>>, Vec<f64>) = (Vec::new(), Vec::new(), Vec::new());
        for (j, &(station, i)) in row.iter().enumerate() {
            let step = if j > 0 { station - row[j - 1].0 } else { 1 };
            if step > 2 { at.push(usize::MAX); cells.push(Vec::new()); gap.push(0.0); }
            let (x, y) = (ss[i].x, ss[i].y);
            let zt = if ground { sc.terrain.at(x, y) } else { f64::NAN };
            let mut c: Vec<Cand> = Vec::new();
            if zt.is_finite() { c.push(Cand { z: zt, deck: false }); }
            for &k in deck_top.at(x, y).iter() {
                if let Some(z) = ray(&tris[k as usize], x, y) { if !zt.is_finite() || z > zt { c.push(Cand { z, deck: true }); } }
            }
            if ground && !zt.is_finite() {
                for &k in col_flat.at(x, y).iter() {
                    let t = &tris[k as usize];
                    if t.cls == UP { if let Some(z) = ray(t, x, y) { c.push(Cand { z, deck: false }); } }
                }
            }
            at.push(i);
            cells.push(c);
            gap.push(step as f64 * CELL);
        }
        for ((k, c), i) in crate::lanetrack::follow(&cells, &gap, ground).into_iter().zip(&cells).zip(&at) {
            if let Some(k) = k { out[*i] = c[k].z; }
        }
    }
    out
}

/// The audit of one scene.
pub fn audit(sc: &Scene) -> Metrics {
    let mut m = Metrics::default();
    m.add("audit_version", AUDIT_VERSION);
    let tris = &sc.tris;
    let ter = &sc.terrain;
    // colliding up / down faces (vertical rays) and every colliding face (column clipping)
    let col_flat = Grid::new(tris, keep_col_flat);
    let col_steep = Grid::new(tris, keep_col_steep);
    let deck_top = Grid::new(tris, keep_deck_top);
    let floors = Grid::new(tris, keep_floors);
    let vaults = Grid::new(tris, keep_vaults);
    let ss = samples(sc);
    let track = tunnel_floors(sc, &ss, &deck_top, &floors, &vaults);
    let lane = lane_surfaces(sc, &ss, &deck_top, &col_flat);
    let mut roofed: BTreeMap<(u32, i64, i64), bool> = BTreeMap::new();     // (tunaudit: the built portals)
    let area = CELL * CELL;
    let mut cand: Vec<u32> = Vec::new();
    let mut r2r: Vec<f64> = Vec::new();
    let mut hits: Vec<(f64, u32)> = Vec::new();
    // the drivable height of every lane cell (NaN in a hole), for the steps
    let mut heights: BTreeMap<(u32, i64, i64), (f64, f64, f64, u8)> = BTreeMap::new();
    let samples_dump = std::env::var("ROADSYS_AUDIT_SAMPLES").is_ok();
    let dump = std::env::var("ROADSYS_AUDIT_DUMP").is_ok();
    let sink = collecting();
    let mut entry_kind: Vec<u8> = Vec::new();
    if sink {
        for t in tris.iter() {
            let e = t.entry as usize;
            if e >= entry_kind.len() { entry_kind.resize(e + 1, 0); }
            entry_kind[e] = t.kind;
        }
    }
    let cell = |code: &'static str, s: &Sample| Finding { code, x: s.x, y: s.y, z: f64::NAN, v: f64::NAN, line: s.line,
        station: s.station, across: s.across, level: s.level, kind: 0, mask: 0 };
    for (si, s) in ss.iter().enumerate() {
        let (x, y) = (s.x, s.y);
        m.add("lane_cells", 1.0);
        let zt = ter.at(x, y);
        hits.clear();
        for &k in col_flat.at(x, y).iter() {
            let t = &tris[k as usize];
            if t.cls != UP { continue; }
            if let Some(z) = ray(t, x, y) { hits.push((z, t.entry)); }
        }
        // the drivable reference at the line's level
        let zref = if s.level < 2 {
            lane[si]
        } else {
            track[si]       // a tunnel lane: its floor traced along it, as a car drives it (tunnel_floors)
        };
        let on_ground = s.level == 0 && zt.is_finite() && zref == zt;
        if !zref.is_finite() {
            m.add("hole_cells", 1.0);
            heights.insert((s.line, s.station, s.across), (f64::NAN, x, y, s.level));
            if samples_dump { eprintln!("SA {} {} {} {:.3} {:.3} {} NaN", s.line, s.station, s.across, x, y, s.level); }
            if sink {
                note(Finding { v: zt, ..cell("SA", s) });
                note(Finding { v: zt, ..cell("HOLE", s) });
            }
            continue;
        }
        let win = if s.level == 0 { 0.5 } else { 0.3 };
        let mut drive = if on_ground { zt } else { f64::NEG_INFINITY };
        for &(z, _) in &hits { if z >= zref - win && z <= zref + win && z > drive { drive = z; } }
        if !drive.is_finite() { drive = zref; }
        heights.insert((s.line, s.station, s.across), (drive, x, y, s.level));
        if samples_dump { eprintln!("SA {} {} {} {:.3} {:.3} {} {:.3}", s.line, s.station, s.across, x, y, s.level, drive); }
        if sink {
            // what the drive height lies on: the terrain, else the colliding top (or the traced floor's face) there
            let on = if zt.is_finite() && zt == drive { 0 } else {
                hits.iter().find(|h| h.0 == drive).map(|h| 1 + entry_kind[h.1 as usize])
                    .or_else(|| col_flat.at(x, y).iter().chain(floors.at(x, y).iter()).find(|&&k| ray(&tris[k as usize], x, y) == Some(drive))
                        .map(|&k| 1 + tris[k as usize].kind))
                    .unwrap_or(if zt.is_finite() && (zt - drive).abs() < 1e-9 { 0 } else { 255 })
            };
            note(Finding { z: drive, v: zt, kind: on, ..cell("SA", s) });
        }
        // double owner: distinct surfaces within 5 cm under the drivable one
        let mut owners: Vec<(u32, f64)> = Vec::new();
        let terrain_own = zt.is_finite() && zt >= drive - OWN && zt <= drive + 1e-9;
        for &(z, e) in &hits {
            if z < drive - OWN || z > drive + 1e-9 { continue; }
            if owners.iter().any(|&(oe, oz)| oe == e && (oz - z).abs() < 0.001) { continue; }
            owners.push((e, z));
        }
        let n_own = owners.len() + terrain_own as usize;
        if n_own >= 2 {
            m.add("double_owner_m2", area);
            if terrain_own { m.add("double_owner_terrain_m2", area); } else { m.add("double_owner_collider_m2", area); }
            if std::env::var("ROADSYS_AUDIT_DUMP").is_ok() { eprintln!("DO {:.1} {:.1} lvl {} ter {} zt {:.2} drive {:.2} n {} line {} owners {:?}", x, y, s.level, terrain_own, zt, drive, n_own, s.line, owners.iter().map(|&(e, z)| (e, (z * 1000.0).round() / 1000.0)).collect::<Vec<_>>()); }
            if sink { note(Finding { z: drive, v: n_own as f64, mask: terrain_own as u32, ..cell("DO", s) }); }
        }
        // the envelope above: colliding faces in (drive + 5 cm, drive + 4.5 m]
        let (lo, hi) = (drive + OWN, drive + ENVELOPE);
        let mut over_min = f64::INFINITY;       // lowest overhead structure part above the lane point
        let mut top_above = f64::INFINITY;      // lowest deck top above (road to road)
        let mut intr = false;
        let mut intr_kind = [false; 10];
        for &k in col_flat.at(x, y).iter() {
            let t = &tris[k as usize];
            let Some(z) = ray(t, x, y) else { continue };
            if z <= lo { continue; }
            let overhead = matches!(t.kind, KIND_DECK | KIND_TUNNEL | KIND_RAIL | KIND_RAILCOL) && z >= drive + 1.0;
            if overhead {
                if z < over_min { over_min = z; }
                if t.kind == KIND_DECK && t.cls == UP && t.flags & FLAG_DECK_TOP != 0 && z < top_above && z > drive + 2.0 { top_above = z; }
            } else if z <= hi { intr = true; intr_kind[t.kind.min(9) as usize] = true; }
        }
        // overhead parts further up (above the envelope: road to road)
        if s.level == 0 {
            for &k in deck_top.at(x, y).iter() {
                if let Some(z) = ray(&tris[k as usize], x, y) { if z > drive + 2.0 && z < top_above && z < drive + 15.0 { top_above = z; } }
            }
        }
        let h = CELL / 2.0;
        col_steep.around(x - h, y - h, x + h, y + h, &mut cand);
        let mut parapet = false;
        for &k in &cand {
            let t = &tris[k as usize];
            let Some((zl, zh)) = clip_z(t, x - h, y - h, x + h, y + h) else { continue };
            if zh <= lo || zl > hi { continue; }
            let overhead = matches!(t.kind, KIND_DECK | KIND_TUNNEL | KIND_RAIL | KIND_RAILCOL) && zl >= drive + 1.0;
            if overhead { if zl < over_min { over_min = zl; } continue; }
            intr = true;
            intr_kind[t.kind.min(9) as usize] = true;
            if matches!(t.kind, KIND_BARRIER | KIND_DECK | KIND_TUNNEL | KIND_OTHER) && t.flags & FLAG_CURB == 0
                && zl <= drive + 0.15 && zh >= drive + 0.6 { parapet = true; }
        }
        if intr {
            m.add("envelope_intrusion_m2", area);
            if std::env::var("ROADSYS_AUDIT_DUMP").is_ok() {
                let ks: Vec<usize> = (0..10).filter(|&k| intr_kind[k]).collect();
                eprintln!("EN {:.1} {:.1} lvl {} drive {:.2} line {} kinds {:?}", x, y, s.level, drive, s.line, ks);
            }
            if sink {
                let mask = (0..10).filter(|&k| intr_kind[k]).fold(0u32, |a, k| a | 1 << k);
                note(Finding { z: drive, mask, ..cell("EN", s) });
            }
            for (kind, name) in [(KIND_BARRIER, "envelope_intrusion_barrier_m2"), (KIND_DECK, "envelope_intrusion_deck_m2"),
                                 (KIND_WALK, "envelope_intrusion_walk_m2"), (KIND_WALKCOL, "envelope_intrusion_walk_m2"),
                                 (KIND_TUNNEL, "envelope_intrusion_tunnel_m2"), (KIND_RAIL, "envelope_intrusion_rail_m2"),
                                 (KIND_RAILCOL, "envelope_intrusion_rail_m2")] {
                if intr_kind[kind as usize] { m.add(name, area); }
            }
            // (T0) a tube through the road over it: a tunnel part inside a ground or bridge lane's envelope
            if s.level != 2 && intr_kind[KIND_TUNNEL as usize] { m.add("tube_breaks_upper_m2", area); }
        }
        if parapet { m.add("parapet_in_cw_m", CELL); if sink { note(Finding { z: drive, ..cell("PARAPET", s) }); } }
        if over_min.is_finite() && over_min <= hi { m.add("envelope_overhead_m2", area); }
        // a deck or a tunnel lane: the physics ground inside its clearance (ground left in a tube, a deck under the
        // hill); a tunnel lane with no vault over it (a road under the hill without its tube: the Milchbucktunnel's
        // ramps past its bore, 2026-11-23)
        if s.level >= 1 && zt.is_finite() && zt > lo && zt <= hi {
            m.add("envelope_intrusion_terrain_m2", area);
            if s.level == 2 { m.add("opening_blocked_tunnel_m2", area); }       // (T0: terrain across a tunnel's mouth)
            if dump { eprintln!("TE {:.3} {:.3} lvl {} drive {:.2} ter {:.2} line {}", x, y, s.level, drive, zt, s.line); }
            if sink { note(Finding { z: drive, v: zt - drive, ..cell("TE", s) }); }
        }
        if s.level == 2 { roofed.insert((s.line, s.station, s.across), over_min.is_finite() && over_min <= drive + ROOF_MAX); }
        if s.level == 2 && !(over_min.is_finite() && over_min <= drive + ROOF_MAX) {
            m.add("tunnel_roofless_cells", 1.0);
            if dump { eprintln!("RF {:.3} {:.3} drive {:.2} line {}", x, y, drive, s.line); }
            if sink { note(Finding { z: drive, ..cell("RF", s) }); }
        }
        if s.level == 0 && (over_min.is_finite() || top_above.is_finite()) && over_min < drive + 15.0 {
            m.add("under_structure_cells", 1.0);
            let gap = over_min - drive;
            if gap < 2.5 { m.add("opening_blocked_m2", area); }
            // (10) the clearance floor by the class of this ground lane (4.25 m with no class or another, as before
            // 10); the 4.0 m lanes' sums: short at their floor, and cleared only by it
            let floor = clearance_floor(&sc.lines[s.line as usize].cls);
            if gap < floor { m.add("clearance_short_cells", 1.0); }
            if gap < floor && dump { eprintln!("CS {:.1} {:.1} gap {:.2} drive {:.2} top {:.2}", x, y, gap, drive, top_above); }
            if gap < floor && sink { note(Finding { z: drive, v: gap, ..cell("CS", s) }); }
            if floor < CLEARANCE_FLOOR_DEFAULT_M {
                if gap < floor { m.add("clearance_short_cells_lowfloor", 1.0); }
                else if gap < CLEARANCE_FLOOR_DEFAULT_M { m.add("clearance_relieved_cells", 1.0); }
            }
            if top_above.is_finite() {
                let rr = top_above - drive;
                r2r.push(rr);
                if rr > 7.6 { m.add("clearance_excess_cells", 1.0); }
            }
            // piers: tall steep structure faces within 1.5 m of the lane cell, standing at this level
            let e = h + PIER_NEAR;
            col_steep.around(x - e, y - e, x + e, y + e, &mut cand);
            let mut pier = false;
            for &k in &cand {
                let t = &tris[k as usize];
                if !matches!(t.kind, KIND_DECK | KIND_RAILCOL | KIND_RAIL | KIND_OTHER) { continue; }
                let Some((zl, zh)) = clip_z(t, x - e, y - e, x + e, y + e) else { continue };
                if zl <= drive + 1.0 && zh >= drive + 2.0 && zh > drive - 0.3 { pier = true; break; }
            }
            if pier {
                m.add("pier_in_face_m2", area);
                if std::env::var("ROADSYS_AUDIT_DUMP").is_ok() { eprintln!("PI {:.1} {:.1} drive {:.2} over {:.2}", x, y, drive, over_min); }
                if sink { note(Finding { z: drive, v: over_min - drive, ..cell("PI", s) }); }
            }
        }
    }
    // steps: the second difference of the drivable height along the line and across it, both neighbours present
    for (&(li, st, ac), &(z, x, y, level)) in &heights {
        if !z.is_finite() { continue; }
        let mut worst: f64 = 0.0;
        for (ds, da) in [(1i64, 0i64), (0, 1)] {
            let (Some(&(za, ..)), Some(&(zb, ..))) = (heights.get(&(li, st - ds, ac - da)), heights.get(&(li, st + ds, ac + da)))
                else { continue };
            if !(za.is_finite() && zb.is_finite()) { continue; }
            let d2 = (za - 2.0 * z + zb).abs();
            if d2 > STEP {
                if ds == 1 { m.add("lane_step_along_cells", 1.0); } else { m.add("lane_step_across_cells", 1.0); }
                if dump { eprintln!("STEP {:.3} {:.3} lvl {} {} {:.3} line {}", x, y, level, if ds == 1 { "along" } else { "across" }, d2, li); }
                if sink {
                    note(Finding { z, v: d2, line: li, station: st, across: ac, level, kind: if ds == 1 { 1 } else { 2 }, ..Finding::at("STEP", x, y) });
                }
            }
            worst = worst.max(d2);
        }
        if worst > STEP {
            m.add("lane_step_cells", 1.0);
            m.add(match level { 0 => "lane_step_cells_ground", 1 => "lane_step_cells_bridge", _ => "lane_step_cells_tunnel" }, 1.0);
            m.max("lane_step_max_m", worst);
        }
    }
    if !r2r.is_empty() {
        m.max("road_to_road_max_p50_m", pct(&mut r2r, 0.5));
        m.max("road_to_road_max_m", *r2r.last().unwrap());
    }
    // free edges of the colliding tops (hand-overs) and of the road surfaces (cracks), in lanes
    let mask = LaneMask::new(&sc.lines);
    // (6) the lane cells' drivable heights by place (0.5 m buckets), for the hand-overs at a lane's own level
    let mut lane_z: BTreeMap<(i64, i64), Vec<f64>> = BTreeMap::new();
    for &(z, x, y, _level) in heights.values() {
        if z.is_finite() { lane_z.entry(((x / CELL).floor() as i64, (y / CELL).floor() as i64)).or_default().push(z); }
    }
    // the buckets lane_level can find a lane cell in (lane_z's span and LIP_NEAR_XY round it): a free edge's samples
    // outside them are skipped by index ranges (mono_range), not visited one by one (an edge of any length)
    let lz_span = {
        let r = (LIP_NEAR_XY / CELL).ceil() as i64;
        let (mut b0, mut b1) = ([i64::MAX; 2], [i64::MIN; 2]);
        for &(kx, ky) in lane_z.keys() { b0 = [b0[0].min(kx), b0[1].min(ky)]; b1 = [b1[0].max(kx), b1[1].max(ky)]; }
        if lane_z.is_empty() { None } else {
            Some(([b0[0].saturating_sub(r), b0[1].saturating_sub(r)], [b1[0].saturating_add(r), b1[1].saturating_add(r)]))
        }
    };
    let mut lips: Vec<f64> = Vec::new();
    let mut lips_terrain: Vec<f64> = Vec::new();
    let mut lips_tunnel: Vec<f64> = Vec::new();
    let near_flat = Grid::new(&sc.near, keep_near_flat);
    // (9) the edges of each entry's steep faces: a top's free edge on one is a step the entry makes on purpose (a
    // kerb, a tube's raised shoulder), not a seam of its own mesh
    let mut walls: std::collections::BTreeSet<(u32, (i64, i64, i64), (i64, i64, i64))> = std::collections::BTreeSet::new();
    for t in tris.iter() {
        if !t.collides || t.cls != STEEP { continue; }
        for e in 0..3 {
            let (ka, kb) = (qkey(t.p[e]), qkey(t.p[(e + 1) % 3]));
            if ka != kb { walls.insert((t.entry, ka.min(kb), ka.max(kb))); }
        }
    }
    let mut by_entry: BTreeMap<(u32, bool), Vec<u32>> = BTreeMap::new();
    for (k, t) in tris.iter().enumerate() {
        if t.cls != UP { continue; }
        let road = t.kind == KIND_ROAD && t.flags & FLAG_MARK == 0;
        if t.collides || road { by_entry.entry((t.entry, t.collides)).or_default().push(k as u32); }
    }
    // vertices of every piece (T-crack candidates), 4 m buckets
    let mut vgrid: BTreeMap<(i64, i64), Vec<([f64; 3], u32)>> = BTreeMap::new();
    for t in tris.iter() {
        if t.cls != UP { continue; }
        if !(t.collides || (t.kind == KIND_ROAD && t.flags & FLAG_MARK == 0)) { continue; }
        for v in &t.p { vgrid.entry(((v[0] / 4.0).floor() as i64, (v[1] / 4.0).floor() as i64)).or_default().push((*v, t.entry)); }
    }
    for v in vgrid.values_mut() {
        v.sort_by(|a, b| qkey(a.0).cmp(&qkey(b.0)).then(a.1.cmp(&b.1)));
        v.dedup_by(|a, b| qkey(a.0) == qkey(b.0) && a.1 == b.1);
    }
    for ((entry, collides), ids) in &by_entry {
        let mut em: BTreeMap<((i64, i64, i64), (i64, i64, i64)), (u32, [f64; 3], [f64; 3], u32)> = BTreeMap::new();
        for &k in ids {
            let t = &tris[k as usize];
            for e in 0..3 {
                let (a, b) = (t.p[e], t.p[(e + 1) % 3]);
                let (ka, kb) = (qkey(a), qkey(b));
                if ka == kb { continue; }
                let key = if ka < kb { (ka, kb) } else { (kb, ka) };
                let ent = em.entry(key).or_insert((0, a, b, k));
                ent.0 += 1;
            }
        }
        for (key, &(cnt, a, b, owner)) in &em {
            if cnt != 1 { continue; }
            // (a deck's top: its hand-over squares (handover.rs) meet the rest of it at T seams of its own mesh; a
            // tube's or a track's own steps are made on purpose)
            let seamed = tris[owner as usize].kind == KIND_DECK && !walls.contains(&(*entry, key.0, key.1));
            let dx = b[0] - a[0];
            let dy = b[1] - a[1];
            let len = (dx * dx + dy * dy).sqrt();
            if len < 0.01 { continue; }
            let mid = [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0];
            if !in_quad(&sc.quad, mid) { continue; }
            // T-cracks: a vertex of another piece strictly inside the free edge (2 mm, 5 cm in z)
            if mask.inside(&sc.lines, mid[0], mid[1], 0.3) {
                let (gx0, gx1) = ((a[0].min(b[0]) / 4.0).floor() as i64, (a[0].max(b[0]) / 4.0).floor() as i64);
                let (gy0, gy1) = ((a[1].min(b[1]) / 4.0).floor() as i64, (a[1].max(b[1]) / 4.0).floor() as i64);
                let hit = |vs: &Vec<([f64; 3], u32)>| vs.iter().any(|&(q, _e)| {
                    let u = ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / (len * len);
                    if u <= 0.01 || u >= 0.99 { return false; }
                    let d = cross2([dx, dy], [q[0] - a[0], q[1] - a[1]]).abs() / len;
                    if d > 0.002 { return false; }
                    let ze = a[2] + (b[2] - a[2]) * u;
                    (q[2] - ze).abs() <= 0.05
                });
                // (any vertex at all: the same answer by the buckets the edge spans or, for an edge spanning more
                // buckets than there are, by every bucket in its span)
                let crack = if span_over(gx0, gx1, gy0, gy1, vgrid.len() as i128) {
                    vgrid.iter().any(|(&(gx, gy), vs)| gx >= gx0 && gx <= gx1 && gy >= gy0 && gy <= gy1 && hit(vs))
                } else {
                    (gx0..=gx1).any(|gx| (gy0..=gy1).any(|gy| vgrid.get(&(gx, gy)).map_or(false, |vs| hit(vs))))
                };
                if crack { m.add(if *collides { "tcracks_collider" } else { "tcracks_road" }, 1.0); }
            }
            // (kerbs and walks step on purpose: the kerb metrics count them; tops of the drivable products only)
            if !*collides || matches!(tris[owner as usize].kind, KIND_WALK | KIND_WALKCOL) { continue; }
            // hand-over samples every 0.25 m along the free edge, where this top is the drivable surface just inside
            // it (5 cm in: no other surface up to 15 cm above it there; a pad under the road is no hand-over)
            let tri = &tris[owner as usize];
            let c = tri.p.iter().copied().find(|v| qkey(*v) != qkey(a) && qkey(*v) != qkey(b)).unwrap_or(a);
            let mut inn = [-dy / len, dx / len];
            if inn[0] * (c[0] - a[0]) + inn[1] * (c[1] - a[1]) < 0.0 { inn = [-inn[0], -inn[1]]; }
            let n = ((len / 0.25).ceil() as usize).max(1);
            let Some((s0, s1)) = lz_span else { continue };
            let at = |i: usize, k: usize| (a[k] + [dx, dy][k] * ((i as f64 + 0.5) / n as f64)) / CELL;
            let rx = mono_range(n, |i| at(i, 0).floor() as i64, s0[0], s1[0]);
            let ry = mono_range(n, |i| at(i, 1).floor() as i64, s0[1], s1[1]);
            for i in rx.0.max(ry.0)..rx.1.min(ry.1) {
                let u = (i as f64 + 0.5) / n as f64;
                let p = [a[0] + dx * u, a[1] + dy * u];
                if !mask.inside(&sc.lines, p[0], p[1], 0.3) { continue; }
                let ze = a[2] + (b[2] - a[2]) * u;
                // (6) only an edge at a lane's own level: a lane cell within LIP_NEAR_XY of it driven within LIP_LEVEL of its
                // height (a railway's bed on the ground 6 m over a tunnel's lanes is no hand-over of theirs)
                if !lane_level(&lane_z, p[0], p[1], ze) { continue; }
                let pin = [p[0] + 0.05 * inn[0], p[1] + 0.05 * inn[1]];
                let zin = ray(tri, pin[0], pin[1]).unwrap_or(ze);
                let zt_in = ter.at(pin[0], pin[1]);
                let mut hidden = zt_in.is_finite() && zt_in > zin + 0.001 && zt_in <= zin + 0.15;
                if !hidden {
                    for &k in col_flat.at(pin[0], pin[1]).iter() {
                        let t = &tris[k as usize];
                        if t.cls != UP || t.entry == *entry { continue; }
                        if let Some(z) = ray(t, pin[0], pin[1]) { if z > zin + 0.001 && z <= zin + 0.15 { hidden = true; break; } }
                    }
                }
                if hidden { continue; }
                // (roadscan's DROP: the real step a wheel meets off this free edge, the nearest surface over or under it
                // whatever its distance (the lip's own window is 15 cm: a drop brought under it was counted as a new lip,
                // one over it as none); no metric, findings only)
                if collecting() {
                    let mut all = f64::INFINITY;
                    let zt = ter.at(p[0], p[1]);
                    if zt.is_finite() { all = (zt - ze).abs(); }
                    for &k in col_flat.at(p[0], p[1]).iter() {
                        let t = &tris[k as usize];
                        if t.cls != UP || t.entry == *entry { continue; }
                        if let Some(z) = ray(t, p[0], p[1]) { let d = (z - ze).abs(); if d < all { all = d; } }
                    }
                    if all.is_finite() && all > 0.005 {
                        note(Finding { z: ze, v: all * 1000.0, kind: tri.kind, ..Finding::at("DROP", p[0], p[1]) });
                    }
                }
                let mut best = f64::INFINITY;
                let mut other = (u32::MAX, 255u8);
                let mut terrain = false;
                let zt = ter.at(p[0], p[1]);
                if zt.is_finite() && (zt - ze).abs() <= 0.15 { best = (zt - ze).abs(); terrain = true; }
                for &k in col_flat.at(p[0], p[1]).iter() {
                    let t = &tris[k as usize];
                    if t.cls != UP || t.entry == *entry { continue; }
                    if let Some(z) = ray(t, p[0], p[1]) {
                        let d = (z - ze).abs();
                        if d <= 0.15 && d < best { best = d; terrain = false; other = (t.entry, t.kind); }
                    }
                }
                // (9) just outside the edge: the entry's own other triangles (a T seam of its mesh) and the neighbour
                // tiles' tops (a slab cut by the tile's edge), the surface going on there
                let pout = [p[0] - LIP_OUT * inn[0], p[1] - LIP_OUT * inn[1]];
                for &k in col_flat.at(pout[0], pout[1]).iter() {
                    let t = &tris[k as usize];
                    if !seamed || t.cls != UP || t.entry != *entry || k == owner || t.flags != tri.flags { continue; }
                    if let Some(z) = ray(t, pout[0], pout[1]) {
                        let d = (z - ze).abs();
                        if d <= 0.15 && d < best { best = d; terrain = false; other = (t.entry, t.kind); }
                    }
                }
                for &k in near_flat.at(pout[0], pout[1]).iter() {
                    let t = &sc.near[k as usize];
                    if let Some(z) = ray(t, pout[0], pout[1]) {
                        let d = (z - ze).abs();
                        if d <= 0.15 && d < best { best = d; terrain = false; other = (t.entry, t.kind); }
                    }
                }
                if best.is_finite() {
                    if dump && best > 0.005 { eprintln!("lip {:.3} {:.3} {:.3} {:.1} terrain={} entry={} kind={} other={} okind={}", p[0], p[1], ze, best * 1000.0, terrain, entry, tri.kind, other.0, other.1); }
                    if best > 0.005 && collecting() {
                        note(Finding { z: ze, v: best * 1000.0, kind: tri.kind, mask: terrain as u32, ..Finding::at("LIP", p[0], p[1]) });
                    }
                    lips.push(best * 1000.0);
                    if terrain { lips_terrain.push(best * 1000.0); }
                    if tri.kind == KIND_TUNNEL { lips_tunnel.push(best * 1000.0); }
                }
            }
        }
    }
    m.add("handover_samples", lips.len() as f64);
    m.add("handover_terrain_samples", lips_terrain.len() as f64);
    for (lim, name) in [(1.0, "handover_lip_over_1mm"), (5.0, "handover_lip_over_5mm"), (20.0, "handover_lip_over_20mm")] {
        m.add(name, lips.iter().filter(|&&v| v > lim).count() as f64);
    }
    if !lips.is_empty() {
        m.max("handover_lip_max_mm", lips.iter().cloned().fold(0.0, f64::max));
        m.max("handover_lip_max_p95_mm", pct(&mut lips, 0.95));
    }
    if !lips_terrain.is_empty() { m.max("handover_terrain_lip_max_p95_mm", pct(&mut lips_terrain, 0.95)); }
    if !lips_tunnel.is_empty() {
        m.add("handover_lip_tunnel_samples", lips_tunnel.len() as f64);
        m.add("handover_lip_tunnel_over_1mm", lips_tunnel.iter().filter(|&&v| v > 1.0).count() as f64);
        m.add("handover_lip_tunnel_over_5mm", lips_tunnel.iter().filter(|&&v| v > 5.0).count() as f64);
        m.max("handover_lip_tunnel_max_mm", lips_tunnel.iter().cloned().fold(0.0, f64::max));
    }
    // (T0) the tunnel checks: holes and their edges, mouth steps, the built portals (tunaudit.rs)
    {
        let all_flat = Grid::new(tris, crate::tunaudit::is_flat);
        let all_steep = Grid::new(tris, crate::tunaudit::is_steep);
        let flat_at = |x: f64, y: f64| all_flat.at(x, y).to_vec();
        let steep_around = |x0: f64, y0: f64, x1: f64, y1: f64| { let mut v = Vec::new(); all_steep.around(x0, y0, x1, y1, &mut v); v };
        let rayf = |t: &Tri, x: f64, y: f64| ray(t, x, y);
        let clipf = |t: &Tri, x0: f64, y0: f64, x1: f64, y1: f64| clip_z(t, x0, y0, x1, y1);
        let inq = |x: f64, y: f64| in_quad(&sc.quad, [x, y]);
        let faces = crate::tunaudit::Faces { flat_at: &flat_at, steep_around: &steep_around, ray: &rayf, clip_z: &clipf, in_quad: &inq };
        crate::tunaudit::holes(sc, &faces, &mut m);
        crate::tunaudit::mouths(sc, &heights, &roofed, &faces, &mut m);
        crate::tunaudit::floor_cracks(sc, &heights, &faces, &mut m);
    }
    // folds, zero-area and long triangles on the drivable / drawn road surfaces
    for t in tris.iter() {
        let road = (t.kind == KIND_ROAD && t.flags & FLAG_MARK == 0) || (t.collides && t.kind == KIND_DECK && t.flags & FLAG_DECK_TOP != 0);
        if !road { continue; }
        let c = [(t.p[0][0] + t.p[1][0] + t.p[2][0]) / 3.0, (t.p[0][1] + t.p[1][1] + t.p[2][1]) / 3.0];
        if !in_quad(&sc.quad, c) { continue; }
        let mut emax: f64 = 0.0;
        for e in 0..3 {
            let (a, b) = (t.p[e], t.p[(e + 1) % 3]);
            let (ex, ey) = (b[0] - a[0], b[1] - a[1]);
            emax = emax.max((ex * ex + ey * ey).sqrt());
        }
        m.max("edge_max_m", emax);
        if emax > 50.0 { m.add("long_edges_over_50m", 1.0); }
        if !mask.inside(&sc.lines, c[0], c[1], 0.3) { continue; }
        if t.cls == FLAT0 { m.add("zero_area_in_lane", 1.0); }
        if t.cls == DOWN { m.add("folds_in_lane", 1.0); }
    }
    m
}

/// The audit of an input blob: a JSON object, or an error.
pub fn run(bytes: &[u8]) -> Result<String, String> {
    let sc = parse(bytes)?;
    Ok(audit(&sc).json())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn flat_terrain(n: usize, z: f32) -> Terrain { Terrain { n, ox: -(n as i64) / 2, oy: -(n as i64) / 2, z: vec![z; n * n], hole: vec![0; n * n] } }

    fn quad(h: f64) -> [[f64; 2]; 4] { [[-h, -h], [h, -h], [h, h], [-h, h]] }

    fn rect(entry: u32, kind: u8, collides: bool, flags: u8, x0: f64, y0: f64, x1: f64, y1: f64, z: f64) -> Vec<Tri> {
        let mk = |p: [[f64; 3]; 3]| Tri { p, entry, kind, collides, flags, cls: classify(&p) };
        vec![mk([[x0, y0, z], [x1, y0, z], [x1, y1, z]]), mk([[x0, y0, z], [x1, y1, z], [x0, y1, z]])]
    }

    fn road_line(level: u8) -> Line { Line { level, width: 8.0, xy: vec![[-40.0, 0.0], [40.0, 0.0]], cls: String::new() } }

    #[test]
    fn terrain_matches_the_lattice() {
        let mut t = flat_terrain(4, 0.0);
        t.z[1 * 4 + 1] = 1.0;
        // (1, 1) is a lattice node: exact there; midway to (2, 2) along the diagonal of an even cell
        assert_eq!(t.at(-1.0, -1.0), 1.0);
        assert!((t.at(-0.5, -0.5) - 0.5).abs() < 1e-12);
    }

    #[test]
    fn a_pad_under_the_road_is_a_double_owner_and_a_clean_road_is_not() {
        let base = Scene { quad: quad(30.0), terrain: flat_terrain(80, 10.0), tris: vec![], lines: vec![road_line(0)], near: vec![] };
        let m = audit(&base);
        assert!(m.m.get("lane_cells").copied().unwrap_or(0.0) > 100.0);
        assert_eq!(m.m.get("double_owner_m2"), None);
        let mut sc = base;
        sc.tris = rect(0, KIND_DECK, true, 0, -10.0, -4.0, 10.0, 4.0, 9.97);
        let m = audit(&sc);
        let a = m.m["double_owner_terrain_m2"];
        assert!(a > 100.0 && a < 200.0, "{}", a);
    }

    #[test]
    fn a_barrier_across_the_lane_is_a_parapet_in_the_carriageway() {
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![road_line(0)], near: vec![] };
        let mk = |p: [[f64; 3]; 3]| Tri { p, entry: 0, kind: KIND_BARRIER, collides: true, flags: 0, cls: classify(&p) };
        sc.tris.push(mk([[0.1, -5.0, -0.1], [0.1, 5.0, -0.1], [0.1, 5.0, 1.0]]));
        sc.tris.push(mk([[0.1, -5.0, -0.1], [0.1, 5.0, 1.0], [0.1, -5.0, 1.0]]));
        let m = audit(&sc);
        let l = m.m["parapet_in_cw_m"];
        assert!(l >= 3.0 && l <= 8.0, "{}", l);
        assert!(m.m["envelope_intrusion_barrier_m2"] > 0.0);
    }

    #[test]
    fn a_deck_end_lip_is_measured_where_the_lane_crosses_it() {
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 5.0), tris: vec![], lines: vec![road_line(1)], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, 0.0, -4.5, 30.0, 4.5, 5.012);
        let m = audit(&sc);
        assert!((m.m["handover_lip_max_mm"] - 12.0).abs() < 0.01, "{:?}", m.m);
        assert!(m.m["handover_lip_over_5mm"] > 0.0);
    }

    #[test]
    fn a_slab_going_on_past_its_own_seam_or_the_tiles_edge_is_no_lip() {
        // (9) a deck top on the ground 6 cm over the terrain up to x = 0: the lips over 20 mm at its edge there
        let line = || vec![Line { level: 1, width: 8.0, xy: vec![[-40.0, 0.0], [40.0, 0.0]], cls: String::new() }];
        let at0 = |sc: &Scene| audit_findings(sc).1.iter()
            .filter(|f| f.code == "LIP" && f.x.abs() < 0.5 && f.v > 20.0).count();
        let z = 5.06;
        let left = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -40.0, -4.5, 0.0, 4.5, z);
        let sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 5.0), tris: left.clone(), lines: line(), near: vec![] };
        assert!(at0(&sc) > 0, "the edge at x = 0 hands over to the terrain 60 mm under it");
        // ... going on to x = 10 in the same mesh past a T seam at x = 0 (the right piece's own vertex on the seam, as
        // the hand-over's squares meet the rest of the slab): none there
        let mk = |p: [[f64; 3]; 3]| Tri { p, entry: 0, kind: KIND_DECK, collides: true, flags: FLAG_DECK_TOP, cls: classify(&p) };
        let mut t = left.clone();
        t.push(mk([[0.0, -4.5, z], [10.0, -4.5, z], [0.0, 0.25, z]]));
        t.push(mk([[0.0, 0.25, z], [10.0, -4.5, z], [10.0, 4.5, z]]));
        t.push(mk([[0.0, 0.25, z], [10.0, 4.5, z], [0.0, 4.5, z]]));
        let seamed = Scene { quad: quad(30.0), terrain: flat_terrain(80, 5.0), tris: t, lines: line(), near: vec![] };
        assert_eq!(at0(&seamed), 0);
        // ... or cut by the tile's edge at x = 0 (the quad ends there) and going on in the next tile: none
        let q = [[-30.0, -30.0], [0.0, -30.0], [0.0, 30.0], [-30.0, 30.0]];
        let mut cut = Scene { quad: q, terrain: flat_terrain(80, 5.0), tris: left.clone(), lines: line(), near: vec![] };
        assert!(at0(&cut) > 0, "alone, the cut edge reads the terrain under the next tile's slab");
        cut.near = rect(7, KIND_DECK, true, 0, 0.0, -4.5, 10.0, 4.5, z + 0.001).into_iter()
            .map(|t| Tri { entry: NEAR_ENTRY + 7, ..t }).collect();
        assert_eq!(at0(&cut), 0);
        // a kerb the deck rises onto over a steep face of its own is no seam: still the terrain's lip
        let mut k = left.clone();
        k.extend(rect(0, KIND_DECK, true, FLAG_DECK_TOP, 0.0, -4.5, 10.0, 4.5, z + 0.1));
        k.push(mk([[0.0, -4.5, z], [0.0, 4.5, z], [0.0, 4.5, z + 0.1]]));
        k.push(mk([[0.0, -4.5, z], [0.0, 4.5, z + 0.1], [0.0, -4.5, z + 0.1]]));
        let kerb = Scene { quad: quad(30.0), terrain: flat_terrain(80, 5.0), tris: k, lines: line(), near: vec![] };
        assert!(at0(&kerb) > 0);
    }

    #[test]
    fn a_free_edge_far_over_the_lane_is_no_lip_of_it() {
        // (6) a railway's bed 8 cm over a plate 6 m above a road on the ground (Fort McHenry's east approach: the track
        // over the box lanes): no hand-over of the lane's; the same edge at the lane's level still is
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![road_line(0)], near: vec![] };
        sc.tris = rect(0, KIND_OTHER, true, 0, -10.0, -6.0, 10.0, 6.0, 5.92);
        sc.tris.extend(rect(1, KIND_RAILCOL, true, 0, -3.0, -6.0, 3.0, 6.0, 6.0));
        let m = audit(&sc);
        assert_eq!(m.m.get("handover_lip_over_5mm").copied().unwrap_or(0.0), 0.0, "{:?}", m.m);
        sc.tris = rect(1, KIND_RAILCOL, true, 0, -3.0, -6.0, 3.0, 6.0, 0.08);
        let m = audit(&sc);
        assert!(m.m["handover_lip_over_5mm"] > 0.0, "{:?}", m.m);
    }

    /// A rectangle whose height grows `grade` per metre along x from z0 at x0 (an up face, kind `kind`).
    fn slope_rect(entry: u32, kind: u8, x0: f64, y0: f64, x1: f64, y1: f64, z0: f64, grade: f64) -> Vec<Tri> {
        let mk = |p: [[f64; 3]; 3]| Tri { p, entry, kind, collides: true, flags: 0, cls: classify(&p) };
        let (za, zb) = (z0, z0 + grade * (x1 - x0));
        vec![mk([[x0, y0, za], [x1, y0, zb], [x1, y1, zb]]), mk([[x0, y0, za], [x1, y1, zb], [x0, y1, za]])]
    }

    #[test]
    fn a_step_across_a_tunnel_lane_is_counted_and_a_steady_grade_is_not() {
        // two tunnel floors side by side under one lane (the Milchbucktunnel, 2026-11-23: two carriageways of one
        // bore on floors 1.5 m apart, a hand-over lip never seen as one, nothing within 15 cm of the edge)
        let line = Line { level: 2, width: 9.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 40.0), tris: vec![], lines: vec![line], near: vec![] };
        sc.tris = rect(0, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 0.0, 10.0);
        sc.tris.extend(rect(1, KIND_TUNNEL, true, 0, -30.0, 0.0, 30.0, 5.0, 11.5));
        let m = audit(&sc);
        let cells = m.m.get("lane_step_cells_tunnel").copied().unwrap_or(0.0);
        assert!(cells > 50.0, "{:?}", m.m);
        assert!((m.m["lane_step_max_m"] - 1.5).abs() < 1e-6, "{:?}", m.m);
        assert_eq!(m.m.get("lane_step_cells_ground"), None);
        // one floor at a steady 10 % grade: no step along or across
        let line = Line { level: 2, width: 9.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 40.0), tris: vec![], lines: vec![line], near: vec![] };
        sc.tris = slope_rect(0, KIND_TUNNEL, -30.0, -5.0, 30.0, 5.0, 10.0, 0.10);
        let m = audit(&sc);
        assert_eq!(m.m.get("lane_step_cells"), None, "{:?}", m.m);
        assert!(m.m["lane_cells"] > 500.0);
        // a 20 cm ledge along the lane: counted along it
        let line = Line { level: 2, width: 9.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 40.0), tris: vec![], lines: vec![line], near: vec![] };
        sc.tris = rect(0, KIND_TUNNEL, true, 0, -30.0, -5.0, 0.0, 5.0, 10.0);
        sc.tris.extend(rect(1, KIND_TUNNEL, true, 0, 0.0, -5.0, 30.0, 5.0, 10.2));
        let m = audit(&sc);
        assert!(m.m.get("lane_step_cells_tunnel").copied().unwrap_or(0.0) > 10.0, "{:?}", m.m);
        assert!((m.m["lane_step_max_m"] - 0.2).abs() < 1e-6, "{:?}", m.m);
    }

    #[test]
    fn ground_in_a_tunnel_lane_and_a_lane_with_no_vault_are_counted() {
        // a tunnel lane on its floor at 10 m and no vault over it (a road under the hill without its tube: the
        // Milchbucktunnel's ramps past its bore, 2026-11-23); then a vault at 16.8 m; then the ground at 12 m in it
        let line = || Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 40.0), tris: vec![], lines: vec![line()], near: vec![] };
        sc.tris = rect(0, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 10.0);
        let m = audit(&sc);
        assert!(m.m.get("tunnel_roofless_cells").copied().unwrap_or(0.0) > 500.0, "{:?}", m.m);
        assert_eq!(m.m.get("envelope_intrusion_terrain_m2"), None, "{:?}", m.m);
        let mut vault = rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 16.8);
        for t in vault.iter_mut() { t.p.swap(1, 2); t.cls = classify(&t.p); }
        sc.tris.extend(vault);
        let m = audit(&sc);
        assert_eq!(m.m.get("tunnel_roofless_cells"), None, "{:?}", m.m);
        sc.terrain = flat_terrain(80, 12.0);
        let m = audit(&sc);
        assert!(m.m.get("envelope_intrusion_terrain_m2").copied().unwrap_or(0.0) > 100.0, "{:?}", m.m);
    }

    #[test]
    fn lanes_are_driven_on_their_own_surface_in_a_stack() {
        // (11) a ground lane at 10 m whose terrain drops to 4 m under a deck lying in the road (a passage under it): on
        // the deck, nothing over it
        let line = |level: u8| Line { level, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut ter = flat_terrain(80, 10.0);
        for (i, z) in ter.z.iter_mut().enumerate() { if (37..=43).contains(&(i % 80)) { *z = 4.0; } }
        let mut sc = Scene { quad: quad(30.0), terrain: ter, tris: vec![], lines: vec![line(0)], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -6.0, -6.0, 6.0, 6.0, 10.01);
        let m = audit(&sc);
        assert_eq!(m.m.get("clearance_short_cells"), None, "{:?}", m.m);
        assert_eq!(m.m.get("lane_step_cells"), None, "{:?}", m.m);
        // a bridge lane on its deck at 10 m, another bridge 7 m over it: no step up onto that one and down again
        sc.lines = vec![line(1)];
        sc.terrain = flat_terrain(80, 0.0);
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -4.0, 30.0, 4.0, 10.0);
        sc.tris.extend(rect(1, KIND_DECK, true, FLAG_DECK_TOP, -4.0, -30.0, 4.0, 30.0, 17.0));
        let m = audit(&sc);
        assert_eq!(m.m.get("lane_step_cells"), None, "{:?}", m.m);
    }

    #[test]
    fn a_tunnel_lane_runs_on_its_deck_not_on_its_arch() {
        // a low arch: its road deck at 10 m, the vault's underside at 15 m, its stone top facing up at 15.6 m under
        // the ground at 16.2 m: the lane on its deck, roofed, no ground in it
        let line = Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 16.2), tris: vec![], lines: vec![line], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -4.0, 30.0, 4.0, 10.0);
        sc.tris.extend(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 9.9));
        let mut vault = rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 15.0);
        for t in vault.iter_mut() { t.p.swap(1, 2); t.cls = classify(&t.p); }
        sc.tris.extend(vault);
        sc.tris.extend(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 15.6));
        // and a bridge crossing high over the hill above it
        sc.tris.extend(rect(2, KIND_DECK, true, FLAG_DECK_TOP, -4.0, -30.0, 4.0, 30.0, 40.0));
        let m = audit(&sc);
        assert_eq!(m.m.get("tunnel_roofless_cells"), None, "{:?}", m.m);
        assert_eq!(m.m.get("envelope_intrusion_terrain_m2"), None, "{:?}", m.m);
        assert_eq!(m.m.get("hole_cells"), None, "{:?}", m.m);
        // and an open stretch of a tunnel's line, on the ground: no hole
        let line = Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 3.0), tris: vec![], lines: vec![line], near: vec![] };
        let m = audit(&sc);
        assert_eq!(m.m.get("hole_cells"), None, "{:?}", m.m);
    }

    #[test]
    fn a_tunnel_lane_keeps_its_floor_under_and_over_other_tunnels() {
        // a tunnel lane on its deck at 10 m in its tube (vault 16.8 m); over x in [-5, 5] another tunnel crosses 22 m
        // over it (its deck at 32 m, its vault at 37 m), over x in [10, 20] a railway tunnel 13 m under it (its floor
        // at -3 m, its vault at 3 m): the lane on its own floor all along, roofed, no step
        let line = Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 60.0), tris: vec![], lines: vec![line], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -4.0, 30.0, 4.0, 10.0);
        let down = |mut v: Vec<Tri>| { for t in v.iter_mut() { t.p.swap(1, 2); t.cls = classify(&t.p); } v };
        sc.tris.extend(down(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 16.8)));
        sc.tris.extend(rect(2, KIND_DECK, true, FLAG_DECK_TOP, -5.0, -30.0, 5.0, 30.0, 32.0));
        sc.tris.extend(down(rect(3, KIND_TUNNEL, true, 0, -6.0, -30.0, 6.0, 30.0, 37.0)));
        sc.tris.extend(rect(4, KIND_TUNNEL, true, 0, 10.0, -30.0, 20.0, 30.0, -3.0));
        sc.tris.extend(down(rect(5, KIND_TUNNEL, true, 0, 10.0, -30.0, 20.0, 30.0, 3.0)));
        let m = audit(&sc);
        assert_eq!(m.m.get("lane_step_cells"), None, "{:?}", m.m);
        assert_eq!(m.m.get("tunnel_roofless_cells"), None, "{:?}", m.m);
        assert_eq!(m.m.get("hole_cells"), None, "{:?}", m.m);
    }

    #[test]
    fn a_tunnel_lane_leaves_a_buried_box_s_roof_for_the_floor_under_it() {
        // (5) a box: its deck at 10 m from x = -20 on (the tile's clip before it), its vault's underside and its roof's
        // top at 15 m, another tube's vault at 17.3 m over the roof, the ground at 16 m: a row seeded on the roof (the
        // lowest roofed candidate where the deck is clipped) takes the deck under it where it starts, not the roof
        let line = Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 16.0), tris: vec![], lines: vec![line], near: vec![] };
        let down = |mut v: Vec<Tri>| { for t in v.iter_mut() { t.p.swap(1, 2); t.cls = classify(&t.p); } v };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -20.0, -4.0, 30.0, 4.0, 10.0);
        sc.tris.extend(down(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 15.0)));
        sc.tris.extend(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 15.0));
        sc.tris.extend(down(rect(2, KIND_TUNNEL, true, 0, -30.0, -8.0, 30.0, 8.0, 17.3)));
        let m = audit(&sc);
        // (the ground 1 m over the roof only where the deck is clipped: 5 m of the lane, not 50 m)
        let t = m.m.get("envelope_intrusion_terrain_m2").copied().unwrap_or(0.0);
        assert!(t > 0.0 && t <= 45.0, "{:?}", m.m);
        // a drawn road over the vault of another under it (a double deck) keeps its own floor
        let line = Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: String::new() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 40.0), tris: vec![], lines: vec![line], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -4.0, 30.0, 4.0, 15.5);
        sc.tris.extend(rect(0, KIND_DECK, true, FLAG_DECK_TOP, -20.0, -4.0, 30.0, 4.0, 10.0));
        sc.tris.extend(down(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 15.0)));
        sc.tris.extend(down(rect(2, KIND_TUNNEL, true, 0, -30.0, -8.0, 30.0, 8.0, 21.0)));
        let m = audit(&sc);
        assert_eq!(m.m.get("lane_step_cells"), None, "{:?}", m.m);
    }

    #[test]
    fn a_low_deck_over_a_road_blocks_the_opening() {
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![road_line(0)], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -5.0, -6.0, 5.0, 6.0, 3.0);
        let mut low = rect(0, KIND_DECK, true, 0, -5.0, -6.0, 5.0, 6.0, 2.0);
        for t in low.iter_mut() { t.p.swap(1, 2); t.cls = classify(&t.p); }
        sc.tris.extend(low);
        let m = audit(&sc);
        assert!(m.m["opening_blocked_m2"] > 10.0);
        assert!(m.m["clearance_short_cells"] > 10.0);
        assert!(m.m["envelope_overhead_m2"] > 10.0);
    }

    #[test]
    fn the_clearance_floor_is_by_the_class_of_the_road_under_the_deck() {
        assert_eq!(clearance_floor("service"), 4.0);
        assert_eq!(clearance_floor("track"), 4.0);
        // only the exact classes: no case folding, no "_link" stripping, missing or unknown keeps 4.25
        for c in ["motorway", "motorway_link", "primary", "residential", "unclassified", "", "unknown", "Service",
                  " service", "service_link", "track_link", "services", "service\0"] {
            assert_eq!(clearance_floor(c), 4.25, "{c:?}");
        }
        // a deck `soffit` m over a ground lane of the class
        let run = |cls: &str, soffit: f64| {
            let mut line = road_line(0);
            line.cls = cls.to_string();
            let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![line], near: vec![] };
            sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -5.0, -6.0, 5.0, 6.0, soffit + 0.5);
            sc.tris.extend(down(rect(0, KIND_DECK, true, 0, -5.0, -6.0, 5.0, 6.0, soffit)));
            audit(&sc).m
        };
        let get = |m: &BTreeMap<&'static str, f64>, k: &str| m.get(k).copied().unwrap_or(0.0);
        // 4.1 m: short over a motorway (and over no class), cleared over service and track: the relief counted
        for cls in ["motorway", "", "service_link"] {
            let m = run(cls, 4.1);
            assert!(get(&m, "clearance_short_cells") > 10.0, "{cls}: {m:?}");
            assert_eq!((m.get("clearance_short_cells_lowfloor"), m.get("clearance_relieved_cells")), (None, None), "{cls}");
        }
        for cls in ["service", "track"] {
            let m = run(cls, 4.1);
            assert_eq!(m.get("clearance_short_cells"), None, "{cls}: {m:?}");
            assert_eq!(m.get("clearance_short_cells_lowfloor"), None, "{cls}");
            assert_eq!(get(&m, "clearance_relieved_cells"), get(&m, "under_structure_cells"), "{cls}: {m:?}");
            assert!(get(&m, "clearance_relieved_cells") > 10.0);
        }
        // 3.9 m: short over every class; the service lane's cells are the low-floor ones
        let (mw, sv) = (run("motorway", 3.9), run("service", 3.9));
        assert_eq!(get(&mw, "clearance_short_cells"), get(&sv, "clearance_short_cells"));
        assert_eq!(get(&sv, "clearance_short_cells_lowfloor"), get(&sv, "clearance_short_cells"));
        assert_eq!(sv.get("clearance_relieved_cells"), None);
        assert_eq!(mw.get("clearance_short_cells_lowfloor"), None);
        // 4.3 m: clear over every class, nothing relieved
        for cls in ["motorway", "service"] {
            let m = run(cls, 4.3);
            assert_eq!((m.get("clearance_short_cells"), m.get("clearance_relieved_cells")), (None, None), "{cls}");
        }
    }

    fn down(mut v: Vec<Tri>) -> Vec<Tri> { for t in v.iter_mut() { t.p.swap(1, 2); t.cls = classify(&t.p); } v }

    #[test]
    fn a_mixed_crossing_is_judged_per_lane_by_its_own_class() {
        // a motorway along x and a service road along y crossing on the ground under one deck 4.1 m up: the motorway's
        // cells short (CS on line 0 only), the service road's relieved, the overlap judged per sample's own line
        let mut a = road_line(0);
        a.cls = "motorway".into();
        let b = Line { level: 0, width: 8.0, xy: vec![[0.0, -40.0], [0.0, 40.0]], cls: "service".into() };
        let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![a, b], near: vec![] };
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -6.0, -6.0, 6.0, 6.0, 4.6);
        sc.tris.extend(down(rect(0, KIND_DECK, true, 0, -6.0, -6.0, 6.0, 6.0, 4.1)));
        let (m, f) = audit_findings(&sc);
        let cs: Vec<&Finding> = f.iter().filter(|f| f.code == "CS").collect();
        assert!(!cs.is_empty());
        assert!(cs.iter().all(|f| f.line == 0 && (f.v - 4.1).abs() < 1e-9), "{cs:?}");
        assert_eq!(m.m["clearance_short_cells"], cs.len() as f64);
        assert!(m.m["clearance_relieved_cells"] > 10.0);
        assert_eq!(m.m["clearance_short_cells"] + m.m["clearance_relieved_cells"], m.m["under_structure_cells"]);
        assert_eq!(m.m.get("clearance_short_cells_lowfloor"), None);
    }

    #[test]
    fn stacked_bridge_and_tunnel_lanes_are_not_scored_by_class() {
        // (10) the class rule reads ground lanes only (a bridge lane's drive height is the highest deck top at its cell,
        // so a stack's lower deck is read on the upper one): a bridge lane under a railway's underside 4.1 m up, and a
        // tunnel lane under its vault 4.1 m up, give the same bytes for every class, with no class keys
        let class_key = |j: &str| ["clearance_short_cells_bridge", "clearance_short_cells_tunnel", "relieved", "lowfloor"].iter().any(|k| j.contains(k));
        let bridge = |cls: &str| {
            let mut line = road_line(1);
            line.cls = cls.into();
            let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![line], near: vec![] };
            sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -5.0, 30.0, 5.0, 10.0);
            sc.tris.extend(rect(1, KIND_RAIL, true, 0, -3.0, -8.0, 3.0, 8.0, 14.6));
            sc.tris.extend(down(rect(1, KIND_RAIL, true, 0, -3.0, -8.0, 3.0, 8.0, 14.1)));
            audit(&sc).json()
        };
        let b = bridge("service");
        assert!(!class_key(&b), "{b}");
        assert!(b.contains("\"envelope_overhead_m2\":"), "(the rail is over the lane) {b}");
        assert_eq!(b, bridge("primary"));
        assert_eq!(b, bridge(""));
        let tunnel = |cls: &str| {
            let line = Line { level: 2, width: 7.0, xy: vec![[-25.0, 0.0], [25.0, 0.0]], cls: cls.into() };
            let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 60.0), tris: vec![], lines: vec![line], near: vec![] };
            sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -4.0, 30.0, 4.0, 10.0);
            sc.tris.extend(down(rect(1, KIND_TUNNEL, true, 0, -30.0, -5.0, 30.0, 5.0, 14.1)));
            audit(&sc).json()
        };
        let t = tunnel("track");
        assert!(!class_key(&t), "{t}");
        assert_eq!(t, tunnel("motorway"));
        assert_eq!(t, tunnel(""));
        // two decks: a motorway bridge lane (level 1) 6 m under an upper deck whose service lane runs 4.10 m under a
        // railway: adding the lower lane adds no class keys (and the upper lane's class none either)
        let stack = |with_lower: bool, upper_cls: &str| {
            let mut upper = Line { level: 1, width: 8.0, xy: vec![[0.0, -40.0], [0.0, 40.0]], cls: upper_cls.into() };
            upper.cls = upper_cls.into();
            let mut lines = vec![upper];
            if with_lower { let mut l = road_line(1); l.cls = "motorway".into(); lines.push(l); }
            let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines, near: vec![] };
            sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -5.0, 30.0, 5.0, 10.0);
            sc.tris.extend(rect(1, KIND_DECK, true, FLAG_DECK_TOP, -5.0, -30.0, 5.0, 30.0, 16.5));
            sc.tris.extend(down(rect(1, KIND_DECK, true, 0, -5.0, -30.0, 5.0, 30.0, 16.0)));
            sc.tris.extend(rect(2, KIND_RAIL, true, 0, -8.0, -3.0, 8.0, 3.0, 21.1));
            sc.tris.extend(down(rect(2, KIND_RAIL, true, 0, -8.0, -3.0, 8.0, 3.0, 20.6)));
            audit(&sc).json()
        };
        for with_lower in [false, true] {
            let j = stack(with_lower, "service");
            assert!(!class_key(&j), "{with_lower}: {j}");
            assert_eq!(j, stack(with_lower, "primary"), "{with_lower}");
        }
    }

    /// The fixed part of an input up to the terrain: the quad of quad(30), a terrain of n (no data after it).
    fn head(n: u32) -> Vec<u8> {
        let mut b = b"RSAUDIT1".to_vec();
        for q in quad(30.0) { b.extend(q[0].to_le_bytes()); b.extend(q[1].to_le_bytes()); }
        b.extend(n.to_le_bytes());
        b.extend(0i64.to_le_bytes());
        b.extend(0i64.to_le_bytes());
        b
    }

    #[test]
    fn a_short_input_declaring_huge_counts_is_refused_at_once() {
        let max = u32::MAX.to_le_bytes();
        let mut cases: Vec<(&str, Vec<u8>)> = Vec::new();
        cases.push(("terrain 20000 with no data", head(20000)));
        let mut b = head(0); b.extend(max); cases.push(("entries", b));
        let mut b = head(0); b.extend(1u32.to_le_bytes()); b.extend([KIND_DECK, 1]); b.extend(max); cases.push(("tris", b));
        let mut b = head(0); b.extend(0u32.to_le_bytes()); b.extend(max); cases.push(("lines", b));
        let mut b = head(0); b.extend(0u32.to_le_bytes()); b.extend(1u32.to_le_bytes()); b.push(0); b.extend(8.0f64.to_le_bytes());
        b.extend(max); cases.push(("points", b));
        let mut b = head(0); b.extend(0u32.to_le_bytes()); b.extend(0u32.to_le_bytes()); b.extend(b"NEAR"); b.extend(max);
        cases.push(("NEAR", b));
        let mut b = head(0); b.extend(0u32.to_le_bytes()); b.extend(0u32.to_le_bytes()); b.extend(b"CLS1"); b.extend(max);
        cases.push(("CLS1", b));
        for (what, b) in cases {
            let t0 = std::time::Instant::now();
            assert!(parse(&b).is_err(), "{what}");
            assert!(run(&b).is_err(), "{what}");
            assert!(t0.elapsed().as_secs_f64() < 1.0, "{what}: {:?}", t0.elapsed());
        }
        // the same input with the counts it backs (0) parses
        let mut b = head(0); b.extend(0u32.to_le_bytes()); b.extend(0u32.to_le_bytes());
        assert!(parse(&b).is_ok());
    }

    /// head(0), no triangles, one ground lane of width w through pts.
    fn lane_blob(w: f64, pts: &[[f64; 2]]) -> Vec<u8> {
        let mut b = head(0);
        b.extend(0u32.to_le_bytes());
        b.extend(1u32.to_le_bytes());
        b.push(0);
        b.extend(w.to_le_bytes());
        b.extend((pts.len() as u32).to_le_bytes());
        for p in pts { b.extend(p[0].to_le_bytes()); b.extend(p[1].to_le_bytes()); }
        b
    }

    /// head(0), n colliding deck tops (one entry), each the triangle t, no lanes.
    fn tris_blob(n: u32, t: [[f64; 3]; 3]) -> Vec<u8> {
        let mut b = head(0);
        b.extend(1u32.to_le_bytes());
        b.extend([KIND_DECK, 1]);
        b.extend(n.to_le_bytes());
        for _ in 0..n { b.push(FLAG_DECK_TOP); for v in t { for c in v { b.extend(c.to_le_bytes()); } } }
        b.extend(0u32.to_le_bytes());
        b
    }

    #[test]
    fn inputs_whose_grids_would_need_gigabytes_are_refused_before_allocating() {
        // (Codex r240f) a 1000 m wide lane of 20000 points (320 KB) and 10000 colliding deck tops 394 m wide (730 KB)
        // aborted under a 2 GB address space: every segment listed in up to 20000 8 m cells, every triangle in up to
        // 40000 2 m cells in each of its grids. The counts come from bucket_entries (nothing allocated by the asserts).
        let wide_lane = |pts: &[[f64; 2]]| Line { level: 0, width: 1000.0, xy: pts.to_vec(), cls: String::new() };
        // one point 20000 times: zero-length segments, which LaneMask::inside never matches, are listed nowhere
        let same = vec![[0.0, 0.0]; 20000];
        assert_eq!(bucket_entries(&[], &[wide_lane(&same)], &[]), 0);
        let t0 = std::time::Instant::now();
        assert!(run(&lane_blob(1000.0, &same)).is_ok());
        assert!(t0.elapsed().as_secs_f64() < 5.0, "{:?}", t0.elapsed());
        // points 0.5 mm apart (under 1 mm: no sample work) each in 126 x 126 cells: 3.2e8 entries, refused at once
        let zig: Vec<[f64; 2]> = (0..20000).map(|i| [if i % 2 == 0 { 0.0 } else { 0.0005 }, 0.0]).collect();
        assert_eq!(bucket_entries(&[], &[wide_lane(&zig)], &[]), 19999 * 126 * 126);
        // (Codex r240g) a negative width shrinks a segment's box to an empty span: 0 cells, never a negative count that
        // would offset the zig lane's entries; a negative-width line next to the zig lane is still refused
        let neg = || Line { level: 0, width: -2e5, xy: vec![[1e7, 0.0], [1e7, 3.5e5]], cls: String::new() };
        assert_eq!(seg_span(&neg(), 0).map(|s| s.1), Some(0));
        assert_eq!(bucket_entries(&[], &[neg()], &[]), 0);
        assert_eq!(bucket_entries(&[], &[wide_lane(&zig), neg()], &[]), 19999 * 126 * 126);
        assert!(bucket_entries(&[], &[wide_lane(&zig), neg()], &[]) > BUCKET_ENTRIES_MAX);
        // the same through parse: the zig lane plus the negative one is refused; the negative one alone parses and runs
        let two = |lines: &[(f64, Vec<[f64; 2]>)]| {
            let mut b = head(0);
            b.extend(0u32.to_le_bytes());
            b.extend((lines.len() as u32).to_le_bytes());
            for (w, pts) in lines {
                b.push(0);
                b.extend(w.to_le_bytes());
                b.extend((pts.len() as u32).to_le_bytes());
                for p in pts { b.extend(p[0].to_le_bytes()); b.extend(p[1].to_le_bytes()); }
            }
            b
        };
        let negpts = vec![[1e7, 0.0], [1e7, 3.5e5]];
        let e = parse(&two(&[(1000.0, zig.clone()), (-2e5, negpts.clone())])).err().expect("refused");
        assert!(e.starts_with("audit input: triangles or lanes too wide"), "{e}");
        assert!(parse(&two(&[(-2e5, negpts)])).is_ok());
        assert_eq!(span_cells(5, 4, 0, 9, 100), Some(0));
        assert_eq!(span_cells(0, 9, 5, 2, 100), Some(0));
        let t0 = std::time::Instant::now();
        let e = parse(&lane_blob(1000.0, &zig)).err().expect("refused");
        assert!(e.starts_with("audit input: triangles or lanes too wide"), "{e}");
        assert!(run(&lane_blob(1000.0, &zig)).is_err());
        assert!(t0.elapsed().as_secs_f64() < 5.0, "{:?}", t0.elapsed());
        // the deck tops: 198 x 198 cells each (39204, under TRI_SPAN_MAX), so wide: 14 x 14 blocks in each of the 3
        // grids keeping them (col_flat, deck_top, tunaudit's flat), not 39204 cells
        let t = [[-197.0, -197.0, 0.0], [197.0, -197.0, 0.0], [-197.0, 197.0, 0.0]];
        let tri = Tri { p: t, entry: 0, kind: KIND_DECK, collides: true, flags: FLAG_DECK_TOP, cls: classify(&t) };
        assert_eq!(tri_span(&tri).map(|s| s.1), Some(39204));
        assert_eq!(tri_place(&tri).map(|p| (p.1, p.2)), Some((true, 196)));
        assert_eq!(bucket_entries(&vec![tri; 10000], &[], &[]), 10000 * 3 * 196);
        let t0 = std::time::Instant::now();
        assert!(run(&tris_blob(10000, t)).is_ok());
        assert!(t0.elapsed().as_secs_f64() < 30.0, "{:?}", t0.elapsed());
        // twice as many: 11.76M entries, over the cap, refused at once
        assert!(bucket_entries(&vec![tri; 20000], &[], &[]) > BUCKET_ENTRIES_MAX);
        let t0 = std::time::Instant::now();
        assert!(parse(&tris_blob(20000, t)).err().expect("refused").starts_with("audit input: triangles or lanes too wide"));
        assert!(t0.elapsed().as_secs_f64() < 5.0, "{:?}", t0.elapsed());
    }

    #[test]
    fn the_grid_lists_what_every_cell_of_a_box_would() {
        // narrow and wide triangles (wide: listed per COARSE block with their box) against a plain per-cell listing:
        // the same ids in the same order at every point, and the same around() sets
        let mut seed: u64 = 12345;
        let mut rnd = move |lo: f64, hi: f64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            lo + (hi - lo) * ((seed >> 11) as f64 / (1u64 << 53) as f64)
        };
        let mut tris = Vec::new();
        for k in 0..300 {
            let s = if k % 3 == 0 { rnd(20.0, 390.0) } else { rnd(0.1, 12.0) };
            let (x, y) = (rnd(-300.0, 300.0), rnd(-300.0, 300.0));
            let p = [[x, y, 0.0], [x + s * rnd(0.0, 1.0), y + s * rnd(-1.0, 1.0), 0.0], [x - s * rnd(-1.0, 1.0), y + s, 0.0]];
            tris.push(Tri { p, entry: k, kind: KIND_DECK, collides: true, flags: 0, cls: classify(&p) });
        }
        let g = Grid::new(&tris, |t| t.entry % 7 != 3);
        assert!(!g.wide.is_empty() && !g.cells.is_empty());
        let mut plain: BTreeMap<(i64, i64), Vec<u32>> = BTreeMap::new();
        for (k, t) in tris.iter().enumerate() {
            if t.entry % 7 == 3 { continue; }
            let Some(((i0, i1, j0, j1), _)) = tri_span(t) else { continue };
            for i in i0..=i1 { for j in j0..=j1 { plain.entry((i, j)).or_default().push(k as u32); } }
        }
        let (mut got, mut want) = (Vec::new(), Vec::new());
        for _ in 0..4000 {
            let (x, y) = (rnd(-700.0, 700.0), rnd(-700.0, 700.0));
            let cell = ((x / GRID).floor() as i64, (y / GRID).floor() as i64);
            assert_eq!(&*g.at(x, y), plain.get(&cell).map(|v| v.as_slice()).unwrap_or(&[]), "{x} {y}");
            let h = rnd(0.0, 40.0);
            g.around(x - h, y - h, x + h, y + h, &mut got);
            want.clear();
            for i in ((x - h) / GRID).floor() as i64..=((x + h) / GRID).floor() as i64 {
                for j in ((y - h) / GRID).floor() as i64..=((y + h) / GRID).floor() as i64 {
                    if let Some(v) = plain.get(&(i, j)) { want.extend_from_slice(v); }
                }
            }
            want.sort_unstable();
            want.dedup();
            assert_eq!(got, want, "{x} {y} {h}");
        }
    }

    #[test]
    fn huge_but_finite_coordinates_run_and_huge_lanes_are_refused() {
        // a tris triangle and a NEAR triangle out at +-1e300 (finite): the audit runs to the end, no panic, no hang
        let base = || Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![road_line(0)], near: vec![] };
        let far = [[-1e300, -1e300, 0.0], [1e300, -1e300, 1e300], [0.0, 1e300, -1e300]];
        let mut sc = base();
        sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -30.0, -5.0, 30.0, 5.0, 0.2);
        sc.tris.push(Tri { p: far, entry: 1, kind: KIND_DECK, collides: true, flags: FLAG_DECK_TOP, cls: classify(&far) });
        sc.near.push(Tri { p: far, entry: NEAR_ENTRY + 2, kind: KIND_DECK, collides: true, flags: 0, cls: classify(&far) });
        let j = run(&blob(&sc, &["NEAR"])).unwrap();
        assert!(j.contains("\"audit_version\":"), "{j}");
        assert_eq!(j, audit(&sc).json());
        // a lane 1e300 m wide, or 1e200 m long: refused
        let mut wide = base();
        wide.lines[0].width = 1e300;
        assert!(parse(&blob(&wide, &[])).is_err());
        let mut long = base();
        long.lines[0].xy = vec![[-1e200, 0.0], [1e200, 0.0]];
        assert!(parse(&blob(&long, &[])).is_err());
        let mut far_off = base();
        far_off.lines[0].xy = vec![[1e200, 0.0], [1e200, 10.0]];
        assert!(parse(&blob(&far_off, &[])).is_ok(), "(a short lane far from the tile is no work)");
    }

    #[test]
    fn a_wall_standing_on_the_ground_at_2_pow_57_is_no_structure_over_the_lane_as_in_9() {
        // at 2^57 m one f64 step is 32 m: drive + 1.0 == drive, so a steep deck wall whose foot is exactly the drive
        // height across the lane is "overhead" (zl >= drive + 1.0) with gap 0, and drive + 15.0 == drive keeps it out
        // of the under-structure guard: no under_structure_cells and no clearance_short_cells (v9's bytes), whatever
        // the class (the class rule sits inside that guard)
        let z = (1u64 << 57) as f64;
        assert_eq!(z + 1.0, z);
        let run_cls = |cls: &str| {
            let mut line = road_line(0);
            line.cls = cls.into();
            let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, z as f32), tris: vec![], lines: vec![line], near: vec![] };
            let mk = |p: [[f64; 3]; 3]| Tri { p, entry: 0, kind: KIND_DECK, collides: true, flags: 0, cls: classify(&p) };
            sc.tris.push(mk([[0.1, -5.0, z], [0.1, 5.0, z], [0.1, 5.0, z + 64.0]]));
            sc.tris.push(mk([[0.1, -5.0, z], [0.1, 5.0, z + 64.0], [0.1, -5.0, z + 64.0]]));
            assert_eq!(sc.tris[0].cls, STEEP);
            audit(&sc)
        };
        for cls in ["", "service", "motorway"] {
            let m = run_cls(cls);
            assert!(m.m["lane_cells"] > 100.0, "{cls}: {:?}", m.m);
            assert!(m.m.get("envelope_overhead_m2").is_some(), "(the wall is read as overhead) {cls}: {:?}", m.m);
            assert_eq!(m.m.get("under_structure_cells"), None, "{cls}: {:?}", m.m);
            assert_eq!(m.m.get("clearance_short_cells"), None, "{cls}: {:?}", m.m);
            assert_eq!((m.m.get("clearance_relieved_cells"), m.m.get("clearance_short_cells_lowfloor")), (None, None), "{cls}");
        }
        assert_eq!(run_cls("service").json(), run_cls("").json());
    }

    /// A scene as checks.py's audit_input writes it: entries by runs of (entry, kind, collides); then the optional
    /// sections in the order given ("NEAR" from sc.near by its entry less NEAR_ENTRY; "CLS1" from the lines' classes).
    fn blob(sc: &Scene, sections: &[&str]) -> Vec<u8> {
        let mut b = b"RSAUDIT1".to_vec();
        for q in sc.quad { b.extend(q[0].to_le_bytes()); b.extend(q[1].to_le_bytes()); }
        let t = &sc.terrain;
        b.extend((t.n as u32).to_le_bytes());
        b.extend(t.ox.to_le_bytes());
        b.extend(t.oy.to_le_bytes());
        for z in &t.z { b.extend(z.to_le_bytes()); }
        b.extend(&t.hole);
        let mut runs: Vec<(u8, bool, Vec<&Tri>)> = Vec::new();
        let mut last = None;
        for tr in &sc.tris {
            let key = (tr.entry, tr.kind, tr.collides);
            if last != Some(key) { runs.push((tr.kind, tr.collides, vec![])); last = Some(key); }
            runs.last_mut().unwrap().2.push(tr);
        }
        b.extend((runs.len() as u32).to_le_bytes());
        for (kind, collides, ts) in &runs {
            b.push(*kind);
            b.push(*collides as u8);
            b.extend((ts.len() as u32).to_le_bytes());
            for tr in ts { b.push(tr.flags); for v in tr.p { for c in v { b.extend(c.to_le_bytes()); } } }
        }
        b.extend((sc.lines.len() as u32).to_le_bytes());
        for l in &sc.lines {
            b.push(l.level);
            b.extend(l.width.to_le_bytes());
            b.extend((l.xy.len() as u32).to_le_bytes());
            for p in &l.xy { b.extend(p[0].to_le_bytes()); b.extend(p[1].to_le_bytes()); }
        }
        for s in sections {
            match *s {
                "NEAR" => {
                    b.extend(b"NEAR");
                    b.extend((sc.near.len() as u32).to_le_bytes());
                    for tr in &sc.near {
                        b.extend((tr.entry - NEAR_ENTRY).to_le_bytes());
                        b.push(tr.kind);
                        for v in tr.p { for c in v { b.extend(c.to_le_bytes()); } }
                    }
                }
                "CLS1" => {
                    b.extend(b"CLS1");
                    b.extend((sc.lines.len() as u32).to_le_bytes());
                    for l in &sc.lines { b.push(l.cls.len() as u8); b.extend(l.cls.as_bytes()); }
                }
                _ => b.extend(s.as_bytes()),
            }
        }
        b
    }

    #[test]
    fn the_input_carries_the_classes_with_the_neighbours_tops_in_either_order() {
        // a ground lane under a deck 4.1 m up, a neighbour's top beside it: CLS1 and NEAR read in either order, each
        // once; an input without CLS1 (as before 10) gives the same bytes as one whose classes keep 4.25 m
        let scene = |cls: &str| {
            let mut line = road_line(0);
            line.cls = cls.into();
            let mut sc = Scene { quad: quad(30.0), terrain: flat_terrain(80, 0.0), tris: vec![], lines: vec![line], near: vec![] };
            sc.tris = rect(0, KIND_DECK, true, FLAG_DECK_TOP, -5.0, -6.0, 5.0, 6.0, 4.6);
            sc.tris.extend(down(rect(0, KIND_DECK, true, 0, -5.0, -6.0, 5.0, 6.0, 4.1)));
            sc.near = rect(NEAR_ENTRY + 3, KIND_DECK, true, 0, 30.0, -6.0, 34.0, 6.0, 0.05);
            sc
        };
        let (svc, mw, none) = (scene("service"), scene("motorway"), scene(""));
        for order in [&["NEAR", "CLS1"][..], &["CLS1", "NEAR"][..]] {
            let got = parse(&blob(&svc, order)).unwrap();
            assert_eq!(got.lines[0].cls, "service", "{order:?}");
            assert_eq!(got.near.len(), 2, "{order:?}");
            assert!(got.near.iter().all(|t| t.entry == NEAR_ENTRY + 3 && t.kind == KIND_DECK));
        }
        let json = |b: Vec<u8>| run(&b).unwrap();
        assert_eq!(json(blob(&svc, &["NEAR", "CLS1"])), json(blob(&svc, &["CLS1", "NEAR"])));
        assert_eq!(json(blob(&svc, &["NEAR", "CLS1"])), audit(&svc).json());
        let legacy = json(blob(&none, &["NEAR"]));
        assert!(legacy.contains("\"clearance_short_cells\":"), "{legacy}");
        assert!(!legacy.contains("relieved") && !legacy.contains("lowfloor"), "{legacy}");
        assert_eq!(legacy, json(blob(&mw, &["NEAR", "CLS1"])));
        assert_eq!(legacy, json(blob(&none, &["NEAR", "CLS1"])));
        assert_eq!(json(blob(&none, &[])), json(blob(&mw, &["CLS1"])));
        assert_ne!(legacy, json(blob(&svc, &["NEAR", "CLS1"])));
        // the parse of an input without CLS1: every class empty, NEAR as before
        let got = parse(&blob(&svc, &["NEAR"])).unwrap();
        assert_eq!((got.lines[0].cls.as_str(), got.near.len()), ("", 2));
        // malformed: a section twice, a count that is not the lines', a truncated class
        assert!(parse(&blob(&svc, &["CLS1", "CLS1"])).is_err());
        assert!(parse(&blob(&svc, &["NEAR", "CLS1", "NEAR"])).is_err());
        let mut bad = blob(&svc, &["CLS1"]);
        let at = bad.len() - 1 - 7 - 4;
        bad[at..at + 4].copy_from_slice(&2u32.to_le_bytes());
        assert!(parse(&bad).is_err());
        let mut cut = blob(&svc, &["CLS1"]);
        cut.pop();
        assert!(parse(&cut).is_err());
        // trailing bytes that are no section are left unread, as before 10
        assert_eq!(parse(&blob(&svc, &["NEAR", "XXXX"])).unwrap().near.len(), 2);
    }
}

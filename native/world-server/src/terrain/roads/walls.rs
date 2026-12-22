//! Cast against indexed building walls in the first selected cell's
//! frame. Borrow the single-precision store and widen only visited walls.
use super::{
    levels::{Point, Ring},
    measured, wall_cells,
    wall_index::Index,
    wall_profile,
};
use crate::geodesy::{self, g2e_one, Frame};
use std::{borrow::Cow, collections::HashMap};

pub struct Cell<'a> {
    frame: Frame,
    segments: Cow<'a, [[f32; 4]]>,
    index: Index,
    fallback: bool,
}

impl<'a> Cell<'a> {
    pub fn new(frame: Frame, segments: &'a [[f32; 4]]) -> Result<Self, &'static str> {
        Self::with_limit(frame, segments, super::wall_index::DEFAULT_REFERENCES)
    }

    pub fn with_limit(
        frame: Frame,
        segments: &'a [[f32; 4]],
        max_refs: u32,
    ) -> Result<Self, &'static str> {
        Ok(Self {
            frame,
            fallback: false,
            segments: Cow::Borrowed(segments),
            index: Index::build_with_limit(segments, max_refs)?,
        })
    }
}

/// Stored wall segments are relative to the midpoint of the cell
/// bounds. The midpoint of the fractional Mercator row is different.
pub fn cell_frame((x, y): (i64, i64)) -> Result<Frame, &'static str> {
    const N: i64 = 1 << 14;
    if !(0..N).contains(&x) || !(0..N).contains(&y) {
        return Err("invalid wall cell key");
    }
    let n = N as f64;
    let lon = |i: i64| i as f64 / n * 360. - 180.;
    let lat = |i: i64| {
        libm::atan(libm::sinh(std::f64::consts::PI * (1. - 2. * i as f64 / n))).to_degrees()
    };
    Ok(Frame::new(
        (lat(y + 1) + lat(y)) * 0.5,
        (lon(x) + lon(x + 1)) * 0.5,
        0.,
    ))
}

impl Cell<'static> {
    pub fn from_segments(frame: Frame, segments: Vec<[f32; 4]>) -> Result<Self, &'static str> {
        let index = Index::build(&segments)?;
        Ok(Self {
            frame,
            fallback: false,
            segments: Cow::Owned(segments),
            index,
        })
    }
    pub(super) fn fallback(frame: Frame, segments: Vec<[f32; 4]>) -> Result<Self, &'static str> {
        let mut cell = Self::from_segments(frame, segments)?;
        cell.fallback = true;
        Ok(cell)
    }
    pub fn from_polygons(key: (i64, i64), rings: &[Ring<'_>]) -> Result<Self, &'static str> {
        let frame = cell_frame(key)?;
        Self::from_segments(frame, super::wall_polygons::polygon_walls(&frame, rings))
    }
}
impl Cell<'_> {
    pub fn is_fallback(&self) -> bool {
        self.fallback
    }
    pub(super) fn owned_bytes(&self) -> usize {
        let segments = match &self.segments {
            Cow::Owned(v) => v.capacity() * std::mem::size_of::<[f32; 4]>(),
            Cow::Borrowed(_) => 0,
        };
        segments + self.index.owned_bytes()
    }
    pub fn segments(&self) -> &[[f32; 4]] {
        &self.segments
    }
}

fn project(frame: &Frame, [lon, lat]: Point) -> Point {
    let (x, y, _) = g2e_one(lat, lon, 0., &frame.origin, &frame.rotation);
    [x, y]
}

fn transfer(p: Point, from: &Frame, to: &Frame) -> Point {
    let (lat, lon) = from.coordinates(p[0], p[1]);
    project(to, [lon, lat])
}

fn hit([x, y, bx, by]: [f64; 4], [px, py]: Point, [dx, dy]: Point, reach: f64) -> Option<f64> {
    let (ex, ey) = (bx - x, by - y);
    let den = dx * ey - dy * ex;
    if den.abs() <= 1e-12 {
        return None;
    }
    let (wx, wy) = (x - px, y - py);
    let t = (wx * ey - wy * ex) / den;
    let u = (wx * dy - wy * dx) / den;
    (t > 0. && t <= reach && (0.0..=1.0).contains(&u)).then_some(t)
}

#[derive(Default)]
struct Scratch {
    // Each original segment is converted at most once per road, even
    // when it spans several adjacent buckets or both passes need it.
    converted: HashMap<(usize, u32), [f64; 4]>,
    pivot: Option<(Point, geodesy::Point)>,
}

impl Scratch {
    fn ray(&mut self, cells: &[&Cell<'_>], p: Point, d: Point, reach: f64) -> f64 {
        let home = &cells[0].frame;
        let q = [p[0] + d[0] * reach, p[1] + d[1] * reach];
        let mut best = f64::INFINITY;
        let mut end = None;
        let earth = |[x, y]: Point| {
            let (lat, lon) = home.coordinates(x, y);
            geodesy::geodetic_ecef(lat, lon, 0.)
        };
        for (i, c) in cells.iter().enumerate() {
            if c.index.is_empty() {
                continue;
            }
            let (a, b, pad) = if i == 0 {
                (p, q, 0.)
            } else {
                // Opposing casts share their origin. All other frames
                // share each ray's ground-projected ECEF endpoints.
                let project = |(x, y, z)| {
                    let (e, n, _) = geodesy::to_enu(x, y, z, &c.frame.origin, &c.frame.rotation);
                    [e, n]
                };
                let source = if let Some((_, a)) = self.pivot.filter(|v| v.0 == p) {
                    a
                } else {
                    let a = earth(p);
                    self.pivot = Some((p, a));
                    a
                };
                (
                    project(source),
                    project(*end.get_or_insert_with(|| earth(q))),
                    1.,
                )
            };
            let start = |k: usize| ((a[k].min(b[k]) - pad) / 16.).floor() as i64;
            let end = |k: usize| ((a[k].max(b[k]) + pad) / 16.).floor() as i64;
            let (x0, x1, y0, y1) = (start(0), end(0), start(1), end(1));
            if x1.saturating_sub(x0) > 64 || y1.saturating_sub(y0) > 64 {
                continue;
            }
            for y in y0..=y1 {
                for x in x0..=x1 {
                    for &id in c.index.bucket(x, y) {
                        let wall = if i == 0 {
                            c.segments[id as usize].map(f64::from)
                        } else {
                            *self.converted.entry((i, id)).or_insert_with(|| {
                                let [x, y, u, v] = c.segments[id as usize].map(f64::from);
                                let a = transfer([x, y], &c.frame, home);
                                let b = transfer([u, v], &c.frame, home);
                                [a[0], a[1], b[0], b[1]]
                            })
                        };
                        if let Some(t) = hit(wall, p, d, reach) {
                            best = best.min(t);
                        }
                    }
                }
            }
        }
        if best.is_finite() {
            best
        } else {
            f64::NAN
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Measurement {
    pub row: Option<f64>,
    pub near: Option<f64>,
    pub w2w: Option<f64>,
    pub has: bool,
}

fn local(line: Ring<'_>, cells: &[&Cell<'_>]) -> (Vec<Point>, Scratch) {
    let xy = line.iter().map(|&p| project(&cells[0].frame, p)).collect();
    (xy, Scratch::default())
}

/// Bit 0 requests wall-to-wall width. Bit 1 requests centred clearance
/// and its corresponding two-sided limit.
pub fn measure(line: Ring<'_>, cells: &[&Cell<'_>], want: u8) -> Measurement {
    if want & 3 == 0 || cells.iter().all(|c| c.index.is_empty()) {
        return Measurement::default();
    }
    let (xy, mut scratch) = local(line, cells);
    let mut ray = |p, d, r| scratch.ray(cells, p, d, r);
    let mut m = Measurement {
        has: true,
        ..Default::default()
    };
    if want & 1 != 0 {
        m.row = wall_profile::measure_row(&xy, &mut ray);
    }
    if want & 2 != 0 {
        (m.near, m.w2w) = wall_profile::clearance_row(&xy, ray);
    }
    m
}

/// Very long roads are outside the scope of a village frontage check.
pub fn frontage(line: Ring<'_>, cells: &[&Cell<'_>], width: f64) -> Option<[[f64; 3]; 2]> {
    if line.is_empty() || cells.is_empty() {
        return None;
    }
    let mut lo = line[0];
    let mut hi = line[0];
    for p in line {
        for k in 0..2 {
            lo[k] = lo[k].min(p[k]);
            hi[k] = hi[k].max(p[k]);
        }
    }
    let scale = 111320. * libm::cos(line[line.len() / 2][1].to_radians());
    if libm::hypot((hi[0] - lo[0]) * scale, (hi[1] - lo[1]) * 111320.) > 1300. {
        return None;
    }
    if cells.iter().all(|c| c.index.is_empty()) {
        return Some([[0.; 3]; 2]);
    }
    let (xy, mut scratch) = local(line, cells);
    Some(wall_profile::verge_frontage(&xy, width, |p, d, r| {
        scratch.ray(cells, p, d, r)
    }))
}

/// Resolve all cells for one road in the original lookup order. Only
/// the current cast needs to hold its cells alive during cache eviction.
pub trait Catalog {
    fn with_cells<T>(
        &mut self,
        keys: &[(i64, i64)],
        use_cells: impl FnOnce(&[&Cell<'_>]) -> T,
    ) -> Result<T, &'static str>;
}

impl Catalog for &HashMap<(i64, i64), Cell<'_>> {
    fn with_cells<T>(
        &mut self,
        keys: &[(i64, i64)],
        use_cells: impl FnOnce(&[&Cell<'_>]) -> T,
    ) -> Result<T, &'static str> {
        let cells: Vec<_> = keys
            .iter()
            .map(|key| self.get(key).ok_or("missing building wall cell"))
            .collect::<Result<_, _>>()?;
        Ok(use_cells(&cells))
    }
}

/// Cache only decisions asked for within this layer. Road indices
/// cannot alias the geometry of another cell's copy of the same road.
pub struct Provider<'a, C = &'a HashMap<(i64, i64), Cell<'a>>> {
    lines: &'a [Ring<'a>],
    cells: C,
    complete: bool,
    memo: HashMap<usize, (u8, Measurement)>,
}
impl<'a, C: Catalog> Provider<'a, C> {
    pub fn new(lines: &'a [Ring<'a>], cells: C) -> Self {
        Self {
            lines,
            cells,
            complete: true,
            memo: HashMap::new(),
        }
    }
    /// A fallback or failed read means the result should not outlive
    /// this request. The next layer can retry the original map source.
    pub fn complete(&self) -> bool {
        self.complete
    }

    fn selected<T>(
        &mut self,
        i: usize,
        use_cells: impl FnOnce(Ring<'_>, &[&Cell<'_>]) -> T,
    ) -> Result<T, &'static str> {
        let line = self
            .lines
            .get(i)
            .ok_or("road outside wall layer")
            .inspect_err(|_| self.complete = false)?;
        let keys = wall_cells::near_cells(line)
            .ok_or("invalid road for wall lookup")
            .inspect_err(|_| self.complete = false)?;
        let result = self.cells.with_cells(&keys, |cells| {
            self.complete &= !cells.iter().any(|c| c.is_fallback());
            use_cells(line, cells)
        });
        self.complete &= result.is_ok();
        result
    }
    fn resolve(&mut self, i: usize, want: u8) -> Result<Measurement, &'static str> {
        let (done, mut m) = self.memo.get(&i).copied().unwrap_or_default();
        let missing = want & !done & 3;
        if missing != 0 {
            let got = self.selected(i, |line, cells| measure(line, cells, missing))?;
            m.has = got.has;
            if missing & 1 != 0 {
                m.row = got.row;
            }
            if missing & 2 != 0 {
                m.near = got.near;
                m.w2w = got.w2w;
            }
            self.memo.insert(i, (done | missing, m));
        }
        Ok(m)
    }
}

impl<C: Catalog> measured::Provider for Provider<'_, C> {
    fn batch(&mut self, asks: &[(usize, u8)]) -> Result<(), &'static str> {
        for &(i, want) in asks {
            self.resolve(i, want)?;
        }
        Ok(())
    }
    fn get(&mut self, i: usize) -> Result<Option<(f64, f64)>, &'static str> {
        Ok(self.resolve(i, 1)?.row.and_then(wall_profile::split))
    }
    fn has_cap(&self) -> bool {
        true
    }
    fn cap(&mut self, i: usize) -> Result<Option<(f64, Option<f64>)>, &'static str> {
        let c = self.resolve(i, 2)?;
        Ok(c.near.map(|v| (v, c.w2w)))
    }
    fn frontage(&mut self, i: usize, width: f64) -> Result<Option<[[f64; 3]; 2]>, &'static str> {
        self.selected(i, |line, cells| frontage(line, cells, width))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::terrain::roads::measured::Provider as _;

    #[test]
    fn first_positive_intersection_includes_wall_ends_and_reach() {
        let cast = |s| hit(s, [0., 0.], [0., 1.], 25.);
        assert_eq!(cast([0., 25., 2., 25.]), Some(25.));
        assert_eq!(cast([-1., 0., 1., 0.]), None);
        assert_eq!(cast([1., 1., 1., 10.]), None);
        assert_eq!(cast([-1., -3., 1., -3.]), None);
        assert_eq!(cast([-1., 26., 1., 26.]), None);
    }

    #[test]
    fn no_walls_differs_from_no_intersection() {
        let frame = Frame::new(0., 0., 0.);
        let empty = Cell::new(frame, &[]).unwrap();
        let far = Cell::new(frame, &[[0., 150., 100., 150.]]).unwrap();
        let line = [[0., 0.], [0.001, 0.]];
        assert_eq!(measure(&line, &[&empty], 3), Measurement::default());
        assert_eq!(
            measure(&line, &[&empty, &far], 3),
            Measurement {
                has: true,
                ..Default::default()
            }
        );
        assert_eq!(frontage(&line, &[&empty], 7.), Some([[0.; 3]; 2]));
        assert!(frontage(&[[0., 0.], [1., 0.]], &[&far], 7.).is_none());
    }

    #[test]
    fn missing_neighbour_does_not_cache_a_partial_width() {
        let line = &[[0., 0.], [0.001, 0.]][..];
        let lines = [line];
        let mut cells = HashMap::new();
        let mut p = Provider::new(&lines, &cells);
        assert!(p.get(0).is_err());
        assert!(p.memo.is_empty());
        let frame = Frame::new(0., 0., 0.);
        for key in wall_cells::near_cells(line).unwrap() {
            let walls = Cell::new(frame, &[[-50., 5., 160., 5.], [-50., -5., 160., -5.]]).unwrap();
            cells.insert(key, walls);
        }
        let mut p = Provider::new(&lines, &cells);
        assert!(p.get(1).is_err());
        p.batch(&[(0, 1)]).unwrap();
        assert_eq!(p.memo[&0].0, 1);
        let (width, walk) = p.get(0).unwrap().unwrap();
        assert!((width - 6.).abs() < 1e-6 && (walk - 2.).abs() < 1e-6);
        let (near, both) = p.cap(0).unwrap().unwrap();
        assert!((near - 10.).abs() < 1e-6 && (both.unwrap() - 10.).abs() < 1e-6);
        assert_eq!(p.memo[&0].0, 3);
        assert_eq!(p.get(0), Ok(Some((width, walk))));
    }

    #[test]
    fn building_outlines_resolve_local_carriageway_without_changing_ground() {
        use super::super::{
            attributes,
            layer::{Input, Options, Row},
            levels::Tags,
            specs,
        };
        let key = (4706, 6244);
        let frame = cell_frame(key).unwrap();
        let ll = |x, y| {
            let (lat, lon) = frame.coordinates(x, y);
            [lon, lat]
        };
        let a = [
            ll(-70., 8.),
            ll(70., 8.),
            ll(70., 20.),
            ll(-70., 20.),
            ll(-70., 8.),
        ];
        let b = [
            ll(-70., -8.),
            ll(70., -8.),
            ll(70., -20.),
            ll(-70., -20.),
            ll(-70., -8.),
        ];
        let cell = Cell::from_polygons(key, &[&a, &b]).unwrap();
        assert_eq!(cell.segments().len(), 8);
        let cells = HashMap::from([(key, cell)]);
        let road = [ll(-50., 0.), ll(50., 0.)];
        let input = Input {
            rows: &[Row {
                id: "A",
                points: &road,
                first_ring_len: 2,
                ..Default::default()
            }],
            attributes: attributes::Columns {
                class: Some(&["residential"]),
                ..Default::default()
            },
            tags: &[Tags::default()],
            ..Default::default()
        };
        let p = input
            .prepare(Options::default(), |_| Default::default())
            .unwrap();
        let g = p
            .ground(
                specs::Options::default(),
                Some(&mut |p| Ok(vec![true; p.len()])),
            )
            .unwrap();
        let before = g[0].unwrap().spec.width;
        let out = p.measured_walls(&g, &cells, true).unwrap();
        let after = out[0].as_ref().unwrap();
        // 16 m between walls less two 3.2 m walks and 0.3 m slack per side.
        assert!((after.spec.width - 9.0).abs() < 0.001);
        assert!((after.walk - 3.2).abs() < 0.001);
        assert_eq!(g[0].unwrap().spec.width, before);
        assert!(p.measured_walls(&g, &HashMap::new(), true).is_err());
        assert!(cell_frame((-1, 0)).is_err());
        assert!(cell_frame((0, 16384)).is_err());
    }
}

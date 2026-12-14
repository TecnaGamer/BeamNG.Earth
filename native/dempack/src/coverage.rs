//! Exact coverage comes from GeoPackage Polygon/MultiPolygon features; the published
//! coverage-index PMTiles are a coarse candidate and source-ID inventory.
use crate::grid::{self, Rect, TILE, WORLD, Z};
use crate::Result;
use std::collections::{BTreeMap, BTreeSet};
use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;

pub const SUBPIXEL: i64 = 1 << 16;
const BIN: i64 = (TILE * 8) as i64;
type Point = [i64; 2];
type Ring = Vec<Point>;
type Shape = Vec<Ring>;

struct Bytes<'a>(&'a [u8]);

impl<'a> Bytes<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let (head, tail) = self
            .0
            .split_at_checked(n)
            .ok_or("truncated coverage geometry")?;
        self.0 = tail;
        Ok(head)
    }

    fn u32(&mut self, little: bool) -> Result<u32> {
        let b = self.take(4)?.try_into().unwrap();
        Ok(if little {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        })
    }

    fn f64(&mut self, little: bool) -> Result<f64> {
        let b = self.take(8)?.try_into().unwrap();
        Ok(if little {
            f64::from_le_bytes(b)
        } else {
            f64::from_be_bytes(b)
        })
    }
}

#[derive(Clone, Copy)]
pub enum Crs {
    Wgs84,
    Mercator,
}

fn project(easting: f64, northing: f64, crs: Crs) -> Result<Point> {
    let world = WORLD as f64;
    let limit = std::f64::consts::PI * grid::RADIUS;
    let (x, y) = match crs {
        Crs::Wgs84 if (-180.0..=180.0).contains(&easting) && (-90.0..=90.0).contains(&northing) => {
            (grid::x(easting), grid::y(northing))
        }
        Crs::Mercator
            if easting.is_finite()
                && northing.is_finite()
                && easting.abs() <= limit + 1.0
                && northing.abs() <= 2.0 * limit =>
        {
            (
                (easting / limit + 1.0) * (world / 2.0),
                (1.0 - northing / limit) * (world / 2.0),
            )
        }
        _ => return Err("invalid coordinate in coverage geometry".into()),
    };
    Ok([
        libm::rint(x.clamp(0.0, world) * SUBPIXEL as f64) as i64,
        libm::rint(y.clamp(0.0, world) * SUBPIXEL as f64) as i64,
    ])
}

const PERIOD: i64 = WORLD * SUBPIXEL;

fn nearest_copy(x: i64, anchor: i64) -> i64 {
    let d = x - anchor;
    x - PERIOD * (d + PERIOD / 2).div_euclid(PERIOD)
}

fn parse_wkb(data: &mut Bytes<'_>, crs: Crs, depth: u8, out: &mut Vec<Shape>) -> Result<()> {
    let little = match data.take(1)?[0] {
        0 => false,
        1 => true,
        _ => return Err("invalid WKB byte order".into()),
    };
    let tag = data.u32(little)?;
    let stride = match tag / 1000 {
        0 => 2,
        1 | 2 => 3,
        3 => 4,
        _ => return Err("unsupported WKB dimensions".into()),
    };
    let count = data.u32(little)? as usize;
    match tag % 1000 {
        3 => {
            if count > data.0.len() / (4 + 4 * stride * 8) {
                return Err("invalid WKB ring count".into());
            }
            let mut rings: Shape = Vec::with_capacity(count);
            for _ in 0..count {
                let n = data.u32(little)? as usize;
                if n < 4 || n > data.0.len() / (stride * 8) {
                    return Err("invalid WKB vertex count".into());
                }
                let mut ring: Ring = Vec::with_capacity(n);
                let mut first = None;
                let mut west = i64::MAX;
                let mut east = i64::MIN;
                for _ in 0..n {
                    let mut p = project(data.f64(little)?, data.f64(little)?, crs)?;
                    data.take((stride - 2) * 8)?;
                    let raw = p;
                    let anchor = ring
                        .last()
                        .map(|v| v[0])
                        .or_else(|| rings.first().map(|v| v[0][0]));
                    if let Some(x) = anchor {
                        // Endpoints explicitly on both datelines can describe a full-width
                        // polar ring. Preserve full-width horizontal edges within that ring.
                        if ring
                            .last()
                            .is_some_and(|v| (raw[0] - v[0]).abs() == PERIOD && raw[1] == v[1])
                        {
                            p[0] = raw[0];
                        } else {
                            p[0] = nearest_copy(p[0], x);
                        }
                    }
                    first.get_or_insert(raw);
                    if ring.len() + 1 == n && (Some(raw) != first || ring.first() != Some(&p)) {
                        return Err("non-closed or globe-winding WKB ring".into());
                    }
                    west = west.min(p[0]);
                    east = east.max(p[0]);
                    if east - west > PERIOD {
                        return Err("WKB ring wraps the globe more than once".into());
                    }
                    ring.push(p);
                }
                rings.push(ring);
            }
            if !rings.is_empty() {
                out.push(rings);
            }
        }
        6 if depth == 0 => {
            if count > data.0.len() / 9 {
                return Err("invalid WKB polygon count".into());
            }
            for _ in 0..count {
                parse_wkb(data, crs, depth + 1, out)?;
            }
        }
        _ => {
            return Err(
                format!("expected coverage Polygon or MultiPolygon WKB, found type {tag}").into(),
            )
        }
    }
    Ok(())
}

#[derive(Clone, Copy)]
struct Edge {
    x: i64,
    y: i64,
    dx: i64,
    dy: i64,
}

struct Polygon {
    source: u16,
    west: i64,
    east: i64,
    top: i64,
    bottom: i64,
    bands: BTreeMap<i64, Vec<Edge>>,
}

fn ceil_div(n: i128, d: i128) -> i128 {
    -(-n).div_euclid(d)
}
fn row_boundary(y: i64) -> i64 {
    ceil_div(i128::from(y - SUBPIXEL / 2), i128::from(SUBPIXEL)) as i64
}

impl Polygon {
    fn new(source: u16, shape: &Shape) -> Self {
        let bounds = |axis| {
            shape[0]
                .iter()
                .map(|p| p[axis])
                .fold((i64::MAX, i64::MIN), |(a, b), v| (a.min(v), b.max(v)))
        };
        let ((west, east), (top, bottom)) = (bounds(0), bounds(1));
        let mut bands: BTreeMap<_, Vec<_>> = BTreeMap::new();
        for ring in shape {
            for pair in ring.windows(2) {
                let (a, b) = if pair[0][1] <= pair[1][1] {
                    (pair[0], pair[1])
                } else {
                    (pair[1], pair[0])
                };
                let lo = row_boundary(a[1]);
                let hi = row_boundary(b[1]);
                if lo >= hi {
                    continue;
                }
                let edge = Edge {
                    x: a[0],
                    y: a[1],
                    dx: b[0] - a[0],
                    dy: b[1] - a[1],
                };
                for i in lo / TILE as i64..=(hi - 1) / TILE as i64 {
                    bands.entry(i).or_default().push(edge);
                }
            }
        }
        for edges in bands.values_mut() {
            edges.sort_unstable_by_key(|e| (e.y, e.x, e.dy, e.dx));
        }
        Self {
            source,
            west: row_boundary(west),
            east: row_boundary(east),
            top: row_boundary(top),
            bottom: row_boundary(bottom),
            bands,
        }
    }

    fn raster(
        &self,
        dst: &mut [u16],
        patch: Rect,
        col: usize,
        left: i64,
        width: usize,
        shift: i64,
    ) -> Result<()> {
        let right = left + width as i64;
        let bottom = patch.y + patch.h as i64;
        if self.west + shift >= right
            || self.east + shift <= left
            || self.top >= bottom
            || self.bottom <= patch.y
        {
            return Ok(());
        }
        let mut crossing = Vec::new();
        let mut active: Vec<&Edge> = Vec::new();
        let mut band = -1;
        let mut edges: &[Edge] = &[];
        let mut next = 0;
        for row in self.top.max(patch.y)..self.bottom.min(bottom) {
            let current = row / TILE as i64;
            if current != band {
                band = current;
                edges = self.bands.get(&band).map_or(&[], Vec::as_slice);
                active.clear();
                next = 0;
            }
            let centre = row * SUBPIXEL + SUBPIXEL / 2;
            active.retain(|e| centre - e.y < e.dy);
            while next < edges.len() && edges[next].y <= centre {
                let e = &edges[next];
                if centre - e.y < e.dy {
                    active.push(e);
                }
                next += 1;
            }
            crossing.clear();
            for e in &active {
                let d = centre - e.y;
                let den = i128::from(e.dy);
                let num =
                    i128::from(e.x + shift * SUBPIXEL) * den + i128::from(d) * i128::from(e.dx);
                crossing.push((num, den));
            }
            crossing.sort_unstable_by(|&(a, b), &(c, d)| (a * d).cmp(&(c * b)));
            if crossing.len() & 1 != 0 {
                return Err("coverage scanline has an odd number of edges".into());
            }
            let first = (row - patch.y) as usize * patch.w + col;
            for pair in crossing.chunks_exact(2) {
                let boundary = |(num, den)| {
                    ceil_div(
                        num - den * i128::from(SUBPIXEL / 2),
                        den * i128::from(SUBPIXEL),
                    ) as i64
                };
                let l = boundary(pair[0]).max(left);
                let r = boundary(pair[1]).min(right);
                if l >= r {
                    continue;
                }
                for p in &mut dst[first + (l - left) as usize..first + (r - left) as usize] {
                    if *p == 0 || *p > self.source {
                        *p = self.source;
                    }
                }
            }
        }
        Ok(())
    }
}

#[derive(Default)]
pub struct Coverage {
    polys: Vec<Polygon>,
    bins: BTreeMap<(i64, i64), Vec<(usize, i64)>>,
}

impl Coverage {
    fn add(&mut self, source: u16, shape: &Shape) -> Result<()> {
        let p = Polygon::new(source, shape);
        if p.east - p.west > WORLD + 1 {
            return Err("coverage wraps the globe more than once".into());
        }
        let index = self.polys.len();
        for wrap in (-p.east).div_euclid(WORLD)..=(WORLD - p.west).div_euclid(WORLD) {
            let shift = wrap * WORLD;
            let l = (p.west + shift).max(0);
            let r = (p.east + shift).min(WORLD);
            if l >= r || p.top >= p.bottom {
                continue;
            }
            for y in p.top / BIN..=(p.bottom - 1) / BIN {
                for x in l / BIN..=(r - 1) / BIN {
                    self.bins.entry((x, y)).or_default().push((index, shift));
                }
            }
        }
        self.polys.push(p);
        Ok(())
    }

    pub fn load(&mut self, path: &Path, source: u16, tarball_md5: &str) -> Result<String> {
        let mut file = BufReader::new(File::open(path)?);
        let mut h = [0; 40];
        file.read_exact(&mut h)?;
        if &h[..4] != b"DPC2" {
            return Err("expected DPC2 GeoPackage export".into());
        }
        let hex = |bytes: &[u8]| bytes.iter().map(|v| format!("{v:02x}")).collect::<String>();
        if hex(&h[24..]) != tarball_md5 {
            return Err(format!("source tarball MD5 mismatch in {}", path.display()).into());
        }
        let crs = match u32::from_le_bytes(h[4..8].try_into().unwrap()) {
            4326 => Crs::Wgs84,
            3857 => Crs::Mercator,
            v => return Err(format!("unsupported coverage EPSG:{v}").into()),
        };
        let start = self.polys.len();
        loop {
            let mut n = [0; 4];
            file.read_exact(&mut n)?;
            let n = u32::from_le_bytes(n) as usize;
            if n == 0 {
                if file.read(&mut [0])? != 0 {
                    return Err("unexpected data after coverage export".into());
                }
                break;
            }
            if n > 128 << 20 {
                return Err("coverage WKB exceeds size limit".into());
            }
            let mut raw = vec![0; n];
            file.read_exact(&mut raw)?;
            let mut bytes = Bytes(&raw);
            let mut shapes = Vec::new();
            parse_wkb(&mut bytes, crs, 0, &mut shapes)?;
            if !bytes.0.is_empty() {
                return Err("trailing bytes in WKB geometry".into());
            }
            for polygon in &shapes {
                self.add(source, polygon)?;
            }
        }
        if self.polys.len() == start {
            return Err("empty coverage export".into());
        }
        Ok(hex(&h[8..24]))
    }

    pub fn raster(&self, rect: Rect) -> Result<Option<Vec<u16>>> {
        let mut dst = None;
        for (col, x, width) in rect.spans() {
            let candidates: BTreeSet<_> = (rect.y / BIN..=(rect.y + rect.h as i64 - 1) / BIN)
                .flat_map(|y| (x / BIN..=(x + width as i64 - 1) / BIN).map(move |x| (x, y)))
                .flat_map(|k| self.bins.get(&k).into_iter().flatten().copied())
                .collect();
            if candidates.is_empty() {
                continue;
            }
            let dst = dst.get_or_insert_with(|| vec![0; rect.w * rect.h]);
            for (index, shift) in candidates {
                self.polys[index].raster(dst, rect, col, x, width, shift)?;
            }
        }
        Ok(dst)
    }
}

#[derive(Clone, Copy, PartialEq, Eq, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Dtm,
    Dsm,
    Mixed,
}

pub struct Inventory {
    pub dtms: BTreeSet<String>,
    flags: Vec<u8>,
}

impl Inventory {
    const DTM: u8 = 1;
    const GLO: u8 = 2;
    const OTHER: u8 = 4;

    pub fn load(
        archive: &mut crate::archive::Archive,
        registry: &BTreeMap<String, Kind>,
    ) -> Result<Self> {
        use crate::archive::{zoom_start, Archive};
        let start = zoom_start(Z);
        let end = zoom_start(Z + 1);
        let mut result = Self {
            dtms: BTreeSet::new(),
            flags: vec![0; (end - start) as usize],
        };
        let mut seen = BTreeMap::new();
        archive.scan(start, end, |archive, entry| {
            let key = Archive::payload_key(entry);
            let flags = if let Some(&flags) = seen.get(&key) {
                flags
            } else {
                let payload = archive.payload(entry)?;
                let list: BTreeMap<String, serde_json::Value> = serde_json::from_slice(&payload)?;
                let mut flags = 0;
                for id in list.keys() {
                    let kind = registry
                        .get(id)
                        .ok_or_else(|| format!("unknown coverage source {id}"))?;
                    if *kind == Kind::Dtm {
                        result.dtms.insert(id.clone());
                        flags |= Self::DTM;
                    } else if id == "glo30" {
                        flags |= Self::GLO;
                    } else {
                        flags |= Self::OTHER;
                    }
                }
                seen.insert(key, flags);
                flags
            };
            let low = (entry.id - start) as usize;
            result.flags[low..low + entry.run as usize].fill(flags);
            Ok(())
        })?;
        Ok(result)
    }

    pub fn candidate(&self, id: u64) -> bool {
        self.flags(id) & Self::DTM != 0
    }

    pub fn glo(&self, id: u64) -> bool {
        self.flags(id) & (Self::GLO | Self::OTHER) == Self::GLO
    }

    pub fn other(&self, id: u64) -> bool {
        self.flags(id) & Self::OTHER != 0
    }

    fn flags(&self, id: u64) -> u8 {
        self.flags[(id - crate::archive::zoom_start(Z)) as usize]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_overwide_wkb_hole_before_it_can_wind_back() {
        let outer: &[[f64; 2]] = &[[-5.0, 5.0], [5.0, 5.0], [5.0, -5.0], [-5.0, 5.0]];
        let hole: &[[f64; 2]] = &[
            [0.0, 0.0],
            [120.0, 1.0],
            [-120.0, 2.0],
            [0.0, 3.0],
            [120.0, 4.0],
            [0.0, 2.0],
            [-120.0, 1.0],
            [120.0, 0.0],
            [0.0, 0.0],
        ];
        let mut wkb = vec![1, 3, 0, 0, 0, 2, 0, 0, 0];
        for ring in [outer, hole] {
            wkb.extend((ring.len() as u32).to_le_bytes());
            for &point in ring {
                wkb.extend(point.into_iter().flat_map(f64::to_le_bytes));
            }
        }
        let result = parse_wkb(&mut Bytes(&wkb), Crs::Wgs84, 0, &mut Vec::new());
        assert!(result
            .unwrap_err()
            .to_string()
            .contains("ring wraps the globe"));
    }
    fn ring(points: &[[f64; 2]]) -> Ring {
        points
            .iter()
            .map(|p| p.map(|v| (v * SUBPIXEL as f64) as i64))
            .collect()
    }

    #[test]
    fn centres_holes_and_multipolygon_union() {
        let mut coverage = Coverage::default();
        coverage
            .add(
                1,
                &vec![
                    ring(&[[0.5, 0.5], [4.5, 0.5], [4.5, 3.5], [0.5, 3.5], [0.5, 0.5]]),
                    ring(&[[1.0, 1.0], [3.0, 1.0], [3.0, 3.0], [1.0, 3.0], [1.0, 1.0]]),
                ],
            )
            .unwrap();
        coverage
            .add(
                2,
                &vec![ring(&[
                    [5.0, 0.0],
                    [6.0, 0.0],
                    [6.0, 1.0],
                    [5.0, 1.0],
                    [5.0, 0.0],
                ])],
            )
            .unwrap();
        let got = coverage
            .raster(Rect {
                x: 0,
                y: 0,
                w: 6,
                h: 4,
            })
            .unwrap()
            .unwrap();
        assert_eq!(
            got,
            [1, 1, 1, 1, 0, 2, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0,]
        );
    }

    #[test]
    fn coverage_wraps_at_antimeridian() {
        let w = WORLD as f64;
        let mut c = Coverage::default();
        c.add(
            1,
            &vec![ring(&[
                [w - 1.0, 0.0],
                [w + 1.0, 0.0],
                [w + 1.0, 2.0],
                [w - 1.0, 2.0],
                [w - 1.0, 0.0],
            ])],
        )
        .unwrap();
        assert_eq!(
            c.raster(Rect {
                x: -2,
                y: 0,
                w: 4,
                h: 2
            })
            .unwrap()
            .unwrap(),
            [0, 1, 1, 0, 0, 1, 1, 0]
        );
    }
}

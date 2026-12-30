//! The country band file stores polygon ring edges cut into thin
//! latitude bands (BANDS_PER_DEG per degree), each band one zstd frame of runs of consecutive edges of one ring. A
//! point's horizontal ray only ever crosses edges whose latitude range holds the point, so a band alone answers
//! "inside which rings" (crossing parity): a process decodes only the bands its points fall in (a drive touches a
//! handful), and keeps at most CACHE_BANDS of them. No other ring data is needed: a ring with no edge in the band
//! cannot hold the point.
//!
//! Layout (little-endian):
//!   b"BNECB\x01\0\0", u32 bands_per_deg, u32 ncodes, u32 nrings, u32 nparts
//!   ncodes x [u8; 8]  (ASCII, NUL-padded: "FR", "CA-QC")
//!   nrings x (u32 part, u8 hole, u8 pad[3], f32 centre_lon)
//!   nparts x u16 code
//!   180 * bands_per_deg x (u64 offset, u32 clen, u32 nruns)   (band k: latitudes [-90 + k/B, -90 + (k+1)/B))
//!   frames: zstd of nruns x (u32 ring, u32 npts, npts x (i32 dlon, i32 dlat) microdegrees, deltas from the
//!           previous point of the run, the first from 0)
//! Longitudes are unwrapped per ring (may pass +-180); a query is moved to within 180 of the ring's centre_lon.
//!
//! The answer: the code of the one part (outer ring minus its holes) holding the point, else 0 ("unknown": outside
//! all, or inside parts of two different codes where the sources overlap).

use std::{
    collections::VecDeque,
    fs::File,
    io::{self, Read, Seek, SeekFrom},
    sync::{Arc, Mutex},
};

const MAGIC: &[u8; 8] = b"BNECB\x01\0\0";
const CACHE_BANDS: usize = 96;

struct Run {
    ring: u32,
    start: u32,
    end: u32,
    west: i32,
    east: i32,
    south: i32,
    north: i32,
}

impl Run {
    fn new(ring: u32, start: u32, end: u32, pts: &[(i32, i32)]) -> Self {
        let (mut west, mut east, mut south, mut north) = (i32::MAX, i32::MIN, i32::MAX, i32::MIN);
        for &(x, y) in pts {
            (west, east) = (west.min(x), east.max(x));
            (south, north) = (south.min(y), north.max(y));
        }
        Self {
            ring,
            start,
            end,
            west,
            east,
            south,
            north,
        }
    }

    /// Whether an odd number of its edges cross the ray from (x, y) (microdegrees) eastward.
    /// `pts`: the points of this run, two or more.
    fn odd(&self, pts: &[(i32, i32)], x: f64, y: f64) -> bool {
        // A run wholly west, north or south of the ray contributes nothing. Wholly east, internal
        // vertices toggle twice so only the endpoints matter. Use a microdegree margin to
        // preserve the original arithmetic at rounded edges.
        if y < f64::from(self.south) || y >= f64::from(self.north) || x > f64::from(self.east) + 1.
        {
            return false;
        }
        if x < f64::from(self.west) - 1. {
            return (f64::from(pts[0].1) > y) != (f64::from(pts[pts.len() - 1].1) > y);
        }
        walked(pts, x, y)
    }
}

fn walked(pts: &[(i32, i32)], x: f64, y: f64) -> bool {
    let mut odd = false;
    for w in pts.windows(2) {
        let (y0, y1) = (f64::from(w[0].1), f64::from(w[1].1));
        if (y0 > y) != (y1 > y) {
            let (x0, x1) = (f64::from(w[0].0), f64::from(w[1].0));
            odd ^= x0 + (y - y0) * (x1 - x0) / (y1 - y0) > x;
        }
    }
    odd
}

#[derive(Default)]
struct Band {
    runs: Vec<Run>,
    points: Vec<(i32, i32)>,
}

impl Band {
    fn bytes(&self) -> usize {
        self.runs.capacity() * size_of::<Run>() + self.points.capacity() * size_of::<(i32, i32)>()
    }
}

// Restrict retained decoded storage as well as the number of latitudes.
// A single oversized band can answer the request without evicting hot bands.
const CACHE_BYTES: usize = 32 * 1024 * 1024;
#[derive(Default)]
struct Cache {
    entries: VecDeque<(u32, Arc<Band>)>,
    bytes: usize,
}
impl Cache {
    fn get(&mut self, key: u32) -> Option<Arc<Band>> {
        let i = self.entries.iter().position(|e| e.0 == key)?;
        if i != 0 {
            let entry = self.entries.remove(i)?;
            self.entries.push_front(entry);
        }
        Some(self.entries[0].1.clone())
    }
    fn install(&mut self, key: u32, band: Arc<Band>) -> Arc<Band> {
        // Another reader may have loaded this key while we were decoding.
        if let Some(hit) = self.get(key) {
            return hit;
        }
        let bytes = band.bytes();
        if bytes <= CACHE_BYTES {
            while self.entries.len() >= CACHE_BANDS || self.bytes + bytes > CACHE_BYTES {
                let (_, old) = self.entries.pop_back().unwrap();
                self.bytes -= old.bytes();
            }
            self.entries.push_front((key, band.clone()));
            self.bytes += bytes;
        }
        band
    }
}

pub struct Map {
    path: String,
    bpd: u32,
    pub(crate) codes: Vec<String>,
    ring_part: Vec<u32>,
    ring_hole: Vec<bool>,
    ring_centre: Vec<f64>,
    part_code: Vec<u16>,
    bands: Vec<(u64, u32, u32)>,
    cache: Mutex<Cache>,
}

fn rd_u32(b: &[u8], o: &mut usize) -> u32 {
    let v = u32::from_le_bytes(b[*o..*o + 4].try_into().unwrap());
    *o += 4;
    v
}

impl Map {
    pub fn open(path: &str) -> Result<Map, String> {
        let mut f = File::open(path).map_err(|e| format!("{path}: {e}"))?;
        let mut head = [0u8; 24];
        f.read_exact(&mut head).map_err(|e| e.to_string())?;
        if &head[..8] != MAGIC {
            return Err(format!("{path}: not a country band file"));
        }
        let mut o = 8;
        let bpd = rd_u32(&head, &mut o);
        let ncodes = rd_u32(&head, &mut o) as usize;
        let nrings = rd_u32(&head, &mut o) as usize;
        let nparts = rd_u32(&head, &mut o) as usize;
        if bpd == 0 || bpd > 1000 {
            return Err("bad band count".into());
        }
        let nbands = 180 * bpd as usize;
        let size = ncodes as u64 * 8 + nrings as u64 * 12 + nparts as u64 * 2 + nbands as u64 * 16;
        if ncodes > u16::MAX as usize || size + 24 > f.metadata().map_err(|e| e.to_string())?.len()
        {
            return Err("invalid country band header".into());
        }
        let mut rest = vec![0; usize::try_from(size).map_err(|_| "oversized header")?];
        f.read_exact(&mut rest).map_err(|e| e.to_string())?;
        let mut o = 0;
        let codes = (0..ncodes)
            .map(|i| {
                let s = &rest[i * 8..i * 8 + 8];
                String::from_utf8_lossy(&s[..s.iter().position(|&c| c == 0).unwrap_or(8)])
                    .into_owned()
            })
            .collect();
        o += ncodes * 8;
        let (mut ring_part, mut ring_hole, mut ring_centre) = (
            Vec::with_capacity(nrings),
            Vec::with_capacity(nrings),
            Vec::with_capacity(nrings),
        );
        for _ in 0..nrings {
            ring_part.push(rd_u32(&rest, &mut o));
            ring_hole.push(rest[o] != 0);
            o += 4;
            ring_centre.push(f32::from_le_bytes(rest[o..o + 4].try_into().unwrap()) as f64);
            o += 4;
        }
        let part_code: Vec<u16> = (0..nparts)
            .map(|i| u16::from_le_bytes(rest[o + i * 2..o + i * 2 + 2].try_into().unwrap()))
            .collect();
        o += nparts * 2;
        let mut bands = Vec::with_capacity(nbands);
        for _ in 0..nbands {
            let off = u64::from_le_bytes(rest[o..o + 8].try_into().unwrap());
            o += 8;
            let clen = rd_u32(&rest, &mut o);
            let nruns = rd_u32(&rest, &mut o);
            bands.push((off, clen, nruns));
        }
        if ring_part.iter().any(|&p| p as usize >= nparts)
            || part_code.iter().any(|&c| c as usize >= ncodes)
        {
            return Err("invalid country ring or part".into());
        }
        Ok(Map {
            path: path.to_owned(),
            bpd,
            codes,
            ring_part,
            ring_hole,
            ring_centre,
            part_code,
            bands,
            cache: Mutex::default(),
        })
    }

    fn decode(&self, k: u32) -> io::Result<Band> {
        let (offset, len, runs) = self.bands[k as usize];
        let mut b = Band::default();
        if runs == 0 {
            return Ok(b);
        }
        let mut file = File::open(&self.path)?;
        file.seek(SeekFrom::Start(offset))?;
        // Stream only this frame. No full compressed or unpacked copies.
        let decoder = zstd::stream::read::Decoder::new(file.take(len as u64))?;
        let mut stream = io::BufReader::new(decoder);
        let mut buf = [0; 8];
        for _ in 0..runs {
            stream.read_exact(&mut buf)?;
            let mut pos = 0;
            let ring = rd_u32(&buf, &mut pos);
            let n = rd_u32(&buf, &mut pos);
            if ring as usize >= self.ring_part.len() {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "bad country ring",
                ));
            }
            let start = b.points.len();
            let (mut x, mut y) = (0i32, 0i32);
            for _ in 0..n {
                stream.read_exact(&mut buf)?;
                x = x.wrapping_add(i32::from_le_bytes(buf[..4].try_into().unwrap()));
                y = y.wrapping_add(i32::from_le_bytes(buf[4..].try_into().unwrap()));
                b.points.push((x, y));
            }
            let pts = &b.points[start..];
            if pts.len() >= 2 {
                let end = u32::try_from(b.points.len()).map_err(|_| {
                    io::Error::new(io::ErrorKind::InvalidData, "oversized country band")
                })?;
                b.runs.push(Run::new(ring, start as u32, end, pts));
            }
        }
        // Finish the decoder to check the end of the frame, including checksum.
        io::copy(&mut stream, &mut io::sink())?;
        b.runs
            .sort_unstable_by_key(|r| (self.ring_part[r.ring as usize], r.ring));
        Ok(b)
    }

    fn band(&self, k: u32) -> Result<Arc<Band>, String> {
        if let Some(hit) = self.cache.lock().unwrap().get(k) {
            return Ok(hit);
        }
        let band = Arc::new(self.decode(k).map_err(|e| e.to_string())?);
        Ok(self.cache.lock().unwrap().install(k, band))
    }

    /// 1-based territory index. Zero means unknown or overlapping countries.
    pub fn at(&self, lat: f64, lon: f64) -> Result<u16, String> {
        if !(-90.0..90.0).contains(&lat) || !lon.is_finite() {
            return Ok(0);
        }
        // Floating addition can round a value immediately below 90 up to 180.
        let k = (((lat + 90.) * f64::from(self.bpd)) as usize).min(self.bands.len() - 1);
        let band = self.band(k as u32)?;
        let y = lat * 1e6;
        let mut found = 0;
        // Group once when loading. Each query only needs parity for the
        // current ring and outer/hole flags for the current polygon.
        let part = |r: &Run| self.ring_part[r.ring as usize];
        for polygon in band.runs.chunk_by(|a, b| part(a) == part(b)) {
            let (mut outer, mut hole) = (false, false);
            for ring in polygon.chunk_by(|a, b| a.ring == b.ring) {
                let i = ring[0].ring as usize;
                let x = (lon + 360. * ((self.ring_centre[i] - lon) / 360.).round()) * 1e6;
                let mut odd = false;
                for r in ring {
                    odd ^= r.odd(&band.points[r.start as usize..r.end as usize], x, y);
                }
                if odd {
                    if self.ring_hole[i] {
                        hole = true;
                        break;
                    }
                    outer = true;
                }
            }
            if outer && !hole {
                let code = self.part_code[part(&polygon[0]) as usize] + 1;
                if found != 0 && found != code {
                    return Ok(0);
                }
                found = code;
            }
        }
        Ok(found)
    }

    /// Longitude, latitude order at the road layer boundary.
    pub fn country(&self, [lon, lat]: [f64; 2]) -> Result<Option<&str>, String> {
        Ok(self
            .at(lat, lon)?
            .checked_sub(1)
            .map(|i| self.codes[i as usize].as_str()))
    }
}
#[cfg(test)]
mod tests {
    use super::*;

    type TestRing = (u32, bool, Vec<(f64, f64)>);
    fn write(path: &str, rings: &[TestRing], part_codes: &[u16], codes: &[&str], bpd: u32) {
        type Runs = Vec<(u32, Vec<(i32, i32)>)>;
        let nb = 180 * bpd as usize;
        let mut bands: Vec<Runs> = vec![Vec::new(); nb];
        for (ri, (_, _, pts)) in rings.iter().enumerate() {
            let p: Vec<(i32, i32)> = pts
                .iter()
                .map(|&(x, y)| ((x * 1e6).round() as i32, (y * 1e6).round() as i32))
                .collect();
            for e in 0..p.len() - 1 {
                let (lo, hi) = (
                    p[e].1.min(p[e + 1].1) as f64 / 1e6,
                    p[e].1.max(p[e + 1].1) as f64 / 1e6,
                );
                let band = |y: f64| ((y + 90.) * f64::from(bpd)).floor() as usize;
                for row in &mut bands[band(lo)..=band(hi)] {
                    row.push((ri as u32, vec![p[e], p[e + 1]]));
                }
            }
        }
        let mut head = MAGIC.to_vec();
        for v in [
            bpd,
            codes.len() as u32,
            rings.len() as u32,
            part_codes.len() as u32,
        ] {
            head.extend(v.to_le_bytes());
        }
        for c in codes {
            let mut b = [0u8; 8];
            b[..c.len()].copy_from_slice(c.as_bytes());
            head.extend(b);
        }
        for (part, hole, pts) in rings {
            head.extend(part.to_le_bytes());
            head.extend([*hole as u8, 0, 0, 0]);
            let c = pts.iter().map(|p| p.0).sum::<f64>() / pts.len() as f64;
            head.extend((c as f32).to_le_bytes());
        }
        for c in part_codes {
            head.extend(c.to_le_bytes());
        }
        let table_at = head.len();
        head.extend(vec![0u8; nb * 16]);
        for (k, b) in bands.iter().enumerate() {
            let mut raw = Vec::new();
            for (ring, pts) in b {
                raw.extend(ring.to_le_bytes());
                raw.extend((pts.len() as u32).to_le_bytes());
                let (mut px, mut py) = (0i32, 0i32);
                for &(x, y) in pts {
                    raw.extend((x - px).to_le_bytes());
                    raw.extend((y - py).to_le_bytes());
                    px = x;
                    py = y;
                }
            }
            let z = zstd::stream::encode_all(&raw[..], 3).unwrap();
            let off = head.len() as u64;
            head[table_at + k * 16..table_at + k * 16 + 8].copy_from_slice(&off.to_le_bytes());
            head[table_at + k * 16 + 8..table_at + k * 16 + 12]
                .copy_from_slice(&(z.len() as u32).to_le_bytes());
            head[table_at + k * 16 + 12..table_at + k * 16 + 16]
                .copy_from_slice(&(b.len() as u32).to_le_bytes());
            head.extend(z);
        }
        std::fs::write(path, head).unwrap();
    }

    fn sq(x0: f64, y0: f64, x1: f64, y1: f64) -> Vec<(f64, f64)> {
        vec![(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    }

    #[test]
    fn a_run_to_one_side_is_counted_without_a_walk() {
        let mut s = 5u64;
        let mut rnd = |n: u64| {
            s = s
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            ((s >> 33) % n) as i32
        };
        let mut odd = 0;
        for _ in 0..20000 {
            // (a run of one point is not kept)
            let n = 2 + rnd(8);
            let at = rnd(60);
            let pts: Vec<_> = (0..n).map(|_| (at + rnd(20), rnd(12))).collect();
            let run = Run::new(0, 0, n as u32, &pts);
            let (x, y) = (f64::from(rnd(160)) / 2., f64::from(rnd(26)) / 2.);
            assert_eq!(run.odd(&pts, x, y), walked(&pts, x, y));
            odd += u32::from(run.odd(&pts, x, y));
        }
        assert!(odd > 1000, "{odd}");
    }

    #[test]
    fn parts_holes_overlaps_and_the_date_line() {
        let path = std::env::temp_dir().join(format!("cm_test_{}.bin", std::process::id()));
        let path = path.to_str().unwrap();
        // part 0 "AA": a square with a hole; part 1 "BB": the hole's island (an enclave); part 2 "CC" overlapping AA's
        // east edge; part 3 "DD" across the date line (lon 179 .. 181 = -179)
        let rings = vec![
            (0, false, sq(0.0, 0.0, 2.0, 2.0)),
            (0, true, sq(0.5, 0.5, 1.0, 1.0)),
            (1, false, sq(0.6, 0.6, 0.9, 0.9)),
            (2, false, sq(1.8, 0.0, 3.0, 2.0)),
            (3, false, sq(179.0, 10.0, 181.0, 11.0)),
        ];
        write(path, &rings, &[0, 1, 2, 3], &["AA", "BB", "CC", "DD"], 16);
        let m = Map::open(path).unwrap();
        let code = |lat: f64, lon: f64| {
            let c = m.at(lat, lon).unwrap();
            if c == 0 {
                "-".to_string()
            } else {
                m.codes[c as usize - 1].clone()
            }
        };
        assert_eq!(code(0.3, 0.3), "AA");
        assert_eq!(code(0.55, 0.55), "-"); // in the hole, outside the island
        assert_eq!(code(0.7, 0.7), "BB"); // the enclave
        assert_eq!(code(1.0, 1.9), "-"); // AA and CC overlap: unknown
        assert_eq!(code(1.0, 2.5), "CC");
        assert_eq!(code(1.0, 5.0), "-");
        assert_eq!(code(10.5, 179.5), "DD");
        assert_eq!(code(10.5, -179.5), "DD"); // past the date line
        assert_eq!(code(10.5, -178.5), "-");
        assert_eq!(code(f64::NAN, 0.0), "-");
        assert_eq!(m.country([-179.5, 10.5]).unwrap(), Some("DD"));
        assert_eq!(m.country([0., 90.0_f64.next_down()]).unwrap(), None);
        // Truncation must be an error and must not seed the cache.
        let cold = Map::open(path).unwrap();
        std::fs::write(path, MAGIC).unwrap();
        assert!(cold.at(0.3, 0.3).is_err());
        assert!(cold.cache.lock().unwrap().entries.is_empty());
        assert!(Map::open(path).is_err());
        std::fs::remove_file(path).ok();
    }

    #[test]
    fn cache_hits_refresh_recency_and_duplicate_fills_coalesce() {
        let mut c = Cache::default();
        let item = || {
            Arc::new(Band {
                points: vec![(1, 2), (2, 3)],
                runs: vec![],
            })
        };
        let zero = c.install(0, item());
        for key in 1..CACHE_BANDS as u32 {
            c.install(key, item());
        }
        assert!(Arc::ptr_eq(&zero, &c.install(0, item())));
        c.install(CACHE_BANDS as u32, item());
        assert!(c.get(1).is_none());
        assert!(c.get(0).is_some());
        assert_eq!(c.entries.len(), CACHE_BANDS);
        assert_eq!(c.bytes, CACHE_BANDS * zero.bytes());
    }
}

//! Overture's own vector tiles (PMTiles v3 archives of gzip MVT, z14 = one map cell) read into the map cells'
//! columns. The caller supplies tile data, archive identity and an optional neighbour fetcher.
//!
//! * PMTiles v3: the 127-byte header, directories (varint counts, delta tile ids, run lengths, lengths, offsets with
//!   0 = "right after the previous"), Hilbert tile ids, leaf pointers (run length 0).
//! * MVT: protobuf layers, features, keys / values, geometry commands (MoveTo / LineTo / ClosePath, zig-zag deltas).
//! * A cell's layer the way overture.Reader gives it: every feature whose geometry reaches the cell (its closed box),
//!   WHOLE: a line or polygon that crosses tile edges is rebuilt from its pieces in the neighbour
//!   tiles (each tile's piece clipped to the tile's own square, the pieces joined where one ends on an edge and the next
//!   starts there; Planetiler simplifies a feature once, before slicing it, so the pieces share their vertices). The
//!   tiles a feature still needs are asked of the caller's fetch callback, round after round. Polygons of a clipped
//!   layer (water, land use) are cut to the cell instead. Attributes from the tile's properties (nested values are JSON
//!   strings), the same columns and rule tables as the parquet path's SQL (overture.LAYERS, Reader._road_rules).
//!
//! Coordinates: world units at the tile zoom (tile x * 4096 + tile pixel), y down, as f64; out as lon/lat (Web
//! Mercator inverse). Ring orientation as the parquet cells have it: exteriors counter-clockwise in lon/lat, holes
//! clockwise.

#[path = "archive.rs"]
pub mod archive;
#[path = "../dm/ops.rs"]
mod dm;
use archive::varint;
use dm::Dm;
use serde_json::Value as J;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::{Arc, Mutex};
use std::{borrow::Cow, cell::OnceCell};
const EXT: f64 = 4096.0;
const JOIN_TOL: f64 = 2.0; // world units: a piece's end and the next piece's start (each tile rounds its own cut)
const POINT: u8 = 1;
const LINE: u8 = 2;
const POLYGON: u8 = 3;
const MPH: f64 = 1.609344;

#[derive(Clone, Debug)]
enum V {
    S(String),
    F(f64),
    I(i64),
    B(bool),
}

/// A tile's layer, read lazily: its values and geometries stay bytes of the tile until asked for (a neighbour
/// tile is read for the few features that cross into the cell; its other values were most of the decode).
struct Layer {
    raw: Arc<Vec<u8>>, // the decompressed tile
    keys: Vec<String>,
    values: Vec<(usize, usize)>, // each Value message's bytes in raw
    feats: Vec<RawFeat>,
    shared: HashMap<usize, OnceCell<J>>,
}

struct RawFeat {
    gtype: u8,
    geom: (usize, usize), // the packed geometry commands' bytes in raw
    tags: Vec<u32>,
    id: Option<String>, // the "id" property (GERS id)
}

impl Layer {
    // MVT dictionaries store identical rule arrays only once. Decode
    // repeated JSON properties once too, and only if a retained feature
    // actually asks for them. Never retain JSON beyond this tile query.
    fn index_repeated(&mut self) {
        if self.feats.len() < 16 {
            return;
        }
        let mut seen = vec![false; self.values.len()];
        let mut budget = 128 * 1024;
        for f in &self.feats {
            for pair in f.tags.as_chunks::<2>().0 {
                let i = pair[1] as usize;
                let Some(&(s, e)) = self.values.get(i) else {
                    continue;
                };
                if !std::mem::replace(&mut seen[i], true) {
                    continue;
                }
                let size = e - s;
                if size <= budget && size > 3 && self.raw[s] == 10 {
                    if let std::collections::hash_map::Entry::Vacant(v) = self.shared.entry(i) {
                        v.insert(OnceCell::new());
                        budget -= size;
                        if self.shared.len() >= 2048 {
                            return;
                        }
                    }
                }
            }
        }
    }

    fn value(&self, i: usize) -> Option<V> {
        let (s, e) = *self.values.get(i)?;
        value(&self.raw[s..e]).ok()
    }
    fn geom(&self, f: &RawFeat) -> Vec<u32> {
        packed(&self.raw[f.geom.0..f.geom.1]).unwrap_or_default()
    }
}

fn field(b: &[u8], i: &mut usize) -> Result<(u64, u8, usize, usize, u64), String> {
    // (field number, wire type, slice start, slice end, varint value)
    let k = varint(b, i)?;
    let (f, w) = (k >> 3, (k & 7) as u8);
    match w {
        0 => {
            let v = varint(b, i)?;
            Ok((f, w, 0, 0, v))
        }
        1 => {
            let s = *i;
            *i += 8;
            if *i > b.len() {
                return Err("truncated fixed64".into());
            }
            Ok((f, w, s, *i, 0))
        }
        2 => {
            let n = usize::try_from(varint(b, i)?).map_err(|_| "bad length")?;
            let s = *i;
            *i = i.checked_add(n).ok_or("bad length")?;
            if *i > b.len() {
                return Err("truncated field".into());
            }
            Ok((f, w, s, *i, 0))
        }
        5 => {
            let s = *i;
            *i += 4;
            if *i > b.len() {
                return Err("truncated fixed32".into());
            }
            Ok((f, w, s, *i, 0))
        }
        _ => Err(format!("wire type {w}")),
    }
}

fn packed(b: &[u8]) -> Result<Vec<u32>, String> {
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        out.push(u32::try_from(varint(b, &mut i)?).map_err(|_| "oversize MVT integer")?);
    }
    Ok(out)
}

fn value(b: &[u8]) -> Result<V, String> {
    let mut i = 0;
    let mut out = V::S(String::new());
    while i < b.len() {
        let (f, w, s, e, v) = field(b, &mut i)?;
        if !matches!((f, w), (1, 2) | (2, 5) | (3, 1) | (4..=7, 0)) {
            continue;
        }
        out = match f {
            1 => V::S(String::from_utf8_lossy(&b[s..e]).into_owned()),
            2 => V::F(f32::from_le_bytes([b[s], b[s + 1], b[s + 2], b[s + 3]]) as f64),
            3 => {
                let mut a = [0u8; 8];
                a.copy_from_slice(&b[s..e]);
                V::F(f64::from_le_bytes(a))
            }
            4 => V::I(v as i64),
            5 => V::I(v as i64),
            6 => V::I(((v >> 1) as i64) ^ -((v & 1) as i64)),
            7 => V::B(v != 0),
            _ => out,
        };
    }
    Ok(out)
}

/// The tile's layer `name` (None when the tile has none).
fn decode_layer(raw: &Arc<Vec<u8>>, name: &str) -> Result<Option<(Layer, f64)>, String> {
    let tile: &[u8] = raw;
    let mut i = 0;
    while i < tile.len() {
        let (f, w, s, e, _) = field(tile, &mut i)?;
        if f != 3 || w != 2 {
            continue;
        }
        let lb = &tile[s..e];
        // the name first (one pass over the layer's fields to find it)
        let mut j = 0;
        let mut lname: &[u8] = b"";
        while j < lb.len() {
            let (g, _w, s2, e2, _) = field(lb, &mut j)?;
            if g == 1 {
                lname = &lb[s2..e2];
                break;
            }
        }
        if lname != name.as_bytes() {
            continue;
        }
        let mut lay = Layer {
            raw: raw.clone(),
            shared: HashMap::new(),
            keys: vec![],
            values: vec![],
            feats: vec![],
        };
        let mut extent = EXT;
        let mut j = 0;
        while j < lb.len() {
            let (g, w2, s2, e2, v) = field(lb, &mut j)?;
            match (g, w2) {
                (2, 2) => {
                    let fb = &lb[s2..e2];
                    let mut k = 0;
                    let mut rf = RawFeat {
                        gtype: 0,
                        geom: (0, 0),
                        tags: vec![],
                        id: None,
                    };
                    while k < fb.len() {
                        let (h, w3, s3, e3, v3) = field(fb, &mut k)?;
                        match (h, w3) {
                            (2, 2) => rf.tags = packed(&fb[s3..e3])?,
                            (3, 0) => rf.gtype = v3 as u8,
                            (4, 2) => rf.geom = (s + s2 + s3, s + s2 + e3),
                            _ => {}
                        }
                    }
                    lay.feats.push(rf);
                }
                (3, 2) => lay
                    .keys
                    .push(String::from_utf8_lossy(&lb[s2..e2]).into_owned()),
                (4, 2) => lay.values.push((s + s2, s + e2)),
                (5, 0) => extent = v as f64,
                _ => {}
            }
        }
        if let Some(ki) = lay.keys.iter().position(|k| k == "id") {
            let keys_n = ki as u32;
            let mut ids = Vec::with_capacity(lay.feats.len());
            for f in lay.feats.iter() {
                let mut id = None;
                let mut i = 0;
                while i + 1 < f.tags.len() {
                    if f.tags[i] == keys_n {
                        if let Some(V::S(s)) = lay.value(f.tags[i + 1] as usize) {
                            id = Some(s);
                        }
                        break;
                    }
                    i += 2;
                }
                ids.push(id);
            }
            for (f, id) in lay.feats.iter_mut().zip(ids) {
                f.id = id;
            }
        }
        lay.index_repeated();
        return Ok(Some((lay, extent)));
    }
    Ok(None)
}

// Shared decompressed tiles. Cap empty tiles by count and charge allocated
// capacity rather than compressed length. Never hold the lock during gzip.
type RawKey = (String, u8, i64, i64);
type Dec = Option<(Layer, f64)>;
const RAW_BYTES: usize = 64 << 20;
const MAX_ENTRIES: usize = 4096;
const MAX_TILE_BYTES: usize = 64 << 20;

#[derive(Default)]
struct RawCache {
    tiles: HashMap<RawKey, (Arc<Vec<u8>>, u64)>,
    stamp: u64,
    bytes: usize,
}

impl RawCache {
    fn get(&mut self, k: &RawKey) -> Option<Arc<Vec<u8>>> {
        let (data, stamp) = self.tiles.get_mut(k)?;
        self.stamp = self.stamp.wrapping_add(1);
        *stamp = self.stamp;
        Some(data.clone())
    }
    fn remember(&mut self, k: RawKey, data: Arc<Vec<u8>>) -> Arc<Vec<u8>> {
        if let Some(hit) = self.get(&k) {
            return hit;
        }
        let cost = data.capacity().saturating_add(k.0.capacity());
        if cost > RAW_BYTES {
            return data;
        }
        while self.bytes > RAW_BYTES - cost || self.tiles.len() >= MAX_ENTRIES {
            // Hash order cannot affect geometry. The oldest stamp is unique.
            #[allow(clippy::iter_over_hash_type, clippy::disallowed_methods)]
            let Some(victim) = self
                .tiles
                .iter()
                .min_by_key(|(_, v)| v.1)
                .map(|(k, _)| k.clone())
            else {
                break;
            };
            if let Some((old, (v, _))) = self.tiles.remove_entry(&victim) {
                self.bytes -= old.0.capacity() + v.capacity();
            }
        }
        self.stamp = self.stamp.wrapping_add(1);
        self.tiles.insert(k, (data.clone(), self.stamp));
        self.bytes += cost;
        data
    }
}
static RAWS: std::sync::LazyLock<Mutex<RawCache>> = std::sync::LazyLock::new(Default::default);

fn raw_tile(ckey: &str, z: u8, x: i64, y: i64, bytes: Vec<u8>) -> Result<Arc<Vec<u8>>, String> {
    let lock = || RAWS.lock().unwrap_or_else(|e| e.into_inner());
    let key = (!ckey.is_empty()).then(|| (ckey.to_owned(), z, x, y));
    if let Some(hit) = key.as_ref().and_then(|k| lock().get(k)) {
        return Ok(hit);
    }
    let data = Arc::new(if bytes.starts_with(&[0x1f, 0x8b]) {
        archive::gunzip_limited(&bytes, MAX_TILE_BYTES)?
    } else if bytes.len() <= MAX_TILE_BYTES {
        bytes
    } else {
        return Err("oversize raw vector tile".into());
    });
    Ok(match key {
        Some(k) => lock().remember(k, data),
        None => data,
    })
}
/// A feature's geometry commands as rings / lines / points (tile pixels, as f64).
fn geometry(cmds: &[u32]) -> Vec<Vec<[f64; 2]>> {
    let mut out: Vec<Vec<[f64; 2]>> = vec![];
    let (mut x, mut y) = (0i64, 0i64);
    let mut i = 0;
    let zz = |v: u32| -> i64 { ((v >> 1) as i64) ^ -((v & 1) as i64) };
    while i < cmds.len() {
        let c = cmds[i];
        i += 1;
        let (id, count) = (c & 7, (c >> 3) as usize);
        match id {
            1 => {
                for _ in 0..count {
                    if i + 2 > cmds.len() {
                        return out;
                    }
                    x += zz(cmds[i]);
                    y += zz(cmds[i + 1]);
                    i += 2;
                    out.push(vec![[x as f64, y as f64]]);
                }
            }
            2 => {
                for _ in 0..count {
                    if i + 2 > cmds.len() {
                        return out;
                    }
                    x += zz(cmds[i]);
                    y += zz(cmds[i + 1]);
                    i += 2;
                    if let Some(l) = out.last_mut() {
                        l.push([x as f64, y as f64]);
                    }
                }
            }
            7 => {}
            _ => return out,
        }
    }
    out
}

// ------------------------------------------------------------------------------------------------ geometry
type P = [f64; 2];

#[derive(Clone, Copy)]
struct Box2 {
    x0: f64,
    y0: f64,
    x1: f64,
    y1: f64,
}

impl Box2 {
    fn on_edge(&self, p: P) -> bool {
        p[0] == self.x0 || p[0] == self.x1 || p[1] == self.y0 || p[1] == self.y1
    }
    fn inside(&self, p: P) -> bool {
        p[0] >= self.x0 && p[0] <= self.x1 && p[1] >= self.y0 && p[1] <= self.y1
    }
}

fn tile_box(tx: i64, ty: i64) -> Box2 {
    Box2 {
        x0: tx as f64 * EXT,
        y0: ty as f64 * EXT,
        x1: (tx + 1) as f64 * EXT,
        y1: (ty + 1) as f64 * EXT,
    }
}

/// Liang-Barsky: the part [t0, t1] of a -> b inside the box, the clipped points snapped onto the edge they hit.
fn clip_seg(a: P, b: P, bx: &Box2) -> Option<(P, P, bool, bool)> {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let p = [-dx, dx, -dy, dy];
    let q = [a[0] - bx.x0, bx.x1 - a[0], a[1] - bx.y0, bx.y1 - a[1]];
    let (mut t0, mut t1) = (0.0f64, 1.0f64);
    let (mut e0, mut e1) = (usize::MAX, usize::MAX);
    for k in 0..4 {
        if p[k] == 0.0 {
            if q[k] < 0.0 {
                return None;
            }
        } else {
            let r = q[k] / p[k];
            if p[k] < 0.0 {
                if r > t1 {
                    return None;
                }
                if r > t0 {
                    t0 = r;
                    e0 = k;
                }
            } else {
                if r < t0 {
                    return None;
                }
                if r < t1 {
                    t1 = r;
                    e1 = k;
                }
            }
        }
    }
    let snap = |mut pt: P, e: usize| -> P {
        match e {
            0 => pt[0] = bx.x0,
            1 => pt[0] = bx.x1,
            2 => pt[1] = bx.y0,
            3 => pt[1] = bx.y1,
            _ => {}
        }
        pt
    };
    let pa = if e0 == usize::MAX {
        a
    } else {
        snap([a[0] + t0 * dx, a[1] + t0 * dy], e0)
    };
    let pb = if e1 == usize::MAX {
        b
    } else {
        snap([a[0] + t1 * dx, a[1] + t1 * dy], e1)
    };
    Some((pa, pb, e0 != usize::MAX, e1 != usize::MAX))
}

fn dedup(v: &mut Vec<P>) {
    v.dedup_by(|a, b| a[0] == b[0] && a[1] == b[1]);
}

/// A polyline's pieces inside the box (closed).
fn clip_line(pts: &[P], bx: &Box2) -> Vec<Vec<P>> {
    let mut out = vec![];
    let mut cur: Vec<P> = vec![];
    if pts.len() == 1 {
        return out;
    }
    for w in pts.windows(2) {
        match clip_seg(w[0], w[1], bx) {
            Some((pa, pb, _c0, c1)) => {
                if let Some(l) = cur.last() {
                    if l[0] != pa[0] || l[1] != pa[1] {
                        out.push(std::mem::take(&mut cur));
                    }
                }
                if cur.is_empty() {
                    cur.push(pa);
                }
                cur.push(pb);
                if c1 {
                    out.push(std::mem::take(&mut cur));
                }
            }
            None => {
                if !cur.is_empty() {
                    out.push(std::mem::take(&mut cur));
                }
            }
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out.into_iter()
        .map(|mut v| {
            dedup(&mut v);
            v
        })
        .filter(|v| v.len() >= 2)
        .collect()
}

/// Sutherland-Hodgman of an open ring against the box, intersections snapped onto the box edges.
fn clip_ring(ring: &[P], bx: &Box2) -> Vec<P> {
    let mut p: Vec<P> = ring.to_vec();
    for side in 0..4 {
        if p.is_empty() {
            break;
        }
        let ins = |q: P| -> bool {
            match side {
                0 => q[0] >= bx.x0,
                1 => q[0] <= bx.x1,
                2 => q[1] >= bx.y0,
                _ => q[1] <= bx.y1,
            }
        };
        let cut = |a: P, b: P| -> P {
            match side {
                0 | 1 => {
                    let v = if side == 0 { bx.x0 } else { bx.x1 };
                    let t = (v - a[0]) / (b[0] - a[0]);
                    [v, a[1] + t * (b[1] - a[1])]
                }
                _ => {
                    let v = if side == 2 { bx.y0 } else { bx.y1 };
                    let t = (v - a[1]) / (b[1] - a[1]);
                    [a[0] + t * (b[0] - a[0]), v]
                }
            }
        };
        let mut q = Vec::with_capacity(p.len() + 4);
        let n = p.len();
        for k in 0..n {
            let a = p[k];
            let b = p[(k + 1) % n];
            let (ia, ib) = (ins(a), ins(b));
            if ia {
                q.push(a);
                if !ib {
                    q.push(cut(a, b));
                }
            } else if ib {
                q.push(cut(a, b));
            }
        }
        p = q;
    }
    dedup(&mut p);
    while p.len() > 1 && p[0] == p[p.len() - 1] {
        p.pop();
    }
    p
}

fn area2(r: &[P]) -> f64 {
    let n = r.len();
    let mut s = 0.0;
    for k in 0..n {
        let a = r[k];
        let b = r[(k + 1) % n];
        s += a[0] * b[1] - b[0] * a[1];
    }
    s
}

fn point_in_ring(p: P, r: &[P]) -> bool {
    let mut inside = false;
    let n = r.len();
    let mut j = n.wrapping_sub(1);
    for i in 0..n {
        let (a, b) = (r[i], r[j]);
        if (a[1] > p[1]) != (b[1] > p[1])
            && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]
        {
            inside = !inside;
        }
        j = i;
    }
    inside
}

/// An open ring (as MVT gives it, its closing point dropped).
fn open_ring(mut r: Vec<P>) -> Vec<P> {
    dedup(&mut r);
    while r.len() > 1 && r[0] == r[r.len() - 1] {
        r.pop();
    }
    r
}

/// A clipped ring's runs between the box's edges: (chains with both ends on the box, or the ring whole when it touches
/// no edge along one).
fn ring_chains(r: &[P], bx: &Box2) -> (Vec<Vec<P>>, Option<Vec<P>>) {
    let n = r.len();
    let along = |a: P, b: P| -> bool {
        (a[0] == bx.x0 && b[0] == bx.x0)
            || (a[0] == bx.x1 && b[0] == bx.x1)
            || (a[1] == bx.y0 && b[1] == bx.y0)
            || (a[1] == bx.y1 && b[1] == bx.y1)
    };
    let edge_b: Vec<bool> = (0..n).map(|k| along(r[k], r[(k + 1) % n])).collect();
    if !edge_b.iter().any(|&b| b) {
        return (vec![], Some(r.to_vec()));
    }
    if edge_b.iter().all(|&b| b) {
        return (vec![], None);
    }
    // start at a vertex whose incoming edge is along the box and outgoing one is not
    let s = (0..n)
        .find(|&k| edge_b[(k + n - 1) % n] && !edge_b[k])
        .unwrap_or(0);
    let mut chains = vec![];
    let mut cur: Vec<P> = vec![];
    for step in 0..n {
        let k = (s + step) % n;
        if !edge_b[k] {
            if cur.is_empty() {
                cur.push(r[k]);
            }
            cur.push(r[(k + 1) % n]);
        } else if !cur.is_empty() {
            chains.push(std::mem::take(&mut cur));
        }
    }
    if !cur.is_empty() {
        chains.push(cur);
    }
    (chains, None)
}

struct Piece {
    pts: Vec<P>,
    tile: usize,
    sb: bool,
    eb: bool,
}

/// Pieces joined end to start (a boundary end to a boundary start of another tile's piece within JOIN_TOL): the
/// chains in order, each with whether it closed on itself, and the boundary ends that found no partner.
type LinkedChain = (Vec<P>, bool, bool);
fn link(pieces: &[Piece], close: bool) -> (Vec<LinkedChain>, Vec<P>) {
    let n = pieces.len();
    let mut next = vec![usize::MAX; n];
    let mut prev = vec![usize::MAX; n];
    let mut open_ends = vec![];
    // candidate pairs, nearest first (deterministic: distance, then indices)
    let mut pairs: Vec<(f64, usize, usize)> = vec![];
    for i in 0..n {
        if !pieces[i].eb {
            continue;
        }
        let e = *pieces[i].pts.last().unwrap();
        for j in 0..n {
            if j == i || !pieces[j].sb || pieces[j].tile == pieces[i].tile {
                continue;
            }
            let s = pieces[j].pts[0];
            let d = ((e[0] - s[0]).sq() + (e[1] - s[1]).sq()).sqrt();
            if d <= JOIN_TOL {
                pairs.push((d, i, j));
            }
        }
    }
    pairs.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    for (_, i, j) in pairs {
        if next[i] == usize::MAX && prev[j] == usize::MAX {
            next[i] = j;
            prev[j] = i;
        }
    }
    for i in 0..n {
        if pieces[i].eb && next[i] == usize::MAX {
            open_ends.push(*pieces[i].pts.last().unwrap());
        }
        if pieces[i].sb && prev[i] == usize::MAX {
            open_ends.push(pieces[i].pts[0]);
        }
    }
    let mut seen = vec![false; n];
    let mut out = vec![];
    let mid = |a: P, b: P| -> P { [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5] };
    let walk = |start: usize, seen: &mut Vec<bool>| -> (Vec<P>, bool, bool) {
        let open_start = pieces[start].sb && prev[start] == usize::MAX;
        let mut pts: Vec<P> = vec![];
        let mut k = start;
        let mut closed = false;
        loop {
            seen[k] = true;
            let p = &pieces[k].pts;
            if pts.is_empty() {
                pts.extend_from_slice(p);
            } else {
                let l = pts.len() - 1;
                pts[l] = mid(pts[l], p[0]);
                pts.extend_from_slice(&p[1..]);
            }
            let nx = next[k];
            if nx == usize::MAX {
                break;
            }
            if nx == start {
                closed = true;
                break;
            }
            if seen[nx] {
                break;
            }
            k = nx;
        }
        if closed && pts.len() > 1 {
            let l = pts.len() - 1;
            pts[0] = mid(pts[l], pts[0]);
            pts.pop();
        }
        dedup(&mut pts);
        (pts, closed, open_start)
    };
    for i in 0..n {
        if !seen[i] && prev[i] == usize::MAX {
            out.push(walk(i, &mut seen));
        }
    }
    for i in 0..n {
        if !seen[i] {
            out.push(walk(i, &mut seen));
        }
    }
    let _ = close;
    (out, open_ends)
}

// ------------------------------------------------------------------------------------------------ attributes
struct Props<'a> {
    lay: &'a Layer,
    tags: &'a [u32],
}

impl<'a> Props<'a> {
    fn index(&self, k: &str) -> Option<usize> {
        let mut i = 0;
        while i + 1 < self.tags.len() {
            let (a, b) = (self.tags[i] as usize, self.tags[i + 1] as usize);
            if a < self.lay.keys.len() && self.lay.keys[a] == k {
                return Some(b);
            }
            i += 2;
        }
        None
    }
    fn get(&self, k: &str) -> Option<V> {
        self.lay.value(self.index(k)?)
    }
    fn s(&self, k: &str) -> Option<String> {
        match self.get(k)? {
            V::S(s) => Some(s),
            V::F(f) => Some(format!("{f}")),
            V::I(i) => Some(format!("{i}")),
            V::B(b) => Some(if b { "true".into() } else { "false".into() }),
        }
    }
    fn f(&self, k: &str) -> Option<f64> {
        match self.get(k)? {
            V::F(f) => Some(f),
            V::I(i) => Some(i as f64),
            V::B(b) => Some(if b { 1.0 } else { 0.0 }),
            V::S(s) => s.parse().ok(),
        }
    }
    fn b(&self, k: &str) -> bool {
        match self.get(k) {
            Some(V::B(b)) => b,
            Some(V::I(i)) => i != 0,
            Some(V::S(s)) => s == "true",
            _ => false,
        }
    }
    fn json(&self, k: &str) -> Cow<'_, J> {
        let Some(i) = self.index(k) else {
            return Cow::Borrowed(&J::Null);
        };
        let parse = || match self.lay.value(i) {
            Some(V::S(s)) => serde_json::from_str(&s).unwrap_or(J::Null),
            _ => J::Null,
        };
        match self.lay.shared.get(&i) {
            Some(cell) => Cow::Borrowed(cell.get_or_init(parse)),
            None => Cow::Owned(parse()),
        }
    }
}

fn jstr(v: &J) -> Option<String> {
    match v {
        J::String(s) => Some(s.clone()),
        J::Null => None,
        other => Some(other.to_string()),
    }
}

fn jf(v: &J) -> Option<f64> {
    v.as_f64()
}

fn between(v: &J) -> Option<(f64, f64)> {
    let b = v.get("between")?.as_array()?;
    if b.len() < 2 {
        return None;
    }
    Some((b[0].as_f64().unwrap_or(0.0), b[1].as_f64().unwrap_or(1.0)))
}

/// Where a cut line's rule ranges lie. Overture's `between` fractions (levels, flags, widths, speeds, ways, connectors)
/// are fractions of the whole segment, which for a rail line can be 20 km and more; a line is followed only CAP rings of
/// tiles round the cell, so it often arrives shorter, and the fractions of a shorter line put every bridge and tunnel
/// of it hundreds of metres off (a rail bridge over a road at 50.5407,16.1974 stood 880 m away; the Gotthard's tunnels).
/// The segment's connectors (each with its `at` and a point in the connector layer) are on the line, so they tie `at`
/// to the arc along the line we have. `at` -> fraction of OUR line, linear between the connectors and past the ends of
/// them by their overall scale.
#[derive(Clone, Debug)]
struct Anchors {
    at: Vec<f64>,
    fr: Vec<f64>,
}

/// m the anchors may differ from the identity (`at` = fraction of our line) by before they are used: a whole line
/// agrees with them to a metre or two (Web Mercator's scale along a long line), a cut one by hundreds
const ANCHOR_MIN_DEV_M: f64 = 5.0;

impl Anchors {
    fn map(&self, at: f64) -> f64 {
        let n = self.at.len();
        let slope = (self.fr[n - 1] - self.fr[0]) / (self.at[n - 1] - self.at[0]);
        if at <= self.at[0] {
            return self.fr[0] + (at - self.at[0]) * slope;
        }
        if at >= self.at[n - 1] {
            return self.fr[n - 1] + (at - self.at[n - 1]) * slope;
        }
        let k = self.at.partition_point(|&a| a <= at).clamp(1, n - 1);
        let (a0, a1, f0, f1) = (self.at[k - 1], self.at[k], self.fr[k - 1], self.fr[k]);
        f0 + (at - a0) / (a1 - a0) * (f1 - f0)
    }
}

/// The range b (None: the whole line) as fractions of our line: Some(range) to keep (clamped to the line), None to drop
/// (outside the line we have). Without anchors, as it is.
fn remap(a: &Option<Anchors>, b: Option<(f64, f64)>) -> Option<Option<(f64, f64)>> {
    let a = match a {
        Some(a) => a,
        None => return Some(b),
    };
    let (s, e) = match b {
        Some(b) => b,
        None => return Some(None),
    };
    let (ms, me) = (a.map(s), a.map(e));
    const EPS: f64 = 1e-6;
    if me < -EPS || ms > 1.0 + EPS {
        return None;
    }
    let (cs, ce) = (ms.clamp(0.0, 1.0), me.clamp(0.0, 1.0));
    if e > s && ce - cs < 1e-7 {
        return None;
    }
    Some(Some((cs, ce)))
}

/// DuckDB's CAST(DOUBLE AS VARCHAR) for the values a route's "between" holds (shortest round trip, "0.0", "1.0").
fn duck_double(v: f64) -> String {
    let s = format!("{v:?}");
    s
}

/// m: the height an access restriction x denies vehicles over (no heading, time, use or recognised-as condition: a
/// "maxheight" sign), None for any other (overture.height_limit_m's rule).
fn height_limit(x: &J) -> Option<f64> {
    if x.get("access_type").and_then(|v| v.as_str()) != Some("denied") {
        return None;
    }
    let w = x.get("when")?;
    let heading = w.get("heading").and_then(|v| v.as_str()).unwrap_or("");
    if !heading.is_empty()
        || truthy(w.get("during"))
        || truthy(w.get("using"))
        || truthy(w.get("recognized"))
    {
        return None;
    }
    for v in w.get("vehicle")?.as_array()? {
        if v.get("dimension").and_then(|d| d.as_str()) != Some("height") {
            continue;
        }
        if !matches!(
            v.get("comparison").and_then(|d| d.as_str()),
            Some("greater_than" | "greater_than_equal")
        ) {
            continue;
        }
        let val = match v.get("value").and_then(|d| d.as_f64()) {
            Some(val) => val,
            None => continue,
        };
        let unit = v
            .get("unit")
            .and_then(|d| d.as_str())
            .unwrap_or("m")
            .to_lowercase();
        let k = match unit.as_str() {
            "m" => 1.0,
            "km" => 1000.0,
            "cm" => 0.01,
            "ft" => 0.3048,
            "in" => 0.0254,
            "yd" => 0.9144,
            "mi" => 1609.344,
            _ => continue,
        };
        let h = val * k;
        if (1.0..=8.0).contains(&h) {
            return Some(h);
        }
    }
    None
}

fn truthy(v: Option<&J>) -> bool {
    match v {
        None | Some(J::Null) => false,
        Some(J::Array(a)) => !a.is_empty(),
        Some(J::String(s)) => !s.is_empty(),
        Some(J::Bool(b)) => *b,
        Some(J::Object(o)) => !o.is_empty(),
        Some(_) => true,
    }
}

#[derive(Default)]
pub struct Rule {
    pub feat: Vec<i32>,
    pub text: Vec<String>,
    pub num: Vec<f32>,
    pub start: Vec<f32>,
    pub end: Vec<f32>,
    pub is_text: bool,
}

impl Rule {
    pub fn new(is_text: bool) -> Rule {
        Rule {
            feat: vec![],
            text: vec![],
            num: vec![],
            start: vec![],
            end: vec![],
            is_text,
        }
    }
    fn push_t(&mut self, f: usize, v: Option<String>, b: Option<(f64, f64)>) {
        self.feat.push(f as i32);
        self.text.push(v.unwrap_or_default());
        let (s, e) = b.unwrap_or((0.0, 1.0));
        self.start.push(s as f32);
        self.end.push(e as f32);
    }
    fn push_f(&mut self, f: usize, v: Option<f64>, b: Option<(f64, f64)>) {
        self.feat.push(f as i32);
        self.num.push(v.map(|x| x as f32).unwrap_or(f32::NAN));
        let (s, e) = b.unwrap_or((0.0, 1.0));
        self.start.push(s as f32);
        self.end.push(e as f32);
    }
}

fn src_of(sources: &J, own: bool) -> Option<&J> {
    let arr = sources.as_array()?;
    if own {
        if let Some(s) = arr.iter().find(|s| {
            s.get("property")
                .and_then(|p| p.as_str())
                .unwrap_or("")
                .is_empty()
        }) {
            return Some(s);
        }
    }
    arr.first()
}

const ROUTE_CLASSES: [&str; 5] = ["motorway", "trunk", "primary", "secondary", "tertiary"];

fn routes_txt(p: &Props) -> String {
    let r = p.json("routes");
    let mut parts = vec![];
    if let Some(a) = r.as_array() {
        for x in a {
            let rf = match x.get("ref") {
                Some(J::Null) | None => continue,
                Some(v) => jstr(v).unwrap_or_default(),
            };
            let net = x
                .get("network")
                .and_then(jstr)
                .unwrap_or_default()
                .to_lowercase();
            let b = x.get("between").and_then(|b| b.as_array());
            let b0 = b
                .and_then(|b| b.first())
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            let b1 = b
                .and_then(|b| b.get(1))
                .and_then(|v| v.as_f64())
                .unwrap_or(1.0);
            parts.push(format!(
                "{net}|{rf}|{}|{}",
                duck_double(b0),
                duck_double(b1)
            ));
        }
    }
    parts.join(";")
}

fn text_col(
    layer: &str,
    col: &str,
    p: &Props,
    src: Option<&J>,
    sources: &J,
    height: Option<f64>,
) -> Option<String> {
    match col {
        "name" => p.json("names").get("primary").and_then(jstr),
        "src_dataset" => src.and_then(|s| s.get("dataset")).and_then(jstr),
        "src_record" => src.and_then(|s| s.get("record_id")).and_then(jstr),
        "height_src" => {
            let by_prop = sources.as_array().and_then(|a| {
                a.iter().find(|s| {
                    s.get("property").and_then(|v| v.as_str()) == Some("/properties/height")
                })
            });
            match by_prop {
                Some(s) => s.get("dataset").and_then(jstr),
                None if height.is_some() => sources
                    .as_array()
                    .and_then(|a| a.first())
                    .and_then(|s| s.get("dataset"))
                    .and_then(jstr),
                None => None,
            }
        }
        "taxonomy" => p.json("taxonomy").get("primary").and_then(jstr),
        "brand_wikidata" => p.json("brand").get("wikidata").and_then(jstr),
        "brand_name" => p
            .json("brand")
            .get("names")
            .and_then(|n| n.get("primary"))
            .and_then(jstr),
        "tags" => p.s("source_tags"),
        "routes_txt" => Some(routes_txt(p)),
        _ => {
            let _ = layer;
            p.s(col)
        }
    }
}

// ------------------------------------------------------------------------------------------------ the layer
struct Tile {
    z: u8,
    x: i64,
    y: i64,
    dec: Dec,   // the layer and its extent
    scale: f64, // tile pixels -> world units
    conn: Dec,  // the transportation tiles' connectors (the segments' junction points)
}

impl Tile {
    fn lay(&self) -> Option<&Layer> {
        self.dec.as_ref().map(|(l, _)| l)
    }
}

struct Built {
    id: String,
    kind: u8,
    parts: Vec<Vec<Vec<P>>>, // parts -> rings (lines: one ring each; points: one ring of one vertex)
    clipped: bool,
    tile: usize,
    feat: usize,
    rep: Option<P>, // cx / cy in place of the bbox centre (world units): see owner_point
    anchors: Option<Anchors>, // a cut line's `at` -> fraction of its geometry (line_anchors)
}

fn decode_tiles(tiles: Vec<Body>, layer: &str, ckey: &str) -> Result<Vec<Tile>, String> {
    let mut out = Vec::with_capacity(tiles.len());
    for (z, x, y, bytes) in tiles {
        let raw = raw_tile(ckey, z, x, y, bytes)?;
        let dec = decode_layer(&raw, layer)?;
        let ext = dec.as_ref().map_or(EXT, |(_, e)| *e);
        let conn = if layer == "segment" {
            decode_layer(&raw, "connector")?
        } else {
            None
        };
        out.push(Tile {
            z,
            x,
            y,
            dec,
            scale: EXT / if ext > 0. { ext } else { EXT },
            conn,
        });
    }
    Ok(out)
}
fn world(t: &Tile, g: Vec<Vec<[f64; 2]>>) -> Vec<Vec<P>> {
    let (ox, oy) = (t.x as f64 * EXT, t.y as f64 * EXT);
    g.into_iter()
        .map(|r| {
            r.into_iter()
                .map(|q| [ox + q[0] * t.scale, oy + q[1] * t.scale])
                .collect()
        })
        .collect()
}

/// MVT polygon rings grouped into polygons: each exterior (positive area, y down) with the holes after it.
fn polygons(rings: Vec<Vec<P>>) -> Vec<Vec<Vec<P>>> {
    let mut out: Vec<Vec<Vec<P>>> = vec![];
    for r in rings {
        let r = open_ring(r);
        if r.len() < 3 {
            continue;
        }
        let a = area2(&r);
        if a > 0.0 || out.is_empty() {
            out.push(vec![r]);
        } else if a < 0.0 {
            out.last_mut().unwrap().push(r);
        }
    }
    out
}

struct Need {
    want: BTreeSet<(i64, i64)>,
    have: BTreeSet<(i64, i64)>,
}

/// BNE_PMT_ANCHOR=off: the rule ranges of a cut line as the tiles give them (fractions of the whole segment)
fn anchors_on() -> bool {
    static ON: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ON.get_or_init(|| {
        std::env::var("BNE_PMT_ANCHOR")
            .map(|v| !matches!(v.trim().to_lowercase().as_str(), "off" | "0" | "false"))
            .unwrap_or(true)
    })
}

const LOOKAHEAD: i64 = 1; // tiles past an unfetched neighbour asked in the same round, straight on (long roads, rails)

impl Need {
    fn add_for(&mut self, p: P, t: &Tile) {
        let bx = tile_box(t.x, t.y);
        let mut dxs = vec![0i64];
        let mut dys = vec![0i64];
        if p[0] == bx.x0 {
            dxs.push(-1);
        }
        if p[0] == bx.x1 {
            dxs.push(1);
        }
        if p[1] == bx.y0 {
            dys.push(-1);
        }
        if p[1] == bx.y1 {
            dys.push(1);
        }
        for &dx in &dxs {
            for &dy in &dys {
                if dx != 0 || dy != 0 {
                    let n = (t.x + dx, t.y + dy);
                    if self.have.contains(&n) {
                        continue; // (fetched, no piece goes on there: the line ends on the edge)
                    }
                    for k in 1..=1 + LOOKAHEAD {
                        self.want.insert((t.x + k * dx, t.y + k * dy));
                    }
                }
            }
        }
    }
}

fn whole_line(
    id_tiles: &[(usize, usize)],
    tiles: &[Tile],
    parts_of: &mut HashMap<(usize, usize), Vec<Vec<P>>>,
    need: &mut Need,
) -> Vec<Vec<Vec<P>>> {
    // A single occurrence wholly within its own tile has neither cuts
    // nor cross-tile junctions. Move the buffers without splitting and
    // stitching the line. Points on the border still need the full path.
    if let &[key @ (ti, _)] = id_tiles {
        let t = &tiles[ti];
        let bx = tile_box(t.x, t.y);
        if parts_of[&key]
            .iter()
            .flatten()
            .all(|&p| bx.inside(p) && !bx.on_edge(p))
        {
            return parts_of
                .remove(&key)
                .unwrap()
                .into_iter()
                .filter_map(|mut line| {
                    dedup(&mut line);
                    (line.len() >= 2).then(|| vec![line])
                })
                .collect();
        }
    }
    let mut pieces = vec![];
    for &(ti, fi) in id_tiles {
        let t = &tiles[ti];
        let bx = tile_box(t.x, t.y);
        for line in &parts_of[&(ti, fi)] {
            for pc in clip_line(line, &bx) {
                let (sb, eb) = (bx.on_edge(pc[0]), bx.on_edge(*pc.last().unwrap()));
                pieces.push(Piece {
                    pts: pc,
                    tile: ti,
                    sb,
                    eb,
                });
            }
        }
    }
    let (chains, open) = link(&pieces, false);
    for p in open {
        // the tile the open end touches (any fetched tile whose box has it on its edge)
        for t in tiles.iter() {
            if tile_box(t.x, t.y).on_edge(p) && tile_box(t.x, t.y).inside(p) {
                need.add_for(p, t);
            }
        }
    }
    // the chain from the line's own first vertex first (owner: the cell holding it, see build)
    let mut chains: Vec<LinkedChain> = chains
        .into_iter()
        .filter(|(c, _, _)| c.len() >= 2)
        .collect();
    chains.sort_by_key(|c| c.2);
    chains.into_iter().map(|(c, _, _)| vec![c]).collect()
}

fn whole_polygon(
    id_tiles: &[(usize, usize)],
    tiles: &[Tile],
    parts_of: &HashMap<(usize, usize), Vec<Vec<P>>>,
    need: &mut Need,
) -> Vec<Vec<Vec<P>>> {
    if id_tiles.len() == 1 {
        // wholly in one fetched tile? (no ring reaches its edges: the tile's polygon as it is)
        let (ti, fi) = id_tiles[0];
        let t = &tiles[ti];
        let bx = tile_box(t.x, t.y);
        let rings = &parts_of[&(ti, fi)];
        if rings
            .iter()
            .all(|r| r.iter().all(|&p| bx.inside(p) && !bx.on_edge(p)))
        {
            return polygons(rings.clone());
        }
    }
    let mut pieces = vec![];
    let mut whole: Vec<Vec<P>> = vec![];
    for &(ti, fi) in id_tiles {
        let t = &tiles[ti];
        let bx = tile_box(t.x, t.y);
        for r in &parts_of[&(ti, fi)] {
            let r = open_ring(r.clone());
            if r.len() < 3 {
                continue;
            }
            let c = clip_ring(&r, &bx);
            if c.len() < 3 {
                continue;
            }
            let (chains, ring) = ring_chains(&c, &bx);
            if let Some(rr) = ring {
                whole.push(rr);
            }
            for ch in chains {
                if ch.len() >= 2 {
                    pieces.push(Piece {
                        pts: ch,
                        tile: ti,
                        sb: true,
                        eb: true,
                    });
                }
            }
        }
    }
    let (chains, open) = link(&pieces, true);
    for p in open {
        for t in tiles.iter() {
            if tile_box(t.x, t.y).on_edge(p) && tile_box(t.x, t.y).inside(p) {
                need.add_for(p, t);
            }
        }
    }
    for (c, _closed, _) in chains {
        let r = open_ring(c);
        if r.len() >= 3 {
            whole.push(r);
        }
    }
    // exteriors (positive area, y down) and the holes inside them
    let mut ext: Vec<(Vec<P>, f64)> = vec![];
    let mut holes: Vec<Vec<P>> = vec![];
    for r in whole {
        let a = area2(&r);
        if a > 0.0 {
            ext.push((r, a));
        } else if a < 0.0 {
            holes.push(r);
        }
    }
    let mut out: Vec<Vec<Vec<P>>> = ext.iter().map(|(r, _)| vec![r.clone()]).collect();
    for h in holes {
        let mut best: Option<(usize, f64)> = None;
        for (k, (r, a)) in ext.iter().enumerate() {
            if point_in_ring(h[0], r) && best.is_none_or(|(_, b)| *a < b) {
                best = Some((k, *a));
            }
        }
        if let Some((k, _)) = best {
            out[k].push(h);
        }
    }
    out
}

/// Polygon parts cut to the box (mapgeom.clip_polygon_parts' rules: a part whose exterior is left with no area goes,
/// its holes cut too): (parts, changed).
fn clip_polygons(polys: Vec<Vec<Vec<P>>>, bx: &Box2) -> (Vec<Vec<Vec<P>>>, bool) {
    let mut out = vec![];
    let mut changed = false;
    for rings in polys {
        let ext = &rings[0];
        if ext.iter().all(|&p| bx.inside(p)) {
            out.push(rings);
            continue;
        }
        changed = true;
        let e = clip_ring(ext, bx);
        if e.len() < 3 || area2(&e) == 0.0 {
            continue;
        }
        let mut new = vec![e];
        for h in &rings[1..] {
            let c = clip_ring(h, bx);
            if c.len() >= 3 && area2(&c) != 0.0 {
                new.push(c);
            }
        }
        out.push(new);
    }
    (out, changed)
}

/// The connectors' points by id (world units), each from the tile whose own square holds it.
fn connector_points(tiles: &[Tile]) -> HashMap<String, P> {
    let mut out: HashMap<String, (P, bool)> = HashMap::new();
    for t in tiles {
        let (lay, ext) = match t.conn.as_ref() {
            Some((l, e)) => (l, e),
            None => continue,
        };
        let sc = EXT / if *ext > 0.0 { *ext } else { EXT };
        let bx = tile_box(t.x, t.y);
        let (ox, oy) = (t.x as f64 * EXT, t.y as f64 * EXT);
        for f in &lay.feats {
            let p = Props { lay, tags: &f.tags };
            let id = match p.get("id") {
                Some(V::S(s)) => s.clone(),
                _ => continue,
            };
            let g = geometry(&lay.geom(f));
            let q = match g.first().and_then(|r| r.first()) {
                Some(q) => [ox + q[0] * sc, oy + q[1] * sc],
                None => continue,
            };
            let own = bx.inside(q);
            match out.get(&id) {
                Some((_, true)) => {}
                Some((_, false)) if !own => {}
                _ => {
                    out.insert(id, (q, own));
                }
            }
        }
    }
    out.into_iter().map(|(k, (p, _))| (k, p)).collect()
}

/// The segment's junction points put back into its line: Planetiler's simplification drops a vertex where another
/// road meets the segment mid-way when the line runs straight through it (2 of 3 such junctions in Fells Point), the
/// parquet line always has one there. Each connector with 0 < at < 1 goes in at its nearest place along the line
/// (searched from the previous one's, in `at` order), unless a vertex is already there.
fn junction_vertices(lines: &mut [Vec<Vec<P>>], p: &Props, conns: &HashMap<String, P>) {
    let js = p.json("connectors");
    let mut mids: Vec<(f64, P)> = vec![];
    if let Some(a) = js.as_array() {
        for x in a {
            let at = x.get("at").and_then(|v| v.as_f64()).unwrap_or(0.0);
            if at <= 0.0 || at >= 1.0 {
                continue;
            }
            if let Some(q) = x
                .get("connector_id")
                .and_then(|v| v.as_str())
                .and_then(|c| conns.get(c))
            {
                mids.push((at, *q));
            }
        }
    }
    if mids.is_empty() {
        return;
    }
    mids.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    const NEAR: f64 = 4.0; // world units (~1.8 m at z14): farther, the connector is not on this line
    let mut last = (0usize, 0usize, 0.0f64);
    for (_, q) in mids {
        let mut best: Option<(f64, usize, usize, f64)> = None;
        let mut best_any: Option<(f64, usize, usize, f64)> = None;
        for (pi, part) in lines.iter().enumerate() {
            let l = &part[0];
            for k in 0..l.len().saturating_sub(1) {
                let (a, b) = (l[k], l[k + 1]);
                let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
                let ll = dx * dx + dy * dy;
                let t = if ll > 0.0 {
                    (((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / ll).clamp(0.0, 1.0)
                } else {
                    0.0
                };
                let d = ((a[0] + t * dx - q[0]).sq() + (a[1] + t * dy - q[1]).sq()).sqrt();
                let c = (d, pi, k, t);
                if best_any.is_none_or(|b| d < b.0) {
                    best_any = Some(c);
                }
                if (pi, k, t) >= last && best.is_none_or(|b| d < b.0) {
                    best = Some(c);
                }
            }
        }
        let pick = match (best, best_any) {
            (Some(b), _) if b.0 <= NEAR => b,
            (_, Some(b)) if b.0 <= NEAR => b,
            _ => continue,
        };
        let (_, pi, k, t) = pick;
        let l = &mut lines[pi][0];
        if l.iter().any(|v| v[0] == q[0] && v[1] == q[1]) {
            last = (pi, k, t);
            continue;
        }
        l.insert(k + 1, q);
        last = (pi, k + 1, 0.0);
    }
}

/// The least share of our line its anchors must span to say where the rest of a cut one lies: tile coordinates are whole
/// 0.6 m steps, so two junctions 25 m apart put the far end of a 12 km line hundreds of metres off.
pub(super) const ANCHOR_SPAN_MIN: f64 = 0.1;

/// The anchors (Anchors) of a line made of lines[..][0] in order: its connectors with 0 <= at <= 1 that are vertices of
/// it (junction_vertices put the mid-line ones in), in `at` order, each at its arc along the line. None where there
/// are fewer than two, or where they agree with the identity to ANCHOR_MIN_DEV_M (a line that came whole). known: set
/// when they span enough of the line (ANCHOR_SPAN_MIN) to place its ranges, whether or not they agree.
fn line_anchors(
    lines: &[Vec<Vec<P>>],
    p: &Props,
    conns: &HashMap<String, P>,
    tz: u8,
    known: &mut bool,
) -> Option<Anchors> {
    let js = p.json("connectors");
    let mut cs: Vec<(f64, P)> = vec![];
    for x in js.as_array()? {
        let at = match x.get("at").and_then(|v| v.as_f64()) {
            Some(a) => a,
            None => continue,
        };
        if !(0.0..=1.0).contains(&at) {
            continue;
        }
        if let Some(q) = x
            .get("connector_id")
            .and_then(|v| v.as_str())
            .and_then(|c| conns.get(c))
        {
            cs.push((at, *q));
        }
    }
    if cs.len() < 2 {
        return None;
    }
    cs.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    let pts: Vec<P> = lines
        .iter()
        .filter_map(|l| l.first())
        .flat_map(|r| r.iter().copied())
        .collect();
    if pts.len() < 2 {
        return None;
    }
    let mut cum = vec![0.0f64];
    for w in pts.windows(2) {
        cum.push(
            cum.last().unwrap() + ((w[1][0] - w[0][0]).sq() + (w[1][1] - w[0][1]).sq()).sqrt(),
        );
    }
    let total = *cum.last().unwrap();
    if total <= 0.0 {
        return None;
    }
    let (mut at, mut fr): (Vec<f64>, Vec<f64>) = (vec![], vec![]);
    let mut from = 0usize;
    for (a, q) in cs {
        let j = match (from..pts.len()).find(|&j| pts[j][0] == q[0] && pts[j][1] == q[1]) {
            Some(j) => j,
            None => continue,
        };
        from = j;
        let f = cum[j] / total;
        if at.last().is_some_and(|&l| a <= l) || fr.last().is_some_and(|&l| f < l) {
            continue;
        }
        at.push(a);
        fr.push(f);
    }
    let n = at.len();
    if n < 2 || at[n - 1] - at[0] <= 0.0 || fr[n - 1] - fr[0] <= 0.0 {
        return None;
    }
    *known = fr[n - 1] - fr[0] >= ANCHOR_SPAN_MIN;
    // metres per world unit at the line's first vertex (Web Mercator)
    let lat = lonlat(pts[0], tz)[1].to_radians();
    let m_unit = 2.0 * std::f64::consts::PI * 6378137.0 * lat.dcos() / ((1u64 << tz) as f64 * EXT);
    let dev = (0..n).map(|k| (fr[k] - at[k]).abs()).fold(0.0, f64::max) * total * m_unit;
    if dev < ANCHOR_MIN_DEV_M {
        return None;
    }
    Some(Anchors { at, fr })
}

/// Where a whole feature is owned (mapdata: the cell holding its cx / cy, the bbox centre): the bbox centre, unless
/// the feature does not reach that z14 cell (a road bent round a cell's corner: no cell lists it there, so none would
/// build it); then its first vertex (every cell that lists it has the same whole geometry and picks the same one).
/// None: the bbox centre.
fn owner_point(kind: u8, parts: &[Vec<Vec<P>>], bb: (f64, f64, f64, f64), tz: u8) -> Option<P> {
    let n = (1u64 << tz) as f64 * EXT;
    let a = lonlat([bb.0, bb.3], tz);
    let b = lonlat([bb.2, bb.1], tz);
    let (clon, clat) = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0);
    let wx = (clon + 180.0) / 360.0 * n;
    let wy = (1.0 - clat.to_radians().dtan().dasinh() / std::f64::consts::PI) / 2.0 * n;
    let cs = EXT / (1u64 << (14 - tz.min(14))) as f64;
    let (cx, cy) = ((wx / cs).floor(), (wy / cs).floor());
    let bx = Box2 {
        x0: cx * cs,
        y0: cy * cs,
        x1: (cx + 1.0) * cs,
        y1: (cy + 1.0) * cs,
    };
    let outer: Vec<Vec<P>> = parts.iter().filter_map(|p| p.first().cloned()).collect();
    if touches(kind, &outer, &bx) {
        None
    } else {
        outer.first().and_then(|r| r.first()).copied()
    }
}

fn touches(kind: u8, parts: &[Vec<P>], bx: &Box2) -> bool {
    match kind {
        POINT => parts.iter().any(|r| r.iter().any(|&p| bx.inside(p))),
        // (a vertex on the box's edge counts: a road starting on a cell edge is owned by the cell east / south of it
        // (mapcells.owner), which must list it)
        LINE => parts
            .iter()
            .any(|r| r.iter().any(|&p| bx.inside(p)) || !clip_line(r, bx).is_empty()),
        _ => parts.iter().any(|r| {
            let r = open_ring(r.clone());
            r.len() >= 3 && clip_ring(&r, bx).len() >= 3
        }),
    }
}

fn lonlat(p: P, z: u8) -> [f64; 2] {
    let n = (1u64 << z) as f64 * EXT;
    let lon = p[0] / n * 360.0 - 180.0;
    let lat = (std::f64::consts::PI * (1.0 - 2.0 * p[1] / n))
        .dsinh()
        .datan()
        .to_degrees();
    [lon, lat]
}

#[derive(Default)]
pub struct Spec {
    pub layer: String,
    pub text: Vec<String>,
    pub float: Vec<String>,
    pub boolean: Vec<String>,
    pub clip: bool,
    pub road_rules: bool,
    pub src_own: bool,
}

#[allow(clippy::type_complexity)]
struct Out {
    need: Vec<(i64, i64)>,
    /// past the cap: the tiles the lines without a place for their ranges go on in (Request::far)
    beyond: Vec<(i64, i64)>,
    feats: Vec<Built>,
    partial: usize,
    partial_ids: Vec<String>,
}

fn build(
    tiles: &[Tile],
    cell: (u8, i64, i64),
    tz: u8,
    spec: &Spec,
    cap: i64,
    far: i64,
) -> Out {
    let sh = cell.0 as i64 - tz as i64;
    let center = (cell.1 >> sh, cell.2 >> sh);
    let cs = EXT / (1i64 << sh) as f64;
    let cbox = Box2 {
        x0: cell.1 as f64 * cs,
        y0: cell.2 as f64 * cs,
        x1: (cell.1 + 1) as f64 * cs,
        y1: (cell.2 + 1) as f64 * cs,
    };
    // the features whose geometry reaches the cell (one that only passes within the tile's buffer is the
    // neighbour's: the parquet query lists it when its bbox touches the cell, but no build reads it here, and
    // following it would fetch tiles for nothing)
    let near = cbox;
    let mut parts_of: HashMap<(usize, usize), Vec<Vec<P>>> = HashMap::new();
    let mut by_id: BTreeMap<&str, Vec<(usize, usize)>> = BTreeMap::new();
    let mut targets: BTreeSet<&str> = BTreeSet::new();
    for (ti, t) in tiles.iter().enumerate() {
        let lay = match t.lay() {
            Some(l) => l,
            None => continue,
        };
        let is_center = (t.x, t.y) == center && t.z == tz;
        for (fi, f) in lay.feats.iter().enumerate() {
            let id = match f.id.as_deref() {
                Some(s) => s,
                None => continue,
            };
            if !is_center && !targets.contains(id) {
                continue; // (a neighbour's feature: the targets' pieces only; the centre tile comes first)
            }
            let g = world(t, geometry(&lay.geom(f)));
            if is_center && (spec.clip && f.gtype == POLYGON || touches(f.gtype, &g, &near)) {
                targets.insert(id);
            }
            parts_of.insert((ti, fi), g);
            by_id.entry(id).or_default().push((ti, fi));
        }
    }
    let conns = if tiles.iter().any(|t| t.conn.is_some()) {
        Some(connector_points(tiles))
    } else {
        None
    };
    let mut need = Need {
        want: BTreeSet::new(),
        have: tiles.iter().map(|t| (t.x, t.y)).collect(),
    };
    let mut lost: BTreeSet<(i64, i64)> = BTreeSet::new();
    let mut feats = vec![];
    let mut partial = 0usize;
    let mut partial_ids: Vec<String> = vec![];
    for id in targets {
        let occ = &by_id[id];
        let (ti0, fi0) = occ[0];
        let f0 = &tiles[ti0].lay().unwrap().feats[fi0];
        let kind = f0.gtype;
        let before = need.want.len();
        let mut anchors: Option<Anchors> = None;
        let (parts, clipped) = match kind {
            POINT => {
                // the point from the tile whose own square holds it (else the centre tile's)
                let mut pts: Option<Vec<Vec<P>>> = None;
                for &(ti, fi) in occ {
                    let t = &tiles[ti];
                    let bx = tile_box(t.x, t.y);
                    let g = &parts_of[&(ti, fi)];
                    if g.iter().all(|r| r.iter().all(|&p| bx.inside(p))) {
                        pts = Some(g.clone());
                        break;
                    }
                }
                let g = pts.unwrap_or_else(|| parts_of[&(ti0, fi0)].clone());
                (
                    g.into_iter()
                        .filter(|r| !r.is_empty())
                        .map(|r| vec![vec![r[0]]])
                        .collect(),
                    false,
                )
            }
            LINE => {
                let others = std::mem::take(&mut need.want);
                let mut l = whole_line(occ, tiles, &mut parts_of, &mut need);
                let open = std::mem::replace(&mut need.want, others);
                let mut known = false;
                if let Some(cp) = &conns {
                    let lay = tiles[ti0].lay().unwrap();
                    let p = Props {
                        lay,
                        tags: &f0.tags,
                    };
                    junction_vertices(&mut l, &p, cp);
                    if spec.road_rules && anchors_on() {
                        anchors = line_anchors(&l, &p, cp, tz, &mut known);
                    }
                    if !known
                        && far > cap
                        && spec.road_rules
                        && p.s("subtype").as_deref() != Some("water")
                    {
                        lost.extend(open.iter().copied());
                    }
                }
                need.want.extend(open);
                (l, false)
            }
            POLYGON if spec.clip => {
                let polys = polygons(parts_of[&(ti0, fi0)].clone());
                clip_polygons(polys, &cbox)
            }
            POLYGON => (whole_polygon(occ, tiles, &parts_of, &mut need), false),
            _ => continue,
        };
        if need.want.len() > before {
            partial += 1;
            partial_ids.push(id.to_owned());
        }
        if parts.is_empty() {
            continue;
        }
        // bbox against the cell (closed), as the parquet query's bbox filter
        let (mut x0, mut y0, mut x1, mut y1) = (
            f64::INFINITY,
            f64::INFINITY,
            f64::NEG_INFINITY,
            f64::NEG_INFINITY,
        );
        for part in &parts {
            for r in part {
                for p in r {
                    x0 = x0.min(p[0]);
                    y0 = y0.min(p[1]);
                    x1 = x1.max(p[0]);
                    y1 = y1.max(p[1]);
                }
            }
        }
        if x0 > cbox.x1 || x1 < cbox.x0 || y0 > cbox.y1 || y1 < cbox.y0 {
            continue;
        }
        // a line is owned by the cell holding its first vertex: every cell that lists it agrees, even where a long
        // one is cut at the cap (its first chain then starts on an outer tile edge, outside the cell); a polygon by
        // its bbox centre's (owner_point)
        let rep = if kind == LINE {
            parts
                .first()
                .and_then(|p| p.first())
                .and_then(|r| r.first())
                .copied()
        } else if kind == POINT || clipped {
            None
        } else {
            owner_point(kind, &parts, (x0, y0, x1, y1), tz)
        };
        feats.push(Built {
            id: id.to_owned(),
            kind,
            parts,
            clipped,
            tile: ti0,
            feat: fi0,
            rep,
            anchors,
        });
    }
    let have: BTreeSet<(i64, i64)> = tiles.iter().map(|t| (t.x, t.y)).collect();
    let n = 1i64 << tz;
    let within = |want: BTreeSet<(i64, i64)>, rings: i64| -> Vec<(i64, i64)> {
        want.into_iter()
            .filter(|&(x, y)| {
                x >= 0
                    && y >= 0
                    && x < n
                    && y < n
                    && !have.contains(&(x, y))
                    && (x - center.0).abs() <= rings
                    && (y - center.1).abs() <= rings
            })
            .collect()
    };
    Out {
        need: within(need.want, cap),
        beyond: within(lost, far),
        feats,
        partial,
        partial_ids,
    }
}

/// Each tile uses zoom, x and y coordinates in that order.
pub type Key = (u8, i64, i64);
pub type Body = (u8, i64, i64, Vec<u8>);
pub type Fetch<'a> = dyn FnMut(&[Key]) -> Result<Vec<Vec<u8>>, String> + 'a;

pub struct Request {
    pub spec: Spec,
    pub mvt_layer: String,
    pub cell: Key,
    pub tz: u8,
    pub cap: i64,
    /// 0: none. The ring a line cut at the cap is followed into while too few of its junctions are in the tiles read
    /// to say where its ranges lie (line_anchors): a motorway of 13 km between two exits has a junction at each end
    /// only, so a copy cut short at one of them took its fractions as they are, and its bridges stood where no road
    /// crosses (GitHub #1767: 30 m off, half over the road below). At most far more rounds.
    pub far: i64,
    pub max_rounds: usize,
    /// A release, theme and immutable archive identity. Leave empty to bypass sharing.
    pub cache_key: String,
}

#[derive(Default)]
pub struct Columns {
    pub ids: Vec<String>,
    pub kind: Vec<u8>,
    pub part_off: Vec<i64>,
    pub ring_off: Vec<i64>,
    pub coord_off: Vec<i64>,
    pub lonlat: Vec<[f64; 2]>,
    pub cx: Vec<f64>,
    pub cy: Vec<f64>,
    pub clipped: Vec<bool>,
    pub text: BTreeMap<String, Vec<String>>,
    pub float: BTreeMap<String, Vec<f32>>,
    pub boolean: BTreeMap<String, Vec<bool>>,
    pub rules: BTreeMap<String, Rule>,
    pub sources: BTreeMap<(String, String), i64>,
}

pub struct Output {
    /// what the features still need within the cap
    pub need: Vec<Key>,
    /// what the next round reads: need first, then past the cap (Request::far). Empty when done.
    pub(super) next: Vec<Key>,
    pub partial: usize,
    pub partial_ids: Vec<String>,
    pub rounds: usize,
    pub tiles: Vec<Key>,
    pub columns: Columns,
}

/// Keep decoded layers between rounds. Return the exact sequence of
/// neighbours so the owner can complete I/O outside the decoder.
#[derive(Default)]
pub(super) struct Session {
    tiles: Vec<Tile>,
    rounds: usize,
    /// rounds past the cap (Request::far)
    more: i64,
}

fn valid((z, x, y): Key) -> bool {
    z <= 31 && (0..(1i64 << z)).contains(&x) && (0..(1i64 << z)).contains(&y)
}

impl Request {
    pub fn decode(
        &self,
        tiles: Vec<Body>,
        mut fetch: Option<&mut Fetch<'_>>,
    ) -> Result<Output, String> {
        let mut session = Session::default();
        let mut next = tiles;
        loop {
            let out = self.advance(&mut session, next, fetch.is_some())?;
            if let Some(get) = fetch.as_deref_mut().filter(|_| out.more()) {
                let bodies = get(&out.next)?;
                next = out.follow(bodies)?;
            } else {
                return Ok(out);
            }
        }
    }

    pub(super) fn advance(
        &self,
        session: &mut Session,
        mut next: Vec<Body>,
        can_fetch: bool,
    ) -> Result<Output, String> {
        if self.cell.0 < self.tz {
            return Err("the cell's zoom is below the tiles'".into());
        }
        if !valid(self.cell)
            || next
                .iter()
                .any(|&(z, x, y, _)| z != self.tz || !valid((z, x, y)))
        {
            return Err("invalid map tile coordinates".into());
        }
        let sh = self.cell.0 - self.tz;
        let center = (self.cell.1 >> sh, self.cell.2 >> sh);
        let mut seen: BTreeSet<_> = session.tiles.iter().map(|t| (t.z, t.x, t.y)).collect();
        next.retain(|&(z, x, y, _)| seen.insert((z, x, y)));
        let added = decode_tiles(next, &self.mvt_layer, &self.cache_key)?;
        session.tiles.extend(added);
        session
            .tiles
            .sort_unstable_by_key(|t| ((t.x, t.y) != center, t.z, t.x, t.y));
        session.rounds += 1;
        let ts = &session.tiles;
        let out = build(ts, self.cell, self.tz, &self.spec, self.cap, self.far);
        let keys = |v: Vec<_>| -> Vec<Key> { v.into_iter().map(|(x, y)| (self.tz, x, y)).collect() };
        let need = keys(out.need);
        // (the lines within the cap first; then the ones whose ranges have no place yet, past it)
        let next = if !can_fetch {
            Vec::new()
        } else if !need.is_empty() && session.rounds < self.max_rounds {
            need.clone()
        } else if !out.beyond.is_empty() && session.more < self.far {
            session.more += 1;
            keys(out.beyond)
        } else {
            Vec::new()
        };
        let complete = next.is_empty();
        Ok(Output {
            need,
            next,
            partial: out.partial,
            partial_ids: out.partial_ids,
            rounds: session.rounds,
            tiles: ts.iter().map(|t| (t.z, t.x, t.y)).collect(),
            columns: if complete {
                columns(ts, out.feats, self.tz, &self.spec)
            } else {
                Columns::default()
            },
        })
    }
}

impl Output {
    pub(super) fn more(&self) -> bool {
        !self.next.is_empty()
    }

    pub(super) fn follow(self, bodies: Vec<Vec<u8>>) -> Result<Vec<Body>, String> {
        if bodies.len() != self.next.len() {
            return Err("fetch gave another number of tiles than asked".into());
        }
        Ok(self
            .next
            .into_iter()
            .zip(bodies)
            .map(|((z, x, y), b)| (z, x, y, b))
            .collect())
    }
}

pub const RULE_NAMES: [&str; 10] = [
    "surface",
    "width",
    "level",
    "subclass",
    "flags",
    "max_speed_kmh",
    "connectors",
    "oneway",
    "src_ways",
    "max_height_m",
];

fn columns(tiles: &[Tile], mut feats: Vec<Built>, tz: u8, spec: &Spec) -> Columns {
    // Filter routes once, before materializing coordinates or rule arrays.
    if spec.layer == "road_routes" {
        feats.retain(|b| {
            let lay = tiles[b.tile].lay().unwrap();
            let p = Props {
                lay,
                tags: &lay.feats[b.feat].tags,
            };
            let cls = p.s("class").unwrap_or_default();
            p.s("subtype").as_deref() == Some("road")
                && ROUTE_CLASSES.contains(&cls.as_str())
                && !routes_txt(&p).is_empty()
        });
    }
    let n = feats.len();
    let mut kinds = Vec::with_capacity(n);
    let mut part_off: Vec<i64> = vec![0];
    let mut ring_off: Vec<i64> = vec![0];
    let mut coord_off: Vec<i64> = vec![0];
    let mut ll = Vec::new();
    let mut cx = Vec::with_capacity(n);
    let mut cy = Vec::with_capacity(n);
    let mut clipped = Vec::with_capacity(n);
    let (mut np_, mut nr) = (0i64, 0i64);
    for b in &feats {
        kinds.push(b.kind);
        clipped.push(b.clipped);
        let (mut x0, mut y0, mut x1, mut y1) = (
            f64::INFINITY,
            f64::INFINITY,
            f64::NEG_INFINITY,
            f64::NEG_INFINITY,
        );
        for part in &b.parts {
            for (k, r) in part.iter().enumerate() {
                let start = ll.len();
                ll.extend(r.iter().map(|&p| lonlat(p, tz)));
                if b.kind == POLYGON {
                    if (k == 0) != (area2(&ll[start..]) > 0.) {
                        ll[start..].reverse();
                    }
                    if let Some(&f) = ll.get(start) {
                        ll.push(f);
                    }
                }
                for p in &ll[start..] {
                    x0 = x0.min(p[0]);
                    x1 = x1.max(p[0]);
                    y0 = y0.min(p[1]);
                    y1 = y1.max(p[1]);
                }
                let nc = ll.len() as i64;
                coord_off.push(nc);
            }
            nr += part.len() as i64;
            ring_off.push(nr);
        }
        np_ += b.parts.len() as i64;
        part_off.push(np_);
        match b.rep {
            Some(p) => {
                let q = lonlat(p, tz);
                cx.push(q[0]);
                cy.push(q[1]);
            }
            None => {
                cx.push((x0 + x1) / 2.0);
                cy.push((y0 + y1) / 2.0);
            }
        }
    }
    // attributes and rules
    let mut text: Vec<Vec<String>> = vec![Vec::with_capacity(n); spec.text.len()];
    let mut flt: Vec<Vec<f32>> = vec![Vec::with_capacity(n); spec.float.len()];
    let mut bln: Vec<Vec<bool>> = vec![Vec::with_capacity(n); spec.boolean.len()];
    let mut sources: BTreeMap<(String, String), i64> = BTreeMap::new();

    let mut rules: Vec<Rule> = RULE_NAMES
        .iter()
        .map(|r| {
            Rule::new(matches!(
                *r,
                "surface" | "subclass" | "flags" | "connectors" | "src_ways"
            ))
        })
        .collect();

    for (i, b) in feats.iter().enumerate() {
        let t = &tiles[b.tile];
        let l = t.lay().unwrap();
        let p = Props {
            lay: l,
            tags: &l.feats[b.feat].tags,
        };
        let srcs = p.json("sources");
        let src = src_of(&srcs, spec.src_own);
        let height = p.f("height");
        for (k, c) in spec.text.iter().enumerate() {
            text[k].push(text_col(&spec.layer, c, &p, src, &srcs, height).unwrap_or_default());
        }
        for (k, c) in spec.float.iter().enumerate() {
            flt[k].push(p.f(c).map(|v| v as f32).unwrap_or(f32::NAN));
        }
        for (k, c) in spec.boolean.iter().enumerate() {
            bln[k].push(p.b(c));
        }
        {
            if let Some(a) = srcs.as_array() {
                for s in a {
                    let ds = s.get("dataset").and_then(jstr).unwrap_or_default();
                    let lic = s.get("license").and_then(jstr).unwrap_or_default();
                    *sources.entry((ds, lic)).or_insert(0) += 1;
                }
            }
        }
        if !spec.road_rules {
            continue;
        }
        let anch = &b.anchors;
        for (r, (col, fieldn)) in [
            ("road_surface", "value"),
            ("width_rules", "value"),
            ("level_rules", "value"),
            ("subclass_rules", "value"),
        ]
        .iter()
        .enumerate()
        {
            if let Some(a) = p.json(col).as_array() {
                for x in a {
                    let b = match remap(anch, between(x)) {
                        Some(b) => b,
                        None => continue,
                    };
                    let v = x.get(*fieldn).unwrap_or(&J::Null);
                    if rules[r].is_text {
                        rules[r].push_t(i, jstr(v), b);
                    } else {
                        rules[r].push_f(i, jf(v), b);
                    }
                }
            }
        }
        for col in ["road_flags", "rail_flags"] {
            if let Some(a) = p.json(col).as_array() {
                for x in a {
                    let b = match remap(anch, between(x)) {
                        Some(b) => b,
                        None => continue,
                    };
                    if let Some(vals) = x.get("values").and_then(|v| v.as_array()) {
                        for f in vals {
                            rules[4].push_t(i, jstr(f), b);
                        }
                    }
                }
            }
        }
        if let Some(a) = p.json("speed_limits").as_array() {
            for x in a {
                let ms = x.get("max_speed");
                let v = ms.and_then(|m| m.get("value")).and_then(|v| v.as_f64());
                let u = ms
                    .and_then(|m| m.get("unit"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_lowercase();
                let uncond = matches!(x.get("when"), None | Some(J::Null));
                if let (Some(v), true) = (v, uncond) {
                    if let Some(b) = remap(anch, between(x)) {
                        rules[5].push_f(i, Some(v * if u == "mph" { MPH } else { 1.0 }), b);
                    }
                }
            }
        }
        if let Some(a) = p.json("connectors").as_array() {
            for x in a {
                let at = x.get("at").and_then(|v| v.as_f64());
                let cid = x.get("connector_id").and_then(jstr);
                let b = match remap(anch, at.map(|a| (a, a))) {
                    Some(b) => b,
                    None => continue,
                };
                rules[6].feat.push(i as i32);
                rules[6].text.push(cid.unwrap_or_default());
                let (s, e) = b.unwrap_or((0.0, 1.0));
                rules[6].start.push(s as f32);
                rules[6].end.push(e as f32);
            }
        }
        if let Some(a) = p.json("access_restrictions").as_array() {
            for x in a {
                if x.get("access_type").and_then(|v| v.as_str()) != Some("denied") {
                    continue;
                }
                if let Some(h) = height_limit(x) {
                    if let Some(b) = remap(anch, between(x)) {
                        rules[9].push_f(i, Some(h), b);
                    }
                    continue;
                }
                let w = x.get("when");
                let heading = w
                    .and_then(|w| w.get("heading"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                if heading != "forward" && heading != "backward" {
                    continue;
                }
                let g = |k: &str| w.and_then(|w| w.get(k));
                if truthy(g("during"))
                    || truthy(g("using"))
                    || truthy(g("recognized"))
                    || truthy(g("vehicle"))
                {
                    continue;
                }
                if let Some(J::Array(m)) = g("mode") {
                    if !m.is_empty()
                        && !m.iter().any(|v| {
                            matches!(v.as_str(), Some("motor_vehicle" | "vehicle" | "car"))
                        })
                    {
                        continue;
                    }
                }
                if let Some(b) = remap(anch, between(x)) {
                    rules[7].push_f(i, Some(if heading == "backward" { 1.0 } else { -1.0 }), b);
                }
            }
        }
        // the OpenStreetMap ways of the segment (overture.way_sources) and the one covering most of it
        let mut ways: Vec<(String, Option<(f64, f64)>)> = vec![];
        if let Some(a) = srcs.as_array() {
            for s in a {
                let rec = s.get("record_id").and_then(jstr).unwrap_or_default();
                let prop = s.get("property").and_then(|v| v.as_str()).unwrap_or("");
                if rec.starts_with('w') && prop.is_empty() {
                    if let Some(b) = remap(anch, between(s)) {
                        ways.push((rec, b));
                    }
                }
            }
        }
        if !ways.is_empty() {
            let span = |b: &Option<(f64, f64)>| b.map_or(1.0, |(s, e)| e - s);
            let mut best = 0;
            for k in 1..ways.len() {
                if span(&ways[k].1) > span(&ways[best].1) {
                    best = k;
                }
            }
            if let Some(ci) = spec.text.iter().position(|c| c == "src_record") {
                text[ci][i] = ways[best].0.clone();
            }
            if ways.len() > 1 {
                for (r, b) in &ways {
                    rules[8].push_t(i, Some(r.clone()), *b);
                }
            }
        }
    }

    Columns {
        ids: feats.into_iter().map(|b| b.id).collect(),
        kind: kinds,
        part_off,
        ring_off,
        coord_off,
        lonlat: ll,
        cx,
        cy,
        clipped,
        text: spec.text.iter().cloned().zip(text).collect(),
        float: spec.float.iter().cloned().zip(flt).collect(),
        boolean: spec.boolean.iter().cloned().zip(bln).collect(),
        rules: if spec.road_rules {
            RULE_NAMES
                .into_iter()
                .map(String::from)
                .zip(rules)
                .collect()
        } else {
            BTreeMap::new()
        },
        sources,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cache_accounts_for_capacity_and_reuses_a_concurrent_winner() {
        let mut cache = RawCache::default();
        let key = ("archive".to_string(), 14, 5, 7);
        let first = cache.remember(key.clone(), Arc::new(Vec::with_capacity(32)));
        let second = cache.remember(key, Arc::new(vec![0; 18]));
        assert!(Arc::ptr_eq(&first, &second));
        assert_eq!(cache.bytes, 39);
        for x in 0..MAX_ENTRIES {
            cache.remember(("a".to_string(), 14, x as i64, 0), Arc::new(Vec::new()));
        }
        assert_eq!(cache.tiles.len(), MAX_ENTRIES);
        assert_eq!(cache.bytes, MAX_ENTRIES);
    }

    #[test]
    fn malformed_fields_are_bounded_and_wrong_wire_types_are_ignored() {
        assert!(field(&[10, 5, 0], &mut 0).is_err());
        assert!(packed(&[128, 128, 128, 128, 16]).is_err());
        assert!(matches!(value(&[16, 0, 24, 0, 56, 1]), Ok(V::B(true))));
        assert!(decode_layer(&Arc::new(vec![26, 2, 10, 20]), "segment").is_err());
    }

    #[test]
    fn repeated_dictionary_values_are_parsed_only_when_used() {
        let mut layer = Layer {
            raw: Arc::new(vec![10, 3, 91, 49, 93]),
            keys: vec!["rules".into()],
            values: vec![(0, 5)],
            shared: HashMap::new(),
            feats: (0..17)
                .map(|_| RawFeat {
                    gtype: LINE,
                    geom: (0, 0),
                    tags: vec![0, 0],
                    id: None,
                })
                .collect(),
        };
        layer.index_repeated();
        assert!(layer.shared[&0].get().is_none());
        let props = Props {
            lay: &layer,
            tags: &layer.feats[0].tags,
        };
        assert_eq!(props.json("rules")[0], 1);
        assert!(matches!(props.json("rules"), Cow::Borrowed(_)));
        assert!(layer.shared[&0].get().is_some());
    }
}

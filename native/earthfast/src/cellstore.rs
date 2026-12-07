//! Unified map-cell layer storage (`BNMC` binary column codec and `.mpk` / `.mix` append shard packs; `server/mapdata.py`,
//! `BNGE_CELLSTORE`). Replaces both `mapdata/*.npz` (Python `zipfile` + deflate over UTF-32 `<U` strings and raw `f64`
//! `lonlat`) and `mapdata-mirror/*.bin` (uncompressed `.npy` packs): every array round-trips bit-for-bit with its name,
//! numpy dtype string and shape (including `0-d` scalars, `-0.0`, NaN bit patterns and inner NULs), while decoding with
//! the GIL released straight into writable NumPy buffers and optionally filling `en.local` in the same pass.

use std::collections::BTreeMap;
use std::ffi::c_int;
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use numpy::ndarray::{ArrayD, IxDyn};
use numpy::npyffi::{npy_intp, PY_ARRAY_API};
use numpy::{
    IntoPyArray, PyArrayDescr, PyArrayDescrMethods, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArray,
    PyUntypedArrayMethods,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

const MAGIC: &[u8; 4] = b"BNMC";
pub const FORMAT: u8 = 1;

pub const CODEC_RAW: u8 = 0;
pub const CODEC_ZSTD: u8 = 1;
pub const CODEC_LZ4: u8 = 2;

const FLAG_HAS_PROV: u16 = 1;
const FLAG_SKIP_RAW_CRC: u16 = 2;

const ENC_RAW: u8 = 0;
const ENC_BOOL_BITS: u8 = 1;
const ENC_U8_MED2D: u8 = 2;
const ENC_INT_DELTA: u8 = 3;
const ENC_INT_PLANES: u8 = 4;
const ENC_F32_PLANES: u8 = 5;
const ENC_F64_GRID: u8 = 6;
const ENC_F64_PLANES: u8 = 7;
const ENC_U_UUID16: u8 = 8;
const ENC_U_DICT: u8 = 9;
const ENC_U_POOL: u8 = 10;
const ENC_S_DICT: u8 = 11;
const ENC_F64_GRID2: u8 = 12;
const ENC_U8_ROW_UP: u8 = 13;

const GRID_Q: f64 = 1e7;
const MAX_RAW_BYTES: usize = 512 << 20;

const PACK_MAGIC: &[u8; 8] = b"BNGEMPK1";
const IDX_MAGIC: &[u8; 8] = b"BNGEMIX1";
const REC_MAGIC: &[u8; 4] = b"MREC";
const IDX_ENT_SIZE: usize = 40;
const REFRESH_MS: u128 = 20;

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);

// ---- deterministic slice-by-8 CRC32 & hashing --------------------------------------------------------------------

const CRC32_TABS: [[u32; 256]; 8] = {
    let mut tabs = [[0u32; 256]; 8];
    let mut i = 0;
    while i < 256 {
        let mut c = i as u32;
        let mut k = 0;
        while k < 8 {
            c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
            k += 1;
        }
        tabs[0][i] = c;
        i += 1;
    }
    let mut t = 1;
    while t < 8 {
        let mut j = 0;
        while j < 256 {
            let prev = tabs[t - 1][j];
            tabs[t][j] = tabs[0][(prev & 0xFF) as usize] ^ (prev >> 8);
            j += 1;
        }
        t += 1;
    }
    tabs
};

#[inline]
pub(crate) fn crc32(data: &[u8]) -> u32 {
    let mut c = 0xFFFF_FFFFu32;
    let mut it = data.chunks_exact(8);
    for blk in &mut it {
        let lo = u32::from_le_bytes([blk[0], blk[1], blk[2], blk[3]]) ^ c;
        let hi = u32::from_le_bytes([blk[4], blk[5], blk[6], blk[7]]);
        c = CRC32_TABS[7][(lo & 0xFF) as usize]
            ^ CRC32_TABS[6][((lo >> 8) & 0xFF) as usize]
            ^ CRC32_TABS[5][((lo >> 16) & 0xFF) as usize]
            ^ CRC32_TABS[4][(lo >> 24) as usize]
            ^ CRC32_TABS[3][(hi & 0xFF) as usize]
            ^ CRC32_TABS[2][((hi >> 8) & 0xFF) as usize]
            ^ CRC32_TABS[1][((hi >> 16) & 0xFF) as usize]
            ^ CRC32_TABS[0][(hi >> 24) as usize];
    }
    for &b in it.remainder() {
        c = CRC32_TABS[0][((c ^ b as u32) & 0xFF) as usize] ^ (c >> 8);
    }
    !c
}

#[inline]
fn fnv1a64(data: &[u8]) -> u64 {
    let mut h = 0xCBF2_9CE4_8422_2325u64;
    for &b in data {
        h ^= b as u64;
        h = h.wrapping_mul(0x0100_0000_01B3);
    }
    h
}

fn key_hash20(key: &[u8]) -> [u8; 20] {
    use blake2::{Blake2s256, Digest};
    let d = Blake2s256::digest(key);
    let mut out = [0u8; 20];
    out.copy_from_slice(&d[..20]);
    out
}

// ---- pure-Rust fast LZ4 block codec (for LZ4 vs zstd-1 evaluation, zero extra deps) -----------------------------

pub fn lz4_compress(input: &[u8]) -> Vec<u8> {
    const MIN_MATCH: usize = 4;
    const LAST_LITERALS: usize = 5;
    const MFLIMIT: usize = 12;
    const HASH_LOG: usize = 14;
    let n = input.len();
    let mut out = Vec::with_capacity(n + n / 255 + 16);
    if n < MFLIMIT + 1 {
        emit_lz4_seq(&mut out, input, 0, 0);
        return out;
    }
    let mut table = [0u32; 1 << HASH_LOG];
    let hash4 = |v: u32| -> usize { ((v.wrapping_mul(2_654_435_761)) >> (32 - HASH_LOG)) as usize };
    let read4 = |p: usize| -> u32 { u32::from_le_bytes(input[p..p + 4].try_into().unwrap()) };

    let mut anchor = 0usize;
    let mut ip = 0usize;
    table[hash4(read4(0))] = 0;
    ip += 1;
    let limit = n - MFLIMIT;
    let match_limit = n - LAST_LITERALS;

    while ip <= limit {
        let mut step = 1usize;
        let mut search_match_nb = 1usize << 6;
        let mut m_pos;
        loop {
            let h = hash4(read4(ip));
            m_pos = table[h] as usize;
            table[h] = ip as u32;
            if ip.saturating_sub(m_pos) <= 0xFFFF && read4(m_pos) == read4(ip) {
                break;
            }
            ip += step;
            if ip > limit {
                emit_lz4_seq(&mut out, &input[anchor..], 0, 0);
                return out;
            }
            search_match_nb += 1;
            step = search_match_nb >> 6;
        }
        while ip > anchor && m_pos > 0 && input[ip - 1] == input[m_pos - 1] {
            ip -= 1;
            m_pos -= 1;
        }
        let lit = &input[anchor..ip];
        let offset = (ip - m_pos) as u16;
        ip += MIN_MATCH;
        m_pos += MIN_MATCH;
        let m_start = ip;
        while ip < match_limit && input[ip] == input[m_pos] {
            ip += 1;
            m_pos += 1;
        }
        let match_len_minus4 = ip - m_start;
        emit_lz4_seq(&mut out, lit, offset, match_len_minus4 + MIN_MATCH);
        anchor = ip;
        if ip > limit {
            break;
        }
        table[hash4(read4(ip - 2))] = (ip - 2) as u32;
    }
    if anchor < n {
        emit_lz4_seq(&mut out, &input[anchor..], 0, 0);
    }
    out
}

#[inline]
fn emit_lz4_seq(out: &mut Vec<u8>, lit: &[u8], offset: u16, match_len: usize) {
    let ll = lit.len();
    let ml_tok = if match_len >= 4 { (match_len - 4).min(15) } else { 0 };
    let token = ((ll.min(15) as u8) << 4) | (ml_tok as u8);
    out.push(token);
    if ll >= 15 {
        let mut rem = ll - 15;
        while rem >= 255 {
            out.push(255);
            rem -= 255;
        }
        out.push(rem as u8);
    }
    out.extend_from_slice(lit);
    if match_len >= 4 {
        out.extend_from_slice(&offset.to_le_bytes());
        if match_len - 4 >= 15 {
            let mut rem = match_len - 4 - 15;
            while rem >= 255 {
                out.push(255);
                rem -= 255;
            }
            out.push(rem as u8);
        }
    }
}

pub fn lz4_decompress(src: &[u8], raw_len: usize) -> Result<Vec<u8>, String> {
    if raw_len == 0 {
        return if src.is_empty() { Ok(Vec::new()) } else { Err("lz4: non-empty frame for empty output".into()) };
    }
    let mut out = Vec::with_capacity(raw_len);
    let mut i = 0usize;
    let n = src.len();
    while i < n {
        let token = src[i];
        i += 1;
        let mut ll = (token >> 4) as usize;
        if ll == 15 {
            loop {
                let b = *src.get(i).ok_or("lz4: truncated literal length")? as usize;
                i += 1;
                ll = ll.checked_add(b).ok_or("lz4: literal overflow")?;
                if b != 255 {
                    break;
                }
            }
        }
        if i + ll > n || out.len() + ll > raw_len {
            return Err("lz4: literal out of bounds".into());
        }
        out.extend_from_slice(&src[i..i + ll]);
        i += ll;
        if i == n {
            break;
        }
        if i + 2 > n {
            return Err("lz4: truncated match offset".into());
        }
        let offset = u16::from_le_bytes([src[i], src[i + 1]]) as usize;
        i += 2;
        if offset == 0 || offset > out.len() {
            return Err("lz4: invalid match offset".into());
        }
        let mut ml = ((token & 0x0F) as usize) + 4;
        if (token & 0x0F) == 15 {
            loop {
                let b = *src.get(i).ok_or("lz4: truncated match length")? as usize;
                i += 1;
                ml = ml.checked_add(b).ok_or("lz4: match overflow")?;
                if b != 255 {
                    break;
                }
            }
        }
        if out.len() + ml > raw_len {
            return Err("lz4: match exceeds raw_len".into());
        }
        let start = out.len() - offset;
        if offset >= ml {
            out.extend_from_within(start..start + ml);
        } else {
            for k in 0..ml {
                let b = out[start + k];
                out.push(b);
            }
        }
    }
    if out.len() != raw_len {
        return Err(format!("lz4: decoded {} bytes, expected {raw_len}", out.len()));
    }
    Ok(out)
}

// ---- byte reader / writer & plane streams -----------------------------------------------------------------------

struct W(Vec<u8>);

impl W {
    fn u8(&mut self, v: u8) {
        self.0.push(v);
    }
    fn u16(&mut self, v: u16) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn u32(&mut self, v: u32) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn u64(&mut self, v: u64) {
        self.0.extend_from_slice(&v.to_le_bytes());
    }
    fn bytes(&mut self, b: &[u8]) {
        self.0.extend_from_slice(b);
    }
}

struct R<'a> {
    b: &'a [u8],
    i: usize,
}

impl<'a> R<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], String> {
        if n > self.b.len() - self.i {
            return Err("cellstore: truncated stream".into());
        }
        let s = &self.b[self.i..self.i + n];
        self.i += n;
        Ok(s)
    }
    fn u8(&mut self) -> Result<u8, String> {
        Ok(self.take(1)?[0])
    }
    fn u16(&mut self) -> Result<u16, String> {
        Ok(u16::from_le_bytes(self.take(2)?.try_into().unwrap()))
    }
    fn u32(&mut self) -> Result<u32, String> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn u64(&mut self) -> Result<u64, String> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
}

#[inline]
fn zigzag(v: i64) -> u64 {
    ((v << 1) ^ (v >> 63)) as u64
}

#[inline]
fn unzig(u: u64) -> i64 {
    ((u >> 1) as i64) ^ -((u & 1) as i64)
}

fn put_u64_planes(w: &mut W, vals: &[u64]) {
    let mx = vals.iter().copied().max().unwrap_or(0);
    let width: usize = if mx == 0 {
        0
    } else if mx < (1 << 8) {
        1
    } else if mx < (1 << 16) {
        2
    } else if mx < (1 << 32) {
        4
    } else {
        8
    };
    w.u32(vals.len() as u32);
    w.u8(width as u8);
    if width == 0 {
        return;
    }
    let base = w.0.len();
    let n = vals.len();
    w.0.resize(base + n * width, 0);
    let dst = &mut w.0[base..base + n * width];
    for (i, &v) in vals.iter().enumerate() {
        let le = v.to_le_bytes();
        for p in 0..width {
            dst[p * n + i] = le[p];
        }
    }
}

fn get_u64_planes(r: &mut R) -> Result<Vec<u64>, String> {
    let n = r.u32()? as usize;
    let width = r.u8()? as usize;
    if !matches!(width, 0 | 1 | 2 | 4 | 8) {
        return Err(format!("cellstore: bad plane width {width}"));
    }
    if width == 0 {
        return Ok(vec![0u64; n]);
    }
    let src = r.take(n.checked_mul(width).ok_or("cellstore: plane overflow")?)?;
    let mut out = vec![0u64; n];
    for p in 0..width {
        let plane = &src[p * n..(p + 1) * n];
        let sh = 8 * p;
        for (dst, &b) in out.iter_mut().zip(plane) {
            *dst |= (b as u64) << sh;
        }
    }
    Ok(out)
}

fn put_zig_planes(w: &mut W, vals: &[i64]) {
    let z: Vec<u64> = vals.iter().map(|&v| zigzag(v)).collect();
    put_u64_planes(w, &z);
}

fn get_zig_planes(r: &mut R) -> Result<Vec<i64>, String> {
    Ok(get_u64_planes(r)?.into_iter().map(unzig).collect())
}

// ---- raw / decoded column representations -----------------------------------------------------------------------

#[derive(Clone)]
pub struct RawArr {
    pub name: String,
    pub dtype: String,
    pub shape: Vec<u64>,
    pub data: Vec<u8>,
}

pub enum DecBuf {
    U8(Vec<u8>),
    Bool(Vec<bool>),
    I32(Vec<i32>),
    I64(Vec<i64>),
    F32(Vec<f32>),
    F64(Vec<f64>),
    Ucs4(Vec<u32>, usize),
    UUuid {
        n: usize,
        width: usize,
        bits: Vec<u8>,
        raw16: Vec<u8>,
    },
    UDict {
        width: usize,
        dict_cps: Vec<u32>,
        spans: Vec<(usize, usize)>,
        codes: Vec<u64>,
    },
    UPool {
        width: usize,
        lens: Vec<usize>,
        pool_cps: Vec<u32>,
    },
    SDict {
        width: usize,
        dict_bytes: Vec<u8>,
        spans: Vec<(usize, usize)>,
        codes: Vec<u64>,
    },
}

pub struct DecArr {
    pub name: String,
    pub dtype: String,
    pub shape: Vec<u64>,
    pub buf: DecBuf,
}

fn dtype_info(dt: &str) -> Option<(char, usize, bool)> {
    let b = dt.as_bytes();
    if b.len() < 3 {
        return None;
    }
    let order = b[0] as char;
    let kind = b[1] as char;
    let digits: String = dt[2..].chars().take_while(|c| c.is_ascii_digit()).collect();
    let n: usize = digits.parse().ok()?;
    let little = order == '<' || order == '|' || (order == '=' && cfg!(target_endian = "little"));
    match kind {
        'U' => Some(('U', n.checked_mul(4)?, little)),
        'i' | 'u' | 'f' | 'b' | 'S' | 'V' | 'c' | 'm' | 'M' => Some((kind, n, little)),
        _ => None,
    }
}

fn elem_count(shape: &[u64]) -> Option<usize> {
    let mut n = 1usize;
    for &d in shape {
        n = n.checked_mul(usize::try_from(d).ok()?)?;
    }
    Some(n)
}

#[inline]
fn row_ucs4_end(row_bytes: &[u8]) -> usize {
    let mut i = row_bytes.len();
    while i >= 8 {
        if u64::from_le_bytes(row_bytes[i - 8..i].try_into().unwrap()) != 0 {
            let hi = u32::from_le_bytes(row_bytes[i - 4..i].try_into().unwrap());
            return if hi != 0 { i / 4 } else { (i - 4) / 4 };
        }
        i -= 8;
    }
    if i >= 4 && u32::from_le_bytes(row_bytes[..4].try_into().unwrap()) != 0 {
        1
    } else {
        0
    }
}

#[inline]
fn is_uuid_row_bytes(row_bytes: &[u8], end_cp: usize) -> bool {
    if end_cp != 36 {
        return false;
    }
    for i in 0..36 {
        let c = u32::from_le_bytes(row_bytes[i * 4..i * 4 + 4].try_into().unwrap());
        let ok = if matches!(i, 8 | 13 | 18 | 23) {
            c == b'-' as u32
        } else {
            (c >= b'0' as u32 && c <= b'9' as u32) || (c >= b'a' as u32 && c <= b'f' as u32)
        };
        if !ok {
            return false;
        }
    }
    true
}

#[inline]
fn hex_nibble(c: u32) -> u8 {
    if c <= b'9' as u32 {
        (c - b'0' as u32) as u8
    } else {
        (c - b'a' as u32 + 10) as u8
    }
}

const HEX_CHARS: [u32; 16] = [
    b'0' as u32, b'1' as u32, b'2' as u32, b'3' as u32,
    b'4' as u32, b'5' as u32, b'6' as u32, b'7' as u32,
    b'8' as u32, b'9' as u32, b'a' as u32, b'b' as u32,
    b'c' as u32, b'd' as u32, b'e' as u32, b'f' as u32,
];

/// Open-addressed deterministic string deduplicator (no std RandomState).
fn dedup_slices<'a>(rows: &[&'a [u8]]) -> (Vec<&'a [u8]>, Vec<u64>) {
    let cap = (rows.len().saturating_mul(2)).next_power_of_two().max(16);
    let mask = cap - 1;
    let mut slots = vec![u32::MAX; cap];
    let mut hashes = vec![0u64; cap];
    let mut words: Vec<&'a [u8]> = Vec::new();
    let mut codes = Vec::with_capacity(rows.len());
    for &s in rows {
        let h = fnv1a64(s);
        let mut pos = (h as usize) & mask;
        let code = loop {
            let cur = slots[pos];
            if cur == u32::MAX {
                let id = words.len() as u32;
                words.push(s);
                slots[pos] = id;
                hashes[pos] = h;
                break id as u64;
            }
            if hashes[pos] == h && words[cur as usize] == s {
                break cur as u64;
            }
            pos = (pos + 1) & mask;
        };
        codes.push(code);
    }
    (words, codes)
}

fn encode_array(w: &mut W, a: &RawArr) -> Result<(), String> {
    if a.name.len() > u16::MAX as usize || a.dtype.len() > u8::MAX as usize || a.shape.len() > u8::MAX as usize {
        return Err(format!("cellstore: descriptor overflow on {}", a.name));
    }
    w.u16(a.name.len() as u16);
    w.bytes(a.name.as_bytes());
    w.u8(a.dtype.len() as u8);
    w.bytes(a.dtype.as_bytes());
    w.u8(a.shape.len() as u8);
    for &d in &a.shape {
        w.u64(d);
    }

    let Some((kind, item, little)) = dtype_info(&a.dtype) else {
        w.u8(ENC_RAW);
        w.u64(a.data.len() as u64);
        w.bytes(&a.data);
        return Ok(());
    };
    let n = elem_count(&a.shape).ok_or("cellstore: shape count overflow")?;
    if n.checked_mul(item) != Some(a.data.len()) {
        return Err(format!("cellstore: {} byte length {} != {n} * {item}", a.name, a.data.len()));
    }
    // Empty, scalar (0-d), big-endian, or very small arrays go verbatim so zstd/lz4 handles them with zero overhead.
    if !little || n == 0 || item == 0 || a.shape.is_empty() {
        w.u8(ENC_RAW);
        w.u64(a.data.len() as u64);
        w.bytes(&a.data);
        return Ok(());
    }

    match (kind, item) {
        ('b', 1) if n >= 16 && a.data.iter().all(|&b| b <= 1) => {
            w.u8(ENC_BOOL_BITS);
            let mut bits = vec![0u8; n.div_ceil(8)];
            for (i, &b) in a.data.iter().enumerate() {
                if b != 0 {
                    bits[i >> 3] |= 1 << (i & 7);
                }
            }
            w.bytes(&bits);
            Ok(())
        }
        ('u', 1) if a.shape.len() == 2 && a.shape[0] >= 4 && a.shape[1] >= 4 => {
            w.u8(ENC_U8_ROW_UP);
            let (rows, cols) = (a.shape[0] as usize, a.shape[1] as usize);
            let base = w.0.len();
            w.0.resize(base + n, 0);
            let dst = &mut w.0[base..base + n];
            let src = &a.data;
            dst[..cols].copy_from_slice(&src[..cols]);
            for r in 1..rows {
                let off = r * cols;
                let poff = (r - 1) * cols;
                let s_row = &src[off..off + cols];
                let p_row = &src[poff..poff + cols];
                let d_row = &mut dst[off..off + cols];
                for (d, (&s, &p)) in d_row.iter_mut().zip(s_row.iter().zip(p_row.iter())) {
                    *d = s.wrapping_sub(p);
                }
            }
            Ok(())
        }
        ('i' | 'u', 2 | 4 | 8) if n >= 8 => {
            let vals: Vec<i64> = a.data.chunks_exact(item).map(|c| {
                let mut buf = [0u8; 8];
                buf[..item].copy_from_slice(c);
                let u = u64::from_le_bytes(buf);
                if kind == 'i' && item < 8 {
                    let sh = 64 - 8 * item as u32;
                    ((u << sh) as i64) >> sh
                } else {
                    u as i64
                }
            }).collect();
            let mut max_raw = 0u64;
            let mut max_del = 0u64;
            let mut sum_raw_bits = 0usize;
            let mut sum_del_bits = 0usize;
            for i in 0..n {
                let zr = zigzag(vals[i]);
                max_raw |= zr;
                sum_raw_bits += (64 - zr.leading_zeros()) as usize;
                if i > 0 {
                    let zd = zigzag(vals[i].wrapping_sub(vals[i - 1]));
                    max_del |= zd;
                    sum_del_bits += (64 - zd.leading_zeros()) as usize;
                }
            }
            if max_del <= max_raw && sum_del_bits < sum_raw_bits * 7 / 8 {
                w.u8(ENC_INT_DELTA);
                w.u64(vals[0] as u64);
                let deltas: Vec<i64> = (1..n).map(|i| vals[i].wrapping_sub(vals[i - 1])).collect();
                put_zig_planes(w, &deltas);
            } else {
                w.u8(ENC_INT_PLANES);
                put_zig_planes(w, &vals);
            }
            Ok(())
        }
        ('f', 4) if n >= 8 => {
            w.u8(ENC_F32_PLANES);
            let base = w.0.len();
            w.0.resize(base + 4 * n, 0);
            let dst = &mut w.0[base..base + 4 * n];
            for (i, c) in a.data.chunks_exact(4).enumerate() {
                dst[i] = c[0];
                dst[n + i] = c[1];
                dst[2 * n + i] = c[2];
                dst[3 * n + i] = c[3];
            }
            Ok(())
        }
        ('f', 8) if n >= 8 => {
            let stride = if a.shape.len() == 2 && a.shape[1] == 2 && n % 2 == 0 { 2usize } else { 1usize };
            let mut q = vec![0i64; n];
            let mut is_exc = vec![false; n];
            let mut on_grid = 0usize;
            for (i, c) in a.data.chunks_exact(8).enumerate() {
                let x = f64::from_le_bytes(c.try_into().unwrap());
                let r = (x * GRID_Q).round();
                let qi = if r.is_finite() && r.abs() < 4.0e18 { r as i64 } else { 0 };
                if ((qi as f64) / GRID_Q).to_bits() == x.to_bits() {
                    q[i] = qi;
                    on_grid += 1;
                } else {
                    is_exc[i] = true;
                }
            }
            if on_grid * 2 >= n {
                w.u8(ENC_F64_GRID2);
                let mut exc_idx = Vec::new();
                let mut exc_bits = Vec::new();
                let mut prev_exc_idx = 0i64;
                for (i, c) in a.data.chunks_exact(8).enumerate() {
                    if is_exc[i] {
                        exc_idx.push(i as i64 - prev_exc_idx);
                        prev_exc_idx = i as i64;
                        exc_bits.push(u64::from_le_bytes(c.try_into().unwrap()));
                    }
                }
                let mut starts = [0i64; 2];
                for c in 0..stride {
                    starts[c] = (c..n).step_by(stride).find(|&i| !is_exc[i]).map_or(0, |i| q[i]);
                }
                let mut order2_mask = 0u8;
                let mut chan_ds: Vec<Vec<i64>> = Vec::with_capacity(stride);
                for (c, &st) in starts.iter().take(stride).enumerate() {
                    let m = n / stride;
                    let mut d1 = Vec::with_capacity(m);
                    let mut d2 = Vec::with_capacity(m);
                    let (mut p1, mut p2) = (st, st);
                    let (mut cost1, mut cost2) = (0u128, 0u128);
                    let mut seen_k = 0usize;
                    for i in (c..n).step_by(stride) {
                        if is_exc[i] {
                            d1.push(0);
                            d2.push(0);
                        } else {
                            let cur = q[i];
                            let v1 = cur.wrapping_sub(p1);
                            let pred2 = if seen_k >= 2 { p1.wrapping_add(p1.wrapping_sub(p2)) } else { p1 };
                            let v2 = cur.wrapping_sub(pred2);
                            d1.push(v1);
                            d2.push(v2);
                            cost1 += zigzag(v1) as u128;
                            cost2 += zigzag(v2) as u128;
                            p2 = p1;
                            p1 = cur;
                            seen_k += 1;
                        }
                    }
                    if seen_k >= 4 && cost2 * 100 < cost1 * 97 {
                        order2_mask |= 1 << c;
                        chan_ds.push(d2);
                    } else {
                        chan_ds.push(d1);
                    }
                }
                w.u8((stride as u8) | (order2_mask << 4));
                for &st in starts.iter().take(stride) {
                    w.u64(st as u64);
                }
                for ds in &chan_ds {
                    put_zig_planes(w, ds);
                }
                w.u32(exc_bits.len() as u32);
                if !exc_bits.is_empty() {
                    put_zig_planes(w, &exc_idx);
                    let m = exc_bits.len();
                    let base = w.0.len();
                    w.0.resize(base + 8 * m, 0);
                    let dst = &mut w.0[base..base + 8 * m];
                    for (j, &bits) in exc_bits.iter().enumerate() {
                        let le = bits.to_le_bytes();
                        for p in 0..8 {
                            dst[p * m + j] = le[p];
                        }
                    }
                }
            } else {
                w.u8(ENC_F64_PLANES);
                let base = w.0.len();
                w.0.resize(base + 8 * n, 0);
                let dst = &mut w.0[base..base + 8 * n];
                for (i, c) in a.data.chunks_exact(8).enumerate() {
                    for p in 0..8 {
                        dst[p * n + i] = c[p];
                    }
                }
            }
            Ok(())
        }
        ('U', _) => {
            let width = item / 4;
            let mut ends = Vec::with_capacity(n);
            let mut valid_utf8 = true;
            let mut all_uuid_or_empty = width >= 36 && n >= 4;
            let mut non_empty = 0usize;
            let mut utf8_est = 0usize;
            for row_b in a.data.chunks_exact(item) {
                let end = row_ucs4_end(row_b);
                ends.push(end);
                if end > 0 {
                    non_empty += 1;
                    utf8_est += end;
                    if all_uuid_or_empty && !is_uuid_row_bytes(row_b, end) {
                        all_uuid_or_empty = false;
                    }
                    for k in 0..end {
                        let c = u32::from_le_bytes(row_b[k * 4..k * 4 + 4].try_into().unwrap());
                        if char::from_u32(c).is_none() {
                            valid_utf8 = false;
                            break;
                        }
                    }
                    if !valid_utf8 {
                        break;
                    }
                }
            }
            if !valid_utf8 {
                w.u8(ENC_INT_PLANES);
                let z: Vec<i64> = a
                    .data
                    .chunks_exact(4)
                    .map(|c| u32::from_le_bytes(c.try_into().unwrap()) as i64)
                    .collect();
                put_zig_planes(w, &z);
                return Ok(());
            }
            if all_uuid_or_empty && non_empty > 0 {
                w.u8(ENC_U_UUID16);
                w.u32(width as u32);
                let mut bits = vec![0u8; n.div_ceil(8)];
                let mut raw16 = Vec::with_capacity(non_empty * 16);
                let mut prev = [0u8; 16];
                for (i, row_b) in a.data.chunks_exact(item).enumerate() {
                    if ends[i] == 0 {
                        continue;
                    }
                    bits[i >> 3] |= 1 << (i & 7);
                    let mut cur = [0u8; 16];
                    let mut k = 0usize;
                    let mut j = 0usize;
                    while k < 16 {
                        if matches!(j, 8 | 13 | 18 | 23) {
                            j += 1;
                        }
                        let hi = u32::from_le_bytes(row_b[j * 4..j * 4 + 4].try_into().unwrap());
                        let lo = u32::from_le_bytes(row_b[(j + 1) * 4..(j + 1) * 4 + 4].try_into().unwrap());
                        cur[k] = (hex_nibble(hi) << 4) | hex_nibble(lo);
                        j += 2;
                        k += 1;
                    }
                    for p in 0..16 {
                        raw16.push(cur[p].wrapping_sub(prev[p]));
                    }
                    prev = cur;
                }
                w.bytes(&bits);
                w.u32(non_empty as u32);
                w.bytes(&raw16);
                return Ok(());
            }
            let mut pool = Vec::with_capacity(utf8_est);
            let mut spans = Vec::with_capacity(n);
            let mut buf = [0u8; 4];
            for (i, row_b) in a.data.chunks_exact(item).enumerate() {
                let st = pool.len();
                for k in 0..ends[i] {
                    let c = u32::from_le_bytes(row_b[k * 4..k * 4 + 4].try_into().unwrap());
                    let s = unsafe { char::from_u32_unchecked(c) }.encode_utf8(&mut buf);
                    pool.extend_from_slice(s.as_bytes());
                }
                spans.push((st, pool.len()));
            }
            let slices: Vec<&[u8]> = spans.iter().map(|&(s, e)| &pool[s..e]).collect();
            let (words, codes) = dedup_slices(&slices);
            if words.len() <= n * 3 / 4 {
                w.u8(ENC_U_DICT);
                w.u32(width as u32);
                let lens: Vec<u64> = words.iter().map(|s| s.len() as u64).collect();
                put_u64_planes(w, &lens);
                let dict_bytes: usize = words.iter().map(|s| s.len()).sum();
                w.u32(dict_bytes as u32);
                for s in &words {
                    w.bytes(s);
                }
                put_u64_planes(w, &codes);
            } else {
                w.u8(ENC_U_POOL);
                w.u32(width as u32);
                let lens: Vec<u64> = slices.iter().map(|s| s.len() as u64).collect();
                put_u64_planes(w, &lens);
                w.u32(pool.len() as u32);
                w.bytes(&pool);
            }
            Ok(())
        }
        ('S', _) => {
            w.u8(ENC_S_DICT);
            w.u32(item as u32);
            let slices: Vec<&[u8]> = a.data.chunks_exact(item).map(|row| {
                let end = row.iter().rposition(|&b| b != 0).map_or(0, |p| p + 1);
                &row[..end]
            }).collect();
            let (words, codes) = dedup_slices(&slices);
            let lens: Vec<u64> = words.iter().map(|s| s.len() as u64).collect();
            put_u64_planes(w, &lens);
            let dict_bytes: usize = words.iter().map(|s| s.len()).sum();
            w.u32(dict_bytes as u32);
            for s in &words {
                w.bytes(s);
            }
            put_u64_planes(w, &codes);
            Ok(())
        }
        _ => {
            w.u8(ENC_RAW);
            w.u64(a.data.len() as u64);
            w.bytes(&a.data);
            Ok(())
        }
    }
}

fn decode_array(r: &mut R) -> Result<DecArr, String> {
    let nlen = r.u16()? as usize;
    let name = String::from_utf8(r.take(nlen)?.to_vec()).map_err(|e| e.to_string())?;
    let dlen = r.u8()? as usize;
    let dtype = String::from_utf8(r.take(dlen)?.to_vec()).map_err(|e| e.to_string())?;
    let ndim = r.u8()? as usize;
    let mut shape = Vec::with_capacity(ndim);
    for _ in 0..ndim {
        shape.push(r.u64()?);
    }
    let enc = r.u8()?;
    let n = elem_count(&shape).ok_or("cellstore: bad decoded shape")?;
    let (kind, item, _) = dtype_info(&dtype).unwrap_or(('V', 0, true));

    let buf = match enc {
        ENC_RAW => {
            let blen = usize::try_from(r.u64()?).map_err(|_| "cellstore: raw array too large")?;
            let raw = r.take(blen)?;
            match (kind, item) {
                ('U', _) if item > 0 && blen == n.saturating_mul(item) => {
                    let cps = raw.chunks_exact(4).map(|c| u32::from_le_bytes(c.try_into().unwrap())).collect();
                    DecBuf::Ucs4(cps, item / 4)
                }
                ('b', 1) if blen == n && raw.iter().all(|&b| b <= 1) => {
                    DecBuf::Bool(raw.iter().map(|&b| b != 0).collect())
                }
                ('f', 8) if blen == n.saturating_mul(8) => {
                    DecBuf::F64(raw.chunks_exact(8).map(|c| f64::from_le_bytes(c.try_into().unwrap())).collect())
                }
                ('f', 4) if blen == n.saturating_mul(4) => {
                    DecBuf::F32(raw.chunks_exact(4).map(|c| f32::from_le_bytes(c.try_into().unwrap())).collect())
                }
                ('i', 8) if blen == n.saturating_mul(8) => {
                    DecBuf::I64(raw.chunks_exact(8).map(|c| i64::from_le_bytes(c.try_into().unwrap())).collect())
                }
                ('i', 4) if blen == n.saturating_mul(4) => {
                    DecBuf::I32(raw.chunks_exact(4).map(|c| i32::from_le_bytes(c.try_into().unwrap())).collect())
                }
                _ => DecBuf::U8(raw.to_vec()),
            }
        }
        ENC_BOOL_BITS => {
            let bits = r.take(n.div_ceil(8))?;
            let mut out = Vec::with_capacity(n);
            for i in 0..n {
                out.push(((bits[i >> 3] >> (i & 7)) & 1) != 0);
            }
            DecBuf::Bool(out)
        }
        ENC_U8_ROW_UP => {
            if shape.len() != 2 {
                return Err("cellstore: ROW_UP requires 2-D shape".into());
            }
            let (rows, cols) = (shape[0] as usize, shape[1] as usize);
            let res = r.take(n)?;
            let mut out = vec![0u8; n];
            if rows > 0 && cols > 0 {
                out[..cols].copy_from_slice(&res[..cols]);
                for r_idx in 1..rows {
                    let off = r_idx * cols;
                    let (head, tail) = out.split_at_mut(off);
                    let prev = &head[off - cols..off];
                    let cur = &mut tail[..cols];
                    let rr = &res[off..off + cols];
                    for (d, (&p, &v)) in cur.iter_mut().zip(prev.iter().zip(rr.iter())) {
                        *d = p.wrapping_add(v);
                    }
                }
            }
            DecBuf::U8(out)
        }
        ENC_U8_MED2D => {
            if shape.len() != 2 {
                return Err("cellstore: MED2D requires 2-D shape".into());
            }
            let (rows, cols) = (shape[0] as usize, shape[1] as usize);
            let res = r.take(n)?;
            let mut out = vec![0u8; n];
            out[0] = res[0];
            for c in 1..cols {
                out[c] = out[c - 1].wrapping_add(res[c]);
            }
            for r_idx in 1..rows {
                let off = r_idx * cols;
                let poff = (r_idx - 1) * cols;
                out[off] = out[poff].wrapping_add(res[off]);
                for c in 1..cols {
                    let left = out[off + c - 1];
                    let up = out[poff + c];
                    let diag = out[poff + c - 1];
                    let (lo, hi) = if left < up { (left, up) } else { (up, left) };
                    let pred = if diag >= hi {
                        lo
                    } else if diag <= lo {
                        hi
                    } else {
                        (left as i16 + up as i16 - diag as i16) as u8
                    };
                    out[off + c] = pred.wrapping_add(res[off + c]);
                }
            }
            DecBuf::U8(out)
        }
        ENC_INT_DELTA | ENC_INT_PLANES => {
            let vals: Vec<i64> = if enc == ENC_INT_DELTA {
                let first = r.u64()? as i64;
                let deltas = get_zig_planes(r)?;
                if deltas.len() + 1 != n {
                    return Err("cellstore: int delta length mismatch".into());
                }
                let mut v = Vec::with_capacity(n);
                let mut cur = first;
                v.push(cur);
                for d in deltas {
                    cur = cur.wrapping_add(d);
                    v.push(cur);
                }
                v
            } else {
                get_zig_planes(r)?
            };
            if kind == 'U' {
                let width = item / 4;
                if vals.len() != n.saturating_mul(width) {
                    return Err("cellstore: UCS4 int fallback length mismatch".into());
                }
                DecBuf::Ucs4(vals.into_iter().map(|v| v as u32).collect(), width)
            } else {
                if vals.len() != n {
                    return Err("cellstore: int plane length mismatch".into());
                }
                match (kind, item) {
                    ('i', 8) => DecBuf::I64(vals),
                    ('i', 4) => DecBuf::I32(vals.into_iter().map(|v| v as i32).collect()),
                    _ => {
                        let mut raw = Vec::with_capacity(n * item);
                        for v in vals {
                            raw.extend_from_slice(&v.to_le_bytes()[..item]);
                        }
                        DecBuf::U8(raw)
                    }
                }
            }
        }
        ENC_F32_PLANES => {
            let p = r.take(n.checked_mul(4).ok_or("cellstore: f32 overflow")?)?;
            let out: Vec<f32> = (0..n)
                .map(|i| f32::from_le_bytes([p[i], p[n + i], p[2 * n + i], p[3 * n + i]]))
                .collect();
            DecBuf::F32(out)
        }
        ENC_F64_GRID | ENC_F64_GRID2 => {
            let hdr = r.u8()?;
            let stride = (hdr & 0x0F) as usize;
            let order2_mask = if enc == ENC_F64_GRID2 { hdr >> 4 } else { 0 };
            if !matches!(stride, 1 | 2) || n % stride != 0 {
                return Err("cellstore: bad f64 grid stride".into());
            }
            let mut starts = [0i64; 2];
            for s in starts.iter_mut().take(stride) {
                *s = r.u64()? as i64;
            }
            let mut ch_ds = Vec::with_capacity(stride);
            for _ in 0..stride {
                let ds = get_zig_planes(r)?;
                if ds.len() != n / stride {
                    return Err("cellstore: f64 grid delta count mismatch".into());
                }
                ch_ds.push(ds);
            }
            let n_exc = r.u32()? as usize;
            let mut exc_pos: Vec<usize> = Vec::new();
            let mut exc_vals: Vec<f64> = Vec::new();
            let mut is_exc = if n_exc > 0 && enc == ENC_F64_GRID2 { vec![false; n] } else { Vec::new() };
            if n_exc > 0 {
                let exc_idx = get_zig_planes(r)?;
                let planes = r.take(n_exc.checked_mul(8).ok_or("cellstore: grid exc overflow")?)?;
                if exc_idx.len() != n_exc {
                    return Err("cellstore: grid exc index mismatch".into());
                }
                exc_pos.reserve(n_exc);
                exc_vals.reserve(n_exc);
                let mut pos = 0i64;
                for (j, d) in exc_idx.into_iter().enumerate() {
                    pos = pos.wrapping_add(d);
                    if pos < 0 || pos as usize >= n {
                        return Err("cellstore: grid exc out of bounds".into());
                    }
                    let pu = pos as usize;
                    if !is_exc.is_empty() {
                        is_exc[pu] = true;
                    }
                    exc_pos.push(pu);
                    exc_vals.push(f64::from_le_bytes([
                        planes[j],
                        planes[n_exc + j],
                        planes[2 * n_exc + j],
                        planes[3 * n_exc + j],
                        planes[4 * n_exc + j],
                        planes[5 * n_exc + j],
                        planes[6 * n_exc + j],
                        planes[7 * n_exc + j],
                    ]));
                }
            }
            let mut out = vec![0f64; n];
            for (c, (&st, ds)) in starts.iter().take(stride).zip(ch_ds.into_iter()).enumerate() {
                let use_o2 = (order2_mask & (1 << c)) != 0;
                if enc == ENC_F64_GRID {
                    let mut cur = st;
                    for (k, d) in ds.into_iter().enumerate() {
                        cur = cur.wrapping_add(d);
                        out[c + k * stride] = (cur as f64) / GRID_Q;
                    }
                } else if !use_o2 {
                    let mut cur = st;
                    for (k, d) in ds.into_iter().enumerate() {
                        cur = cur.wrapping_add(d);
                        out[c + k * stride] = (cur as f64) / GRID_Q;
                    }
                } else {
                    let (mut p1, mut p2) = (st, st);
                    let mut seen_k = 0usize;
                    for (k, d) in ds.into_iter().enumerate() {
                        let idx = c + k * stride;
                        if !is_exc.is_empty() && is_exc[idx] {
                            continue;
                        }
                        let pred = if seen_k >= 2 { p1.wrapping_add(p1.wrapping_sub(p2)) } else { p1 };
                        let cur = pred.wrapping_add(d);
                        out[idx] = (cur as f64) / GRID_Q;
                        p2 = p1;
                        p1 = cur;
                        seen_k += 1;
                    }
                }
            }
            for (pu, val) in exc_pos.into_iter().zip(exc_vals.into_iter()) {
                out[pu] = val;
            }
            DecBuf::F64(out)
        }
        ENC_F64_PLANES => {
            let p = r.take(n.checked_mul(8).ok_or("cellstore: f64 overflow")?)?;
            let out: Vec<f64> = (0..n)
                .map(|i| {
                    f64::from_le_bytes([
                        p[i],
                        p[n + i],
                        p[2 * n + i],
                        p[3 * n + i],
                        p[4 * n + i],
                        p[5 * n + i],
                        p[6 * n + i],
                        p[7 * n + i],
                    ])
                })
                .collect();
            DecBuf::F64(out)
        }
        ENC_U_UUID16 => {
            let width = r.u32()? as usize;
            if width < 36 {
                return Err("cellstore: UUID width < 36".into());
            }
            let _ = n.checked_mul(width).ok_or("cellstore: UUID alloc overflow")?;
            let bits = r.take(n.div_ceil(8))?.to_vec();
            let non_empty = r.u32()? as usize;
            let raw16 = r.take(non_empty.checked_mul(16).ok_or("cellstore: UUID overflow")?)?.to_vec();
            let mut cnt = 0usize;
            for i in 0..n {
                if ((bits[i >> 3] >> (i & 7)) & 1) != 0 {
                    cnt += 1;
                }
            }
            if cnt != non_empty {
                return Err("cellstore: UUID bitmap count mismatch".into());
            }
            DecBuf::UUuid { n, width, bits, raw16 }
        }
        ENC_U_DICT => {
            let width = r.u32()? as usize;
            let _ = n.checked_mul(width).ok_or("cellstore: text alloc overflow")?;
            let lens = get_u64_planes(r)?;
            let dict_len = r.u32()? as usize;
            let dict_utf8 = r.take(dict_len)?;
            let codes = get_u64_planes(r)?;
            if codes.len() != n {
                return Err("cellstore: text dict code count mismatch".into());
            }
            let mut dict_cps = Vec::with_capacity(dict_len);
            let mut spans = Vec::with_capacity(lens.len());
            let mut at = 0usize;
            for &l in &lens {
                let l = l as usize;
                let s = std::str::from_utf8(dict_utf8.get(at..at + l).ok_or("cellstore: bad dict span")?)
                    .map_err(|e| e.to_string())?;
                at += l;
                let st = dict_cps.len();
                dict_cps.extend(s.chars().map(|c| c as u32));
                let clen = dict_cps.len() - st;
                if clen > width {
                    return Err("cellstore: text dict entry wider than dtype".into());
                }
                spans.push((st, clen));
            }
            let n_words = spans.len() as u64;
            if codes.iter().any(|&c| c >= n_words) {
                return Err("cellstore: text code out of range".into());
            }
            DecBuf::UDict { width, dict_cps, spans, codes }
        }
        ENC_U_POOL => {
            let width = r.u32()? as usize;
            let _ = n.checked_mul(width).ok_or("cellstore: text pool alloc overflow")?;
            let lens_u64 = get_u64_planes(r)?;
            if lens_u64.len() != n {
                return Err("cellstore: text pool length count mismatch".into());
            }
            let pool_len = r.u32()? as usize;
            let pool = r.take(pool_len)?;
            let mut pool_cps = Vec::with_capacity(pool_len);
            let mut lens = Vec::with_capacity(n);
            let mut at = 0usize;
            for &l in &lens_u64 {
                let l = l as usize;
                if l == 0 {
                    lens.push(0);
                    continue;
                }
                let s = std::str::from_utf8(pool.get(at..at + l).ok_or("cellstore: bad text pool span")?)
                    .map_err(|e| e.to_string())?;
                at += l;
                let st = pool_cps.len();
                pool_cps.extend(s.chars().map(|c| c as u32));
                let clen = pool_cps.len() - st;
                if clen > width {
                    return Err("cellstore: text pool entry wider than dtype".into());
                }
                lens.push(clen);
            }
            DecBuf::UPool { width, lens, pool_cps }
        }
        ENC_S_DICT => {
            let width = r.u32()? as usize;
            let _ = n.checked_mul(width).ok_or("cellstore: byte-string alloc overflow")?;
            let lens = get_u64_planes(r)?;
            let dict_len = r.u32()? as usize;
            let dict_bytes = r.take(dict_len)?.to_vec();
            let codes = get_u64_planes(r)?;
            if codes.len() != n {
                return Err("cellstore: byte-string dict code mismatch".into());
            }
            let mut spans = Vec::with_capacity(lens.len());
            let mut at = 0usize;
            for &l in &lens {
                let l = l as usize;
                if at + l > dict_len || l > width {
                    return Err("cellstore: bad byte-string dict span".into());
                }
                spans.push((at, l));
                at += l;
            }
            let n_words = spans.len() as u64;
            if codes.iter().any(|&c| c >= n_words) {
                return Err("cellstore: byte-string code out of range".into());
            }
            DecBuf::SDict { width, dict_bytes, spans, codes }
        }
        _ => return Err(format!("cellstore: unknown column encoding {enc}")),
    };
    Ok(DecArr { name, dtype, shape, buf })
}

fn extract_prov_utf8(a: &RawArr) -> Option<Vec<u8>> {
    let (kind, item, true) = dtype_info(&a.dtype)? else { return None };
    if kind != 'U' || !a.shape.is_empty() || a.data.len() != item {
        return None;
    }
    let cps: Vec<u32> = a.data.chunks_exact(4).map(|c| u32::from_le_bytes(c.try_into().unwrap())).collect();
    let end = cps.iter().rposition(|&c| c != 0).map_or(0, |p| p + 1);
    let mut out = String::with_capacity(end);
    for &c in &cps[..end] {
        out.push(char::from_u32(c)?);
    }
    Some(out.into_bytes())
}

// ---- BNMC frame encode / decode ---------------------------------------------------------------------------------

pub fn encode_bnmc(mut arrs: Vec<RawArr>, level: i32, codec: u8) -> Result<Vec<u8>, String> {
    if arrs.len() > u16::MAX as usize {
        return Err("cellstore: too many arrays".into());
    }
    arrs.sort_by(|a, b| a.name.cmp(&b.name));
    let prov = arrs.iter().find(|a| a.name == "provenance").and_then(extract_prov_utf8);

    let mut inner = W(Vec::new());
    for a in &arrs {
        encode_array(&mut inner, a)?;
    }
    let raw = inner.0;
    if raw.len() > u32::MAX as usize {
        return Err("cellstore: inner stream exceeds 4 GiB".into());
    }
    let (actual_codec, body) = match codec {
        CODEC_RAW => (CODEC_RAW, raw.clone()),
        CODEC_ZSTD => {
            let mut c = zstd::bulk::Compressor::new(level).map_err(|e| format!("zstd: {e}"))?;
            c.set_parameter(zstd::zstd_safe::CParameter::ChecksumFlag(true)).map_err(|e| format!("zstd: {e}"))?;
            let z = c.compress(&raw).map_err(|e| format!("zstd: {e}"))?;
            if z.len() < raw.len() { (CODEC_ZSTD, z) } else { (CODEC_RAW, raw.clone()) }
        }
        CODEC_LZ4 => {
            let z = lz4_compress(&raw);
            if z.len() < raw.len() { (CODEC_LZ4, z) } else { (CODEC_RAW, raw.clone()) }
        }
        _ => return Err(format!("cellstore: unknown outer codec {codec}")),
    };
    // CODEC_ZSTD frames carry zstd's own XXH64 ChecksumFlag(true), so skip redundant software CRC32 over raw.
    let (sum, crc_flag) = if actual_codec == CODEC_ZSTD {
        (0u32, FLAG_SKIP_RAW_CRC)
    } else {
        (crc32(&raw), 0u16)
    };

    let flags = (if prov.is_some() { FLAG_HAS_PROV } else { 0 }) | crc_flag;
    let extra = prov.as_ref().map_or(0, |p| 4 + p.len());
    let mut out = Vec::with_capacity(18 + extra + body.len());
    out.extend_from_slice(MAGIC);
    out.push(FORMAT);
    out.push(actual_codec);
    out.extend_from_slice(&flags.to_le_bytes());
    out.extend_from_slice(&(arrs.len() as u16).to_le_bytes());
    out.extend_from_slice(&(raw.len() as u32).to_le_bytes());
    out.extend_from_slice(&sum.to_le_bytes());
    if let Some(p) = &prov {
        out.extend_from_slice(&(p.len() as u32).to_le_bytes());
        out.extend_from_slice(p);
    }
    out.extend_from_slice(&body);
    Ok(out)
}

pub fn provenance_bnmc(data: &[u8]) -> Result<Option<String>, String> {
    if data.len() < 18 || &data[..4] != MAGIC || data[4] != FORMAT {
        return Err("cellstore: bad BNMC header".into());
    }
    let flags = u16::from_le_bytes([data[6], data[7]]);
    if flags & FLAG_HAS_PROV == 0 {
        return Ok(None);
    }
    if data.len() < 22 {
        return Err("cellstore: truncated provenance length".into());
    }
    let plen = u32::from_le_bytes(data[18..22].try_into().unwrap()) as usize;
    let s = data.get(22..22 + plen).ok_or("cellstore: truncated provenance payload")?;
    String::from_utf8(s.to_vec()).map(Some).map_err(|e| e.to_string())
}

pub fn decode_bnmc(data: &[u8], frame: Option<([f64; 3], [[f64; 3]; 3])>) -> Result<Vec<DecArr>, String> {
    if data.len() < 18 || &data[..4] != MAGIC || data[4] != FORMAT {
        return Err("cellstore: not a BNMC v1 record".into());
    }
    let codec = data[5];
    let flags = u16::from_le_bytes([data[6], data[7]]);
    let num_arrays = u16::from_le_bytes([data[8], data[9]]) as usize;
    let raw_len = u32::from_le_bytes(data[10..14].try_into().unwrap()) as usize;
    let want_crc = u32::from_le_bytes(data[14..18].try_into().unwrap());
    if raw_len > MAX_RAW_BYTES {
        return Err("cellstore: BNMC raw payload exceeds cap".into());
    }
    let mut body_at = 18usize;
    if flags & FLAG_HAS_PROV != 0 {
        if data.len() < 22 {
            return Err("cellstore: truncated provenance header".into());
        }
        let plen = u32::from_le_bytes(data[18..22].try_into().unwrap()) as usize;
        body_at = 22usize.checked_add(plen).ok_or("cellstore: provenance overflow")?;
        if body_at > data.len() {
            return Err("cellstore: truncated provenance bytes".into());
        }
    }
    let body = &data[body_at..];
    let raw_owned;
    let raw: &[u8] = match codec {
        CODEC_RAW => {
            if body.len() != raw_len {
                return Err("cellstore: raw body size mismatch".into());
            }
            body
        }
        CODEC_ZSTD => {
            raw_owned = zstd::bulk::decompress(body, raw_len).map_err(|e| format!("zstd: {e}"))?;
            if raw_owned.len() != raw_len {
                return Err("cellstore: truncated zstd payload".into());
            }
            &raw_owned
        }
        CODEC_LZ4 => {
            raw_owned = lz4_decompress(body, raw_len)?;
            &raw_owned
        }
        _ => return Err(format!("cellstore: unknown codec {codec}")),
    };
    if (flags & FLAG_SKIP_RAW_CRC == 0 || codec != CODEC_ZSTD) && crc32(raw) != want_crc {
        return Err("cellstore: BNMC checksum mismatch".into());
    }
    let mut rd = R { b: raw, i: 0 };
    let mut out = Vec::with_capacity(num_arrays + 1);
    for _ in 0..num_arrays {
        out.push(decode_array(&mut rd)?);
    }
    if rd.i != raw.len() {
        return Err("cellstore: trailing bytes in inner stream".into());
    }
    if let Some((origin, rot)) = frame {
        let has_en = out.iter().any(|a| a.name == "en.local");
        if !has_en {
            if let Some(ll) = out.iter().find(|a| a.name == "lonlat" && a.shape.len() == 2 && a.shape[1] == 2) {
                if let DecBuf::F64(v) = &ll.buf {
                    let m = v.len() / 2;
                    let mut en = Vec::with_capacity(v.len());
                    for i in 0..m {
                        let (e, n_m, _) = crate::g2e_one(v[2 * i + 1], v[2 * i], 0.0, &origin, &rot);
                        en.push(e);
                        en.push(n_m);
                    }
                    out.push(DecArr {
                        name: "en.local".into(),
                        dtype: "<f8".into(),
                        shape: vec![m as u64, 2],
                        buf: DecBuf::F64(en),
                    });
                }
            }
        }
    }
    Ok(out)
}

// ---- OS-specific FILE_SHARE_DELETE & lock-free positional read --------------------------------------------------

pub(crate) fn open_shared_read(path: &Path) -> std::io::Result<File> {
    let mut opt = OpenOptions::new();
    opt.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        opt.share_mode(0x7); // FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
    }
    opt.open(path)
}

pub(crate) fn open_shared_append_new(path: &Path) -> std::io::Result<File> {
    let mut opt = OpenOptions::new();
    opt.create_new(true).write(true).append(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        opt.share_mode(0x7);
    }
    opt.open(path)
}

pub(crate) fn pread_exact(file: &File, mut buf: &mut [u8], mut offset: u64) -> std::io::Result<usize> {
    let mut total = 0usize;
    while !buf.is_empty() {
        #[cfg(windows)]
        let got = {
            use std::os::windows::fs::FileExt;
            file.seek_read(buf, offset)?
        };
        #[cfg(unix)]
        let got = {
            use std::os::unix::fs::FileExt;
            file.read_at(buf, offset)?
        };
        #[cfg(not(any(windows, unix)))]
        let got = {
            let _ = (file, offset);
            return Err(std::io::Error::new(std::io::ErrorKind::Unsupported, "no pread"));
        };
        if got == 0 {
            break;
        }
        total += got;
        offset += got as u64;
        buf = &mut buf[got..];
    }
    Ok(total)
}

pub(crate) fn write_atomic_file(path: &Path, data: &[u8]) -> std::io::Result<usize> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension(format!(
        "bnmc.{}.{}.tmp",
        std::process::id(),
        TMP_SEQ.fetch_add(1, Ordering::Relaxed)
    ));
    let res = (|| -> std::io::Result<()> {
        let mut f = File::create(&tmp)?;
        f.write_all(data)?;
        drop(f);
        std::fs::rename(&tmp, path)
    })();
    if res.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    res.map(|()| data.len())
}

// ---- lock-free per-process append shard packs (.mpk / .mix) -----------------------------------------------------

#[derive(Clone, Copy)]
struct IdxLoc {
    pack_no: u32,
    offset: u64,
    rec_len: u32,
    crc32: u32,
    key_len: u16,
}

struct PackHandle {
    name: String,
    base: PathBuf,
    seen: u64,
    mtime_ns: u128,
    mine: bool,
    closed: AtomicBool,
    mpk_pool: Mutex<Vec<File>>,
    mix: Mutex<Option<File>>,
}

struct PooledMpk<'a> {
    owner: &'a PackHandle,
    file: Option<File>,
}

impl<'a> std::ops::Deref for PooledMpk<'a> {
    type Target = File;
    fn deref(&self) -> &File {
        self.file.as_ref().unwrap()
    }
}

impl<'a> Drop for PooledMpk<'a> {
    fn drop(&mut self) {
        if let Some(f) = self.file.take() {
            if !self.owner.closed.load(Ordering::Relaxed) {
                let mut g = self.owner.mpk_pool.lock().unwrap();
                if g.len() < 32 {
                    g.push(f);
                }
            }
        }
    }
}

impl PackHandle {
    fn new(name: String, base: PathBuf, mine: bool) -> Self {
        Self {
            name,
            base,
            seen: IDX_MAGIC.len() as u64,
            mtime_ns: 0,
            mine,
            closed: AtomicBool::new(false),
            mpk_pool: Mutex::new(Vec::new()),
            mix: Mutex::new(None),
        }
    }

    fn checkout_mpk(&self) -> std::io::Result<PooledMpk<'_>> {
        if let Some(f) = self.mpk_pool.lock().unwrap().pop() {
            return Ok(PooledMpk { owner: self, file: Some(f) });
        }
        let f = open_shared_read(&self.base.with_extension("mpk"))?;
        Ok(PooledMpk { owner: self, file: Some(f) })
    }

    fn close_files(&self) {
        self.closed.store(true, Ordering::Relaxed);
        self.mpk_pool.lock().unwrap().clear();
        *self.mix.lock().unwrap() = None;
    }
}

#[inline]
fn mpk_payload_crc(payload: &[u8]) -> u32 {
    // BNMC zstd-1 frames already verify XXH64 on decompress; hash header + tail to avoid double full-payload pass.
    if payload.len() >= 34 && &payload[..4] == MAGIC && payload[5] == CODEC_ZSTD {
        let mut short = [0u8; 34];
        short[..18].copy_from_slice(&payload[..18]);
        short[18..34].copy_from_slice(&payload[payload.len() - 16..]);
        crc32(&short)
    } else {
        crc32(payload)
    }
}

struct ActiveWriter {
    pid: u32,
    pack_no: u32,
    mpk: File,
    mix: File,
    off: u64,
}

struct StoreInner {
    dir: PathBuf,
    pack_bytes: u64,
    packs: BTreeMap<String, u32>,
    by_no: Vec<Option<Arc<PackHandle>>>,
    index: BTreeMap<[u8; 20], Vec<IdxLoc>>,
    last_refresh: Option<Instant>,
    last_dir_mtime: Option<SystemTime>,
    seq: u64,
    start_s: u64,
    hits: u64,
    misses: u64,
    stored: u64,
}

#[pyclass]
pub struct CellPackStore {
    inner: RwLock<StoreInner>,
    writer: Mutex<Option<ActiveWriter>>,
}

impl CellPackStore {
    fn sync_pack_tail(wr: &mut StoreInner, no: u32, ph_arc: &Arc<PackHandle>) {
        if ph_arc.mine {
            return;
        }
        let mut mix_guard = ph_arc.mix.lock().unwrap();
        if mix_guard.is_none() {
            let Ok(f) = open_shared_read(&ph_arc.base.with_extension("mix")) else { return };
            let mut hdr = [0u8; 8];
            if pread_exact(&f, &mut hdr, 0).ok() != Some(8) || &hdr != IDX_MAGIC {
                return;
            }
            *mix_guard = Some(f);
        }
        let Some(mix_f) = mix_guard.as_ref() else { return };
        let Ok(meta) = mix_f.metadata() else { return };
        let sz = meta.len();
        if sz < IDX_MAGIC.len() as u64 {
            return;
        }
        let want = IDX_MAGIC.len() as u64 + ((sz - IDX_MAGIC.len() as u64) / IDX_ENT_SIZE as u64) * IDX_ENT_SIZE as u64;
        let seen = ph_arc.seen;
        if want <= seen {
            return;
        }
        let need = (want - seen) as usize;
        let mut buf = vec![0u8; need];
        let Ok(got) = pread_exact(mix_f, &mut buf, seen) else { return };
        let whole = (got / IDX_ENT_SIZE) * IDX_ENT_SIZE;
        drop(mix_guard);
        if whole == 0 {
            return;
        }
        let mtime = meta.modified().ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map_or(0, |d| d.as_nanos());
        // StoreInner's write lock serializes all seen/mtime updates.
        let ph_mut = unsafe { &mut *(Arc::as_ptr(ph_arc) as *mut PackHandle) };
        ph_mut.seen += whole as u64;
        ph_mut.mtime_ns = mtime;
        for ent in buf[..whole].chunks_exact(IDX_ENT_SIZE) {
            let mut kh = [0u8; 20];
            kh.copy_from_slice(&ent[..20]);
            let offset = u64::from_le_bytes(ent[20..28].try_into().unwrap());
            let rec_len = u32::from_le_bytes(ent[28..32].try_into().unwrap());
            let sum = u32::from_le_bytes(ent[32..36].try_into().unwrap());
            let key_len = u16::from_le_bytes([ent[36], ent[37]]);
            wr.index.entry(kh).or_default().push(IdxLoc { pack_no: no, offset, rec_len, crc32: sum, key_len });
        }
    }

    fn refresh_inner(&self, force: bool) {
        let dir_path = self.inner.read().unwrap().dir.clone();
        let cur_dir_mtime = std::fs::metadata(&dir_path).and_then(|m| m.modified()).ok();
        let mut wr = self.inner.write().unwrap();
        let need_scan = force
            || wr.packs.is_empty()
            || cur_dir_mtime != wr.last_dir_mtime
            || wr.last_refresh.is_none_or(|t| t.elapsed().as_millis() >= REFRESH_MS);
        if !need_scan {
            let existing: Vec<(u32, Arc<PackHandle>)> = wr
                .by_no
                .iter()
                .enumerate()
                .filter_map(|(i, p)| p.as_ref().map(|ph| (i as u32, Arc::clone(ph))))
                .collect();
            for (no, ph_arc) in existing {
                Self::sync_pack_tail(&mut wr, no, &ph_arc);
            }
            return;
        }
        wr.last_refresh = Some(Instant::now());
        wr.last_dir_mtime = cur_dir_mtime;
        let mut found = Vec::new();
        if let Ok(rd) = std::fs::read_dir(&wr.dir) {
            for e in rd.flatten() {
                let fname = e.file_name();
                let Some(s) = fname.to_str() else { continue };
                if let Some(stem) = s.strip_suffix(".mix") {
                    found.push(stem.to_string());
                }
            }
        }
        found.sort();
        let gone: Vec<String> = wr
            .packs
            .keys()
            .filter(|n| found.binary_search(n).is_err())
            .filter(|n| {
                let no = wr.packs[*n] as usize;
                wr.by_no.get(no).and_then(|p| p.as_ref()).is_none_or(|p| !p.mine)
            })
            .cloned()
            .collect();
        if !gone.is_empty() {
            for g in &gone {
                if let Some(no) = wr.packs.remove(g) {
                    if let Some(slot) = wr.by_no.get_mut(no as usize) {
                        if let Some(ph) = slot.take() {
                            ph.close_files();
                        }
                    }
                }
            }
            let st = &mut *wr;
            let by_no = &st.by_no;
            for locs in st.index.values_mut() {
                locs.retain(|l| by_no.get(l.pack_no as usize).and_then(|p| p.as_ref()).is_some());
            }
            st.index.retain(|_, v| !v.is_empty());
        }
        for name in found {
            let no = if let Some(&no) = wr.packs.get(&name) {
                no
            } else {
                let no = wr.by_no.len() as u32;
                let base = wr.dir.join(&name);
                let ph = Arc::new(PackHandle::new(name.clone(), base, false));
                wr.by_no.push(Some(ph));
                wr.packs.insert(name, no);
                no
            };
            let Some(ph_arc) = wr.by_no[no as usize].clone() else { continue };
            Self::sync_pack_tail(&mut wr, no, &ph_arc);
        }
    }

    fn lookup_locs(&self, kh: &[u8; 20]) -> Vec<(Arc<PackHandle>, IdxLoc)> {
        let rd = self.inner.read().unwrap();
        let Some(locs) = rd.index.get(kh) else { return Vec::new() };
        locs.iter()
            .rev()
            .filter_map(|&loc| rd.by_no.get(loc.pack_no as usize).and_then(|p| p.as_ref()).map(|ph| (Arc::clone(ph), loc)))
            .collect()
    }

    fn find_matching_record(&self, key: &[u8], body_needed: bool) -> Option<(IdxLoc, String, Vec<u8>)> {
        let kh = key_hash20(key);
        for attempt in 0..2 {
            if attempt == 1 {
                self.refresh_inner(false);
            }
            for (ph, loc) in self.lookup_locs(&kh) {
                if loc.key_len as usize != key.len() {
                    continue;
                }
                let Ok(mpk) = ph.checkout_mpk() else { continue };
                let head_and_key = 16usize + loc.key_len as usize;
                let read_len = if body_needed { loc.rec_len as usize } else { (head_and_key + 512).min(loc.rec_len as usize) };
                if read_len < head_and_key || loc.rec_len as usize > (MAX_RAW_BYTES + 4096) {
                    continue;
                }
                let mut buf = vec![0u8; read_len];
                if pread_exact(&mpk, &mut buf, loc.offset).ok() != Some(read_len) {
                    continue;
                }
                drop(mpk);
                if &buf[..4] != REC_MAGIC {
                    continue;
                }
                let klen = u16::from_le_bytes([buf[4], buf[5]]) as usize;
                let slen = u32::from_le_bytes(buf[8..12].try_into().unwrap()) as usize;
                let rsum = u32::from_le_bytes(buf[12..16].try_into().unwrap());
                if klen != key.len() || 16 + klen + slen != loc.rec_len as usize || rsum != loc.crc32 {
                    continue;
                }
                if &buf[16..16 + klen] != key {
                    continue;
                }
                if body_needed {
                    let payload = buf[16 + klen..].to_vec();
                    if mpk_payload_crc(&payload) != loc.crc32 {
                        continue;
                    }
                    return Some((loc, ph.name.clone(), payload));
                }
                return Some((loc, ph.name.clone(), buf[16 + klen..].to_vec()));
            }
        }
        None
    }

    fn append_bnmc(&self, key: &[u8], bnmc: &[u8]) -> Result<usize, String> {
        if key.len() > u16::MAX as usize {
            return Err("cellstore: pack key too long".into());
        }
        let pid = std::process::id();
        let bsum = mpk_payload_crc(bnmc);
        let rec_len = 16usize + key.len() + bnmc.len();
        let mut rec = Vec::with_capacity(rec_len);
        rec.extend_from_slice(REC_MAGIC);
        rec.extend_from_slice(&(key.len() as u16).to_le_bytes());
        rec.extend_from_slice(&0u16.to_le_bytes());
        rec.extend_from_slice(&(bnmc.len() as u32).to_le_bytes());
        rec.extend_from_slice(&bsum.to_le_bytes());
        rec.extend_from_slice(key);
        rec.extend_from_slice(bnmc);

        let kh = key_hash20(key);
        let mut wg = self.writer.lock().unwrap();
        let pack_bytes = self.inner.read().unwrap().pack_bytes;
        let need_new = wg.as_ref().is_none_or(|w| w.pid != pid || (w.off > PACK_MAGIC.len() as u64 && w.off + rec_len as u64 > pack_bytes));
        if need_new {
            *wg = None;
            let dir = self.inner.read().unwrap().dir.clone();
            std::fs::create_dir_all(&dir).map_err(|e| format!("cellstore: {e}"))?;
            let (name, base, mpk, mix) = loop {
                let (start_s, seq) = {
                    let mut wr = self.inner.write().unwrap();
                    wr.seq += 1;
                    (wr.start_s, wr.seq)
                };
                let name = format!("{pid}_{start_s}_{seq}");
                let base = dir.join(&name);
                match open_shared_append_new(&base.with_extension("mpk")) {
                    Ok(mut mpk) => {
                        let mut mix = open_shared_append_new(&base.with_extension("mix")).map_err(|e| format!("cellstore: {e}"))?;
                        mpk.write_all(PACK_MAGIC).map_err(|e| format!("cellstore: {e}"))?;
                        mix.write_all(IDX_MAGIC).map_err(|e| format!("cellstore: {e}"))?;
                        break (name, base, mpk, mix);
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                    Err(e) => return Err(format!("cellstore: {e}")),
                }
            };
            let pack_no = {
                let mut wr = self.inner.write().unwrap();
                let no = wr.by_no.len() as u32;
                let mut ph = PackHandle::new(name.clone(), base, true);
                ph.mtime_ns = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos();
                wr.by_no.push(Some(Arc::new(ph)));
                wr.packs.insert(name, no);
                no
            };
            *wg = Some(ActiveWriter { pid, pack_no, mpk, mix, off: PACK_MAGIC.len() as u64 });
        }
        let w = wg.as_mut().unwrap();
        let offset = w.off;
        let pack_no = w.pack_no;
        w.mpk.write_all(&rec).map_err(|e| format!("cellstore: {e}"))?;
        w.off += rec_len as u64;

        let mut ent = [0u8; IDX_ENT_SIZE];
        ent[..20].copy_from_slice(&kh);
        ent[20..28].copy_from_slice(&offset.to_le_bytes());
        ent[28..32].copy_from_slice(&(rec_len as u32).to_le_bytes());
        ent[32..36].copy_from_slice(&bsum.to_le_bytes());
        ent[36..38].copy_from_slice(&(key.len() as u16).to_le_bytes());
        w.mix.write_all(&ent).map_err(|e| format!("cellstore: {e}"))?;
        drop(wg);

        let mut wr = self.inner.write().unwrap();
        wr.stored += 1;
        wr.index.entry(kh).or_default().push(IdxLoc {
            pack_no,
            offset,
            rec_len: rec_len as u32,
            crc32: bsum,
            key_len: key.len() as u16,
        });
        Ok(rec_len)
    }
}

#[pymethods]
impl CellPackStore {
    #[new]
    #[pyo3(signature = (dir, pack_bytes = 67_108_864))]
    pub fn new(dir: &str, pack_bytes: u64) -> Self {
        let start_s = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
        let st = Self {
            inner: RwLock::new(StoreInner {
                dir: PathBuf::from(dir),
                pack_bytes: pack_bytes.max(1 << 20),
                packs: BTreeMap::new(),
                by_no: Vec::new(),
                index: BTreeMap::new(),
                last_refresh: None,
                last_dir_mtime: None,
                seq: 0,
                start_s,
                hits: 0,
                misses: 0,
                stored: 0,
            }),
            writer: Mutex::new(None),
        };
        st.refresh_inner(true);
        st
    }

    pub fn has(&self, py: Python<'_>, key: &str) -> bool {
        let kb = key.as_bytes();
        py.detach(|| self.find_matching_record(kb, false).is_some())
    }

    pub fn stamp(&self, py: Python<'_>, key: &str) -> Option<String> {
        let kb = key.as_bytes();
        py.detach(|| {
            let (loc, pname, _) = self.find_matching_record(kb, false)?;
            Some(format!("mpk {pname} {} {:08x}", loc.offset, loc.crc32))
        })
    }

    pub fn provenance(&self, py: Python<'_>, key: &str) -> Option<String> {
        let kb = key.as_bytes();
        py.detach(|| {
            let (loc, _pname, prefix) = self.find_matching_record(kb, false)?;
            if prefix.len() >= 22 {
                let flags = u16::from_le_bytes([prefix[6], prefix[7]]);
                if flags & FLAG_HAS_PROV == 0 {
                    return None;
                }
                let plen = u32::from_le_bytes(prefix[18..22].try_into().ok()?) as usize;
                if 22 + plen <= prefix.len() {
                    return provenance_bnmc(&prefix).ok().flatten();
                }
            }
            let _ = loc;
            let (_, _, full) = self.find_matching_record(kb, true)?;
            provenance_bnmc(&full).ok().flatten()
        })
    }

    #[pyo3(signature = (key, arrays, level = 1, codec = 1, drop_en_local = true))]
    pub fn put(&self, py: Python<'_>, key: &str, arrays: &Bound<'_, PyDict>, level: i32, codec: u8,
               drop_en_local: bool) -> PyResult<usize> {
        let raw_arrs = py_dict_to_raw(py, arrays, drop_en_local)?;
        let kb = key.as_bytes().to_vec();
        py.detach(move || {
            let bnmc = encode_bnmc(raw_arrs, level, codec)?;
            self.append_bnmc(&kb, &bnmc)
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (key, origin = None, rot = None))]
    pub fn get<'py>(&self, py: Python<'py>, key: &str, origin: Option<PyReadonlyArray1<'py, f64>>,
                    rot: Option<PyReadonlyArray2<'py, f64>>) -> PyResult<Option<Bound<'py, PyDict>>> {
        let frame = opt_frame(&origin, &rot)?;
        let kb = key.as_bytes();
        let decoded = py.detach(|| match self.find_matching_record(kb, true) {
            Some((_loc, _pname, payload)) => match decode_bnmc(&payload, frame) {
                Ok(arrs) => {
                    self.inner.write().unwrap().hits += 1;
                    Some(arrs)
                }
                Err(_) => {
                    self.inner.write().unwrap().misses += 1;
                    None
                }
            },
            None => {
                self.inner.write().unwrap().misses += 1;
                None
            }
        });
        match decoded {
            Some(arrs) => Ok(Some(dec_to_py_dict(py, arrs)?)),
            None => Ok(None),
        }
    }

    #[pyo3(signature = (max_bytes, low_water = 0.85))]
    pub fn prune(&self, py: Python<'_>, max_bytes: u64, low_water: f64) -> (usize, u64) {
        py.detach(|| {
            self.refresh_inner(true);
            let dir = self.inner.read().unwrap().dir.clone();
            let mut units: Vec<(u128, u64, String)> = Vec::new();
            let mut total = 0u64;
            if let Ok(rd) = std::fs::read_dir(&dir) {
                for e in rd.flatten() {
                    let fname = e.file_name();
                    let Some(s) = fname.to_str() else { continue };
                    let Some(stem) = s.strip_suffix(".mpk") else { continue };
                    let mpk_p = dir.join(s);
                    let mix_p = dir.join(format!("{stem}.mix"));
                    let sz_m = std::fs::metadata(&mpk_p).map_or(0, |m| m.len());
                    let sz_i = std::fs::metadata(&mix_p).map_or(0, |m| m.len());
                    let mt = std::fs::metadata(&mpk_p)
                        .ok()
                        .and_then(|m| m.modified().ok())
                        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                        .map_or(0, |d| d.as_nanos());
                    total += sz_m + sz_i;
                    units.push((mt, sz_m + sz_i, stem.to_string()));
                }
            }
            if total <= max_bytes {
                return (0, total);
            }
            units.sort_by_key(|u| u.0);
            let target = (max_bytes as f64 * low_water) as u64;
            let active_pack_no = self.writer.lock().unwrap().as_ref().map(|w| w.pack_no);
            let mut removed = 0usize;
            for (_, sz, stem) in units {
                if total <= target {
                    break;
                }
                let is_active = {
                    let rd = self.inner.read().unwrap();
                    rd.packs.get(&stem).copied() == active_pack_no
                };
                if is_active {
                    continue;
                }
                let mpk_ok = std::fs::remove_file(dir.join(format!("{stem}.mpk"))).is_ok();
                let mix_ok = std::fs::remove_file(dir.join(format!("{stem}.mix"))).is_ok();
                if mpk_ok || mix_ok {
                    total = total.saturating_sub(sz);
                    removed += 1;
                }
            }
            if removed > 0 {
                self.refresh_inner(true);
            }
            (removed, total)
        })
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let rd = self.inner.read().unwrap();
        let d = PyDict::new(py);
        d.set_item("packs", rd.packs.len())?;
        let entries: usize = rd.index.values().map(Vec::len).sum();
        d.set_item("entries", entries)?;
        d.set_item("hits", rd.hits)?;
        d.set_item("misses", rd.misses)?;
        d.set_item("stored", rd.stored)?;
        Ok(d)
    }

    pub fn close(&self) {
        *self.writer.lock().unwrap() = None;
        let mut wr = self.inner.write().unwrap();
        for ph in wr.by_no.iter_mut().flatten() {
            ph.close_files();
        }
    }
}

// ---- Python array conversion helpers ----------------------------------------------------------------------------

fn opt_frame(
    origin: &Option<PyReadonlyArray1<'_, f64>>,
    rot: &Option<PyReadonlyArray2<'_, f64>>,
) -> PyResult<Option<([f64; 3], [[f64; 3]; 3])>> {
    match (origin, rot) {
        (Some(o), Some(r)) => Ok(Some(crate::frame_of(o, r)?)),
        (None, None) => Ok(None),
        _ => Err(PyValueError::new_err("cellstore: pass both origin and rot, or neither")),
    }
}

pub(crate) fn py_dict_to_raw<'py>(
    py: Python<'py>,
    dict: &Bound<'py, PyDict>,
    drop_en_local: bool,
) -> PyResult<Vec<RawArr>> {
    let np = py.import("numpy")?;
    let has_lonlat = dict.contains("lonlat")?;
    let mut out = Vec::with_capacity(dict.len());
    for (k, v) in dict.iter() {
        let name: String = k.extract()?;
        if drop_en_local && has_lonlat && name == "en.local" {
            continue;
        }
        let mut arr_any = if v.is_instance_of::<PyUntypedArray>() {
            v
        } else {
            np.call_method1("asarray", (v,))?
        };
        let mut uarr = arr_any.cast::<PyUntypedArray>()?.clone();
        if !uarr.is_c_contiguous() {
            arr_any = uarr.call_method1("copy", ("C",))?;
            uarr = arr_any.cast::<PyUntypedArray>()?.clone();
        }
        let dt_obj = uarr.dtype();
        let has_obj: bool = dt_obj.getattr("hasobject")?.extract()?;
        if has_obj {
            return Err(PyValueError::new_err(format!("cellstore: {name} holds Python objects")));
        }
        let dtype: String = dt_obj.getattr("str")?.extract()?;
        let shape: Vec<u64> = uarr.shape().iter().map(|&d| d as u64).collect();
        let item = dt_obj.itemsize();
        let count = elem_count(&shape).ok_or_else(|| PyValueError::new_err("cellstore: shape count overflow"))?;
        let nbytes = count.checked_mul(item).ok_or_else(|| PyValueError::new_err("cellstore: byte size overflow"))?;
        let data = if nbytes == 0 {
            Vec::new()
        } else {
            let ptr = unsafe { (*uarr.as_array_ptr()).fields.data.cast::<u8>() };
            if ptr.is_null() {
                return Err(PyValueError::new_err(format!("cellstore: null array buffer on {name}")));
            }
            unsafe { std::slice::from_raw_parts(ptr, nbytes) }.to_vec()
        };
        out.push(RawArr { name, dtype, shape, data });
    }
    Ok(out)
}

fn alloc_numpy_raw<'py>(
    py: Python<'py>,
    dtype_str: &str,
    shape: &[u64],
    zeroed: bool,
) -> PyResult<(Bound<'py, PyUntypedArray>, *mut u8)> {
    let dt = PyArrayDescr::new(py, dtype_str)?;
    let mut dims: Vec<npy_intp> = shape.iter().map(|&d| d as npy_intp).collect();
    let nd = dims.len() as c_int;
    let dims_ptr = if dims.is_empty() { std::ptr::null_mut() } else { dims.as_mut_ptr() };
    let obj_ptr = unsafe {
        if zeroed {
            PY_ARRAY_API.PyArray_Zeros(py, nd, dims_ptr, dt.into_ptr().cast(), 0)
        } else {
            PY_ARRAY_API.PyArray_Empty(py, nd, dims_ptr, dt.into_ptr().cast(), 0)
        }
    };
    let bound = unsafe { Bound::from_owned_ptr_or_err(py, obj_ptr)? };
    let uarr = bound.cast_into::<PyUntypedArray>()?;
    let data_ptr = unsafe { (*uarr.as_array_ptr()).fields.data as *mut u8 };
    Ok((uarr, data_ptr))
}

pub(crate) fn dec_to_py_dict<'py>(py: Python<'py>, arrs: Vec<DecArr>) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    for a in arrs {
        let n = elem_count(&a.shape).unwrap_or(0);
        let (_, item, _) = dtype_info(&a.dtype).unwrap_or(('V', 0, true));
        if n == 0 || item == 0 {
            let (uarr, _) = alloc_numpy_raw(py, &a.dtype, &a.shape, false)?;
            out.set_item(a.name, uarr)?;
            continue;
        }
        let dims_usize: Vec<usize> = a.shape.iter().map(|&d| d as usize).collect();
        let py_arr: Bound<'py, PyAny> = match a.buf {
            DecBuf::F64(v) => ArrayD::from_shape_vec(IxDyn(&dims_usize), v)
                .map_err(|e| PyValueError::new_err(e.to_string()))?
                .into_pyarray(py)
                .into_any(),
            DecBuf::F32(v) => ArrayD::from_shape_vec(IxDyn(&dims_usize), v)
                .map_err(|e| PyValueError::new_err(e.to_string()))?
                .into_pyarray(py)
                .into_any(),
            DecBuf::I64(v) => ArrayD::from_shape_vec(IxDyn(&dims_usize), v)
                .map_err(|e| PyValueError::new_err(e.to_string()))?
                .into_pyarray(py)
                .into_any(),
            DecBuf::I32(v) => ArrayD::from_shape_vec(IxDyn(&dims_usize), v)
                .map_err(|e| PyValueError::new_err(e.to_string()))?
                .into_pyarray(py)
                .into_any(),
            DecBuf::Bool(v) => ArrayD::from_shape_vec(IxDyn(&dims_usize), v)
                .map_err(|e| PyValueError::new_err(e.to_string()))?
                .into_pyarray(py)
                .into_any(),
            DecBuf::Ucs4(v, _w) => {
                let (uarr, ptr) = alloc_numpy_raw(py, &a.dtype, &a.shape, false)?;
                unsafe {
                    std::ptr::copy_nonoverlapping(v.as_ptr() as *const u8, ptr, v.len() * 4);
                }
                uarr.into_any()
            }
            DecBuf::UUuid { n: rows, width, bits, raw16 } => {
                let (uarr, ptr) = alloc_numpy_raw(py, &a.dtype, &a.shape, true)?;
                let dst_all = unsafe { std::slice::from_raw_parts_mut(ptr as *mut u32, rows * width) };
                let mut prev = [0u8; 16];
                let mut u_at = 0usize;
                for i in 0..rows {
                    if ((bits[i >> 3] >> (i & 7)) & 1) == 0 {
                        continue;
                    }
                    let d = &raw16[u_at * 16..(u_at + 1) * 16];
                    u_at += 1;
                    for p in 0..16 {
                        prev[p] = prev[p].wrapping_add(d[p]);
                    }
                    let dst = &mut dst_all[i * width..i * width + 36];
                    let mut j = 0usize;
                    for (k, &byte) in prev.iter().enumerate() {
                        if matches!(k, 4 | 6 | 8 | 10) {
                            dst[j] = b'-' as u32;
                            j += 1;
                        }
                        dst[j] = HEX_CHARS[(byte >> 4) as usize];
                        dst[j + 1] = HEX_CHARS[(byte & 0x0F) as usize];
                        j += 2;
                    }
                }
                uarr.into_any()
            }
            DecBuf::UDict { width, dict_cps, spans, codes } => {
                let (uarr, ptr) = alloc_numpy_raw(py, &a.dtype, &a.shape, true)?;
                let dst_all = unsafe { std::slice::from_raw_parts_mut(ptr as *mut u32, codes.len() * width) };
                for (i, &code) in codes.iter().enumerate() {
                    let (st, clen) = spans[code as usize];
                    if clen > 0 {
                        dst_all[i * width..i * width + clen].copy_from_slice(&dict_cps[st..st + clen]);
                    }
                }
                uarr.into_any()
            }
            DecBuf::UPool { width, lens, pool_cps } => {
                let (uarr, ptr) = alloc_numpy_raw(py, &a.dtype, &a.shape, true)?;
                let dst_all = unsafe { std::slice::from_raw_parts_mut(ptr as *mut u32, lens.len() * width) };
                let mut at = 0usize;
                for (i, &clen) in lens.iter().enumerate() {
                    if clen > 0 {
                        dst_all[i * width..i * width + clen].copy_from_slice(&pool_cps[at..at + clen]);
                        at += clen;
                    }
                }
                uarr.into_any()
            }
            DecBuf::SDict { width, dict_bytes, spans, codes } => {
                let (uarr, ptr) = alloc_numpy_raw(py, &a.dtype, &a.shape, true)?;
                let dst_all = unsafe { std::slice::from_raw_parts_mut(ptr, codes.len() * width) };
                for (i, &code) in codes.iter().enumerate() {
                    let (st, blen) = spans[code as usize];
                    if blen > 0 {
                        dst_all[i * width..i * width + blen].copy_from_slice(&dict_bytes[st..st + blen]);
                    }
                }
                uarr.into_any()
            }
            DecBuf::U8(v) => {
                if a.dtype == "|u1" {
                    ArrayD::from_shape_vec(IxDyn(&dims_usize), v)
                        .map_err(|e| PyValueError::new_err(e.to_string()))?
                        .into_pyarray(py)
                        .into_any()
                } else {
                    let (uarr, ptr) = alloc_numpy_raw(py, &a.dtype, &a.shape, false)?;
                    unsafe {
                        std::ptr::copy_nonoverlapping(v.as_ptr(), ptr, v.len());
                    }
                    uarr.into_any()
                }
            }
        };
        out.set_item(a.name, py_arr)?;
    }
    Ok(out)
}

// ---- PyO3 functions ---------------------------------------------------------------------------------------------

#[pyfunction]
#[pyo3(signature = (arrays, level = 1, codec = 1, drop_en_local = false))]
pub fn cellstore_encode<'py>(
    py: Python<'py>,
    arrays: &Bound<'py, PyDict>,
    level: i32,
    codec: u8,
    drop_en_local: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let raw = py_dict_to_raw(py, arrays, drop_en_local)?;
    let bytes = py.detach(move || encode_bnmc(raw, level, codec)).map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &bytes))
}

#[pyfunction]
#[pyo3(signature = (data, origin = None, rot = None))]
pub fn cellstore_decode<'py>(
    py: Python<'py>,
    data: &[u8],
    origin: Option<PyReadonlyArray1<'py, f64>>,
    rot: Option<PyReadonlyArray2<'py, f64>>,
) -> PyResult<Bound<'py, PyDict>> {
    let frame = opt_frame(&origin, &rot)?;
    let arrs = py.detach(|| decode_bnmc(data, frame)).map_err(PyValueError::new_err)?;
    dec_to_py_dict(py, arrs)
}

#[pyfunction]
#[pyo3(signature = (path, arrays, level = 1, codec = 1, drop_en_local = true))]
pub fn cellstore_store(
    py: Python<'_>,
    path: &str,
    arrays: &Bound<'_, PyDict>,
    level: i32,
    codec: u8,
    drop_en_local: bool,
) -> PyResult<usize> {
    let raw = py_dict_to_raw(py, arrays, drop_en_local)?;
    let p = PathBuf::from(path);
    py.detach(move || {
        let data = encode_bnmc(raw, level, codec)?;
        write_atomic_file(&p, &data).map_err(|e| format!("cellstore: {e}"))
    })
    .map_err(PyValueError::new_err)
}

#[pyfunction]
#[pyo3(signature = (path, origin = None, rot = None))]
pub fn cellstore_load<'py>(
    py: Python<'py>,
    path: &str,
    origin: Option<PyReadonlyArray1<'py, f64>>,
    rot: Option<PyReadonlyArray2<'py, f64>>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let frame = opt_frame(&origin, &rot)?;
    let p = PathBuf::from(path);
    let got = py.detach(move || {
        let Ok(mut f) = open_shared_read(&p) else { return None };
        let mut data = Vec::new();
        if f.read_to_end(&mut data).is_err() {
            return None;
        }
        drop(f);
        match decode_bnmc(&data, frame) {
            Ok(arrs) => Some(arrs),
            Err(_) => {
                let _ = std::fs::remove_file(&p);
                None
            }
        }
    });
    match got {
        Some(arrs) => Ok(Some(dec_to_py_dict(py, arrs)?)),
        None => Ok(None),
    }
}

#[pyfunction]
pub fn cellstore_provenance(py: Python<'_>, path: &str) -> Option<String> {
    let p = PathBuf::from(path);
    py.detach(move || {
        let mut f = open_shared_read(&p).ok()?;
        let mut buf = vec![0u8; 1024];
        let got = f.read(&mut buf).ok()?;
        buf.truncate(got);
        if buf.len() < 18 || &buf[..4] != MAGIC || buf[4] != FORMAT {
            return None;
        }
        let flags = u16::from_le_bytes([buf[6], buf[7]]);
        if flags & FLAG_HAS_PROV == 0 || buf.len() < 22 {
            return None;
        }
        let plen = u32::from_le_bytes(buf[18..22].try_into().ok()?) as usize;
        if 22 + plen > buf.len() {
            let need = 22 + plen - buf.len();
            if need > (4 << 20) {
                return None;
            }
            let cur = buf.len();
            buf.resize(22 + plen, 0);
            f.read_exact(&mut buf[cur..]).ok()?;
        }
        provenance_bnmc(&buf).ok().flatten()
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CellPackStore>()?;
    m.add_function(wrap_pyfunction!(cellstore_encode, m)?)?;
    m.add_function(wrap_pyfunction!(cellstore_decode, m)?)?;
    m.add_function(wrap_pyfunction!(cellstore_store, m)?)?;
    m.add_function(wrap_pyfunction!(cellstore_load, m)?)?;
    m.add_function(wrap_pyfunction!(cellstore_provenance, m)?)?;
    m.add("CELLSTORE_FORMAT", FORMAT)?;
    m.add("CELLSTORE_CODEC_RAW", CODEC_RAW)?;
    m.add("CELLSTORE_CODEC_ZSTD", CODEC_ZSTD)?;
    m.add("CELLSTORE_CODEC_LZ4", CODEC_LZ4)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ucs4(vals: &[&str], width: usize) -> Vec<u8> {
        let mut out = vec![0u8; vals.len() * width * 4];
        for (i, s) in vals.iter().enumerate() {
            for (k, c) in s.chars().enumerate() {
                out[(i * width + k) * 4..(i * width + k) * 4 + 4].copy_from_slice(&(c as u32).to_le_bytes());
            }
        }
        out
    }

    fn dec_raw_bytes(d: &DecArr) -> Vec<u8> {
        match &d.buf {
            DecBuf::U8(v) => v.clone(),
            DecBuf::Bool(v) => v.iter().map(|&b| u8::from(b)).collect(),
            DecBuf::I32(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            DecBuf::I64(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            DecBuf::F32(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            DecBuf::F64(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            DecBuf::Ucs4(v, _) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            DecBuf::UUuid { n, width, bits, raw16 } => {
                let mut cps = vec![0u32; n * width];
                let mut prev = [0u8; 16];
                let mut u_at = 0usize;
                for i in 0..*n {
                    if ((bits[i >> 3] >> (i & 7)) & 1) == 0 {
                        continue;
                    }
                    let db = &raw16[u_at * 16..(u_at + 1) * 16];
                    u_at += 1;
                    for p in 0..16 {
                        prev[p] = prev[p].wrapping_add(db[p]);
                    }
                    let dst = &mut cps[i * width..i * width + 36];
                    let mut j = 0usize;
                    for (k, &byte) in prev.iter().enumerate() {
                        if matches!(k, 4 | 6 | 8 | 10) {
                            dst[j] = b'-' as u32;
                            j += 1;
                        }
                        dst[j] = HEX_CHARS[(byte >> 4) as usize];
                        dst[j + 1] = HEX_CHARS[(byte & 0x0F) as usize];
                        j += 2;
                    }
                }
                cps.into_iter().flat_map(|x| x.to_le_bytes()).collect()
            }
            DecBuf::UDict { width, dict_cps, spans, codes } => {
                let mut cps = vec![0u32; codes.len() * width];
                for (i, &code) in codes.iter().enumerate() {
                    let (st, clen) = spans[code as usize];
                    if clen > 0 {
                        cps[i * width..i * width + clen].copy_from_slice(&dict_cps[st..st + clen]);
                    }
                }
                cps.into_iter().flat_map(|x| x.to_le_bytes()).collect()
            }
            DecBuf::UPool { width, lens, pool_cps } => {
                let mut cps = vec![0u32; lens.len() * width];
                let mut at = 0usize;
                for (i, &clen) in lens.iter().enumerate() {
                    if clen > 0 {
                        cps[i * width..i * width + clen].copy_from_slice(&pool_cps[at..at + clen]);
                        at += clen;
                    }
                }
                cps.into_iter().flat_map(|x| x.to_le_bytes()).collect()
            }
            DecBuf::SDict { width, dict_bytes, spans, codes } => {
                let mut out = vec![0u8; codes.len() * width];
                for (i, &code) in codes.iter().enumerate() {
                    let (st, blen) = spans[code as usize];
                    if blen > 0 {
                        out[i * width..i * width + blen].copy_from_slice(&dict_bytes[st..st + blen]);
                    }
                }
                out
            }
        }
    }

    #[test]
    fn lz4_round_trip() {
        let mut src = Vec::new();
        for i in 0..20_000u32 {
            src.extend_from_slice(&(i / 16).to_le_bytes());
            src.extend_from_slice(b"residential_asphalt_");
        }
        let c = lz4_compress(&src);
        assert!(c.len() < src.len() / 5);
        assert_eq!(lz4_decompress(&c, src.len()).unwrap(), src);
    }

    #[test]
    fn bnmc_bit_exact_every_column_codec() {
        let uuids: Vec<String> = (0..12)
            .map(|i| if i % 4 == 0 { String::new() } else { format!("{i:08x}-1234-4000-8000-{i:012x}") })
            .collect();
        let uuid_refs: Vec<&str> = uuids.iter().map(String::as_str).collect();

        let ll_vals = [
            -76.59, 39.28, -76.58, 39.29, -0.0f64, 0.0f64, 1.0 / 3.0, f64::NAN,
            -76.57, 39.27, -76.56, 39.26, -76.55, 39.25, -76.54, 39.24,
        ];
        let mut raster = vec![0u8; 16 * 16];
        for r in 0..16 {
            for c in 0..16 {
                raster[r * 16 + c] = if r < 8 { 10 } else { (r * 3 + c * 2) as u8 };
            }
        }
        let arrs = vec![
            RawArr {
                name: "provenance".into(),
                dtype: "<U18".into(),
                shape: vec![],
                data: ucs4(&["{\"id\":\"overture\"}"], 18),
            },
            RawArr {
                name: "ids".into(),
                dtype: "<U36".into(),
                shape: vec![12],
                data: ucs4(&uuid_refs, 36),
            },
            RawArr {
                name: "attr.class".into(),
                dtype: "<U40".into(),
                shape: vec![8],
                data: ucs4(&["residential", "residential", "", "primary", "a\0b", "", "primary", "residential"], 40),
            },
            RawArr {
                name: "attr.unique".into(),
                dtype: "<U8".into(),
                shape: vec![5],
                data: ucs4(&["u1", "u2", "u3", "u4", "u5"], 8),
            },
            RawArr {
                name: "bytes_col".into(),
                dtype: "|S12".into(),
                shape: vec![4],
                data: {
                    let mut b = vec![0u8; 48];
                    b[..3].copy_from_slice(b"osm");
                    b[24..27].copy_from_slice(b"osm");
                    b[36..40].copy_from_slice(b"bing");
                    b
                },
            },
            RawArr {
                name: "lonlat".into(),
                dtype: "<f8".into(),
                shape: vec![8, 2],
                data: ll_vals.iter().flat_map(|x| x.to_le_bytes()).collect(),
            },
            RawArr {
                name: "coord_off".into(),
                dtype: "<i8".into(),
                shape: vec![9],
                data: (0..9i64).map(|i| i * 3).flat_map(|x| x.to_le_bytes()).collect(),
            },
            RawArr {
                name: "rule.surface.feature".into(),
                dtype: "<i4".into(),
                shape: vec![10],
                data: [0i32, 0, 1, 2, 2, 5, -3, 7, 8, 9].iter().flat_map(|x| x.to_le_bytes()).collect(),
            },
            RawArr {
                name: "attr.height".into(),
                dtype: "<f4".into(),
                shape: vec![8],
                data: [12.5f32, -0.0, 0.0, f32::NAN, 3.25, 100.0, 8.0, 8.0].iter().flat_map(|x| x.to_le_bytes()).collect(),
            },
            RawArr {
                name: "own".into(),
                dtype: "|b1".into(),
                shape: vec![20],
                data: (0..20u8).map(|i| i % 3 == 0).map(u8::from).collect(),
            },
            RawArr {
                name: "data".into(),
                dtype: "|u1".into(),
                shape: vec![16, 16],
                data: raster,
            },
            RawArr {
                name: "empty".into(),
                dtype: "<U12".into(),
                shape: vec![0],
                data: vec![],
            },
        ];

        for codec in [CODEC_ZSTD, CODEC_LZ4, CODEC_RAW] {
            let blob = encode_bnmc(arrs.clone(), 1, codec).unwrap();
            assert_eq!(provenance_bnmc(&blob).unwrap().as_deref(), Some("{\"id\":\"overture\"}"));
            let dec = decode_bnmc(&blob, None).unwrap();
            let mut want = arrs.clone();
            want.sort_by(|a, b| a.name.cmp(&b.name));
            assert_eq!(dec.len(), want.len());
            for (w, g) in want.iter().zip(dec.iter()) {
                assert_eq!(w.name, g.name);
                assert_eq!(w.dtype, g.dtype);
                assert_eq!(w.shape, g.shape);
                assert_eq!(w.data, dec_raw_bytes(g), "mismatch on {} (codec {codec})", w.name);
            }
        }
    }
}

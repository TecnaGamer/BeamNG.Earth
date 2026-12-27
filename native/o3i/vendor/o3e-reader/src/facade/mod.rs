//! Record and shell readers share a checked, variable-length stream directory.
#![deny(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss
)]
use crate::{
    bytes::Reader,
    error::{Code, Code::*, Result},
    streams::{product, size, sum, vec_for},
};

pub(crate) mod driver;
mod elements_arch;
mod elements_proj;
mod elements_rect;
pub mod emit;
pub mod geom2d;
pub(crate) mod meshes;
pub mod records;
pub mod segments;
pub mod shell;
pub mod walls;
pub use driver::expand_building;

fn ordinal(n: usize) -> Result<u32> {
    u32::try_from(n).map_err(|_| Count.at(0))
}

// Same count failures on native and wasm, even with overflow checks enabled.
fn extent(n: usize, stride: usize) -> Result<usize> {
    let len = product(n, stride)?;
    u32::try_from(len).map_err(|_| Count.at(0))?;
    Ok(len)
}

// The wire and Reader::uvar guarantee 53 bits. Split at 32 to avoid a lossy cast.
fn number(n: u64) -> f64 {
    let [a, b, c, d, e, f, g, h] = n.to_le_bytes();
    f64::from(u32::from_le_bytes([e, f, g, h])) * 4294967296.
        + f64::from(u32::from_le_bytes([a, b, c, d]))
}
fn unzig(n: u64) -> f64 {
    if n & 1 == 0 {
        number(n) / 2.
    } else {
        -(number(n) + 1.) / 2.
    }
}

struct Stream<'a> {
    kind: usize,
    left: usize,
    data: Reader<'a>,
}
impl Stream<'_> {
    fn take(&mut self) -> Result<u64> {
        self.left = self.left.checked_sub(1).ok_or(RecordStream.at(0))?;
        self.data.uvar()
    }
    fn index(&mut self) -> Result<usize> {
        size(self.take()?)
    }
    fn done(&self) -> bool {
        self.left == 0 && self.data.remaining() == 0
    }
}

fn split(bytes: &[u8], required: usize, code: Code) -> Result<Vec<Stream<'_>>> {
    if bytes.len() > crate::container::MAX_OBJECT {
        return Err(Budget.at(0));
    }
    let mut r = Reader::new(bytes);
    let n = size(r.uvar()?)?;
    if n > 1 << 20 {
        return Err(Count.at(0));
    }
    if n < required || (code == ShellCounts && n != required) {
        return Err(code.at(0));
    }
    if product(n, 3)? > r.remaining() {
        return Err(ShortStream.at(0));
    }
    let mut meta = vec_for(n)?;
    for i in 1..=n {
        let kind = size(r.uvar()?)?;
        let wrong_kind = if i <= required {
            kind != i
        } else {
            !matches!(kind, 8 | 9)
        };
        if wrong_kind {
            return Err(code.at(r.position()));
        }
        let count = size(r.uvar()?)?;
        let len = size(r.uvar()?)?;
        if count > len {
            return Err(Count.at(r.position()));
        }
        meta.push((kind, count, len));
    }
    let mut streams = vec_for(n)?;
    for (kind, left, len) in meta {
        let end = sum(r.position(), len)?;
        u32::try_from(end).map_err(|_| Count.at(0))?;
        streams.push(Stream {
            kind,
            left,
            data: Reader::new(r.take(len)?),
        });
    }
    crate::streams::end(&r)?;
    Ok(streams)
}

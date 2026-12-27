//! Fixed, ordered stream sets. A count cannot exceed its encoded byte extent.
use crate::{
    bytes::Reader,
    error::{Code::*, Result},
};

pub(crate) fn vec_for<T>(n: usize) -> Result<Vec<T>> {
    let mut v = Vec::new();
    v.try_reserve_exact(n).map_err(|_| Allocation.at(0))?;
    Ok(v)
}
pub(crate) fn filled<T: Clone>(n: usize, x: T) -> Result<Vec<T>> {
    let mut v = vec_for(n)?;
    v.resize(n, x);
    Ok(v)
}
pub(crate) fn size(n: u64) -> Result<usize> {
    // Refuse the same oversized fields on 32- and 64-bit targets.
    u32::try_from(n)
        .map(|v| v as usize)
        .map_err(|_| Range.at(0))
}
pub(crate) fn product(a: usize, b: usize) -> Result<usize> {
    a.checked_mul(b).ok_or(Count.at(0))
}
pub(crate) fn sum(a: usize, b: usize) -> Result<usize> {
    a.checked_add(b).ok_or(Count.at(0))
}
pub(crate) struct Stream<'a> {
    pub count: usize,
    pub body: &'a [u8],
}
impl<'a> Stream<'a> {
    pub fn expect(&self, n: usize) -> Result<Reader<'a>> {
        if self.count != n {
            return Err(Count.at(0));
        }
        Ok(Reader::new(self.body))
    }
}
pub(crate) fn end(r: &Reader) -> Result<()> {
    if r.remaining() != 0 {
        return Err(Streams.at(r.position()));
    }
    Ok(())
}
pub(crate) fn split<const N: usize>(b: &[u8]) -> Result<[Stream<'_>; N]> {
    let mut r = Reader::new(b);
    if r.uvar()? != N as u64 {
        return Err(Streams.at(0));
    }
    let mut meta = [(0, 0); N];
    for (i, m) in meta.iter_mut().enumerate() {
        if r.uvar()? != sum(i, 1)? as u64 {
            return Err(Streams.at(r.position()));
        }
        *m = (size(r.uvar()?)?, size(r.uvar()?)?);
    }
    let mut out = std::array::from_fn(|_| Stream {
        count: 0,
        body: &[] as &[u8],
    });
    for (s, (count, len)) in out.iter_mut().zip(meta) {
        if count > len {
            return Err(Count.at(r.position()));
        }
        *s = Stream {
            count,
            body: r.take(len)?,
        };
    }
    end(&r)?;
    Ok(out)
}

use crate::error::{Code, Result};

pub struct Reader<'a> {
    bytes: &'a [u8],
    pos: usize,
}
impl<'a> Reader<'a> {
    pub fn new(bytes: &'a [u8]) -> Self {
        Self { bytes, pos: 0 }
    }
    pub fn position(&self) -> usize {
        self.pos
    }
    pub fn remaining(&self) -> usize {
        self.bytes.len()
    }
    pub fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let err = Code::ShortStream.at(self.pos);
        let (front, rest) = self.bytes.split_at_checked(n).ok_or(err)?;
        self.pos = self.pos.checked_add(n).ok_or(err)?;
        self.bytes = rest;
        Ok(front)
    }
    pub fn array<const N: usize>(&mut self) -> Result<[u8; N]> {
        self.take(N)?
            .try_into()
            .map_err(|_| Code::ShortStream.at(self.pos))
    }
    pub fn u8(&mut self) -> Result<u8> {
        Ok(u8::from_le_bytes(self.array()?))
    }
    pub fn u16(&mut self) -> Result<u16> {
        Ok(u16::from_le_bytes(self.array()?))
    }
    pub fn u32(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.array()?))
    }
    pub fn i32(&mut self) -> Result<i32> {
        Ok(i32::from_le_bytes(self.array()?))
    }
    pub fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.array()?))
    }
    pub fn uvar(&mut self) -> Result<u64> {
        let start = self.pos;
        let mut value = 0;
        for shift in (0..=49).step_by(7) {
            let b = self.u8()?;
            if shift == 49 && b > 15 {
                return Err(Code::Range.at(start));
            }
            value |= u64::from(b & 127) << shift;
            if b < 128 {
                if shift != 0 && b == 0 {
                    return Err(Code::NonCanonical.at(start));
                }
                return Ok(value);
            }
        }
        Err(Code::Range.at(start))
    }
    pub fn svar(&mut self) -> Result<i64> {
        let z = self.uvar()?;
        let half = (z >> 1) as i64;
        Ok(if z & 1 == 0 { half } else { !half })
    }
}

use crate::{Error, Result};

pub(super) const UNDEFINED: u64 = u64::MAX;

pub(super) struct Bytes<'a>(pub &'a [u8]);

impl<'a> Bytes<'a> {
    pub fn array<const N: usize>(&mut self) -> Result<[u8; N]> {
        self.take(N)?.try_into().map_err(|_| Error::Malformed)
    }

    pub fn take(&mut self, len: usize) -> Result<&'a [u8]> {
        let (head, tail) = self.0.split_at_checked(len).ok_or(Error::Malformed)?;
        self.0 = tail;
        Ok(head)
    }

    pub fn byte(&mut self) -> Result<u8> {
        Ok(self.array::<1>()?[0])
    }

    pub fn u16(&mut self) -> Result<u16> {
        Ok(u16::from_le_bytes(self.array()?))
    }

    pub fn u32(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.array()?))
    }

    pub fn u64(&mut self) -> Result<u64> {
        Ok(u64::from_le_bytes(self.array()?))
    }

    pub fn zeros(&mut self, len: usize) -> Result<()> {
        if self.take(len)?.iter().any(|&byte| byte != 0) {
            return Err(Error::Malformed);
        }
        Ok(())
    }

    pub fn padding(self) -> Result<()> {
        if self.0.len() > 7 || self.0.iter().any(|&byte| byte != 0) {
            return Err(Error::Malformed);
        }
        Ok(())
    }

    pub fn finish(self) -> Result<()> {
        if self.0.is_empty() {
            Ok(())
        } else {
            Err(Error::Malformed)
        }
    }
}

pub(super) fn name(bytes: &[u8]) -> Result<&str> {
    if bytes.is_empty()
        || bytes.len() > 255
        || bytes
            .iter()
            .any(|byte| byte.is_ascii_control() || *byte == b'/')
    {
        return Err(Error::Malformed);
    }
    std::str::from_utf8(bytes).map_err(|_| Error::Malformed)
}

pub(super) fn unique<T>(slot: &mut Option<T>, value: T) -> Result<()> {
    if slot.replace(value).is_some() {
        return Err(Error::Malformed);
    }
    Ok(())
}

// HDF5's metadata checksum is Jenkins lookup3, hashlittle with seed zero.
pub(super) fn checksum(data: &[u8]) -> u32 {
    let mut a = 0xdead_beefu32.wrapping_add(data.len() as u32);
    let mut b = a;
    let mut c = a;
    let mut rest = data;
    while rest.len() > 12 {
        let (block, tail) = rest.split_at(12);
        rest = tail;
        let mut bytes = Bytes(block);
        a = a.wrapping_add(bytes.u32().unwrap_or_default());
        b = b.wrapping_add(bytes.u32().unwrap_or_default());
        c = c.wrapping_add(bytes.u32().unwrap_or_default());
        a = a.wrapping_sub(c) ^ c.rotate_left(4);
        c = c.wrapping_add(b);
        b = b.wrapping_sub(a) ^ a.rotate_left(6);
        a = a.wrapping_add(c);
        c = c.wrapping_sub(b) ^ b.rotate_left(8);
        b = b.wrapping_add(a);
        a = a.wrapping_sub(c) ^ c.rotate_left(16);
        c = c.wrapping_add(b);
        b = b.wrapping_sub(a) ^ a.rotate_left(19);
        a = a.wrapping_add(c);
        c = c.wrapping_sub(b) ^ b.rotate_left(4);
        b = b.wrapping_add(a);
    }
    if rest.is_empty() {
        return c;
    }
    let mut last = [0; 12];
    last[..rest.len()].copy_from_slice(rest);
    let mut bytes = Bytes(&last);
    a = a.wrapping_add(bytes.u32().unwrap_or_default());
    b = b.wrapping_add(bytes.u32().unwrap_or_default());
    c = c.wrapping_add(bytes.u32().unwrap_or_default());
    c = (c ^ b).wrapping_sub(b.rotate_left(14));
    a = (a ^ c).wrapping_sub(c.rotate_left(11));
    b = (b ^ a).wrapping_sub(a.rotate_left(25));
    c = (c ^ b).wrapping_sub(b.rotate_left(16));
    a = (a ^ c).wrapping_sub(c.rotate_left(4));
    b = (b ^ a).wrapping_sub(a.rotate_left(14));
    (c ^ b).wrapping_sub(b.rotate_left(24))
}

pub(super) fn checked_metadata(data: &[u8]) -> Result<&[u8]> {
    let (body, tail) = data
        .split_at_checked(data.len().saturating_sub(4))
        .ok_or(Error::Malformed)?;
    if Bytes(tail).u32()? != checksum(body) {
        return Err(Error::Checksum);
    }
    Ok(body)
}

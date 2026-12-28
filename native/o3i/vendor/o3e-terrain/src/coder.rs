//! Adaptive binary range coder. Integers only, the same bytes on every
//! platform. A bit's probability is the mean of a fast and a slow estimate.

pub(crate) const HALF: u32 = 1 << 14;
const TOP: u32 = 1 << 24;

#[derive(Clone, Copy)]
pub(crate) struct Model {
    fast: u16,
    slow: u16,
}

impl Model {
    pub const NEW: Model = Model {
        fast: 1 << 14,
        slow: 1 << 14,
    };

    /// Probability of a set bit, in 1/32768.
    fn p(self) -> u32 {
        ((u32::from(self.fast) + u32::from(self.slow)) >> 1).clamp(32, 32736)
    }

    fn learn(&mut self, bit: bool) {
        if bit {
            self.fast += (32767 - self.fast) >> 4;
            self.slow += (32767 - self.slow) >> 7;
        } else {
            self.fast -= self.fast >> 4;
            self.slow -= self.slow >> 7;
        }
    }
}

/// One side of the coder. Reading and writing share all code above the bits,
/// so the two cannot drift apart.
pub(crate) trait Bits {
    fn bit(&mut self, p: u32, bit: bool) -> bool;

    fn learned(&mut self, m: &mut Model, bit: bool) -> bool {
        let bit = self.bit(m.p(), bit);
        m.learn(bit);
        bit
    }
}

pub(crate) struct Reader<'a> {
    data: &'a [u8],
    at: usize,
    range: u32,
    code: u32,
}

impl<'a> Reader<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        let mut r = Reader {
            data,
            at: 0,
            range: u32::MAX,
            code: 0,
        };
        for _ in 0..4 {
            r.code = r.code << 8 | r.next();
        }
        r
    }

    /// The writer leaves out zero bytes at the end.
    fn next(&mut self) -> u32 {
        let b = self.data.get(self.at).copied().unwrap_or(0);
        self.at += 1;
        u32::from(b)
    }

    /// Every byte was used, and none was left out that should not be there.
    pub fn whole(&self) -> bool {
        self.data.len() <= self.at && self.data.last() != Some(&0)
    }
}

impl Bits for Reader<'_> {
    fn bit(&mut self, p: u32, _: bool) -> bool {
        let bound = (self.range >> 15) * p;
        let bit = self.code < bound;
        if bit {
            self.range = bound;
        } else {
            self.code -= bound;
            self.range -= bound;
        }
        while self.range < TOP {
            self.range <<= 8;
            self.code = self.code << 8 | self.next();
        }
        bit
    }
}

pub(crate) struct Writer {
    out: Vec<u8>,
    low: u64,
    range: u32,
    /// The last byte, still open to a carry, and the 255s after it.
    cache: u8,
    open: u64,
}

impl Writer {
    pub fn new() -> Self {
        Writer {
            out: Vec::new(),
            low: 0,
            range: u32::MAX,
            cache: 0,
            open: 1,
        }
    }

    fn shift(&mut self) {
        if self.low < 0xFF00_0000 || self.low > 0xFFFF_FFFF {
            let carry = (self.low >> 32) as u8;
            self.out.push(self.cache.wrapping_add(carry));
            for _ in 1..self.open {
                self.out.push(0xFF_u8.wrapping_add(carry));
            }
            self.open = 0;
            self.cache = (self.low >> 24) as u8;
        }
        self.open += 1;
        self.low = (self.low & 0x00FF_FFFF) << 8;
    }

    pub fn finish(mut self) -> Vec<u8> {
        for _ in 0..5 {
            self.shift();
        }
        // The first byte is always zero: nothing ever carries into it.
        self.out.remove(0);
        while self.out.last() == Some(&0) {
            self.out.pop();
        }
        self.out
    }
}

impl Bits for Writer {
    fn bit(&mut self, p: u32, bit: bool) -> bool {
        let bound = (self.range >> 15) * p;
        if bit {
            self.range = bound;
        } else {
            self.low += u64::from(bound);
            self.range -= bound;
        }
        while self.range < TOP {
            self.range <<= 8;
            self.shift();
        }
        bit
    }
}

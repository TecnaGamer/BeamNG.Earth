//! Bound the allocations that persist between Vorbis packets. In 0.6.1
//! the Ogg mapper appends each setup header to the track's extra data, and
//! the codec limits each codebook independently. Cap setup headers per
//! logical stream and the sum of expanded books before decoder creation.

use super::Failure;
use std::io::{self, Cursor, Read};
use symphonia::core::checksum::Crc32;
use symphonia::core::io::{BitReaderRtl, Monitor, ReadBitsRtl};

// One station carries one logical audio stream. Validate page boundaries
// (including CRC) before the mapper sees them so both agree on packet starts.
// The demuxer still owns timestamps, packet assembly and gapless trimming.
pub(super) struct Pages<'a, R> {
    window: &'a super::ReadWindow,
    source: R,
    page: Cursor<Vec<u8>>,
    serial: Option<[u8; 4]>,
    sequence: u32,
    ended: bool,
    packet_len: usize,
    setup_seen: bool,
}

impl<'a, R: Read> Pages<'a, R> {
    pub(super) fn new(source: R, window: &'a super::ReadWindow) -> Self {
        Self {
            source,
            window,
            page: Cursor::new(Vec::new()),
            serial: None,
            sequence: 0,
            ended: false,
            packet_len: 0,
            setup_seen: false,
        }
    }

    fn refill(&mut self) -> io::Result<bool> {
        let malformed = || io::Error::other(Failure::InvalidAudio);
        let mut head = [0; 27];
        if self.source.read(&mut head[..1])? == 0 {
            return Ok(false);
        }
        self.source.read_exact(&mut head[1..])?;
        let flags = head[5];
        let serial = [head[14], head[15], head[16], head[17]];
        let sequence = u32::from_le_bytes([head[18], head[19], head[20], head[21]]);
        if self.ended {
            self.serial = None;
            self.setup_seen = false;
        }
        if !head.starts_with(b"OggS\0")
            || flags & !7 != 0
            || (flags & 2 != 0) != self.serial.is_none()
            || self
                .serial
                .is_some_and(|old| old != serial || sequence == self.sequence.wrapping_sub(1))
        {
            return Err(malformed());
        }
        // Live relays send the initial headers followed by the current page,
        // so the sequence may jump by millions. As in the Ogg demuxer,
        // discard a partial packet on a gap and skip any orphan continuation.
        if flags & 1 == 0 || sequence != self.sequence || sequence == 0 {
            self.packet_len = 0;
        }
        let mut orphan = flags & 1 != 0 && self.packet_len == 0;
        self.ended = flags & 4 != 0;
        self.serial = Some(serial);
        self.sequence = sequence.wrapping_add(1);
        let crc = u32::from_le_bytes([head[22], head[23], head[24], head[25]]);
        let n = usize::from(head[26]);
        let page = self.page.get_mut();
        page.clear();
        page.extend_from_slice(&head);
        page.resize(27 + n, 0);
        self.source.read_exact(&mut page[27..])?;
        let payload_start = page.len();
        let payload_len: usize = page[27..].iter().map(|&n| usize::from(n)).sum();
        page.resize(payload_start + payload_len, 0);
        self.source.read_exact(&mut page[payload_start..])?;
        head[22..26].fill(0);
        let mut check = Crc32::new(0);
        check.process_buf_bytes(&head);
        check.process_buf_bytes(&page[27..]);
        if check.crc() != crc {
            return Err(malformed());
        }

        let (header, mut payload) = page.split_at(payload_start);
        for &len in &header[27..] {
            let (part, rest) = payload
                .split_at_checked(usize::from(len))
                .ok_or_else(malformed)?;
            payload = rest;
            if orphan {
                orphan = len == 255;
                continue;
            }
            if self.packet_len == 0 && part.starts_with(b"\x05vorbis") {
                if self.setup_seen {
                    return Err(malformed());
                }
                self.setup_seen = true;
            }
            self.packet_len += part.len();
            if self.packet_len > super::READ_BUDGET {
                return Err(io::Error::other(Failure::Limit));
            }
            if len < 255 {
                self.packet_len = 0;
            }
        }
        if self.ended && self.packet_len != 0 {
            return Err(malformed());
        }
        self.page.set_position(0);
        Ok(true)
    }
}

impl<R: Read> Read for Pages<'_, R> {
    fn read(&mut self, dst: &mut [u8]) -> io::Result<usize> {
        if dst.is_empty() {
            return Ok(0);
        }
        if let Some(e) = self.window.failure.get() {
            return Err(io::Error::other(*e));
        }
        if self.page.position() == self.page.get_ref().len() as u64 {
            match self.refill() {
                Ok(true) => (),
                Ok(false) => return Ok(0),
                Err(e) => {
                    let reason = *self
                        .window
                        .failure
                        .get_or_init(|| self.window.input_error(e));
                    return Err(io::Error::other(reason));
                }
            }
        }
        self.page.read(dst)
    }
}

// Ogg supplies the 30-byte identification packet followed by the setup
// packet. Walk only its codebook section, without allocating. A radio slot
// admits 1M combined scalar entries and vector components (~4 MiB of VQ).
pub(super) fn check_setup(extra: &[u8]) -> Result<(), Failure> {
    let channels = extra.get(11).copied().ok_or(Failure::InvalidAudio)?;
    if !super::valid_channels(usize::from(channels)) {
        return Err(Failure::Limit);
    }
    let setup = extra
        .get(30..)
        .and_then(|s| s.strip_prefix(b"\x05vorbis"))
        .ok_or(Failure::InvalidAudio)?;
    let mut bits = BitReaderRtl::new(setup);
    let mut capacity = 1_048_576_u32;
    for _ in 0..=bits.read_bits_leq32(8)? {
        if bits.read_bits_leq32(24)? != 0x564342 {
            return Err(Failure::InvalidAudio);
        }
        let dim = bits.read_bits_leq32(16)?;
        let entries = bits.read_bits_leq32(24)?;
        if !(1..=32).contains(&dim) || !(1..=131072).contains(&entries) {
            return Err(Failure::Limit);
        }
        capacity = capacity.checked_sub(entries).ok_or(Failure::Limit)?;
        if bits.read_bool()? {
            // ordered runs of equal codeword lengths
            let first_length = bits.read_bits_leq32(5)? + 1;
            let mut left = entries;
            for _ in first_length..=32 {
                let n = bits.read_bits_leq32(u32::BITS - left.leading_zeros())?;
                left = left.checked_sub(n).ok_or(Failure::InvalidAudio)?;
                if left == 0 {
                    break;
                }
            }
            if left != 0 {
                return Err(Failure::InvalidAudio);
            }
        } else if bits.read_bool()? {
            // sparse, one presence bit per entry
            for _ in 0..entries {
                if bits.read_bool()? {
                    bits.ignore_bits(5)?;
                }
            }
        } else {
            bits.ignore_bits(5 * entries)?;
        }
        let lookup = bits.read_bits_leq32(4)?;
        if lookup == 0 {
            continue;
        }
        let expanded = entries * dim;
        capacity = capacity.checked_sub(expanded).ok_or(Failure::Limit)?;
        let stored = match lookup {
            1 => {
                // Greatest integer v for which v^dim <= entries (Vorbis I, 9.2.3).
                // Match the pinned decoder's rounding and reject ambiguous sizes.
                let n = (entries as f32).powf(1.0 / dim as f32).floor() as u32;
                if n.checked_pow(dim).is_none_or(|v| v > entries)
                    || (n + 1).checked_pow(dim).is_some_and(|v| v <= entries)
                {
                    return Err(Failure::InvalidAudio);
                }
                n
            }
            2 => expanded,
            _ => return Err(Failure::InvalidAudio),
        };
        bits.ignore_bits(64)?;
        let width = bits.read_bits_leq32(4)? + 1;
        bits.ignore_bits(1 + stored * width)?;
    }
    Ok(())
}

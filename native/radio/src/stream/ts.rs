//! Demux one complete, packet-aligned HLS TS segment. Follow the first PAT
//! program and its first ADTS (type 0x0f) stream. Output is a concatenation of
//! complete, original ADTS frames. A broken segment returns no partial audio.

use super::sniff::adts;

pub const MAX_SEGMENT_BYTES: usize = 4 * 1024 * 1024;
const PACKET: usize = 188;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    SegmentTooLarge,
    InvalidPacket,
    Scrambled,
    TransportError,
    Continuity { pid: u16 },
    InvalidSection,
    SectionCrc,
    MissingPat,
    MissingPmt,
    NoAdtsStream,
    ProgramChanged,
    InvalidPes,
    TruncatedPes,
    InvalidAdts,
}

struct Packet<'a> {
    pid: u16,
    counter: u8,
    start: bool,
    discontinuity: bool,
    payload: Option<&'a [u8]>,
}

fn packet(bytes: &[u8]) -> Result<Packet<'_>, Error> {
    let [0x47, hi, lo, flags, rest @ ..] = bytes else {
        return Err(Error::InvalidPacket);
    };
    if hi & 0x80 != 0 {
        return Err(Error::TransportError);
    }
    if flags & 0xc0 != 0 {
        return Err(Error::Scrambled);
    }
    let (payload, discontinuity) = match (flags >> 4) & 3 {
        1 => (Some(rest), false),
        mode @ (2 | 3) => {
            let (&len, tail) = rest.split_first().ok_or(Error::InvalidPacket)?;
            let (field, data) = tail
                .split_at_checked(usize::from(len))
                .ok_or(Error::InvalidPacket)?;
            if (mode == 2) != data.is_empty() {
                return Err(Error::InvalidPacket);
            }
            (
                (mode == 3).then_some(data),
                field.first().is_some_and(|b| b & 0x80 != 0),
            )
        }
        _ => return Err(Error::InvalidPacket),
    };
    Ok(Packet {
        pid: (u16::from(hi & 31) << 8) | u16::from(*lo),
        counter: flags & 15,
        start: hi & 0x40 != 0,
        discontinuity,
        payload,
    })
}

#[derive(Default)]
struct Continuity<'a> {
    last: Option<(u8, &'a [u8])>,
}
impl<'a> Continuity<'a> {
    fn duplicate(&mut self, p: &Packet<'_>, bytes: &'a [u8]) -> Result<bool, Error> {
        if self.last == Some((p.counter, bytes)) {
            return Ok(true);
        }
        if p.discontinuity {
            self.last = None;
        }
        if p.payload.is_some() {
            if self.last.is_some_and(|(n, _)| (n + 1) % 16 != p.counter) {
                return Err(Error::Continuity { pid: p.pid });
            }
            self.last = Some((p.counter, bytes));
        }
        Ok(false)
    }
}

// A PSI section can span packets. PUSI's pointer marks the first new section;
// the bytes before it may finish the old one. PSI stuffing starts with 0xff.
#[derive(Default)]
struct Sections {
    partial: Vec<u8>,
}
impl Sections {
    fn consume(
        &mut self,
        mut data: &[u8],
        allow_new: bool,
        emit: &mut impl FnMut(&[u8]) -> Result<(), Error>,
    ) -> Result<(), Error> {
        while !data.is_empty() {
            if self.partial.is_empty() && (!allow_new || data.first() == Some(&0xff)) {
                return if data.iter().all(|&b| b == 0xff) {
                    Ok(())
                } else {
                    Err(Error::InvalidSection)
                };
            }
            let total = match self.partial.as_slice() {
                [_, hi, lo, ..] => {
                    let len = (usize::from(hi & 15) << 8) | usize::from(*lo);
                    if !(9..=1021).contains(&len) || hi & 0xf0 != 0xb0 {
                        return Err(Error::InvalidSection);
                    }
                    3 + len
                }
                _ => 3,
            };
            let (part, rest) = data.split_at(data.len().min(total - self.partial.len()));
            self.partial.extend_from_slice(part);
            data = rest;
            if total > 3 && self.partial.len() == total {
                emit(&self.partial)?;
                self.partial.clear();
            }
        }
        Ok(())
    }

    fn feed(
        &mut self,
        p: &Packet<'_>,
        mut emit: impl FnMut(&[u8]) -> Result<(), Error>,
    ) -> Result<(), Error> {
        if p.discontinuity {
            self.partial.clear();
        }
        let Some(data) = p.payload else { return Ok(()) };
        if p.start {
            let (&pointer, tail) = data.split_first().ok_or(Error::InvalidSection)?;
            let (old, new) = tail
                .split_at_checked(usize::from(pointer))
                .ok_or(Error::InvalidSection)?;
            if !self.partial.is_empty() {
                self.consume(old, false, &mut emit)?;
                if !self.partial.is_empty() {
                    return Err(Error::InvalidSection);
                }
            }
            self.consume(new, true, &mut emit)
        } else if !self.partial.is_empty() {
            self.consume(data, false, &mut emit)
        } else {
            // Started in the middle of a table. Wait for its next start.
            Ok(())
        }
    }
}

fn crc32_mpeg(bytes: &[u8]) -> u32 {
    let mut crc = u32::MAX;
    for &byte in bytes {
        crc ^= u32::from(byte) << 24;
        for _ in 0..8 {
            crc = if crc >> 31 == 0 {
                crc << 1
            } else {
                (crc << 1) ^ 0x04c11db7
            };
        }
    }
    crc
}

struct Table<'a> {
    id: u16,
    current: bool,
    entries: &'a [u8],
}
fn table(bytes: &[u8], expected: u8) -> Result<Table<'_>, Error> {
    let [kind, _, _, hi, lo, version, section, last, data @ ..] = bytes else {
        return Err(Error::InvalidSection);
    };
    if *kind != expected || section > last {
        return Err(Error::InvalidSection);
    }
    let entries = data
        .len()
        .checked_sub(4)
        .and_then(|n| data.get(..n))
        .ok_or(Error::InvalidSection)?;
    if crc32_mpeg(bytes) != 0 {
        return Err(Error::SectionCrc);
    }
    Ok(Table {
        id: u16::from_be_bytes([*hi, *lo]),
        current: version & 1 != 0,
        entries,
    })
}

fn pat(bytes: &[u8]) -> Result<Option<(u16, u16)>, Error> {
    let t = table(bytes, 0)?;
    if !t.current {
        return Ok(None);
    }
    let mut programs = t.entries.chunks_exact(4);
    if !programs.remainder().is_empty() {
        return Err(Error::InvalidSection);
    }
    Ok(programs.find_map(|entry| {
        let [hi, lo, p, q] = *entry else { return None };
        let program = u16::from_be_bytes([hi, lo]);
        (program != 0).then_some((program, u16::from_be_bytes([p & 31, q])))
    }))
}

fn pmt(bytes: &[u8], program: u16) -> Result<Option<u16>, Error> {
    let t = table(bytes, 2)?;
    if !t.current || t.id != program {
        return Ok(None);
    }
    let [_, _, hi, lo, tail @ ..] = t.entries else {
        return Err(Error::InvalidSection);
    };
    let mut entries = tail
        .get(usize::from(u16::from_be_bytes([hi & 15, *lo]))..)
        .ok_or(Error::InvalidSection)?;
    let mut audio = None;
    while !entries.is_empty() {
        let [kind, p, q, hi, lo, tail @ ..] = entries else {
            return Err(Error::InvalidSection);
        };
        entries = tail
            .get(usize::from(u16::from_be_bytes([hi & 15, *lo]))..)
            .ok_or(Error::InvalidSection)?;
        if *kind == 0x0f && audio.is_none() {
            audio = Some(u16::from_be_bytes([p & 31, *q]));
        }
    }
    audio.map(Some).ok_or(Error::NoAdtsStream)
}

struct Audio {
    pes_start: Option<usize>,
    frames: Vec<u8>,
    validated: usize,
}

impl Audio {
    fn finish_pes(&mut self) -> Result<(), Error> {
        let Some(start) = self.pes_start.take() else {
            return Ok(());
        };
        let pes = self.frames.get_mut(start..).ok_or(Error::InvalidPes)?;
        let [0, 0, 1, id, hi, lo, flags, _, opt_len, ..] = *pes else {
            return Err(Error::InvalidPes);
        };
        if !(0xc0..=0xdf).contains(&id) || flags & 0xf0 != 0x80 {
            return Err(Error::InvalidPes);
        }
        let declared = usize::from(u16::from_be_bytes([hi, lo]));
        let header = 9 + usize::from(opt_len);
        let payload_len = pes.len().checked_sub(header).ok_or(Error::TruncatedPes)?;
        if declared != 0 && declared + 6 != pes.len() {
            return Err(Error::TruncatedPes);
        }
        // Compact just this PES. A frame can continue across the removed header.
        pes.copy_within(header.., 0);
        self.frames.truncate(start + payload_len);
        Ok(())
    }

    fn check_frames(&mut self) -> Result<(), Error> {
        let mut bytes = self
            .frames
            .get(self.validated..)
            .ok_or(Error::InvalidAdts)?;
        while !bytes.is_empty() {
            let h = adts(bytes).ok_or(Error::InvalidAdts)?;
            bytes = bytes.get(h.len..).ok_or(Error::InvalidAdts)?;
        }
        self.validated = self.frames.len();
        Ok(())
    }

    fn feed(&mut self, p: &Packet<'_>) -> Result<(), Error> {
        if p.start || p.discontinuity {
            self.finish_pes()?;
        }
        if p.discontinuity {
            self.check_frames()?;
        }
        if let Some(data) = p.payload {
            if p.start {
                self.pes_start = Some(self.frames.len());
            }
            if self.pes_start.is_none() {
                return Err(Error::InvalidPes);
            }
            self.frames.extend_from_slice(data);
        }
        Ok(())
    }
}

pub fn demux_adts(segment: &[u8]) -> Result<Vec<u8>, Error> {
    if segment.len() > MAX_SEGMENT_BYTES {
        return Err(Error::SegmentTooLarge);
    }
    let packets = segment.chunks_exact(PACKET);
    if !packets.remainder().is_empty() {
        return Err(Error::InvalidPacket);
    }
    let (mut pat_sections, mut pmt_sections) = (Sections::default(), Sections::default());
    let (mut pat_cc, mut pmt_cc, mut audio_cc) = (
        Continuity::default(),
        Continuity::default(),
        Continuity::default(),
    );
    let mut program = None;
    let mut audio_pid = None;
    // Packet payloads are disjoint slices of the capped segment. Compaction
    // only shortens this buffer, so it never reallocates.
    let mut audio = Audio {
        pes_start: None,
        frames: Vec::with_capacity(segment.len()),
        validated: 0,
    };
    for bytes in packets {
        let p = packet(bytes)?;
        if p.pid == 0 {
            if pat_cc.duplicate(&p, bytes)? {
                continue;
            }
            pat_sections.feed(&p, |s| {
                if let Some(entry) = pat(s)? {
                    if program.is_some_and(|old| old != entry) {
                        return Err(Error::ProgramChanged);
                    }
                    program = Some(entry);
                }
                Ok(())
            })?;
        } else if let Some((number, _)) = program.filter(|&(_, pid)| pid == p.pid) {
            if pmt_cc.duplicate(&p, bytes)? {
                continue;
            }
            pmt_sections.feed(&p, |s| {
                if let Some(pid) = pmt(s, number)? {
                    if audio_pid.is_some_and(|old| old != pid) {
                        return Err(Error::ProgramChanged);
                    }
                    audio_pid = Some(pid);
                }
                Ok(())
            })?;
        } else if audio_pid == Some(p.pid) && !audio_cc.duplicate(&p, bytes)? {
            audio.feed(&p)?;
        }
    }
    if program.is_none() {
        return Err(Error::MissingPat);
    }
    if audio_pid.is_none() {
        return Err(Error::MissingPmt);
    }
    audio.finish_pes()?;
    audio.check_frames()?;
    if audio.frames.is_empty() {
        return Err(Error::InvalidAdts);
    }
    Ok(audio.frames)
}

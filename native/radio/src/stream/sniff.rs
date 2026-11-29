//! Inspect at most 64 KiB. ADTS has only a two-bit core profile and cannot
//! explicitly signal HE-AAC. A low-rate LC core (16, 22.05 or 24 kHz) is a
//! common radio SBR encoding, but genuine LC at these rates looks identical.
//! Use the AudioSpecificConfig when one is supplied separately.

pub(super) const SNIFF_BYTES: usize = 64 * 1024;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Format {
    Mp3,
    /// The ID3 tag occupies the entire sniff budget. The audio codec is unknown.
    Id3Only,
    AacLc,
    HeAac,
    Latm,
    OggVorbis,
    OggOpus,
    OggFlac,
    Flac,
    MpegTs,
    Hls,
    M3u,
    Pls,
    Html,
    Unknown,
}

pub(super) struct Adts {
    pub len: usize,
    profile: u8,
    rate_index: u8,
}

pub(super) fn adts(bytes: &[u8]) -> Option<Adts> {
    let [0xff, flags, profile_rate, hi, mid, lo, _, ..] = *bytes else {
        return None;
    };
    let rate_index = (profile_rate >> 2) & 15;
    if flags & 0xf6 != 0xf0 || rate_index > 12 {
        return None;
    }
    let len = (usize::from(hi & 3) << 11) | (usize::from(mid) << 3) | usize::from(lo >> 5);
    let header = if flags & 1 == 0 { 9 } else { 7 };
    (len > header).then_some(Adts {
        len,
        profile: profile_rate >> 6,
        rate_index,
    })
}

fn adts_format(header: &Adts) -> Format {
    match (header.profile, header.rate_index) {
        (1, 6..=8) => Format::HeAac,
        (1, _) => Format::AacLc,
        _ => Format::Unknown,
    }
}

struct Bits<'a> {
    bytes: &'a [u8],
    pos: usize,
}
impl Bits<'_> {
    fn take(&mut self, n: u8) -> Option<u32> {
        let mut v = 0;
        for _ in 0..n {
            let bit = (self.bytes.get(self.pos / 8)? >> (7 - self.pos % 8)) & 1;
            v = (v << 1) | u32::from(bit);
            self.pos += 1;
        }
        Some(v)
    }
    fn rate(&mut self) -> Option<()> {
        match self.take(4)? {
            0..=12 => Some(()),
            15 if self.take(24)? > 0 => Some(()),
            _ => None,
        }
    }
}

/// Read MPEG-4 AudioSpecificConfig, including explicit SBR (5), PS (29) and
/// the backwards-compatible SBR sync extension following an LC configuration.
pub fn audio_specific_config(bytes: &[u8]) -> Option<Format> {
    let mut b = Bits { bytes, pos: 0 };
    let object = b.take(5)?;
    b.rate()?;
    let channels = b.take(4)?;
    if channels > 7 {
        return None;
    }
    if matches!(object, 5 | 29) {
        b.rate()?;
        return (b.take(5)? == 2).then_some(Format::HeAac);
    }
    if object != 2 {
        return None;
    }
    b.take(1)?; // frameLengthFlag
    if b.take(1)? != 0 {
        b.take(14)?;
    } // coreCoderDelay
    let extension_flag = b.take(1)?;
    // A program_config_element has variable length. Do not search arbitrary
    // trailing data for a sync word when its position is unknown.
    if channels != 0 {
        if extension_flag != 0 {
            b.take(1)?;
        } // extensionFlag3
        if b.take(11) == Some(0x2b7) && b.take(5)? == 5 && b.take(1)? == 1 {
            b.rate()?;
            return Some(Format::HeAac);
        }
    }
    Some(Format::AacLc)
}

// Return the MPEG Layer III frame size. Two correctly spaced headers let us
// recognize a live stream whose first bytes are in the middle of a frame.
fn mp3_size(bytes: &[u8]) -> Option<usize> {
    let [0xff, flags, rates, _, ..] = *bytes else {
        return None;
    };
    if flags & 0xe6 != 0xe2 {
        return None;
    }
    let version = (flags >> 3) & 3;
    let rate = [44100, 48000, 32000]
        .get(usize::from((rates >> 2) & 3))
        .copied()?;
    let index = usize::from(rates >> 4);
    let (scale, kbps) = match version {
        3 => (
            144000,
            [
                0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320,
            ]
            .get(index)?,
        ),
        2 | 0 => (
            if version == 2 { 144000 } else { 288000 },
            [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160].get(index)?,
        ),
        _ => return None,
    };
    (*kbps > 0).then_some(scale * kbps / rate + usize::from((rates >> 1) & 1))
}

fn ogg(bytes: &[u8]) -> Format {
    let Some(&count) = bytes.get(26) else {
        return Format::Unknown;
    };
    let end = 27 + usize::from(count);
    let Some(lacing) = bytes.get(27..end) else {
        return Format::Unknown;
    };
    let mut len = 0;
    for &n in lacing {
        len += usize::from(n);
        if n != 255 {
            break;
        }
    }
    let payload = bytes.get(end..).unwrap_or_default();
    let first = payload.get(..len.min(payload.len())).unwrap_or_default();
    if first.starts_with(b"OpusHead") {
        Format::OggOpus
    } else if first.starts_with(b"\x01vorbis") {
        Format::OggVorbis
    } else if first.starts_with(b"\x7fFLAC") || first.starts_with(b"fLaC") {
        Format::OggFlac
    } else {
        Format::Unknown
    }
}

fn starts_ci(bytes: &[u8], prefix: &[u8]) -> bool {
    bytes
        .get(..prefix.len())
        .is_some_and(|b| b.eq_ignore_ascii_case(prefix))
}

pub fn sniff(bytes: &[u8]) -> Format {
    let bytes = bytes.get(..SNIFF_BYTES).unwrap_or(bytes);
    let mut data = bytes;
    let tagged = bytes.starts_with(b"ID3");
    if tagged {
        // A complete tag can precede packed ADTS in HLS. ID3 without a visible
        // audio header retains the conventional MP3 classification.
        if let Some(size) = bytes.get(6..10).filter(|s| s.iter().all(|b| *b < 128)) {
            let n = size.iter().fold(0usize, |n, &b| (n << 7) | usize::from(b));
            let footer = if bytes.get(3) == Some(&4) && bytes.get(5).is_some_and(|b| b & 16 != 0) {
                10
            } else {
                0
            };
            let end = 10 + n + footer;
            if end >= SNIFF_BYTES {
                return Format::Id3Only;
            }
            data = bytes.get(end..).unwrap_or_default();
        } else {
            return Format::Mp3;
        }
    }
    if data.starts_with(b"OggS\0") {
        return ogg(data);
    }
    if data.starts_with(b"fLaC") {
        return Format::Flac;
    }
    if matches!(data, [0x47, _, _, flags, ..] if flags & 0x30 != 0) && data.get(188) == Some(&0x47)
    {
        return Format::MpegTs;
    }
    let text = data
        .strip_prefix(b"\xef\xbb\xbf")
        .unwrap_or(data)
        .trim_ascii_start();
    if [b"<!doctype html".as_slice(), b"<html", b"<head", b"<body"]
        .iter()
        .any(|p| starts_ci(text, p))
    {
        return Format::Html;
    }
    if starts_ci(text, b"[playlist]") {
        return Format::Pls;
    }
    if text.starts_with(b"#EXTM3U") {
        return if text
            .split(|&b| b == b'\n')
            .any(|l| l.trim_ascii_start().starts_with(b"#EXT-X-"))
        {
            Format::Hls
        } else {
            Format::M3u
        };
    }
    if starts_ci(text, b"http://") || starts_ci(text, b"https://") {
        return Format::M3u;
    }
    if let Some(header) = adts(data) {
        return adts_format(&header);
    }
    if mp3_size(data).is_some() || tagged {
        return Format::Mp3;
    }
    if matches!(data, [0x56, flags, _, ..] if flags & 0xe0 == 0xe0) {
        return Format::Latm;
    }

    for (offset, &b) in data.iter().enumerate().take(8192).skip(1) {
        if b != 0xff {
            continue;
        }
        let Some(tail) = data.get(offset..) else {
            break;
        };
        if let Some(h) = adts(tail) {
            if tail
                .get(h.len..)
                .and_then(adts)
                .is_some_and(|next| h.profile == next.profile && h.rate_index == next.rate_index)
            {
                return adts_format(&h);
            }
        }
        if mp3_size(tail)
            .and_then(|len| tail.get(len..))
            .and_then(mp3_size)
            .is_some()
        {
            return Format::Mp3;
        }
    }
    Format::Unknown
}

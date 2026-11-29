//! Incremental ICY deinterleaving. Audio is borrowed from each input chunk.
//! Only the current metadata block survives across calls.

pub const MAX_METAINT: usize = 64 * 1024;
pub const MAX_BLOCK: usize = 255 * 16;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    InvalidInterval,
    BlockTooLarge,
    TruncatedBlock,
}

#[derive(Debug, Eq, PartialEq)]
pub enum Event<'a> {
    Audio(&'a [u8]),
    /// An empty title explicitly clears the previous title.
    Title(String),
}

#[derive(Debug)]
pub struct Icy {
    interval: usize,
    audio_left: usize,
    metadata_left: usize,
    block: Vec<u8>,
}

impl Icy {
    pub fn new(interval: usize) -> Result<Self, Error> {
        if !(1..=MAX_METAINT).contains(&interval) {
            return Err(Error::InvalidInterval);
        }
        Ok(Self {
            interval,
            audio_left: interval,
            metadata_left: 0,
            block: Vec::new(),
        })
    }

    /// Drain the iterator before supplying the next chunk. A length byte or a
    /// metadata field can straddle any two chunks, including empty chunks.
    pub fn events<'s, 'a: 's>(
        &'s mut self,
        mut chunk: &'a [u8],
    ) -> impl Iterator<Item = Event<'a>> + 's {
        std::iter::from_fn(move || {
            while let Some((&first, tail)) = chunk.split_first() {
                if self.audio_left != 0 {
                    let (audio, rest) = chunk.split_at(self.audio_left.min(chunk.len()));
                    self.audio_left -= audio.len();
                    chunk = rest;
                    return Some(Event::Audio(audio));
                }
                if self.metadata_left == 0 {
                    chunk = tail;
                    self.metadata_left = usize::from(first) * 16;
                    self.block.reserve_exact(self.metadata_left);
                } else {
                    let (part, rest) = chunk.split_at(self.metadata_left.min(chunk.len()));
                    self.block.extend_from_slice(part);
                    self.metadata_left -= part.len();
                    chunk = rest;
                }
                if self.metadata_left == 0 {
                    self.audio_left = self.interval;
                    let title = title_field(&self.block);
                    self.block.clear();
                    if let Some(title) = title {
                        return Some(Event::Title(title));
                    }
                }
            }
            None
        })
    }

    /// Report EOF in a declared metadata block (or just before its length byte).
    pub fn finish(&self) -> Result<(), Error> {
        if self.audio_left == 0 {
            Err(Error::TruncatedBlock)
        } else {
            Ok(())
        }
    }
}

pub fn parse_title(block: &[u8]) -> Result<Option<String>, Error> {
    if block.len() > MAX_BLOCK {
        return Err(Error::BlockTooLarge);
    }
    Ok(title_field(block))
}

fn title_field(block: &[u8]) -> Option<String> {
    let mut fields = block.split(|&b| b == 0).next()?.trim_ascii();
    while !fields.is_empty() {
        let eq = fields.iter().position(|&b| matches!(b, b'=' | b';'))?;
        let (key, tail) = fields.split_at(eq);
        if let Some(rest) = tail.strip_prefix(b";") {
            fields = rest.trim_ascii_start();
            continue;
        }
        let value = tail.strip_prefix(b"=")?.trim_ascii_start();
        let (value, rest) = if let [quote @ (b'\'' | b'"'), contents @ ..] = value {
            // An apostrophe in a name is common. Only a closing quote at the
            // end of a field terminates the title.
            let end = contents.iter().enumerate().find_map(|(i, b)| {
                if b != quote {
                    return None;
                }
                let after = contents.get(i + 1..)?.trim_ascii_start();
                (after.is_empty() || after.starts_with(b";")).then_some((i, after))
            })?;
            (
                contents.get(..end.0)?,
                end.1.strip_prefix(b";").unwrap_or_default(),
            )
        } else {
            let mut parts = value.splitn(2, |&b| b == b';');
            (
                parts.next()?.trim_ascii_end(),
                parts.next().unwrap_or_default(),
            )
        };
        if key.trim_ascii().eq_ignore_ascii_case(b"StreamTitle") {
            return Some(clean(value));
        }
        fields = rest.trim_ascii_start();
    }
    None
}

fn clean(value: &[u8]) -> String {
    // TODO(S1): use crate::text::clean for the shared 128-character title policy.
    String::from_utf8_lossy(value)
        .chars()
        .filter_map(|c| match c {
            '\r' | '\n' | '\u{2028}' | '\u{2029}' => Some(' '),
            c if c.is_control() => None,
            '\u{ad}'
            | '\u{61c}'
            | '\u{200b}'..='\u{200f}'
            | '\u{202a}'..='\u{202e}'
            | '\u{2060}'..='\u{206f}'
            | '\u{feff}' => None,
            c => Some(c),
        })
        .take(128)
        .collect()
}

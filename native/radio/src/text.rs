//! Display text from untrusted directory records and stream metadata.
use crate::unicode::{is_format, nfc};

/// Maximum UTF-8 byte length of a cleaned station name.
pub const NAME_CAP: usize = 64;
/// Maximum UTF-8 byte length of a cleaned stream title.
pub const TITLE_CAP: usize = 128;

/// Byte budget for cleaning. Numeric budgets retain the display-text ceiling.
pub struct CleanLimit(usize);

impl From<usize> for CleanLimit {
    fn from(value: usize) -> Self {
        Self(value.min(TITLE_CAP))
    }
}

#[cfg(feature = "db")]
pub(crate) const URL_LIMIT: CleanLimit = CleanLimit(crate::urlrule::MAX_URL_BYTES);

/// Replace malformed UTF-8, fold tabs and line breaks to spaces, remove controls and
/// Unicode format characters, trim, and NFC-normalize. Names and titles use
/// the 64- and 128-byte caps above, cut at UTF-8 character boundaries.
/// A bounded prefix of retained scalars supplies normalization lookahead,
/// including combining marks at the cut.
pub fn clean(input: impl AsRef<[u8]>, byte_cap: impl Into<CleanLimit>) -> String {
    let cap = byte_cap.into().0;
    if cap == 0 {
        return String::new();
    }
    // A Unicode 16 NFC scalar can represent up to four NFD scalars. The
    // extra group gives the last display character room to compose.
    let scalar_cap = 4 * (cap + 1);
    let mut kept = String::new();
    let mut count = 0;
    let mut after_cr = false;
    'chunks: for chunk in input.as_ref().utf8_chunks() {
        let replacement = (!chunk.invalid().is_empty()).then_some(char::REPLACEMENT_CHARACTER);
        for c in chunk.valid().chars().chain(replacement) {
            if count == scalar_cap {
                break 'chunks;
            }
            let crlf = after_cr && c == '\n';
            after_cr = c == '\r';
            if crlf {
                continue;
            }
            let visible = match c {
                '\t' | '\r' | '\n' | '\u{85}' | '\u{2028}' | '\u{2029}' => ' ',
                c if c.is_control() || is_format(c) => continue,
                c => c,
            };
            if count == 0 && visible.is_whitespace() {
                continue;
            }
            kept.push(visible);
            count += 1;
        }
    }
    let normalized = nfc(kept.trim_end());
    normalized
        .get(..normalized.floor_char_boundary(cap.min(normalized.len())))
        .unwrap_or_default()
        .trim_end()
        .to_owned()
}

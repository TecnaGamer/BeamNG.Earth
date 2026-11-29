//! RFC 5891/5893 host labels and RFC 3492 Punycode. Use a strict IDNA2008
//! profile: contextual code points are refused. The resolver and TLS client
//! both get the same lowercase, NFC-derived ASCII name.
use super::UrlError;
use crate::unicode::{idna_property, nfc};

const BASE: u64 = 36;
const INITIAL_N: u64 = 128;
const INITIAL_BIAS: u64 = 72;

// Packed properties in the generated Unicode table (tools/unicode_tables.py).
const LTR: u8 = 1;
const RTL: u8 = 2; // R or AL
const EUROPEAN_NUMBER: u8 = 3;
const ARABIC_NUMBER: u8 = 4;
const NONSPACING_MARK: u8 = 5;
const IS_MARK: u8 = 8;

fn threshold(k: u64, bias: u64) -> u64 {
    k.saturating_sub(bias).clamp(1, 26)
}

fn adapt(mut delta: u64, points: u64, first: bool) -> u64 {
    delta /= if first { 700 } else { 2 };
    delta += delta / points;
    let mut k = 0;
    while delta > 455 {
        delta /= BASE - 1;
        k += BASE;
    }
    k + BASE * delta / (delta + 38)
}

fn encode_digit(digit: u64) -> Option<char> {
    b"abcdefghijklmnopqrstuvwxyz0123456789"
        .get(usize::try_from(digit).ok()?)
        .copied()
        .map(char::from)
}

// Called on at most 63 Unicode scalars. Encoder deltas are bounded by
// (max scalar + 1) * 64. The decoder instead receives untrusted digits.
fn encode(label: &str) -> Option<String> {
    let points = label
        .chars()
        .map(|c| u64::from(u32::from(c)))
        .collect::<Vec<_>>();
    let mut out: String = label.chars().filter(char::is_ascii).collect();
    let basic = out.len();
    let mut handled = basic;
    if basic > 0 {
        out.push('-');
    }
    let (mut n, mut bias, mut delta) = (INITIAL_N, INITIAL_BIAS, 0);
    while handled < points.len() {
        let next = *points.iter().filter(|&&p| p >= n).min()?;
        delta += (next - n) * (handled as u64 + 1);
        n = next;
        for &point in &points {
            if point < n {
                delta += 1;
            }
            if point != n {
                continue;
            }
            let mut q = delta;
            let mut k = BASE;
            loop {
                let t = threshold(k, bias);
                if q < t {
                    break;
                }
                out.push(encode_digit(t + (q - t) % (BASE - t))?);
                q = (q - t) / (BASE - t);
                k += BASE;
            }
            out.push(encode_digit(q)?);
            bias = adapt(delta, handled as u64 + 1, handled == basic);
            delta = 0;
            handled += 1;
        }
        delta += 1;
        n += 1;
    }
    Some(out)
}

fn decode(payload: &str) -> Option<String> {
    let (basic, encoded) = payload.rsplit_once('-').unwrap_or(("", payload));
    if encoded.is_empty() {
        return None;
    }
    let mut out = basic.chars().collect::<Vec<_>>();
    let mut digits = encoded.bytes().peekable();
    let (mut n, mut bias, mut index) = (INITIAL_N, INITIAL_BIAS, 0u64);
    while digits.peek().is_some() {
        let old = index;
        let (mut weight, mut k) = (1u64, BASE);
        loop {
            let b = digits.next()?;
            let d = u64::from(match b {
                b'a'..=b'z' => b - b'a',
                b'0'..=b'9' => b - b'0' + 26,
                _ => return None,
            });
            index = index.checked_add(d.checked_mul(weight)?)?;
            let t = threshold(k, bias);
            if d < t {
                break;
            }
            weight = weight.checked_mul(BASE - t)?;
            k += BASE;
        }
        let count = out.len() as u64 + 1;
        // No valid code point could have produced a larger delta. Bound it
        // before bias adaptation as well as before conversion to a scalar.
        if index / count > 0x10ffff - n {
            return None;
        }
        bias = adapt(index - old, count, old == 0);
        n += index / count;
        index %= count; // count is out.len() + 1, so insertion includes the end.
        out.insert(index as usize, char::from_u32(u32::try_from(n).ok()?)?);
        index += 1;
    }
    Some(out.into_iter().collect())
}

struct Label {
    wire: String,
    rtl: bool,
    bidi_ok: bool,
}

fn label(raw: &str) -> Option<Label> {
    // IDNA maps each scalar independently, including word-final capital sigma.
    let lower = nfc(&raw.chars().flat_map(char::to_lowercase).collect::<String>());
    let ace = lower.strip_prefix("xn--");
    let decoded;
    let u = if let Some(payload) = ace {
        if lower.len() > 63 || !lower.is_ascii() {
            return None;
        }
        decoded = decode(payload)?;
        if decoded.is_ascii() || nfc(&decoded) != decoded {
            return None;
        }
        &decoded
    } else {
        &lower
    };
    if u.is_empty()
        || u.chars().count() > 63
        || u.starts_with('-')
        || u.ends_with('-')
        || u.chars().skip(2).take(2).eq("--".chars())
    {
        return None;
    }

    let mut first = 0;
    let mut last = 0;
    let mut seen = 0u16;
    for c in u.chars() {
        let p = idna_property(c);
        let dir = p & 7;
        if dir == 0 {
            return None;
        }
        if first == 0 {
            // RFC 5891 disallows an initial combining mark.
            if p & IS_MARK != 0 {
                return None;
            }
            first = dir;
        }
        seen |= 1 << dir;
        // Trailing nonspacing marks inherit direction.
        if dir != NONSPACING_MARK {
            last = dir;
        }
    }
    let has = |dir: u8| seen & (1u16 << dir) != 0;
    let rtl = has(RTL) || has(ARABIC_NUMBER);
    let bidi_ok = if rtl {
        first == RTL
            && matches!(last, RTL | EUROPEAN_NUMBER | ARABIC_NUMBER)
            && !has(LTR)
            && !(has(EUROPEAN_NUMBER) && has(ARABIC_NUMBER))
    } else {
        first == LTR && matches!(last, LTR | EUROPEAN_NUMBER)
    };
    let wire = if u.is_ascii() {
        u.clone()
    } else {
        format!("xn--{}", encode(u)?)
    };
    if wire.len() > 63 || (ace.is_some() && wire != lower) {
        return None;
    }
    Some(Label { wire, rtl, bidi_ok })
}

pub(super) fn name(raw: &str) -> Result<String, UrlError> {
    let mapped = raw.replace(['\u{3002}', '\u{ff0e}', '\u{ff61}'], ".");
    let name = mapped.strip_suffix('.').unwrap_or(&mapped);
    let mut wire = String::new();
    let (mut rtl, mut bidi_ok) = (false, true);
    for part in name.split('.') {
        let label = label(part).ok_or(UrlError::Host)?;
        if !wire.is_empty() {
            wire.push('.');
        }
        wire.push_str(&label.wire);
        if wire.len() > 253 {
            return Err(UrlError::Host);
        }
        rtl |= label.rtl;
        bidi_ok &= label.bidi_ok;
    }
    if rtl && !bidi_ok {
        return Err(UrlError::Host);
    }
    Ok(wire)
}

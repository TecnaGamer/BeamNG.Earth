//! Text conventions shared by both command-line parsers.
use std::ffi::{OsStr, OsString};
// An option name and its '=' are ASCII. Cut the original OS string only
// after that prefix, never through a multibyte character.
#[cfg(unix)]
pub fn suffix(arg: &OsStr, offset: usize) -> OsString {
    use std::os::unix::ffi::OsStrExt;
    OsStr::from_bytes(&arg.as_bytes()[offset..]).to_owned()
}
#[cfg(windows)]
pub fn suffix(arg: &OsStr, offset: usize) -> OsString {
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    OsString::from_wide(&arg.encode_wide().skip(offset).collect::<Vec<_>>())
}

// Python 3.12 accepts Unicode decimal digits in numeric arguments. Unicode
// 15.0 decimal digit blocks are contiguous groups of ten starting at zero.
pub fn decimal_digits(text: &str) -> std::borrow::Cow<'_, str> {
    const ZEROES: &[u32] = &[
        0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6,
        0xe50, 0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90,
        0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0,
        0xff10, 0x104a0, 0x10d30, 0x11066, 0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450, 0x114d0,
        0x11650, 0x116c0, 0x11730, 0x118e0, 0x11950, 0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16a60,
        0x16ac0, 0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0,
        0x1e950, 0x1fbf0,
    ];
    if text.is_ascii() {
        return text.into();
    }
    text.chars()
        .map(|ch| {
            let n = ch as u32;
            let index = ZEROES.partition_point(|&zero| zero <= n);
            if index > 0 && n - ZEROES[index - 1] < 10 {
                (b'0' + (n - ZEROES[index - 1]) as u8) as char
            } else {
                ch
            }
        })
        .collect::<String>()
        .into()
}

pub fn quoted(arg: &OsStr) -> String {
    let s = arg.to_string_lossy();
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut text = quote.to_string();
    for ch in s.chars() {
        match ch {
            '\n' => text.push_str("\\n"),
            '\t' => text.push_str("\\t"),
            '\r' => text.push_str("\\r"),
            c if c == quote || c == '\\' => {
                text.push('\\');
                text.push(c);
            }
            c if c.is_control() => text.push_str(&format!("\\x{:02x}", c as u32)),
            c => text.push(c),
        }
    }
    text.push(quote);
    text
}

pub fn numeric(value: &str) -> Option<std::borrow::Cow<'_, str>> {
    let text = decimal_digits(value.trim());
    let bytes = text.as_bytes();
    for (i, b) in bytes.iter().enumerate() {
        if *b == b'_'
            && (i == 0
                || !bytes[i - 1].is_ascii_digit()
                || !bytes.get(i + 1).is_some_and(u8::is_ascii_digit))
        {
            return None;
        }
    }
    Some(if text.contains('_') {
        text.replace('_', "").into()
    } else {
        text
    })
}

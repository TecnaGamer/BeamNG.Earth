//! Only JSON arrays of nonempty UTF-8 strings. JS bounds length in UTF-16 units.
use crate::error::{Code::*, Error, Result};
use std::{iter::Peekable, str::Chars};

struct Parser<'a> {
    chars: Peekable<Chars<'a>>,
    len: usize,
}
impl Parser<'_> {
    fn bad(&self) -> Error {
        Material.at(self.len)
    }
    fn next(&mut self) -> Result<char> {
        let c = self.chars.next().ok_or_else(|| self.bad())?;
        self.len = self
            .len
            .checked_add(c.len_utf8())
            .ok_or_else(|| self.bad())?;
        Ok(c)
    }
    fn space(&mut self) -> Result<()> {
        while matches!(self.chars.peek(), Some(' ' | '\t' | '\r' | '\n')) {
            self.next()?;
        }
        Ok(())
    }
    fn hex(&mut self) -> Result<u32> {
        let mut u = 0;
        for _ in 0..4 {
            u = (u << 4) | self.next()?.to_digit(16).ok_or_else(|| self.bad())?;
        }
        Ok(u)
    }
    fn escape(&mut self) -> Result<char> {
        match self.next()? {
            c @ ('"' | '\\' | '/') => Ok(c),
            'b' => Ok('\u{8}'),
            'f' => Ok('\u{c}'),
            'n' => Ok('\n'),
            'r' => Ok('\r'),
            't' => Ok('\t'),
            'u' => {
                let mut u = self.hex()?;
                if (0xd800..=0xdbff).contains(&u) {
                    if self.next()? != '\\' || self.next()? != 'u' {
                        return Err(self.bad());
                    }
                    let low = self.hex()?;
                    if !(0xdc00..=0xdfff).contains(&low) {
                        return Err(self.bad());
                    }
                    u = 0x10000u32
                        .checked_add(((u & 1023) << 10) | (low & 1023))
                        .ok_or_else(|| self.bad())?;
                }
                char::from_u32(u).ok_or_else(|| self.bad())
            }
            _ => Err(self.bad()),
        }
    }
    fn string(&mut self) -> Result<String> {
        if self.next()? != '"' {
            return Err(self.bad());
        }
        let mut s = String::new();
        let mut units = 0usize;
        loop {
            let c = match self.next()? {
                '"' => break,
                '\\' => self.escape()?,
                c if c < ' ' => return Err(self.bad()),
                c => c,
            };
            units = units.checked_add(c.len_utf16()).ok_or_else(|| self.bad())?;
            if units >= 200 {
                return Err(self.bad());
            }
            s.try_reserve(c.len_utf8())
                .map_err(|_| Allocation.at(self.len))?;
            s.push(c);
        }
        if s.is_empty() {
            return Err(self.bad());
        }
        Ok(s)
    }
}
pub fn decode(b: &[u8]) -> Result<Vec<String>> {
    let text = std::str::from_utf8(b).map_err(|e| Material.at(e.valid_up_to()))?;
    let mut p = Parser {
        chars: text
            .strip_prefix('\u{feff}')
            .unwrap_or(text)
            .chars()
            .peekable(),
        len: 0,
    };
    let mut names = Vec::new();
    p.space()?;
    if p.next()? != '[' {
        return Err(p.bad());
    }
    p.space()?;
    if p.chars.peek() == Some(&']') {
        p.next()?;
    } else {
        loop {
            if names.len() >= 65536 {
                return Err(Budget.at(p.len));
            }
            names.try_reserve(1).map_err(|_| Allocation.at(p.len))?;
            names.push(p.string()?);
            p.space()?;
            match p.next()? {
                ']' => break,
                ',' => p.space()?,
                _ => return Err(p.bad()),
            }
        }
    }
    p.space()?;
    if p.chars.next().is_some() {
        return Err(p.bad());
    }
    Ok(names)
}

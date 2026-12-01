//! Small table-driven Unicode operations shared by the two bounded input fields.
#[path = "unicode_data.rs"]
mod data;

fn property(c: char, ranges: &[(u32, u32, u8)]) -> u8 {
    let n = u32::from(c);
    ranges
        .get(ranges.partition_point(|&(_, end, _)| end < n))
        .filter(|&&(start, _, _)| start <= n)
        .map_or(0, |&(_, _, value)| value)
}

pub(crate) fn is_format(c: char) -> bool {
    property(c, data::FORMAT) != 0
}
pub(crate) fn idna_property(c: char) -> u8 {
    property(c, data::IDNA)
}
fn class(c: char) -> u8 {
    property(c, data::COMBINING)
}

fn decompose(c: char, into: &mut Vec<char>) {
    let n = u32::from(c);
    if (0xac00..=0xd7a3).contains(&n) {
        let syllable = n - 0xac00;
        into.extend(char::from_u32(0x1100 + syllable / 588));
        into.extend(char::from_u32(0x1161 + (syllable % 588) / 28));
        if syllable % 28 != 0 {
            into.extend(char::from_u32(0x11a7 + syllable % 28));
        }
    } else if let Some(&(_, expansion)) = data::NFD
        .get(data::NFD.partition_point(|&(key, _)| key < n))
        .filter(|&&(key, _)| key == n)
    {
        into.extend(expansion.chars());
    } else {
        into.push(c);
    }
}

fn compose(a: char, b: char) -> Option<char> {
    let (a, b) = (u32::from(a), u32::from(b));
    if (0x1100..=0x1112).contains(&a) && (0x1161..=0x1175).contains(&b) {
        return char::from_u32(0xac00 + (a - 0x1100) * 588 + (b - 0x1161) * 28);
    }
    if (0xac00..=0xd7a3).contains(&a) && (a - 0xac00) % 28 == 0 && (0x11a8..=0x11c2).contains(&b) {
        return char::from_u32(a + b - 0x11a7);
    }
    let pair = (a, b);
    let i = data::COMPOSE.partition_point(|&(key, _)| key < pair);
    let &(_, result) = data::COMPOSE.get(i).filter(|&&(key, _)| key == pair)?;
    char::from_u32(result)
}

/// UAX #15 canonical decomposition, ordering and blocked composition.
/// Callers cap the input before normalizing. NFD expansions are pre-expanded.
pub(crate) fn nfc(s: &str) -> String {
    if s.is_ascii() {
        return s.to_owned();
    }
    let mut chars = Vec::new();
    for c in s.chars() {
        decompose(c, &mut chars);
    }
    for run in chars.split_mut(|&c| class(c) == 0) {
        run.sort_by_key(|&c| class(c));
    }
    let mut out = Vec::new();
    let mut starter = None;
    let mut last_class = 0;
    for c in chars {
        let current = class(c);
        if last_class == 0 || last_class < current {
            if let Some(base) = starter.and_then(|i: usize| out.get_mut(i)) {
                if let Some(composite) = compose(*base, c) {
                    *base = composite;
                    continue;
                }
            }
        }
        if current == 0 {
            starter = Some(out.len());
        }
        out.push(c);
        last_class = current;
    }
    out.into_iter().collect()
}

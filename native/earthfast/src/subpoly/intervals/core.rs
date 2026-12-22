//! Cross-cell part keys. A level span keeps the key of the original map
//! interval it overlaps most, even when a neighbouring cell extends it.
use std::collections::HashMap;

pub type Span = (f64, f64);

#[derive(Debug, PartialEq)]
pub enum KeyError {
    Nan,
    Overflow,
}

fn start_key(start: f64) -> Result<i128, KeyError> {
    // Python round(x) ties to even, including on negative coordinates.
    let rounded = (start * 1e6).round_ties_even();
    if rounded.is_nan() {
        return Err(KeyError::Nan);
    }
    if !rounded.is_finite() || rounded.abs() >= i128::MAX as f64 {
        return Err(KeyError::Overflow);
    }
    Ok(rounded as i128)
}

pub fn keys(pieces: &[Span], raw: &[Span], own: i64, sub: i64) -> Result<Vec<i128>, KeyError> {
    let mut seen = HashMap::<i128, i128>::new();
    let mut keys = Vec::with_capacity(pieces.len());
    for &(a, b) in pieces {
        let mut best = 0.;
        let mut mapped = None;
        for &(ra, rb) in raw {
            // Strict improvement gives ties to the first original range.
            let overlap = (if rb < b { rb } else { b }) - (if ra > a { ra } else { a });
            if overlap > best {
                best = overlap;
                mapped = Some(ra);
            }
        }
        let base = match mapped {
            Some(ra) => start_key(ra)?,
            None => start_key(a)?
                .checked_add(own as i128)
                .ok_or(KeyError::Overflow)?,
        };
        let n = seen.entry(base).or_default();
        let id = base
            .checked_mul(sub as i128)
            .and_then(|v| v.checked_add((*n).min(sub as i128 - 1)))
            .ok_or(KeyError::Overflow)?;
        keys.push(id);
        *n += 1;
    }
    Ok(keys)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_tie_and_saturated_suffix() {
        let raw = [(0., 0.5), (0.5, 1.)];
        assert_eq!(
            keys(&[(0.25, 0.75); 4], &raw, 2_000_000, 3),
            Ok(vec![0, 1, 2, 2])
        );
    }

    #[test]
    fn ties_even_and_unmapped_keys() {
        assert_eq!(
            keys(&[(0.0000005, 0.5), (0.0000015, 0.5)], &[], 2_000_000, 16),
            Ok(vec![32_000_000, 32_000_032])
        );
        assert_eq!(start_key(f64::NAN), Err(KeyError::Nan));
    }
}

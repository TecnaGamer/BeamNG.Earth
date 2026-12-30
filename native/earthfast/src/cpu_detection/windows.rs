//! Class-aware placement needs a complete, stable read. Positional placement
//! can still use whole legacy records from a shortened response.
use super::core::{self, Record};

const INSUFFICIENT_BUFFER: u32 = 122;

pub fn whole(ptr: usize, count: usize) -> bool {
    count <= ptr.saturating_mul(8)
}

/// A successful sizing call has no error code. Never use a partial Ex read,
/// even if its last byte happens to fall on a core boundary.
pub fn classes<E>(
    ptr: usize,
    (size, error): (usize, Option<u32>),
    count: impl FnOnce() -> Result<usize, E>,
    fill: impl FnOnce(usize) -> Result<Option<(usize, Vec<u8>)>, E>,
) -> Result<Option<Vec<Record>>, E> {
    if error != Some(INSUFFICIENT_BUFFER) || !(1..1 << 22).contains(&size) || !whole(ptr, count()?)
    {
        return Ok(None);
    }
    let Some((written, bytes)) = fill(size)? else {
        return Ok(None);
    };
    if written != size || bytes.len() != size {
        return Ok(None);
    }
    let rows = core::records(&bytes, ptr);
    Ok((!rows.is_empty()).then_some(rows))
}

pub fn legacy<E>(
    ptr: usize,
    stride: usize,
    (size, error): (usize, Option<u32>),
    fill: impl FnOnce(usize) -> Result<Option<(usize, Vec<u8>)>, E>,
) -> Result<(Vec<u64>, bool), E> {
    if size == 0 || !matches!(ptr, 4 | 8) || stride < ptr + 4 {
        return Ok((vec![], false));
    }
    // The old reader reserved one extra record. Keep that capacity separate
    // from the number of bytes we asked Windows to write.
    let Some((written, bytes)) = fill(size / stride + 1)? else {
        return Ok((vec![], false));
    };
    let complete = error == Some(INSUFFICIENT_BUFFER)
        && size % stride == 0
        && written == size
        && written <= bytes.len();
    let mut masks = Vec::new();
    for row in bytes.chunks_exact(stride).take(written / stride) {
        // Only RelationProcessorCore. Ignore caches, NUMA nodes and packages.
        if row[ptr..ptr + 4] == [0; 4] {
            let mut mask = [0; 8];
            mask[..ptr].copy_from_slice(&row[..ptr]);
            masks.push(u64::from_le_bytes(mask));
        }
    }
    Ok((masks, complete))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shortened_legacy_fill_keeps_groups_but_loses_trust() {
        for (ptr, stride) in [(4, 24), (8, 32)] {
            let mut data = vec![0; stride * 4];
            data[0] = 3;
            data[stride] = 12;
            data[2 * stride + ptr] = 2;
            let query = |written| {
                legacy(ptr, stride, (3 * stride, Some(122)), |n| {
                    assert_eq!(n, 4);
                    Ok::<_, ()>(Some((written, data.clone())))
                })
                .unwrap()
            };
            assert_eq!(query(3 * stride), (vec![3, 12], true));
            assert_eq!(query(2 * stride), (vec![3, 12], false));
            assert_eq!(query(2 * stride - 1), (vec![3], false));
        }
    }

    #[test]
    fn ex_never_trusts_a_partial_or_folded_mask() {
        for size in [0, 1 << 22] {
            assert_eq!(
                classes::<()>(8, (size, Some(122)), || panic!(), |_| panic!()),
                Ok(None)
            );
        }
        assert_eq!(
            classes::<()>(4, (96, Some(122)), || Ok(33), |_| panic!()),
            Ok(None)
        );
        let mut record = vec![0; 48];
        record[4] = 48;
        record[30] = 1;
        record[32] = 3;
        let query = |size| {
            classes::<()>(
                8,
                (size, Some(122)),
                || Ok(64),
                |_| Ok(Some((48, record.clone()))),
            )
            .unwrap()
        };
        assert_eq!(query(48), Some(vec![(0, 3, 0)]));
        assert_eq!(query(96), None);
    }
}

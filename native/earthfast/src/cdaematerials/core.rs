//! Stable triangle order determines the engine's first-use vertex numbering.
const BAD: &str = "tri_materials: one index into material per triangle";
pub struct Sorted {
    pub tris: Vec<i64>,
    pub ids: Vec<i64>,
}

pub fn group(tris: &[i64], ids: &[i64], nmat: usize) -> Result<Sorted, &'static str> {
    let n = ids.len();
    if tris.is_empty() {
        return Err("no triangles");
    }
    if tris.len() != 3 * n || ids.iter().any(|&k| k < 0 || k as usize >= nmat) {
        return Err(BAD);
    }
    if ids.is_sorted() {
        return Ok(Sorted {
            tris: tris.to_vec(),
            ids: ids.to_vec(),
        });
    }
    // Bound scratch space for unusually sparse catalogues.
    if nmat > n.saturating_mul(4).max(4096) {
        let mut order: Vec<usize> = (0..n).collect();
        order.sort_unstable_by_key(|&i| (ids[i], i));
        let mut out = Sorted {
            tris: Vec::with_capacity(tris.len()),
            ids: Vec::with_capacity(n),
        };
        for i in order {
            out.tris.extend_from_slice(&tris[3 * i..3 * i + 3]);
            out.ids.push(ids[i]);
        }
        return Ok(out);
    }
    let mut offsets = vec![0usize; nmat];
    for &k in ids {
        offsets[k as usize] += 1;
    }
    let mut ordered = Vec::with_capacity(n);
    for (k, offset) in offsets.iter_mut().enumerate() {
        let count = *offset;
        *offset = ordered.len();
        ordered.resize(*offset + count, k as i64);
    }
    let mut result = vec![0; tris.len()];
    for (tri, &k) in tris.chunks_exact(3).zip(ids) {
        let j = &mut offsets[k as usize];
        result[3 * *j..3 * *j + 3].copy_from_slice(tri);
        *j += 1;
    }
    Ok(Sorted {
        tris: result,
        ids: ordered,
    })
}

pub struct Pruned {
    pub used: Vec<usize>,
    pub channels: Vec<Option<Vec<i64>>>,
}

/// Indexing before pruning follows the source list's negative-index
/// convention. The final grouping still requires nonnegative material IDs.
pub fn prune(count: usize, channels: &[Option<&[i64]>]) -> Result<Option<Pruned>, (i64, usize)> {
    let mut map = vec![-1i64; count];
    let index = |k: i64| if k < 0 { k + count as i64 } else { k };
    for channel in channels.iter().flatten() {
        for &k in *channel {
            let j = index(k);
            if j < 0 || j as usize >= count {
                return Err((k, count));
            }
            map[j as usize] = 0;
        }
    }
    if map.iter().all(|&v| v == 0) {
        return Ok(None);
    }
    let mut used = Vec::new();
    for (k, v) in map.iter_mut().enumerate() {
        if *v == 0 {
            *v = used.len() as i64;
            used.push(k);
        }
    }
    let channels = channels
        .iter()
        .map(|ch| ch.map(|a| a.iter().map(|&k| map[index(k) as usize]).collect()))
        .collect();
    Ok(Some(Pruned { used, channels }))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_with_gaps_and_sparse_catalogues() {
        let tri: Vec<i64> = (0..12).collect();
        for count in [4, 100000] {
            let r = group(&tri, &[3, 1, 3, 0], count).unwrap();
            assert_eq!(r.ids, [0, 1, 3, 3]);
            assert_eq!(r.tris, [9, 10, 11, 3, 4, 5, 0, 1, 2, 6, 7, 8]);
        }
        assert!(group(&tri, &[1, 0, -1, 0], 2).is_err());
        assert!(group(&tri, &[0], 1).is_err());
    }
    #[test]
    fn preserve_material_order_across_channels() {
        let r = prune(6, &[Some(&[4, 1, 4]), None, Some(&[3, 4])])
            .unwrap()
            .unwrap();
        assert_eq!(r.used, [1, 3, 4]);
        assert_eq!(r.channels, [Some(vec![2, 0, 2]), None, Some(vec![1, 2])]);
        assert!(prune(3, &[Some(&[0, 1, 2])]).unwrap().is_none());
        assert!(prune(2, &[Some(&[2])]).is_err());
    }
}

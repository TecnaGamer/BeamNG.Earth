//! Directory traversal and read planning for a batch of PMTiles cells.
//! The archive codec and the I/O executor are supplied by the caller.
use std::collections::HashMap;
pub type Span = (u64, u64); // offset, length
pub type Request = (usize, u64); // original index, Hilbert tile id
pub type Lookup = Option<(u64, u64, bool)>; // relative offset, length, directory

#[derive(Debug, PartialEq)]
pub enum Error<E> {
    Callback(E),
    Depth,
    Offset,
    Count,
}

/// Follow a level at a time. Neighbours in a common leaf share a single
/// fetch and decode. Preserve first-appearance order for new leaf requests
/// and original index for the results, including missing and shared tiles.
pub fn locate<D, E>(
    ids: Vec<u64>,
    root: D,
    base: u64,
    mut lookup: impl FnMut(&D, &[Request]) -> Result<Vec<Lookup>, E>,
    mut leaves: impl FnMut(Vec<Span>) -> Result<Vec<D>, E>,
) -> Result<Vec<Option<Span>>, Error<E>> {
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    let mut out = vec![None; ids.len()];
    let mut level = vec![(root, ids.into_iter().enumerate().collect::<Vec<_>>())];
    for _ in 0..4 {
        let mut indices = HashMap::new();
        let mut wanted = Vec::new();
        let mut groups: Vec<Vec<Request>> = Vec::new();
        for (directory, requests) in level {
            let entries = lookup(&directory, &requests).map_err(Error::Callback)?;
            if entries.len() != requests.len() {
                return Err(Error::Count);
            }
            for (req, entry) in requests.into_iter().zip(entries) {
                let Some((off, len, leaf)) = entry else {
                    continue;
                };
                if leaf {
                    let i = *indices.entry((off, len)).or_insert_with(|| {
                        wanted.push((off, len));
                        groups.push(Vec::new());
                        groups.len() - 1
                    });
                    groups[i].push(req);
                } else {
                    let pos = base.checked_add(off).ok_or(Error::Offset)?;
                    pos.checked_add(len).ok_or(Error::Offset)?;
                    out[req.0] = Some((pos, len));
                }
            }
        }
        if wanted.is_empty() {
            return Ok(out);
        }
        let dirs = leaves(wanted).map_err(Error::Callback)?;
        if dirs.len() != groups.len() {
            return Err(Error::Count);
        }
        level = dirs.into_iter().zip(groups).collect();
    }
    Err(Error::Depth)
}

pub type Run = (u64, u64, Vec<usize>); // start, end, original indices
/// Delegate to the existing PMTiles merger. Its stable (offset, length,
/// index) ordering also decides dictionary insertion order on ties.
pub fn plan(
    where_: &[Option<Span>],
    gap: u64,
    merge: impl FnOnce(&[u64], &[u64], u64, u64) -> Vec<Run>,
) -> Vec<Run> {
    let mut offsets = Vec::with_capacity(where_.len());
    let mut lengths = Vec::with_capacity(where_.len());
    let mut keys = Vec::with_capacity(where_.len());
    for (i, item) in where_.iter().enumerate() {
        if let Some((off, len)) = item {
            offsets.push(*off);
            lengths.push(*len);
            keys.push(i);
        }
    }
    let mut runs = merge(&offsets, &lengths, gap, u64::MAX);
    for (_, _, indices) in &mut runs {
        for i in indices {
            *i = keys[*i];
        }
    }
    runs
}

pub fn valid_response(status: u16, actual: u64, wanted: u64, short: bool) -> bool {
    status == 206 && (actual == wanted || (short && actual >= 127 && actual < wanted))
}

pub fn order(order: Vec<usize>, failed: &HashMap<usize, f64>, now: f64, delay: f64) -> Vec<usize> {
    let (mut up, down): (Vec<_>, Vec<_>) = order
        .into_iter()
        .partition(|i| now - failed.get(i).copied().unwrap_or(-1e9) >= delay);
    up.extend(down);
    up
}
pub fn rank(mut times: Vec<(usize, Option<f64>)>) -> Vec<usize> {
    times.sort_by(|(i, a), (j, b)| match (a, b) {
        (Some(a), Some(b)) => a.total_cmp(b).then_with(|| i.cmp(j)),
        (None, None) => std::cmp::Ordering::Equal,
        (None, _) => std::cmp::Ordering::Greater,
        (_, None) => std::cmp::Ordering::Less,
    });
    times.into_iter().map(|(i, _)| i).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shared_leaf_once_and_stable_output() {
        let mut visits = vec![];
        let answer = locate(
            vec![3, 1, 2, 7, 3],
            0,
            100,
            |d, ids| {
                visits.push((*d, ids.len()));
                Ok::<_, ()>(
                    ids.iter()
                        .map(|(_, id)| match (*d, *id) {
                            (0, 1) => None,
                            (0, 2) => Some((9, 3, false)),
                            (0, 7) => Some((8, 4, true)),
                            (0, _) => Some((5, 4, true)),
                            _ => Some((*id, 2, false)),
                        })
                        .collect(),
                )
            },
            |requests| {
                assert_eq!(requests, [(5, 4), (8, 4)]);
                Ok(vec![5, 8])
            },
        )
        .unwrap();
        assert_eq!(visits, [(0, 5), (5, 2), (8, 1)]);
        assert_eq!(
            answer,
            [
                Some((103, 2)),
                None,
                Some((109, 3)),
                Some((107, 2)),
                Some((103, 2))
            ]
        );
    }
    #[test]
    fn stop_on_depth_and_range_overflow() {
        assert_eq!(
            locate(
                vec![3],
                (),
                0,
                |_, _| Ok::<_, ()>(vec![Some((4, 2, true))]),
                |_| Ok(vec![()])
            ),
            Err(Error::Depth)
        );
        assert_eq!(
            locate(
                vec![3],
                (),
                u64::MAX - 1,
                |_, _| Ok::<_, ()>(vec![Some((1, 2, false))]),
                |_| unreachable!()
            ),
            Err(Error::Offset)
        );
    }
    #[test]
    fn runs_remap_missing_and_shared_offsets() {
        let runs = plan(
            &[None, Some((12, 2)), Some((10, 2)), None, Some((12, 2))],
            1,
            |off, len, gap, max| {
                assert_eq!(off, [12, 10, 12]);
                assert_eq!(len, [2, 2, 2]);
                assert_eq!((gap, max), (1, u64::MAX));
                vec![(10, 14, vec![1, 0, 2])]
            },
        );
        assert_eq!(runs, [(10, 14, vec![2, 1, 4])]);
    }
    #[test]
    fn mirror_recovery_and_short_head() {
        let ranking = rank(vec![(0, None), (1, Some(2.)), (2, Some(1.))]);
        assert_eq!(ranking, [2, 1, 0]);
        let down = HashMap::from([(2, 4.)]);
        assert_eq!(order(ranking.clone(), &down, 8., 5.), [1, 0, 2]);
        assert_eq!(order(ranking, &down, 9., 5.), [2, 1, 0]);
        assert!(valid_response(206, 127, 16384, true));
        assert!(!valid_response(206, 126, 16384, true));
        assert!(!valid_response(206, 127, 16384, false));
        assert!(!valid_response(200, 127, 127, true));
    }
}

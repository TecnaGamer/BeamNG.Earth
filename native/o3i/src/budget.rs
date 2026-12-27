//! Which buildings are drawn in their plain form when a tile's are too many.

/// 1 for each building that gets its plain form. `n`: the vertices in full and in plain form. While the sum is over
/// `verts`, the building that saves the most is simplified, ties by `ids` (each one's own): the same choice in any
/// order. None is ever left out: with all of them simplified, the sum is what it is.
pub fn choose(n: &[(u32, u32)], ids: &[String], verts: u32) -> Vec<u8> {
    assert_eq!(n.len(), ids.len());
    let mut form = vec![0; n.len()];
    let mut sum: u64 = n.iter().map(|&(full, _)| u64::from(full)).sum();
    let mut order: Vec<usize> = (0..n.len()).filter(|&i| n[i].1 < n[i].0).collect();
    order.sort_by_key(|&i| (std::cmp::Reverse(n[i].0 - n[i].1), &ids[i]));
    for i in order {
        if sum <= u64::from(verts) {
            break;
        }
        form[i] = 1;
        sum -= u64::from(n[i].0 - n[i].1);
    }
    form
}

#[cfg(test)]
mod tests {
    use super::*;

    const N: [(u32, u32); 5] = [(900, 100), (500, 90), (500, 90), (40, 40), (30, 50)];

    fn total(form: &[u8]) -> u32 {
        N.iter().zip(form).map(|(n, f)| if *f == 1 { n.1 } else { n.0 }).sum()
    }

    #[test]
    fn largest_saving_first_and_in_any_order() {
        let ids: Vec<String> = ["e", "d", "c", "b", "a"].map(String::from).to_vec();
        for (verts, want) in [
            (u32::MAX, [0, 0, 0, 0, 0]),
            (1970, [0, 0, 0, 0, 0]),
            (1969, [1, 0, 0, 0, 0]),
            (1170, [1, 0, 0, 0, 0]),
            (1169, [1, 0, 1, 0, 0]), // (a tie: the lower id)
            (400, [1, 1, 1, 0, 0]),
            (0, [1, 1, 1, 0, 0]), // (nothing more to save)
        ] {
            let got = choose(&N, &ids, verts);
            assert_eq!(got, want, "{verts}");
            assert!(total(&got) <= verts || verts < 350);
            for turn in 0..5 {
                let (mut n, mut id) = (N.to_vec(), ids.clone());
                n.rotate_left(turn);
                id.rotate_left(turn);
                let mut again = choose(&n, &id, verts);
                again.rotate_right(turn);
                assert_eq!(again, got);
            }
        }
        assert!(choose(&[], &[], 0).is_empty());
        let most = [(u32::MAX, 0), (u32::MAX, u32::MAX)];
        assert_eq!(choose(&most, &ids[..2], 1), [1, 0]);
    }
}

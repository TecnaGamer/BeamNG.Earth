//! Ordered point queries for sandy ground on the vegetation scatter path.
#[derive(Clone, Copy)]
pub struct Policy<'a> {
    pub bare: u8,
    pub grass: u8,
    pub water: u8,
    pub steps: &'a [f64],
    pub open_water: f64,
    pub grass_bare: f64,
}

pub struct Probe<'a> {
    pub indices: &'a [i64],
    pub offsets: [(f64, f64); 2],
    pub target: u8,
}

/// Query both depths even if the first answer contains no water. Later
/// probes may omit settled points, but must keep the original index order.
pub fn classify<E>(
    classes: &[u8],
    policy: Policy<'_>,
    directions: &[(f64, f64)],
    mut sample: impl FnMut(Probe<'_>, &mut Vec<bool>, &mut Vec<bool>) -> Result<(), E>,
) -> Result<Vec<bool>, E> {
    let mut sand = vec![false; classes.len()];
    let mut pending: Vec<i64> = classes
        .iter()
        .enumerate()
        .filter(|&(_, &c)| c == policy.bare || c == policy.grass)
        .map(|(i, _)| i as i64)
        .collect();
    let (mut near, mut far) = (Vec::new(), Vec::new());
    'shore: for &(x, y) in directions {
        for &d in policy.steps {
            if pending.is_empty() {
                break 'shore;
            }
            let deep = d + policy.open_water;
            let query = Probe {
                indices: &pending,
                offsets: [(x * d, y * d), (x * deep, y * deep)],
                target: policy.water,
            };
            sample(query, &mut near, &mut far)?;
            // Inland queries often contain no water. Avoid a scalar walk
            // and retain pass when a whole depth can rule out every hit.
            if !near.contains(&true) || !far.contains(&true) {
                continue;
            }
            let mut hits = near.iter().zip(&far);
            pending.retain(|&index| {
                let Some((&true, &true)) = hits.next() else {
                    return true;
                };
                sand[index as usize] = true;
                false
            });
        }
    }

    // Grass on the shore only counts as a berm when bare land is nearby.
    // Unlike the open-water stage, every query uses the same set of points.
    pending.clear();
    for (i, hit) in sand.iter_mut().enumerate() {
        if *hit && classes[i] == policy.grass {
            pending.push(i as i64);
            *hit = false;
        }
    }
    if !pending.is_empty() {
        let d = policy.grass_bare;
        for &(x, y) in directions {
            let query = Probe {
                indices: &pending,
                offsets: [(x * (d / 2.), y * (d / 2.)), (x * d, y * d)],
                target: policy.bare,
            };
            sample(query, &mut near, &mut far)?;
            for ((&index, &a), &b) in pending.iter().zip(&near).zip(&far) {
                sand[index as usize] |= a || b;
            }
        }
    }
    Ok(sand)
}

#[cfg(test)]
mod tests {
    use super::*;

    const POLICY: Policy<'static> = Policy {
        bare: 60,
        grass: 30,
        water: 80,
        steps: &[15., 30.],
        open_water: 40.,
        grass_bare: 20.,
    };

    #[test]
    fn shore_compacts_but_berm_keeps_all_grass() {
        let mut calls = 0;
        let sand = classify(
            &[20, 60, 30, 10, 30],
            POLICY,
            &[(1., 0.), (0., 1.)],
            |p, near, far| {
                calls += 1;
                match calls {
                    1 => {
                        assert_eq!(p.indices, &[1, 2, 4]);
                        assert_eq!(p.offsets, [(15., 0.), (55., 0.)]);
                        assert_eq!(p.target, 80);
                        *near = vec![true, true, false];
                        *far = vec![true, false, true];
                    }
                    2 => {
                        assert_eq!(p.indices, &[2, 4]);
                        *near = vec![true, true];
                        *far = vec![true, true];
                    }
                    _ => {
                        assert_eq!(p.indices, &[2, 4]);
                        assert_eq!(p.target, 60);
                        *near = vec![calls == 3, false];
                        *far = vec![false, false];
                    }
                }
                Ok::<_, ()>(())
            },
        )
        .unwrap();
        assert_eq!(calls, 4);
        assert_eq!(sand, [false, true, true, false, false]);
    }

    #[test]
    fn no_candidates_or_failed_callback() {
        let dirs = &[(1., 0.)];
        let fail = |_: Probe, _: &mut Vec<bool>, _: &mut Vec<bool>| Err("missing");
        assert_eq!(
            classify(&[10, 20], POLICY, dirs, fail),
            Ok(vec![false, false])
        );
        assert_eq!(classify(&[30], POLICY, dirs, fail), Err("missing"));
    }
}

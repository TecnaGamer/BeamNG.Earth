//! Game placement policy. The host supplies ordered observations and writes.
//! An inaccessible Linux process/task is a missed observation, not a reason
//! to discard earlier successes or stop looking at the rest of the list.

pub(super) fn bit(cpu: u64) -> u64 {
    if cpu < 64 {
        1 << cpu
    } else {
        0
    }
}

pub(super) fn linux_game<E>(
    uid: Option<u32>,
    owner: impl FnOnce() -> Result<u32, E>,
    executable_matches: impl FnOnce() -> Result<bool, E>,
    cmdline: impl FnOnce() -> Result<Vec<u8>, E>,
) -> Result<bool, E> {
    if let Some(uid) = uid {
        if owner()? != uid {
            return Ok(false);
        }
    }
    if !executable_matches()? {
        return Ok(false);
    }
    Ok(!cmdline()?.windows(7).any(|w| w == b"--type="))
}

pub(super) fn processes<P, E>(
    class_aware: bool,
    original_game_set: impl FnOnce() -> Result<bool, E>,
    list: impl FnOnce() -> Result<Vec<P>, E>,
    mut clear: impl FnMut(&P) -> Result<bool, E>,
    mut write: impl FnMut(&P) -> Result<usize, E>,
) -> Result<usize, E> {
    // Refuse a temporary squeeze before even taking a snapshot. A later
    // restore can be skipped and leave the game stuck on the narrower set.
    if class_aware && !original_game_set()? {
        return Ok(0);
    }
    let mut n = 0;
    for pid in list()? {
        if !class_aware || clear(&pid)? {
            n += write(&pid)?;
        }
    }
    Ok(n)
}

pub(super) fn threads<P, T, E>(
    pids: Vec<P>,
    mut tasks: impl FnMut(P) -> Result<Vec<T>, E>,
    mut write: impl FnMut(T) -> Result<bool, E>,
) -> Result<usize, E> {
    let mut n = 0;
    for pid in pids {
        for tid in tasks(pid)? {
            n += usize::from(write(tid)?);
        }
    }
    Ok(n)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn group_zero() {
        assert_eq!(
            bit(0) | bit(63) | bit(64) | bit(u64::MAX),
            0x8000000000000001
        );
    }
    #[test]
    fn main_process_only() {
        assert!(!linux_game::<()>(Some(2), || Ok(1), || panic!(), || panic!()).unwrap());
        assert!(!linux_game::<()>(None, || panic!(), || Ok(false), || panic!()).unwrap());
        for (raw, expected) in [(b"x\0--type=".as_slice(), false), (b"\xff--type", true)] {
            assert_eq!(
                linux_game::<()>(Some(2), || Ok(2), || Ok(true), || Ok(raw.to_vec())).unwrap(),
                expected
            );
        }
    }
    #[test]
    fn only_original_split_and_confirmed_clear() {
        let refused: Result<usize, ()> = processes(
            true,
            || Ok(false),
            || panic!(),
            |_: &i32| panic!(),
            |_| panic!(),
        );
        assert_eq!(refused, Ok(0));
        let mut writes = vec![];
        let n = processes::<_, ()>(
            true,
            || Ok(true),
            || Ok(vec![5, 3, 7, 5]),
            |p| Ok(*p != 3),
            |p| {
                writes.push(*p);
                Ok(usize::from(*p == 5))
            },
        );
        assert_eq!(n, Ok(2));
        assert_eq!(writes, [5, 7, 5]);
        assert_eq!(
            processes::<_, ()>(false, || panic!(), || Ok(vec![2]), |_| panic!(), |_| Ok(1)),
            Ok(1)
        );
    }
    #[test]
    fn disappearing_threads() {
        let mut seen = vec![];
        let n = threads::<_, _, ()>(
            vec![2, 4, 7],
            |p| Ok(if p == 4 { vec![] } else { vec![p, p + 1] }),
            |t| {
                seen.push(t);
                Ok(t != 3)
            },
        );
        assert_eq!(seen, [2, 3, 7, 8]);
        assert_eq!(n, Ok(3));
    }
}

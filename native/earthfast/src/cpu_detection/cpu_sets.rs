//! A selection on any thread overrides an inconclusive process or thread read.
//! Only a complete, nonempty Toolhelp walk can establish that CPU Sets are clear.
const ERROR_NO_MORE_FILES: u32 = 18;
const ERROR_INSUFFICIENT_BUFFER: u32 = 122;
// THREADENTRY32 through th32OwnerProcessID, including both ID fields.
const OWNER_END: u32 = 16;

pub(super) enum Step {
    Entry { size: u32, thread: u32, owner: u32 },
    End(Option<u32>),
}

pub(super) fn threads<E>(
    pid: Option<u32>,
    mut next: impl FnMut(bool) -> Result<Step, E>,
) -> Result<(Vec<u32>, bool), E> {
    let mut ids = Vec::new();
    let mut complete = true;
    let mut first = true;
    loop {
        match next(first)? {
            Step::Entry {
                size,
                thread,
                owner,
            } => {
                if size < OWNER_END {
                    complete = false;
                } else if Some(owner) == pid {
                    ids.push(thread);
                }
            }
            Step::End(error) => return Ok((ids, complete && error == Some(ERROR_NO_MORE_FILES))),
        }
        first = false;
    }
}

// A zero-buffer Get*CpuSets call returns (error on failure, required count).
// Missing calls and unreadable handles have no reply.
pub(super) type Reply = Option<(Option<u32>, u32)>;

fn unselected(reply: Reply) -> Option<bool> {
    match reply {
        Some((None, _)) => Some(true),
        Some((Some(ERROR_INSUFFICIENT_BUFFER), n)) if n != 0 => Some(false),
        _ => None,
    }
}

pub(super) fn clear<E>(
    process: Reply,
    list: impl FnOnce() -> Result<(Vec<u32>, bool), E>,
    mut query: Option<impl FnMut(u32) -> Result<Reply, E>>,
) -> Result<Option<bool>, E> {
    let state = unselected(process);
    if state == Some(false) {
        return Ok(Some(false));
    }
    let (ids, complete) = list()?;
    let Some(read) = query.as_mut() else {
        return Ok(None);
    };
    let mut certain = state.is_some() && complete && !ids.is_empty();
    for id in ids {
        match unselected(read(id)?) {
            Some(false) => return Ok(Some(false)),
            None => certain = false,
            Some(true) => {}
        }
    }
    Ok(certain.then_some(true))
}

#[cfg(test)]
mod tests {
    use super::*;
    const SELECTED: Reply = Some((Some(122), 2));
    const FREE: Reply = Some((None, 0));

    #[test]
    fn zero_buffer_semantics() {
        assert_eq!(unselected(Some((None, 4))), Some(true));
        assert_eq!(unselected(Some((Some(122), 0))), None);
        assert_eq!(unselected(Some((Some(5), 4))), None);
        assert_eq!(unselected(SELECTED), Some(false));
    }

    #[test]
    fn retain_partial_walk_including_duplicates() {
        let mut entries = [(16, 9, 2), (15, 7, 2), (16, 4, 1), (28, 9, 2)].into_iter();
        let mut calls = 0;
        let result = threads(Some(2), |first| {
            assert_eq!(first, calls == 0);
            calls += 1;
            Ok::<_, ()>(match entries.next() {
                Some((size, thread, owner)) => Step::Entry {
                    size,
                    thread,
                    owner,
                },
                None => Step::End(Some(18)),
            })
        });
        assert_eq!(result, Ok((vec![9, 9], false)));
    }

    #[test]
    fn a_later_selection_wins_even_on_a_cut_walk() {
        let mut seen = Vec::new();
        let result = clear(
            None,
            || Ok::<_, ()>((vec![7, 8, 9], false)),
            Some(|id| {
                seen.push(id);
                Ok(if id == 8 { SELECTED } else { None })
            }),
        );
        assert_eq!(result, Ok(Some(false)));
        assert_eq!(seen, [7, 8]);
    }

    #[test]
    fn require_complete_positive_evidence_for_clear() {
        let check = |ids, full| clear(FREE, || Ok::<_, ()>((ids, full)), Some(|_| Ok(FREE)));
        assert_eq!(check(vec![], true), Ok(None));
        assert_eq!(check(vec![1], false), Ok(None));
        assert_eq!(check(vec![1], true), Ok(Some(true)));
        assert_eq!(
            clear(SELECTED, || panic!(), Some(|_| Err::<Reply, _>("walked"))),
            Ok(Some(false))
        );
        assert_eq!(
            clear(FREE, || Ok((vec![1], true)), Some(|_| Err("close"))),
            Err("close")
        );
    }
}

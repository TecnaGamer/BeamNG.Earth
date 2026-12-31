//! Parent monitoring policy, independent of the launcher runtime.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Stop {
    ParentGone,
    Requested,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    SignalGroup,
    Drain(u32),
    TerminateTree(u32),
    Notify,
    CloseLog,
    Grace(u32),
}

/// A positive signal on the second Windows handle is meaningful only for the
/// server. A timeout, failed wait or unexpected status never authorizes a stop.
pub fn wait_result(server: bool, status: u32) -> Option<Stop> {
    match status {
        0 => Some(Stop::ParentGone),
        1 if server => Some(Stop::Requested),
        _ => None,
    }
}

impl Stop {
    /// A missing parent cannot run cleanup on our behalf. Send the process
    /// group signal or start bounded tree cleanup before touching the console.
    pub fn actions(self, windows: bool) -> &'static [Action] {
        use Action::*;
        match (windows, self) {
            (true, Stop::Requested) => &[Drain(10), TerminateTree(10), CloseLog, Grace(10)],
            (true, Stop::ParentGone) => &[TerminateTree(10), Notify, CloseLog, Grace(10)],
            (false, _) => &[SignalGroup, Notify, CloseLog, Grace(10)],
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{wait_result, Action::*, Stop};

    #[test]
    fn ambiguous_wait_never_terminates_a_live_session() {
        for server in [false, true] {
            for status in [2, 128, 258, u32::MAX] {
                assert_eq!(wait_result(server, status), None);
            }
            assert_eq!(wait_result(server, 0), Some(Stop::ParentGone));
        }
        assert_eq!(wait_result(false, 1), None);
        assert_eq!(wait_result(true, 1), Some(Stop::Requested));
    }

    #[test]
    fn loss_stops_first_and_only_a_request_drains() {
        assert_eq!(
            Stop::ParentGone.actions(false),
            [SignalGroup, Notify, CloseLog, Grace(10)]
        );
        assert_eq!(
            Stop::ParentGone.actions(true),
            [TerminateTree(10), Notify, CloseLog, Grace(10)]
        );
        assert_eq!(
            Stop::Requested.actions(true),
            [Drain(10), TerminateTree(10), CloseLog, Grace(10)]
        );
    }
}

/// Only a Linux child with a known launcher can rely on a signal while
/// splitting CPU affinity before the watcher thread starts.
pub fn can_arm(linux: bool, known_parent: bool, has_signal: bool) -> bool {
    linux && known_parent && has_signal
}

pub const POLL_SECONDS: u32 = 2;
pub const REAP_SECONDS: u32 = 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    Stop(Stop),
    Retry { warn: bool },
}

/// ERROR_INVALID_PARAMETER is conclusive only for OpenProcess. An error
/// from waiting on an open handle always requires another observation.
pub fn observe(server: bool, opened: bool, code: u32, warned: bool) -> Decision {
    let stop = if opened {
        wait_result(server, code)
    } else {
        (code == 87).then_some(Stop::ParentGone)
    };
    match stop {
        Some(reason) => Decision::Stop(reason),
        None => Decision::Retry { warn: !warned },
    }
}

#[cfg(test)]
mod observations {
    use super::*;

    #[test]
    fn signal_guard_requires_all_three_conditions() {
        for flags in 0..8 {
            assert_eq!(
                can_arm(flags & 1 != 0, flags & 2 != 0, flags & 4 != 0),
                flags == 7
            );
        }
    }

    #[test]
    fn open_and_wait_have_distinct_error_domains() {
        for server in [true, false] {
            for warned in [true, false] {
                let retry = Decision::Retry { warn: !warned };
                assert_eq!(
                    observe(server, false, 87, warned),
                    Decision::Stop(Stop::ParentGone)
                );
                assert_eq!(observe(server, true, 87, warned), retry);
                for code in [0, 1, 5, u32::MAX] {
                    assert_eq!(observe(server, false, code, warned), retry);
                }
                assert_eq!(
                    observe(server, true, 0, warned),
                    Decision::Stop(Stop::ParentGone)
                );
                assert_eq!(
                    observe(server, true, 1, warned),
                    if server {
                        Decision::Stop(Stop::Requested)
                    } else {
                        retry
                    }
                );
            }
        }
    }
}

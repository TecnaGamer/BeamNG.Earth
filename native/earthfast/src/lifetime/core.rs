//! Parent monitoring policy, independent of the launcher runtime.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Stop {
    ParentGone,
    Requested,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Action {
    SignalGroup,
    Drain(u32),
    TerminateTree(u32),
    Notify,
    CloseLog,
    Grace(u32),
}

/// A positive signal on the second Windows handle is meaningful only for the
/// server. A timeout, failed wait or unexpected status never authorizes a stop.
pub(super) fn wait_result(server: bool, status: u32) -> Option<Stop> {
    match status {
        0 => Some(Stop::ParentGone),
        1 if server => Some(Stop::Requested),
        _ => None,
    }
}

impl Stop {
    /// A missing parent cannot run cleanup on our behalf. Send the process
    /// group signal or start bounded tree cleanup before touching the console.
    pub(super) fn actions(self, windows: bool) -> &'static [Action] {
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

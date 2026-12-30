//! Reporting policy shared by the native host and the transitional server.
//! A retry reuses just the network counts and sequence. Connection state,
//! consent and performance data are sampled on each attempt.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Consent {
    pub main: bool,
    pub network: bool,
    pub performance: bool,
}

impl Consent {
    pub fn new(main: bool, network: bool, performance: bool) -> Self {
        Self {
            main,
            network: main && network,
            performance: main && performance,
        }
    }
}

pub fn upload_enabled(always: bool, development: bool, version: &str) -> bool {
    always || (development && (version.contains(".dev.") || version.contains("-dev.")))
}

#[derive(Debug, PartialEq, Eq)]
pub struct Batch<T> {
    pub sequence: u64,
    pub counts: T,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Attempt<T> {
    Skip,
    Fresh(Batch<T>),
    Retry { original: Batch<T>, carry: T },
}

/// Count the current interval even if reporting is off, so it can never
/// appear retroactively. Revoking network consent also discards a retry.
pub fn begin<T>(
    main: bool,
    network: bool,
    sequence: u64,
    pending: Option<Batch<T>>,
    current: T,
    empty: impl FnOnce() -> T,
) -> Attempt<T> {
    if !main {
        return Attempt::Skip;
    }
    let counts = if network {
        if let Some(original) = pending {
            return Attempt::Retry {
                original,
                carry: current,
            };
        }
        current
    } else {
        empty()
    };
    Attempt::Fresh(Batch {
        sequence: sequence + 1,
        counts,
    })
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Answer {
    Accepted,
    Rejected,
    Unknown,
}

impl Answer {
    pub fn http(status: i64, error: bool) -> Self {
        if error && (400..500).contains(&status) && !matches!(status, 408 | 429) {
            Self::Rejected
        } else if !error && (200..300).contains(&status) {
            Self::Accepted
        } else {
            Self::Unknown
        }
    }

    pub fn pending<T>(self, sent: T) -> Option<T> {
        (self == Self::Unknown).then_some(sent)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn consent_is_hierarchical() {
        for net in [false, true] {
            for perf in [false, true] {
                assert_eq!(Consent::new(false, net, perf), Consent::default());
                assert_eq!(
                    Consent::new(true, net, perf),
                    Consent {
                        main: true,
                        network: net,
                        performance: perf
                    }
                );
            }
        }
    }

    #[test]
    fn development_markers_are_exact() {
        for version in ["x.dev.a", "x-dev.1"] {
            assert!(upload_enabled(false, true, version));
            assert!(!upload_enabled(false, false, version));
        }
        for version in ["dev", "x-dev", "x.DEV.a", "release"] {
            assert!(!upload_enabled(false, true, version));
            assert!(upload_enabled(true, false, version));
        }
    }

    #[test]
    fn opt_out_forgets_the_pending_request() {
        let old = || {
            Some(Batch {
                sequence: 5,
                counts: 41,
            })
        };
        assert_eq!(begin(false, true, 5, old(), 2, || 0), Attempt::Skip);
        assert_eq!(
            begin(true, false, 5, old(), 2, || 0),
            Attempt::Fresh(Batch {
                sequence: 6,
                counts: 0
            })
        );
    }

    #[test]
    fn timeout_preserves_one_sequence_and_defers_new_counts() {
        let Attempt::Fresh(mut sent) = begin(true, true, 0, None, 12, || 0) else {
            panic!()
        };
        let mut held = 0;
        for _ in 0..8 {
            let pending = Answer::Unknown.pending(sent);
            let Attempt::Retry { original, carry } = begin(true, true, 1, pending, held + 1, || 0)
            else {
                panic!()
            };
            assert_eq!(
                original,
                Batch {
                    sequence: 1,
                    counts: 12
                }
            );
            held = carry;
            sent = original;
        }
        for answer in [Answer::Accepted, Answer::Rejected] {
            assert_eq!(
                begin(
                    true,
                    true,
                    1,
                    answer.pending(Batch {
                        sequence: 1,
                        counts: 12
                    }),
                    held,
                    || 0
                ),
                Attempt::Fresh(Batch {
                    sequence: 2,
                    counts: 8
                })
            );
        }
    }

    #[test]
    fn only_final_refusals_drop_counts() {
        use Answer::*;
        for status in 100..600 {
            let want = match status {
                408 | 429 => Unknown,
                400..=499 => Rejected,
                _ => Unknown,
            };
            assert_eq!(Answer::http(status, true), want);
            assert_eq!(
                Answer::http(status, false),
                if status / 100 == 2 { Accepted } else { Unknown }
            );
        }
    }
}

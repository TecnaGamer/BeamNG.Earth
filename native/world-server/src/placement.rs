//! Physical core placement from a single host-supplied observation. No
//! hardware discovery or affinity calls. A plan has no effect until the
//! host verifies and applies it to a process.
use crate::{
    cpu_detection::{self as detection, Groups, Id},
    cpu_split::{self as split, Invalid, Request, Set},
    server_flags::{lexical::numeric, paths::space},
};
use std::collections::HashMap;

pub enum Topology {
    Linux {
        /// In physical-core order, including any fallback sibling groups.
        groups: Groups,
        tasks: Option<Id>,
        unreadable: bool,
        unknown: bool,
    },
    Windows {
        masks: Vec<u64>,
        masks_valid: bool,
        /// False means CPU Sets are already active on this process.
        sets_clear: Option<bool>,
    },
}

pub struct Classes {
    pub per_cpu: HashMap<Id, f64>,
    pub source: String,
    pub labels: Option<HashMap<Id, String>>,
    /// Physical masks from the independent Windows class query.
    pub masks: Option<Vec<u64>>,
}

impl Classes {
    fn capacities(self, groups: &Groups, windows: bool) -> (Option<Vec<f64>>, String) {
        if windows && self.masks.is_none() {
            return (None, "core class query unreadable: one class".into());
        }
        let (caps, reason) = detection::caps(
            groups,
            &self.per_cpu,
            self.labels.as_ref(),
            self.masks.as_deref(),
        );
        let mut source = self.source;
        source.push_str(reason);
        if caps
            .as_ref()
            .is_some_and(|rows| rows.iter().any(|&n| !(0. < n && n <= 1.)))
        {
            (None, "invalid core capacity: one class".into())
        } else if caps.is_none() && source.is_empty() {
            (None, "one class".into())
        } else {
            (caps, source)
        }
    }
}

pub struct Snapshot {
    pub usable: Set,
    pub topology: Topology,
    /// A read failure is distinct from evidence of a homogeneous CPU.
    pub classes: Result<Classes, String>,
}

#[derive(Debug)]
pub struct Split {
    pub server: Set,
    pub game: Set,
    /// Nonempty only when the host must verify the new whole-process mask
    /// before publishing the result or allowing a temporary boost.
    pub fast: Set,
    /// Preserve the exact grouping for subsequent whole-core boosts.
    pub groups: Groups,
    pub thread_limit: Option<usize>,
}

#[derive(Debug)]
pub struct Placement {
    pub split: Option<Split>,
    pub source: String,
    pub how: String,
}

impl Placement {
    fn leave(reason: &str) -> Self {
        Self {
            split: None,
            source: reason.into(),
            how: "not applied".into(),
        }
    }
}

#[derive(Debug)]
pub struct Policy {
    pub mode: &'static str,
    count: String,
}

impl Policy {
    /// BNGE_SERVER_CORES and BNGE_SERVER_CORE_CLASS after player overrides.
    pub fn read(count: &str, mode: &str) -> Self {
        let mode = match mode.trim_matches(space).to_ascii_lowercase().as_str() {
            "performance" => "performance",
            "efficiency" => "efficiency",
            _ => "auto",
        };
        let count = numeric(count)
            .and_then(|s| {
                let digits = s.strip_prefix('+').unwrap_or(&s);
                // Match the decimal digit limit of the existing host.
                (digits.len() <= 4300 && digits.bytes().all(|b| b.is_ascii_digit()))
                    .then(|| digits.trim_start_matches('0').to_string())
            })
            .unwrap_or_default();
        Self { mode, count }
    }

    /// The host selects the small machine share from installed RAM. The
    /// player's memory ceiling does not change the CPU share.
    pub fn plan(&self, snapshot: Snapshot, small_machine: bool) -> Result<Placement, Invalid> {
        let Snapshot {
            usable,
            topology,
            classes,
        } = snapshot;
        if matches!(
            topology,
            Topology::Windows {
                sets_clear: Some(false),
                ..
            }
        ) {
            return Ok(Placement::leave("CPU Sets on the server"));
        }
        if usable.is_empty() {
            return Ok(Placement::leave("CPU set unreadable"));
        }
        let windows = matches!(topology, Topology::Windows { .. });
        let (groups, problem) = match topology {
            Topology::Linux {
                groups,
                tasks,
                unreadable,
                unknown,
            } => {
                let problem = detection::topology_problem(
                    false, None, true, tasks, unreadable, unknown, true,
                );
                (groups, problem)
            }
            Topology::Windows {
                masks,
                masks_valid,
                sets_clear,
            } => {
                let groups = detection::masks(&masks, Some(&usable));
                let problem = detection::topology_problem(
                    true,
                    sets_clear,
                    masks_valid,
                    None,
                    false,
                    false,
                    true,
                );
                (groups, problem)
            }
        };
        // A host must provide a complete sibling grouping even for a
        // one-class fallback. Do not plan over missing or duplicated CPUs.
        if groups.iter().any(Vec::is_empty) || !detection::partitions(&groups, &usable) {
            return Ok(Placement::leave("core topology does not cover the CPU set"));
        }
        let (caps, source) = if groups.len() < 4 {
            (None, String::new())
        } else if let Some(reason) = problem {
            (None, reason)
        } else {
            match classes {
                Err(reason) => (None, format!("{reason}: one class")),
                Ok(c) => c.capacities(&groups, windows),
            }
        };
        let caps = caps.unwrap_or_default();
        let want = if self.count.is_empty() {
            0
        } else {
            self.count.parse().unwrap_or(usize::MAX)
        };
        let widths = groups.iter().map(Vec::len).collect::<Vec<_>>();
        let plan = split::plan(
            &widths,
            &caps,
            Request {
                share: if small_machine { 0.5 } else { 0.25 },
                want,
                requested: &self.count,
                mode: self.mode,
                minimum_fast: 4,
                epsilon: 1e-9,
            },
        )?;
        let split = plan.selected.map(|selected| {
            let mut server = Set::new();
            let mut game = Set::new();
            let mut fast = Set::new();
            let mut physical = 0;
            for (i, siblings) in groups.iter().enumerate() {
                if selected[i] {
                    physical += 1;
                    server.extend(siblings);
                } else {
                    game.extend(siblings);
                }
                if plan.top.is_some_and(|top| caps[i] >= top) {
                    fast.extend(siblings);
                }
            }
            let thread_limit = split::cap(groups.len(), 4, || physical);
            Split {
                server,
                game,
                fast,
                groups,
                thread_limit,
            }
        });
        Ok(Placement {
            split,
            source,
            how: plan.how,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn observed(windows: bool) -> Snapshot {
        let usable = (0..12).collect::<Set>();
        let groups = vec![
            vec![0, 1],
            vec![2, 3],
            vec![4, 5],
            vec![6, 7],
            vec![8],
            vec![9],
            vec![10],
            vec![11],
        ];
        let masks = vec![3, 12, 48, 192, 256, 512, 1024, 2048];
        let classes = Ok(Classes {
            per_cpu: usable
                .iter()
                .map(|&i| (i, if i < 8 { 1. } else { 0.5 }))
                .collect(),
            source: "fixture".into(),
            labels: None,
            masks: windows.then(|| masks.clone()),
        });
        let topology = if windows {
            Topology::Windows {
                masks,
                masks_valid: true,
                sets_clear: Some(true),
            }
        } else {
            Topology::Linux {
                groups,
                tasks: Some(1),
                unreadable: false,
                unknown: false,
            }
        };
        Snapshot {
            usable,
            topology,
            classes,
        }
    }

    #[test]
    fn both_platforms_protect_the_games_fast_cores() {
        for windows in [false, true] {
            let p = Policy::read("", "auto")
                .plan(observed(windows), false)
                .unwrap();
            let split = p.split.unwrap();
            assert_eq!(split.server, (8..12).collect());
            assert_eq!(split.game, (0..8).collect());
            assert_eq!(split.fast, split.game);
            assert!(split.thread_limit.is_none());
            let p = Policy::read(" +０_２ ", " Performance ")
                .plan(observed(windows), false)
                .unwrap();
            let split = p.split.unwrap();
            assert_eq!(split.server, (4..8).collect());
            assert_eq!(split.game.len(), 8);
            assert!(p.how.contains("BNGE_SERVER_CORES=2"));
        }
    }

    #[test]
    fn ambiguous_class_evidence_keeps_the_homogeneous_rule() {
        let mut cases = [
            observed(false),
            observed(true),
            observed(false),
            observed(true),
            observed(false),
        ];
        if let Topology::Linux { tasks, .. } = &mut cases[0].topology {
            *tasks = Some(2);
        }
        if let Topology::Windows { sets_clear, .. } = &mut cases[1].topology {
            *sets_clear = None;
        }
        cases[2].classes.as_mut().unwrap().per_cpu.insert(0, 0.5);
        cases[3].classes.as_mut().unwrap().masks = Some(vec![1, 2]);
        cases[4].classes = Err("PMU not readable".into());
        for case in cases {
            let p = Policy::read("", "").plan(case, false).unwrap();
            let split = p.split.unwrap();
            assert_eq!(p.how, "one class");
            assert!(split.fast.is_empty());
            assert_eq!(split.server, (8..12).collect());
        }
    }

    #[test]
    fn no_plan_over_an_active_cpu_set_or_invalid_mask() {
        let mut cases = [
            observed(true),
            observed(true),
            observed(false),
            observed(false),
        ];
        if let Topology::Windows { sets_clear, .. } = &mut cases[0].topology {
            *sets_clear = Some(false);
        }
        if let Topology::Windows { masks, .. } = &mut cases[1].topology {
            masks.push(1);
        }
        cases[2].usable.insert(20);
        cases[3].usable.clear();
        for case in cases {
            assert!(Policy::read("", "")
                .plan(case, false)
                .unwrap()
                .split
                .is_none());
        }
    }

    #[test]
    fn small_machine_share_and_cap_count_physical_cores() {
        let deck = || Snapshot {
            usable: (0..8).collect(),
            topology: Topology::Linux {
                groups: (0..4).map(|i| vec![i, i + 4]).collect(),
                tasks: Some(1),
                unreadable: false,
                unknown: false,
            },
            classes: Err("not read".into()),
        };
        let policy = Policy::read("auto", "auto");
        let desktop = policy.plan(deck(), false).unwrap().split.unwrap();
        assert_eq!(desktop.server, Set::from([3, 7]));
        assert_eq!(desktop.thread_limit, Some(1));
        let small = policy.plan(deck(), true).unwrap().split.unwrap();
        assert_eq!(small.server, Set::from([2, 3, 6, 7]));
        assert_eq!(small.thread_limit, Some(2));
    }
}

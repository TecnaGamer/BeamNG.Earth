//! A session directory may outlive several connections and server processes.
//! The event loop selects candidates, a worker probes files, then the event
//! loop checks ownership again before sending anything to the deletion queue.

use std::collections::HashSet;

pub type Candidate = (String, f64);
pub type Expired<P> = (String, f64, Option<P>);

/// Windows can report the same monotonic tick for a snapshot and a later
/// disconnect. Even then the disconnect must invalidate that snapshot.
pub fn restart(previous: f64, now: f64) -> f64 {
    if now > previous {
        now
    } else {
        previous.next_up()
    }
}

pub fn snapshot(
    own: String,
    claimed: HashSet<String>,
    mut orphans: Vec<Candidate>,
    now: f64,
    heartbeat_due: bool,
    grace: f64,
) -> (Vec<String>, Vec<Candidate>) {
    // Only sort the sessions that need a filesystem probe.
    orphans.retain(|(sid, since)| !claimed.contains(sid) && now - since >= grace);
    orphans.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    let mut heartbeat = Vec::new();
    if heartbeat_due {
        heartbeat.reserve(claimed.len() + 1);
        heartbeat.push(own);
        heartbeat.extend(claimed);
        heartbeat[1..].sort_unstable();
    }
    (heartbeat, orphans)
}

/// The absence of a marker means no other server has renewed it. When
/// removing files, recheck every marker after the last slow directory walk.
pub fn scan<P, E>(
    heartbeat: Vec<String>,
    candidates: Vec<Candidate>,
    grace: f64,
    list_files: bool,
    mut touch: impl FnMut(&str) -> Result<(), E>,
    mut age: impl FnMut(&str) -> Result<Option<f64>, E>,
    mut paths: impl FnMut(&str) -> Result<P, E>,
) -> Result<Vec<Expired<P>>, E> {
    for sid in heartbeat {
        touch(&sid)?;
    }
    let mut idle = |sid: &str| age(sid).map(|value| value.is_none_or(|a| a >= grace));
    let mut expired = Vec::new();
    for (sid, since) in candidates {
        if idle(&sid)? {
            let files = if list_files { Some(paths(&sid)?) } else { None };
            expired.push((sid, since, files));
        }
    }
    if list_files {
        // Keep the original order without allocating a second vector of paths.
        let mut keep = 0;
        for i in 0..expired.len() {
            if idle(&expired[i].0)? {
                expired.swap(keep, i);
                keep += 1;
            }
        }
        expired.truncate(keep);
    }
    Ok(expired)
}

pub fn may_release(since: f64, current: Option<f64>, claimed: bool) -> bool {
    !claimed && current == Some(since)
}

pub fn past_grace(detached_at: Option<f64>, now: f64, grace: f64) -> bool {
    detached_at.is_some_and(|t| now - t >= grace)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn restart_in_one_tick_revokes_a_scan() {
        let tick = 42.;
        assert!(may_release(tick, Some(tick), false));
        assert!(!may_release(tick, Some(restart(tick, tick)), false));
        assert!(!may_release(tick, Some(tick), true));
        assert!(!may_release(tick, None, false));
        assert!(past_grace(Some(tick), 72., 30.));
        assert!(!past_grace(None, 5000., 30.));
    }
    #[test]
    fn own_heartbeat_first_and_unclaimed_candidates_in_order() {
        let (beat, probes) = snapshot(
            "x".into(),
            HashSet::from(["c".into(), "a".into()]),
            vec![
                ("z".into(), 30.),
                ("a".into(), 1.),
                ("y".into(), 0.),
                ("w".into(), 30.1),
            ],
            60.,
            true,
            30.,
        );
        assert_eq!(beat, ["x", "a", "c"]);
        assert_eq!(probes, [("y".into(), 0.), ("z".into(), 30.)]);
    }
    #[test]
    fn renewals_during_listing_block_deletion() {
        use std::cell::Cell;
        let listed = Cell::new(false);
        let requests = ["a", "b", "c", "d"].map(|s| (s.to_owned(), 1.)).to_vec();
        let kept = scan(
            vec![],
            requests,
            3.,
            true,
            |_| Ok::<_, ()>(()),
            |s| {
                Ok(match s {
                    "a" | "c" if listed.get() => Some(0.),
                    "d" => None,
                    _ => Some(3.),
                })
            },
            |s| {
                if s == "d" {
                    listed.set(true)
                }
                Ok(s.to_owned())
            },
        )
        .unwrap();
        assert_eq!(
            kept,
            [
                ("b".into(), 1., Some("b".into())),
                ("d".into(), 1., Some("d".into()))
            ]
        );
    }
}

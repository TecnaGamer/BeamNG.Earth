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
}

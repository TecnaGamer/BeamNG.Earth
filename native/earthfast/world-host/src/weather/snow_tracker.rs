//! Per-driver snowstate timing. Use the active anchor's geodetic position,
//! including altitude. Keep cell caching independent of this exact pose.
use super::derive::{distance_m, Point};

#[derive(Clone, Copy, Debug)]
pub struct Pose {
    pub point: Point,
    pub altitude: f64,
    pub anchor: u64,
}

#[derive(Debug)]
pub struct Job {
    pub pose: Pose,
    pub site_m: i32,
    pub previous_bin: i64,
    pub hour: i64,
    sequence: u64,
}

#[derive(Default, Debug)]
pub struct Update {
    pub job: Option<Job>,
    /// Check distance to the shared terrain table on first arrival or
    /// teleport. A rebase alone must not drop nearby terrain.
    pub check_table: bool,
    pub reset_view: bool,
}

#[derive(Debug)]
pub struct State<T> {
    pub message: T,
    pub depth_bin: i64,
    pub pack_pending: bool,
}

#[derive(Default)]
pub struct Tracker<T> {
    pose: Option<Pose>,
    last: Option<(Point, f64, i64)>,
    sequence: u64,
    busy: bool,
    failures: u32,
    retry_at: f64,
    current: Option<State<T>>,
}

pub fn backoff(failures: u32) -> f64 {
    (15. * f64::from(1u32 << failures.saturating_sub(1).min(5))).min(300.)
}

impl<T> Tracker<T> {
    pub fn replay(&self) -> Option<&T> {
        self.current.as_ref().map(|v| &v.message)
    }

    fn due(&self, p: Pose, now: f64, hour: i64) -> bool {
        if self.busy || now < self.retry_at {
            return false;
        }
        self.last.is_none_or(|(pos, z, h)| {
            h != hour || (z - p.altitude).abs() >= 25. || distance_m(pos, p.point) > 5000.
        })
    }

    pub fn begin(&mut self, p: Pose, now: f64) -> Update {
        let (lat, lon) = p.point;
        let z = (p.altitude / 10.).round_ties_even() * 10.;
        if !(-90.0..=90.0).contains(&lat)
            || !(-180.0..=180.0).contains(&lon)
            || !now.is_finite()
            || !(f64::from(i32::MIN)..=f64::from(i32::MAX)).contains(&z)
        {
            return Update::default();
        }
        let prev = self.pose.replace(p);
        let far = prev.is_some_and(|last| distance_m(last.point, p.point) > 50_000.);
        let moved = prev.is_some_and(|last| last.anchor != p.anchor);
        if far || moved {
            self.busy = false;
            self.last = None;
            self.retry_at = 0.;
            self.failures = 0;
            if far {
                self.current = None;
            }
        }
        let hour = (now / 3600.).floor() as i64;
        let job = self.due(p, now, hour).then(|| {
            self.sequence = self.sequence.wrapping_add(1);
            self.busy = true;
            Job {
                pose: p,
                site_m: z as i32,
                previous_bin: self.current.as_ref().map_or(-1, |s| s.depth_bin),
                hour,
                sequence: self.sequence,
            }
        });
        Update {
            job,
            check_table: prev.is_none() || far,
            reset_view: far || moved,
        }
    }

    /// A returned message belongs to the current anchor. A superseded
    /// completion cannot clear an outstanding request or extend its retry.
    pub fn complete(&mut self, job: Job, now: f64, result: Result<State<T>, f64>) -> Option<&T> {
        if !self.busy || self.sequence != job.sequence {
            return None;
        }
        self.busy = false;
        let wait = match result {
            Ok(state) => {
                let pending = state.pack_pending;
                self.current = Some(state);
                if !pending {
                    self.last = Some((job.pose.point, job.pose.altitude, job.hour));
                    self.failures = 0;
                    self.retry_at = 0.;
                    return self.replay();
                }
                self.last = None;
                0.
            }
            Err(wait) => {
                self.failed(now, wait);
                return None;
            }
        };
        self.failed(now, wait);
        self.replay()
    }
    fn failed(&mut self, now: f64, wait: f64) {
        self.failures = self.failures.saturating_add(1);
        self.retry_at = now + backoff(self.failures).max(wait);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn pose() -> Pose {
        Pose {
            point: (0., 0.),
            altitude: 105.,
            anchor: 1,
        }
    }
    fn state(value: i32, pending: bool) -> State<i32> {
        State {
            message: value,
            depth_bin: 4,
            pack_pending: pending,
        }
    }
    #[test]
    fn teleports_ignore_late_results_and_rebases_preserve_nearby_depth() {
        let mut t = Tracker::default();
        let first = t.begin(pose(), 3600.);
        assert!(first.check_table && !first.reset_view);
        let job = first.job.unwrap();
        assert_eq!(job.site_m, 100);
        t.complete(job, 3601., Ok(state(1, false)));
        let p = Pose {
            anchor: 2,
            ..pose()
        };
        let update = t.begin(p, 3602.);
        assert!(!update.check_table && update.reset_view);
        let job = update.job.unwrap();
        assert_eq!(job.previous_bin, 4);
        let arrival = t.begin(
            Pose {
                point: (0., 1.),
                ..p
            },
            3603.,
        );
        assert!(arrival.check_table && arrival.reset_view);
        assert!(t.replay().is_none());
        assert!(t.complete(job, 3604., Ok(state(2, false))).is_none());
        let current = arrival.job.unwrap();
        assert_eq!(current.previous_bin, -1);
        assert_eq!(t.complete(current, 3605., Ok(state(3, false))), Some(&3));
    }
    #[test]
    fn pending_uses_backoff_and_failures_keep_the_last_available_state() {
        let mut t = Tracker::default();
        let job = t.begin(pose(), 100.).job.unwrap();
        assert_eq!(t.complete(job, 101., Ok(state(7, true))), Some(&7));
        assert!(t.begin(pose(), 115.).job.is_none());
        let job = t.begin(pose(), 116.).job.unwrap();
        assert_eq!(job.previous_bin, 4);
        assert!(t.complete(job, 117., Err(480.)).is_none());
        assert_eq!(t.replay(), Some(&7));
        assert!(t.begin(pose(), 596.).job.is_none());
        assert!(t.begin(pose(), 597.).job.is_some());
        assert_eq!(backoff(u32::MAX), 300.);
    }
    #[test]
    fn altitude_and_utc_hour_use_the_original_pose_and_request_time() {
        let mut t = Tracker::default();
        let job = t.begin(pose(), 3599.).job.unwrap();
        t.complete(job, 3601., Ok(state(1, false)));
        let job = t.begin(pose(), 3602.).job.unwrap();
        t.complete(job, 3602., Ok(state(1, false)));
        assert!(t
            .begin(
                Pose {
                    altitude: 129.99,
                    ..pose()
                },
                3603.
            )
            .job
            .is_none());
        assert!(t
            .begin(
                Pose {
                    altitude: 130.,
                    ..pose()
                },
                3604.
            )
            .job
            .is_some());
    }
}

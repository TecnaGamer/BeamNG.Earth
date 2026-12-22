//! The timing policy is independent of executors, futures and event loops.
#[derive(Debug, PartialEq)]
pub enum End<T> {
    Value(T),
    Abandoned,
    Timeout,
    Preempt,
}

/// A timed wait can expire while the job itself finishes. A completed
/// future must deliver its own value or error, including a worker timeout.
pub trait Job {
    type Value;
    type Error;
    fn poll(&self, seconds: f64) -> Result<Option<Self::Value>, Self::Error>;
    fn done(&self) -> Result<bool, Self::Error>;
    fn result(&self, with_timeout: bool) -> Result<Self::Value, Self::Error>;
    fn cancelled(&self) -> Result<bool, Self::Error>;

    fn wait(&self, seconds: f64) -> Result<Option<Self::Value>, Self::Error> {
        if let Some(value) = self.poll(seconds)? {
            return Ok(Some(value));
        }
        if self.done()? {
            return self.result(false).map(Some);
        }
        Ok(None)
    }
}

pub trait Queued: Job {
    fn running(&self) -> Result<bool, Self::Error>;
    fn can_abandon(&self) -> bool;
    fn abandon(&self) -> Result<bool, Self::Error>;
    fn cancel(&self) -> Result<bool, Self::Error>;
    fn waited(&self) -> Result<(), Self::Error>;
    fn now(&self) -> Result<f64, Self::Error>;
    fn watched(&self) -> Result<bool, Self::Error>;
    fn period(&self) -> Result<f64, Self::Error>;
    fn check(&self, ran: f64, limit: f64, now: f64) -> Result<(), Self::Error>;
}

pub fn result<J: Queued>(
    job: &J,
    queue_poll: f64,
    timeout: Option<f64>,
) -> Result<End<J::Value>, J::Error> {
    while !job.running()? && !job.done()? {
        if job.can_abandon() && job.abandon()? && job.cancel()? {
            return Ok(End::Abandoned);
        }
        if let Some(v) = job.poll(queue_poll)? {
            return Ok(End::Value(v));
        }
    }
    job.waited()?;
    let Some(limit) = timeout else {
        return job.result(true).map(End::Value);
    };
    if !job.watched()? {
        return job.result(true).map(End::Value);
    }
    let start = job.now()?;
    loop {
        let ran = job.now()? - start;
        let every = job.period()?;
        let wait = if ran < limit {
            every.min(limit - ran)
        } else {
            every
        };
        if let Some(v) = job.wait(wait.max(0.01))? {
            return Ok(End::Value(v));
        }
        let now = job.now()?;
        job.check(now - start, limit, now)?;
    }
}

/// Under the scheduler a cancelled parent gives up even if its child
/// is already running. Only time after dispatch counts toward the limit.
pub fn scheduled<J: Queued>(
    job: &J,
    poll: f64,
    timeout: Option<f64>,
) -> Result<End<J::Value>, J::Error> {
    let mut start = None;
    loop {
        if job.cancelled()? {
            job.cancel()?;
            return Ok(End::Abandoned);
        }
        if start.is_none()
            && job.can_abandon()
            && !job.running()?
            && job.abandon()?
            && job.cancel()?
        {
            return Ok(End::Abandoned);
        }
        if let Some(v) = job.wait(poll)? {
            return Ok(End::Value(v));
        }
        if start.is_none() && (job.running()? || job.done()?) {
            start = Some(job.now()?);
            job.waited()?;
        }
        if let (Some(limit), Some(t)) = (timeout, start) {
            let ran = job.now()? - t;
            if !job.watched()? {
                if ran >= limit {
                    return Ok(End::Timeout);
                }
            } else if ran >= limit {
                job.check(ran, limit, job.now()?)?;
            }
        }
    }
}

pub fn slot<J: Job>(job: &J, poll: f64, grace: f64) -> Result<End<J::Value>, J::Error> {
    loop {
        if let Some(v) = job.wait(poll)? {
            return Ok(End::Value(v));
        }
        if job.cancelled()? {
            return Ok(match job.wait(grace)? {
                Some(v) => End::Value(v),
                None => End::Preempt,
            });
        }
    }
}

/// Apply an operation to every slot. Success in one does not excuse
/// skipping subsequent workers, and no temporary result list is needed.
pub fn each<T, E>(
    slots: impl Iterator<Item = Result<T, E>>,
    mut action: impl FnMut(T) -> Result<bool, E>,
) -> Result<bool, E> {
    let mut any = false;
    for slot in slots {
        any |= action(slot?)?;
    }
    Ok(any)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::{Cell, RefCell};

    #[derive(Default)]
    struct Worker {
        polls: RefCell<Vec<f64>>,
        finish: usize,
        left: bool,
        now: Cell<f64>,
    }
    impl Job for Worker {
        type Value = i32;
        type Error = &'static str;
        fn poll(&self, s: f64) -> Result<Option<i32>, Self::Error> {
            self.polls.borrow_mut().push(s);
            self.now.set(self.now.get() + s);
            Ok(None)
        }
        fn done(&self) -> Result<bool, Self::Error> {
            Ok(self.polls.borrow().len() >= self.finish)
        }
        fn result(&self, _: bool) -> Result<i32, Self::Error> {
            Err("worker timeout")
        }
        fn cancelled(&self) -> Result<bool, Self::Error> {
            Ok(self.left)
        }
    }
    impl Queued for Worker {
        fn running(&self) -> Result<bool, Self::Error> {
            Ok(true)
        }
        fn can_abandon(&self) -> bool {
            false
        }
        fn abandon(&self) -> Result<bool, Self::Error> {
            panic!()
        }
        fn cancel(&self) -> Result<bool, Self::Error> {
            Ok(false)
        }
        fn waited(&self) -> Result<(), Self::Error> {
            Ok(())
        }
        fn now(&self) -> Result<f64, Self::Error> {
            Ok(self.now.get())
        }
        fn watched(&self) -> Result<bool, Self::Error> {
            Ok(true)
        }
        fn period(&self) -> Result<f64, Self::Error> {
            Ok(2.)
        }
        fn check(&self, ran: f64, limit: f64, _: f64) -> Result<(), Self::Error> {
            if ran >= limit {
                Err("overdue")
            } else {
                Ok(())
            }
        }
    }
    #[test]
    fn completed_timeout_does_not_spin_or_preempt() {
        let job = Worker {
            finish: 1,
            ..Default::default()
        };
        assert_eq!(scheduled(&job, 0.05, None), Err("worker timeout"));
        assert_eq!(*job.polls.borrow(), [0.05]);
        let job = Worker {
            finish: 2,
            left: true,
            ..Default::default()
        };
        assert_eq!(slot(&job, 0.05, 1.5), Err("worker timeout"));
        assert_eq!(*job.polls.borrow(), [0.05, 1.5]);
    }
    #[test]
    fn cancellation_returns_parent_and_gives_worker_a_grace_period() {
        let job = Worker {
            finish: 99,
            left: true,
            ..Default::default()
        };
        assert_eq!(scheduled(&job, 0.05, None), Ok(End::Abandoned));
        assert!(job.polls.borrow().is_empty());
        assert_eq!(slot(&job, 0.05, 1.5), Ok(End::Preempt));
        assert_eq!(*job.polls.borrow(), [0.05, 1.5]);
    }
    #[test]
    fn running_timeout_and_poll_floor() {
        let job = Worker {
            finish: 99,
            ..Default::default()
        };
        assert_eq!(result(&job, 1., Some(5.)), Err("overdue"));
        assert_eq!(*job.polls.borrow(), [2., 2., 1.]);
        let job = Worker {
            finish: 99,
            ..Default::default()
        };
        assert_eq!(result(&job, 1., Some(0.001)), Err("overdue"));
        assert_eq!(*job.polls.borrow(), [0.01]);
    }
    #[test]
    fn worker_fanout_is_ordered_and_exhaustive() {
        let mut trace = vec![];
        assert_eq!(
            each((0..3).map(Ok::<_, ()>), |k| {
                trace.push(k);
                Ok(k == 0)
            }),
            Ok(true)
        );
        assert_eq!(trace, [0, 1, 2]);
    }
}

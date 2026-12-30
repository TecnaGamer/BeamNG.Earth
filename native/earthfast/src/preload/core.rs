//! One active preload, one replaceable request. The event loop owns the queue.
//! Handles identify the same jobs observed by the caller and the executor.
pub type Point = (f64, f64);

pub fn same(a: Point, b: Point, degrees: f64) -> bool {
    (a.0 - b.0).abs() < degrees && (a.1 - b.1).abs() < degrees
}

// Compute the destination's longitude scale only once, including when
// checking a whole batch of plan anchors. The projection is asymmetric.
pub fn far_from(
    to: Point,
    cancel_m: f64,
    cos: fn(f64) -> f64,
    hypot: fn(f64, f64) -> f64,
) -> impl Fn(Point) -> bool {
    // Most repeated hover events need no distance calculation at all.
    let scale = std::cell::OnceCell::new();
    move |at| {
        let dy = (at.0 - to.0) * 111320.;
        let factor = scale.get_or_init(|| cos(to.0.to_radians()).max(0.05));
        let dx = (at.1 - to.1) * 111320. * factor;
        hypot(dx, dy) > cancel_m
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Mode {
    Hover,
    Pick,
    Start,
}

#[derive(Clone, Copy, Debug)]
pub struct Request {
    pub at: Point,
    pub mode: Mode,
}

impl Request {
    fn covers(self, next: Request, degrees: f64) -> bool {
        self.mode >= next.mode && same(self.at, next.at, degrees)
    }
}

pub struct Queue<T> {
    degrees: f64,
    pub active: Option<(Request, T)>,
    pub pending: Option<(Request, T)>,
    pub last: Option<Request>,
    pub generation: u64,
    pub closed: bool,
}

impl<T> Queue<T> {
    pub fn new(degrees: f64) -> Self {
        Self {
            degrees,
            active: None,
            pending: None,
            last: None,
            generation: 0,
            closed: false,
        }
    }

    /// Rejected duplicates allocate no handle. A nearby change stops the active
    /// job, but abandons its plan only when the destination is actually far.
    /// Return None on rejection, otherwise whether to check the plans.
    pub fn request<E>(
        &mut self,
        next: Request,
        make: impl FnOnce() -> Result<T, E>,
        stop: impl Fn(&T) -> Result<(), E>,
        far: impl Fn(Point) -> bool,
    ) -> Result<Option<bool>, E> {
        if self.closed
            || [&self.active, &self.pending]
                .into_iter()
                .flatten()
                .any(|(r, _)| r.covers(next, self.degrees))
        {
            return Ok(None);
        }
        let handle = make()?;
        if let Some((_, old)) = &self.pending {
            stop(old)?;
        }
        self.pending = Some((next, handle));
        if let Some((r, job)) = &self.active {
            if !same(r.at, next.at, self.degrees) {
                stop(job)?;
                return Ok(Some(far(r.at)));
            }
        }
        Ok(Some(false))
    }

    /// A close is an unconditional cancellation. Teleports always invalidate
    /// an unfinished start-place read, even when they keep every job.
    pub fn cancel<E>(
        &mut self,
        close: bool,
        far: impl Fn(Point) -> bool,
        stop: impl Fn(&T) -> Result<(), E>,
    ) -> Result<(), E> {
        self.generation += 1;
        self.closed |= close;
        if let Some((r, job)) = &self.pending {
            if close || far(r.at) {
                stop(job)?;
                self.pending = None;
            }
        }
        if let Some((r, job)) = &self.active {
            if close || far(r.at) {
                stop(job)?;
            }
        }
        if !close && self.last.is_some_and(|r| far(r.at)) {
            self.last = None;
        }
        Ok(())
    }

    /// Check against the last *started* request here, not when queueing it.
    /// The caller can observe the pending handle before this turn of the loop.
    pub fn start<E>(&mut self, dead: impl FnOnce(&T) -> Result<bool, E>) -> Result<Option<&T>, E> {
        if self.closed {
            return Ok(None);
        }
        let Some((next, handle)) = self.pending.take() else {
            return Ok(None);
        };
        if dead(&handle)? || self.last.is_some_and(|r| r.covers(next, self.degrees)) {
            return Ok(None);
        }
        self.last = Some(next);
        self.active = Some((next, handle));
        Ok(self.active.as_ref().map(|(_, job)| job))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    fn stop(dead: &&Cell<bool>) -> Result<(), ()> {
        dead.set(true);
        Ok(())
    }
    #[test]
    fn replacing_and_upgrading_keeps_handle_identity() {
        let mut q = Queue::new(0.001);
        let here = Request {
            at: (0., 0.),
            mode: Mode::Hover,
        };
        let first = Cell::new(false);
        let picked = Cell::new(false);
        let there = Cell::new(false);
        let near = |_| false;
        assert_eq!(q.request(here, || Ok(&first), stop, near), Ok(Some(false)));
        assert_eq!(q.request(here, || panic!(), stop, near), Ok(None));
        q.start(|_| Ok::<_, ()>(false)).unwrap().unwrap();
        let pick = Request {
            mode: Mode::Pick,
            ..here
        };
        q.request(pick, || Ok(&picked), stop, near).unwrap();
        assert!(!first.get());
        q.request(
            Request {
                at: (0., 0.002),
                ..pick
            },
            || Ok(&there),
            stop,
            near,
        )
        .unwrap();
        assert!(first.get() && picked.get() && !there.get());
        q.cancel(false, near, stop).unwrap();
        assert_eq!(q.generation, 1);
        assert!(q.last.is_some() && !there.get());
        q.cancel(true, near, stop).unwrap();
        assert!(q.closed && there.get());
        assert_eq!(q.request(here, || panic!(), stop, near), Ok(None));
    }
    #[test]
    fn strict_boundaries_and_polar_scale() {
        assert!(!same((0., 0.), (0., 0.001), 0.001));
        let far = far_from((90., 0.), 111320. * 0.05, |_| 0., |x, _| x.abs());
        assert!(!far((90., 1.)));
        assert!(far((90., 1.001)));
    }
}

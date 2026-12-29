//! Host-local admission. Callers supply monotonic timestamps so a simulated clock drives the same transitions.
pub const TOKEN_EPS: f64 = 1e-4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ZeroRate;

pub fn token_wait(missing: f64, rate: f64) -> Result<f64, ZeroRate> {
    if rate == 0.0 {
        return Err(ZeroRate);
    }
    Ok(missing / rate)
}

use std::collections::VecDeque;

pub struct NetBucket {
    rate: f64,
    burst: f64,
    tokens: f64,
    at: f64,
    paused_until: Option<f64>,
}

impl NetBucket {
    pub fn rate(&self) -> f64 {
        self.rate
    }
    fn refill(&mut self, now: f64) {
        if let Some(until) = self.paused_until {
            if now < until {
                return;
            }
            self.at = self.at.max(until);
            self.paused_until = None;
        }
        if now > self.at {
            self.tokens = self.burst.min(self.tokens + (now - self.at) * self.rate);
            self.at = now;
        }
    }
}

impl NetBucket {
    pub fn new(rate: f64, burst: f64, now: f64) -> Self {
        Self {
            rate,
            burst,
            tokens: burst,
            at: now,
            paused_until: None,
        }
    }

    pub fn level(&mut self, now: f64) -> f64 {
        self.refill(now);
        self.tokens
    }

    pub fn wait_time(&mut self, now: f64, floor: f64) -> Result<f64, ZeroRate> {
        self.refill(now);
        let need = 1.0 + floor;
        if let Some(until) = self.paused_until {
            Ok(until - now + token_wait((need - self.tokens).max(0.0), self.rate)?)
        } else if self.tokens >= need - TOKEN_EPS {
            Ok(0.0)
        } else {
            token_wait(need - self.tokens, self.rate)
        }
    }

    /// None on a pause or a timeout, zero on admission, otherwise the wait until the caller can try again.
    pub fn take(
        &mut self,
        now: f64,
        deadline: Option<f64>,
        floor: f64,
    ) -> Result<Option<f64>, ZeroRate> {
        let wait = self.wait_time(now, floor.min((self.burst - 1.0).max(0.0)))?;
        if self.paused_until.is_some() {
            return Ok(None);
        }
        if wait <= 0.0 {
            self.tokens -= 1.0;
            return Ok(Some(0.0));
        }
        if deadline.is_some_and(|d| now + wait > d) {
            Ok(None)
        } else {
            Ok(Some(wait))
        }
    }

    pub fn try_take(&mut self, now: f64, reserve: f64) -> bool {
        self.refill(now);
        if self.paused_until.is_none()
            && self.tokens >= 1.0 - TOKEN_EPS
            && self.tokens > reserve * self.burst
        {
            self.tokens -= 1.0;
            true
        } else {
            false
        }
    }

    pub fn pause(&mut self, now: f64, until: f64) {
        self.refill(now);
        self.tokens = 0.0;
        self.paused_until = Some(until.max(self.paused_until.unwrap_or(until)));
    }

    pub fn set_rate(&mut self, now: f64, rate: f64) {
        self.refill(now);
        self.rate = rate;
    }
}

#[derive(PartialEq)]
enum State {
    Closed,
    Open,
    HalfOpen,
}

pub struct NetBreaker {
    threshold: i64,
    window: f64,
    base: f64,
    max_open: f64,
    open_s: f64,
    open_until: f64,
    trips: u64,
    probing: bool,
    failures: VecDeque<f64>,
    state: State,
}

impl NetBreaker {
    pub fn open_s(&self) -> f64 {
        self.open_s
    }
    pub fn open_until(&self) -> f64 {
        self.open_until
    }
    pub fn trips(&self) -> u64 {
        self.trips
    }
    pub fn new(threshold: i64, window: f64, open_s: f64, max_open: f64) -> Self {
        Self {
            threshold,
            window,
            base: open_s,
            max_open,
            open_s,
            open_until: 0.0,
            trips: 0,
            probing: false,
            failures: VecDeque::new(),
            state: State::Closed,
        }
    }

    pub fn state(&self) -> &'static str {
        match self.state {
            State::Closed => "closed",
            State::Open => "open",
            State::HalfOpen => "half-open",
        }
    }

    pub fn allow(&mut self, now: f64) -> (bool, bool, f64) {
        if self.state == State::Closed {
            return (true, false, 0.0);
        }
        if self.state == State::Open {
            if now < self.open_until {
                return (false, false, self.open_until - now);
            }
            self.state = State::HalfOpen;
        }
        if self.probing {
            return (false, false, 1.0);
        }
        self.probing = true;
        (true, true, 0.0)
    }

    pub fn may_try(&self, now: f64) -> bool {
        self.state == State::Closed
            || (!self.probing && (self.state != State::Open || now >= self.open_until))
    }

    pub fn is_open(&self) -> bool {
        self.state != State::Closed
    }

    pub fn release_probe(&mut self) {
        self.probing = false;
    }

    pub fn success(&mut self) -> bool {
        if self.state == State::Open {
            return false;
        }
        self.failures.clear();
        self.probing = false;
        if self.state == State::Closed {
            return false;
        }
        self.state = State::Closed;
        self.open_s = self.base;
        true
    }

    pub fn failure(&mut self, now: f64) -> bool {
        match self.state {
            State::Open => return false,
            State::HalfOpen => self.open_s = self.max_open.min(self.open_s * 2.0),
            State::Closed => {
                self.failures.push_back(now);
                while self
                    .failures
                    .front()
                    .is_some_and(|&at| now - at > self.window)
                {
                    self.failures.pop_front();
                }
                if (self.failures.len() as i64) < self.threshold {
                    return false;
                }
            }
        }
        self.trip(now, self.open_s);
        true
    }

    pub fn trip(&mut self, now: f64, seconds: f64) {
        let end = now + seconds;
        self.open_until = if self.state == State::Open {
            self.open_until.max(end)
        } else {
            end
        };
        self.state = State::Open;
        self.probing = false;
        self.failures.clear();
        self.trips += 1;
    }
}

/// Daily admission is based on requests already made. The persisted day counters also include worker-independent
/// session() requests. The fetcher owns those counters and resets this state when the UTC date rolls over.
pub struct NetBudget {
    soft: Option<i64>,
    hard: Option<i64>,
    predownload_share: f64,
    warning_share: f64,
    repeat_s: f64,
    warned: f64,
    warned_over: f64,
    half_rate: bool,
}

pub type BudgetDecision = (bool, Option<&'static str>, Option<(String, bool)>);

impl NetBudget {
    pub fn new(
        soft: Option<i64>,
        hard: Option<i64>,
        predownload_share: f64,
        warning_share: f64,
        repeat_s: f64,
    ) -> Self {
        Self {
            soft,
            hard,
            predownload_share,
            warning_share,
            repeat_s,
            warned: 0.0,
            warned_over: 0.0,
            half_rate: false,
        }
    }

    /// Returns a rate change, a warning to log, and a rejection with whether it increments the budget counter.
    pub fn check(&mut self, used: i64, kind: &str, now: f64) -> BudgetDecision {
        let ahead = kind == "predownload";
        let fraction = (100.0 * self.predownload_share).round_ties_even();
        if let Some(hard) = self.hard {
            if used >= hard {
                return (
                    false,
                    None,
                    Some((format!("daily limit of {hard} requests reached"), true)),
                );
            }
            if ahead && used as f64 >= self.predownload_share * hard as f64 {
                return (
                    false,
                    None,
                    Some((
                        format!("past {fraction} % of the daily limit (downloads ahead)"),
                        false,
                    )),
                );
            }
        }
        let Some(soft) = self.soft else {
            return (false, None, None);
        };
        let warn_at = used as f64 >= self.warning_share * soft as f64;
        let halve = used >= soft && !self.half_rate;
        let mut warning = None;
        if used >= soft {
            self.half_rate = true;
            if self.warned_over == 0.0 || now - self.warned_over >= self.repeat_s {
                self.warned = now;
                self.warned_over = now;
                warning = Some("over");
            }
        } else if warn_at && self.warned == 0.0 {
            self.warned = now;
            warning = Some("near");
        }
        let refusal = if ahead && used as f64 >= self.predownload_share * soft as f64 {
            Some((
                format!("past {fraction} % of the daily budget (downloads ahead)"),
                false,
            ))
        } else if warn_at && !matches!(kind, "demand" | "urgent") {
            let percent = (100.0 * self.warning_share).round_ties_even();
            Some((format!("past {percent} % of the daily budget"), true))
        } else {
            None
        };
        (halve, warning, refusal)
    }

    pub fn reset(&mut self) -> bool {
        self.warned = 0.0;
        self.warned_over = 0.0;
        std::mem::take(&mut self.half_rate)
    }
}

/// Refresh of a stale copy, under the owning cache's lock. All timestamps
/// use the caller's clock. The first failure in a run is logged at info.
#[derive(Debug)]
pub struct Backoff {
    pub base_s: f64,
    pub max_s: f64,
    pub failures: u64,
    pub until: Option<f64>,
}
impl Backoff {
    pub fn new(base_s: f64, max_s: Option<f64>) -> Self {
        let cap = max_s.unwrap_or(8. * base_s);
        Self {
            base_s,
            max_s: if cap > base_s { cap } else { base_s },
            failures: 0,
            until: None,
        }
    }
    pub fn due(&self, now: f64) -> bool {
        self.until.is_none_or(|until| now >= until)
    }
    pub fn failed(&mut self, now: f64) -> bool {
        let delay = self.base_s * (1u32 << self.failures.min(30)) as f64;
        self.failures = self.failures.saturating_add(1);
        self.until = Some(
            now + if delay < self.max_s {
                delay
            } else {
                self.max_s
            },
        );
        self.failures == 1
    }
    pub fn ok(&mut self) {
        self.failures = 0;
        self.until = None;
    }
}

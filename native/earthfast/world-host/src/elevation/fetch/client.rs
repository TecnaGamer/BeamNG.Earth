//! What the Python server allows itself at one host (server/netfetch.py): a
//! token bucket, a circuit breaker and few retries. The daily budget and the
//! counters are not ported. One process, one client for each host.
use super::{Answer, Lost, Part, Transport};
use std::{
    collections::VecDeque,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, MutexGuard,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

/// Requests per second at the project's tile host, and how many may come at once.
const RATE: f64 = 50.;
const BURST: f64 = 200.;
/// Tokens that a wanted tile leaves in the bucket.
const SPARE: f64 = 2.;

/// What this process allows itself at one host.
#[derive(Clone, Copy)]
pub(crate) struct Rules {
    pub rate: f64,
    pub burst: f64,
    /// At most `burst` less one, or no request ever goes out.
    pub spare: f64,
    pub attempts: u32,
    /// Seconds, at most, before the second attempt. Then twice as long.
    pub delay: f64,
    /// Seconds, at most, that the host is left alone after failures.
    pub open: f64,
}

impl Rules {
    /// The project's tile host.
    pub(crate) const TILES: Self = Self {
        rate: RATE,
        burst: BURST,
        spare: SPARE,
        attempts: 3,
        delay: 0.5,
        open: MAX_OPEN,
    };
}

/// A token short by rounding counts.
const EPSILON: f64 = 1e-4;
/// The longest wait for a token.
const MAX_WAIT: f64 = 30.;

const MAX_DELAY: f64 = 60.;

/// This many failures in the window open the breaker.
const THRESHOLD: usize = 5;
const WINDOW: f64 = 30.;
const OPEN: f64 = 30.;
const MAX_OPEN: f64 = 900.;

/// Time and chance come from outside, so that no test has to wait.
pub(crate) trait Clock: Send + Sync {
    /// Seconds that never go backwards.
    fn now(&self) -> f64;
    /// Seconds since 1970.
    fn wall(&self) -> f64;
    /// Evenly from 0 to 1.
    fn chance(&self) -> f64;
    fn sleep(&self, seconds: f64);
}

pub(crate) struct System(pub Instant);

impl Clock for System {
    fn now(&self) -> f64 {
        self.0.elapsed().as_secs_f64()
    }
    fn wall(&self) -> f64 {
        let since = SystemTime::now().duration_since(UNIX_EPOCH);
        since.unwrap_or_default().as_secs_f64()
    }
    fn chance(&self) -> f64 {
        let mut bytes = [0; 4];
        // Without random numbers the middle is as good as any.
        getrandom::fill(&mut bytes).map_or(0.5, |()| {
            f64::from(u32::from_le_bytes(bytes)) / f64::from(u32::MAX)
        })
    }
    fn sleep(&self, seconds: f64) {
        std::thread::sleep(Duration::from_secs_f64(seconds));
    }
}

struct Bucket {
    rate: f64,
    burst: f64,
    spare: f64,
    tokens: f64,
    at: f64,
    paused_until: Option<f64>,
}

impl Bucket {
    fn new(rate: f64, burst: f64, now: f64) -> Self {
        Self {
            rate,
            burst,
            spare: SPARE,
            tokens: burst,
            at: now,
            paused_until: None,
        }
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

    /// Zero with a token, else the wait until the next try. None if the
    /// host asked for a pause, or if the token would come after `deadline`.
    fn take(&mut self, now: f64, deadline: f64) -> Option<f64> {
        self.refill(now);
        if self.paused_until.is_some() {
            return None;
        }
        let missing = 1. + self.spare - self.tokens;
        if missing <= EPSILON {
            self.tokens -= 1.;
            return Some(0.);
        }
        let wait = missing / self.rate;
        (now + wait <= deadline).then_some(wait)
    }

    fn pause(&mut self, now: f64, until: f64) {
        self.refill(now);
        self.tokens = 0.;
        self.paused_until = Some(until.max(self.paused_until.unwrap_or(until)));
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum State {
    Closed,
    Open,
    HalfOpen,
}

/// After the open time one request may probe the host. Its success closes the
/// breaker, its failure opens it for twice as long.
struct Breaker {
    state: State,
    open_s: f64,
    /// The most of them.
    longest: f64,
    open_until: f64,
    probing: bool,
    failures: VecDeque<f64>,
}

impl Breaker {
    fn new() -> Self {
        Self {
            state: State::Closed,
            open_s: OPEN,
            longest: MAX_OPEN,
            open_until: 0.,
            probing: false,
            failures: VecDeque::new(),
        }
    }

    /// Whether this request is the probe, or the seconds to wait.
    fn allow(&mut self, now: f64) -> Result<bool, f64> {
        if self.state == State::Closed {
            return Ok(false);
        }
        if self.state == State::Open {
            if now < self.open_until {
                return Err(self.open_until - now);
            }
            self.state = State::HalfOpen;
        }
        if self.probing {
            return Err(1.);
        }
        self.probing = true;
        Ok(true)
    }

    /// While open, only a request from before can still succeed. It changes
    /// nothing: only the probe closes the breaker.
    fn success(&mut self) {
        self.failures.clear();
        self.probing = false;
        if self.state == State::HalfOpen {
            self.state = State::Closed;
            self.open_s = OPEN;
        }
    }

    fn failure(&mut self, now: f64) {
        match self.state {
            State::Open => return,
            State::HalfOpen => self.open_s = self.longest.min(self.open_s * 2.),
            State::Closed => {
                self.failures.push_back(now);
                self.failures.retain(|at| now - at <= WINDOW);
                if self.failures.len() < THRESHOLD {
                    return;
                }
            }
        }
        self.trip(now, self.open_s);
    }

    fn trip(&mut self, now: f64, seconds: f64) {
        let end = now + seconds;
        self.open_until = if self.state == State::Open {
            self.open_until.max(end)
        } else {
            end
        };
        self.state = State::Open;
        self.probing = false;
        self.failures.clear();
    }
}

/// Days from 1970 to a date of the Gregorian calendar.
fn days(year: i64, month: i64, day: i64) -> i64 {
    // The year starts in March, so the leap day is its last one.
    let (y, m) = if month > 2 {
        (year, month - 3)
    } else {
        (year - 1, month + 9)
    };
    365 * y + y / 4 - y / 100 + y / 400 + (153 * m + 2) / 5 + day - 719_469
}

/// An HTTP date in its three forms. All of them are UTC.
fn http_time(value: &str) -> Option<f64> {
    const MONTHS: [&str; 12] = [
        "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
    ];
    let words = value.split([' ', ',', '-']).filter(|w| !w.is_empty());
    let (day, month, year, time) = match words.collect::<Vec<_>>()[..] {
        [_, d, m, y, t, zone] if zone.eq_ignore_ascii_case("GMT") => (d, m, y, t),
        [_, m, d, t, y] => (d, m, y, t),
        _ => return None,
    };
    let number = |text: &str| text.parse::<u32>().ok().map(i64::from);
    let month = month.to_ascii_lowercase();
    let month = MONTHS.iter().position(|m| *m == month)? as i64 + 1;
    let year = match number(year)? {
        y @ 0..=68 => y + 2000,
        y @ 69..=99 => y + 1900,
        y => y,
    };
    let (next_year, next) = if month < 12 {
        (year, month + 1)
    } else {
        (year + 1, 1)
    };
    let date = days(year, month, number(day)?);
    if !(days(year, month, 1)..days(next_year, next, 1)).contains(&date) {
        return None;
    }
    let mut clock = time.split(':').map(number);
    let (hour, minute) = (clock.next()??, clock.next()??);
    let second = clock.next().unwrap_or(Some(0))?;
    if hour > 23 || minute > 59 || second > 59 || clock.next().is_some() {
        return None;
    }
    Some((date * 86400 + hour * 3600 + minute * 60 + second) as f64)
}

/// Seconds or a date, as a wait of 1 to 900 seconds.
fn retry_after(value: &str, wall: f64) -> Option<f64> {
    let value = value.trim();
    let seconds = match value.parse::<f64>() {
        Ok(seconds) => seconds,
        Err(_) => http_time(value)? - wall,
    };
    (!seconds.is_nan()).then(|| seconds.clamp(1., MAX_OPEN))
}

/// A page where data should be: what a host shows when it is out of order.
fn is_page(answer: &Answer) -> bool {
    let start = &answer.body[..answer.body.len().min(64)];
    let blank = |b: &u8| b.is_ascii_whitespace() || *b == 11;
    let text = &start[start.iter().take_while(|b| blank(b)).count()..];
    let starts = |tag: &[u8]| {
        text.get(..tag.len())
            .is_some_and(|t| t.eq_ignore_ascii_case(tag))
    };
    answer.content_type.contains("text/html") || starts(b"<!doctype html") || starts(b"<html")
}

enum Verdict {
    Data(Part),
    /// The host is well, but it has nothing here.
    Nothing,
    /// The host is not well. Another attempt can help, or not.
    Failed {
        again: bool,
    },
    /// The host said for how long it wants no request.
    Paused(f64),
}

fn judge(part: Part, wall: f64) -> Verdict {
    let answer = &part.answer;
    let status = answer.status;
    let pause = answer
        .retry_after
        .as_deref()
        .filter(|_| matches!(status, 429 | 503));
    if let Some(seconds) = pause.and_then(|value| retry_after(value, wall)) {
        return Verdict::Paused(seconds);
    }
    match status {
        200..=299 if is_page(answer) => Verdict::Failed { again: false },
        // Nobody asks for a 304. Its body is empty, which no reader accepts.
        200..=299 | 304 => Verdict::Data(part),
        404 | 410 => Verdict::Nothing,
        // A tile host never redirects: it means "too many requests".
        300..=399 | 429 | 500 | 502..=504 => Verdict::Failed { again: true },
        _ => Verdict::Failed { again: false },
    }
}

struct Host {
    bucket: Bucket,
    breaker: Breaker,
}

pub(crate) struct Client {
    rules: Rules,
    transport: Arc<dyn Transport>,
    clock: Arc<dyn Clock>,
    host: Mutex<Host>,
}

/// Gives the probe back if it ends without a verdict, also by a panic. The
/// host would stay closed for good otherwise.
struct Probe<'a>(&'a Client, bool);

impl Drop for Probe<'_> {
    fn drop(&mut self) {
        if self.1 {
            self.0.host().breaker.probing = false;
        }
    }
}

impl Client {
    /// For the project's tile host.
    pub(crate) fn new(transport: Arc<dyn Transport>, clock: Arc<dyn Clock>) -> Self {
        Self::with_rules(transport, clock, Rules::TILES)
    }

    /// As for the tile host, but slower.
    pub(super) fn with_limits(
        transport: Arc<dyn Transport>,
        clock: Arc<dyn Clock>,
        rate: f64,
        burst: f64,
    ) -> Self {
        let rules = Rules {
            rate,
            burst,
            ..Rules::TILES
        };
        Self::with_rules(transport, clock, rules)
    }

    pub(crate) fn with_rules(
        transport: Arc<dyn Transport>,
        clock: Arc<dyn Clock>,
        rules: Rules,
    ) -> Self {
        let mut bucket = Bucket::new(rules.rate, rules.burst, clock.now());
        bucket.spare = rules.spare;
        let mut breaker = Breaker::new();
        breaker.longest = rules.open;
        let host = Host { bucket, breaker };
        Self {
            rules,
            transport,
            clock,
            host: Mutex::new(host),
        }
    }

    /// Never held during a request or a wait.
    fn host(&self) -> MutexGuard<'_, Host> {
        self.host.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn admit(&self) -> Result<bool, String> {
        let allowed = self.host().breaker.allow(self.clock.now());
        allowed.map_err(|wait| format!("no request for {wait:.0} s after failures"))
    }

    /// At least one look at `stop`, and one every 50 ms.
    fn pause(&self, seconds: f64, stop: &AtomicBool) -> Result<(), String> {
        let end = self.clock.now() + seconds;
        loop {
            let left = end - self.clock.now();
            if stop.load(Ordering::Relaxed) {
                return Err("stopped".into());
            } else if left <= 0. {
                return Ok(());
            }
            self.clock.sleep(left.clamp(1e-6, 0.05));
        }
    }

    fn token(&self, stop: &AtomicBool) -> Result<(), String> {
        let deadline = self.clock.now() + MAX_WAIT;
        loop {
            let wait = self.host().bucket.take(self.clock.now(), deadline);
            match wait.ok_or("too many requests")? {
                0. => return self.pause(0., stop),
                seconds => self.pause(seconds, stop)?,
            }
        }
    }

    /// The body of this address, or the cause for the log.
    pub(crate) fn get(
        &self,
        url: &str,
        limit: usize,
        stop: &AtomicBool,
    ) -> Result<Vec<u8>, String> {
        let part = self.send(limit, stop, || {
            let answer = self.transport.get(url, limit)?;
            Ok(Part {
                answer,
                etag: None,
                content_range: None,
            })
        })?;
        Ok(part.answer.body)
    }

    /// A good answer after a few attempts (Rules), each of them one `ask`. The
    /// caller checks what the answer says: that is no fault of the host.
    /// Blocks: call it on a thread of its own.
    pub(crate) fn send(
        &self,
        limit: usize,
        stop: &AtomicBool,
        ask: impl Fn() -> Result<Part, Lost>,
    ) -> Result<Part, String> {
        let mut probe = Probe(self, self.admit()?);
        let attempts = if probe.1 { 1 } else { self.rules.attempts };
        let mut attempt = 0;
        loop {
            self.token(stop)?;
            let (verdict, cause) = match ask() {
                Ok(part) if part.answer.body.len() <= limit => {
                    let status = part.answer.status;
                    let page = if is_page(&part.answer) {
                        ", a web page"
                    } else {
                        ""
                    };
                    let cause = format!("HTTP {status}{page}");
                    (judge(part, self.clock.wall()), cause)
                }
                Err(Lost::Io(cause)) => (Verdict::Failed { again: true }, cause),
                // Says nothing about the host. A probe is given back.
                _ => return Err(format!("more than {limit} bytes")),
            };
            let (again, now) = (
                matches!(verdict, Verdict::Failed { again: true }),
                self.clock.now(),
            );
            {
                let mut host = self.host();
                match verdict {
                    Verdict::Data(_) | Verdict::Nothing => host.breaker.success(),
                    Verdict::Failed { .. } => host.breaker.failure(now),
                    Verdict::Paused(seconds) => {
                        host.bucket.pause(now, now + seconds);
                        host.breaker.trip(now, seconds);
                    }
                }
            }
            probe.1 = false;
            attempt += 1;
            match verdict {
                Verdict::Data(part) => return Ok(part),
                Verdict::Paused(s) => return Err(format!("{cause}, no request for {s:.0} s")),
                _ if !again || attempt == attempts => return Err(cause),
                _ => {}
            }
            let most = MAX_DELAY.min(self.rules.delay * f64::from(1 << (attempt - 1)));
            self.pause(most * self.clock.chance(), stop)?;
            // Another request may have opened the breaker meanwhile.
            probe.1 = self.admit()?;
        }
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// Time that only passes when somebody sleeps.
    pub(crate) struct Manual(pub Mutex<f64>);
    impl Clock for Manual {
        fn now(&self) -> f64 {
            *self.0.lock().unwrap()
        }
        fn wall(&self) -> f64 {
            784111700. // Sun, 06 Nov 1994 08:48:20 GMT
        }
        fn chance(&self) -> f64 {
            0.5
        }
        fn sleep(&self, seconds: f64) {
            *self.0.lock().unwrap() += seconds;
        }
    }

    /// A short name for each answer of the tests.
    pub(crate) fn answer(name: &str) -> Result<Answer, Lost> {
        let (status, retry_after, content_type, body) = match name {
            "io" => return Err(Lost::Io("reset".into())),
            "big" => return Err(Lost::TooLarge),
            "long" => (500, None, "", &[b'x'; 101][..]),
            "ok" => (200, None, "", &b"data"[..]),
            "html" => (200, None, "text/html; charset=utf-8", &b"data"[..]),
            "page" => (200, None, "", &b" \n\x0b<!DOCTYPE html>"[..]),
            "page2" => (200, None, "", &b"<HTML>"[..]),
            "404r" => (404, Some("7"), "", &b""[..]),
            "500r" => (500, Some("7"), "", &b""[..]),
            "429r" => (429, Some("5"), "", &b""[..]),
            "429x" => (429, Some("soon"), "", &b""[..]),
            "503r" => (503, Some("Sun, 06 Nov 1994 08:49:37 GMT"), "", &b""[..]),
            status => (status.parse().unwrap(), None, "", &b"body"[..]),
        };
        Ok(Answer {
            status,
            retry_after: retry_after.map(str::to_owned),
            content_type: content_type.to_owned(),
            body: body.to_vec(),
        })
    }

    #[derive(Default)]
    struct Script(Mutex<VecDeque<&'static str>>);
    impl Transport for Script {
        fn get(&self, _: &str, _: usize) -> Result<Answer, Lost> {
            let next = self.0.lock().unwrap().pop_front();
            answer(next.expect("one request too many"))
        }
    }

    /// Requests are divided by `/`, `+` lets seconds pass before one. The
    /// result of each: success, attempts, seconds since the start, breaker.
    fn play(script: &'static str) -> String {
        let (answers, clock) = (
            Arc::new(Script::default()),
            Arc::new(Manual(1000f64.into())),
        );
        let client = Client::new(answers.clone(), clock.clone());
        let mut out = Vec::new();
        for request in script.split(" / ") {
            let mut words: VecDeque<_> = request.split(' ').collect();
            if let Some(seconds) = words[0].strip_prefix('+') {
                clock.sleep(seconds.parse().unwrap());
                words.pop_front();
            }
            let given = words.len();
            *answers.0.lock().unwrap() = words;
            let good = client.get("", 100, &AtomicBool::new(false)).is_ok();
            let sent = given - answers.0.lock().unwrap().len();
            let time = ((clock.now() - 1000.) * 1e4).round() / 1e4;
            let b = &client.host().breaker;
            out.push(format!(
                "{} {sent} {time} {:?} {}",
                u8::from(good),
                b.state,
                b.open_s
            ));
        }
        out.join(", ")
    }

    // The expected values below were recorded from server/netfetch.py of dev
    // c329067d: Fetcher.get with a clock that only sleep moves and a jitter of
    // one half, NetBucket, NetBreaker and parse_retry_after.

    const GET: &str = "\
ok | 1 1 0 Closed 30
206 | 1 1 0 Closed 30
html | 0 1 0 Closed 30
page | 0 1 0 Closed 30
page2 | 0 1 0 Closed 30
404 | 0 1 0 Closed 30
410 | 0 1 0 Closed 30
404r | 0 1 0 Closed 30
304 | 1 1 0 Closed 30
429r | 0 1 0 Open 30
503r | 0 1 0 Open 30
429x 429x 429x | 0 3 0.75 Closed 30
302 301 307 | 0 3 0.75 Closed 30
302 ok | 1 2 0.25 Closed 30
429 ok | 1 2 0.25 Closed 30
500 502 503 | 0 3 0.75 Closed 30
504 ok | 1 2 0.25 Closed 30
500r ok | 1 2 0.25 Closed 30
io io io | 0 3 0.75 Closed 30
io ok | 1 2 0.25 Closed 30
400 | 0 1 0 Closed 30
403 | 0 1 0 Closed 30
501 | 0 1 0 Closed 30
505 | 0 1 0 Closed 30
100 | 0 1 0 Closed 30
big | 0 1 0 Closed 30
long | 0 1 0 Closed 30
500 500 500 / 500 500 / ok / +29 ok / +1.5 500 / +59 ok / +1 ok / ok | 0 3 0.75 Closed 30, 0 2 1.5 Open 30, 0 0 1.5 Open 30, 0 0 30.5 Open 30, 0 1 32 Open 60, 0 0 91 Open 60, 1 1 92 Closed 30, 1 1 92 Closed 30
500 500 500 / 500 500 / +31 long / ok | 0 3 0.75 Closed 30, 0 2 1.5 Open 30, 0 1 32.5 HalfOpen 30, 1 1 32.5 Closed 30
400 / 400 / 400 / 400 / 404 / 400 / ok | 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 1 1 0 Closed 30
400 / 400 / 400 / 400 / +31 400 / ok | 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 31 Closed 30, 1 1 31 Closed 30
429r / ok / +4 ok / +1.1 ok / ok | 0 1 0 Open 30, 0 0 0 Open 30, 0 0 4 Open 30, 1 1 5.1 Closed 30, 1 1 5.1 Closed 30
400 / 400 / 400 / 400 / 500 / +31 ok | 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0.25 Open 30, 1 1 31.25 Closed 30
500 500 500 / 500 429r / +5 ok | 0 3 0.75 Closed 30, 0 2 1 Open 30, 1 1 6.06 Closed 30
html / html / html / html / html / ok | 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Closed 30, 0 1 0 Open 30, 0 0 0 Open 30";

    const BREAKER: &str = "\
f0 f10 f20 f30 f40 a40 | yes Closed 30 0
f41 s41 f72 f200 f200 f200 s200 f200 f200 f200 f200 a200 | yes Closed 30 0
f200 a200 | 30 Open 30 230
a230 r230 a230 | probe HalfOpen 30 230
f230 a290 | probe HalfOpen 60 290
f290 a410 | probe HalfOpen 120 410
f410 a650 | probe HalfOpen 240 650
f650 a1130 | probe HalfOpen 480 1130
f1130 a2030 | probe HalfOpen 900 2030
f2030 a2930 | probe HalfOpen 900 2930
s2930 a2930 | yes Closed 30 2930
t3000:5 a3004 | 1 Open 30 3005
t3001:2 a3004 | 1 Open 30 3005
f3001 s3001 a3004 | 1 Open 30 3005
a3005 a3005 | 1 HalfOpen 30 3005
t3005:900 a3904 | 1 Open 30 3905
a3905 s3905 f3906 a3906 | yes Closed 30 3905
s3906 f4000 f4001 f4002 f4003 f4030 a4030 | 30 Open 30 4060";

    #[test]
    fn requests_go_as_in_python() {
        for (script, expected) in GET.lines().map(|line| line.split_once(" | ").unwrap()) {
            assert_eq!(play(script), expected, "{script}");
        }
    }

    #[test]
    fn the_breaker_moves_as_in_python() {
        // f failure, a allow, s success, r give the probe back, t trip.
        let mut b = Breaker::new();
        for (step, expected) in BREAKER.lines().map(|line| line.split_once(" | ").unwrap()) {
            let mut last = String::new();
            for op in step.split(' ') {
                let (now, seconds) = op[1..].split_once(':').unwrap_or((&op[1..], "0"));
                let now = now.parse().unwrap();
                match op.as_bytes()[0] {
                    b'f' => b.failure(now),
                    b's' => b.success(),
                    b'r' => b.probing = false,
                    b't' => b.trip(now, seconds.parse().unwrap()),
                    _ => {
                        last = match b.allow(now) {
                            Ok(probe) => if probe { "probe" } else { "yes" }.into(),
                            Err(wait) => wait.to_string(),
                        }
                    }
                }
            }
            let got = format!("{last} {:?} {} {}", b.state, b.open_s, b.open_until);
            assert_eq!(got, expected, "{step}");
        }
    }

    struct Never;
    impl Transport for Never {
        fn get(&self, _: &str, _: usize) -> Result<Answer, Lost> {
            unreachable!()
        }
    }

    #[test]
    fn a_host_that_a_player_waits_for_is_asked_again_every_time_as_soon() {
        for (open, expected) in [(MAX_OPEN, 480.), (OPEN, 30.)] {
            let rules = Rules {
                open,
                ..Rules::TILES
            };
            let clock = Arc::new(Manual(0f64.into()));
            let client = Client::with_rules(Arc::new(Never), clock, rules);
            let b = &mut client.host().breaker;
            let mut now = 0.;
            b.trip(now, OPEN);
            for _ in 0..4 {
                now = b.open_until;
                assert_eq!(b.allow(now), Ok(true));
                b.failure(now);
            }
            assert_eq!(b.open_until - now, expected);
        }
    }

    #[test]
    fn the_bucket_counts_as_in_python() {
        let mut bucket = Bucket::new(RATE, BURST, 0.);
        for _ in 0..197 {
            assert_eq!(bucket.take(0., 30.), Some(0.));
        }
        // take: time, wait (negative: refused), tokens after it. "0 0 2"
        let mut run = |steps: &str| {
            for step in steps.split(", ") {
                let numbers: Vec<f64> = step.split(' ').filter_map(|n| n.parse().ok()).collect();
                match numbers[..] {
                    [now, wait, tokens] => {
                        let got = bucket.take(now, now + MAX_WAIT).unwrap_or(-1.);
                        assert!((got - wait).abs() < 1e-9, "{step}: {got}");
                        assert!((bucket.tokens - tokens).abs() < 1e-9, "{step}");
                    }
                    [now, until] => bucket.pause(now, until),
                    _ => panic!("{step}"),
                }
            }
        };
        run("0 0 2, 0 0.02 2, 0.01 0.01 2.5, 0.02 0 2, 0.05 0 2.5, 0.05 0.01 2.5, 0.1 0 4");
        run("pause 1 6, 2 -1 0, 6 0.06 0, 6.03 0.03 1.5, 6.06 0 2, 5 0.02 2");
        // The longer pause counts.
        run("pause 7 9, pause 7.5 8, 8.5 -1 0, 9.06 0 2, 500 0 199");
        // A token after the deadline is not waited for.
        let mut slow = Bucket::new(0.05, 4., 0.);
        let waits = [0, 1, 2].map(|_| slow.take(0., MAX_WAIT));
        assert_eq!(waits, [Some(0.), Some(0.), Some(20.)]);
        assert_eq!(slow.take(0., 19.), None);
    }

    #[test]
    fn retry_after_reads_as_in_python() {
        // The cases of the weather client are among them.
        for (value, expected) in [
            ("0", Some(1.)),
            (" -4 ", Some(1.)),
            ("25.25", Some(25.25)),
            ("987654", Some(900.)),
            ("5", Some(5.)),
            ("inf", Some(900.)),
            ("-inf", Some(1.)),
            ("1e2", Some(100.)),
            ("NaN", None),
            ("bad", None),
            ("", None),
            ("5 s", None),
            ("Mon, 29 Feb 2021 10:00:00 GMT", None),
            ("Tue, 29 Feb 2000 10:00:00 GMT", Some(900.)),
            ("Sun, 06 Nov 1994 08:49:37 GMT", Some(77.)),
            ("Sunday, 06-Nov-94 08:49:37 GMT", Some(77.)),
            ("Sun Nov  6 08:49:37 1994", Some(77.)),
            ("Sun, 06 Nov 1994 08:49 GMT", Some(40.)),
            ("Sun, 06 Nov 1994 08:41:00 GMT", Some(1.)),
            ("Sun, 06 Nov 1994 23:59:59 GMT", Some(900.)),
            ("Sun, 06 Nov 1994 24:00:00 GMT", None),
            ("Sun, 06 Nov 1994", None),
            ("Sun, 32 Nov 1994 08:49:37 GMT", None),
            ("Sun, 06 Foo 1994 08:49:37 GMT", None),
        ] {
            assert_eq!(retry_after(value, 784111700.), expected, "{value}");
        }
        assert_eq!((days(1970, 1, 1), days(2024, 2, 29)), (0, 19782));
    }

    #[test]
    fn a_stop_ends_the_wait_and_a_panic_gives_the_probe_back() {
        struct Bad(Arc<AtomicBool>);
        impl Transport for Bad {
            fn get(&self, url: &str, _: usize) -> Result<Answer, Lost> {
                assert!(url != "panic", "on purpose");
                self.0.store(true, Ordering::Relaxed);
                answer("500")
            }
        }
        let (stop, clock) = (Arc::default(), Arc::new(Manual(1000f64.into())));
        let client = Client::new(Arc::new(Bad(Arc::clone(&stop))), clock.clone());
        assert_eq!(client.get("", 9, &stop).unwrap_err(), "stopped");
        assert_eq!(clock.now(), 1000.);
        client.host().breaker.trip(1000., 5.);
        clock.sleep(5.);
        let get = || client.get("panic", 9, &AtomicBool::new(false));
        assert!(std::panic::catch_unwind(std::panic::AssertUnwindSafe(get)).is_err());
        assert_eq!(client.admit(), Ok(true));
    }
}

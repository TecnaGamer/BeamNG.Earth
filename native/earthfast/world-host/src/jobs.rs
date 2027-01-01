//! Jobs that Python still does for the native server: a worker process (server/jobworker.py) over
//! two pipes, started, fed, watched, cancelled, ended and replaced by the thread that owns it.
//! Used by world::first_pool.
//!
//! The host names the files, removes them and decides about time and repeats. The worker computes
//! and writes what it is told to write. Offline only so far.
use crate::Message;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    ffi::OsString,
    fmt, fs, io,
    path::PathBuf,
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

mod abandon;
mod build;
mod frame;
#[cfg_attr(windows, path = "jobs/windows.rs")]
#[cfg_attr(not(windows), path = "jobs/unix.rs")]
mod os;
mod process;
mod questions;

pub use build::{Block, Built, Options, Survey};
pub use process::{environment, program, replace, PROGRAM};
pub(crate) use questions::order;
pub use questions::{Key, Order, Reply, Supply};

use abandon::{Abandoned, Running};
use earth_world::host::pool::{due, overdue, process_cpu, Decision, Watch};
use frame::End;
use process::{say, whole, Process};
use questions::Questions;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    /// The host cancelled the job, or stops.
    Cancelled,
    /// The worker does not do what it was asked: an error of this program.
    Refused,
    Disk,
    Memory,
    Failed,
    Died,
    Hung,
    /// Files that the job needs do not come (see Supply).
    Supply,
    /// The answer does not hold what was asked for.
    Answer,
    /// No worker can be started.
    Start,
}

#[derive(Clone, Debug)]
pub struct Fault {
    pub kind: Kind,
    /// For the player's error message and the log.
    pub text: String,
    /// For the log only.
    trace: String,
    again: bool,
}

impl Fault {
    fn new(kind: Kind, text: impl Into<String>) -> Self {
        Self {
            kind,
            text: text.into(),
            trace: String::new(),
            again: matches!(kind, Kind::Memory | Kind::Died | Kind::Cancelled),
        }
    }

    fn cancelled() -> Self {
        Self::new(Kind::Cancelled, "cancelled")
    }

    fn read(fault: &Value) -> Option<Self> {
        let text = |name, most| {
            let text = fault.get(name)?.as_str()?;
            Some(text.chars().take(most).collect::<String>())
        };
        let kind = match fault.get("kind")?.as_str()? {
            "cancelled" => Kind::Cancelled,
            "refused" => Kind::Refused,
            "disk" => Kind::Disk,
            "memory" => Kind::Memory,
            "failed" => Kind::Failed,
            "supply" => Kind::Supply,
            _ => return None,
        };
        let (name, said) = (text("type", 80)?, text("text", 500)?);
        let said = match kind {
            // The player reads this.
            Kind::Supply => format!("The map data of this place cannot be read: {said}"),
            _ => format!("{name}: {said}"),
        };
        let fault = Self::new(kind, said);
        Some(Self {
            trace: text("trace", 4000)?,
            // The worker has dropped a damaged file: the next one asks for it.
            again: fault.again || kind == Kind::Supply,
            ..fault
        })
    }
}

impl fmt::Display for Fault {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{:?}: {}", self.kind, self.text)?;
        // {:#} is for the log.
        if f.alternate() && !self.trace.is_empty() {
            write!(f, "\n{}", self.trace.trim_end())?;
        }
        Ok(())
    }
}

/// Chosen by reading the server and the mod, not by measurement.
#[derive(Clone, Debug)]
pub struct Limits {
    /// Until the hello.
    pub start: Duration,
    /// A job may wait long for its input, so from here on only a worker without CPU use is stopped ...
    pub job: Duration,
    /// ... and at three times that any worker: the game has given up as well.
    pub window: Duration,
    /// A job stopped after this time is not repeated.
    pub repeat: Duration,
    /// For a cancelled job while another one waits for the worker.
    pub grace: Duration,
    /// Between two replacements. The first one starts at once.
    pub pause: Duration,
    /// Without any attempt after three failed starts.
    pub rest: Duration,
    /// For an idle worker that was asked to leave.
    pub bye: Duration,
    /// For a process that was ended, or whose stream has ended.
    pub gone: Duration,
}

impl Default for Limits {
    fn default() -> Self {
        let s = Duration::from_secs;
        Self {
            start: s(120),
            job: s(600),
            window: s(60),
            repeat: s(900),
            grace: s(10),
            pause: s(10),
            rest: s(60),
            bye: s(3),
            gone: s(5),
        }
    }
}

const CEILING: f64 = 3.;
const BUSY: f64 = 0.05;
const POLL: Duration = Duration::from_millis(100);
/// While a job waits for files: it may ask for more a hundred times.
const QUICK: Duration = Duration::from_millis(20);
const STARTS: u32 = 3;
/// Blocks whose map data did not come, that are remembered.
const LACKING: usize = 16;

/// A block whose map data did not come. The game asks again every five seconds for
/// as long as the player stands there, and each attempt costs a worker.
struct Lack {
    /// Its place, its centre there and its size. Not its anchor: each attempt to
    /// arrive somewhere gets a new one.
    block: ([u64; 4], usize),
    fault: Fault,
    times: u32,
    until: Instant,
}

/// The rest after so many failures in a row: none after the first one, then the
/// pause between two workers, twice that, and so on up to six times.
fn rest(times: u32, pause: Duration) -> Duration {
    match times {
        0 | 1 => Duration::ZERO,
        n => pause * (1 << (n - 2).min(3)).min(6),
    }
}

pub struct Settings {
    /// From program.
    pub program: Vec<String>,
    /// From environment.
    pub environment: Vec<(OsString, OsString)>,
    pub options: Options,
    /// Replace a worker whose memory is above this many MB after a job.
    pub rotate_mb: Option<f64>,
    pub limits: Limits,
}

/// What all workers of one session share.
pub struct Shared {
    settings: Settings,
    supply: Option<Arc<dyn Supply>>,
    left: Abandoned,
    /// What the first worker decided for the whole session: part of the cache keys and of the output.
    run: Mutex<Value>,
    /// The oldest first. For all workers: one learns from the others' attempts.
    lacking: Mutex<Vec<Lack>>,
}

impl Shared {
    pub fn new(settings: Settings) -> Arc<Self> {
        Self::with_supply(settings, None)
    }

    /// `supply`: where files come from that a job asks for.
    pub fn with_supply(settings: Settings, supply: Option<Arc<dyn Supply>>) -> Arc<Self> {
        Arc::new(Self {
            supply,
            left: Abandoned::new(&settings.options.out_dir),
            run: Mutex::new(Value::Null),
            lacking: Mutex::default(),
            settings,
        })
    }
}

/// The host's side of a running job. Asked about ten times a second.
pub struct Control<'a> {
    pub cancelled: &'a dyn Fn() -> bool,
    /// Does another job wait for this worker?
    pub waiting: &'a dyn Fn() -> bool,
    /// The program ends: do not wait for anything.
    pub stop: &'a dyn Fn() -> bool,
}

impl Control<'_> {
    fn over(&self) -> bool {
        (self.cancelled)() || (self.stop)()
    }
}

/// One worker process at a time and the rules for it. Used by one thread.
pub struct Owner {
    shared: Arc<Shared>,
    process: Option<Process>,
    /// Workers started so far: the current one's number in the log.
    started: u32,
    failed: u32,
    tried: Option<Instant>,
    replaced: Option<Instant>,
    /// Its memory after the last answer.
    mb: Option<f64>,
    /// Its questions so far.
    asked: u64,
    /// How long the last job had open questions.
    waited: Duration,
    unknown: BTreeSet<String>,
}

impl Owner {
    pub fn new(shared: Arc<Shared>) -> Self {
        Self {
            shared,
            process: None,
            started: 0,
            failed: 0,
            tried: None,
            replaced: None,
            mb: None,
            asked: 0,
            waited: Duration::ZERO,
            unknown: BTreeSet::new(),
        }
    }

    fn limits(&self) -> &Limits {
        &self.shared.settings.limits
    }

    /// The working process, for the log and for tests from outside.
    pub fn pid(&self) -> Option<u32> {
        self.process.as_ref().map(|p| p.pid)
    }

    /// Start the worker if there is none. Call it early: a start takes seconds.
    pub fn ready(&mut self, control: &Control<'_>) -> Result<(), Fault> {
        if let Some(process) = &self.process {
            match process.receive(Duration::ZERO) {
                None => return Ok(()),
                Some(got) => {
                    let text = match got {
                        Err(End::Closed) => "ended without a job",
                        _ => "spoke without being asked",
                    };
                    self.end(text);
                }
            }
        }
        loop {
            if self.failed >= STARTS {
                let rest = self.limits().rest;
                if self.tried.is_some_and(|t| t.elapsed() < rest) {
                    return Err(Fault::new(
                        Kind::Start,
                        "the Python part of the world server does not start (see the log)",
                    ));
                }
                self.failed = 0;
            }
            if self.started > 0 {
                let pause = self.limits().pause;
                while self.replaced.is_some_and(|t| t.elapsed() < pause) {
                    if control.over() {
                        return Err(Fault::cancelled());
                    }
                    thread::sleep(POLL.min(pause));
                }
                self.replaced = Some(Instant::now());
            }
            self.started += 1;
            (self.mb, self.asked) = (None, 0);
            let begun = Instant::now();
            let result = self.start(control);
            self.tried = Some(Instant::now());
            let id = self.started;
            match result {
                Ok(seconds) => {
                    self.failed = 0;
                    let pid = self.pid().unwrap_or(0);
                    say(&format!("{id} (process {pid}) ready after {seconds:.1} s"));
                    return Ok(());
                }
                Err(fault) if fault.kind == Kind::Cancelled => return Err(fault),
                Err(fault) => {
                    // The same start would be refused again.
                    let refused = fault.kind == Kind::Refused;
                    self.failed = if refused { STARTS } else { self.failed + 1 };
                    let seconds = begun.elapsed().as_secs_f64();
                    say(&format!("{id} not started after {seconds:.1} s: {fault:#}"));
                    // It has answered with a fault: it may be on its way out, and is no worker.
                    self.end("not started");
                }
            }
        }
    }

    fn start(&mut self, control: &Control<'_>) -> Result<f64, Fault> {
        let failed = |text: String| Fault::new(Kind::Start, text);
        let shared = self.shared.clone();
        // Later workers of the session wait here until the first one has decided.
        let mut run = shared.run.lock().unwrap_or_else(|e| e.into_inner());
        let init = shared.settings.options.init(&run).map_err(failed)?;
        let init = json!({"n": 0, "kind": "init", "args": init});
        let init = frame::pack(&init).map_err(|e| failed(e.to_string()))?;
        let settings = &shared.settings;
        let process = Process::start(&settings.program, &settings.environment)
            .map_err(|e| failed(format!("{}: {e}", settings.program[0])))?;
        process.send(init);
        self.process = Some(process);
        // A job cancelled meanwhile does not stop the start: the next job needs the worker, too.
        let never = || false;
        let control = Control {
            cancelled: &never,
            waiting: &never,
            stop: control.stop,
        };
        let hello = self.answer(None, &control)?;
        let [cells, tags] = ["cells", "tags"].map(|k| hello.get(k).cloned().unwrap_or(Value::Null));
        let hello = hello.as_object();
        let read = || {
            let hello = hello?;
            let pid = u32::try_from(whole(hello, "pid")?)
                .ok()
                .filter(|&p| p > 0)?;
            let kinds = hello.get("kinds")?.as_array()?;
            let run = hello.get("run")?;
            let sound = run.as_object()?.values().all(|v| match v {
                Value::Null => true,
                Value::String(v) => v.len() <= 4096,
                _ => false,
            });
            let kinds = ["build", "survey"]
                .iter()
                .all(|k| kinds.iter().any(|v| v == k));
            (sound && kinds).then_some((pid, run, hello.get("start_s")?.as_f64()?))
        };
        let done = match read() {
            None => Err("the worker's hello lacks something".into()),
            Some((_, new, _)) if !run.is_null() && *run != *new => {
                Err("the worker did not take the session's values".into())
            }
            Some((pid, new, seconds)) => {
                let process = self.process.as_mut().expect("it has answered");
                process.attach(pid).map(|()| {
                    *run = new.clone();
                    seconds
                })
            }
        };
        if let (Ok(_), Some(supply)) = (&done, &shared.supply) {
            supply.hello(&cells);
            supply.tags(&tags);
        }
        done.map_err(|text| {
            self.end(&text);
            failed(text)
        })
    }

    /// End the worker now. The caller may remove its files after this.
    fn end(&mut self, why: &str) {
        if let Some(mut process) = self.process.take() {
            let (Ok(how) | Err(how)) = process.kill(self.limits().gone);
            say(&format!("{} ended: {why} ({how})", self.started));
        }
    }

    fn leave(&mut self, why: &str) {
        if let Some(process) = self.process.take() {
            let (Ok(how) | Err(how)) = process.leave(self.limits().bye, self.limits().gone);
            say(&format!("{} left: {why} ({how})", self.started));
        }
    }

    /// Call it after an answer has been handed on, so that the next job finds a worker of a sound size.
    pub fn tidy(&mut self, control: &Control<'_>) {
        let pause = self.limits().pause;
        let most = self.shared.settings.rotate_mb;
        let full = self.mb.zip(most).is_some_and(|(mb, most)| mb > most);
        if full && self.replaced.is_none_or(|t| t.elapsed() >= pause) {
            self.leave("memory");
        }
        // A failed start is in the log, and tried again with the next job.
        let _ = self.ready(control);
    }

    /// Wait for the answer to the last frame, with the limits of a start or of a job.
    fn answer(
        &mut self,
        mut running: Option<&mut Running<'_>>,
        control: &Control<'_>,
    ) -> Result<Value, Fault> {
        let limits = self.limits().clone();
        let process = self.process.as_mut().expect("a frame was sent");
        let start = Instant::now();
        let window = limits.window.as_secs_f64();
        let mut watch = Watch::default();
        let mut sampled = f64::NEG_INFINITY;
        let mut left: Option<Instant> = None;
        let shared = self.shared.clone();
        let supply = shared.supply.as_deref();
        let mut questions = Questions::default();
        // Files that will not come, and since when that is known.
        let mut lacks: Option<(Fault, Instant)> = None;
        let mut asking: Option<Instant> = None;
        self.waited = Duration::ZERO;
        loop {
            let (answers, why) = questions.answers(process.n);
            for answer in answers {
                process.send(frame::pack(&answer).expect("a short frame"));
            }
            if let Some(why) = why {
                lacks.get_or_insert_with(|| (Fault::new(Kind::Supply, why), Instant::now()));
            }
            if let Some(since) = asking.take() {
                self.waited += since.elapsed();
            }
            asking = (!questions.is_empty()).then(Instant::now);
            // The limits are read before the channel: an answer that is there is always used.
            let now = start.elapsed().as_secs_f64();
            let mut verdict = None;
            if (control.stop)() {
                verdict = Some(Fault::cancelled());
            } else if let Some(running) = &mut running {
                if (control.cancelled)() {
                    running.cancel();
                    if (control.waiting)() {
                        let since = left.get_or_insert_with(Instant::now);
                        if since.elapsed() >= limits.grace {
                            verdict = Some(Fault::cancelled());
                        }
                    } else {
                        left = None;
                    }
                }
                if due(now, sampled, window / 12.) {
                    sampled = now;
                    let reading = Ok::<_, ()>((process.pid, process_cpu(process.pid)));
                    let _ = watch.sample(now, window, [reading]);
                }
                let limit = limits.job.as_secs_f64();
                let state = overdue(now, limit, CEILING, BUSY, || Ok::<_, ()>(watch.progress()));
                let why = match state {
                    Ok(Decision::Ceiling) => Some("too long"),
                    Ok(Decision::Idle(_)) => Some("without using the CPU"),
                    _ => None,
                };
                verdict = verdict.or(why.map(|why| Fault {
                    again: start.elapsed() < limits.repeat,
                    ..Fault::new(Kind::Hung, format!("no answer after {now:.0} s, {why}"))
                }));
                if let Some((_, since)) = &lacks {
                    // Else it would go on without them, or look for them elsewhere.
                    running.cancel();
                    if since.elapsed() >= limits.grace {
                        verdict = verdict.or_else(|| Some(Fault::cancelled()));
                    }
                }
            } else if start.elapsed() >= limits.start {
                verdict = Some(Fault::new(Kind::Hung, format!("no hello after {now:.0} s")));
            }
            let wait = if verdict.is_some() {
                Duration::ZERO
            } else if questions.is_empty() {
                POLL.min(limits.job)
            } else {
                QUICK
            };
            // Whatever the worker says of a job whose files did not come.
            let lack = |fault: Fault| match &lacks {
                Some((lack, _)) if fault.kind != Kind::Died => lack.clone(),
                _ => fault,
            };
            match process.receive(wait) {
                Some(Ok(head)) if running.is_some() && head.contains_key("ask") => {
                    let heard = questions.hear(&head, process.n, &mut self.asked, supply);
                    if let Err(text) = heard {
                        self.end(&text);
                        return Err(lack(Fault::new(Kind::Answer, text)));
                    }
                }
                Some(Ok(head)) => match self.reply(&head) {
                    Ok(result) if lacks.is_some() => {
                        let said = result.err().unwrap_or_else(Fault::cancelled);
                        return Err(lack(said));
                    }
                    Ok(result) => return result,
                    Err(text) => {
                        self.end(&text);
                        return Err(Fault::new(Kind::Answer, text));
                    }
                },
                Some(Err(End::Broken(text))) => {
                    self.end(&text);
                    return Err(Fault::new(Kind::Answer, text));
                }
                Some(Err(End::Closed)) => {
                    let (Ok(how) | Err(how)) = process.ended(limits.gone);
                    self.process = None;
                    return Err(Fault::new(Kind::Died, format!("the worker ended: {how}")));
                }
                None => {
                    if let Some(fault) = verdict {
                        let fault = lack(fault);
                        self.end(&fault.text);
                        return Err(fault);
                    }
                }
            }
        }
    }

    /// Err: the worker does not keep to the rules of the channel.
    fn reply(&mut self, head: &Message) -> Result<Result<Value, Fault>, String> {
        let n = self.process.as_ref().map(|p| p.n);
        if whole(head, "n") != n {
            return Err(format!("answer {:?} to frame {n:?}", head.get("n")));
        }
        self.mb = match head.get("mb") {
            Some(Value::Null) => None,
            Some(Value::Number(mb)) => mb.as_f64(),
            _ => return Err("an answer without its memory".into()),
        };
        match (head.get("ok"), head.get("fault")) {
            (Some(ok @ Value::Object(_)), None) => Ok(Ok(ok.clone())),
            (None, Some(fault)) => match Fault::read(fault) {
                Some(fault) => Ok(Err(fault)),
                None => Err("a fault that cannot be read".into()),
            },
            _ => Err("an answer without a result".into()),
        }
    }

    /// Send one job and wait for it. On return the worker does nothing more for it.
    fn ask(
        &mut self,
        kind: &str,
        args: &Value,
        running: &mut Running<'_>,
        control: &Control<'_>,
    ) -> Result<Value, Fault> {
        self.ready(control)?;
        let mut told = false;
        while let Err(e) = running.clear() {
            if control.over() {
                return Err(Fault::cancelled());
            }
            if !std::mem::replace(&mut told, true) {
                say(&format!(
                    "the list of left anchors cannot be written, waiting: {e}"
                ));
            }
            thread::sleep(POLL);
        }
        if control.over() {
            return Err(Fault::cancelled());
        }
        let process = self.process.as_mut().expect("it is ready");
        let head = json!({"n": process.n + 1, "kind": kind, "args": args});
        let data = frame::pack(&head).map_err(|e| Fault::new(Kind::Refused, e.to_string()))?;
        process.n += 1;
        process.send(data);
        self.answer(Some(running), control)
    }

    /// Run a job, and once more if that can help. Each attempt has names and a frame of its own.
    fn twice<T>(
        &mut self,
        what: &str,
        control: &Control<'_>,
        mut attempt: impl FnMut(&mut Self) -> Result<T, Fault>,
    ) -> Result<T, Fault> {
        for attempt_no in [1, 2] {
            let (begun, before) = (Instant::now(), (self.started, self.asked));
            let result = attempt(self);
            let seconds = begun.elapsed().as_secs_f64();
            let mb = self.mb.map_or("?".into(), |mb| format!("{mb:.0}"));
            let mut spent = format!("worker {}, {seconds:.1} s, {mb} MB", self.started);
            // A new worker counts from one again.
            let same = self.started == before.0;
            let asked = self.asked - if same { before.1 } else { 0 };
            if asked > 0 {
                let waited = self.waited.as_secs_f64();
                spent += &format!(", {asked} questions for files, waited {waited:.1} s");
            }
            if let Err(Fault {
                kind: Kind::Supply, ..
            }) = result
            {
                // What it made without the files must not come into another block.
                self.leave("map data that a job needed did not come");
                if control.over() {
                    // The player has gone on, nothing is wrong with the worker: the pause
                    // between two replacements is not for the place where they arrive.
                    self.replaced = None;
                }
            }
            let fault = match result {
                Ok(done) => {
                    say(&format!("{what}: done ({spent})"));
                    return Ok(done);
                }
                Err(_) if control.over() => return Err(Fault::cancelled()),
                Err(fault) if fault.kind == Kind::Start => return Err(fault),
                Err(fault) => fault,
            };
            let last = attempt_no == 2 || !fault.again;
            let next = if last { "given up" } else { "repeated" };
            say(&format!(
                "{what}: attempt {attempt_no} {next} ({spent}): {fault:#}"
            ));
            match fault.kind {
                // Nobody asked for this: the worker has read an old list.
                Kind::Cancelled => self.shared.left.renew(),
                Kind::Memory => self.leave("out of memory"),
                _ => {}
            }
            if last {
                return Err(fault);
            }
        }
        unreachable!("the second attempt returns")
    }

    /// The height step and zoom of a new anchor. Ask once and keep it: all its blocks share the step.
    pub fn survey(
        &mut self,
        anchor: u64,
        place: (f64, f64),
        size: usize,
        control: &Control<'_>,
    ) -> Result<Survey, Fault> {
        let shared = self.shared.clone();
        let mut running = shared.left.enter(anchor);
        let args = build::survey_args(place, size);
        self.twice(&format!("survey of anchor {anchor}"), control, |owner| {
            let ok = owner.ask("survey", &args, &mut running, control)?;
            build::survey(ok.as_object().expect("checked in reply"))
        })
    }

    /// Remember a block that map data was missing for, or forget it.
    fn lacks(&self, block: ([u64; 4], usize), result: &Result<Built, Fault>) {
        let mut lacking = self
            .shared
            .lacking
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let found = lacking.iter().position(|lack| lack.block == block);
        let before = found.map(|i| lacking.remove(i));
        match result {
            Err(fault) if fault.kind == Kind::Supply => {
                let times = before.map_or(0, |lack| lack.times) + 1;
                let rest = rest(times, self.limits().pause);
                if !rest.is_zero() {
                    let seconds = rest.as_secs_f64();
                    say(&format!(
                        "{times} times in a row, not again for {seconds:.0} s"
                    ));
                }
                if lacking.len() == LACKING {
                    lacking.remove(0);
                }
                lacking.push(Lack {
                    block,
                    fault: fault.clone(),
                    times,
                    until: Instant::now() + rest,
                });
            }
            // Nothing was learned about its map data.
            Err(_) => lacking.extend(before),
            Ok(_) => {}
        }
    }

    /// Build one block. serial gives a number that the session has never used in a file name.
    /// On a failure all files of the job are gone, but for those in retry: something still held them.
    pub fn build(
        &mut self,
        block: &Block,
        control: &Control<'_>,
        serial: &mut dyn FnMut() -> io::Result<u64>,
        retry: &mut Vec<PathBuf>,
    ) -> Result<Built, Fault> {
        let ((lat, lon), (x, y)) = (block.place, block.center);
        let own = ([lat, lon, x, y].map(f64::to_bits), block.size);
        let held = {
            let lacking = self
                .shared
                .lacking
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let mut held = lacking.iter().filter(|lack| lack.block == own);
            held.find(|lack| Instant::now() < lack.until)
                .map(|lack| lack.fault.clone())
        };
        if let Some(fault) = held {
            return Err(fault);
        }
        let result = self.build_now(block, control, serial, retry);
        self.lacks(own, &result);
        result
    }

    fn build_now(
        &mut self,
        block: &Block,
        control: &Control<'_>,
        serial: &mut dyn FnMut() -> io::Result<u64>,
        retry: &mut Vec<PathBuf>,
    ) -> Result<Built, Fault> {
        let shared = self.shared.clone();
        let mut running = shared.left.enter(block.anchor);
        let what = format!("block of anchor {} at {:?}", block.anchor, block.center);
        self.twice(&what, control, |owner| {
            let failed = |e: io::Error| Fault::new(Kind::Failed, format!("file names: {e}"));
            let dir = &shared.settings.options.out_dir;
            let names = build::Names::new(block, dir, serial().map_err(failed)?);
            for path in &names.paths {
                if path.try_exists().map_err(failed)? {
                    return Err(failed(io::ErrorKind::AlreadyExists.into()));
                }
            }
            let result = owner
                .ask("build", &names.args(block), &mut running, control)
                .and_then(|ok| {
                    let ok = ok.as_object().expect("checked in reply");
                    for name in ok.keys().filter(|n| !build::KNOWN.contains(&n.as_str())) {
                        if owner.unknown.len() < 100 && owner.unknown.insert(name.clone()) {
                            say(&format!(
                                "a block's record has an unknown field, {name:.80}"
                            ));
                        }
                    }
                    names.check(block, ok)
                })
                // Too late: nobody waits for this block any more.
                .and_then(|built| {
                    if control.over() {
                        Err(Fault::cancelled())
                    } else {
                        Ok(built)
                    }
                });
            if result.as_ref().is_ok_and(|built| !built.complete) {
                say(&format!("{what}: map data or land cover was missing"));
            }
            if result.is_err() {
                retry.extend(names.paths.into_iter().filter(|path| {
                    fs::remove_file(path).is_err_and(|e| e.kind() != io::ErrorKind::NotFound)
                }));
            }
            result
        })
    }
}

impl Drop for Owner {
    fn drop(&mut self) {
        self.leave("the session ends");
    }
}

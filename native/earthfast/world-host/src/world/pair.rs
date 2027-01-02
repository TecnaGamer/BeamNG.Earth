//! One block from two sources: the finished one of the worker, and a raw one
//! that is built here and ready sooner. Whichever comes first answers the game.
//! If that was the raw one, the finished one replaces it (terrain_refresh).
//! All of this runs on the host's thread. The jobs only carry their pair along.
use super::prepare::{number, Plan};
use serde_json::Value;
use std::{
    sync::{Arc, Mutex, MutexGuard, PoisonError},
    time::{Duration, Instant},
};

/// The raw ground is rougher than the Python server's provisional block, and
/// the car can fall at the swap. So a first block, too, gives the finished one
/// time. After 2.5 seconds the raw one came first in two of three runs at a
/// place in the cache, where a finished one takes only little longer.
const WAIT_FIRST: Duration = Duration::from_secs(5);
/// The Python server's PROVISIONAL_FOLLOW_S.
const WAIT_NEXT: Duration = Duration::from_millis(2500);

/// What a block is for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Purpose {
    /// The first place or a jump. The reply calls a raw block provisional.
    First,
    /// A rebase or the way back to the car. The car drives on this ground.
    Return,
    /// The next block while driving.
    Next,
}

impl Purpose {
    /// Of the block of a prepare_anchor.
    pub fn of(plan: &Plan) -> Self {
        match plan.teleport && !plan.carback {
            true => Self::First,
            false => Self::Return,
        }
    }
}

/// When the raw job of a block starts, if its request is still open.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Begin {
    After(Duration),
    /// Once the finished block has failed. That also ends the wait of the others.
    Failure,
}

/// The settings of the Python server for its provisional blocks.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Rules {
    on: bool,
    next: Option<Duration>,
}

impl Rules {
    /// `provisional` and `follow` are the values of BNGE_PROVISIONAL and
    /// BNGE_PROVISIONAL_FOLLOW_S. None: the latter is not a number, which
    /// ends the start of the Python server, too.
    pub fn new(grading: bool, provisional: Option<&str>, follow: Option<&str>) -> Option<Self> {
        let next = match follow {
            Some(text) => {
                let wait = number(&Value::from(text))?;
                // Without a wait: never. So is one that no session can last.
                (wait > 0.)
                    .then(|| Duration::try_from_secs_f64(wait).ok())
                    .flatten()
            }
            None => Some(WAIT_NEXT),
        };
        let on = grading && provisional != Some("0");
        Some(Self { on, next })
    }

    fn begin(self, purpose: Purpose) -> Option<Begin> {
        match purpose {
            _ if !self.on => None,
            Purpose::First => Some(Begin::After(WAIT_FIRST)),
            Purpose::Return => Some(Begin::Failure),
            Purpose::Next => self.next.map(Begin::After),
        }
    }

    /// Does such a block get a raw job? If not, the worker needs room for it.
    pub fn doubles(self, purpose: Purpose) -> bool {
        self.begin(purpose).is_some()
    }

    /// For a block that was asked for just now.
    pub fn pair(self, purpose: Purpose, asked: Instant) -> Pair {
        let begin = self.begin(purpose);
        Pair::with(State::new(begin.is_some(), true), begin.map(|b| (b, asked)))
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    Raw,
    Finished,
}

/// What the host does with the result of a job.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Step {
    /// End the request with it: the block, or the error if it failed. If nobody
    /// wants the block any more, only give the reservation back.
    Answer,
    /// Send it in place of the raw block that the game has.
    Refresh,
    /// Nobody needs it, and its request is over. Remove its files.
    Drop,
    /// It cannot answer, but the other job still can. Remove its files, and
    /// leave the request and its reservation open.
    Wait,
}

/// Whether to submit a raw job that has not started.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Start {
    Now,
    Later,
    /// The request has its answer. Cancel the job and hand in its completion.
    No,
}

/// How a request ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum End {
    Raw,
    Finished,
    /// With an error, or without any message.
    Nothing,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct State {
    end: Option<End>,
    /// The jobs whose results have not come. One that waits for its start counts.
    raw: bool,
    finished: bool,
}

impl State {
    fn new(raw: bool, finished: bool) -> Self {
        Self {
            end: None,
            raw,
            finished,
        }
    }

    /// The whole rule. It changes nothing, so the host can ask again if the
    /// connection is blocked.
    fn step(self, source: Source, built: bool, wanted: bool) -> Step {
        let usable = built && wanted;
        let other = match source {
            Source::Raw => self.finished,
            Source::Finished => self.raw,
        };
        match self.end {
            None if usable || !other => Step::Answer,
            None => Step::Wait,
            // (the raw job has handed in its result, so this is the finished one)
            Some(End::Raw) if usable => Step::Refresh,
            Some(_) => Step::Drop,
        }
    }

    fn after(mut self, source: Source, step: Step, sent: bool) -> Self {
        let end = match source {
            Source::Raw => {
                self.raw = false;
                End::Raw
            }
            Source::Finished => {
                self.finished = false;
                End::Finished
            }
        };
        if step == Step::Answer {
            self.end = Some(if sent { end } else { End::Nothing });
        }
        self
    }

    fn start(self, begin: Begin, waited: Duration) -> Start {
        match begin {
            _ if self.end.is_some() => Start::No,
            _ if !self.finished => Start::Now,
            Begin::After(wait) if waited >= wait => Start::Now,
            _ => Start::Later,
        }
    }
}

/// Shared by the jobs of one block. Each hands in exactly one result, also if it
/// is cancelled before it starts.
#[derive(Clone, Debug)]
pub struct Pair {
    state: Arc<Mutex<State>>,
    begin: Option<(Begin, Instant)>,
}

impl Pair {
    /// A block with one source, as in a server without the worker.
    pub fn only(source: Source) -> Self {
        let raw = source == Source::Raw;
        Self::with(State::new(raw, !raw), None)
    }

    fn with(state: State, begin: Option<(Begin, Instant)>) -> Self {
        Self {
            state: Arc::new(Mutex::new(state)),
            begin,
        }
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Does the block have a raw job beside the finished one?
    pub fn doubled(&self) -> bool {
        self.begin.is_some()
    }

    /// Ask again and again until it is not `Later`. Before the submission, not
    /// after it: the raw builder may have no room when the time comes.
    pub fn start(&self, now: Instant) -> Start {
        match self.begin {
            Some((begin, asked)) => self
                .state()
                .start(begin, now.saturating_duration_since(asked)),
            None => Start::No,
        }
    }

    /// The game has the raw block and waits for no answer. A finished one is
    /// then wanted while the frame is active or pinned. Before, as today: while
    /// the request is the latest, or the frame of a next block active.
    pub fn answered(&self) -> bool {
        self.state().end == Some(End::Raw)
    }

    /// The request has its answer, so a raw job that still runs is for nobody.
    pub fn over(&self) -> bool {
        self.state().end.is_some()
    }

    /// The game drives on the raw block and the finished one is still due.
    pub fn refining(&self) -> bool {
        self.answered() && self.state().finished
    }

    /// `built`: the job has a block. `wanted`: somebody can still get it.
    pub fn step(&self, source: Source, built: bool, wanted: bool) -> Step {
        self.state().step(source, built, wanted)
    }

    /// Call once for each result, after its step. `sent`: the block went out.
    pub fn done(&self, source: Source, step: Step, sent: bool) {
        let mut state = self.state();
        *state = state.after(source, step, sent);
    }
}

/// The finished blocks of one player on their way to the worker. It builds them
/// in the order of the requests, and the last one is the ground under the car.
/// So it gets one at a time, and of those that wait only one stays: the newest,
/// but not one of an older frame. Only for blocks with a raw job: for the others
/// nothing else answers the request.
#[derive(Debug)]
pub struct Line<J> {
    /// Both with the anchor of their frame.
    building: Option<(u64, Pair)>,
    next: Option<(u64, Pair, J)>,
}

impl<J> Default for Line<J> {
    fn default() -> Self {
        Self {
            building: None,
            next: None,
        }
    }
}

impl<J> Line<J> {
    /// Cancel the job that this returns. Its raw block answers. While a new
    /// anchor is prepared, the car drives on and asks for blocks of its old one.
    /// Then that is the job, because the new place would stay raw without its own.
    #[must_use = "cancel this job and hand in its completion"]
    pub fn add(&mut self, anchor: u64, pair: Pair, job: J) -> Option<J> {
        if self.next.as_ref().is_some_and(|(id, ..)| *id > anchor) {
            return Some(job);
        }
        let old = self.next.replace((anchor, pair, job))?;
        Some(old.2)
    }

    /// The job to submit now. `room`: the worker has a credit for this player.
    /// That of a newer anchor need not wait here for a block of the old frame:
    /// the worker must know of it, to end a job that hangs.
    #[must_use = "submit this job"]
    pub fn take(&mut self, room: bool) -> Option<J> {
        let anchor = self.next.as_ref()?.0;
        let before = self.building.as_ref();
        let busy = before.is_some_and(|(id, pair)| *id >= anchor && pair.state().finished);
        if busy || !room {
            return None;
        }
        let (_, pair, job) = self.next.take()?;
        self.building = Some((anchor, pair));
        Some(job)
    }

    /// Another place is prepared, but the player still drives here. This gives
    /// back only a job that is `old`: the block of an anchor nobody waits for.
    #[must_use = "cancel this job and hand in its completion"]
    pub fn supersede(&mut self, old: impl FnOnce(&J) -> bool) -> Option<J> {
        let next = self.next.take_if(|(.., job)| old(job))?;
        Some(next.2)
    }

    pub fn is_waiting(&self) -> bool {
        self.next.is_some()
    }

    /// The player is somewhere else. Cancel the returned job and those of the
    /// worker. A new one need not wait until the worker has given those up.
    #[must_use = "cancel this job and hand in its completion"]
    pub fn clear(&mut self) -> Option<J> {
        std::mem::take(self).next.map(|(.., job)| job)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::world::prepare;
    use earth_world::geodesy::Frame;
    use serde_json::json;
    use Source::{Finished, Raw};

    const MS: Duration = Duration::from_millis(1);

    fn rules() -> Rules {
        Rules::new(true, None, None).unwrap()
    }

    /// The step of a result, which then counts as done and, if it can, as sent.
    fn result(pair: &Pair, source: Source, built: bool) -> Step {
        let step = pair.step(source, built, true);
        pair.done(source, step, built);
        step
    }

    #[test]
    fn the_first_block_answers_and_only_a_finished_one_replaces_it() {
        for purpose in [Purpose::First, Purpose::Next] {
            let pair = rules().pair(purpose, Instant::now());
            assert!(!pair.answered() && !pair.refining());
            assert!(!pair.over());
            assert_eq!(result(&pair, Raw, true), Step::Answer);
            assert!(pair.answered() && pair.refining() && pair.over());
            assert_eq!(result(&pair, Finished, true), Step::Refresh);
            assert!(pair.answered() && !pair.refining());

            let pair = rules().pair(purpose, Instant::now());
            assert_eq!(result(&pair, Finished, true), Step::Answer);
            assert!(!pair.answered() && !pair.refining() && pair.over());
            assert_eq!(result(&pair, Raw, true), Step::Drop);
        }
    }

    #[test]
    fn a_failure_waits_for_the_other_job_and_two_are_an_error() {
        for (one, other) in [(Raw, Finished), (Finished, Raw)] {
            for built in [true, false] {
                let pair = rules().pair(Purpose::Next, Instant::now());
                assert_eq!(result(&pair, one, false), Step::Wait);
                assert!(!pair.over());
                assert_eq!(result(&pair, other, built), Step::Answer);
                assert!(!pair.refining() && pair.over());
            }
        }
        // The raw block stays if the finished one fails after it.
        let pair = rules().pair(Purpose::Next, Instant::now());
        assert_eq!(result(&pair, Raw, true), Step::Answer);
        assert_eq!(result(&pair, Finished, false), Step::Drop);
        assert!(!pair.refining());
    }

    #[test]
    fn one_source_always_ends_the_request() {
        let off = Rules::new(true, Some("0"), None).unwrap();
        for (pair, source) in [
            (Pair::only(Raw), Raw),
            (Pair::only(Finished), Finished),
            (off.pair(Purpose::First, Instant::now()), Finished),
        ] {
            assert!(!pair.doubled());
            assert_eq!(pair.start(Instant::now()), Start::No);
            for (built, wanted) in [(true, true), (true, false), (false, true), (false, false)] {
                assert_eq!(pair.step(source, built, wanted), Step::Answer);
            }
        }
    }

    #[test]
    fn a_block_that_nobody_wants_keeps_the_reservation_for_the_other_job() {
        let pair = rules().pair(Purpose::First, Instant::now());
        let step = pair.step(Raw, true, false);
        assert_eq!(step, Step::Wait);
        // Asked again, as on a blocked connection, it says the same.
        assert_eq!(pair.step(Raw, true, false), step);
        pair.done(Raw, step, false);
        assert_eq!(pair.step(Finished, true, false), Step::Answer);

        // The player left between the two blocks, or the answer did not go out.
        let pair = rules().pair(Purpose::First, Instant::now());
        assert_eq!(result(&pair, Raw, true), Step::Answer);
        assert_eq!(pair.step(Finished, true, false), Step::Drop);
        let pair = rules().pair(Purpose::First, Instant::now());
        pair.done(Raw, Step::Answer, false);
        assert_eq!(pair.step(Finished, true, true), Step::Drop);
    }

    #[test]
    fn the_raw_job_starts_at_its_time_or_when_the_finished_one_failed() {
        let asked = Instant::now();
        let custom = Rules::new(true, Some("1"), Some("0.75")).unwrap();
        for (rules, purpose, wait) in [
            (rules(), Purpose::First, 5000 * MS),
            (rules(), Purpose::Next, 2500 * MS),
            (custom, Purpose::First, 5000 * MS),
            (custom, Purpose::Next, 750 * MS),
        ] {
            let pair = rules.pair(purpose, asked);
            assert!(pair.doubled());
            assert_eq!(pair.start(asked), Start::Later);
            let early = asked + wait - Duration::from_nanos(1);
            assert_eq!(pair.start(early), Start::Later);
            assert_eq!(pair.start(asked + wait), Start::Now);
            assert_eq!(result(&pair, Finished, false), Step::Wait);
            assert_eq!(pair.start(asked), Start::Now, "nothing else to wait for");
            // If the finished one comes first, the raw one never starts.
            let pair = rules.pair(purpose, asked);
            assert_eq!(result(&pair, Finished, true), Step::Answer);
            assert_eq!(pair.start(asked + wait), Start::No);
        }
        let pair = rules().pair(Purpose::Return, asked);
        assert_eq!(pair.start(asked + 100_000 * MS), Start::Later);
        assert_eq!(result(&pair, Finished, false), Step::Wait);
        assert_eq!(pair.start(asked), Start::Now);
    }

    #[test]
    fn the_settings_mean_what_they_mean_in_the_python_server() {
        let next = |text| Rules::new(true, None, Some(text)).map(|r| r.begin(Purpose::Next));
        for (text, wait) in [("2.5", 2500), (" 1e1 ", 10_000), ("0.001", 1)] {
            assert_eq!(next(text), Some(Some(Begin::After(wait * MS))), "{text}");
        }
        for never in ["0", "-1", "nan", "inf", "1e300"] {
            assert_eq!(next(never), Some(None), "{never}");
            // The wait of a first block is not a setting.
            let rules = Rules::new(true, None, Some(never)).unwrap();
            assert_eq!(rules.begin(Purpose::First), Some(Begin::After(WAIT_FIRST)));
            assert_eq!(rules.begin(Purpose::Return), Some(Begin::Failure));
        }
        assert_eq!([next(""), next("2,5"), next("off")], [None; 3]);
        for off in [
            Rules::new(true, Some("0"), None),
            Rules::new(false, None, Some("1")),
        ] {
            for purpose in [Purpose::First, Purpose::Return, Purpose::Next] {
                assert!(rules().doubles(purpose) && !off.unwrap().doubles(purpose));
            }
        }
        // Everything but "0" leaves them on.
        assert_eq!(Rules::new(true, Some(""), None), Some(rules()));
    }

    #[test]
    fn the_purpose_agrees_with_the_word_provisional_in_the_reply() {
        let frame = Frame::new(46.5, 8., 0.);
        let at = |purpose, lat, old| {
            let msg = json!({"purpose":purpose,"lat":lat,"lon":8.});
            let plan = prepare::parse(msg.as_object().unwrap(), 256., old).unwrap();
            Purpose::of(&plan)
        };
        let car = Some((&frame, (0., 0.)));
        for (purpose, lat, old, expected) in [
            ("", 46.5, None, Purpose::First),
            ("teleport", 46.5, car, Purpose::First),
            ("rebase", 46.5, car, Purpose::Return),
            ("resync", 46.5, car, Purpose::Return),
            ("carback", 46.5, car, Purpose::Return),
            ("rebase", 47.5, car, Purpose::First),
            ("carback", 47.5, car, Purpose::Return),
        ] {
            assert_eq!(at(purpose, lat, old), expected, "{purpose} {lat}");
        }
    }

    /// A host with one request, the jobs of its block and the game. It does what
    /// `Step` and `Start` say, and nothing else.
    #[derive(Clone)]
    struct Sim {
        state: State,
        begin: Option<Begin>,
        waited: Duration,
        /// None: it has not started, or has handed in its result.
        raw: Option<()>,
        /// The connection is there and wants the block.
        wanted: bool,
        gone: bool,
        /// The transport takes no message any more, but nobody knows yet.
        broken: bool,
        failed: Vec<Source>,
        built: usize,
        dropped: usize,
        sent: Vec<Result<Source, ()>>,
        ends: usize,
        log: Vec<&'static str>,
    }

    impl Sim {
        fn new(begin: Option<Begin>) -> Self {
            Self {
                state: State::new(begin.is_some(), true),
                begin,
                waited: Duration::ZERO,
                raw: None,
                wanted: true,
                gone: false,
                broken: false,
                failed: vec![],
                built: 0,
                dropped: 0,
                sent: vec![],
                ends: 0,
                log: vec![],
            }
        }

        fn take(&mut self, source: Source, built: bool) {
            let step = self.state.step(source, built, self.wanted);
            let mut sent = false;
            if !built {
                self.failed.push(source);
            }
            let send = self.wanted && matches!(step, Step::Answer | Step::Refresh);
            if send && self.broken {
                self.wanted = false;
            } else if send {
                sent = built;
                self.sent.push(built.then_some(source).ok_or(()));
            }
            self.built += usize::from(built);
            self.dropped += usize::from(built && !sent);
            self.ends += usize::from(step == Step::Answer);
            if step == Step::Refresh {
                assert_eq!((source, self.sent.first()), (Finished, Some(&Ok(Raw))));
            }
            self.state = self.state.after(source, step, sent);
        }

        /// What the host does on each turn of its loop with a raw job that waits.
        fn turn(&mut self) {
            let Some(begin) = self.begin else { return };
            let start = match self.gone {
                true => Start::No,
                false => self.state.start(begin, self.waited),
            };
            match start {
                Start::Later => return,
                Start::Now => {
                    let due = matches!(begin, Begin::After(wait) if self.waited >= wait);
                    assert!(due || self.failed.contains(&Finished), "{:?}", self.log);
                    self.raw = Some(());
                }
                Start::No => self.take(Raw, false),
            }
            self.begin = None;
        }

        /// Everything that can happen now, each with the world after it.
        fn next(&self) -> Vec<Self> {
            let mut all = vec![];
            let mut add = |name, change: &dyn Fn(&mut Self)| {
                let mut sim = self.clone();
                sim.log.push(name);
                change(&mut sim);
                sim.turn();
                all.push(sim);
            };
            if self.state.finished {
                add("finished", &|s| s.take(Finished, true));
                add("finished fails", &|s| s.take(Finished, false));
            }
            if self.raw.is_some() {
                for (name, built) in [("raw", true), ("raw fails", false)] {
                    add(name, &|s| {
                        s.raw = None;
                        s.take(Raw, built);
                    });
                }
            }
            if matches!(self.begin, Some(Begin::After(wait)) if self.waited < wait) {
                add("time", &|s| s.waited = WAIT_FIRST);
            }
            if !self.gone && !all.is_empty() {
                let mut add = |name, change: &dyn Fn(&mut Self)| {
                    let mut sim = self.clone();
                    sim.log.push(name);
                    change(&mut sim);
                    sim.turn();
                    all.push(sim);
                };
                add("leaves", &|s| (s.wanted, s.gone) = (false, true));
                if !self.broken {
                    add("breaks", &|s| s.broken = true);
                }
            }
            all
        }

        fn check(&self) {
            let log = &self.log;
            assert!(!self.state.raw && !self.state.finished && self.begin.is_none());
            assert_eq!(self.ends, 1, "one end of the reservation: {log:?}");
            assert_eq!(
                self.built,
                self.dropped + self.sent.iter().flatten().count()
            );
            assert!(self.sent.len() <= 2, "{log:?}");
            if self.sent.len() == 2 {
                assert_eq!(self.sent, [Ok(Raw), Ok(Finished)], "{log:?}");
            }
            if !self.gone && !self.broken {
                assert!(!self.sent.is_empty(), "no answer: {log:?}");
                let both = self.failed.contains(&Finished) && self.built == 0;
                assert_eq!(self.sent[0].is_err(), both, "{log:?}");
                if !self.failed.contains(&Finished) {
                    assert_eq!(self.sent.last(), Some(&Ok(Finished)), "{log:?}");
                }
            }
        }
    }

    #[test]
    fn every_order_of_the_events_gives_one_answer_and_at_most_one_refresh() {
        for (begin, some, most) in [
            (Some(Begin::After(WAIT_FIRST)), 100, 2),
            (Some(Begin::Failure), 10, 1),
            (None, 5, 1),
        ] {
            let (mut open, mut orders, mut messages) = (vec![Sim::new(begin)], 0, 0);
            while let Some(sim) = open.pop() {
                let next = sim.next();
                if next.is_empty() {
                    sim.check();
                    orders += 1;
                    messages = messages.max(sim.sent.len());
                }
                open.extend(next);
            }
            assert!(orders > some, "{begin:?}: {orders}");
            assert_eq!(messages, most, "{begin:?}");
        }
    }

    #[test]
    fn a_busy_worker_gets_only_the_newest_block() {
        let pair = || rules().pair(Purpose::Next, Instant::now());
        let blocks: Vec<_> = (0..5).map(|_| pair()).collect();
        let mut line = Line::default();
        assert_eq!(line.take(true), None::<usize>);
        assert_eq!(line.add(1, blocks[0].clone(), 0), None);
        assert_eq!(line.take(false), None, "no credit");
        assert_eq!(line.take(true), Some(0));
        // The worker stands still, and the player drives on.
        for (i, block) in blocks.iter().enumerate().skip(1) {
            assert_eq!(line.add(1, block.clone(), i), (i > 1).then(|| i - 1));
            assert_eq!(line.take(true), None);
            if i > 1 {
                // The one that was given up has its raw block as the answer.
                assert_eq!(result(&blocks[i - 1], Finished, false), Step::Wait);
                assert_eq!(blocks[i - 1].start(Instant::now()), Start::Now);
                assert_eq!(result(&blocks[i - 1], Raw, true), Step::Answer);
            }
        }
        assert_eq!(result(&blocks[0], Raw, true), Step::Answer);
        assert_eq!(
            line.take(true),
            None,
            "a raw block does not free the worker"
        );
        assert_eq!(result(&blocks[0], Finished, true), Step::Refresh);
        assert_eq!(line.take(true), Some(4));
        assert_eq!(line.take(true), None);
    }

    #[test]
    fn a_player_elsewhere_does_not_wait_for_the_old_blocks() {
        let pair = |purpose| rules().pair(purpose, Instant::now());
        let mut line = Line::default();
        assert_eq!(line.add(1, pair(Purpose::Next), 1), None);
        assert_eq!(line.take(true), Some(1));
        assert_eq!(line.add(1, pair(Purpose::Next), 2), None);
        assert_eq!(line.clear(), Some(2));
        assert_eq!(line.clear(), None);
        assert_eq!(line.add(2, pair(Purpose::First), 3), None);
        assert_eq!(line.take(true), Some(3), "the worker still ends the first");
    }

    #[test]
    fn a_block_of_the_old_frame_does_not_take_the_place_of_the_new_anchors() {
        let pair = |purpose| rules().pair(purpose, Instant::now());
        for purpose in [Purpose::First, Purpose::Return] {
            // The worker has no credit, so the block of the new anchor waits.
            let (mut line, new) = (Line::default(), pair(purpose));
            assert_eq!(line.add(2, new.clone(), "new"), None);
            assert_eq!(line.take(false), None);
            let next = pair(Purpose::Next);
            assert_eq!(line.add(1, next.clone(), "old frame"), Some("old frame"));
            assert_eq!(result(&next, Finished, false), Step::Wait);
            assert_eq!(next.start(Instant::now()), Start::Now);
            assert_eq!(new.start(Instant::now()), Start::Later);
            assert_eq!(line.take(true), Some("new"));
            // Behind it, there is room for both frames, and the newer one wins.
            assert_eq!(line.add(1, pair(Purpose::Next), "old frame"), None);
            let old = line.add(2, pair(Purpose::Next), "new frame");
            assert_eq!(old, Some("old frame"));
        }
    }

    #[test]
    fn the_block_of_a_new_anchor_does_not_wait_for_one_of_the_old_frame() {
        let pair = |purpose| rules().pair(purpose, Instant::now());
        let mut line = Line::default();
        assert_eq!(line.add(1, pair(Purpose::Next), "driving"), None);
        assert_eq!(line.take(true), Some("driving"));
        assert_eq!(line.add(2, pair(Purpose::Return), "rebase"), None);
        assert_eq!(line.take(false), None);
        assert_eq!(line.take(true), Some("rebase"));
        // The car still drives on in the old frame.
        assert_eq!(line.add(1, pair(Purpose::Next), "behind"), None);
        assert_eq!(line.take(true), None);
        assert!(line.is_waiting());
        // A map view ends the preparation that waits, but no block of the drive.
        assert_eq!(line.supersede(|job| *job == "rebase"), None);
        assert_eq!(line.supersede(|job| *job == "behind"), Some("behind"));
        assert!(!line.is_waiting());
    }
}

//! The cells for the Python worker's jobs, those of the second archives, the
//! ground cover and the road tags. A question stays open while the host may come back. Without a
//! cell the job is given up: a block without it would lack its roads and never
//! be built again.
use super::{
    fetch::{Cells, State, Ticket},
    index::{TAGS_ZOOM, ZOOM},
};
use crate::jobs::{Key, Order, Reply, Supply};
use serde_json::Value;
use std::{
    io::{stderr, Write},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::{Duration, Instant},
};

/// How long a question waits for the next one of its cells.
#[derive(Clone, Copy)]
pub struct Patience {
    pub first: Duration,
    /// When the question before it has waited in vain. Enough for one more try.
    pub then: Duration,
    /// Between two looks whether the cells may be asked for again (fetch::HOLD).
    pub pause: Duration,
}

impl Default for Patience {
    fn default() -> Self {
        Self {
            first: Duration::from_secs(60),
            then: Duration::from_secs(15),
            pause: Duration::from_secs(1),
        }
    }
}

/// One archive, as the worker names it.
struct Archive {
    name: &'static str,
    cells: Cells,
    /// Its host did not answer the last question that has ended.
    away: Arc<AtomicBool>,
}

/// The build's cells.
const CELLS: &str = "cells";
/// The ground cover. A block has the zoom 16, the number of its file and its own.
const COVER: &str = "worldcover";
/// The road tags.
const TAGS: &str = "osmtags";

impl Archive {
    /// The cells of a key. The second archives are asked for whole squares, as
    /// the Python server does (bnwt.BLOCK_ZOOM). None: not one of this archive.
    fn cells(&self, &(z, x, y): &Key) -> Option<Vec<(u16, u16)>> {
        let on_map = |v: u32| u16::try_from(v).ok();
        let one = (on_map(x)?, on_map(y)?);
        match (self.name, z) {
            (COVER, 16) | (CELLS, ZOOM) | (TAGS, TAGS_ZOOM) => Some(vec![one]),
            (COVER | CELLS | TAGS, _) => None,
            (_, SQUARE..=ZOOM) => {
                let side = 1 << (ZOOM - z);
                let from = one.0.checked_mul(side)?..;
                let down = one.1.checked_mul(side)?;
                let row = |x| (0..side).map(move |dy| (x, down + dy));
                Some(from.take(side.into()).flat_map(row).collect())
            }
            _ => None,
        }
    }
}

/// The largest square of the second archives in one key.
const SQUARE: u8 = 12;

/// The downloads of a session, for its worker and ahead of it.
pub struct ForJobs {
    archives: Vec<Archive>,
    /// The build that the worker has to read.
    build: String,
    patience: Patience,
    /// Of the tile host, which has all archives but the ground cover.
    away: Arc<AtomicBool>,
    refused: AtomicBool,
    /// The build of the road tags, if they are brought.
    tags: Option<String>,
    no_tags: AtomicBool,
    /// The log has said so.
    pub(super) tags_said: AtomicBool,
}

impl ForJobs {
    pub fn new(cells: Cells, build: String, patience: Patience) -> Self {
        let away = Arc::<AtomicBool>::default();
        let cells = Archive {
            name: CELLS,
            cells,
            away: away.clone(),
        };
        Self {
            archives: vec![cells],
            build,
            patience,
            away,
            refused: AtomicBool::new(false),
            tags: None,
            no_tags: AtomicBool::new(false),
            tags_said: AtomicBool::new(false),
        }
    }

    /// And the second archives by their names.
    pub fn and_second(mut self, archives: Vec<(&'static str, Cells)>) -> Self {
        let own = archives.into_iter().map(|(name, cells)| Archive {
            name,
            cells,
            away: self.away.clone(),
        });
        self.archives.extend(own);
        self
    }

    /// And the ground cover.
    pub fn and_cover(mut self, cells: Cells) -> Self {
        self.archives.push(Archive {
            name: COVER,
            cells,
            away: Arc::default(),
        });
        self
    }

    /// And the road tags of `build`, from the tile host.
    pub fn and_tags(mut self, build: String, cells: Cells) -> Self {
        self.tags = Some(build);
        self.archives.push(Archive {
            name: TAGS,
            cells,
            away: self.away.clone(),
        });
        self
    }

    /// The worker does not take this build: nothing is needed ahead of it.
    pub fn refused(&self) -> bool {
        self.refused.load(Ordering::Relaxed)
    }

    /// The same of the road tags.
    pub fn no_tags(&self) -> bool {
        self.no_tags.load(Ordering::Relaxed)
    }
}

impl Supply for ForJobs {
    fn order(&self, archive: &str, keys: &[Key]) -> Box<dyn Order> {
        let found = self.archives.iter().find(|a| a.name == archive);
        let wanted = found.and_then(|a| {
            let cells: Option<Vec<_>> = keys.iter().map(|key| a.cells(key)).collect();
            let mut cells = cells?.concat();
            // A square may go over the edge of what an archive says anything about.
            if ![CELLS, COVER, TAGS].contains(&a.name) {
                cells.retain(|&cell| a.cells.covers(cell));
            }
            Some((a, cells))
        });
        let Some((archive, cells)) = wanted else {
            return Box::new(Unknown);
        };
        let away = archive.away.load(Ordering::Relaxed);
        let patience = if away {
            self.patience.then
        } else {
            self.patience.first
        };
        Box::new(Wanted {
            ticket: archive.cells.ask(&cells),
            source: archive.cells.clone(),
            cells,
            pause: self.patience.pause,
            next: None,
            patience,
            end: Instant::now() + patience,
            left: None,
            came: false,
            cause: None,
            away: archive.away.clone(),
        })
    }

    fn hello(&self, cells: &Value) {
        let taken = cells["build"].as_str() == Some(&self.build);
        if self.refused.swap(!taken, Ordering::Relaxed) || taken {
            return;
        }
        let why = match cells["refused"].as_str() {
            Some(why) => why.to_owned(),
            None => format!("it says {cells}"),
        };
        // Not eprintln: it panics when the log cannot be written.
        let build = &self.build;
        let _ = writeln!(
            stderr(),
            "earthd: map cells: the worker does not take build {build}, blocks have what is on disk: {why}"
        );
    }

    fn tags(&self, build: &Value) {
        let Some(own) = &self.tags else {
            return;
        };
        let taken = build.as_str() == Some(own);
        self.no_tags.store(!taken, Ordering::Relaxed);
        // Without the cells it does not matter yet.
        if self.refused() || self.tags_said.swap(!taken, Ordering::Relaxed) || taken {
            return;
        }
        let _ = writeln!(
            stderr(),
            "earthd: map cells: the worker does not take the road tags of {own}, blocks have what is on disk: it says {build}"
        );
    }
}

/// No cells: an error of this program.
struct Unknown;
impl Order for Unknown {
    fn state(&mut self) -> Reply {
        Reply::Failed("the map cells asked for are none".into())
    }
}

struct Wanted {
    source: Cells,
    cells: Vec<(u16, u16)>,
    ticket: Ticket,
    pause: Duration,
    /// When to ask again.
    next: Option<Instant>,
    patience: Duration,
    end: Instant,
    /// Cells that had not come at the last look, and whether one has come since the first.
    left: Option<usize>,
    came: bool,
    /// Why the host has not brought them, if it has failed since then.
    cause: Option<String>,
    away: Arc<AtomicBool>,
}

impl Order for Wanted {
    fn state(&mut self) -> Reply {
        let now = Instant::now();
        if let Some(next) = self.next {
            if now < next {
                return Reply::Waiting;
            }
            self.ticket = self.source.ask(&self.cells);
            self.next = None;
        }
        let state = self.ticket.state();
        let left = self.ticket.left();
        if self.left.is_some_and(|before| left < before) {
            (self.came, self.end, self.cause) = (true, now + self.patience, None);
        }
        self.left = Some(left);
        let (cause, away) = match state {
            State::Waiting if now < self.end => return Reply::Waiting,
            State::Waiting => {
                let slow = || "the download takes too long".into();
                (self.cause.take().unwrap_or_else(slow), !self.came)
            }
            State::Ready => {
                self.away.store(false, Ordering::Relaxed);
                return Reply::Ready;
            }
            State::Failed {
                cause,
                lasting: false,
            } if now < self.end => {
                self.cause = Some(cause);
                self.next = Some(now + self.pause);
                return Reply::Waiting;
            }
            State::Failed { cause, lasting } => (cause, !lasting),
        };
        self.away.store(away, Ordering::Relaxed);
        // The player reads this.
        Reply::Failed(format!(
            "The map data of this place cannot be downloaded: {cause}"
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        cells::fetch::tests::{cell, Change, Set},
        elevation::fetch::Lost,
    };
    use serde_json::json;
    use std::thread;

    const SOON: Duration = Duration::from_millis(5);
    const BUILD: &str = "201352aeb0de6437";
    const AWAY: Change = |_, _, _| Err(Lost::Io("timed out".into()));
    const HERE: Change = |_, _, part| Ok(part);

    fn supply(set: &Set, first: u64) -> ForJobs {
        let patience = Patience {
            first: Duration::from_millis(first),
            then: Duration::from_millis(1),
            pause: SOON,
        };
        ForJobs::new(set.cells.clone(), BUILD.into(), patience)
    }

    fn ask(supply: &ForJobs, cells: &[u32]) -> Box<dyn Order> {
        let key = |&n: &u32| (ZOOM, cell(n).0.into(), cell(n).1.into());
        let keys: Vec<_> = cells.iter().map(key).collect();
        supply.order("cells", &keys)
    }

    fn end(mut order: Box<dyn Order>) -> Reply {
        let begin = Instant::now();
        loop {
            match order.state() {
                Reply::Waiting => assert!(begin.elapsed() < Duration::from_secs(20)),
                reply => return reply,
            }
            thread::sleep(SOON);
        }
    }

    fn failed(why: &str) -> Reply {
        let text = "The map data of this place cannot be downloaded: ";
        Reply::Failed(format!("{text}{why}"))
    }

    #[test]
    fn a_question_waits_for_a_host_that_comes_back() {
        let set = Set::new("back");
        set.change(AWAY);
        let supply = supply(&set, 20_000);
        let mut order = ask(&supply, &[0, 1]);
        while set.asked().is_empty() {
            assert_eq!(order.state(), Reply::Waiting);
            thread::sleep(SOON);
        }
        // The failure is known, and the host left alone for a while.
        thread::sleep(20 * SOON);
        assert_eq!(order.state(), Reply::Waiting);
        set.change(HERE);
        *set.clock.0.lock().unwrap() += 3600.;
        assert_eq!(end(order), Reply::Ready);
        assert_eq!(end(ask(&supply, &[0, 1])), Reply::Ready);
    }

    #[test]
    fn after_one_question_in_vain_the_next_one_ends_soon() {
        let set = Set::new("vain");
        set.change(AWAY);
        let supply = supply(&set, 500);
        let begin = Instant::now();
        assert_eq!(end(ask(&supply, &[0])), failed("timed out"));
        let first = begin.elapsed();
        assert!(first >= Duration::from_millis(500));
        assert!(supply.away.load(Ordering::Relaxed));
        assert_eq!(end(ask(&supply, &[1])), failed("timed out"));
        assert!(begin.elapsed() - first < Duration::from_millis(400));
        // A question that has got its cells ends that.
        set.change(HERE);
        *set.clock.0.lock().unwrap() += 3600.;
        while end(ask(&supply, &[0])) != Reply::Ready {}
        assert!(!supply.away.load(Ordering::Relaxed));
    }

    #[test]
    fn a_question_waits_as_long_as_its_cells_keep_coming() {
        let set = Set::new("slow");
        // (The second cell comes after the patience of the first moment, with 800 ms to spare for a slow machine.)
        let supply = supply(&set, 2_000);
        // The directories, so that each cell below is one request.
        assert_eq!(end(ask(&supply, &[0, 5])), Reply::Ready);
        set.change(|part, _, body| {
            let time = if part == "a" { 1_200 } else { 2_400 };
            thread::sleep(Duration::from_millis(time));
            Ok(body)
        });
        let order = ask(&supply, &[1, 7]);
        assert_eq!(end(order), Reply::Ready);
    }

    #[test]
    fn what_the_host_does_not_have_is_not_waited_for() {
        let set = Set::new("not-there");
        set.change(|_, _, mut part| {
            part.answer.status = 404;
            Ok(part)
        });
        let supply = supply(&set, 20_000);
        let begin = Instant::now();
        assert_eq!(end(ask(&supply, &[0])), failed("HTTP 404"));
        assert!(begin.elapsed() < Duration::from_secs(10));
        // The host has answered: the next question may wait again.
        assert!(!supply.away.load(Ordering::Relaxed));
    }

    #[test]
    fn only_cells_are_brought() {
        let set = Set::new("only");
        let supply = supply(&set, 20_000);
        for (archive, key) in [
            ("dem", (ZOOM, 8, 8)),
            ("cells", (13, 8, 8)),
            ("cells", (ZOOM, 1 << 16, 8)),
        ] {
            let got = supply.order(archive, &[key]).state();
            assert!(matches!(got, Reply::Failed(_)), "{archive} {key:?}");
        }
        assert!(set.asked().is_empty());
    }

    #[test]
    fn a_worker_that_does_not_take_the_build_is_known() {
        let set = Set::new("hello");
        let supply = supply(&set, 0);
        for (cells, refused) in [
            (json!({"build": BUILD}), false),
            (json!({"build": "0000000000000000"}), true),
            (json!({"build": BUILD}), false),
            (json!({"refused": "pipeline differ"}), true),
            (json!(null), true),
        ] {
            supply.hello(&cells);
            assert_eq!(supply.refused(), refused, "{cells}");
        }
    }
}

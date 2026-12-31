//! Files that a job asks for while it runs.
use super::*;
use earth_world_host::jobs::{Key, Order, Reply, Supply};
use std::sync::{atomic::AtomicBool, Mutex};

/// Says the same to every question, once it may. Counts the orders it still has.
struct Source {
    reply: Reply,
    after: Duration,
    asked: Mutex<Vec<(String, Vec<Key>)>>,
    open: Arc<AtomicU64>,
}

struct Files(Reply, Instant, Arc<AtomicU64>);

impl Order for Files {
    fn state(&mut self) -> Reply {
        if Instant::now() < self.1 {
            return Reply::Waiting;
        }
        self.0.clone()
    }
}

impl Drop for Files {
    fn drop(&mut self) {
        self.2.fetch_sub(1, Ordering::Relaxed);
    }
}

impl Supply for Source {
    fn order(&self, archive: &str, keys: &[Key]) -> Box<dyn Order> {
        let mut asked = self.asked.lock().unwrap();
        asked.push((archive.into(), keys.to_vec()));
        self.open.fetch_add(1, Ordering::Relaxed);
        let due = Instant::now() + self.after;
        Box::new(Files(self.reply.clone(), due, self.open.clone()))
    }
}

fn bench(jobs: &[&str], reply: Reply, after: Duration) -> (Bench, Arc<Source>) {
    let source = Arc::new(Source {
        reply,
        after,
        asked: Mutex::default(),
        open: Arc::default(),
    });
    let mut bench = Bench::new(json!({"jobs": jobs}), |_| ());
    let settings = setup::settings(&bench.top, Path::new(FAKE));
    let shared = Shared::with_supply(settings, Some(source.clone()));
    bench.owner = Some(Owner::new(shared));
    (bench, source)
}

/// The answers that the worker heard.
fn heard(bench: &Bench) -> Vec<Value> {
    let seen = bench.seen();
    let heard = seen.iter().filter_map(|line| line.get("heard").cloned());
    heard.collect()
}

const SOON: Duration = Duration::from_millis(100);

#[test]
fn a_job_goes_on_when_its_files_are_there() {
    let (mut b, source) = bench(&["ask 3", "good", "ask 16"], Reply::Ready, SOON);
    for _ in 0..3 {
        b.good();
    }
    let asked = source.asked.lock().unwrap();
    assert_eq!(asked.len(), 19);
    // The number of the question goes on from job to job.
    assert_eq!(asked[18], ("cells".into(), vec![(14, 19, 5)]));
    let heard = heard(&b);
    assert_eq!(heard[0], json!({"n": 1, "answer": 1, "ok": true}));
    assert_eq!(heard[18], json!({"n": 3, "answer": 19, "ok": true}));
    assert_eq!(b.counts(), (1, 3));
    assert_eq!(source.open.load(Ordering::Relaxed), 0);
}

#[test]
fn a_job_without_its_files_fails_once_and_the_worker_is_replaced() {
    let why = "HTTP 503";
    let (mut b, _) = bench(&["ask 1", "good"], Reply::Failed(why.into()), SOON);
    let fault = b.build(&BLOCK, &WANTED).unwrap_err();
    assert_eq!((fault.kind, &*fault.text), (Kind::Supply, why));
    let answer = json!({"n": 1, "answer": 1, "ok": false, "why": why});
    assert_eq!(heard(&b), [answer]);
    b.good();
    // Not repeated. The next worker knows nothing of what was made without them.
    assert_eq!(b.counts(), (2, 2));
    assert_eq!(b.seen().last().unwrap()["listed"], "");
}

#[test]
fn a_block_that_was_built_without_its_files_is_no_block() {
    let (mut b, _) = bench(&["ask and go on"], Reply::Failed("gone".into()), SOON);
    assert_eq!(b.bad(), Kind::Supply);
    assert_eq!(heard(&b).len(), 1);
    assert!(b.files().iter().all(|name| !name.starts_with("hm_")));
}

#[test]
fn a_worker_that_does_not_stop_without_its_files_is_ended() {
    let (mut b, _) = bench(&["ask and be deaf"], Reply::Failed("gone".into()), SOON);
    let begin = Instant::now();
    assert_eq!(b.bad(), Kind::Supply);
    // After `grace`, long before the limit of a job.
    assert!(begin.elapsed() < Duration::from_secs(10));
    assert_eq!(b.owner().pid(), None);
    b.good();
    assert_eq!(b.counts(), (2, 2));
}

#[test]
fn a_job_without_its_files_is_told_to_stop() {
    let (mut b, _) = bench(&["ask until left"], Reply::Failed("gone".into()), SOON);
    assert_eq!(b.bad(), Kind::Supply);
    let seen = b.seen();
    let stopped = seen.iter().find_map(|line| line.get("stopped"));
    assert_eq!(stopped, Some(&json!("[7]")));
}

#[test]
fn a_cancelled_job_leaves_its_questions() {
    let (mut b, source) = bench(&["ask and be deaf"], Reply::Waiting, SOON);
    let left = AtomicBool::new(false);
    let cancelled = || left.load(Ordering::Relaxed);
    let control = Control {
        cancelled: &cancelled,
        waiting: &|| true,
        stop: &never,
    };
    thread::scope(|s| {
        s.spawn(|| {
            while source.open.load(Ordering::Relaxed) == 0 {
                thread::sleep(Duration::from_millis(5));
            }
            left.store(true, Ordering::Relaxed);
        });
        let fault = b.build(&BLOCK, &control).unwrap_err();
        assert_eq!(fault.kind, Kind::Cancelled);
    });
    assert_eq!(source.open.load(Ordering::Relaxed), 0);
}

#[test]
fn a_worker_whose_job_was_cancelled_while_it_asked_is_replaced() {
    for (word, workers) in [("left", 1), ("left without files", 2)] {
        let (mut b, _) = bench(&[word, "good"], Reply::Ready, SOON);
        let begun = b.top.join("jobs");
        let control = Control {
            cancelled: &move || begun.exists(),
            waiting: &never,
            stop: &never,
        };
        let fault = b.build(&BLOCK, &control).unwrap_err();
        assert_eq!(fault.kind, Kind::Cancelled);
        b.good();
        assert_eq!(b.counts(), (workers, 2), "{word}");
    }
}

#[test]
fn the_place_after_two_cancelled_jobs_does_not_wait_for_the_pause() {
    let away = "left without files";
    let (mut b, _) = bench(&[away, away, "good"], Reply::Ready, SOON);
    let mut settings = setup::settings(&b.top, Path::new(FAKE));
    settings.limits.pause = Duration::from_secs(3600);
    b.owner = Some(Owner::new(Shared::with_supply(settings, None)));
    for jobs in 1..=2 {
        let begun = b.top.join("jobs");
        let count = move || fs::metadata(&begun).map_or(0, |file| file.len());
        let control = Control {
            cancelled: &move || count() >= jobs,
            waiting: &never,
            stop: &never,
        };
        let fault = b.build(&BLOCK, &control).unwrap_err();
        assert_eq!(fault.kind, Kind::Cancelled);
    }
    b.good();
    assert_eq!(b.counts(), (3, 3));
}

#[test]
fn a_worker_that_dies_while_it_waits_is_replaced() {
    let (mut b, source) = bench(&["ask and die", "ask 1"], Reply::Ready, SOON);
    b.good();
    assert_eq!(b.counts(), (2, 2));
    // The new worker counts from one again.
    assert_eq!(source.asked.lock().unwrap().len(), 2);
    assert_eq!(heard(&b), [json!({"n": 1, "answer": 1, "ok": true})]);
}

#[test]
fn a_worker_that_finds_a_cell_damaged_is_replaced_and_the_job_repeated() {
    let (mut b, _) = bench(&["fault supply", "good"], Reply::Ready, SOON);
    b.good();
    assert_eq!(b.counts(), (2, 2));
    let (mut b, _) = bench(&["fault supply", "fault supply"], Reply::Ready, SOON);
    let fault = b.build(&BLOCK, &WANTED).unwrap_err();
    assert_eq!(fault.kind, Kind::Supply);
    let text = "The map data of this place cannot be read: ";
    assert!(fault.text.starts_with(text), "{}", fault.text);
    assert_eq!(b.counts(), (2, 2));
}

#[test]
fn a_question_against_the_rules_ends_the_worker() {
    let (mut b, source) = bench(&["ask wrongly"], Reply::Ready, SOON);
    assert_eq!(b.bad(), Kind::Answer);
    assert_eq!(b.owner().pid(), None);
    assert!(source.asked.lock().unwrap().is_empty());
}

#[test]
fn before_the_hello_nothing_is_asked() {
    let (mut b, source) = bench(&["good"], Reply::Ready, SOON);
    let plan = json!({"starts": ["ask"], "jobs": ["good"]});
    fs::write(b.top.join("plan.json"), plan.to_string()).unwrap();
    b.good();
    assert_eq!(b.counts(), (2, 1));
    assert!(source.asked.lock().unwrap().is_empty());
}

#[test]
fn between_two_jobs_nothing_is_asked() {
    let (mut b, source) = bench(&["ask later", "good"], Reply::Ready, SOON);
    b.good();
    thread::sleep(SOON);
    b.good();
    assert_eq!(b.counts(), (2, 2));
    assert!(source.asked.lock().unwrap().is_empty());
}

#[test]
fn a_block_that_fails_again_and_again_costs_no_worker_each_time() {
    let words = ["ask 1", "ask 1", "ask 1", "good", "good"];
    let (mut b, source) = bench(&words, Reply::Failed("gone".into()), Duration::ZERO);
    let mut settings = setup::settings(&b.top, Path::new(FAKE));
    let pause = Duration::from_secs(4);
    settings.limits.pause = pause;
    b.owner = Some(Owner::new(Shared::with_supply(settings, Some(source))));
    let far = Block {
        center: (BLOCK.center.0 + 8., BLOCK.center.1),
        ..BLOCK
    };
    // The first repeat may come at once. Then there is a rest, for this block alone.
    assert_eq!(b.bad(), Kind::Supply);
    assert_eq!(b.bad(), Kind::Supply);
    let (failed, begin) = (b.counts(), Instant::now());
    assert_eq!(failed.1, 2);
    for _ in 0..50 {
        let fault = b.build(&BLOCK, &WANTED).unwrap_err();
        assert_eq!((fault.kind, &*fault.text), (Kind::Supply, "gone"));
    }
    // Nor for the next attempt to arrive there, which has a frame of its own.
    let again = Block {
        anchor: BLOCK.anchor + 1,
        ..BLOCK
    };
    assert_eq!(b.build(&again, &WANTED).unwrap_err().kind, Kind::Supply);
    let spent = begin.elapsed();
    assert!(spent < pause, "too slow to tell: {spent:?}");
    assert_eq!(b.counts(), failed);
    thread::sleep(pause);
    // Tried again, in vain. Another block does not wait.
    assert_eq!(b.bad(), Kind::Supply);
    let begin = Instant::now();
    assert_eq!(b.counts().1, 3);
    b.build(&far, &WANTED).unwrap();
    assert_eq!(b.counts().1, 4);
    // Now the rest is twice as long.
    thread::sleep((pause + pause / 4).saturating_sub(begin.elapsed()));
    assert_eq!(b.bad(), Kind::Supply);
    let spent = begin.elapsed();
    assert!(spent < 2 * pause, "too slow to tell: {spent:?}");
    assert_eq!(b.counts().1, 4);
    thread::sleep(pause);
    b.good();
    assert_eq!(b.counts().1, 5);
    // It has come: nothing is remembered.
    assert_eq!(b.files().iter().filter(|n| n.ends_with(".ter")).count(), 2);
}

#[test]
fn every_worker_knows_which_blocks_have_to_wait() {
    let words = ["ask 1", "ask 1", "good"];
    let (mut b, source) = bench(&words, Reply::Failed("gone".into()), Duration::ZERO);
    let mut settings = setup::settings(&b.top, Path::new(FAKE));
    settings.limits.pause = Duration::from_secs(60);
    let shared = Shared::with_supply(settings, Some(source));
    // Each of the two attempts is another worker's.
    for _ in 0..2 {
        b.owner = Some(Owner::new(shared.clone()));
        assert_eq!(b.bad(), Kind::Supply);
    }
    let before = b.counts();
    assert_eq!(before.1, 2);
    b.owner = Some(Owner::new(shared));
    assert_eq!(b.bad(), Kind::Supply);
    assert_eq!(b.counts(), before);
}

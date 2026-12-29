//! What the game shows while it waits: the heartbeat of a preparation and the
//! counts of the loading line. Keys, order and rounding are the Python server's.
use super::{Backend, Request, World};
use crate::Server;
use serde_json::{value::RawValue, Value};
use std::time::{Duration, Instant};

const HEARTBEAT: Duration = Duration::from_secs(2);
const LOADING: Duration = Duration::from_millis(500);

pub(super) fn message(request: &Value, stage: &str, elapsed: f64) -> Box<RawValue> {
    RawValue::from_string(format!(
        r#"{{"type":"anchor_progress","requestId":{request},"stage":"{stage}","elapsed":{elapsed:.1}}}"#
    ))
    .expect("validated request id")
}

/// A request whose ground is being built.
pub(super) struct Waiting {
    request: Value,
    since: Instant,
    beats: u128,
}

impl Waiting {
    /// The first message, at zero seconds, has gone out.
    pub fn new(request: Value, since: Instant) -> Self {
        Self {
            request,
            since,
            beats: 0,
        }
    }

    /// Beats that a slow client missed are left out and not sent in a burst.
    fn beat(&mut self, now: Instant) -> Option<Box<RawValue>> {
        let elapsed = now.saturating_duration_since(self.since);
        let beats = elapsed.as_nanos() / HEARTBEAT.as_nanos();
        if beats <= self.beats {
            return None;
        }
        self.beats = beats;
        Some(message(&self.request, "terrain", elapsed.as_secs_f64()))
    }
}

/// The last counts sent on this connection, and when.
#[derive(Default)]
pub(super) struct Loading(Option<(u64, bool, Instant)>);

impl Loading {
    /// The mod reads only counts of its own anchor. So those of a new anchor
    /// are news even if they are the same, as they always are without tiles.
    fn next(&mut self, aid: u64, ground: bool, now: Instant) -> Option<Box<RawValue>> {
        if self.0.is_some_and(|(id, shown, at)| {
            (id, shown) == (aid, ground) || now.saturating_duration_since(at) < LOADING
        }) {
            return None;
        }
        self.0 = Some((aid, ground, now));
        let ground = u8::from(ground);
        let text = format!(
            r#"{{"type":"load_progress","anchorId":{aid},"ground":[{ground},1],"roads":[0,0],"trees":[0,0],"far":[0,0],"net":[0,0.0,0.0,"",false]}}"#
        );
        Some(RawValue::from_string(text).expect("numbers and constants"))
    }
}

impl Request<'_> {
    /// Call after a pose of the active anchor. `ground`: the block under the
    /// player is final. There are no roads, trees or far tiles to count.
    pub fn load_progress(&mut self, ground: bool, now: Instant) {
        let Some(aid) = self.client.active else {
            return;
        };
        if let Some(counts) = self.client.loading.next(aid, ground, now) {
            let _ = self.reply.send(&counts);
        }
    }
}

impl<B: Backend> Server<World<B>> {
    /// Tell every game whose place is being built that work goes on. Call often:
    /// this decides which messages are due. A client that does not read waits.
    pub fn report_preparing(&mut self) {
        let now = Instant::now();
        let mut due = vec![];
        for (&id, client) in &mut self.clients {
            if client.blocked {
                continue;
            }
            let waiting = &mut client.session.preparations.waiting;
            if let Some(beat) = waiting.as_mut().and_then(|w| w.beat(now)) {
                due.push((id, beat));
            }
        }
        for (id, beat) in due {
            let _ = self.send(id, &beat);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::preparations::Preparations;
    use super::*;

    fn at(start: Instant, s: f64) -> Instant {
        start + Duration::from_secs_f64(s)
    }

    #[test]
    fn a_heartbeat_comes_every_two_seconds_and_a_missed_one_never() {
        let start = Instant::now();
        let mut w = Waiting::new(Value::from("mp"), start);
        let mut beat = |s| w.beat(at(start, s)).map(|m| m.get().to_owned());
        assert_eq!(beat(1.999), None);
        assert_eq!(
            beat(2.).unwrap(),
            r#"{"type":"anchor_progress","requestId":"mp","stage":"terrain","elapsed":2.0}"#
        );
        assert_eq!(beat(3.9), None);
        assert!(beat(9.26).unwrap().ends_with(r#""elapsed":9.3}"#));
        assert_eq!(beat(9.99), None);
        assert!(beat(10.04).unwrap().ends_with(r#""elapsed":10.0}"#));
    }

    #[test]
    fn only_the_newest_request_without_an_answer_has_a_heartbeat() {
        let start = Instant::now();
        let mut p = Preparations::default();
        let begin = |p: &mut Preparations, request: u64| {
            let seq = p.begin().unwrap();
            assert!(p.waiting.is_none(), "the older request still beats");
            p.waiting = Some(Waiting::new(request.into(), start));
            seq
        };
        let old = begin(&mut p, 1);
        let new = begin(&mut p, 2);
        p.end(old, false);
        let beat = p.waiting.as_mut().unwrap().beat(at(start, 2.)).unwrap();
        assert!(beat.get().contains(r#""requestId":2,"#), "{beat}");
        p.end(new, true);
        assert!(p.waiting.is_none());
        let failed = begin(&mut p, 3);
        p.end(failed, false);
        assert!(p.waiting.is_none());
        begin(&mut p, 4);
        p.close();
        assert!(p.waiting.is_none());
    }

    #[test]
    fn counts_go_out_on_a_change_and_not_more_often_than_twice_a_second() {
        let start = Instant::now();
        let mut shown = Loading::default();
        let mut next = |aid, ground, s| {
            let text = shown.next(aid, ground, at(start, s));
            text.map(|m| m.get().to_owned())
        };
        let text = |aid: u64, ground: u8| {
            format!(
                r#"{{"type":"load_progress","anchorId":{aid},"ground":[{ground},1],"roads":[0,0],"trees":[0,0],"far":[0,0],"net":[0,0.0,0.0,"",false]}}"#
            )
        };
        assert_eq!(next(7, false, 0.), Some(text(7, 0)));
        assert_eq!(next(7, false, 60.), None);
        assert_eq!(next(7, true, 0.49), None);
        assert_eq!(next(7, true, 0.5), Some(text(7, 1)));
        assert_eq!(next(7, true, 90.), None);
        // The mod drops the counts of the old anchor.
        assert_eq!(next(8, true, 0.9), None);
        assert_eq!(next(8, true, 1.), Some(text(8, 1)));
    }
}

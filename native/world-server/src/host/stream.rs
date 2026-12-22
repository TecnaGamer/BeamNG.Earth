//! Inbound events after socket framing. A protocol error belongs at the
//! end of the read queue. A socket error interrupts both reading and drain.
use std::collections::VecDeque;

pub struct Inbox<T, E> {
    pub frames: VecDeque<T>,
    pub ended: bool,
    pub protocol_error: Option<E>,
    pub socket_error: Option<E>,
}

pub enum Read<T, E> {
    Frame(T),
    Failed(E),
    Eof,
    Wait,
    Concurrent,
}

impl<T, E> Default for Inbox<T, E> {
    fn default() -> Self {
        Self::new()
    }
}

impl<T, E> Inbox<T, E> {
    pub fn new() -> Self {
        Self {
            frames: VecDeque::new(),
            ended: false,
            protocol_error: None,
            socket_error: None,
        }
    }
    pub fn finish(&mut self, failure: Option<(E, bool)>) {
        self.ended = true;
        match failure {
            Some((error, true)) => self.protocol_error = Some(error),
            Some((error, false)) => self.socket_error = Some(error),
            None => (),
        }
    }
    pub fn read(&mut self, waiting: bool) -> Read<T, &E> {
        if let Some(error) = &self.socket_error {
            return Read::Failed(error);
        }
        if let Some(data) = self.frames.pop_front() {
            // A large burst should not pin a connection's high-water mark.
            if self.frames.is_empty() && self.frames.capacity() > 1024 {
                self.frames = VecDeque::new();
            }
            return Read::Frame(data);
        }
        if self.ended {
            return self.protocol_error.as_ref().map_or(Read::Eof, Read::Failed);
        }
        if waiting {
            Read::Concurrent
        } else {
            Read::Wait
        }
    }
}

pub struct Stats {
    pub frames_in: u64,
    pub frames_out: u64,
    pub bytes_in: u64,
    pub bytes_out: u64,
    pub p50: f64,
    pub p99: f64,
    pub max: f64,
    pub merged: u64,
}

fn grouped(mut digits: String) -> String {
    let mut i = digits.len();
    while i > 3 {
        i -= 3;
        digits.insert(i, ',');
    }
    digits
}

impl Stats {
    pub fn summary(&self) -> String {
        let count = |n: u64| grouped(n.to_string());
        let wait = |ms: f64| grouped(format!("{ms:.0}"));
        let mut line=format!(
            "host: {} frames in ({:.1} MB), {} out ({:.1} MB); loop wait p50 {} ms, p99 {} ms, max {} ms",
            count(self.frames_in),self.bytes_in as f64 / 1e6,count(self.frames_out),self.bytes_out as f64 / 1e6,
            wait(self.p50),wait(self.p99),wait(self.max));
        if self.merged != 0 {
            line.push_str(&format!("; {} poses merged", count(self.merged)));
        }
        line
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn eof_and_bad_frames_follow_prior_messages() {
        let mut inbox = Inbox::<usize, &str>::new();
        assert!(matches!(inbox.read(false), Read::Wait));
        assert!(matches!(inbox.read(true), Read::Concurrent));
        inbox.frames.extend(0..4096);
        inbox.finish(Some(("truncated", true)));
        for expected in 0..4096 {
            assert!(matches!(inbox.read(false),Read::Frame(i) if i==expected));
        }
        assert_eq!(inbox.frames.capacity(), 0);
        assert!(matches!(inbox.read(false), Read::Failed(&"truncated")));
        let mut clean = Inbox::<usize, &str>::new();
        clean.finish(None);
        assert!(matches!(clean.read(true), Read::Eof));
    }
    #[test]
    fn socket_failure_preempts_pending_reads() {
        let mut inbox = Inbox::new();
        inbox.frames.push_back(1);
        inbox.finish(Some(("lost", false)));
        assert!(matches!(inbox.read(false), Read::Failed(&"lost")));
        assert_eq!(inbox.frames.len(), 1);
    }
    #[test]
    fn summary_rounds_half_to_even() {
        let stats = Stats {
            frames_in: 1204,
            frames_out: 1234567,
            bytes_in: 250000,
            bytes_out: 750000,
            p50: 0.5,
            p99: 3.5,
            max: 7512.,
            merged: 1002,
        };
        assert_eq!(stats.summary(),"host: 1,204 frames in (0.2 MB), 1,234,567 out (0.8 MB); loop wait p50 0 ms, p99 4 ms, max 7,512 ms; 1,002 poses merged");
    }
}

//! One live connection attempt. The slot thread owns the reader and decoder.
//! The synth worker pulls 44.1 kHz stereo into its own block. The PCM mutex
//! only protects queue copies and status. No I/O or DSP runs under it.

use super::decode::{self, AudioInfo, Failure, Stereo, OUTPUT_RATE};
use super::{
    http::{Attempt, TcpTransport, Transport},
    limits::{Cancel, Limits, Slot as Permit, GLOBAL},
};
use crate::urlrule::{Resolver, SystemResolver};
use std::collections::VecDeque;
use std::io::{self, Read};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};

pub const PREBUFFER_FRAMES: usize = OUTPUT_RATE as usize * 3 / 2;
pub const PCM_CAPACITY: usize = OUTPUT_RATE as usize * 2;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum State {
    #[default]
    Idle,
    Connecting,
    /// Input connected. Waiting for the first 1.5 seconds.
    Prebuffering,
    Playing,
    /// The worker ran out of PCM. Wait for a fresh 1.5 seconds.
    Rebuffering,
    Failed(Failure),
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Status {
    pub state: State,
    pub audio: Option<AudioInfo>,
    pub buffered_frames: usize,
}

struct Buffer {
    state: State,
    audio: Option<AudioInfo>,
    pcm: VecDeque<Stereo>,
    eof: bool,
}

struct Shared {
    buffer: Mutex<Buffer>,
    space: Condvar,
    cancel: Arc<Cancel>,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Buffer> {
        self.buffer.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// Mixer handle. Each connect gets a fresh queue so a late read from an old
/// URL cannot publish PCM or failure status into a replacement attempt.
#[derive(Default)]
pub struct Slot {
    // A reconnection gets a fresh cancellation flag but shares the rolling dial budget.
    slot_id: Arc<()>,
    shared: Option<Arc<Shared>>,
    thread: Option<JoinHandle<()>>,
}

impl Slot {
    /// Create a queue for a synchronous decoder. Live workers use `spawn`
    /// to reserve capacity before allocating the queue or starting a thread.
    pub fn connect(&mut self) -> SlotWorker {
        let cancel = Arc::new(Cancel::for_slot(self.slot_id.clone()));
        self.new_worker(cancel, None)
    }

    /// Start a live worker, returning WouldBlock while a previous generation
    /// is still retiring or all global radio permits are in use.
    pub fn spawn(
        &mut self,
        name: String,
        run: impl FnOnce(SlotWorker) + Send + 'static,
    ) -> io::Result<()> {
        self.spawn_with_limits(name, run, &GLOBAL)
    }

    pub(super) fn spawn_with_limits(
        &mut self,
        name: String,
        run: impl FnOnce(SlotWorker) + Send + 'static,
        limits: &'static Mutex<Limits>,
    ) -> io::Result<()> {
        if self.thread.as_ref().is_some_and(|thread| !thread.is_finished()) {
            return Err(io::Error::new(io::ErrorKind::WouldBlock, "radio worker retiring"));
        }
        let cancel = Arc::new(Cancel::for_slot(self.slot_id.clone()));
        let permit = Arc::new(Permit::acquire(limits, cancel.clone())?);
        let worker = self.new_worker(cancel, Some(permit.clone()));
        let thread = thread::Builder::new()
            .name(name)
            .spawn(move || {
                let _permit = permit;
                run(worker);
            })
            .map_err(io::Error::other)?;
        self.thread = Some(thread);
        Ok(())
    }

    fn new_worker(&mut self, cancel: Arc<Cancel>, permit: Option<Arc<Permit<'static>>>) -> SlotWorker {
        self.stop();
        let shared = Arc::new(Shared {
            buffer: Mutex::new(Buffer {
                state: State::Connecting,
                audio: None,
                pcm: VecDeque::with_capacity(PCM_CAPACITY),
                eof: false,
            }),
            space: Condvar::new(),
            cancel,
        });
        self.shared = Some(Arc::clone(&shared));
        SlotWorker { shared, permit }
    }

    pub fn stop(&mut self) {
        if let Some(shared) = self.shared.take() {
            shared.cancel.stop();
            let mut b = shared.lock();
            b.state = State::Idle;
            b.pcm = VecDeque::new();
            shared.space.notify_one();
        }
    }

    pub fn status(&self) -> Status {
        self.shared.as_ref().map_or_else(Status::default, |s| {
            let b = s.lock();
            Status {
                state: b.state,
                audio: b.audio,
                buffered_frames: b.pcm.len(),
            }
        })
    }

    /// Copy available audio, zero-fill the remainder, and return the number
    /// copied. The receiver mixer can use this boundary to fade to RF noise.
    pub fn pull(&self, output: &mut [Stereo]) -> usize {
        let count = match &self.shared {
            Some(shared) => pull_locked(shared, &mut shared.lock(), output),
            None => 0,
        };
        output[count..].fill([0.0; 2]);
        count
    }

    /// The synth worker's handle on this connect generation (None while idle). A later connect or stop leaves an
    /// old tap pulling silence: it can never read the next generation's audio.
    pub fn tap(&self) -> Option<Tap> {
        self.shared.clone().map(Tap)
    }
}

fn pull_locked(shared: &Shared, b: &mut Buffer, output: &mut [Stereo]) -> usize {
    let mut count = 0;
    if b.state == State::Playing {
        count = output.len().min(b.pcm.len());
        for (dst, frame) in output.iter_mut().zip(b.pcm.drain(..count)) {
            *dst = frame;
        }
        if b.eof && b.pcm.is_empty() {
            b.state = State::Failed(Failure::EndOfStream);
        } else if count < output.len() {
            b.state = State::Rebuffering;
        }
        if count > 0 {
            shared.space.notify_one();
        }
    }
    count
}

/// The audio worker's side of one connect generation (weathersynth radiolive, S6). It never waits: the PCM mutex is
/// only tried, and a contended pull reports `None` with the output left untouched (the caller plays silence for that
/// block). Pulling copies out of the preallocated queue and allocates nothing.
#[derive(Clone)]
pub struct Tap(Arc<Shared>);

impl Tap {
    fn try_buffer(&self) -> Option<MutexGuard<'_, Buffer>> {
        match self.0.buffer.try_lock() {
            Ok(b) => Some(b),
            Err(std::sync::TryLockError::Poisoned(e)) => Some(e.into_inner()),
            Err(std::sync::TryLockError::WouldBlock) => None,
        }
    }

    /// As [`Slot::pull`], or None when the slot thread holds the queue (nothing copied, `output` untouched).
    pub fn try_pull(&self, output: &mut [Stereo]) -> Option<usize> {
        let mut b = self.try_buffer()?;
        let count = pull_locked(&self.0, &mut b, output);
        drop(b);
        output[count..].fill([0.0; 2]);
        Some(count)
    }

    /// As [`Slot::status`], or None on contention.
    pub fn try_status(&self) -> Option<Status> {
        self.try_buffer().map(|b| Status {
            state: b.state,
            audio: b.audio,
            buffered_frames: b.pcm.len(),
        })
    }

    /// Does this tap belong to the slot's current generation?
    pub fn is_current(&self, slot: &Slot) -> bool {
        slot.shared.as_ref().is_some_and(|s| Arc::ptr_eq(s, &self.0))
    }
}

impl Drop for Slot {
    fn drop(&mut self) {
        self.stop();
    }
}

/// The connection owner moves this handle onto its slot thread. Use
/// `fail` for connection setup errors and `run` once audio bytes are ready.
pub struct SlotWorker {
    shared: Arc<Shared>,
    permit: Option<Arc<Permit<'static>>>,
}

impl SlotWorker {
    /// Open this generation's HTTP client. Stop or retune interrupts all its requests.
    pub fn http_attempt(&self, request_quota: u32) -> io::Result<Attempt<'static>> {
        self.http_attempt_with(TcpTransport::new()?, SystemResolver, request_quota)
    }

    pub fn http_attempt_with<T: Transport, R: Resolver>(
        &self,
        transport: T,
        resolver: R,
        request_quota: u32,
    ) -> io::Result<Attempt<'static, T, R>> {
        if let Some(permit) = &self.permit {
            permit.cancel.check()?;
            return Ok(Attempt::with_permit(transport, resolver, request_quota, permit.clone()));
        }
        Attempt::with_limits(
            transport,
            resolver,
            request_quota,
            &GLOBAL,
            self.shared.cancel.clone(),
        )
    }

    pub fn fail(self, reason: Failure) {
        self.finish(reason);
    }

    /// Pull from the checked stream body, after ICY removal or TS demuxing.
    /// The reader must enforce transport deadlines. A pending read can take
    /// until that deadline to notice cancellation. A PCM wait wakes on stop.
    /// Clean EOF returns Ok and lets already playable PCM drain.
    pub fn run(self, source: impl Read + Send) -> Result<(), Failure> {
        {
            let mut b = self.shared.lock();
            if b.state == State::Idle {
                return Err(Failure::Cancelled);
            }
            b.state = State::Prebuffering;
        }
        let result = decode::run(source, &self);
        self.finish(result.err().unwrap_or(Failure::EndOfStream));
        result
    }

    fn finish(&self, reason: Failure) {
        let mut b = self.shared.lock();
        if b.state == State::Idle {
            return;
        }
        if reason == Failure::EndOfStream && b.state == State::Playing && !b.pcm.is_empty() {
            b.eof = true;
        } else {
            b.pcm = VecDeque::new();
            b.state = State::Failed(reason);
        }
    }

    pub(super) fn cancelled(&self) -> bool {
        self.shared.cancel.stopped()
    }

    pub(super) fn rate_correction(&self, audio: AudioInfo) -> Result<f64, Failure> {
        let mut b = self.shared.lock();
        if b.state == State::Idle {
            return Err(Failure::Cancelled);
        }
        b.audio = Some(audio);
        Ok(if b.state == State::Playing {
            correction(b.pcm.len())
        } else {
            1.0
        })
    }

    fn writable_buffer(&self) -> Result<MutexGuard<'_, Buffer>, Failure> {
        let b = self
            .shared
            .space
            .wait_while(self.shared.lock(), |b| {
                b.state != State::Idle && b.pcm.len() == PCM_CAPACITY
            })
            .unwrap_or_else(|e| e.into_inner());
        if b.state == State::Idle {
            Err(Failure::Cancelled)
        } else {
            Ok(b)
        }
    }

    pub(super) fn wait_for_space(&self) -> Result<(), Failure> {
        self.writable_buffer().map(drop)
    }

    pub(super) fn write(&self, mut frames: &[Stereo]) -> Result<(), Failure> {
        while !frames.is_empty() {
            let mut b = self.writable_buffer()?;
            let count = frames.len().min(PCM_CAPACITY - b.pcm.len());
            let (batch, rest) = frames.split_at(count);
            b.pcm.extend(batch.iter().copied());
            if b.pcm.len() >= PREBUFFER_FRAMES {
                b.state = State::Playing;
            }
            frames = rest;
        }
        Ok(())
    }
}

impl Drop for SlotWorker {
    fn drop(&mut self) {
        // The owner can abandon an attempt before it has opened a reader.
        let mut b = self.shared.lock();
        if !b.eof && !matches!(b.state, State::Idle | State::Failed(_)) {
            b.state = State::Failed(Failure::Cancelled);
            b.pcm = VecDeque::new();
        }
    }
}

// A 100 ms surplus increases the input step by 500 ppm. This leaves
// headroom for packet bursts, and caps the pitch adjustment at 0.1%.
pub(super) fn correction(fill: usize) -> f64 {
    let error_seconds = (fill as f64 - PREBUFFER_FRAMES as f64) / f64::from(OUTPUT_RATE);
    1.0 + (error_seconds * 0.005).clamp(-0.001, 0.001)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{thread, time::Duration};

    #[test]
    fn thresholds_silence_and_recovery() {
        let mut slot = Slot::default();
        assert_eq!(slot.status().state, State::Idle);
        let w = slot.connect();
        assert_eq!(slot.status().state, State::Connecting);
        w.shared.lock().state = State::Prebuffering;
        let bulk = vec![[0.5, -0.5]; PREBUFFER_FRAMES - 1];
        for waiting in [State::Prebuffering, State::Rebuffering] {
            w.write(&bulk).unwrap();
            assert_eq!(slot.status().state, waiting);
            let mut probe = [[1.0; 2]; 4];
            assert_eq!(slot.pull(&mut probe), 0);
            assert_eq!(probe, [[0.0; 2]; 4]);
            w.write(&[[0.25; 2]]).unwrap();
            assert_eq!(slot.status().state, State::Playing);
            let mut block = vec![[2.0; 2]; PREBUFFER_FRAMES + 1];
            assert_eq!(slot.pull(&mut block), PREBUFFER_FRAMES);
            assert_eq!(&block[..bulk.len()], &bulk[..]);
            assert_eq!(&block[bulk.len()..], &[[0.25; 2], [0.0; 2]]);
            assert_eq!(slot.status().state, State::Rebuffering);
        }
        w.fail(Failure::Connection);
        assert_eq!(slot.status().state, State::Failed(Failure::Connection));
        slot.stop();
        assert_eq!(slot.status(), Status::default());
    }

    #[test]
    fn full_ring_backpressure_preserves_order_and_retune_cancels_waiter() {
        let mut slot = Slot::default();
        let w = slot.connect();
        let mut input = vec![[0.5; 2]; PCM_CAPACITY];
        input[0] = [1.0; 2];
        w.write(&input).unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let producer = thread::spawn(move || {
            w.write(&[[0.25; 2]]).unwrap();
            tx.send(()).unwrap();
            w.write(&[[0.125; 2]])
        });
        assert_eq!(slot.status().buffered_frames, PCM_CAPACITY);
        let mut first = [[0.0; 2]; 1];
        assert_eq!(slot.pull(&mut first), 1);
        assert_eq!(first, [[1.0; 2]]);
        rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(slot.status().buffered_frames, PCM_CAPACITY);
        let fresh = slot.connect();
        assert_eq!(producer.join().unwrap(), Err(Failure::Cancelled));
        assert_eq!(slot.status().buffered_frames, 0);
        assert_eq!(slot.status().state, State::Connecting);
        drop(fresh);
        assert_eq!(slot.status().state, State::Failed(Failure::Cancelled));
    }

    #[test]
    fn tap_pulls_without_waiting_and_a_stale_tap_stays_silent() {
        let mut slot = Slot::default();
        assert!(slot.tap().is_none());
        let w = slot.connect();
        let tap = slot.tap().unwrap();
        assert!(tap.is_current(&slot));
        w.write(&vec![[0.5, -0.5]; PREBUFFER_FRAMES]).unwrap();
        let mut out = [[9.0; 2]; 4];
        {
            // the slot thread holds the queue: the tap does not wait and leaves the output alone
            let _held = w.shared.lock();
            assert_eq!(tap.try_pull(&mut out), None);
            assert_eq!(tap.try_status(), None);
            assert_eq!(out, [[9.0; 2]; 4]);
        }
        assert_eq!(tap.try_pull(&mut out), Some(4));
        assert_eq!(out, [[0.5, -0.5]; 4]);
        assert_eq!(tap.try_status().unwrap().state, State::Playing);
        // a retune: the old tap belongs to a stopped generation and pulls silence
        let _fresh = slot.connect();
        assert!(!tap.is_current(&slot));
        assert_eq!(tap.0.lock().pcm.capacity(), 0);
        assert_eq!(tap.try_pull(&mut out), Some(0));
        assert_eq!(out, [[0.0; 2]; 4]);
        drop(w);
    }

    #[test]
    fn clean_eof_drains_once_and_decoder_errors_drop_queued_audio() {
        let mut slot = Slot::default();
        let frames = vec![[0.25; 2]; PREBUFFER_FRAMES];
        let w = slot.connect();
        w.write(&frames).unwrap();
        w.finish(Failure::EndOfStream);
        drop(w);
        assert_eq!(slot.status().state, State::Playing);
        let mut block = vec![[0.0; 2]; frames.len()];
        assert_eq!(slot.pull(&mut block), frames.len());
        assert_eq!(block, frames);
        assert_eq!(slot.status().state, State::Failed(Failure::EndOfStream));
        let w = slot.connect();
        w.write(&frames).unwrap();
        w.fail(Failure::InvalidAudio);
        assert_eq!(slot.status().buffered_frames, 0);
        assert_eq!(slot.status().state, State::Failed(Failure::InvalidAudio));
        assert_eq!(
            Failure::InvalidAudio.bad_url_for(),
            Some(Duration::from_secs(3600))
        );
        assert_eq!(Failure::Connection.bad_url_for(), None);
    }
    #[test]
    fn review_stress_producer_consumer_stop_no_deadlock() {
        let mut slot = Slot::default();
        use std::sync::mpsc;
        let mut st = 0x2545_f491_4f6c_dd1du64;
        for _ in 0..32 {
            let w = slot.connect();
            w.shared.lock().state = State::Prebuffering;
            let (tx, rx) = mpsc::channel();
            let h = thread::spawn(move || {
                let block = vec![[0.1f32; 2]; 997];
                let r = loop {
                    if let Err(e) = w.write(&block) {
                        break e;
                    }
                };
                tx.send(r).unwrap();
            });
            let mut buf = vec![[0.0; 2]; 512];
            let n = 50 + (st % 400) as usize;
            st ^= st << 13;
            st ^= st >> 7;
            st ^= st << 17;
            for _ in 0..n {
                slot.pull(&mut buf);
                let _ = slot.status();
            }
            // retune or stop
            if st & 1 == 0 {
                slot.stop();
            } else {
                let _fresh = slot.connect();
            }
            let r = rx
                .recv_timeout(Duration::from_secs(2))
                .expect("producer did not wake");
            assert_eq!(r, Failure::Cancelled);
            h.join().unwrap();
        }
    }
}

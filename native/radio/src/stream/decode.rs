//! Decode on the slot thread. Symphonia's MediaSourceStream owns the byte
//! ring (128 KiB, including seekback). The body reader fills it on demand,
//! so PCM backpressure also stops network reads. S2 can supply concatenated
//! ADTS elementary streams through the same Read interface as a plain body.
//!
//! Output is 44.1 kHz stereo. The 32-tap, 128-phase Blackman-windowed sinc
//! preserves the 15 kHz FM passband. In the 96 to 44.1 kHz test, the 15 kHz
//! sine loses less than 0.75 dB and the 30 kHz alias is below -56 dB relative
//! to the input. HE-AAC retains the bandwidth and channel count of its LC core.

mod resample;
mod vorbis;
use resample::{Resampler, CHUNK};

use super::slot::SlotWorker;
use std::io::{self, Read};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;
use symphonia::core::audio::{ChannelLabel, Channels, Position};
use symphonia::core::codecs::audio::{well_known::*, AudioDecoder};
use symphonia::core::common::Limit;
use symphonia::core::errors::Error;
use symphonia::core::formats::{
    probe::{Hint, Probe, ProbeOptions},
    FormatReader, TrackType,
};
use symphonia::core::io::{
    MediaSource, MediaSourceStream, MediaSourceStreamOptions, ReadOnlySource,
};
use symphonia::core::meta::MetadataOptions;

pub type Stereo = [f32; 2];
pub const OUTPUT_RATE: u32 = 44_100;
const BYTE_RING: usize = 128 * 1024;
const READ_BUDGET: usize = 256 * 1024; // fresh bytes per probe or audio packet
const MAX_FRAMES: usize = 65_535; // maximum FLAC block

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Codec {
    Mp3,
    Aac,
    Vorbis,
    Flac,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct AudioInfo {
    pub codec: Codec,
    /// Measured decoder output. HE-AAC reports the LC core's actual rate and channels.
    pub sample_rate: u32,
    pub channels: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Failure {
    Connection,
    Input(io::ErrorKind),
    EndOfStream,
    Unsupported,
    InvalidAudio,
    Limit,
    DecoderPanic,
    Cancelled,
}

impl Failure {
    /// The connection manager owns the dead-URL table and transport backoff.
    pub fn bad_url_for(self) -> Option<Duration> {
        matches!(
            self,
            Self::Unsupported | Self::InvalidAudio | Self::Limit | Self::DecoderPanic
        )
        .then_some(Duration::from_secs(3600))
    }
}

impl std::fmt::Display for Failure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for Failure {}

impl From<io::Error> for Failure {
    fn from(e: io::Error) -> Self {
        e.get_ref()
            .and_then(|e| e.downcast_ref::<Failure>())
            .copied()
            .unwrap_or(Self::InvalidAudio)
    }
}

impl From<Error> for Failure {
    fn from(err: Error) -> Self {
        match err {
            Error::IoError(e) => Self::from(e),
            Error::Unsupported(_) => Self::Unsupported,
            Error::LimitError(_) => Self::Limit,
            _ => Self::InvalidAudio,
        }
    }
}

// Some format probes swallow I/O errors while trying other formats. Latch
// the first source failure independently so a timeout gets transport backoff.
#[derive(Default)]
struct ReadWindow {
    remaining: AtomicUsize,
    eof_seen: AtomicBool,
    failure: OnceLock<Failure>,
}

impl ReadWindow {
    fn input_error(&self, err: io::Error) -> Failure {
        if err.kind() == io::ErrorKind::UnexpectedEof && self.eof_seen.load(Relaxed) {
            Failure::EndOfStream
        } else {
            err.into()
        }
    }

    fn format_error(&self, err: Error) -> Failure {
        match err {
            Error::IoError(e) => self.input_error(e),
            e => e.into(),
        }
    }

    fn operation<T>(&self, f: impl FnOnce() -> Result<T, Failure>) -> Result<T, Failure> {
        self.remaining.store(READ_BUDGET, Relaxed);
        let result = catch_unwind(AssertUnwindSafe(f)).map_err(|_| Failure::DecoderPanic)?;
        match self.failure.get().copied() {
            // A page read ahead of the current packet may have hit EOF. Let
            // the demuxer return complete packets it already buffered.
            Some(Failure::EndOfStream) => result.map_err(|_| Failure::EndOfStream),
            Some(failure) => Err(failure),
            None => result,
        }
    }
}

struct Input<'a, R> {
    // MediaSource requires Sync. Only this thread accesses the reader,
    // through get_mut, so a Send-only HTTP body works without locking.
    source: Mutex<R>,
    window: &'a ReadWindow,
    worker: &'a SlotWorker,
}

impl<'a, R: Read> Input<'a, R> {
    fn new(source: R, window: &'a ReadWindow, worker: &'a SlotWorker) -> Self {
        Self {
            source: Mutex::new(source),
            window,
            worker,
        }
    }

    fn read_once(&mut self, buf: &mut [u8]) -> Result<usize, Failure> {
        if self.worker.cancelled() {
            return Err(Failure::Cancelled);
        }
        // Cap read-ahead even when the demuxer requests a large direct read.
        let size = self.window.remaining.load(Relaxed).min(buf.len()).min(4096);
        if size == 0 {
            return Err(Failure::Limit);
        }
        let result = self
            .source
            .get_mut()
            .unwrap_or_else(|e| e.into_inner())
            .read(&mut buf[..size]);
        if self.worker.cancelled() {
            return Err(Failure::Cancelled);
        }
        let n = result.map_err(|e| Failure::Input(e.kind()))?;
        if n == 0 {
            self.window.eof_seen.store(true, Relaxed);
        }
        if n > size {
            return Err(Failure::InvalidAudio);
        }
        self.window.remaining.fetch_sub(n, Relaxed);
        Ok(n)
    }
}

impl<R: Read> Read for Input<'_, R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        if let Some(e) = self.window.failure.get() {
            return Err(io::Error::other(*e));
        }
        self.read_once(buf).map_err(|e| {
            self.window.failure.get_or_init(|| e);
            io::Error::other(e)
        })
    }
}

struct Packets<'a> {
    window: &'a ReadWindow,
    format: Box<dyn FormatReader + 'a>,
    audio: TrackDecoder,
}

struct TrackDecoder {
    decoder: Box<dyn AudioDecoder>,
    track: u32,
    codec: Codec,
}

fn valid_rate(rate: u32) -> bool {
    (8000..=96_000).contains(&rate)
}
fn valid_channels(n: usize) -> bool {
    (1..=8).contains(&n)
}

impl<'a> Packets<'a> {
    fn open(input: Input<'a, impl Read + Send + 'a>) -> Result<Self, Failure> {
        // Ogg must start at a page boundary for the setup limits to apply.
        // MP3 and ADTS may begin mid-frame and need the byte-scanning probe.
        use symphonia::default::formats::{AdtsReader, FlacReader, MpaReader, OggReader};
        let mut input = input;
        let mut prefix = [0; 4];
        let window = input.window;
        input
            .read_exact(&mut prefix)
            .map_err(|e| window.input_error(e))?;
        let is_ogg = &prefix == b"OggS";
        let body = io::Cursor::new(prefix).chain(input);
        let source: Box<dyn MediaSource + 'a> = if is_ogg {
            Box::new(ReadOnlySource::new(vorbis::Pages::new(body, window)))
        } else {
            Box::new(ReadOnlySource::new(body))
        };
        let ring = MediaSourceStream::new(
            source,
            MediaSourceStreamOptions {
                buffer_len: BYTE_RING,
            },
        );
        let format: Box<dyn FormatReader + 'a> = if is_ogg {
            Box::new(
                OggReader::try_new(ring, Default::default()).map_err(|e| window.format_error(e))?,
            )
        } else {
            static PROBE: OnceLock<Probe> = OnceLock::new();
            let probe = PROBE.get_or_init(|| {
                let mut p = Probe::new_with_options(&ProbeOptions {
                    max_probe_depth: 64 * 1024,
                    ..Default::default()
                });
                p.register_format::<MpaReader>();
                p.register_format::<AdtsReader>();
                p.register_format::<FlacReader>();
                p
            });
            let metadata = MetadataOptions::default()
                .limit_tag_bytes(Limit::Maximum(0))
                .limit_visual_bytes(Limit::Maximum(0));
            probe
                .probe(&Hint::new(), ring, Default::default(), metadata)
                .map_err(|e| window.format_error(e))?
        };
        let audio = TrackDecoder::new(format.as_ref())?;
        Ok(Self {
            window,
            format,
            audio,
        })
    }

    fn next(&mut self, samples: &mut Vec<f32>) -> Result<Option<(AudioInfo, Mix)>, Failure> {
        // Bound work even on multiplexed streams with no selected audio.
        for _ in 0..1024 {
            let packet = match self.format.next_packet() {
                Ok(Some(p)) => p,
                Ok(None) => return Ok(None),
                // Chained Ogg starts a fresh logical track, often on a song
                // boundary. Keep queued PCM and replace all codec state.
                Err(Error::ResetRequired) => {
                    self.format.metadata().skip_to_latest();
                    self.audio = TrackDecoder::new(self.format.as_ref())?;
                    continue;
                }
                Err(e) => return Err(self.window.format_error(e)),
            };
            if packet.track_id != self.audio.track {
                continue;
            }
            if packet.data.len() > READ_BUDGET {
                return Err(Failure::Limit);
            }
            let buf = self
                .audio
                .decoder
                .decode(&packet)
                .map_err(|e| self.window.format_error(e))?;
            let spec = buf.spec();
            let channels = spec.channels().count();
            if !valid_rate(spec.rate())
                || !valid_channels(channels)
                || buf.frames() > MAX_FRAMES
                || buf.num_planes() != channels
            {
                return Err(Failure::Limit);
            }
            if buf.frames() == 0 {
                continue;
            }
            buf.copy_to_vec_interleaved(samples);
            let info = AudioInfo {
                codec: self.audio.codec,
                sample_rate: spec.rate(),
                channels,
            };
            return Ok(Some((info, Mix::new(spec.channels()))));
        }
        Err(Failure::Limit)
    }
}

impl TrackDecoder {
    fn new(format: &dyn FormatReader) -> Result<Self, Failure> {
        let track = format
            .default_track(TrackType::Audio)
            .ok_or(Failure::Unsupported)?;
        let params = track
            .codec_params
            .as_ref()
            .and_then(|p| p.audio())
            .ok_or(Failure::Unsupported)?;
        let codec = match params.codec {
            CODEC_ID_MP3 => Codec::Mp3,
            CODEC_ID_AAC => Codec::Aac,
            CODEC_ID_VORBIS => Codec::Vorbis,
            CODEC_ID_FLAC => Codec::Flac,
            _ => return Err(Failure::Unsupported),
        };
        if params.sample_rate.is_some_and(|r| !valid_rate(r))
            || params
                .channels
                .as_ref()
                .is_some_and(|c| !valid_channels(c.count()))
            || params
                .max_frames_per_packet
                .is_some_and(|n| n > MAX_FRAMES as u64)
            || params
                .extra_data
                .as_deref()
                .is_some_and(|b| b.len() > READ_BUDGET)
        {
            return Err(Failure::Limit);
        }
        if codec == Codec::Vorbis {
            vorbis::check_setup(params.extra_data.as_deref().ok_or(Failure::InvalidAudio)?)?;
        }
        let decoder =
            symphonia::default::get_codecs().make_audio_decoder(params, &Default::default())?;
        let track = track.id;
        Ok(Self {
            decoder,
            track,
            codec,
        })
    }
}

struct Mix([Stereo; 8]);

impl Mix {
    fn new(channels: &Channels) -> Self {
        let mut weights = [[0.0; 2]; 8];
        let n = channels.count();
        if n == 1 {
            weights[0] = [1.0; 2];
        } else if n == 2 {
            weights[0] = [1.0, 0.0];
            weights[1] = [0.0, 1.0];
        } else {
            // Preserve front left/right, fold centre/surround at -3 dB,
            // omit LFE. For unlabelled channels use the first stereo pair
            // and distribute the rest equally. Normalize for headroom.
            let mut sum = [0.0_f32; 2];
            for (i, w) in weights.iter_mut().take(n).enumerate() {
                let pos = match channels {
                    Channels::Positioned(p) => p.iter().nth(i),
                    Channels::Custom(labels) => match labels.get(i) {
                        Some(ChannelLabel::Positioned(p)) => Some(*p),
                        _ => None,
                    },
                    _ => None,
                };
                use std::f32::consts::FRAC_1_SQRT_2 as K;
                *w = match pos {
                    Some(Position::FRONT_LEFT) => [1.0, 0.0],
                    Some(Position::FRONT_RIGHT) => [0.0, 1.0],
                    Some(
                        Position::SIDE_LEFT | Position::REAR_LEFT | Position::FRONT_LEFT_CENTER,
                    ) => [K, 0.0],
                    Some(
                        Position::SIDE_RIGHT | Position::REAR_RIGHT | Position::FRONT_RIGHT_CENTER,
                    ) => [0.0, K],
                    Some(Position::LFE1 | Position::LFE2) => [0.0; 2],
                    None if i == 0 => [1.0, 0.0],
                    None if i == 1 => [0.0, 1.0],
                    _ => [K; 2],
                };
                sum[0] += w[0];
                sum[1] += w[1];
            }
            let headroom = sum[0].max(sum[1]).max(1.0);
            for w in &mut weights {
                w[0] /= headroom;
                w[1] /= headroom;
            }
        }
        Self(weights)
    }

    fn frame(&self, samples: &[f32]) -> Stereo {
        let clean = |s: f32| {
            if s.is_finite() {
                s.clamp(-1.0, 1.0)
            } else {
                0.0
            }
        };
        match samples {
            [m] => [clean(*m); 2],
            [l, r] => [clean(*l), clean(*r)],
            _ => {
                let mut out = [0.0; 2];
                for (&s, w) in samples.iter().zip(&self.0) {
                    let s = clean(s);
                    out[0] += s * w[0];
                    out[1] += s * w[1];
                }
                out
            }
        }
    }
}

pub(super) fn run(source: impl Read + Send, worker: &SlotWorker) -> Result<(), Failure> {
    let window = ReadWindow::default();
    let mut packets = window.operation(|| Packets::open(Input::new(source, &window, worker)))?;
    let mut samples = Vec::new();
    let mut resampler: Option<Resampler> = None;
    let mut correction = 1.0;
    let result = loop {
        worker.wait_for_space()?;
        let (info, mix) = match window.operation(|| packets.next(&mut samples)) {
            Ok(Some(packet)) => packet,
            Ok(None) => break Ok(()),
            Err(Failure::EndOfStream) => break Err(Failure::EndOfStream),
            Err(e) => return Err(e),
        };
        if resampler
            .as_ref()
            .is_some_and(|r| r.rate != info.sample_rate)
        {
            if let Some(mut old) = resampler.take() {
                worker.write(old.finish(correction))?;
            }
        }
        correction = worker.rate_correction(info)?;
        let r = resampler.get_or_insert_with(|| Resampler::new(info.sample_rate));
        let mut stereo = [[0.0; 2]; CHUNK];
        for chunk in samples.chunks(CHUNK * info.channels) {
            let frames = chunk.chunks_exact(info.channels);
            let n = frames.len();
            for (dst, src) in stereo.iter_mut().zip(frames) {
                *dst = mix.frame(src);
            }
            worker.write(r.process(&stereo[..n], correction))?;
        }
    };
    if let Some(mut r) = resampler {
        worker.write(r.finish(correction))?;
    }
    result
}

#[cfg(test)]
mod tests;

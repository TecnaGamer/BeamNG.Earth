//! Stateful 44.1 kHz receiver for the synth worker. Sum the audible slots at
//! their voice gains, then pass that stereo block to [`Receiver::process`].
//! One receiver carries its noise, envelopes and filter histories across blocks.

use crate::propagation::Service;
use crate::tuner::Reception;
use libm::{expf, powf, sinf};
use std::f32::consts::TAU;

const RATE: f32 = 44_100.0;
const ALERT_FRAMES: u32 = 3 * 44_100;

/// One snapshot, held until the next tuner tick. RF levels are linear in 0..1.
/// S9 already includes skywave fading and terrain losses in `q`.
#[derive(Clone, Copy, Debug)]
pub struct Controls {
    pub band: Service,
    pub present: bool,
    pub q: f32,
    pub stereo: f32,
    pub night: f32,
    pub het: f32,
    pub het_hz: f32,
    pub speed_mps: f32,
    /// Suppress the station and its background noise. A tuning burst can
    /// still play while S9 mutes voices during dial settling.
    pub muted: bool,
    pub burst: bool,
    /// A rising edge on WB starts the three-second 1050 Hz attention tone.
    pub alert: bool,
    /// Tone controls in dB, clamped to +/-12.
    pub bass_db: f32,
    pub treble_db: f32,
}

impl Default for Controls {
    fn default() -> Self {
        Self {
            band: Service::Fm,
            present: false,
            q: 0.0,
            stereo: 0.0,
            night: 0.0,
            het: 0.0,
            het_hz: 0.0,
            speed_mps: 0.0,
            muted: false,
            burst: false,
            alert: false,
            bass_db: 0.0,
            treble_db: 0.0,
        }
    }
}

impl From<&Reception> for Controls {
    fn from(rx: &Reception) -> Self {
        Self {
            band: rx.band.service(),
            present: rx.primary.is_some(),
            q: rx.q as f32,
            stereo: rx.stereo as f32,
            night: rx.night as f32,
            het: rx.het as f32,
            het_hz: f32::from(rx.het_hz),
            muted: rx.muted,
            burst: rx.burst,
            ..Self::default()
        }
    }
}

// Silence non-finite inputs and truncate inaudible tails before state can
// decay into the f32 subnormal range.
#[inline]
fn flush(x: f32) -> f32 {
    if x.abs() >= 1e-20 && x.is_finite() {
        x
    } else {
        0.0
    }
}

fn bounded(x: f32, min: f32, max: f32) -> f32 {
    flush(x).clamp(min, max)
}

struct Noise(u32);

impl Noise {
    fn unit(&mut self) -> f32 {
        // xorshift32. A nonzero state stays nonzero.
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        self.0 = x;
        (x >> 8) as f32 * (1.0 / 16_777_216.0)
    }

    fn sample(&mut self) -> f32 {
        (self.unit() - 0.5) * 3.464_101_6 // zero mean, unit variance
    }
}

fn pole(hz: f32) -> f32 {
    1.0 - expf(-TAU * hz / RATE)
}

#[derive(Default)]
struct LowPass(f32);

impl LowPass {
    fn step(&mut self, input: f32, alpha: f32) -> f32 {
        self.0 = flush(self.0 + alpha * (input - self.0));
        self.0
    }
}

// 8th-order Chebyshev I at 4500 Hz, 0.5 dB ripple. Bilinear transform
// prewarped at 44.1 kHz. Each row is (b0, -a1, -a2) with b1=2*b0,
// b2=b0 and unity DC gain. Low-Q sections first to limit internal peaks.
const AM_SECTIONS: [(f32, f32, f32); 4] = [
    (0.00840179028, 1.71430751, -0.747914666),
    (0.0339963201, 1.65171488, -0.787700157),
    (0.0701969041, 1.57750718, -0.858294796),
    (0.0978102289, 1.5579652, -0.949206117),
];

#[derive(Default)]
struct AmFilter([[f32; 2]; 4]);

impl AmFilter {
    fn step(&mut self, mut x: f32) -> f32 {
        for ([z1, z2], (b, a1, a2)) in self.0.iter_mut().zip(AM_SECTIONS) {
            let bx = b * x;
            x = flush(bx + *z1);
            *z1 = flush(2.0 * bx + a1 * x + *z2);
            *z2 = flush(bx + a2 * x);
        }
        x
    }
}

// Mid/side keeps the two FM channels identical at zero stereo, even with
// different earlier filter histories. AM and WB return a zero side channel.
struct Frame {
    mid: f32,
    side: f32,
    white: f32,
    station_gain: f32,
    burst_noise: f32,
}

struct Output {
    noise: Noise,
    tone_mid: LowPass,
    tone_side: LowPass,
    gain: f32,
    burst: f32,
}

impl Output {
    fn render(
        &mut self,
        frames: &mut [[f32; 2]],
        ctl: &Controls,
        mut demodulate: impl FnMut(Frame, &mut Noise) -> [f32; 2],
    ) {
        let crossover = pole(700.0);
        let bass = powf(10.0, bounded(ctl.bass_db, -12.0, 12.0) / 20.0);
        let treble = powf(10.0, bounded(ctl.treble_db, -12.0, 12.0) / 20.0);
        let tone = |input, filter: &mut LowPass| {
            let low = filter.step(input, crossover);
            input * treble + low * (bass - treble)
        };
        let width = if ctl.band == Service::Fm {
            bounded(ctl.stereo, 0.0, 1.0)
        } else {
            0.0
        };
        let gain = u8::from(!ctl.muted) as f32;
        let burst = u8::from(ctl.burst) as f32;
        for frame in frames {
            // A co-channel mix can sum two full-scale slots before the synth limiter.
            let [l, r] = frame.map(|s| bounded(s, -2.0, 2.0));
            // Linear 10 ms ramps reach exact silence at the end.
            self.gain += (gain - self.gain).clamp(-1.0 / 441.0, 1.0 / 441.0);
            self.burst += (burst - self.burst).clamp(-1.0 / 441.0, 1.0 / 441.0);
            let white = self.noise.sample();
            let input = Frame {
                mid: (l + r) * 0.5,
                side: (l - r) * 0.5,
                white,
                station_gain: self.gain * (1.0 - self.burst),
                burst_noise: white * (0.16 * self.burst),
            };
            let [mid, side] = demodulate(input, &mut self.noise);
            let mid = tone(mid, &mut self.tone_mid);
            let side = tone(side, &mut self.tone_side) * width;
            *frame = [flush(mid + side), flush(mid - side)];
        }
    }
}

fn signal_gain(present: bool, q: f32, scale: f32) -> f32 {
    if present {
        powf((q * scale).min(1.0), 0.8)
    } else {
        0.0
    }
}

#[derive(Default)]
struct Am {
    filter: AmFilter,
    high_cut: LowPass,
    crash: f32,
    until_event: u16,
    het_phase: f32,
}

impl Am {
    fn render(&mut self, frames: &mut [[f32; 2]], ctl: &Controls, output: &mut Output) {
        let q = bounded(ctl.q, 0.0, 1.0);
        let weak = 1.0 - q;
        let signal = signal_gain(ctl.present, q, 1.4);
        let night = bounded(ctl.night, 0.0, 1.0);
        let base_noise = if ctl.present {
            0.02 + 0.24 * powf(weak, 1.5)
        } else {
            0.05 + 0.10 * night
        };
        let pop_rate = 0.0008 + 0.004 * weak + 0.003 * night;
        let crash_rate = 0.001 * (1.0 + 3.0 * night) * (1.2 - q);
        let cut = pole(2200.0 + 2300.0 * q);
        let het = if ctl.present {
            0.05 * bounded(ctl.het, 0.0, 1.0)
        } else {
            0.0
        };
        let step = bounded(ctl.het_hz.abs(), 0.0, 5_000.0) / RATE;

        output.render(frames, ctl, |input, noise| {
            if self.until_event == 0 {
                self.until_event = 441;
                if noise.unit() < crash_rate {
                    self.crash = 0.6;
                }
            }
            self.until_event -= 1;
            let pop = if noise.unit() < pop_rate {
                3.0 * noise.sample()
            } else {
                0.0
            };
            let mut audio =
                input.mid * signal + base_noise * (input.white * (1.0 + self.crash) + pop);
            self.crash = flush(self.crash * 0.9995);
            if het > 0.0 && step > 0.0 {
                audio += het * sinf(TAU * self.het_phase);
                self.het_phase += step;
                if self.het_phase >= 1.0 {
                    self.het_phase -= 1.0;
                }
            }
            // Narrow weak reception further. All RF, including static and
            // dial noise, goes through the final AM channel filter.
            let low = self.high_cut.step(audio, cut);
            let mid = self
                .filter
                .step(input.station_gain * (q * audio + weak * low) + input.burst_noise);
            [mid, 0.0]
        });
    }
}

#[derive(Default)]
struct Fm {
    mid: LowPass,
    side: LowPass,
    wb_low: LowPass,
    wb_high: LowPass,
    dip: LowPass,
    dip_target: f32,
    until_event: u16,
    alert_frames: u32,
    alert_high: bool,
}

impl Fm {
    fn render(&mut self, frames: &mut [[f32; 2]], ctl: &Controls, output: &mut Output) {
        let q = bounded(ctl.q, 0.0, 1.0);
        let weak = 1.0 - q;
        let signal = signal_gain(ctl.present, q, 1.5);
        let base_hiss = if ctl.present {
            0.30 * powf(weak, 1.8)
        } else {
            0.09
        };
        let flutter = if ctl.present {
            powf(weak, 1.3) * bounded(ctl.speed_mps / 22.0, 0.0, 1.0)
        } else {
            0.0
        };
        let wb = ctl.band == Service::Wb;
        let cut = pole(if wb {
            2500.0 + 900.0 * q
        } else {
            2500.0 + 12500.0 * powf(q, 1.4)
        });
        let wb_floor = pole(280.0);
        let alert = wb && ctl.present && ctl.alert;
        if alert && !self.alert_high {
            self.alert_frames = ALERT_FRAMES;
        }
        self.alert_high = alert;

        output.render(frames, ctl, |input, noise| {
            // Pick a new multipath target every 10 ms. Hold a dip for up
            // to another 30 ms and glide to/from it to avoid clicks.
            if self.until_event == 0 {
                self.until_event = 441;
                self.dip_target = if noise.unit() < 0.1 * flutter {
                    self.until_event += (noise.unit() * 1323.0) as u16;
                    (0.35 + 0.65 * noise.unit()) * (0.3 + flutter).min(1.0)
                } else {
                    0.0
                };
            }
            self.until_event -= 1;
            let dip = self.dip.step(self.dip_target, 0.005);
            let gain = signal * (1.0 - 0.92 * dip);
            let hiss = base_hiss + 0.25 * dip * (1.0 - 0.5 * q);
            if wb {
                let mut voice = input.mid;
                if self.alert_frames > 0 {
                    // Exactly 42 samples per cycle at 44.1 kHz.
                    let phase = (ALERT_FRAMES - self.alert_frames) % 42;
                    voice = 0.35 * sinf(TAU * phase as f32 / 42.0);
                    self.alert_frames -= 1;
                }
                let x =
                    input.station_gain * (voice * gain + input.white * hiss) + input.burst_noise;
                let voice = x - self.wb_low.step(x, wb_floor);
                let voice = self.mid.step(voice, cut);
                [self.wb_high.step(voice, cut), 0.0]
            } else {
                let mid = self.mid.step(input.mid, cut) * gain + input.white * hiss;
                let side = self.side.step(input.side, cut) * gain + noise.sample() * hiss;
                [
                    input.station_gain * mid + input.burst_noise,
                    input.station_gain * side,
                ]
            }
        });
    }
}

/// All storage is inline. The supplied seed selects the receiver's local noise.
pub struct Receiver {
    band: Service,
    am: Am,
    fm: Fm,
    output: Output,
}

impl Receiver {
    pub fn new(seed: u32) -> Self {
        Self {
            band: Service::Fm,
            am: Am::default(),
            fm: Fm::default(),
            output: Output {
                noise: Noise(if seed == 0 { 0xa341_316c } else { seed }),
                tone_mid: LowPass::default(),
                tone_side: LowPass::default(),
                gain: 1.0,
                burst: 0.0,
            },
        }
    }

    /// Render in place, including on silent slot input. Timing is in samples,
    /// so splitting a block does not restart any filter, event or oscillator.
    /// Output can exceed unity before the synth's linked limiter.
    pub fn process(&mut self, frames: &mut [[f32; 2]], ctl: &Controls) {
        if frames.is_empty() {
            return;
        }
        if self.band != ctl.band {
            self.band = ctl.band;
            self.am = Am::default();
            self.fm = Fm::default();
            self.output.tone_mid = LowPass::default();
            self.output.tone_side = LowPass::default();
        }
        match self.band {
            Service::Am => self.am.render(frames, ctl, &mut self.output),
            Service::Fm | Service::Wb => self.fm.render(frames, ctl, &mut self.output),
        }
    }
}

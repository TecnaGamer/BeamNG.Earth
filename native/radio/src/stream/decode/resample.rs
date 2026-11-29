use super::{Stereo, OUTPUT_RATE};
use std::f64::consts::PI;

// 32-tap Blackman-windowed sinc, 128 fractional phases. Each phase has
// unit DC gain. The cutoff is 90% of the lower Nyquist frequency: optimized
// for the FM passband (15 kHz), with a gradual transition near Nyquist.
// Delay is 16 input frames; retain the window and fractional clock between
// packets and zero-pad that delay once at EOF.
const TAPS: usize = 32;
const PHASES: usize = 128;
pub(super) const CHUNK: usize = 256;

pub(super) struct Resampler {
    pub(super) rate: u32,
    kernels: Vec<[f32; TAPS]>,
    history: Vec<Stereo>,
    next: f64,
    output: Vec<Stereo>,
}

impl Resampler {
    pub(super) fn new(rate: u32) -> Self {
        let cutoff = 0.90 * (f64::from(OUTPUT_RATE) / f64::from(rate)).min(1.0);
        let kernels = (0..PHASES)
            .map(|phase| {
                let frac = phase as f64 / PHASES as f64;
                let mut row = [0.0; TAPS];
                for (i, w) in row.iter_mut().enumerate() {
                    let x = i as f64 - (TAPS / 2 - 1) as f64 - frac;
                    let window = 0.42
                        + 0.5 * libm::cos(2.0 * PI * x / TAPS as f64)
                        + 0.08 * libm::cos(4.0 * PI * x / TAPS as f64);
                    let sinc = if x == 0.0 {
                        cutoff
                    } else {
                        libm::sin(PI * cutoff * x) / (PI * x)
                    };
                    *w = (window * sinc) as f32;
                }
                let sum: f32 = row.iter().sum();
                row.iter_mut().for_each(|w| *w /= sum);
                row
            })
            .collect();
        let mut history = Vec::with_capacity(TAPS - 1 + CHUNK);
        history.resize(TAPS - 1, [0.0; 2]);
        Self {
            rate,
            kernels,
            history,
            next: (TAPS / 2) as f64,
            output: Vec::new(),
        }
    }

    // Advance the same fractional source clock for every output frame,
    // including while the slot controller changes the step between blocks.
    pub(super) fn schedule(&mut self, len: usize, correction: f64) -> (usize, f64, f64) {
        let step = f64::from(self.rate) / f64::from(OUTPUT_RATE) * correction;
        let start = self.next;
        let count = ((len as f64 - start) / step).ceil().max(0.0) as usize;
        self.next = (start + count as f64 * step - len as f64).max(0.0);
        (count, start, step)
    }

    pub(super) fn finish(&mut self, correction: f64) -> &[Stereo] {
        self.process(&[[0.0; 2]; TAPS / 2], correction)
    }

    pub(super) fn process(&mut self, input: &[Stereo], correction: f64) -> &[Stereo] {
        self.history.extend_from_slice(input);
        let (count, start, step) = self.schedule(input.len(), correction);
        self.output.clear();
        for i in 0..count {
            let x = start + i as f64 * step;
            let phase = (x.fract() * PHASES as f64) as usize;
            let mut frame = [0.0; 2];
            // Positions come exclusively from the validated clock and this
            // block's length; the history prefix supplies the other taps.
            for (s, &w) in self.history[x as usize..].iter().zip(&self.kernels[phase]) {
                frame[0] += s[0] * w;
                frame[1] += s[1] * w;
            }
            self.output.push(frame.map(|s| s.clamp(-1.0, 1.0)));
        }
        self.history.drain(..input.len());
        &self.output
    }
}

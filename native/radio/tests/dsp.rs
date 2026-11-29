#![forbid(unsafe_code)]

use libm::{cos, log10, sin};
use radio::dsp::{Controls, Receiver};
use radio::propagation::Service;
use std::f64::consts::TAU;

const RATE: usize = 44_100;

fn tuned(band: Service) -> Controls {
    Controls {
        band,
        present: true,
        q: 1.0,
        stereo: 1.0,
        ..Controls::default()
    }
}

fn wave(i: usize, hz: f64) -> f32 {
    sin(i as f64 * hz * TAU / RATE as f64) as f32
}

fn power(frames: &[[f32; 2]]) -> f64 {
    frames
        .iter()
        .map(|&[l, _]| f64::from(l) * f64::from(l))
        .sum::<f64>()
        / frames.len() as f64
}

// Project the measured output onto a single frequency, on an integer number of cycles.
fn amplitude(frames: &[[f32; 2]], hz: f64) -> f64 {
    let (mut re, mut im) = (0.0, 0.0);
    for (i, &[x, _]) in frames.iter().enumerate() {
        let phase = TAU * hz * i as f64 / RATE as f64;
        re += f64::from(x) * cos(phase);
        im += f64::from(x) * sin(phase);
    }
    2.0 * libm::hypot(re, im) / frames.len() as f64
}

fn tone_block(hz: f64) -> Vec<[f32; 2]> {
    (0..RATE / 10).map(|i| [0.5 * wave(i, hz); 2]).collect()
}

fn response(ctl: &Controls, hz: f64) -> f64 {
    let mut rx = Receiver::new(92);
    rx.process(&mut tone_block(hz), ctl); // settle the filters
    let mut block = tone_block(hz);
    rx.process(&mut block, ctl);
    amplitude(&block, hz)
}

#[test]
fn am_passband_and_stopband_edge() {
    let ctl = tuned(Service::Am);
    let reference = response(&ctl, 1000.0);
    assert!(reference > 0.45);
    assert!(response(&ctl, 4400.0) > 0.9 * reference);
    for hz in [6000.0, 6010.0, 6500.0, 8000.0, 15000.0, 21000.0] {
        let db = 20.0 * log10(response(&ctl, hz) / reference);
        assert!(db < -40.0, "{hz} Hz: {db} dB");
    }
}

struct InputNoise(u32);

impl InputNoise {
    fn sample(&mut self) -> f32 {
        self.0 = self.0.wrapping_mul(1664525).wrapping_add(1013904223);
        (self.0 >> 8) as f32 * (2.0 / 16777216.0) - 1.0
    }
}

#[test]
fn am_broadband_stopband_power_including_static() {
    let mut rx = Receiver::new(52);
    let mut input = InputNoise(15);
    let mut ctl = tuned(Service::Am);
    ctl.night = 1.0;
    const N: usize = 1024;
    for q in [1.0, 0.35, 0.0] {
        ctl.q = q;
        let mut block = [[0.0; 2]; N];
        for _ in 0..8 {
            block.fill_with(|| [input.sample(), input.sample()]);
            rx.process(&mut block, &ctl);
        }
        // Hann window the full receiver output. Sum bin energies across both bands.
        for (i, frame) in block.iter_mut().enumerate() {
            frame[0] *= (0.5 - 0.5 * cos(TAU * i as f64 / N as f64)) as f32;
        }
        let (mut pass, mut stop) = (0.0, 0.0);
        for bin in 1..=N / 2 {
            let hz = bin as f64 * RATE as f64 / N as f64;
            let amp = amplitude(&block, hz);
            let energy = amp * amp;
            if hz <= 4500.0 {
                pass += energy;
            }
            if hz >= 6000.0 {
                stop += energy;
            }
        }
        let db = 10.0 * log10(stop / pass);
        eprintln!("AM broadband stopband/passband q={q}: {db:.1} dB");
        assert!(db < -40.0 && pass > 0.0);
    }
}

#[test]
fn fm_zero_stereo_is_exactly_mono_with_stereo_history() {
    let mut rx = Receiver::new(1);
    let mut ctl = tuned(Service::Fm);
    ctl.bass_db = 8.0;
    ctl.q = 0.4;
    let mut block = [[0.9, -0.3]; 512];
    rx.process(&mut block, &ctl);
    assert!(block.iter().any(|[l, r]| l != r));
    ctl.stereo = 0.0;
    rx.process(&mut block, &ctl);
    assert!(block.iter().all(|[l, r]| l.to_bits() == r.to_bits()));
}

#[test]
fn fm_hiss_power_rises_as_quality_falls() {
    for stereo in [0.0, 0.5, 1.0] {
        let mut last = -1.0;
        for q in [1.0, 0.9, 0.75, 0.5, 0.25, 0.1, 0.0] {
            let mut rx = Receiver::new(0);
            let mut block = [[0.0; 2]; 2048];
            rx.process(
                &mut block,
                &Controls {
                    q,
                    stereo,
                    ..tuned(Service::Fm)
                },
            );
            let noise = power(&block);
            assert!(noise > last, "stereo={stereo} q={q} power={noise}");
            last = noise;
        }
    }
}

// Cancel the identical seeded interference in a silent companion render to
// measure just the station gain, including the receiver's moving fades.
#[test]
fn fm_soft_mute_high_cut_and_moving_dips() {
    let mut ctl = tuned(Service::Fm);
    ctl.q = 0.3;
    let strong = response(&tuned(Service::Fm), 12000.0) / response(&tuned(Service::Fm), 500.0);
    let weak = response(&ctl, 12000.0) / response(&ctl, 500.0);
    assert!(weak < 0.7 * strong);

    for speed_mps in [0.0, 22.0] {
        ctl.speed_mps = speed_mps;
        let mut station = Receiver::new(42);
        let mut background = Receiver::new(42);
        let (mut lowest, mut highest) = (1.0_f32, 0.0_f32);
        for _ in 0..100 {
            let mut carrier = [[1.0; 2]; 512];
            let mut noise = [[0.0; 2]; 512];
            station.process(&mut carrier, &ctl);
            background.process(&mut noise, &ctl);
            for ([x, _], [n, _]) in carrier[100..].iter().zip(&noise[100..]) {
                lowest = lowest.min(x - n);
                highest = highest.max(x - n);
            }
        }
        assert!(
            (0.50..0.55).contains(&highest),
            "weak station gain {highest}"
        );
        if speed_mps == 0.0 {
            assert!(highest - lowest < 1e-5);
        } else {
            assert!(lowest < highest * 0.7, "moving gain {lowest}..{highest}");
        }
    }
}

#[test]
fn seeded_replay_is_independent_of_block_boundaries() {
    let mut whole = Receiver::new(53);
    let mut split = Receiver::new(53);
    let mut other = Receiver::new(54);
    for band in [Service::Fm, Service::Am, Service::Wb] {
        let ctl = Controls {
            q: 0.25,
            speed_mps: 17.0,
            night: 1.0,
            het: 0.9,
            het_hz: 833.0,
            alert: true,
            treble_db: -3.0,
            ..tuned(band)
        };
        let mut a = [[0.3, -0.1]; 4096];
        let mut b = a;
        let mut c = a;
        whole.process(&mut a, &ctl);
        for chunk in b.chunks_mut(37) {
            split.process(chunk, &ctl);
        }
        other.process(&mut c, &ctl);
        assert_eq!(a, b);
        assert_ne!(a, c);
    }
}

#[test]
fn wb_voice_band_and_alert_duration() {
    let mut ctl = tuned(Service::Wb);
    let voice = response(&ctl, 1000.0);
    assert!(response(&ctl, 50.0) < voice * 0.25);
    assert!(response(&ctl, 10000.0) < voice * 0.2);
    ctl.alert = true;
    let mut rx = Receiver::new(9);
    let mut last = vec![[0.0; 2]; RATE / 10];
    for _ in 0..30 {
        last.fill([0.0; 2]);
        rx.process(&mut last, &ctl);
        assert!(amplitude(&last, 1050.0) > 0.25);
        assert!(last.iter().all(|[l, r]| l == r));
    }
    last.fill([0.0; 2]);
    rx.process(&mut last, &ctl);
    assert_eq!(power(&last[1500..]), 0.0, "held warning restarted");
}

#[test]
fn tone_controls_heterodyne_and_tuning_mute() {
    let fm = tuned(Service::Fm);
    for (bass_db, treble_db, hz) in [(6.0, 0.0, 50.0), (0.0, 6.0, 8000.0)] {
        let boosted = Controls {
            bass_db,
            treble_db,
            ..fm
        };
        assert!(response(&boosted, hz) > 1.8 * response(&fm, hz));
    }
    let mut rx = Receiver::new(9);
    let mut block = vec![[0.0; 2]; RATE / 10];
    let am = Controls {
        het: 1.0,
        het_hz: 730.0,
        ..tuned(Service::Am)
    };
    rx.process(&mut block, &am);
    assert!(amplitude(&block, 730.0) > 0.04);
    assert!(amplitude(&block, 710.0) < 0.005);
    let mut dial = Controls { muted: true, ..fm };
    block.fill([0.25; 2]);
    rx.process(&mut block, &dial);
    assert!(block[0][0] > 0.1);
    assert_eq!(power(&block[512..]), 0.0);
    dial.burst = true;
    rx.process(&mut block, &dial);
    assert!(power(&block[512..]) > 0.01);
}

#[test]
fn ten_minutes_of_stereo_noise_stay_finite_and_normal_or_zero() {
    let mut rx = Receiver::new(0);
    let mut noise = InputNoise(123);
    let mut block = [[0.0; 2]; 512];
    let mut done = 0;
    while done < 600 * RATE {
        let tick = done / (RATE / 4);
        let frames = (600 * RATE - done).min(block.len());
        let ctl = Controls {
            q: (tick % 17) as f32 / 16.0,
            stereo: (tick % 5) as f32 / 4.0,
            present: tick % 9 != 0,
            night: 0.9,
            speed_mps: 25.0,
            het: 0.9,
            het_hz: 811.0,
            burst: tick % 19 == 0,
            muted: tick % 13 == 0,
            alert: tick % 37 == 0,
            bass_db: 12.0,
            treble_db: -9.0,
            band: [Service::Fm, Service::Am, Service::Wb][tick % 3],
        };
        let active = &mut block[..frames];
        active.fill_with(|| [noise.sample(), noise.sample()]);
        rx.process(active, &ctl);
        assert!(active.iter().flatten().all(|&s| s.is_normal() || s == 0.0));
        done += frames;
    }
}

#[test]
fn two_audible_slots_keep_their_mix_headroom() {
    let mut rx = Receiver::new(1);
    let mut block = [[1.75, -1.25]; 512];
    rx.process(&mut block, &tuned(Service::Fm));
    let [l, r] = block[511];
    assert!((l - 1.75).abs() < 1e-5 && (r + 1.25).abs() < 1e-5);
}

#[test]
fn malformed_samples_controls_and_decaying_tails() {
    let mut rx = Receiver::new(77);
    for band in [Service::Am, Service::Fm, Service::Wb] {
        for x in [
            f32::NAN,
            f32::INFINITY,
            f32::NEG_INFINITY,
            f32::MAX,
            f32::from_bits(1),
        ] {
            let ctl = Controls {
                q: x,
                night: x,
                het: x,
                het_hz: x,
                speed_mps: x,
                bass_db: x,
                treble_db: x,
                stereo: x,
                ..tuned(band)
            };
            let mut block = [[x, -x]; 1024];
            rx.process(&mut block, &ctl);
            assert!(block.iter().flatten().all(|&s| s.is_normal() || s == 0.0));
        }
        let mut tail = [[0.0; 2]; 8192];
        rx.process(
            &mut tail,
            &Controls {
                muted: true,
                ..tuned(band)
            },
        );
        assert_eq!(tail[8191], [0.0; 2]);
    }
}

// glibc's counting allocator covers the default Rust system allocator. Run
// the same isolated test harness for each measurement so parallel tests and
// their allocations cannot enter the count. The extra Box checks sensitivity.
#[cfg(all(target_os = "linux", target_env = "gnu"))]
#[test]
fn processing_blocks_does_not_allocate() {
    use std::{env, hint::black_box, process::Command};

    const MODE: &str = "RADIO_DSP_ALLOC_PROBE";
    if let Ok(mode) = env::var(MODE) {
        let mut rx = Receiver::new(123);
        let mut block = [[0.25, -0.125]; 512];
        for band in [Service::Fm, Service::Am, Service::Wb] {
            for i in 0..64 {
                let ctl = Controls {
                    q: 0.4,
                    het: 0.5,
                    het_hz: 700.0,
                    night: 1.0,
                    speed_mps: 20.0,
                    burst: i % 4 == 0,
                    muted: i % 7 == 0,
                    alert: true,
                    bass_db: 1.0,
                    treble_db: -3.0,
                    ..tuned(band)
                };
                if mode != "0" {
                    rx.process(black_box(&mut block), black_box(&ctl));
                }
            }
        }
        if mode == "2" {
            black_box(Box::new(black_box([1u8; 128])));
        }
        return;
    }

    let calls = |mode| {
        let run = Command::new(env::current_exe().unwrap())
            .args([
                "--exact",
                "processing_blocks_does_not_allocate",
                "--test-threads=1",
            ])
            .env(MODE, mode)
            .env("LD_PRELOAD", "libmemusage.so")
            .env("MEMUSAGE_NO_TIMER", "1")
            .env_remove("MEMUSAGE_OUTPUT")
            .output()
            .unwrap();
        let summary = String::from_utf8_lossy(&run.stderr);
        assert!(run.status.success(), "{summary}");
        ["malloc|", "calloc|", "realloc|"]
            .iter()
            .map(|name| {
                let (_, after) = summary
                    .split_once(name)
                    .expect("glibc libmemusage allocation counts");
                let count = after
                    .trim_start_matches("\x1b[0m")
                    .split_whitespace()
                    .next()
                    .unwrap();
                count.parse::<usize>().unwrap()
            })
            .sum::<usize>()
    };
    let baseline = calls("0");
    let rendering = calls("1");
    assert_eq!(
        calls("2"),
        rendering + 1,
        "counting allocator missed the control allocation"
    );
    assert_eq!(rendering, baseline, "receiver allocated during rendering");
}

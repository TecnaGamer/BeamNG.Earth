use super::*;
use crate::stream::slot::{Slot, State, PREBUFFER_FRAMES};
use std::f64::consts::PI;

struct Fragments<'a>(&'a [u8]);
impl Read for Fragments<'_> {
    fn read(&mut self, dst: &mut [u8]) -> io::Result<usize> {
        let n = dst.len().min(17);
        self.0.read(&mut dst[..n])
    }
}

#[test]
fn four_codecs_through_live_ring_to_stereo_at_44100() {
    let tones: &[(&[u8], Codec, u32, usize)] = &[
        (
            include_bytes!("../../../tests/fixtures/tone.mp3"),
            Codec::Mp3,
            44100,
            1,
        ),
        (
            include_bytes!("../../../tests/fixtures/tone.aac"),
            Codec::Aac,
            22050,
            1,
        ),
        (
            include_bytes!("../../../tests/fixtures/tone.ogg"),
            Codec::Vorbis,
            48000,
            2,
        ),
        (
            include_bytes!("../../../tests/fixtures/tone.flac"),
            Codec::Flac,
            16000,
            1,
        ),
    ];
    for &(data, codec, sample_rate, channels) in tones {
        let mut slot = Slot::default();
        slot.connect()
            .run(Fragments(data))
            .unwrap_or_else(|e| panic!("{codec:?}: {e}"));
        let status = slot.status();
        assert_eq!(
            status.audio,
            Some(AudioInfo {
                codec,
                sample_rate,
                channels
            })
        );
        assert_eq!(status.state, State::Playing, "{codec:?}");
        let mut pcm = vec![[0.0; 2]; status.buffered_frames];
        assert_eq!(slot.pull(&mut pcm), pcm.len());
        assert!(
            (69_000..76_000).contains(&pcm.len()),
            "{codec:?} {}",
            pcm.len()
        );
        assert!(pcm.iter().flatten().all(|s| s.is_finite()));
        let tone = &pcm[8000..8000 + OUTPUT_RATE as usize];
        for ch in 0..2 {
            let cycles = tone
                .windows(2)
                .filter(|w| w[0][ch] < 0.0 && w[1][ch] >= 0.0)
                .count();
            let hz = if ch == 1 && channels == 2 { 880 } else { 440 };
            assert!(cycles.abs_diff(hz) <= 2, "{codec:?} ch {ch}: {cycles}");
            assert!(tone.iter().any(|s| s[ch] > 0.05));
        }
        if channels == 1 {
            assert!(pcm.iter().all(|s| s[0] == s[1]));
        }
    }
}

#[test]
fn limits_before_and_after_decode_and_multichannel_mix() {
    for rate in [0, 7999, 96001, u32::MAX] {
        assert!(!valid_rate(rate));
    }
    for rate in [8000, 44100, 96000] {
        assert!(valid_rate(rate));
    }
    assert!(valid_channels(8));
    assert!(!valid_channels(0));
    assert!(!valid_channels(9));
    let layout = symphonia::core::audio::layouts::CHANNEL_LAYOUT_5P1;
    let mix = Mix::new(&layout);
    let left = mix.frame(&[1.0, 0.0, 0.0, 0.0, 0.0, 0.0]);
    let centre = mix.frame(&[0.0, 0.0, 1.0, 0.0, 0.0, 0.0]);
    assert!(left[0] > centre[0] && centre[0] > 0.0);
    assert_eq!(left[1], 0.0);
    assert_eq!(centre[0], centre[1]);
    assert_eq!(mix.frame(&[0.0, 0.0, 0.0, 1.0, 0.0, 0.0]), [0.0; 2]);
    assert_eq!(mix.frame(&[f32::NAN, f32::INFINITY]), [0.0; 2]);
    assert!(mix.frame(&[1.0; 6]).iter().all(|s| (*s - 1.0).abs() < 1e-6));
}

#[test]
fn resampler_dc_passband_alias_rejection_and_chunk_continuity() {
    fn convert(hz: f64, chunk: usize) -> Vec<Stereo> {
        let mut r = Resampler::new(96_000);
        let input: Vec<_> = (0..9600)
            .map(|i| [libm::cos(2.0 * PI * hz * i as f64 / 96_000.0) as f32; 2])
            .collect();
        let mut out = Vec::new();
        for part in input.chunks(chunk) {
            out.extend_from_slice(r.process(part, 1.0));
        }
        out.extend_from_slice(r.finish(1.0));
        out
    }
    let dc = convert(0.0, 71);
    assert!(dc.len().abs_diff(4410) <= 1);
    assert!(dc[50..4300].iter().all(|s| (s[0] - 1.0).abs() < 2e-5));
    let pass = convert(15000.0, CHUNK);
    let small = convert(15000.0, 31);
    assert!(pass.len().abs_diff(small.len()) <= 1);
    // Fractional phase quantization costs at most 1/128 input sample.
    assert!(pass
        .iter()
        .zip(&small)
        .all(|(a, b)| (a[0] - b[0]).abs() < 0.009));
    let rms = |v: &[Stereo]| (v[50..4300].iter().map(|s| s[0] * s[0]).sum::<f32>() / 4250.0).sqrt();
    assert!(rms(&pass) > 0.65);
    assert!(rms(&convert(30000.0, 63)) < 0.001);
}

#[test]
fn one_hour_clock_error_both_directions() {
    // Real 1024-frame source packets and 512-frame mixer callbacks. Use
    // the production clock and controller, skipping only convolution and
    // copies of the 317 million stereo frames in the two simulations.
    for ppm in [-500.0, 500.0] {
        let mut r = Resampler::new(48_000);
        let mut fill = PREBUFFER_FRAMES;
        let mut source = 0.0;
        let mut peak = 0;
        for _ in 0..(3600 * OUTPUT_RATE as usize).div_ceil(512) {
            source += 512.0 * 48_000.0 / f64::from(OUTPUT_RATE) * (1.0 + ppm * 1e-6);
            fill -= 512;
            peak = peak.max(fill.abs_diff(PREBUFFER_FRAMES));
            while source >= 1024.0 {
                source -= 1024.0;
                let correction = super::super::slot::correction(fill);
                assert!((0.999..=1.001).contains(&correction));
                let (n, _, _) = r.schedule(1024, correction);
                fill += n;
                peak = peak.max(fill.abs_diff(PREBUFFER_FRAMES));
            }
        }
        eprintln!("source {ppm} ppm, peak error {peak} frames");
        assert!(peak <= OUTPUT_RATE as usize / 4);
    }
}

#[test]
fn failed_probe_input_error_and_panic_are_slot_local() {
    struct Broken(bool);
    impl Read for Broken {
        fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
            if self.0 {
                panic!("synthetic decoder input panic");
            }
            Err(io::ErrorKind::TimedOut.into())
        }
    }
    let mut slot = Slot::default();
    for (source, expected) in [
        (Broken(true), Failure::DecoderPanic),
        (Broken(false), Failure::Input(io::ErrorKind::TimedOut)),
    ] {
        assert_eq!(slot.connect().run(source), Err(expected));
        assert_eq!(slot.status().state, State::Failed(expected));
    }
    assert!(slot.connect().run(b"not audio".as_slice()).is_err());
    assert!(slot.connect().run(io::repeat(0)).is_err());
    assert!(slot
        .connect()
        .run(include_bytes!("../../../tests/fixtures/tone.aac").as_slice())
        .is_ok());
}

#[test]
#[ignore = "local R0 capture replay, set RADIO_R0_CAP_DIR"]
fn replay_r0_captures() {
    // Only numeric R0 capture files. Paths and classification stay local.
    let dir = std::path::PathBuf::from(
        std::env::var_os("RADIO_R0_CAP_DIR").expect("set RADIO_R0_CAP_DIR"),
    );
    let mut tested = 0;
    for id in 0..196 {
        for ext in ["bin", "es"] {
            let path = dir.join(format!("{id:03}.{ext}"));
            let file = match std::fs::File::open(path) {
                Ok(file) => file,
                Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                Err(e) => panic!("capture {id}: {e}"),
            };
            let mut slot = Slot::default();
            let worker = slot.connect();
            let window = ReadWindow::default();
            let source = file.take(256 * 1024);
            let mut frames = 0_u64;
            let mut audio = None;
            let result = window
                .operation(|| Packets::open(Input::new(source, &window, &worker)))
                .and_then(|mut packets| {
                    let mut samples = Vec::new();
                    while let Some((info, _)) = window.operation(|| packets.next(&mut samples))? {
                        frames += (samples.len() / info.channels) as u64;
                        audio = Some(info);
                    }
                    Ok(())
                });
            eprintln!(
                "r0 {id} {} {frames} {:?} {:?}",
                audio.map_or(0, |i| i.sample_rate),
                audio.map(|i| i.codec),
                result
            );
            tested += 1;
        }
    }
    assert!(tested > 0);
}

#[test]
fn out_of_range_adts_rate_is_rejected_during_open() {
    let mut data = include_bytes!("../../../tests/fixtures/tone.aac").to_vec();
    let mut frames = data.as_mut_slice();
    while !frames.is_empty() {
        let len = crate::stream::sniff::adts(frames).unwrap().len;
        let (header, rest) = frames.split_at_mut(len);
        // ADTS sampling-frequency index 12 is 7350 Hz.
        header[2] = (header[2] & 0xc3) | (12 << 2);
        frames = rest;
    }
    let mut slot = Slot::default();
    assert_eq!(slot.connect().run(data.as_slice()), Err(Failure::Limit));
    assert_eq!(slot.status().audio, None);
    assert_eq!(slot.status().buffered_frames, 0);
}

#[test]
fn ogg_chains_replace_decoder_and_bad_page_drops_slot() {
    let tone = include_bytes!("../../../tests/fixtures/tone.ogg");
    let chain = [tone.as_slice(), tone.as_slice()].concat();
    let mut slot = Slot::default();
    let worker = slot.connect();
    let window = ReadWindow::default();
    let mut packets = window
        .operation(|| Packets::open(Input::new(Fragments(&chain), &window, &worker)))
        .unwrap();
    let mut samples = Vec::new();
    let mut count = 0;
    while let Some((info, _)) = window.operation(|| packets.next(&mut samples)).unwrap() {
        count += samples.len() / info.channels;
    }
    assert_eq!(count, 2 * 76_800);

    let mut corrupt = tone.to_vec();
    *corrupt.last_mut().unwrap() ^= 1;
    assert_eq!(
        slot.connect().run(corrupt.as_slice()),
        Err(Failure::InvalidAudio)
    );
    assert_eq!(slot.status().state, State::Failed(Failure::InvalidAudio));
    assert_eq!(slot.status().buffered_frames, 0);
}

#[test]
fn byte_read_budget_stops_non_audio_input() {
    let mut slot = Slot::default();
    let worker = slot.connect();
    let window = ReadWindow::default();
    let mut input = Input::new(io::repeat(0), &window, &worker);
    let mut buf = [0; 8192];
    let mut count = 0;
    let result = window.operation(|| loop {
        count += input.read(&mut buf)?;
    });
    assert_eq!(result, Err::<(), _>(Failure::Limit));
    assert_eq!(count, READ_BUDGET);
}

#[test]
fn panic_during_packet_processing_discards_pcm() {
    struct PanicAfterTone(&'static [u8]);
    impl Read for PanicAfterTone {
        fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
            assert!(!self.0.is_empty(), "synthetic panic after audio packets");
            self.0.read(out)
        }
    }

    let mut slot = Slot::default();
    let tone = include_bytes!("../../../tests/fixtures/tone.mp3");
    assert_eq!(
        slot.connect().run(PanicAfterTone(tone)),
        Err(Failure::DecoderPanic)
    );
    let status = slot.status();
    assert_eq!(status.audio.unwrap().codec, Codec::Mp3);
    assert_eq!(status.state, State::Failed(Failure::DecoderPanic));
    assert_eq!(status.buffered_frames, 0);
}

#[test]
fn ogg_relay_headers_can_precede_a_late_live_page() {
    use symphonia::core::{checksum::Crc32, io::Monitor};
    let mut tone = include_bytes!("../../../tests/fixtures/tone.ogg").to_vec();
    let mut pages = tone.as_mut_slice();
    let mut index = 0;
    while !pages.is_empty() {
        let header_len = 27 + usize::from(pages[26]);
        let len = header_len
            + pages[27..header_len]
                .iter()
                .map(|&n| usize::from(n))
                .sum::<usize>();
        let (page, rest) = pages.split_at_mut(len);
        if index >= 2 {
            let seq = u32::from_le_bytes(page[18..22].try_into().unwrap()) + 10_000;
            page[18..22].copy_from_slice(&seq.to_le_bytes());
            page[22..26].fill(0);
            let mut crc = Crc32::new(0);
            crc.process_buf_bytes(page);
            page[22..26].copy_from_slice(&crc.crc().to_le_bytes());
        }
        pages = rest;
        index += 1;
    }
    let mut slot = Slot::default();
    assert_eq!(slot.connect().run(tone.as_slice()), Ok(()));
    assert_eq!(slot.status().state, State::Playing);
}

#[test]
fn review_mid_frame_eof_drains_playable_pcm() {
    let fixtures: &[(&str, &[u8])] = &[
        ("mp3", include_bytes!("../../../tests/fixtures/tone.mp3")),
        ("aac", include_bytes!("../../../tests/fixtures/tone.aac")),
        ("ogg", include_bytes!("../../../tests/fixtures/tone.ogg")),
        ("flac", include_bytes!("../../../tests/fixtures/tone.flac")),
    ];
    for &(name, data) in fixtures {
        for percent in [37, 51, 63, 77, 91] {
            let mut slot = Slot::default();
            let result = slot.connect().run(&data[..data.len() * percent / 100]);
            assert!(
                matches!(result, Ok(()) | Err(Failure::EndOfStream)),
                "{name} {percent}%: {result:?}"
            );
            let buffered = slot.status().buffered_frames;
            if buffered > 0 {
                assert_eq!(slot.status().state, State::Playing);
                assert_eq!(slot.pull(&mut vec![[0.0; 2]; buffered]), buffered);
            }
            assert_eq!(
                slot.status().state,
                State::Failed(Failure::EndOfStream),
                "{name} {percent}%"
            );
        }
    }
}

fn random(state: &mut u64) -> u64 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    *state
}

#[test]
fn review_resampler_fuzz_counts_and_bounds() {
    let mut state = 0x9e37_79b9_7f4a_7c15;
    for rate in [
        8000, 11025, 12000, 16000, 22050, 24000, 32000, 37800, 44056, 44100, 47250, 48000, 50000,
        64000, 88200, 96000, 8001, 95999,
    ] {
        let mut r = Resampler::new(rate);
        let (mut count, mut ideal) = (0, 0.0);
        for _ in 0..64 {
            let len = 1 + (random(&mut state) % 256) as usize;
            let correction = 0.999 + (random(&mut state) % 2001) as f64 * 1e-6;
            let input: Vec<_> = (0..len)
                .map(|_| {
                    if random(&mut state) & 1 == 0 {
                        [1.0, -1.0]
                    } else {
                        [-1.0, 1.0]
                    }
                })
                .collect();
            let frames = r.process(&input, correction);
            assert!(frames.iter().flatten().all(|s| (-1.0..=1.0).contains(s)));
            count += frames.len();
            ideal += len as f64 * f64::from(OUTPUT_RATE) / f64::from(rate) / correction;
        }
        count += r.finish(1.0).len();
        assert!((count as f64 - ideal).abs() < 3.0, "{rate}");
    }
}

#[test]
fn review_resampler_count_drift_table() {
    for fixed in [true, false] {
        let mut state = 0x9e37_79b9_7f4a_7c15;
        for rate in [8000, 22050, 44100, 48000, 96000] {
            let mut r = Resampler::new(rate);
            let (mut count, mut ideal) = (0, 0.0);
            for _ in 0..20_000 {
                let len = 1 + (random(&mut state) % 256) as usize;
                let correction = if fixed {
                    1.0
                } else {
                    0.999 + (random(&mut state) % 2001) as f64 * 1e-6
                };
                count += r.schedule(len, correction).0;
                ideal += len as f64 * f64::from(OUTPUT_RATE) / f64::from(rate) / correction;
            }
            count += r.finish(1.0).len();
            assert!(
                (count as f64 - ideal).abs() < 3.0,
                "{rate} {fixed}: {count} vs {ideal}"
            );
        }
    }
}

#[test]
fn mid_frame_eof_after_prebuffer_drains_the_complete_tone() {
    let tone = include_bytes!("../../../tests/fixtures/tone.aac");
    let mut clean = Slot::default();
    clean.connect().run(tone.as_slice()).unwrap();
    let frames = clean.status().buffered_frames;
    assert!(frames >= PREBUFFER_FRAMES);
    let mut expected = vec![[0.0; 2]; frames];
    assert_eq!(clean.pull(&mut expected), frames);

    let mut truncated = Slot::default();
    let body = tone.as_slice().chain(&tone[..12]);
    let result = truncated.connect().run(body);
    assert!(matches!(result, Ok(()) | Err(Failure::EndOfStream)));
    assert_eq!(truncated.status().buffered_frames, frames);
    let mut actual = vec![[0.0; 2]; frames];
    assert_eq!(truncated.pull(&mut actual), frames);
    assert_eq!(actual, expected);
    assert_eq!(
        truncated.status().state,
        State::Failed(Failure::EndOfStream)
    );
}

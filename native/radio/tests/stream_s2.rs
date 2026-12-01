//! S2 uses only synthetic playlists, metadata and packet bytes.
#![cfg(feature = "stream")]

use playlist::Format::{M3u, M3u8, Pls};
use radio::stream::{hls, icy, playlist, sniff, ts};
use std::time::Duration;

#[test]
fn playlist_candidates_keep_their_original_meaning() {
    let pls = b"\xef\xbb\xbf[playlist]\r\nTitle1=Test\r\nfILe2=https://example.com/next?q=a=b\r\nFile1=file:///local\r\nFile1=duplicate\r\nFile0=bad\r\nFile=bad\r\nFile3=\r\nNumberOfEntries=9999";
    assert_eq!(
        playlist::parse(pls, Pls, 0).unwrap(),
        ["file:///local", "https://example.com/next?q=a=b"]
    );
    let m3u = b"#EXTM3U\n#EXTINF:0,Untrusted\n\\\\host\\share\\x\nhttp://10.0.0.1/s\nhttps://example.com/s\n../relative\n";
    for fmt in [M3u, M3u8] {
        assert_eq!(
            playlist::parse(m3u, fmt, 1).unwrap(),
            [
                r"\\host\share\x",
                "http://10.0.0.1/s",
                "https://example.com/s",
                "../relative"
            ]
        );
        assert_eq!(
            playlist::parse(b"first\nsecond\n", fmt, 2).unwrap(),
            ["first", "second"]
        );
    }
}

#[test]
fn playlist_entry_depth_line_and_body_caps() {
    use playlist::Error::*;
    let many = (1..=65)
        .map(|n| format!("File{n}=s{n}\n"))
        .collect::<String>();
    let entries = playlist::parse(many.as_bytes(), Pls, 0).unwrap();
    assert_eq!(entries.len(), 64);
    assert_eq!(entries.last().unwrap(), "s64");
    assert_eq!(
        playlist::parse("s\n".repeat(65).as_bytes(), M3u, 0)
            .unwrap()
            .len(),
        64
    );
    for fmt in [M3u, M3u8, Pls] {
        assert_eq!(playlist::parse(b"nested", fmt, 3), Err(TooDeep));
        assert_eq!(playlist::parse(&[0xff], fmt, 0), Err(InvalidUtf8));
        assert!(playlist::parse(&vec![b's'; 4096], fmt, 0).is_ok());
        assert_eq!(playlist::parse(&vec![b's'; 4097], fmt, 0), Err(LineTooLong));
        let cap = if fmt == M3u8 { 256 * 1024 } else { 64 * 1024 };
        assert!(playlist::parse(&vec![b'\n'; cap], fmt, 0).is_ok());
        assert_eq!(
            playlist::parse(&vec![b'\n'; cap + 1], fmt, 0),
            Err(BodyTooLarge)
        );
    }
    let late_key = format!("{}#EXT-X-KEY:METHOD=AES-128", "plain\n".repeat(65));
    assert_eq!(
        playlist::parse(late_key.as_bytes(), M3u8, 0),
        Err(RequiresHlsParser)
    );
}

fn media(body: &str) -> hls::Media {
    let hls::Playlist::Media(m) = hls::parse(body.as_bytes(), 0).unwrap() else {
        panic!("expected media")
    };
    m
}

fn master(body: &str) -> hls::Master {
    let hls::Playlist::Master(m) = hls::parse(body.as_bytes(), 0).unwrap() else {
        panic!("expected master")
    };
    m
}

#[test]
fn hls_variant_ranking_and_separate_audio_group() {
    let m = master(
        "#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=96000,CODECS=\"avc1.42e01e,mp4a.40.2\"
video
#EXT-X-STREAM-INF:BANDWIDTH=96000,CODECS=\"opus\"
opus
#EXT-X-STREAM-INF:BANDWIDTH=32000,CODECS=\"mp4a.40.29\"
low
#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS=\"mp4a.40.2\"
high
#EXT-X-STREAM-INF:BANDWIDTH=64000,CODECS=\"mp4a.40.5\"
middle",
    );
    assert_eq!(m.choose(48000), Some("middle"));
    assert_eq!(m.choose(24000), Some("low"));
    assert_eq!(m.choose(256000), Some("high"));
    assert!(!m.variants[0].audio_only);
    let m = master(
        "#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=600000,AUDIO=\"g\",CODECS=\"avc1.42e01e,mp4a.40.5\"
video
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"g\",NAME=\"a\",URI=\"other\"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"g\",NAME=\"b\",DEFAULT=YES,URI=\"../stream?a=1,2\"",
    );
    assert_eq!(m.choose(48000), Some("../stream?a=1,2"));
}

#[test]
fn hls_live_edge_refresh_gaps_discontinuity_and_endlist() {
    use hls::Next::*;
    let live = media("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:7\n#EXT-X-TARGETDURATION:6\n#EXTINF:5.5,\na\n#EXTINF:6,\nb\n#EXTINF:6,\nc\n#EXT-X-DISCONTINUITY\n#EXTINF:6,\nd\n#EXTINF:6,\ne");
    assert_eq!(
        (
            live.media_sequence,
            live.target_duration,
            live.segments[0].duration
        ),
        (7, Duration::from_secs(6), Duration::from_millis(5500))
    );
    let c = &live.segments[2];
    assert_eq!(
        live.next(None),
        Play {
            segment: c,
            missed: 0,
            reset_decoder: false
        }
    );
    assert_eq!(
        live.next(Some(c)),
        Play {
            segment: &live.segments[3],
            missed: 0,
            reset_decoder: true
        }
    );
    assert_eq!(live.next(Some(&live.segments[4])), Reload);
    let done = media("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:12\n#EXT-X-DISCONTINUITY-SEQUENCE:2\n#EXT-X-TARGETDURATION:2\n#EXT-X-GAP\n#EXTINF:2,\nmissing\n#EXTINF:2,\nhttp://10.0.0.1/a\n#EXT-X-ENDLIST");
    assert_eq!(done.segments[1].uri, "http://10.0.0.1/a");
    assert_eq!(
        done.next(Some(c)),
        Play {
            segment: &done.segments[1],
            missed: 3,
            reset_decoder: true
        }
    );
    assert_eq!(done.next(Some(&done.segments[1])), End);
    let vod = media("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\na\n#EXTINF:1,\nb\n#EXTINF:1,\nc\n#EXTINF:1,\nd\n#EXT-X-ENDLIST");
    assert_eq!(
        vod.next(None),
        Play {
            segment: &vod.segments[0],
            missed: 0,
            reset_decoder: false
        }
    );
}

#[test]
fn hls_sequence_reset_resumes_at_the_live_edge_and_resets_once() {
    let old = media("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:100\n#EXTINF:1,\nz");
    let fresh = media("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\na\n#EXTINF:1,\nb\n#EXT-X-GAP\n#EXTINF:1,\nc\n#EXTINF:1,\nd\n#EXTINF:1,\ne");
    let resumed = &fresh.segments[3]; // The first of the last three was marked as a gap.
    assert_eq!(
        fresh.next(old.segments.last()),
        hls::Next::Play {
            segment: resumed,
            missed: 0,
            reset_decoder: true,
        }
    );
    assert_eq!(
        fresh.next(Some(resumed)),
        hls::Next::Play {
            segment: &fresh.segments[4],
            missed: 0,
            reset_decoder: false,
        }
    );
    assert_eq!(fresh.next(fresh.segments.last()), hls::Next::Reload);
}

#[test]
fn hls_durations_have_a_sixty_second_ceiling() {
    let m = media("#EXTM3U\n#EXT-X-TARGETDURATION:60\n#EXTINF:60.0,\na");
    assert_eq!(m.target_duration, Duration::from_secs(60));
    assert_eq!(m.segments[0].duration, Duration::from_secs(60));
    for target in ["61", "4294967295", "18446744073709551616"] {
        let body = format!("#EXTM3U\n#EXT-X-TARGETDURATION:{target}\n#EXTINF:1,\na");
        assert_eq!(
            hls::parse(body.as_bytes(), 0),
            Err(hls::Error::Malformed("target duration"))
        );
    }
    for seconds in ["60.000000001", "1e100", "inf", "-1"] {
        let body = format!("#EXTM3U\n#EXT-X-TARGETDURATION:60\n#EXTINF:{seconds},\na");
        assert_eq!(
            hls::parse(body.as_bytes(), 0),
            Err(hls::Error::Malformed("segment duration"))
        );
    }
}

#[test]
fn hls_refuses_unsupported_tags_even_after_sixty_four_entries() {
    let body = format!(
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n{}",
        "#EXTINF:4,\na\n".repeat(65)
    );
    let live = media(&body);
    assert_eq!(live.segments.len(), 64);
    let hls::Next::Play { segment, .. } = live.next(None) else {
        panic!("expected live edge")
    };
    assert_eq!(segment.sequence, 62); // Third from the end of all 65.
    let ended = media(&format!("{body}#EXT-X-ENDLIST"));
    assert_eq!(ended.segments.len(), 64);
    assert_eq!(ended.segments.last().unwrap().sequence, 63);
    assert_eq!(ended.next(live.segments.last()), hls::Next::End);
    for (tag, err) in [
        (
            "#EXT-X-KEY:METHOD=AES-128,URI=\"local\"",
            hls::Error::Encrypted,
        ),
        (
            "#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES",
            hls::Error::Encrypted,
        ),
        ("#EXT-X-BYTERANGE:250@0", hls::Error::ByteRange),
        (
            "#EXT-X-PART:DURATION=1,URI=\"a\",BYTERANGE=\"128@0\"",
            hls::Error::ByteRange,
        ),
        (
            "#EXT-X-PRELOAD-HINT:TYPE=PART,URI=\"a\",BYTERANGE-START=0",
            hls::Error::ByteRange,
        ),
        ("#EXT-X-MAP:URI=\"init.mp4\"", hls::Error::InitializationMap),
    ] {
        assert_eq!(hls::parse(format!("{body}{tag}").as_bytes(), 0), Err(err));
    }
    assert!(hls::parse(format!("{body}#EXT-X-KEY:METHOD=NONE").as_bytes(), 0).is_ok());
    assert_eq!(
        hls::parse(body.as_bytes(), 3),
        Err(hls::Error::Playlist(playlist::Error::TooDeep))
    );
}

#[test]
fn hls_refuses_malformed_attributes_durations_and_sequence_overflow() {
    for body in [
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=12,CODECS=\"open\na",
        "#EXTM3U\n#EXT-X-KEY:METHOD=NONE,METHOD=AES-128",
        "#EXTM3U\n#EXT-X-TARGETDURATION:0",
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:NaN,\na",
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=12",
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-STREAM-INF:BANDWIDTH=12\na",
    ] {
        assert!(hls::parse(body.as_bytes(), 0).is_err());
    }
    let max = format!(
        "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{}\n#EXTINF:1,\na",
        u64::MAX
    );
    let m = media(&max);
    assert_eq!(m.next(Some(&m.segments[0])), hls::Next::Reload);
    assert_eq!(
        hls::parse(format!("{max}\n#EXTINF:1,\nb").as_bytes(), 0),
        Err(hls::Error::SequenceOverflow)
    );
}

fn adts_frame(len: usize, rate_index: u8) -> Vec<u8> {
    let mut data = vec![
        0xff,
        0xf1,
        0x40 | (rate_index << 2),
        0x80 | (len >> 11) as u8,
        (len >> 3) as u8,
        ((len & 7) << 5) as u8 | 0x1f,
        0xfc,
    ];
    data.extend((7..len).map(|i| i as u8));
    data
}

#[test]
fn sniff_audio_signatures_and_validated_midframe_sync() {
    use sniff::{sniff, Format::*};
    assert_eq!(sniff(b"ID3"), Mp3);
    // The 65536-byte tag alone exhausts the probe budget.
    assert_eq!(sniff(b"ID3\x03\x00\x00\x00\x04\x00\x00"), Id3Only);
    let mp3 = [0xff, 0xfb, 0x90, 0x64]; // 128 kbps at 44.1 kHz, 417 bytes
    assert_eq!(sniff(&mp3), Mp3);
    let mut joined = vec![0xbb, 0xff, 0xfb, 0x90, 0x64];
    assert_eq!(sniff(&joined), Unknown);
    joined.resize(418, 0x77);
    joined.extend(mp3);
    assert_eq!(sniff(&joined), Mp3);
    assert_eq!(sniff(&adts_frame(20, 4)), AacLc);
    assert_eq!(sniff(&adts_frame(20, 7)), HeAac);
    assert_eq!(sniff(&adts_frame(20, 15)), Unknown);
    let frame = adts_frame(111, 3);
    assert_eq!(
        sniff(&[b"noise".as_slice(), &frame, &frame].concat()),
        AacLc
    );
    assert_eq!(
        sniff(&[b"ID3\x04\x00\x00\x00\x00\x00\x01!".as_slice(), &frame].concat()),
        AacLc
    );
    assert_eq!(sniff(&[0x56, 0xe0, 0x0a]), Latm);
}

#[test]
fn sniff_containers_text_and_unknown() {
    use sniff::{sniff, Format::*};
    for (magic, fmt) in [
        (b"OpusHead".as_slice(), OggOpus),
        (b"\x01vorbis", OggVorbis),
        (b"\x7fFLAC", OggFlac),
    ] {
        let mut ogg = b"OggS\x00\x02".to_vec();
        ogg.resize(26, 0);
        ogg.extend([1, magic.len() as u8]);
        ogg.extend(magic);
        assert_eq!(sniff(&ogg), fmt);
        ogg[27] = 1; // marker spans packets, not a codec signature
        assert_eq!(sniff(&ogg), Unknown);
    }
    for (bytes, fmt) in [
        (b"fLaC".as_slice(), Flac),
        (b"\xef\xbb\xbf#EXTM3U\r\n#EXT-X-TARGETDURATION:2", Hls),
        (b"#EXTM3U\n#EXTINF:0,title\nurl", M3u),
        (b"[playlist]", Pls),
        (b" \r\n<HTML><head>", Html),
        (b"<!DOCTYPE HTML>", Html),
        (b"junk", Unknown),
        (b"", Unknown),
    ] {
        assert_eq!(sniff(bytes), fmt);
    }
    let mut ts = [0u8; 376];
    ts[0] = 0x47;
    ts[3] = 0x10;
    ts[188] = 0x47;
    ts[191] = 0x10;
    assert_eq!(sniff(&ts), MpegTs);
}

#[test]
fn aac_config_reads_lc_explicit_sbr_ps_and_sync_extension() {
    use sniff::{audio_specific_config as asc, Format::*};
    assert_eq!(asc(&[0x12, 0x10]), Some(AacLc));
    assert_eq!(asc(&[0x2b, 0x92, 0x08, 0x00]), Some(HeAac));
    assert_eq!(asc(&[0xeb, 0x92, 0x08, 0x00]), Some(HeAac));
    assert_eq!(asc(&[0x13, 0x90, 0x56, 0xe5, 0xa0]), Some(HeAac));
    assert_eq!(asc(&[0x13, 0x90, 0x56, 0xe5, 0x00]), Some(AacLc));
    for bytes in [b"".as_slice(), &[0x12], &[0x2b, 0x92], &[0xff, 0xff]] {
        assert_eq!(asc(bytes), None);
    }
}

#[test]
fn icy_arbitrary_chunk_boundaries_preserve_audio_and_title_events() {
    let title = b"StreamUrl='a;b';StreamTitle='DJ\'s; set';";
    let mut wire = b"abc".to_vec();
    wire.push(3);
    wire.extend(title);
    wire.resize(4 + 48, 0);
    wire.extend(b"def\x00ghi\x01StreamTitle='';\0jk");
    for width in 1..=wire.len() {
        let mut parser = icy::Icy::new(3).unwrap();
        let (mut audio, mut titles) = (Vec::new(), Vec::new());
        for chunk in wire.chunks(width) {
            assert!(parser.events(&[]).next().is_none());
            for event in parser.events(chunk) {
                match event {
                    icy::Event::Audio(part) => audio.extend_from_slice(part),
                    icy::Event::Title(t) => titles.push(t),
                }
            }
        }
        assert_eq!(audio, b"abcdefghijk");
        assert_eq!(titles, ["DJ's; set", ""]);
        assert_eq!(parser.finish(), Ok(()));
    }
}

#[test]
fn icy_limits_cleaning_and_truncation() {
    assert!(icy::Icy::new(0).is_err());
    assert!(icy::Icy::new(65536).is_ok());
    assert!(icy::Icy::new(65537).is_err());
    assert_eq!(
        icy::parse_title(&vec![1; 4081]),
        Err(icy::Error::BlockTooLarge)
    );
    assert_eq!(
        icy::parse_title(b"StreamUrl='x;StreamTitle=y';\0StreamTitle='ignored';").unwrap(),
        None
    );
    assert_eq!(
        icy::parse_title(b"StreamTitle='unterminated").unwrap(),
        None
    );
    assert_eq!(
        icy::parse_title(b"StreamTitle='a\n\x1b\xe2\x80\xae\xffb'")
            .unwrap()
            .as_deref(),
        Some("a \u{fffd}b")
    );
    let s = format!("StreamTitle='{}';", "é".repeat(150));
    assert_eq!(
        icy::parse_title(s.as_bytes()).unwrap().unwrap(),
        "é".repeat(64)
    );
    let mut p = icy::Icy::new(1).unwrap();
    assert_eq!(p.events(b"a\xff").count(), 1);
    assert_eq!(p.finish(), Err(icy::Error::TruncatedBlock));
    assert_eq!(p.events(&[0; 4080]).count(), 0);
    assert!(p.finish().is_ok());
}

#[test]
fn icy_titles_strip_format_characters_and_cap_nfc_text_in_bytes() {
    for (value, expected) in [
        (
            "A\u{E0041}\u{E0042}B\u{FFF9}C\u{180E}D".to_owned(),
            "ABCD".to_owned(),
        ),
        ("例".repeat(200), "例".repeat(42)),
        (
            format!("{}e\u{301}x", "例".repeat(42)),
            format!("{}é", "例".repeat(42)),
        ),
    ] {
        let field = format!("StreamTitle='{value}';");
        assert_eq!(icy::parse_title(field.as_bytes()).unwrap(), Some(expected));
    }
}

// Program 3 uses PMT PID 0x123. The PAT also lists a network PID. The PMT
// has a private program descriptor, H.264 on PID 0x124, then ADTS on 0x134
// with its own descriptor. Both sections end in a fixed MPEG-2 CRC.
const PAT: &[u8] = &[
    0x00, 0xb0, 0x11, 0x00, 0x01, 0xc1, 0x00, 0x00, 0x00, 0x00, 0xe0, 0x10, 0x00, 0x03, 0xe1, 0x23,
    0x08, 0x77, 0xad, 0xa1,
];
const PMT: &[u8] = &[
    0x02, 0xb0, 0x1e, 0x00, 0x03, 0xc1, 0x00, 0x00, 0xe1, 0x34, 0xf0, 0x03, 0x80, 0x01, 0x01, 0x1b,
    0xe1, 0x24, 0xf0, 0x00, 0x0f, 0xe1, 0x34, 0xf0, 0x04, 0x80, 0x02, 0x01, 0x02, 0x61, 0x31, 0x3f,
    0x97,
];
const AUDIO: u16 = 0x134;

fn packet(pid: u16, cc: u8, start: bool, payload: &[u8]) -> [u8; 188] {
    let mut b = [0xff; 188];
    b[0] = 0x47;
    b[1] = (pid >> 8) as u8 | if start { 0x40 } else { 0 };
    b[2] = pid as u8;
    b[3] = cc
        | if payload.is_empty() {
            0x20
        } else if payload.len() == 184 {
            0x10
        } else {
            0x30
        };
    let offset = 188 - payload.len();
    if offset > 4 {
        b[4] = (offset - 5) as u8;
    }
    if offset > 5 {
        b[5] = 0;
    }
    b[offset..].copy_from_slice(payload);
    b
}

fn tables() -> Vec<u8> {
    let mut bytes = Vec::new();
    // Finish the first PAT via a second packet's pointer. Another complete
    // copy and stuffing follow the pointer in the same payload.
    bytes.extend(packet(0, 4, true, &[&[0][..], &PAT[..5]].concat()));
    bytes.extend(packet(
        0,
        5,
        true,
        &[&[15][..], &PAT[5..], PAT, &[0xff, 0xff]].concat(),
    ));
    bytes.extend(packet(
        0x123,
        7,
        true,
        &[&[1, 0xff][..], &PMT[..1]].concat(),
    ));
    bytes.extend(packet(0x123, 8, false, &PMT[1..]));
    bytes
}

fn pes(payload: &[u8]) -> Vec<u8> {
    let size = (payload.len() + 8) as u16;
    let mut p = vec![
        0,
        0,
        1,
        0xc0,
        (size >> 8) as u8,
        size as u8,
        0x80,
        0x80,
        5,
        0x21,
        0,
        1,
        0,
        1,
    ];
    p.extend(payload);
    p
}

#[test]
fn ts_byte_exact_frames_cross_packets_and_pes() {
    let mut frames = adts_frame(410, 4);
    // Include a protected frame. Its CRC and payload must be retained verbatim.
    let mut protected = adts_frame(90, 4);
    protected[1] &= !1;
    frames.extend(protected);
    let mut segment = tables();
    let first = pes(&frames[..240]);
    let second = pes(&frames[240..]);
    segment.extend(packet(AUDIO, 14, true, &first[..4])); // even the PES header is split
    let full_packet = packet(AUDIO, 15, false, &first[4..188]);
    segment.extend(full_packet);
    segment.extend(full_packet); // exact retransmit
    segment.extend(packet(AUDIO, 15, false, &[])); // adaptation only, counter stays put
    segment.extend(packet(0x124, 3, true, &[0xff; 184])); // ignore video
    segment.extend(packet(AUDIO, 0, false, &first[188..]));
    segment.extend(packet(AUDIO, 1, true, &second[..184]));
    segment.extend(packet(AUDIO, 2, false, &second[184..]));
    assert_eq!(ts::demux_adts(&segment), Ok(frames));
}

#[test]
fn ts_continuity_failure_and_signalled_reset() {
    let frame = adts_frame(32, 7);
    let bytes = pes(&frame);
    let mut segment = tables();
    segment.extend(packet(AUDIO, 10, true, &bytes));
    for bad_cc in [10, 12] {
        let mut bad = segment.clone();
        let mut different = bytes.clone();
        *different.last_mut().unwrap() = 0xab;
        bad.extend(packet(AUDIO, bad_cc, true, &different));
        assert_eq!(
            ts::demux_adts(&bad),
            Err(ts::Error::Continuity { pid: AUDIO })
        );
    }
    let mut reset = packet(AUDIO, 3, false, &[]);
    reset[5] = 0x80; // signalled discontinuity in an adaptation-only packet
    segment.extend(reset);
    segment.extend(packet(AUDIO, 4, true, &bytes));
    assert_eq!(ts::demux_adts(&segment), Ok(frame.repeat(2)));
    let mut broken = tables();
    broken.extend(packet(AUDIO, 10, true, &pes(&frame[..10])));
    broken.extend(reset);
    broken.extend(packet(AUDIO, 4, true, &pes(&frame[10..])));
    assert_eq!(ts::demux_adts(&broken), Err(ts::Error::InvalidAdts));
}

#[test]
fn ts_malformed_packets_tables_pes_and_frames() {
    use ts::Error::*;
    assert_eq!(ts::demux_adts(&[0x47; 187]), Err(InvalidPacket));
    assert_eq!(
        ts::demux_adts(&vec![0; ts::MAX_SEGMENT_BYTES + 1]),
        Err(SegmentTooLarge)
    );
    let mut b = packet(0, 0, true, &[0, 0]);
    b[4] = 184;
    assert_eq!(ts::demux_adts(&b), Err(InvalidPacket));
    b[1] |= 0x80;
    assert_eq!(ts::demux_adts(&b), Err(TransportError));
    assert_eq!(
        ts::demux_adts(&packet(0, 0, true, &[255])),
        Err(InvalidSection)
    );
    let mut bad_pat = [b"\0".as_slice(), PAT].concat();
    *bad_pat.last_mut().unwrap() ^= 1;
    assert_eq!(
        ts::demux_adts(&packet(0, 0, true, &bad_pat)),
        Err(SectionCrc)
    );
    assert_eq!(ts::demux_adts(&[]), Err(MissingPat));
    assert_eq!(
        ts::demux_adts(&packet(0, 0, true, &[b"\0".as_slice(), PAT].concat())),
        Err(MissingPmt)
    );
    let frame = adts_frame(16, 4);
    let mut short = pes(&frame);
    short.pop();
    for (payload, err) in [
        (short, TruncatedPes),
        (vec![0, 0, 1], InvalidPes),
        (pes(&frame[..15]), InvalidAdts),
        (pes(&[0xff; 20]), InvalidAdts),
    ] {
        let mut segment = tables();
        segment.extend(packet(AUDIO, 1, true, &payload));
        assert_eq!(ts::demux_adts(&segment), Err(err));
    }
}

#[test]
fn ts_elementary_audio_decodes_through_the_slot() {
    use radio::stream::{decode::Codec, slot::Slot};
    let mut segment = tables();
    for (i, chunk) in pes(include_bytes!("fixtures/tone.aac"))
        .chunks(184)
        .enumerate()
    {
        segment.extend(packet(AUDIO, (i % 16) as u8, i == 0, chunk));
    }
    let elementary = ts::demux_adts(&segment).unwrap();
    let mut slot = Slot::default();
    slot.connect().run(elementary.as_slice()).unwrap();
    assert_eq!(slot.status().audio.unwrap().codec, Codec::Aac);
    let mut pcm = [[0.0; 2]; 8192];
    assert_eq!(slot.pull(&mut pcm), pcm.len());
    assert!(pcm.iter().any(|frame| frame[0] > 0.05));
}

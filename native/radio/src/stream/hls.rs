//! A bounded HLS snapshot. All URI strings, including audio renditions and segments,
//! still require the caller's URL checks. No relative reference is resolved here.
//! Target and segment durations above 60 seconds are refused so reload and
//! segment-fetch deadlines stay bounded.

use super::playlist::{self, MAX_ENTRIES, MAX_M3U8_BYTES};
use std::collections::BTreeMap;
use std::time::Duration;

const MAX_DURATION: Duration = Duration::from_secs(60);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    Playlist(playlist::Error),
    MissingHeader,
    Malformed(&'static str),
    Encrypted,
    ByteRange,
    InitializationMap,
    Unsupported(&'static str),
    SequenceOverflow,
}

#[derive(Debug, PartialEq)]
pub enum Playlist {
    Master(Master),
    Media(Media),
}

#[derive(Debug, PartialEq)]
pub struct Master {
    pub variants: Vec<Variant>,
    pub audio_renditions: Vec<AudioRendition>,
}

#[derive(Debug, PartialEq)]
pub struct Variant {
    pub uri: String,
    pub bandwidth: u64,
    pub codecs: Option<String>,
    pub audio_group: Option<String>,
    pub audio_only: bool,
}

#[derive(Debug, PartialEq)]
pub struct AudioRendition {
    pub group: String,
    pub uri: String,
    pub is_default: bool,
}

impl Master {
    /// Prefer an audio-only URI, then advertised AAC, then the lowest peak bandwidth
    /// meeting the caller's floor (or the highest below it). Ties keep source order.
    /// HLS advertises bandwidth for the whole variant, including external renditions.
    pub fn choose(&self, minimum_bps: u64) -> Option<&str> {
        self.variants
            .iter()
            .map(|v| {
                let rendition = self
                    .audio_renditions
                    .iter()
                    .filter(|r| v.audio_group.as_ref() == Some(&r.group))
                    .min_by_key(|r| !r.is_default);
                let uri = rendition.map_or(v.uri.as_str(), |r| r.uri.as_str());
                let aac = v
                    .codecs
                    .as_deref()
                    .is_some_and(|cs| cs.split(',').any(|c| is_aac(c.trim())));
                let below = v.bandwidth < minimum_bps;
                let rank = (
                    !(v.audio_only || rendition.is_some()),
                    !aac,
                    below,
                    if below {
                        u64::MAX - v.bandwidth
                    } else {
                        v.bandwidth
                    },
                );
                (rank, uri)
            })
            .min_by_key(|&(rank, _)| rank)
            .map(|(_, uri)| uri)
    }
}

fn is_aac(codec: &str) -> bool {
    matches!(
        codec,
        "mp4a.40.2" | "mp4a.40.5" | "mp4a.40.29" | "mp4a.66" | "mp4a.67" | "mp4a.68"
    )
}

#[derive(Debug, PartialEq)]
pub struct Media {
    pub media_sequence: u64,
    pub target_duration: Duration,
    pub end_list: bool,
    pub segments: Vec<Segment>,
}

#[derive(Debug, PartialEq)]
pub struct Segment {
    pub uri: String,
    pub duration: Duration,
    pub sequence: u64,
    pub discontinuity_sequence: u64,
    pub discontinuity: bool,
    pub gap: bool,
}

#[derive(Debug, PartialEq)]
pub enum Next<'a> {
    Play {
        segment: &'a Segment,
        missed: u64,
        reset_decoder: bool,
    },
    Reload,
    End,
}

impl Media {
    /// Pass the last successfully played segment, even if it belonged to an older
    /// snapshot. Expired and explicitly unavailable segments are counted as missed.
    /// If a live stream resets its sequence, resume at the live edge with a fresh decoder.
    pub fn next(&self, last: Option<&Segment>) -> Next<'_> {
        let sequence_reset = !self.end_list
            && last
                .zip(self.segments.last())
                .is_some_and(|(prev, newest)| prev.sequence > newest.sequence);
        let last = last.filter(|_| !sequence_reset);
        let start = if last.is_none() && !self.end_list {
            self.segments.len().saturating_sub(3)
        } else {
            0
        };
        for segment in self.segments.iter().skip(start) {
            if segment.gap || last.is_some_and(|prev| segment.sequence <= prev.sequence) {
                continue;
            }
            let missed = last.map_or(0, |prev| segment.sequence - prev.sequence - 1);
            let reset_decoder = sequence_reset
                || segment.discontinuity
                || missed > 0
                || last.is_some_and(|prev| {
                    prev.discontinuity_sequence != segment.discontinuity_sequence
                });
            return Next::Play {
                segment,
                missed,
                reset_decoder,
            };
        }
        if self.end_list {
            Next::End
        } else {
            Next::Reload
        }
    }
}

// Commas in quoted values (especially CODECS and URI) are data.
fn attributes(mut s: &str) -> Result<BTreeMap<&str, &str>, Error> {
    let invalid = Error::Malformed("attribute list");
    let mut attrs = BTreeMap::new();
    loop {
        let (key, tail) = s.split_once('=').ok_or(invalid)?;
        if key.is_empty()
            || !key
                .bytes()
                .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'-')
        {
            return Err(invalid);
        }
        let (value, more) = if let Some(quoted) = tail.strip_prefix('"') {
            let (value, rest) = quoted.split_once('"').ok_or(invalid)?;
            (
                value,
                if rest.is_empty() {
                    None
                } else {
                    Some(rest.strip_prefix(',').ok_or(invalid)?)
                },
            )
        } else {
            match tail.split_once(',') {
                Some((value, rest)) => (value, Some(rest)),
                None => (tail, None),
            }
        };
        if value.is_empty() || attrs.insert(key, value).is_some() {
            return Err(invalid);
        }
        let Some(rest) = more else { return Ok(attrs) };
        s = rest;
    }
}

fn variant(s: &str) -> Result<Variant, Error> {
    let attrs = attributes(s)?;
    let bandwidth = attrs
        .get("BANDWIDTH")
        .and_then(|v| v.parse::<u64>().ok())
        .filter(|&n| n > 0)
        .ok_or(Error::Malformed("BANDWIDTH"))?;
    let codecs = attrs.get("CODECS").copied();
    let audio_only = !attrs.contains_key("RESOLUTION")
        && !attrs.contains_key("VIDEO")
        && codecs.is_some_and(|cs| {
            cs.split(',').map(str::trim).all(|c| {
                c.starts_with("mp4a.") || matches!(c, "opus" | "ac-3" | "ec-3" | "flac" | "alac")
            })
        });
    Ok(Variant {
        uri: String::new(),
        bandwidth,
        codecs: codecs.map(str::to_owned),
        audio_group: attrs.get("AUDIO").map(|s| s.to_string()),
        audio_only,
    })
}

fn tag(line: &str) -> (&str, &str) {
    line.split_once(':').unwrap_or((line, ""))
}

pub fn parse(body: &[u8], depth: usize) -> Result<Playlist, Error> {
    let mut lines = playlist::lines(body, MAX_M3U8_BYTES, depth).map_err(Error::Playlist)?;
    if lines.next() != Some("#EXTM3U") {
        return Err(Error::MissingHeader);
    }

    // Inspect the whole snapshot before selecting any URI, including tags
    // after the entry cap. Borrowed lines make this pass allocation-free
    // apart from parsing the attributes of keys and partial segments.
    let (mut master, mut media, mut end_list) = (false, false, false);
    let mut uris = 0usize;
    for line in lines.clone() {
        let (name, value) = tag(line);
        match name {
            "#EXT-X-KEY" | "#EXT-X-SESSION-KEY" => {
                if attributes(value)?.get("METHOD") != Some(&"NONE") {
                    return Err(Error::Encrypted);
                }
            }
            "#EXT-X-BYTERANGE" => return Err(Error::ByteRange),
            "#EXT-X-MAP" => return Err(Error::InitializationMap),
            "#EXT-X-I-FRAMES-ONLY" => return Err(Error::Unsupported("I-frame playlist")),
            "#EXT-X-SKIP" => return Err(Error::Unsupported("delta playlist")),
            "#EXT-X-PART" | "#EXT-X-PRELOAD-HINT" => {
                if attributes(value)?
                    .keys()
                    .any(|k| matches!(*k, "BYTERANGE" | "BYTERANGE-START" | "BYTERANGE-LENGTH"))
                {
                    return Err(Error::ByteRange);
                }
                // Full segments are still listed. Partial URIs are never scheduled.
                media = true;
            }
            "#EXT-X-MEDIA" | "#EXT-X-STREAM-INF" | "#EXT-X-I-FRAME-STREAM-INF" => master = true,
            "#EXT-X-ENDLIST" => {
                media = true;
                end_list = true;
            }
            "#EXT-X-TARGETDURATION"
            | "#EXT-X-MEDIA-SEQUENCE"
            | "#EXT-X-DISCONTINUITY-SEQUENCE"
            | "#EXT-X-DISCONTINUITY"
            | "#EXT-X-GAP"
            | "#EXTINF" => media = true,
            _ if !line.starts_with('#') => uris += 1,
            _ => {}
        }
    }
    if master && media {
        return Err(Error::Malformed("mixed master and media tags"));
    }
    if master {
        return parse_master(lines).map(Playlist::Master);
    }
    // Finite lists start at the beginning. A live list must retain the actual
    // live edge even if the server advertises hours of older segments.
    let skip = if end_list {
        0
    } else {
        uris.saturating_sub(MAX_ENTRIES)
    };
    parse_media(lines, end_list, skip).map(Playlist::Media)
}

fn parse_master<'a>(lines: impl Iterator<Item = &'a str>) -> Result<Master, Error> {
    let mut master = Master {
        variants: Vec::new(),
        audio_renditions: Vec::new(),
    };
    let mut pending = None;
    for line in lines {
        let (name, value) = tag(line);
        let room = master.variants.len() + master.audio_renditions.len() < MAX_ENTRIES;
        match name {
            "#EXT-X-STREAM-INF" => {
                if pending.is_some() {
                    return Err(Error::Malformed("missing variant URI"));
                }
                pending = Some(variant(value)?);
            }
            "#EXT-X-MEDIA" => {
                let attrs = attributes(value)?;
                if attrs.get("TYPE") == Some(&"AUDIO") && room {
                    if let Some(uri) = attrs.get("URI") {
                        let group = attrs.get("GROUP-ID").ok_or(Error::Malformed("GROUP-ID"))?;
                        master.audio_renditions.push(AudioRendition {
                            group: group.to_string(),
                            uri: uri.to_string(),
                            is_default: attrs.get("DEFAULT") == Some(&"YES"),
                        });
                    }
                }
            }
            _ if line.starts_with('#') => {}
            _ => {
                let mut v = pending
                    .take()
                    .ok_or(Error::Malformed("URI without STREAM-INF"))?;
                if room {
                    v.uri = line.to_owned();
                    master.variants.push(v);
                }
            }
        }
    }
    if pending.is_some() {
        return Err(Error::Malformed("missing variant URI"));
    }
    if master.variants.is_empty() {
        return Err(Error::Malformed("no variants"));
    }
    Ok(master)
}

fn parse_media<'a>(
    lines: impl Iterator<Item = &'a str>,
    end_list: bool,
    skip: usize,
) -> Result<Media, Error> {
    let mut media = Media {
        media_sequence: 0,
        segments: Vec::new(),
        target_duration: Duration::ZERO,
        end_list,
    };
    let mut duration = None;
    let mut segment_count = 0usize;
    let mut discontinuity_sequence = 0u64;
    let mut discontinuity = false;
    let mut gap = false;
    for line in lines {
        let (name, value) = tag(line);
        match name {
            "#EXT-X-TARGETDURATION" => {
                media.target_duration = value
                    .parse::<u64>()
                    .ok()
                    .filter(|n| (1..=MAX_DURATION.as_secs()).contains(n))
                    .map(Duration::from_secs)
                    .ok_or(Error::Malformed("target duration"))?;
            }
            "#EXT-X-MEDIA-SEQUENCE" => {
                if segment_count != 0 {
                    return Err(Error::Malformed("late media sequence"));
                }
                media.media_sequence = value
                    .parse()
                    .map_err(|_| Error::Malformed("media sequence"))?;
            }
            "#EXT-X-DISCONTINUITY-SEQUENCE" => {
                if segment_count != 0 || discontinuity {
                    return Err(Error::Malformed("late discontinuity sequence"));
                }
                discontinuity_sequence = value
                    .parse()
                    .map_err(|_| Error::Malformed("discontinuity sequence"))?;
            }
            "#EXT-X-DISCONTINUITY" => {
                discontinuity_sequence = discontinuity_sequence
                    .checked_add(1)
                    .ok_or(Error::SequenceOverflow)?;
                discontinuity = true;
            }
            "#EXT-X-GAP" => gap = true,
            "#EXTINF" => {
                if duration.is_some() {
                    return Err(Error::Malformed("missing segment URI"));
                }
                let segment_duration = value
                    .split(',')
                    .next()
                    .and_then(|v| v.parse::<f64>().ok())
                    .filter(|n| (0.0..=MAX_DURATION.as_secs_f64()).contains(n))
                    .and_then(|n| Duration::try_from_secs_f64(n).ok())
                    .ok_or(Error::Malformed("segment duration"))?;
                duration = Some(segment_duration);
            }
            _ if line.starts_with('#') => {}
            _ => {
                let duration = duration
                    .take()
                    .ok_or(Error::Malformed("URI without EXTINF"))?;
                let sequence = media
                    .media_sequence
                    .checked_add(segment_count as u64)
                    .ok_or(Error::SequenceOverflow)?;
                if segment_count >= skip && media.segments.len() < MAX_ENTRIES {
                    media.segments.push(Segment {
                        uri: line.to_owned(),
                        duration,
                        sequence,
                        discontinuity_sequence,
                        discontinuity,
                        gap,
                    });
                }
                segment_count += 1;
                discontinuity = false;
                gap = false;
            }
        }
    }
    if duration.is_some() {
        return Err(Error::Malformed("missing segment URI"));
    }
    if media.target_duration.is_zero() {
        return Err(Error::Malformed("missing target duration"));
    }
    Ok(media)
}

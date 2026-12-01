//! Station playlist candidates in playback order. The caller checks every URI with
//! urlrule, including relative references and each hop into another playlist.

pub const MAX_ENTRIES: usize = 64;
pub const MAX_PLAYLIST_BYTES: usize = 64 * 1024;
pub const MAX_M3U8_BYTES: usize = 256 * 1024;
pub const MAX_LINE_BYTES: usize = 4096;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Format {
    Pls,
    M3u,
    M3u8,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    TooDeep,
    BodyTooLarge,
    LineTooLong,
    InvalidUtf8,
    RequiresHlsParser,
}

/// `depth` counts playlist-to-playlist hops, starting at zero for the original request.
pub(super) fn lines(
    body: &[u8],
    max: usize,
    depth: usize,
) -> Result<impl Iterator<Item = &str> + Clone, Error> {
    if depth > 2 {
        return Err(Error::TooDeep);
    }
    if body.len() > max {
        return Err(Error::BodyTooLarge);
    }
    let text = std::str::from_utf8(body.strip_prefix(b"\xef\xbb\xbf").unwrap_or(body))
        .map_err(|_| Error::InvalidUtf8)?;
    if text.lines().any(|line| line.len() > MAX_LINE_BYTES) {
        return Err(Error::LineTooLong);
    }
    Ok(text
        .lines()
        .map(|line| line.trim_matches([' ', '\t']))
        .filter(|line| !line.is_empty()))
}

pub fn parse(body: &[u8], format: Format, depth: usize) -> Result<Vec<String>, Error> {
    let max = if format == Format::M3u8 {
        MAX_M3U8_BYTES
    } else {
        MAX_PLAYLIST_BYTES
    };
    let lines = lines(body, max, depth)?;
    let mut entries = Vec::new();
    match format {
        Format::Pls => {
            let mut files = Vec::new();
            for line in lines {
                let Some((key, value)) = line.split_once('=') else {
                    continue;
                };
                let key = key.trim_end();
                let Some(number) = key
                    .get(4..)
                    .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
                    .and_then(|s| s.parse::<u32>().ok())
                else {
                    continue;
                };
                let value = value.trim_matches([' ', '\t']);
                if key.get(..4).is_some_and(|s| s.eq_ignore_ascii_case("File"))
                    && number > 0
                    && !value.is_empty()
                    && !files.iter().any(|&(n, _)| n == number)
                {
                    files.push((number, value));
                    if files.len() == MAX_ENTRIES {
                        break;
                    }
                }
            }
            files.sort_unstable_by_key(|&(n, _)| n);
            entries.extend(files.into_iter().map(|(_, value)| value.to_owned()));
        }
        Format::M3u | Format::M3u8 => {
            for line in lines {
                if line.starts_with("#EXT-X-") {
                    return Err(Error::RequiresHlsParser);
                }
                if !line.starts_with('#') && entries.len() < MAX_ENTRIES {
                    entries.push(line.to_owned());
                }
            }
        }
    }
    Ok(entries)
}

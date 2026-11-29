//! TuneIn OPML search results. Folders may contain other outlines.
use super::*;
use xml::Event;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Station {
    pub guide_id: String,
    pub text: String,
    pub subtext: String,
    pub url: Option<String>,
}

pub fn parse(input: &[u8]) -> Result<Vec<Station>> {
    let mut rows = Vec::new();
    let mut outlines = 0;
    let mut body = false;
    xml::walk(input, 4 * MIB, |path, event| {
        match path {
            ["opml"] | ["opml", "head"] => {}
            ["opml", "head", _] => return Ok(()),
            ["opml", "body"] => {
                if matches!(event, Event::Start(_)) && std::mem::replace(&mut body, true) {
                    return Err(ParseError::Malformed);
                }
            }
            ["opml", "body", tags @ ..] if tags.iter().all(|&tag| tag == "outline") => {
                if let Event::Start(attrs) = event {
                    outlines += 1;
                    if outlines > MAX_ROWS {
                        return Err(ParseError::Limit);
                    }
                    let field = |k| {
                        attrs
                            .iter()
                            .find(|(key, _)| *key == k)
                            .map(|(_, v)| v.as_ref())
                            .unwrap_or_default()
                    };
                    if field("type") == "audio" {
                        if let Some(guide_id) = source_id("tunein", field("guide_id")) {
                            rows.push(Station {
                                guide_id,
                                text: clean(field("text"), NAME_CAP),
                                subtext: clean(field("subtext"), crate::text::TITLE_CAP),
                                url: url(field("URL")),
                            });
                        }
                    }
                    return Ok(());
                }
            }
            _ => return Err(ParseError::Malformed),
        }
        if matches!(event,Event::Text(ref s) if !s.trim().is_empty()) {
            return Err(ParseError::Malformed);
        }
        Ok(())
    })?;
    if !body {
        return Err(ParseError::Malformed);
    }
    Ok(rows)
}

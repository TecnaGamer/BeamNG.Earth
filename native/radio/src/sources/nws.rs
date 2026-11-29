//! Display fields from active alerts and forecast periods for the transmitter area.
use super::*;
use crate::text::TITLE_CAP;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Alert {
    pub event: String,
    pub severity: String,
    pub headline: String,
    pub description: String,
}

pub fn parse_alerts(input: &[u8]) -> Result<Vec<Alert>> {
    let doc = json::document(input, MIB / 2)?;
    Ok(json::rows(&doc, "/features", 1024)?
        .iter()
        .filter_map(|feature| {
            let p = feature.get("properties")?;
            let event = json::name(p, "event");
            let headline = clean(json::string(p, "headline"), TITLE_CAP);
            if event.is_empty() && headline.is_empty() {
                return None;
            }
            Some(Alert {
                event,
                headline,
                severity: json::name(p, "severity"),
                description: clean(json::string(p, "description"), TITLE_CAP),
            })
        })
        .collect())
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Period {
    pub name: String,
    pub forecast: String,
}

pub fn parse_forecast(input: &[u8]) -> Result<Vec<Period>> {
    let doc = json::document(input, MIB / 2)?;
    Ok(json::rows(&doc, "/properties/periods", 256)?
        .iter()
        .filter_map(|p| {
            let detailed = json::string(p, "detailedForecast");
            let forecast = clean(
                if detailed.is_empty() {
                    json::string(p, "shortForecast")
                } else {
                    detailed
                },
                TITLE_CAP,
            );
            (!forecast.is_empty()).then(|| Period {
                name: json::name(p, "name"),
                forecast,
            })
        })
        .collect())
}

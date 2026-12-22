//! Protocol 4 greeting. Write fields in the game's existing byte order
//! directly into the socket queue's owned frame, without an intermediate
//! JSON object or allocation per field.
use super::{Client, Description};
use crate::Reply;
use earth_transport::frame;
use serde::{ser::SerializeMap, Serialize, Serializer};
use std::io::{self, Write};

struct Buffer(Vec<u8>);
impl Write for Buffer {
    fn write(&mut self, b: &[u8]) -> io::Result<usize> {
        if b.len() > frame::MAX_FRAME + frame::HEADER - self.0.len() {
            return Err(io::ErrorKind::InvalidData.into());
        }
        self.0.extend_from_slice(b);
        Ok(b.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub(super) struct Welcome<'a> {
    pub world: &'a Description,
    pub caps: &'a [&'a str],
    pub client: &'a Client,
    pub lease: &'a str,
    pub waterguard: bool,
}

impl Reply<'_> {
    pub(super) fn encode(self, value: &impl Serialize) -> serde_json::Result<()> {
        let mut out = Buffer(Vec::with_capacity(768));
        out.0.resize(frame::HEADER, 0);
        serde_json::to_writer(&mut out, value)?;
        let size = (out.0.len() - frame::HEADER) as u32;
        out.0[..frame::HEADER].copy_from_slice(&size.to_le_bytes());
        self.0.write_owned(out.0);
        Ok(())
    }
}

impl Serialize for Welcome<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let w = self.world;
        let mut m = serializer.serialize_map(None)?;
        m.serialize_entry("type", "hello")?;
        m.serialize_entry("protocol", &4)?;
        m.serialize_entry("format", &w.format)?;
        m.serialize_entry("serverVersion", &w.version)?;
        m.serialize_entry("privacyRegion", &w.privacy_region)?;
        m.serialize_entry("telemetryConsent", &3)?;
        m.serialize_entry("runtimeProfiler", &2)?;
        m.serialize_entry("appVersion", &w.app_version)?;
        m.serialize_entry("sessionId", &w.session)?;
        m.serialize_entry("streamLease", &1)?;
        m.serialize_entry("leaseId", self.lease)?;
        m.serialize_entry("overtureRelease", &w.release)?;
        m.serialize_entry("farFormat", &w.far_format)?;
        m.serialize_entry("material", "bngEarthFar_v3")?;
        m.serialize_entry("nearVisual", &w.near_visual)?;
        m.serialize_entry("attribution", &w.attribution)?;
        m.serialize_entry("apiCaps", self.caps)?;
        if self.client.cloud_control {
            m.serialize_entry("clouds", &w.clouds)?;
        }
        if self.client.terrain_files {
            m.serialize_entry("terrainFiles", &1)?;
        }
        // Optional service payloads are already encoded and validated at
        // publication. Never copy arbitrary client-supplied fields here.
        for key in [
            "radioTest",
            "airTrafficTest",
            "wetPacks",
            "cliffs",
            "memoryTier",
            "memoryNote",
            "imageryCredits",
            "otherCredits",
        ] {
            if let Some(v) = w.extra.get(key) {
                m.serialize_entry(key, v)?;
            }
        }
        if self.waterguard {
            m.serialize_entry("waterguard", &1)?;
        }
        if w.format >= 4 {
            m.serialize_entry("cells", &w.cells)?;
        }
        m.serialize_entry("blockSize", &w.block)?;
        m.serialize_entry("squareSize", &w.square)?;
        for key in [
            "horizon",
            "deshadow",
            "colormatch",
            "season",
            "snow",
            "mapPort",
            "startSettings",
            "startFixed",
            "restartable",
            "prewarm",
        ] {
            if let Some(v) = w.extra.get(key) {
                m.serialize_entry(key, v)?;
            }
        }
        for (key, version) in self.client.streams.echo() {
            m.serialize_entry(key, &version)?;
        }
        m.end()
    }
}

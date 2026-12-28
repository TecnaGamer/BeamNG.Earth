//! Private anchor and follow revisions. Only for unpainted ground without
//! imagery, far cover, leaf calendars or fuel shapes. The caller owns the
//! files, ticket and refinement, and must check provisional mode is enabled.
use super::{
    materials::MATERIALS,
    prepare::Plan,
    revision::{Masks, Session},
};
use crate::jobs::Built;
use earth_world::terrain::{resident::Block, Contact, Grid};
use serde::{ser::SerializeMap, Serialize, Serializer};
use serde_json::{
    value::{to_raw_value, RawValue},
    Value,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    UnsupportedRequest,
    /// BeamMP placed the car outside this block. Ask ground_z_at for the
    /// actual position instead of returning a missing or clamped height.
    NeedsGroundLookup,
    InvalidBlock,
    InvalidRevision,
    InvalidId,
    Encoding,
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Source {
    Anchor {
        origin: (f64, f64),
        place: Option<(f64, f64)>,
    },
    Follow,
}

impl Source {
    fn anchor(plan: &Plan) -> Self {
        Self::Anchor {
            origin: (plan.lat, plan.lon),
            place: plan.place,
        }
    }
}

/// The only data that needs to leave the terrain worker after publication.
#[derive(Debug)]
pub struct Terrain {
    pub cx: f64,
    pub cy: f64,
    pub size: usize,
    pub square: f64,
    pub z_base: f64,
    pub max_height: f64,
    pub q: f64,
    pub heightmap: String,
    pub ter: String,
    pub ground_z: Option<f64>,
    masks: Option<Masks>,
    source: Source,
    /// Graded: no other revision of this block follows.
    finished: bool,
}

impl Terrain {
    fn validate(block: &Block, center: (f64, f64), square: f64) -> Result<(), Error> {
        if !matches!(square, 1. | 2.)
            || ![center.0, center.1, block.base, block.max_height]
                .into_iter()
                .all(f64::is_finite)
            || block.max_height <= 0.
            || block.max_height != block.q * 65536.
        {
            return Err(Error::InvalidBlock);
        }
        Ok(())
    }

    /// Coordinates refer to the south-first quantized grid, never the
    /// north-first PNG or the original DEM. The final NE strip is outside.
    pub fn height_at(
        block: &Block,
        center: (f64, f64),
        square: f64,
        point: (f64, f64),
    ) -> Result<Option<f64>, Error> {
        Self::validate(block, center, square)?;
        if !point.0.is_finite() || !point.1.is_finite() {
            return Err(Error::InvalidBlock);
        }
        let Some(contact) = Contact::locate(block.shape().0, center, point, square)
            .map_err(|_| Error::InvalidBlock)?
        else {
            return Ok(None);
        };
        let z = contact.height(block.base, block.max_height, |y, x| {
            Ok::<_, Error>(f64::from(block.at(y, x)))
        })?;
        if !z.is_finite() {
            return Err(Error::InvalidBlock);
        }
        Self::rounded(z).map(Some)
    }

    fn rounded(z: f64) -> Result<f64, Error> {
        // CPython round(z, 3) rounds the exact float to decimal ties-even.
        // Scaling by 1000 first introduces a second rounding at half steps.
        format!("{z:.3}").parse().map_err(|_| Error::Encoding)
    }

    /// Pass the two complete game VFS paths for one immutable revision.
    pub fn from_block(
        plan: &Plan,
        block: &Block,
        square: f64,
        heightmap: String,
        ter: String,
    ) -> Result<Self, Error> {
        Self::from_block_or(plan, block, square, heightmap, ter, |_| None)
    }

    /// Ask away for the ground at a car's position outside this block.
    pub(super) fn from_block_or(
        plan: &Plan,
        block: &Block,
        square: f64,
        heightmap: String,
        ter: String,
        away: impl FnOnce((f64, f64)) -> Option<f64>,
    ) -> Result<Self, Error> {
        if plan.view || !(plan.teleport || plan.carback || plan.rebase) {
            return Err(Error::UnsupportedRequest);
        }
        Self::revision(
            Source::anchor(plan),
            plan.center,
            block,
            square,
            heightmap,
            ter,
            away,
        )
    }

    pub(super) fn follow(
        center: (f64, f64),
        block: &Block,
        square: f64,
        heightmap: String,
        ter: String,
    ) -> Result<Self, Error> {
        let away = |_| None;
        Self::revision(Source::Follow, center, block, square, heightmap, ter, away)
    }

    fn revision(
        source: Source,
        center: (f64, f64),
        block: &Block,
        square: f64,
        heightmap: String,
        ter: String,
        away: impl FnOnce((f64, f64)) -> Option<f64>,
    ) -> Result<Self, Error> {
        let stem = heightmap
            .strip_suffix(".png")
            .ok_or(Error::InvalidRevision)?;
        if !stem.starts_with("/temp/beamngEarth/")
            || stem.split('/').any(|part| part == "..")
            || stem.contains('\\')
            || ter.strip_suffix(".ter") != Some(stem)
        {
            return Err(Error::InvalidRevision);
        }
        let ground_z = match source {
            Source::Follow => {
                Self::validate(block, center, square)?;
                None
            }
            Source::Anchor { place, .. } => {
                let z = Self::height_at(block, center, square, place.unwrap_or_default())?;
                Self::ground(z, place, away)?
            }
        };
        Ok(Self {
            cx: center.0,
            cy: center.1,
            size: block.shape().0,
            square,
            z_base: block.base,
            max_height: block.max_height,
            q: block.q,
            heightmap,
            ter,
            ground_z,
            masks: None,
            source,
            finished: false,
        })
    }

    /// The block's own height, or for a car outside it the one asked for.
    fn ground(
        z: Option<f64>,
        place: Option<(f64, f64)>,
        away: impl FnOnce((f64, f64)) -> Option<f64>,
    ) -> Result<Option<f64>, Error> {
        let (None, Some(place)) = (z, place) else {
            return Ok(z);
        };
        let up = away(place).filter(|up| up.is_finite());
        Self::rounded(up.ok_or(Error::NeedsGroundLookup)?).map(Some)
    }

    /// A finished block of the Python worker, checked there against its request.
    /// Without a plan it is a follow block.
    pub(super) fn finished(
        plan: Option<&Plan>,
        center: (f64, f64),
        size: usize,
        built: &Built,
        session: &Session,
        away: impl FnOnce((f64, f64)) -> Option<f64>,
    ) -> Result<Self, Error> {
        let ground_z = match plan {
            Some(plan) => Self::ground(built.ground_z, plan.place, away)?,
            None => None,
        };
        // As the Python server names them: without a list, every layer there is.
        let used = match built.materials.is_empty() {
            true => (0..built.layers.len()).collect(),
            false => built.materials.clone(),
        };
        let masks = (!built.layers.is_empty()).then(|| Masks {
            layers: used
                .iter()
                .map(|&i| session.game_path(&built.layers[i]))
                .collect(),
            materials: used.iter().map(|&i| MATERIALS[i]).collect(),
        });
        Ok(Self {
            cx: center.0,
            cy: center.1,
            size,
            square: 1.,
            z_base: built.z_base,
            max_height: built.max_height,
            q: built.q,
            heightmap: session.game_path(&built.heightmap),
            ter: session.game_path(&built.ter),
            ground_z,
            masks,
            source: plan.map_or(Source::Follow, Source::anchor),
            finished: true,
        })
    }

    pub(super) fn with_masks(mut self, masks: Option<Masks>) -> Self {
        self.masks = masks;
        self
    }

    fn delivery(&self, aid: u64, ticket: Option<u64>) -> Result<Delivery<'_>, Error> {
        let invalid = |id: u64| !(1..1 << 53).contains(&id);
        if invalid(aid) || ticket.is_some_and(invalid) {
            return Err(Error::InvalidId);
        }
        Ok(Delivery(self, ticket))
    }

    /// A legacy hold has no ticket on the wire. An unavailable climate
    /// lookup omits koppen, whereas a successful ocean lookup sends zero.
    pub fn reply(
        &self,
        plan: &Plan,
        aid: u64,
        ticket: Option<u64>,
        koppen: Option<u8>,
    ) -> Result<Box<RawValue>, Error> {
        if plan.view
            || !(plan.teleport || plan.carback || plan.rebase)
            || plan.center != (self.cx, self.cy)
            || self.source != Source::anchor(plan)
        {
            return Err(Error::UnsupportedRequest);
        }
        to_raw_value(&Ready {
            plan,
            aid,
            terrain: self.delivery(aid, ticket)?,
            koppen,
        })
        .map_err(|_| Error::Encoding)
    }

    pub(super) fn follow_reply(
        &self,
        request: &Value,
        aid: u64,
        ticket: u64,
    ) -> Result<Box<RawValue>, Error> {
        if self.source != Source::Follow {
            return Err(Error::UnsupportedRequest);
        }
        to_raw_value(&FollowReady {
            request,
            aid,
            terrain: self.delivery(aid, Some(ticket))?,
        })
        .map_err(|_| Error::Encoding)
    }

    /// The finished block in place of a raw one that this frame has. It names no
    /// request. The game drops it unless its ticket is higher than that of the
    /// block it replaces, so hold its files after those of the answer.
    pub fn refresh(&self, aid: u64, ticket: u64) -> Result<Box<RawValue>, Error> {
        if !self.finished {
            return Err(Error::UnsupportedRequest);
        }
        to_raw_value(&Refresh {
            aid,
            terrain: self.delivery(aid, Some(ticket))?,
        })
        .map_err(|_| Error::Encoding)
    }
}

struct Delivery<'a>(&'a Terrain, Option<u64>);
struct Ready<'a> {
    plan: &'a Plan,
    aid: u64,
    terrain: Delivery<'a>,
    koppen: Option<u8>,
}

struct FollowReady<'a> {
    request: &'a Value,
    aid: u64,
    terrain: Delivery<'a>,
}

struct Refresh<'a> {
    aid: u64,
    terrain: Delivery<'a>,
}

impl Delivery<'_> {
    fn entries<M: SerializeMap>(&self, out: &mut M) -> Result<(), M::Error> {
        let t = self.0;
        out.serialize_entry("cx", &t.cx)?;
        out.serialize_entry("cy", &t.cy)?;
        out.serialize_entry("heightmap", &t.heightmap)?;
        out.serialize_entry("size", &t.size)?;
        out.serialize_entry("squareSize", &t.square)?;
        out.serialize_entry("zBase", &t.z_base)?;
        out.serialize_entry("maxHeight", &t.max_height)?;
        out.serialize_entry("q", &t.q)?;
        if let Some(masks) = &t.masks {
            out.serialize_entry("layers", &masks.layers)?;
            out.serialize_entry("materials", &masks.materials)?;
        }
        out.serialize_entry("ter", &t.ter)?;
        if let Some(ticket) = self.1 {
            out.serialize_entry("terrainTicket", &ticket)?;
        }
        Ok(())
    }
}

impl Serialize for Delivery<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut out = serializer.serialize_map(None)?;
        self.entries(&mut out)?;
        out.end()
    }
}

impl Serialize for FollowReady<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut out = serializer.serialize_map(None)?;
        out.serialize_entry("type", "terrain_ready")?;
        out.serialize_entry("requestId", self.request)?;
        out.serialize_entry("anchorId", &self.aid)?;
        self.terrain.entries(&mut out)?;
        out.end()
    }
}

impl Serialize for Refresh<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut out = serializer.serialize_map(None)?;
        out.serialize_entry("type", "terrain_refresh")?;
        out.serialize_entry("anchorId", &self.aid)?;
        self.terrain.entries(&mut out)?;
        out.end()
    }
}

impl Serialize for Ready<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut out = serializer.serialize_map(None)?;
        out.serialize_entry("type", "anchor_ready")?;
        out.serialize_entry("requestId", &self.plan.request_id)?;
        out.serialize_entry("anchorId", &self.aid)?;
        out.serialize_entry("lat", &self.plan.lat)?;
        out.serialize_entry("lon", &self.plan.lon)?;
        out.serialize_entry("groundZ", &self.terrain.0.ground_z)?;
        out.serialize_entry("floorZ", &())?;
        out.serialize_entry("terrain", &self.terrain)?;
        // Ordinary driving rebases and returns to the car install a
        // complete raw block. Far jumps use the teleport protocol.
        let raw = self.plan.teleport && !self.plan.carback && !self.terrain.0.finished;
        out.serialize_entry("provisional", &raw)?;
        if let Some((x, y)) = self.plan.place {
            out.serialize_entry("px", &x)?;
            out.serialize_entry("py", &y)?;
        }
        if let Some(k) = self.koppen {
            out.serialize_entry("koppen", &k)?;
        }
        out.end()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::world::prepare;
    use earth_world::{geodesy::Frame, host::blockfiles::BlockFiles, terrain::resident::Tiles};
    use serde_json::json;

    fn plan() -> Plan {
        let msg = json!({"requestId":"mp","lat":0,"lon":180,"px":0.5,"py":0.5});
        prepare::parse(msg.as_object().unwrap(), 128., None).unwrap()
    }

    fn seam() -> Block {
        // Same four central samples as terrain::resident's dateline fixture.
        let pixels = [0., 20., 10., 30.].map(|v| vec![v; 512 * 512]);
        let mut tiles = Tiles::new(15).unwrap();
        for (i, data) in pixels.iter().enumerate() {
            tiles
                .insert([32767, 0][i % 2], 16383 + (i / 2) as i64, data)
                .unwrap();
        }
        tiles
            .block(
                &Frame::new(0., -180., 0.),
                (0., 0.),
                1.,
                4,
                1. / 1024.,
                || false,
            )
            .unwrap()
    }

    fn build(plan: &Plan, block: &Block) -> Result<Terrain, Error> {
        let (cx, cy) = plan.center;
        let stem = format!("/temp/beamngEarth/test/hm_1_{cx}_{cy}_0");
        Terrain::from_block(
            plan,
            block,
            1.,
            format!("{stem}.png"),
            format!("{stem}.ter"),
        )
    }

    #[test]
    fn multiplayer_ground_and_ticket_preserve_wire_order() {
        let plan = plan();
        let terrain = build(&plan, &seam()).unwrap();
        assert_eq!(
            terrain.reply(&plan, 1, Some(9), Some(0)).unwrap().get(),
            concat!(
                r#"{"type":"anchor_ready","requestId":"mp","anchorId":1,"lat":0.0,"lon":-180.0,"groundZ":17.079,"floorZ":null,"#,
                r#""terrain":{"cx":0.0,"cy":0.0,"heightmap":"/temp/beamngEarth/test/hm_1_0_0_0.png","size":4,"squareSize":1.0,"#,
                r#""zBase":-8.0,"maxHeight":64.0,"q":0.0009765625,"ter":"/temp/beamngEarth/test/hm_1_0_0_0.ter","terrainTicket":9},"#,
                r#""provisional":true,"px":0.5,"py":0.5,"koppen":0}"#
            )
        );
    }

    #[test]
    fn follow_uses_flat_ticketed_delivery_without_ground_or_anchor_fields() {
        let plan = plan();
        let block = seam();
        let join = build(&plan, &block).unwrap();
        let follow = Terrain::follow(
            plan.center,
            &block,
            1.,
            join.heightmap.clone(),
            join.ter.clone(),
        )
        .unwrap();
        assert!(follow.ground_z.is_none());
        assert_eq!(
            follow.follow_reply(&json!("next"), 1, 17).unwrap().get(),
            concat!(
                r#"{"type":"terrain_ready","requestId":"next","anchorId":1,"#,
                r#""cx":0.0,"cy":0.0,"heightmap":"/temp/beamngEarth/test/hm_1_0_0_0.png","size":4,"squareSize":1.0,"#,
                r#""zBase":-8.0,"maxHeight":64.0,"q":0.0009765625,"ter":"/temp/beamngEarth/test/hm_1_0_0_0.ter","terrainTicket":17}"#
            )
        );
        assert_eq!(
            join.follow_reply(&json!(2), 1, 17).unwrap_err(),
            Error::UnsupportedRequest
        );
        assert_eq!(
            follow.reply(&plan, 1, Some(17), None).unwrap_err(),
            Error::UnsupportedRequest
        );
        for (aid, ticket) in [(0, 1), (1, 0), (1 << 53, 1), (1, 1 << 53)] {
            assert_eq!(
                follow.follow_reply(&json!(2), aid, ticket).unwrap_err(),
                Error::InvalidId
            );
        }
    }

    #[test]
    fn follow_checks_grid_and_revision_even_without_contact_lookup() {
        let block = seam();
        let build = |center, square, ter: &str| {
            Terrain::follow(
                center,
                &block,
                square,
                "/temp/beamngEarth/test/hm.png".into(),
                ter.into(),
            )
        };
        let ter = "/temp/beamngEarth/test/hm.ter";
        assert_eq!(
            build((f64::NAN, 0.), 1., ter).unwrap_err(),
            Error::InvalidBlock
        );
        assert_eq!(build((0., 0.), 3., ter).unwrap_err(), Error::InvalidBlock);
        assert_eq!(
            build((0., 0.), 1., "other.ter").unwrap_err(),
            Error::InvalidRevision
        );
    }

    #[test]
    fn off_block_origin_is_null_but_beammp_needs_another_lookup() {
        let block = seam();
        let mut plan = plan();
        plan.center = (128., 0.);
        assert_eq!(build(&plan, &block).unwrap_err(), Error::NeedsGroundLookup);
        plan.place = None;
        let terrain = build(&plan, &block).unwrap();
        let reply = terrain.reply(&plan, 1, None, None).unwrap();
        assert!(reply.get().contains(r#""groundZ":null"#));
        assert!(!reply.get().contains("terrainTicket"));
        assert!(reply.get().ends_with(r#""provisional":true}"#));
    }

    #[test]
    fn returning_to_the_saved_car_is_a_complete_terrain_reply() {
        let car = Frame::new(0., -180., 0.);
        let req = json!({"purpose":"carback","lat":0.,"lon":-180.});
        let plan = prepare::parse(req.as_object().unwrap(), 128., Some((&car, (0., 0.)))).unwrap();
        assert!(plan.carback && !plan.teleport && !plan.view);
        let terrain = build(&plan, &seam()).unwrap();
        let reply = terrain.reply(&plan, 3, Some(4), None).unwrap();
        assert!(reply.get().ends_with(r#""provisional":false}"#));
    }

    #[test]
    fn edge_samples_and_exact_decimal_ties() {
        let pixels = vec![1.0625; 512 * 512];
        let mut tiles = Tiles::new(0).unwrap();
        tiles.insert(0, 0, &pixels).unwrap();
        let block = tiles
            .block(&Frame::new(0., 0., 0.), (0., 0.), 2., 4, 1. / 1024., || {
                false
            })
            .unwrap();
        let height = |point| Terrain::height_at(&block, (0., 0.), 2., point).unwrap();
        assert_eq!(height((-4., -4.)), Some(1.062));
        assert_eq!(height((2., 2.)), Some(1.062));
        assert_eq!(height((2.01, 2.)), None);
    }

    #[test]
    fn reject_other_modes_stale_positions_and_invalid_tickets() {
        let mut plan = plan();
        let block = seam();
        let terrain = build(&plan, &block).unwrap();
        assert_eq!(
            Terrain::from_block(
                &plan,
                &block,
                1.,
                terrain.heightmap.clone(),
                "/temp/beamngEarth/test/hm_1_0_0_1.ter".into(),
            )
            .unwrap_err(),
            Error::InvalidRevision
        );
        for invalid in [0, 1 << 53] {
            assert_eq!(
                terrain.reply(&plan, 1, Some(invalid), None).unwrap_err(),
                Error::InvalidId
            );
        }
        plan.place = None;
        assert_eq!(
            terrain.reply(&plan, 1, None, None).unwrap_err(),
            Error::UnsupportedRequest
        );
        plan.teleport = false;
        assert_eq!(build(&plan, &block).unwrap_err(), Error::UnsupportedRequest);
        plan.view = true;
        assert_eq!(build(&plan, &block).unwrap_err(), Error::UnsupportedRequest);
    }

    /// As the worker reports it, for a block of 2048 m with four materials.
    fn finished(plan: Option<&Plan>, center: (f64, f64), stem: &str, z_base: f64) -> Terrain {
        let dir = std::env::temp_dir().join("temp/beamngEarth/SESSION");
        let built = Built {
            heightmap: format!("{stem}.png"),
            ter: format!("{stem}.ter"),
            layers: (0..20).map(|i| format!("{stem}_m{i}.png")).collect(),
            materials: vec![0, 1, 16, 15],
            q: 1. / 256.,
            z_base,
            max_height: 256.,
            ground_z: Some(899.109),
            complete: true,
            paths: vec![],
        };
        let session = Session::new(&dir).unwrap();
        Terrain::finished(plan, center, 2048, &built, &session, |_| None).unwrap()
    }

    /// Sent by server/earthd.py with one session name for all, byte for byte the
    /// same at 5390f8a3 and c329067d: a first block, and a next one that
    /// had to wait. Its roads, land cover and heights are synthetic.
    const REFRESHES: &str = include_str!("../../tests/fixtures/terrain_refresh.jsonl");

    #[test]
    fn a_refresh_is_the_message_of_the_python_server() {
        let plan = plan();
        let first = finished(Some(&plan), (0., 0.), "hm_1_0_0_1", 792.);
        let next = finished(None, (512., 512.), "hm_1_512_512_5", 840.);
        let ours = [first.refresh(1, 2).unwrap(), next.refresh(1, 5).unwrap()];
        let ours: Vec<_> = ours.iter().map(|message| message.get()).collect();
        assert_eq!(ours, REFRESHES.lines().collect::<Vec<_>>());
    }

    #[test]
    fn a_refresh_has_the_fields_of_the_answer_and_a_higher_ticket() {
        let plan = plan();
        let raw = build(&plan, &seam()).unwrap();
        let first = finished(Some(&plan), (0., 0.), "hm_1_0_0_1", 792.);
        let next = finished(None, (512., 0.), "hm_1_512_0_2", 840.);

        let mut files = BlockFiles::default();
        let mut hold = |t: &Terrain| files.hold("game".into(), vec![t.ter.clone()]);
        let tickets = [&raw, &first, &next, &next].map(&mut hold);
        assert!(tickets.is_sorted_by(|a, b| a < b), "{tickets:?}");
        // The raw files stay until the game has let go of their own ticket.
        assert!(files.retire(vec![raw.ter.clone()]).is_empty());
        assert_eq!(
            files.release("game", vec![tickets[0]]),
            std::slice::from_ref(&raw.ter)
        );

        // The block of an answer is the same as that of a refresh.
        let reply = first.reply(&plan, 1, Some(tickets[1]), None).unwrap();
        let refresh = first.refresh(1, tickets[1]).unwrap();
        let block = refresh
            .get()
            .strip_prefix(r#"{"type":"terrain_refresh","anchorId":1,"#)
            .unwrap();
        assert!(reply
            .get()
            .contains(&format!(r#""terrain":{{{block},"provisional":false"#)));
        let reply = next.follow_reply(&json!("r"), 1, tickets[2]).unwrap();
        let refresh = next.refresh(1, tickets[2]).unwrap();
        let named = refresh
            .get()
            .replacen("_refresh\"", "_ready\",\"requestId\":\"r\"", 1);
        assert_eq!(reply.get(), named);
    }

    #[test]
    fn only_a_finished_block_with_valid_numbers_is_a_refresh() {
        let raw = build(&plan(), &seam()).unwrap();
        assert_eq!(raw.refresh(1, 2).unwrap_err(), Error::UnsupportedRequest);
        let next = finished(None, (512., 0.), "hm_1_512_0_2", 840.);
        for (aid, ticket) in [(0, 1), (1, 0), (1 << 53, 1), (1, 1 << 53)] {
            assert_eq!(next.refresh(aid, ticket).unwrap_err(), Error::InvalidId);
        }
    }
}

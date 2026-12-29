//! Apply the negotiated world streams to a live earthd.Connection. Until the
//! trackers move to the standalone host, they own the side effects of each change.
mod core;

use self::core::{Far, Offer, Roads, Session};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt};

type Obj<'py> = Bound<'py, PyAny>;

struct Fields<'a, 'py>(&'a Bound<'py, PyDict>);

impl Fields<'_, '_> {
    fn flag(&self, key: &str) -> PyResult<bool> {
        Ok(self.0.get_item(key)?.is_some_and(|v| v.is(&PyBool::new(v.py(), true))))
    }

    // These two flags have always required exact integers. The other protocol
    // versions accept a Lua double or a boolean that compares equal to 1.
    fn exact_one(&self, key: &str) -> PyResult<bool> {
        let Some(v) = self.0.get_item(key)? else {
            return Ok(false);
        };
        Ok(v.is_exact_instance_of::<PyInt>() && v.eq(1)?)
    }

    fn matches(&self, key: &str, version: u32) -> PyResult<bool> {
        self.0.get_item(key)?.map_or(Ok(false), |v| v.eq(version))
    }
}

struct Live<'a, 'py> {
    conn: &'a Obj<'py>,
    server: Obj<'py>,
    reply: &'a Bound<'py, PyDict>,
    versions: &'a Bound<'py, PyDict>,
    vegetation: &'a Obj<'py>,
    geo_per_pose: u32,
    road_tracker: &'a Obj<'py>,
    horizon_on: &'a Obj<'py>,
    plants_on: &'a Obj<'py>,
}

impl Live<'_, '_> {
    fn echo(&self, key: &str, enabled: bool) -> PyResult<()> {
        if enabled {
            self.reply.set_item(
                key,
                self.versions
                    .get_item(key)?
                    .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key.to_owned()))?,
            )?;
        }
        Ok(())
    }
    fn state(&self, key: &str) -> PyResult<bool> {
        self.conn.getattr(key)?.is_truthy()
    }
}

impl Session for Live<'_, '_> {
    type Error = PyErr;

    fn vegetation(&mut self, flat: bool, geo: bool) -> PyResult<()> {
        self.conn.setattr("veg_flat", flat)?;
        let old = self.conn.getattr("veg")?;
        if old.getattr("geo")?.is_truthy()? != geo {
            old.call_method0("close")?;
            let per = if geo && !self.server.getattr("road_pool")?.is_none() {
                self.geo_per_pose
            } else {
                self.vegetation.getattr("BUILD_PER_POSE")?.extract()?
            };
            let kw = PyDict::new(self.conn.py());
            kw.set_item("per_pose", per)?;
            kw.set_item("geo", geo)?;
            let tracker = self
                .vegetation
                .getattr("Tracker")?
                .call((old.getattr("send_m")?, old.getattr("drop_m")?), Some(&kw))?;
            self.conn.setattr("veg", tracker)?;
        }
        self.echo("geoTiles", geo)
    }

    fn traffic_available(&self) -> PyResult<bool> {
        Ok(self.server.getattr("traffic")?.is_truthy()?
            && !self.server.getattr("mapdata")?.is_none()
            && !self.server.getattr("far_bld_pool")?.is_none())
    }

    fn traffic(&mut self, capable: bool) -> PyResult<()> {
        self.conn.setattr("traffic_visuals", capable)?;
        self.conn.setattr("traffic_on", false)?;
        self.echo("trafficVisuals", capable)
    }

    fn roads_available(&self) -> PyResult<bool> {
        self.server.call_method0("roads_geo_ok")?.is_truthy()
    }

    fn roads(&mut self, mode: Roads, patch: bool) -> PyResult<()> {
        let previous = Roads {
            geo: self.state("road_geo")?,
            pieces: self.state("deck_pieces")?,
        };
        if self.server.hasattr("roadstate")? {
            let state = self.server.getattr("roadstate")?;
            if !state.is_none() {
                let old = self.conn.hasattr("road_patch")? && self.state("road_patch")?;
                self.conn.setattr("road_patch", patch)?;
                if mode.reskin(previous, old, patch) {
                    self.conn.getattr("roads")?.call_method0("reskin")?;
                }
                if patch {
                    self.reply.set_item("roadPatch", 1)?;
                } else {
                    state.call_method1("drop_connection", (self.conn,))?;
                }
            }
        }
        if previous != mode {
            self.conn.setattr("deck_pieces", mode.pieces)?;
            self.conn.setattr("road_geo", mode.geo)?;
            self.conn.getattr("roads")?.call_method0("close")?;
            self.conn.setattr("roads", self.road_tracker.call1((self.conn,))?)?;
        }
        self.echo("roadGeo", mode.geo)
    }

    fn far_available(&self) -> PyResult<bool> {
        self.server.call_method0("far_geo_ok")?.is_truthy()
    }

    fn horizon_available(&self) -> PyResult<bool> {
        self.horizon_on.call1((self.server.getattr("mapdata")?,))?.is_truthy()
    }

    fn far(&mut self, mode: Far) -> PyResult<()> {
        if mode.geo != self.state("far_geo")?
            || mode.pack != self.state("far_pack")?
            || mode.horizon != self.state("far_hz")?
        {
            self.conn.setattr("far_pack", mode.pack)?;
            self.conn.setattr("far_hz", mode.horizon)?;
            self.conn.call_method1("make_far_trackers", (mode.geo,))?;
        }
        self.echo("farGeo", mode.geo)?;
        self.echo("farPack", mode.pack)?;
        self.echo("farHz", mode.horizon)
    }

    fn turbines(&mut self, geo: bool) -> PyResult<()> {
        self.conn.setattr("turbine_geo", geo)?;
        self.echo("turbineGeo", geo)
    }

    fn plants_available(&self) -> PyResult<bool> {
        self.plants_on.call0()?.is_truthy()
    }

    fn plants(&mut self, geo: bool) -> PyResult<()> {
        self.conn.setattr("plant_geo", geo)?;
        self.echo("plantGeo", geo)
    }

    fn terrain(&mut self, ready_set: bool, deck_guard: bool) -> PyResult<()> {
        self.conn.setattr("ready_set", ready_set)?;
        self.conn.setattr("deck_guard", deck_guard)
    }

    fn global_available(&self) -> PyResult<bool> {
        Ok(self.server.getattr("global_far")?.is_truthy()?
            && self.server.getattr("layout")?.getattr("mesh")?.is_truthy()?)
    }

    fn global(&mut self, geo: bool) -> PyResult<()> {
        self.conn.setattr("global_far", geo)?;
        self.echo("globalFar", geo)
    }
}

// No connection or Python references survive the handoff to dispatch.
#[pyclass(frozen, module = "earthfast")]
struct Pending {
    offer: Offer,
    geo: bool,
}

// Borrow the same live context on both sides of the swap_gen assignment.
type Context<'py> = (
    Obj<'py>,
    Bound<'py, PyDict>,
    Bound<'py, PyDict>,
    Obj<'py>,
    u32,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);

fn live<'a, 'py>(ctx: &'a Context<'py>) -> PyResult<Live<'a, 'py>> {
    let (conn, reply, versions, vegetation, per, road_tracker, horizon_on, plants_on) = ctx;
    Ok(Live {
        conn,
        server: conn.getattr("s")?,
        reply,
        versions,
        vegetation,
        geo_per_pose: *per,
        road_tracker,
        horizon_on,
        plants_on,
    })
}

#[pymethods]
impl Pending {
    fn finish(&self, ctx: Context<'_>, packs_enabled: bool) -> PyResult<()> {
        self.offer.finish(&mut live(&ctx)?, self.geo, packs_enabled)
    }
}

#[pyfunction]
fn world_hello(msg: &Bound<'_, PyDict>, ctx: Context<'_>) -> PyResult<(Pending, bool)> {
    let mut session = live(&ctx)?;
    let versions = session.versions;
    let f = Fields(msg);
    let version = |key: &str| -> PyResult<bool> {
        f.matches(
            key,
            versions
                .get_item(key)?
                .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key.to_owned()))?
                .extract()?,
        )
    };
    let offer = Offer {
        flat: f.flag("vegFlat")?,
        geo: version("geoTiles")?,
        traffic: version("trafficVisuals")?,
        deck_pieces: f.exact_one("deckPieces")?,
        swap_gen: f.matches("swapGen", 1)?,
        roads: version("roadGeo")?,
        patch: f.exact_one("roadPatch")?,
        far: version("farGeo")?,
        pack: version("farPack")?,
        horizon: version("farHz")?,
        turbines: version("turbineGeo")?,
        plants: version("plantGeo")?,
        ready_set: f.matches("readySet", 1)?,
        deck_guard: version("deckGuard")?,
        global: version("globalFar")?,
    };
    let geo_enabled = session.server.getattr("geo_tiles")?.is_truthy()?;
    let geo = offer.begin(&mut session, geo_enabled)?;
    let swap = offer.swap_gen;
    Ok((Pending { offer, geo }, swap))
}

#[pyfunction]
fn traffic_visuals(conn: &Obj<'_>, msg: &Bound<'_, PyDict>) -> PyResult<()> {
    let f = Fields(msg);
    let (on, reset) = core::traffic_request(
        conn.getattr("traffic_visuals")?.is_truthy()?,
        f.flag("enabled")?,
        f.flag("reset")?,
    );
    conn.setattr("traffic_on", on)?;
    if reset {
        for stream in ["distant_traffic", "distant_traffic_far"] {
            conn.getattr(stream)?.getattr("sent")?.call_method0("clear")?;
        }
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORLD_HELLO_ABI", 1)?;
    m.add_function(wrap_pyfunction!(world_hello, m)?)?;
    m.add_function(wrap_pyfunction!(traffic_visuals, m)?)
}

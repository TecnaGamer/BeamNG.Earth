//! Single-consumer world session loop on the game's framed TCP transport.
//! The service owns its session state. The host releases each frame only
//! after dispatch so slow clients cannot bypass per-socket flow control.
use earth_transport::{frame, End, Ev, Host, Options, StartError, WireCore};
use earth_world::host::{
    requests::{self, Route},
    stream::{Inbox, Read},
};
use serde_json::{Map, Value};
use std::{
    collections::BTreeMap,
    net::{Ipv4Addr, TcpListener},
    sync::Arc,
    time::Duration,
};

#[cfg(any(feature = "wet-roads", feature = "worldcover"))]
pub mod climate;
#[cfg(feature = "worldcover")]
pub mod cover;
#[cfg(feature = "map-tiles")]
pub mod cells;
#[cfg(feature = "country-bands")]
#[path = "../../src/countrymap/bands.rs"]
pub mod borders;
pub mod elevation;
pub mod ground;
pub mod jobs;
pub mod leases;
#[cfg(feature = "map-tiles")]
#[path = "../../src/pmtiles/native.rs"]
pub mod pmtiles;
#[cfg(feature = "map-tiles")]
pub mod road_tiles;
#[cfg(feature = "map-tiles")]
pub mod map_archive;
#[cfg(feature = "map-tiles")]
pub mod map_bytes;
#[cfg(feature = "map-tiles")]
pub mod map_layers;
#[cfg(feature = "map-tiles")]
pub mod map_store;
#[cfg(feature = "map-tiles")]
#[path = "../../src/pmtiles_fetch/core.rs"]
pub mod tile_plan;
#[cfg(feature = "snowpack-reader")]
pub mod pack;
#[path = "../../src/snow.rs"]
pub mod snow;
#[cfg(feature = "snowpack-reader")]
#[path = "../../src/snowfield.rs"]
pub mod snowfield;
#[cfg(feature = "snowpack-reader")]
#[path = "../../src/snowobs/bands.rs"]
pub mod snowobs;
#[cfg(feature = "snowpack-reader")]
#[path = "../../src/snowpack.rs"]
pub mod snowpack;
#[cfg(not(feature = "snowpack-reader"))]
#[path = "../../src/snowpack/calendar.rs"]
mod snowpack;
#[path = "../../src/snowroad/appearance.rs"]
pub mod snowroad;
pub mod states;
pub mod streams;
mod workers;
pub mod weather;
pub mod world;

pub type Message = Map<String, Value>;

/// Calls are serialized. Long-running work belongs on a worker. Use the
/// connection ID to correlate results, including after a reconnect.
pub trait Service {
    type Session;
    fn connected(&mut self, id: u64) -> Self::Session;
    fn dispatch(
        &mut self,
        id: u64,
        session: &mut Self::Session,
        kind: &str,
        route: Option<Route>,
        msg: &Message,
        reply: Reply<'_>,
    ) -> Action;
    fn disconnected(&mut self, id: u64, session: Self::Session, error: Option<End>);
}

/// A reconnect can retire a different socket before the next message in
/// the same batch. The transport still owns the old socket's I/O threads.
pub enum Action {
    Continue,
    Replace(u64),
    Abort(Option<u64>),
}

/// A completed job can race a reconnect or a slow consumer. Only a
/// blocked send should be retried for the original connection.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SendError {
    Disconnected,
    Blocked,
    TooLarge(usize),
}

#[derive(Clone, Copy)]
pub struct Reply<'a>(&'a WireCore);
impl Reply<'_> {
    /// Queue the service's JSON in its original field order.
    pub fn send(&self, payload: &serde_json::value::RawValue) -> Result<(), SendError> {
        let data = payload.get().as_bytes();
        if data.len() > frame::MAX_FRAME {
            return Err(SendError::TooLarge(data.len()));
        }
        self.0.write_owned(frame::frame(data));
        Ok(())
    }
}

struct Client<S> {
    session: S,
    wire: Arc<WireCore>,
    inbox: Inbox<Vec<u8>, End>,
    blocked: bool,
    ground: workers::Pending,
}

pub struct Server<T: Service> {
    host: Host,
    clients: BTreeMap<u64, Client<T::Session>>,
    service: T,
    ground: Option<workers::Pool<T>>,
}

impl<T: Service> Server<T> {
    /// Game connections are always local, including on BeamMP sessions.
    pub fn bind(port: u16, options: Options, service: T) -> Result<Self, StartError> {
        let listener =
            TcpListener::bind((Ipv4Addr::LOCALHOST, port)).map_err(StartError::Address)?;
        Ok(Self {
            host: Host::start(listener, options)?,
            clients: BTreeMap::new(),
            service,
            ground: None,
        })
    }

    pub fn port(&self) -> u16 {
        self.host.port()
    }
    pub fn connections(&self) -> usize {
        self.clients.len()
    }
    /// Apply a completed job or a timer on the same thread as dispatch.
    pub fn service_mut(&mut self) -> &mut T {
        &mut self.service
    }

    pub fn service(&self) -> &T {
        &self.service
    }

    /// Deliver a completed job to its original session. A stale ID cannot
    /// address the new connection even when the same game has reconnected.
    pub fn send(
        &mut self,
        id: u64,
        payload: &serde_json::value::RawValue,
    ) -> Result<(), SendError> {
        let client = self.clients.get_mut(&id).ok_or(SendError::Disconnected)?;
        if client.wire.is_closing() {
            return Err(SendError::Disconnected);
        }
        if client.blocked {
            return Err(SendError::Blocked);
        }
        Reply(&client.wire).send(payload)?;
        client.blocked = client.wire.drain_wait();
        Ok(())
    }

    /// Sleep on the transport's condition variable until work or a timer.
    pub fn poll(&mut self, timeout: Duration) -> usize {
        if !self.host.is_serving() {
            return 0;
        }
        let batch = self.host.wait(timeout);
        let n = batch.len();
        for event in batch {
            let id = match event {
                Ev::Connect(wire) => {
                    let id = wire.id;
                    self.clients.insert(
                        id,
                        Client {
                            session: self.service.connected(id),
                            wire,
                            inbox: Inbox::new(),
                            blocked: false,
                            ground: Default::default(),
                        },
                    );
                    continue;
                }
                Ev::Frame(id, payload, _) => {
                    if let Some(client) = self.clients.get_mut(&id) {
                        client.inbox.frames.push_back(payload)
                    }
                    id
                }
                Ev::End(id, error) => {
                    if let Some(client) = self.clients.get_mut(&id) {
                        if error.as_ref().is_some_and(|e| !e.protocol) {
                            client.blocked = false
                        }
                        client.inbox.finish(error.map(|e| {
                            let protocol = e.protocol;
                            (e, protocol)
                        }));
                    }
                    id
                }
                Ev::Drained(id) => {
                    if let Some(client) = self.clients.get_mut(&id) {
                        client.blocked = false
                    }
                    id
                }
            };
            self.process(id);
        }
        n + self.completed()
    }

    fn supersede(&mut self, id: u64) {
        if let Some(previous) = self.clients.remove(&id) {
            if let Some(pool) = self.ground.as_mut() {
                pool.retire(id, &previous.ground);
            }
            previous.wire.abort();
            self.service.disconnected(id, previous.session, None);
        }
    }

    fn process(&mut self, id: u64) {
        let end = loop {
            let Some(client) = self.clients.get_mut(&id) else {
                return;
            };
            if client.blocked {
                return;
            }
            if let Some(payload) = client.ground.replies.pop_front() {
                if Reply(&client.wire).send(&payload).is_err() {
                    client.wire.abort();
                    break None;
                }
                client.blocked = client.wire.drain_wait();
                continue;
            }
            if client.ground.waiting && !client.inbox.ended {
                return;
            }
            let data = match client.inbox.read(false) {
                Read::Frame(data) => data,
                Read::Wait | Read::Concurrent => return,
                Read::Failed(e) => break Some(e.clone()),
                Read::Eof => break None,
            };
            let size = data.len() + frame::HEADER;
            let result = match serde_json::from_slice::<Value>(&data) {
                Ok(Value::Object(obj)) if obj.get("type").is_some_and(Value::is_string) => {
                    let kind = obj["type"].as_str().unwrap();
                    let route = if kind == "pose" {
                        None
                    } else {
                        requests::route(kind)
                    };
                    if let Some(pool) = self.ground.as_mut().filter(|_| kind == "ground") {
                        if client.inbox.ended {
                            // A session ending with outstanding work cannot receive its answers.
                            client.wire.consumed(size);
                            continue;
                        }
                        if pool.available == 0 || client.ground.running >= workers::PER_CLIENT {
                            client.ground.press(obj.get("anchorId"));
                            client.inbox.frames.push_front(data);
                            client.ground.waiting = true;
                            pool.waiting.push_back(id);
                            return;
                        }
                        let lookup = |key| (pool.lookup)(&self.service, &client.session, key);
                        let ok = match ground::prepare(&obj, lookup, true) {
                            Ok(job) => pool.start(id, &mut client.ground, job),
                            Err(response) => Reply(&client.wire).send(&response).is_ok(),
                        };
                        client.wire.consumed(size);
                        if !ok {
                            client.wire.abort();
                            break None;
                        }
                        client.blocked = client.wire.drain_wait();
                        continue;
                    }
                    let action = self.service.dispatch(
                        id,
                        &mut client.session,
                        kind,
                        route,
                        &obj,
                        Reply(&client.wire),
                    );
                    Ok(action)
                }
                Ok(_) => Err("frame is not an object with a 'type'".to_owned()),
                Err(e) => Err(format!("bad JSON frame: {e}")),
            };
            client.wire.consumed(size);
            match result {
                Err(text) => {
                    break Some(End {
                        protocol: true,
                        errno: None,
                        text,
                    })
                }
                Ok(Action::Abort(replaced)) => {
                    client.wire.abort();
                    if let Some(old) = replaced.filter(|old| *old != id) {
                        self.supersede(old);
                    }
                    break None;
                }
                Ok(Action::Replace(old)) if old != id => {
                    // The service has already transferred ownership. Retire
                    // the previous socket even if its writer is paused.
                    client.blocked = client.wire.drain_wait();
                    self.supersede(old);
                    // A second dispatch can be pending after a drain. Resume
                    // via the outer loop without recursing on client input.
                    continue;
                }
                _ => {}
            }
            client.blocked = client.wire.drain_wait();
        };
        let client = self.clients.remove(&id).expect("processed socket");
        if let Some(pool) = self.ground.as_mut() {
            pool.retire(id, &client.ground);
        }
        client.wire.close();
        self.service.disconnected(id, client.session, end);
    }

    pub fn shutdown(&mut self) {
        if !self.host.is_serving() {
            return;
        }
        self.host.shutdown();
        // Readers have exited. Drop any frames that arrived between the
        // last poll and shutdown, including unclaimed Connect events.
        drop(self.host.take());
        for (id, client) in std::mem::take(&mut self.clients) {
            self.service.disconnected(id, client.session, None);
        }
        self.ground.take();
    }
}

impl<T: Service> Drop for Server<T> {
    fn drop(&mut self) {
        self.shutdown()
    }
}

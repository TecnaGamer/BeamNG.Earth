//! Blocking direct TCP and verified TLS. Every syscall made inside rustls also
//! recomputes its remaining time, including partial records during the handshake.
use super::super::limits::before;
use crate::urlrule::{CheckedAddr, CheckedTarget};
use rustls::{pki_types::ServerName, ClientConfig, ClientConnection, RootCertStore, Stream};
use std::{
    io::{self, Read, Write},
    net::TcpStream,
    sync::{Arc, LazyLock},
    time::Instant,
};

pub trait Connection {
    /// Duplicate the connected socket so stopping a slot can interrupt TLS and I/O.
    fn shutdown_socket(&self) -> io::Result<Option<TcpStream>> {
        Ok(None)
    }
    fn start_tls(&mut self, target: &CheckedTarget, deadline: Instant) -> io::Result<()>;
    fn write_request(&mut self, bytes: &[u8], deadline: Instant) -> io::Result<()>;
    fn read(&mut self, bytes: &mut [u8], deadline: Instant) -> io::Result<usize>;
}
pub trait Transport {
    type Connection: Connection;
    fn connect(&self, addr: CheckedAddr, deadline: Instant) -> io::Result<Self::Connection>;
    fn now(&self) -> Instant {
        Instant::now()
    }
    fn wait_until(&self, until: Instant) {
        std::thread::sleep(until.saturating_duration_since(self.now()));
    }
}

#[derive(Clone)]
pub struct TcpTransport(Arc<ClientConfig>);
impl TcpTransport {
    pub fn new() -> io::Result<Self> {
        static CONFIG: LazyLock<Result<Arc<ClientConfig>, rustls::Error>> = LazyLock::new(|| {
            let roots = RootCertStore {
                roots: webpki_roots::TLS_SERVER_ROOTS.to_vec(),
            };
            let config = ClientConfig::builder_with_provider(Arc::new(
                rustls::crypto::ring::default_provider(),
            ))
            .with_safe_default_protocol_versions()?
            .with_root_certificates(roots)
            .with_no_client_auth();
            Ok(Arc::new(config))
        });
        CONFIG.clone().map(Self).map_err(io::Error::other)
    }
    pub(super) fn handshake(
        &self,
        target: &CheckedTarget,
        wire: &mut (impl Read + Write),
    ) -> io::Result<ClientConnection> {
        let identity =
            ServerName::try_from(target.url().host().to_owned()).map_err(io::Error::other)?;
        let mut tls = ClientConnection::new(self.0.clone(), identity).map_err(io::Error::other)?;
        while tls.is_handshaking() {
            if tls.complete_io(wire)? == (0, 0) && tls.is_handshaking() {
                return Err(io::ErrorKind::UnexpectedEof.into());
            }
        }
        Ok(tls)
    }
}
struct Socket {
    tcp: TcpStream,
    deadline: Instant,
}
// SO_RCVTIMEO/SO_SNDTIMEO report WouldBlock on Unix. Report the same
// deadline error on both platforms and keep it distinct from budget refusal.
fn socket_error(e: io::Error) -> io::Error {
    if e.kind() == io::ErrorKind::WouldBlock {
        io::ErrorKind::TimedOut.into()
    } else {
        e
    }
}
impl Read for Socket {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        self.tcp
            .set_read_timeout(Some(before(Instant::now(), self.deadline)?))?;
        self.tcp.read(out).map_err(socket_error)
    }
}
impl Write for Socket {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        self.tcp
            .set_write_timeout(Some(before(Instant::now(), self.deadline)?))?;
        self.tcp.write(bytes).map_err(socket_error)
    }
    fn flush(&mut self) -> io::Result<()> {
        self.tcp.flush()
    }
}

pub struct TcpConnection {
    socket: Socket,
    transport: TcpTransport,
    tls: Option<ClientConnection>,
}
impl Transport for TcpTransport {
    type Connection = TcpConnection;
    fn connect(&self, addr: CheckedAddr, deadline: Instant) -> io::Result<TcpConnection> {
        let tcp =
            TcpStream::connect_timeout(&addr.socket_addr(), before(Instant::now(), deadline)?)?;
        Ok(TcpConnection {
            socket: Socket { tcp, deadline },
            transport: self.clone(),
            tls: None,
        })
    }
}
impl Connection for TcpConnection {
    fn shutdown_socket(&self) -> io::Result<Option<TcpStream>> {
        self.socket.tcp.try_clone().map(Some)
    }
    fn start_tls(&mut self, target: &CheckedTarget, deadline: Instant) -> io::Result<()> {
        self.socket.deadline = deadline;
        let tls = self.transport.handshake(target, &mut self.socket)?;
        self.tls = Some(tls);
        Ok(())
    }
    fn write_request(&mut self, bytes: &[u8], deadline: Instant) -> io::Result<()> {
        self.socket.deadline = deadline;
        if let Some(tls) = &mut self.tls {
            let mut stream = Stream::new(tls, &mut self.socket);
            stream.write_all(bytes)?;
            stream.flush()
        } else {
            self.socket.write_all(bytes)
        }
    }
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> io::Result<usize> {
        self.socket.deadline = deadline;
        if let Some(tls) = &mut self.tls {
            Stream::new(tls, &mut self.socket).read(out)
        } else {
            self.socket.read(out)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn independent_transports_share_the_tls_config() -> io::Result<()> {
        let a = TcpTransport::new()?;
        let b = TcpTransport::new()?;
        assert!(Arc::ptr_eq(&a.0, &b.0));
        Ok(())
    }
}

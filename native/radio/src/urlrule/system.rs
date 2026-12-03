//! The sole system name lookup. It produces IPs for the URL rule, never sockets.
use super::{Resolver, UrlError, DNS_TIMEOUT, MAX_DNS_ADDRS, MAX_URL_BYTES};
use std::net::{IpAddr, ToSocketAddrs};
use std::sync::{
    atomic::{AtomicUsize, Ordering},
    mpsc, Once,
};
use std::time::Instant;

#[allow(unsafe_code)]
mod interfaces;

pub struct SystemResolver;

static WORKERS: AtomicUsize = AtomicUsize::new(0);

struct Worker;
impl Drop for Worker {
    fn drop(&mut self) {
        WORKERS.fetch_sub(1, Ordering::Relaxed);
    }
}

fn on_worker<F>(deadline: Instant, lookup: F) -> Result<Vec<IpAddr>, UrlError>
where
    F: FnOnce() -> Result<Vec<IpAddr>, UrlError> + Send + 'static,
{
    let deadline = deadline.min(Instant::now() + DNS_TIMEOUT);
    if Instant::now() >= deadline {
        return Err(UrlError::Timeout);
    }
    WORKERS
        .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |n| {
            (n < 4).then_some(n + 1)
        })
        .map_err(|_| UrlError::Dns)?;
    let permit = Worker;
    let (tx, rx) = mpsc::sync_channel(1);
    std::thread::Builder::new()
        .name("radio-dns".into())
        .spawn(move || {
            let _permit = permit;
            // A blocked getaddrinfo retains its permit even after the caller leaves.
            if Instant::now() < deadline {
                let _ = tx.send(lookup());
            }
        })
        .map_err(|_| UrlError::Dns)?;
    let answer = rx
        .recv_timeout(deadline.saturating_duration_since(Instant::now()))
        .map_err(|e| match e {
            mpsc::RecvTimeoutError::Timeout => UrlError::Timeout,
            mpsc::RecvTimeoutError::Disconnected if Instant::now() >= deadline => UrlError::Timeout,
            _ => UrlError::Dns,
        })?;
    if Instant::now() >= deadline {
        return Err(UrlError::Timeout);
    }
    answer
}

impl Resolver for SystemResolver {
    fn local_addresses(&self, report: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
        static WARN: Once = Once::new();
        interfaces::visit(report).inspect_err(|_| {
            WARN.call_once(|| {
                // A diagnostic failure must leave the original refusal intact.
                use std::io::Write;
                let _ = writeln!(
                    std::io::stderr().lock(),
                    "Earth Radio could not enumerate local interface prefixes. Station connections are refused until enumeration succeeds."
                );
            });
        })
    }

    #[expect(
        clippy::disallowed_methods,
        reason = "getaddrinfo only on the bounded DNS worker; every answer goes back through StreamUrl::check"
    )]
    fn resolve(
        &self,
        absolute_name: &str,
        deadline: Instant,
        report: &mut dyn FnMut(IpAddr),
    ) -> Result<(), UrlError> {
        if absolute_name.len() > MAX_URL_BYTES || !absolute_name.ends_with('.') {
            return Err(UrlError::Host);
        }
        let name = absolute_name.to_owned();
        let ips = on_worker(deadline, move || {
            let mut ips = Vec::new();
            for addr in (name.as_str(), 0)
                .to_socket_addrs()
                .map_err(|_| UrlError::Dns)?
            {
                if ips.len() == MAX_DNS_ADDRS {
                    return Err(UrlError::TooManyAddresses);
                }
                ips.push(addr.ip());
            }
            Ok(ips)
        })?;
        ips.into_iter().for_each(report);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::{Arc, Barrier},
        time::Duration,
    };

    #[test]
    fn caller_times_out_and_late_workers_keep_the_four_worker_bound() {
        let released = Arc::new(Barrier::new(5));
        let (started_tx, started_rx) = mpsc::channel();
        let (done_tx, done_rx) = mpsc::channel();
        std::thread::scope(|s| {
            for _ in 0..4 {
                let gate = released.clone();
                let started = started_tx.clone();
                let done = done_tx.clone();
                s.spawn(move || {
                    let result = on_worker(Instant::now() + Duration::from_secs(8), move || {
                        started.send(()).unwrap();
                        gate.wait();
                        Ok(vec![IpAddr::from([8, 8, 8, 8])])
                    });
                    done.send(result).unwrap();
                });
            }
            for _ in 0..4 {
                started_rx.recv_timeout(Duration::from_secs(2)).unwrap();
            }
            for _ in 0..4 {
                assert_eq!(
                    done_rx
                        .recv_timeout(DNS_TIMEOUT + Duration::from_secs(2))
                        .unwrap(),
                    Err(UrlError::Timeout)
                );
            }
            assert_eq!(
                on_worker(Instant::now() + DNS_TIMEOUT, || panic!("fifth lookup ran")),
                Err(UrlError::Dns)
            );
            released.wait();
        });
        let end = Instant::now() + Duration::from_secs(2);
        while WORKERS.load(Ordering::Relaxed) != 0 && Instant::now() < end {
            std::thread::yield_now();
        }
        assert_eq!(
            on_worker(end, || Ok(vec![IpAddr::from([1, 1, 1, 1])])).unwrap(),
            [IpAddr::from([1, 1, 1, 1])]
        );
    }
}

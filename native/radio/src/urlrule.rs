//! Stream URL validation for directory ingest and checked, direct HTTP(S)
//! connections. No socket or system resolver is used here. Only this module
//! constructs the address tokens consumed by the stream transport.
mod idna;
#[cfg(feature = "stream")]
mod system;
#[cfg(feature = "stream")]
pub use system::SystemResolver;

use std::fmt;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::time::{Duration, Instant};

pub const MAX_URL_BYTES: usize = 2048;
pub const MAX_REDIRECTS: usize = 5;
pub const DNS_TIMEOUT: Duration = Duration::from_secs(3);
/// Refuse the entire answer on overflow, even if the first addresses are public.
pub const MAX_DNS_ADDRS: usize = 64;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum UrlError {
    Length,
    Syntax,
    Scheme,
    Downgrade,
    Host,
    Port,
    NonPublic,
    LocalAddresses,
    Dns,
    Timeout,
    TooManyAddresses,
    RedirectLoop,
    TooManyRedirects,
}
impl fmt::Display for UrlError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "stream URL refused ({self:?})")
    }
}
impl std::error::Error for UrlError {}

/// Report every A/AAAA answer for the absolute DNS name (includes the root
/// dot), or fail. The S3 resolver must return by the deadline and report an
/// error on truncation. Yield addresses incrementally to bound storage.
pub trait Resolver {
    /// Visit each assigned interface address and its on-link prefix length.
    /// Offline resolvers can supply a fixture snapshot here.
    fn local_addresses(&self, report: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError>;

    fn resolve(
        &self,
        absolute_name: &str,
        deadline: Instant,
        report: &mut dyn FnMut(IpAddr),
    ) -> Result<(), UrlError>;
}

/// A transport can consume a checked address but cannot mint one.
/// ```compile_fail
/// use radio::urlrule::CheckedAddr;
/// use std::net::{Ipv4Addr, SocketAddr};
/// let raw = SocketAddr::from((Ipv4Addr::LOCALHOST, 80));
/// let unchecked = CheckedAddr(raw);
/// ```
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct CheckedAddr(SocketAddr);
impl CheckedAddr {
    /// Connect the socket to this literal address. No name lookup is needed.
    pub fn socket_addr(self) -> SocketAddr {
        self.0
    }
}

/// DNS identity and pinned addresses belong to the same checked open.
/// ```compile_fail
/// use radio::urlrule::{CheckedTarget, StreamUrl};
/// let url = StreamUrl::parse("https://radio.example").unwrap();
/// let unchecked = CheckedTarget { url, addrs: vec![], previous: vec![] };
/// ```
#[derive(Clone, Debug)]
pub struct CheckedTarget {
    url: StreamUrl,
    addrs: Vec<CheckedAddr>,
    previous: Vec<StreamUrl>,
}
impl CheckedTarget {
    pub fn url(&self) -> &StreamUrl {
        &self.url
    }
    pub fn addrs(&self) -> &[CheckedAddr] {
        &self.addrs
    }
    pub fn redirect_count(&self) -> usize {
        self.previous.len()
    }

    /// Check one Location for this open, including a fresh DNS check even if
    /// only the path changed. Fragment-only changes are same-resource loops.
    pub fn redirect(&self, location: &str, resolver: &dyn Resolver) -> Result<Self, UrlError> {
        if self.previous.len() >= MAX_REDIRECTS {
            return Err(UrlError::TooManyRedirects);
        }
        let next = self.url.join(location)?;
        if self.url == next || self.previous.contains(&next) {
            return Err(UrlError::RedirectLoop);
        }
        let mut target = next.check(resolver)?;
        target.previous.clone_from(&self.previous);
        target.previous.push(self.url.clone());
        Ok(target)
    }
}

// Fetch Standard, "bad port" table. Match numbers after decimal parsing.
fn allowed_port(port: u16) -> bool {
    !matches!(port, 0 | 1 | 7 | 9 | 11 | 13 | 15 | 17 | 19..=23 | 25 | 37 | 42 | 43 |
        53 | 69 | 77 | 79 | 87 | 95 | 101..=104 | 109..=111 | 113 | 115 | 117 | 119 | 123 |
        135 | 137 | 139 | 143 | 161 | 179 | 389 | 427 | 465 | 512..=515 | 526 | 530..=532 |
        540 | 548 | 554 | 556 | 563 | 587 | 601 | 636 | 989 | 990 | 993 | 995 | 1719 | 1720 |
        1723 | 2049 | 3659 | 4045 | 4190 | 5060 | 5061 | 6000 | 6566 | 6665..=6669 |
        6679 | 6697 | 10080)
}

fn public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => !matches!(
            v4.octets(),
            [0 | 10 | 127 | 224..=255, ..]
                | [100, 64..=127, ..]
                | [168, 63, 129, 16] // Azure platform virtual IP
                | [169, 254, ..]
                | [172, 16..=31, ..]
                | [192, 0, 0 | 2, _]
                | [192, 88, 99, _]
                | [192, 168, ..]
                | [198, 18 | 19, ..]
                | [198, 51, 100, _]
                | [203, 0, 113, _]
        ),
        IpAddr::V6(v6) => {
            let [a, b, ..] = v6.segments();
            // Native global unicast only. Exclude the IETF protocol block
            // (including Teredo and benchmarking), documentation and 6to4.
            (0x2000..=0x3fff).contains(&a)
                && !(a == 0x2001 && (b < 0x0200 || b == 0x0db8))
                && a != 0x2002
                && !(a == 0x3fff && b < 0x1000)
        }
    }
}

fn public_literal(ip: IpAddr) -> Result<String, UrlError> {
    if public(ip) {
        Ok(ip.to_string())
    } else {
        Err(UrlError::NonPublic)
    }
}

fn on_link(local: IpAddr, prefix: u32, dest: IpAddr) -> bool {
    if local.to_canonical() == dest {
        return true;
    }
    match (local, dest) {
        (IpAddr::V4(a), IpAddr::V4(b)) => (a.to_bits() ^ b.to_bits()).leading_zeros() >= prefix,
        (IpAddr::V6(a), IpAddr::V6(b)) => (a.to_bits() ^ b.to_bits()).leading_zeros() >= prefix,
        (IpAddr::V6(a), IpAddr::V4(b)) if a.to_ipv4_mapped().is_some() => {
            (a.to_bits() ^ b.to_ipv6_mapped().to_bits()).leading_zeros() >= prefix
        }
        _ => false,
    }
}

fn dns_or_ipv4(raw: &str) -> Result<String, UrlError> {
    let bare = raw.strip_suffix('.').unwrap_or(raw);
    if let Ok(ip) = bare.parse::<Ipv4Addr>() {
        if raw != ip.to_string() {
            return Err(UrlError::Host);
        }
        return public_literal(ip.into());
    }
    let name = idna::name(raw)?;
    let last = name.rsplit('.').next().ok_or(UrlError::Host)?;
    let numeric = last.bytes().all(|b| b.is_ascii_digit())
        || last
            .strip_prefix("0x")
            .is_some_and(|hex| hex.bytes().all(|b| b.is_ascii_hexdigit()));
    if numeric
        || !name.contains('.')
        || matches!(last, "localhost" | "local" | "internal")
        || name == "home.arpa"
        || name.ends_with(".home.arpa")
    {
        return Err(UrlError::Host);
    }
    Ok(name)
}

fn default_port(tls: bool) -> u16 {
    if tls {
        443
    } else {
        80
    }
}

fn authority(raw: &str, tls: bool) -> Result<(String, u16), UrlError> {
    if raw.contains(['@', '%']) {
        return Err(UrlError::Host);
    }
    let (host, port) = if let Some(bracketed) = raw.strip_prefix('[') {
        let (literal, suffix) = bracketed.split_once(']').ok_or(UrlError::Host)?;
        let ip = literal.parse::<Ipv6Addr>().map_err(|_| UrlError::Host)?;
        let port = if suffix.is_empty() {
            None
        } else {
            Some(suffix.strip_prefix(':').ok_or(UrlError::Host)?)
        };
        (public_literal(ip.into())?, port)
    } else {
        let (host, port) = raw
            .split_once(':')
            .map_or((raw, None), |(h, p)| (h, Some(p)));
        (dns_or_ipv4(host)?, port)
    };
    let port = match port {
        None => default_port(tls),
        Some(s) if !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()) => {
            s.parse::<u16>().map_err(|_| UrlError::Port)?
        }
        Some(_) => return Err(UrlError::Port),
    };
    if !allowed_port(port) {
        return Err(UrlError::Port);
    }
    Ok((host, port))
}

fn check_input(s: &str) -> Result<(), UrlError> {
    if s.len() > MAX_URL_BYTES {
        return Err(UrlError::Length);
    }
    if s.contains(|c: char| c.is_control() || c.is_whitespace() || c == '\\') {
        return Err(UrlError::Syntax);
    }
    Ok(())
}

// RFC 3986 pchar plus slash; query and fragment additionally permit '?'.
// Keep escaped octets opaque, including %2F. The HTTP client sends these bytes.
fn component(s: &str, query: bool) -> Result<(), UrlError> {
    let mut bytes = s.bytes();
    while let Some(b) = bytes.next() {
        if b == b'%' {
            if !bytes.next().is_some_and(|b| b.is_ascii_hexdigit())
                || !bytes.next().is_some_and(|b| b.is_ascii_hexdigit())
            {
                return Err(UrlError::Syntax);
            }
        } else if !(b.is_ascii_alphanumeric()
            || b"-._~!$&'()*+,;=:@/".contains(&b)
            || query && b == b'?')
        {
            return Err(UrlError::Syntax);
        }
    }
    Ok(())
}

fn without_fragment(s: &str) -> Result<&str, UrlError> {
    if let Some((rest, fragment)) = s.split_once('#') {
        component(fragment, true)?;
        Ok(rest)
    } else {
        Ok(s)
    }
}

fn path_query(s: &str) -> Result<String, UrlError> {
    let (path, query) = s.split_once('?').map_or((s, None), |(p, q)| (p, Some(q)));
    component(path, false)?;
    let mut kept = Vec::new();
    let mut segments = path.strip_prefix('/').unwrap_or(path).split('/').peekable();
    while let Some(seg) = segments.next() {
        match seg {
            ".." => {
                kept.pop();
            }
            "." => {}
            _ => {
                kept.push(seg);
                continue;
            }
        }
        if segments.peek().is_none() {
            kept.push("");
        }
    }
    let mut request = format!("/{}", kept.join("/"));
    if let Some(query) = query {
        component(query, true)?;
        request.push('?');
        request.push_str(query);
    }
    Ok(request)
}

/// Syntactically validated URL. This can be stored without consulting DNS.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct StreamUrl {
    host: String,
    port: u16,
    tls: bool,
    request: String,
}
impl StreamUrl {
    pub fn parse(input: &str) -> Result<Self, UrlError> {
        check_input(input)?;
        let (scheme, rest) = without_fragment(input)?
            .split_once("://")
            .ok_or(UrlError::Scheme)?;
        let tls = if scheme.eq_ignore_ascii_case("https") {
            true
        } else if scheme.eq_ignore_ascii_case("http") {
            false
        } else {
            return Err(UrlError::Scheme);
        };
        let end = rest.find(['/', '?']).unwrap_or(rest.len());
        let (auth, path) = rest.split_at(end);
        let (host, port) = authority(auth, tls)?;
        let url = Self {
            host,
            port,
            tls,
            request: path_query(path)?,
        };
        if url.to_string().len() > MAX_URL_BYTES {
            return Err(UrlError::Length);
        }
        Ok(url)
    }

    /// Normalized DNS name or IP literal. IPv6 has no brackets here.
    pub fn host(&self) -> &str {
        &self.host
    }
    pub fn port(&self) -> u16 {
        self.port
    }
    pub fn tls(&self) -> bool {
        self.tls
    }
    pub fn request_target(&self) -> &str {
        &self.request
    }
    fn scheme(&self) -> &str {
        if self.tls {
            "https"
        } else {
            "http"
        }
    }

    /// HTTP Host field, also used to serialize this URL.
    pub fn authority(&self) -> String {
        let mut host = if self.host.contains(':') {
            format!("[{}]", self.host)
        } else {
            self.host.clone()
        };
        if self.port != default_port(self.tls) {
            host.push(':');
            host.push_str(&self.port.to_string());
        }
        host
    }

    /// Resolve a Location or playlist reference, preserving the base query for
    /// empty references and refusing HTTPS downgrades. Opening the result
    /// still requires a DNS/address check.
    pub fn join(&self, location: &str) -> Result<Self, UrlError> {
        check_input(location)?;
        let reference = without_fragment(location)?;
        if reference.starts_with("//") {
            return Self::parse(&format!("{}:{reference}", self.scheme()));
        }
        if reference
            .split(['/', '?'])
            .next()
            .is_some_and(|first| first.contains(':'))
        {
            let next = Self::parse(reference)?;
            if self.tls && !next.tls {
                return Err(UrlError::Downgrade);
            }
            return Ok(next);
        }
        if reference.is_empty() {
            return Ok(self.clone());
        }
        let base_path = self.request.split('?').next().unwrap_or("/");
        let path = if reference.starts_with('/') {
            reference.to_owned()
        } else if reference.starts_with('?') {
            format!("{base_path}{reference}")
        } else {
            let (dir, _) = base_path.rsplit_once('/').ok_or(UrlError::Syntax)?;
            format!("{dir}/{reference}")
        };
        let mut url = self.clone();
        url.request = path_query(&path)?;
        if url.to_string().len() > MAX_URL_BYTES {
            return Err(UrlError::Length);
        }
        Ok(url)
    }

    /// Pin a complete answer for a single connection. Neither DNS errors nor
    /// a later good record can turn a partial or mixed answer into a target.
    pub fn check(&self, resolver: &dyn Resolver) -> Result<CheckedTarget, UrlError> {
        let mut ips = Vec::new();
        if let Ok(ip) = self.host.parse::<IpAddr>() {
            // The private fields guarantee this literal passed public_literal at parse.
            ips.push(ip);
        } else {
            let deadline = Instant::now() + DNS_TIMEOUT;
            let mut refusal = None;
            resolver.resolve(&format!("{}.", self.host), deadline, &mut |ip| {
                if !public(ip) {
                    refusal = Some(UrlError::NonPublic);
                } else if ips.len() == MAX_DNS_ADDRS {
                    refusal = Some(UrlError::TooManyAddresses);
                } else {
                    ips.push(ip);
                }
            })?;
            if Instant::now() >= deadline {
                return Err(UrlError::Timeout);
            }
            if let Some(error) = refusal {
                return Err(error);
            }
            if ips.is_empty() {
                return Err(UrlError::Dns);
            }
        }
        let mut local = false;
        let mut invalid_prefix = false;
        resolver.local_addresses(&mut |address, prefix| {
            invalid_prefix |= prefix > if address.is_ipv4() { 32 } else { 128 };
            local |= ips.iter().any(|&ip| on_link(address, u32::from(prefix), ip));
        })?;
        if invalid_prefix {
            return Err(UrlError::LocalAddresses);
        }
        if local {
            return Err(UrlError::NonPublic);
        }
        let addrs = ips
            .into_iter()
            .map(|ip| CheckedAddr(SocketAddr::new(ip, self.port)))
            .collect();
        Ok(CheckedTarget {
            url: self.clone(),
            addrs,
            previous: Vec::new(),
        })
    }
}

impl fmt::Display for StreamUrl {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{}://{}{}",
            self.scheme(),
            self.authority(),
            self.request
        )
    }
}

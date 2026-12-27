//! Mapterhorn zoom 0-12 packs of one release from the project's tile host,
//! stored in the cache as the Python server stores them (server/dem.py).
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "the downloads that use it follow")
)]
mod client;
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "the downloads that use it follow")
)]
mod list;
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "the downloads that use it follow")
)]
mod pack;
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "the downloads that use it follow")
)]
mod store;

/// What the host said, whatever the status.
pub struct Answer {
    pub status: u16,
    pub retry_after: Option<String>,
    /// Empty if the host named none.
    pub content_type: String,
    pub body: Vec<u8>,
}

pub enum Lost {
    /// No whole answer. The text goes to the log: no address, no path.
    Io(String),
    /// The body goes on after the limit.
    TooLarge,
}

/// One attempt: no retry, no redirect and no compressed body, or one that is
/// already unpacked. The rules of the host are kept outside.
pub trait Transport: Send + Sync {
    fn get(&self, url: &str, limit: usize) -> Result<Answer, Lost>;
}

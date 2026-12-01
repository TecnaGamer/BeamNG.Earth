use ed25519_dalek::{Signature, VerifyingKey};

use crate::{compression, Error, Result};

const PREFIX_BYTES: usize = 76;
const MAX_PAYLOAD: usize = 65_536;
const FORMAT: u8 = 1;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum EnvelopeKind {
    /// BNCS authenticates the cloud sources catalogue.
    Sources,
    /// BNCI authenticates the index that pins both MOD1 and CLD1 frame heads.
    Index,
}

impl EnvelopeKind {
    fn magic(self) -> [u8; 4] {
        match self {
            Self::Sources => *b"BNCS",
            Self::Index => *b"BNCI",
        }
    }
}

/// Adapter for the consumer trust policy.
pub trait SignatureVerifier {
    fn verify(&self, message: &[u8], signature: &[u8; 64]) -> Result<()>;
}

/// In-memory trust list using the same check as decisions.rs::verify_any.
/// Trust lists are supplied by the consumer for the requested product.
pub struct StrictEd25519<'a>(pub &'a [VerifyingKey]);

impl SignatureVerifier for StrictEd25519<'_> {
    fn verify(&self, message: &[u8], signature: &[u8; 64]) -> Result<()> {
        let signature = Signature::from_bytes(signature);
        if self
            .0
            .iter()
            .any(|key| key.verify_strict(message, &signature).is_ok())
        {
            return Ok(());
        }
        Err(Error::Signature)
    }
}

/// BNCS/BNCI offsets: magic 0, fmt 4, zero 5..8, signature 8..72,
/// u32 LE raw JSON length 72, one zstd frame at 76. The signed message
/// is the first five bytes followed by the raw JSON. Callers validate the
/// returned payload schema, expected domain and frame identity.
pub fn open_envelope(
    kind: EnvelopeKind,
    bytes: &[u8],
    verifier: &impl SignatureVerifier,
) -> Result<Vec<u8>> {
    if bytes.len() > PREFIX_BYTES + MAX_PAYLOAD {
        return Err(Error::Size);
    }
    let prefix = bytes.get(..PREFIX_BYTES).ok_or(Error::Length)?;
    if prefix[..4] != kind.magic() {
        return Err(Error::Magic);
    }
    if prefix[4] != FORMAT {
        return Err(Error::Version);
    }
    if prefix[5..8] != [0; 3] {
        return Err(Error::Header);
    }
    let raw_len = u32::from_le_bytes(prefix[72..76].try_into().unwrap()) as usize;
    if !(1..=MAX_PAYLOAD).contains(&raw_len) {
        return Err(Error::Size);
    }
    let raw = compression::inflate(
        &mut compression::decoder()?,
        &bytes[PREFIX_BYTES..],
        raw_len,
    )?;
    let mut message = Vec::with_capacity(5 + raw.len());
    message.extend_from_slice(&prefix[..5]);
    message.extend_from_slice(&raw);
    verifier.verify(&message, prefix[8..72].try_into().unwrap())?;
    Ok(raw)
}

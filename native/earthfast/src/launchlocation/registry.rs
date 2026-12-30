//! Read-only current-user installation data. Never expand environment strings,
//! reorder entries or keep registry handles between discovery attempts.
use std::ptr::null_mut;
use windows_sys::Win32::{
    Foundation::{ERROR_MORE_DATA, ERROR_SUCCESS},
    System::Registry::{
        RegCloseKey, RegEnumValueW, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CURRENT_USER,
        KEY_READ, REG_DWORD, REG_EXPAND_SZ, REG_MULTI_SZ, REG_QWORD, REG_SZ,
    },
};

pub enum Value {
    Text(Vec<u16>),
    Strings(Vec<Vec<u16>>),
    Number(u64),
    Binary(Vec<u8>),
}

fn decode(kind: u32, data: &[u8]) -> Value {
    let words = || {
        data.chunks_exact(2)
            .map(|v| u16::from_le_bytes([v[0], v[1]]))
    };
    match kind {
        REG_SZ | REG_EXPAND_SZ => Value::Text(words().take_while(|&c| c != 0).collect()),
        REG_MULTI_SZ => {
            let text: Vec<_> = words().collect();
            Value::Strings(
                text.split(|&c| c == 0)
                    .take_while(|v| !v.is_empty())
                    .map(<[u16]>::to_vec)
                    .collect(),
            )
        }
        REG_DWORD | REG_QWORD => {
            let mut bytes = [0; 8];
            let len = data.len().min(if kind == REG_DWORD { 4 } else { 8 });
            bytes[..len].copy_from_slice(&data[..len]);
            Value::Number(u64::from_le_bytes(bytes))
        }
        _ => Value::Binary(data.to_vec()),
    }
}

struct Key(HKEY);

impl Drop for Key {
    fn drop(&mut self) {
        // SAFETY: only a successful open creates a Key, and it owns the handle.
        unsafe {
            RegCloseKey(self.0);
        }
    }
}

impl Key {
    fn open(path: &[u16]) -> Option<Self> {
        if path.last() != Some(&0) {
            return None;
        }
        let mut key = null_mut();
        // SAFETY: path is terminated and key is an output slot for this call.
        let status =
            unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, path.as_ptr(), 0, KEY_READ, &mut key) };
        (status == ERROR_SUCCESS).then(|| Self(key))
    }

    fn steam() -> Option<Self> {
        let path: Vec<_> = r"Software\Valve\Steam".encode_utf16().chain([0]).collect();
        Self::open(&path)
    }

    fn query(&self, name: &str) -> Option<Value> {
        let name: Vec<_> = name.encode_utf16().chain([0]).collect();
        let mut data = vec![0; 512];
        read(&mut data, |kind, buf, len| {
            // SAFETY: name is terminated UTF-16. read supplies
            // valid writable buffers with lengths in bytes.
            unsafe { RegQueryValueExW(self.0, name.as_ptr(), null_mut(), kind, buf, len) }
        })
    }
}

// A value can grow between calls. Only trust the returned data on success.
// Retry the same index, with a strictly larger buffer, on ERROR_MORE_DATA.
fn read(
    data: &mut Vec<u8>,
    mut get: impl FnMut(&mut u32, *mut u8, &mut u32) -> u32,
) -> Option<Value> {
    loop {
        let mut len = u32::try_from(data.len()).ok()?;
        let mut kind = 0;
        let status = get(&mut kind, data.as_mut_ptr(), &mut len);
        let size = len as usize;
        match status {
            ERROR_SUCCESS => return Some(decode(kind, data.get(..size)?)),
            ERROR_MORE_DATA if size > data.len() => {
                data.try_reserve_exact(size - data.len()).ok()?;
                data.resize(size, 0);
            }
            _ => return None,
        }
    }
}

pub fn values(path: &[u16]) -> Vec<(Vec<u16>, Value)> {
    let mut entries = Vec::new();
    let Some(key) = Key::open(path) else {
        return entries;
    };
    // Windows permits 16,383 characters in a value name plus the terminator.
    let mut name = vec![0; 16_384];
    let mut data = vec![0; 512];
    for index in 0..=u32::MAX {
        let mut count = 0;
        let result = read(&mut data, |kind, buf, len| {
            count = name.len() as u32;
            // SAFETY: count is the name capacity in UTF-16 units, len the byte
            // capacity of buf. All outputs are borrowed for this call only.
            unsafe {
                RegEnumValueW(
                    key.0,
                    index,
                    name.as_mut_ptr(),
                    &mut count,
                    null_mut(),
                    kind,
                    buf,
                    len,
                )
            }
        });
        let (Some(value), Some(label)) = (result, name.get(..count as usize)) else {
            break;
        };
        entries.push((label.to_vec(), value));
    }
    entries
}

pub fn steam_path() -> Option<Vec<u16>> {
    match Key::steam()?.query("SteamPath")? {
        Value::Text(s) if !s.is_empty() => Some(s),
        _ => None,
    }
}

pub fn steam_values() -> (Option<Value>, Option<Value>) {
    let Some(key) = Key::steam() else {
        return (None, None);
    };
    (key.query("SteamExe"), key.query("SteamPath"))
}

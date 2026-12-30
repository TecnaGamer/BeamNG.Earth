//! Read the two fields used by the launcher, only on the local computer.
use windows::{
    core::{w, Result, BSTR, PCWSTR, VARIANT},
    Win32::{
        Foundation::E_FAIL,
        Security::PSECURITY_DESCRIPTOR,
        System::{
            Com::{
                CoCreateInstance, CoInitializeEx, CoInitializeSecurity, CoSetProxyBlanket,
                CoUninitialize, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, EOAC_NONE,
                RPC_C_AUTHN_LEVEL_CALL, RPC_C_IMP_LEVEL_IMPERSONATE,
            },
            Rpc::{RPC_C_AUTHN_WINNT, RPC_C_AUTHZ_NONE},
            Wmi::{
                IWbemClassObject, IWbemLocator, WbemLocator, WBEM_FLAG_FORWARD_ONLY,
                WBEM_FLAG_RETURN_IMMEDIATELY, WBEM_S_FALSE,
            },
        },
    },
};

struct Apartment;
impl Drop for Apartment {
    fn drop(&mut self) {
        // SAFETY: created only after successful initialization on this thread.
        unsafe { CoUninitialize() }
    }
}

fn fields(row: &IWbemClassObject) -> Result<(u32, String)> {
    let mut pid = VARIANT::default();
    let mut command = VARIANT::default();
    // SAFETY: the row and both initialized variants outlive these synchronous calls.
    unsafe {
        row.Get(w!("ProcessId"), 0, &mut pid, None, None)?;
        row.Get(w!("CommandLine"), 0, &mut command, None, None)?;
    }
    let text = BSTR::try_from(&command)?;
    Ok((u32::try_from(&pid)?, text.to_string()))
}

pub fn game_processes() -> Result<Vec<(u32, String)>> {
    query("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='BeamNG.drive.x64.exe'")
}

fn query(wql: &str) -> Result<Vec<(u32, String)>> {
    // SAFETY: standalone, single-threaded helper. All interfaces are released
    // before the apartment guard, including on provider errors. Use the
    // caller's existing credentials and a fixed local namespace and query.
    unsafe {
        CoInitializeEx(None, COINIT_MULTITHREADED).ok()?;
        let _apartment = Apartment;
        CoInitializeSecurity(
            PSECURITY_DESCRIPTOR::default(),
            -1,
            None,
            None,
            RPC_C_AUTHN_LEVEL_CALL,
            RPC_C_IMP_LEVEL_IMPERSONATE,
            None,
            EOAC_NONE,
            None,
        )?;
        let locator: IWbemLocator = CoCreateInstance(&WbemLocator, None, CLSCTX_INPROC_SERVER)?;
        let empty = BSTR::default();
        let service = locator.ConnectServer(
            &BSTR::from(r"ROOT\CIMV2"),
            &empty,
            &empty,
            &empty,
            0,
            &empty,
            None,
        )?;
        CoSetProxyBlanket(
            &service,
            RPC_C_AUTHN_WINNT,
            RPC_C_AUTHZ_NONE,
            PCWSTR::null(),
            RPC_C_AUTHN_LEVEL_CALL,
            RPC_C_IMP_LEVEL_IMPERSONATE,
            None,
            EOAC_NONE,
        )?;
        let enumerator = service.ExecQuery(
            &BSTR::from("WQL"),
            &BSTR::from(wql),
            WBEM_FLAG_FORWARD_ONLY | WBEM_FLAG_RETURN_IMMEDIATELY,
            None,
        )?;
        let mut rows = Vec::new();
        loop {
            let mut item = [None];
            let mut count = 0;
            let status = enumerator.Next(2000, &mut item, &mut count);
            status.ok()?;
            if status.0 == WBEM_S_FALSE.0 && count == 0 {
                return Ok(rows);
            }
            if status.0 != 0 || count != 1 {
                // A timeout or incomplete enumeration cannot rule out a game.
                return Err(E_FAIL.into());
            }
            let row = item[0].as_ref().ok_or(E_FAIL)?;
            // Inaccessible processes remain candidates in the parent's task list.
            if let Ok(data) = fields(row) {
                rows.push(data);
            }
        }
    }
}

#[test]
fn reads_own_process_through_local_provider() {
    let pid = std::process::id();
    let rows = query(&format!(
        "SELECT ProcessId, CommandLine FROM Win32_Process WHERE ProcessId={pid}"
    ))
    .unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].0, pid);
    assert!(!rows[0].1.is_empty());
}

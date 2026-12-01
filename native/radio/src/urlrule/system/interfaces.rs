//! Enumerate assigned addresses without opening a connection.
use crate::urlrule::UrlError;
use std::net::IpAddr;

#[cfg(unix)]
pub(super) fn visit(report: &mut dyn FnMut(IpAddr)) -> Result<(), UrlError> {
    struct List(*mut libc::ifaddrs);
    impl Drop for List {
        fn drop(&mut self) {
            if !self.0.is_null() {
                // SAFETY: The list belongs to this guard.
                unsafe { libc::freeifaddrs(self.0) };
            }
        }
    }

    let mut head = std::ptr::null_mut();
    // SAFETY: The output points to writable storage for the list pointer.
    if unsafe { libc::getifaddrs(&mut head) } != 0 {
        return Err(UrlError::LocalAddresses);
    }
    let list = List(head);
    let mut node = list.0;
    // SAFETY: Links and non-null addresses belong to the list. The family
    // identifies the sockaddr type and the address fields are in network order.
    unsafe {
        while let Some(entry) = node.as_ref() {
            node = entry.ifa_next;
            let Some(addr) = entry.ifa_addr.as_ref() else {
                continue;
            };
            match i32::from(addr.sa_family) {
                libc::AF_INET => {
                    let addr = &*entry.ifa_addr.cast::<libc::sockaddr_in>();
                    report(IpAddr::from(addr.sin_addr.s_addr.to_ne_bytes()));
                }
                libc::AF_INET6 => {
                    let addr = &*entry.ifa_addr.cast::<libc::sockaddr_in6>();
                    report(IpAddr::from(addr.sin6_addr.s6_addr));
                }
                _ => {}
            }
        }
    }
    Ok(())
}

#[cfg(windows)]
pub(super) fn visit(report: &mut dyn FnMut(IpAddr)) -> Result<(), UrlError> {
    use windows_sys::Win32::{
        Foundation::ERROR_NOT_FOUND,
        NetworkManagement::IpHelper::{
            FreeMibTable, GetUnicastIpAddressTable, MIB_UNICASTIPADDRESS_ROW,
            MIB_UNICASTIPADDRESS_TABLE,
        },
        Networking::WinSock::{AF_INET, AF_INET6, AF_UNSPEC},
    };

    struct Table(*mut MIB_UNICASTIPADDRESS_TABLE);
    impl Drop for Table {
        fn drop(&mut self) {
            // SAFETY: The table belongs to this guard.
            unsafe { FreeMibTable(self.0.cast()) };
        }
    }

    let mut table = std::ptr::null_mut();
    // SAFETY: The output points to writable storage for the table pointer.
    match unsafe { GetUnicastIpAddressTable(AF_UNSPEC, &mut table) } {
        0 if !table.is_null() => {}
        ERROR_NOT_FOUND => return Ok(()),
        _ => return Err(UrlError::LocalAddresses),
    }
    let table = Table(table);
    // SAFETY: IP Helper owns an aligned, variable-length table with NumEntries
    // initialized rows. Table is its first-row field, and si_family tags Address.
    unsafe {
        let count = (*table.0).NumEntries as usize;
        let rows = std::ptr::addr_of!((*table.0).Table).cast::<MIB_UNICASTIPADDRESS_ROW>();
        for i in 0..count {
            let addr = (*rows.add(i)).Address;
            match addr.si_family {
                AF_INET => report(IpAddr::from(addr.Ipv4.sin_addr.S_un.S_addr.to_ne_bytes())),
                AF_INET6 => report(IpAddr::from(addr.Ipv6.sin6_addr.u.Byte)),
                _ => {}
            }
        }
    }
    Ok(())
}

#[cfg(not(any(unix, windows)))]
pub(super) fn visit(_: &mut dyn FnMut(IpAddr)) -> Result<(), UrlError> {
    Err(UrlError::LocalAddresses)
}

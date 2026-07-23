//! extern "C" FFI layer — callable from Python ctypes.
//!
//! All functions wrap `crate::session::SessionManager`.
//! Memory allocated by Rust MUST be freed by calling the corresponding
//! `free_*` function from the caller side.

use std::ffi::{c_char, CStr, CString};
use std::slice;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::{collections::HashMap, collections::HashSet, ptr};

use crate::session::SessionManager;

const MAX_FFI_BUFFER_LEN: u32 = 64 * 1024 * 1024;
static NEXT_MANAGER_HANDLE: AtomicUsize = AtomicUsize::new(1);

fn manager_registry() -> &'static Mutex<HashMap<usize, Arc<SessionManager>>> {
    static REGISTRY: OnceLock<Mutex<HashMap<usize, Arc<SessionManager>>>> = OnceLock::new();
    REGISTRY.get_or_init(|| Mutex::new(HashMap::new()))
}

fn buffer_registry() -> &'static Mutex<HashMap<usize, u32>> {
    static REGISTRY: OnceLock<Mutex<HashMap<usize, u32>>> = OnceLock::new();
    REGISTRY.get_or_init(|| Mutex::new(HashMap::new()))
}

fn string_registry() -> &'static Mutex<HashSet<usize>> {
    static REGISTRY: OnceLock<Mutex<HashSet<usize>>> = OnceLock::new();
    REGISTRY.get_or_init(|| Mutex::new(HashSet::new()))
}

fn manager(ptr: *const SessionManager) -> Option<Arc<SessionManager>> {
    if ptr.is_null() {
        return None;
    }
    manager_registry()
        .lock()
        .ok()
        .and_then(|registry| registry.get(&(ptr as usize)).cloned())
}

fn invalid_manager() {
    store_error("invalid or released session manager".to_string());
}

fn return_buffer(bytes: Vec<u8>, out_len: *mut u32) -> *mut u8 {
    let Ok(len) = u32::try_from(bytes.len()) else {
        store_error("FFI output exceeds u32 length".to_string());
        return ptr::null_mut();
    };
    let boxed = bytes.into_boxed_slice();
    let raw = Box::into_raw(boxed);
    let data = raw.cast::<u8>();
    if let Ok(mut registry) = buffer_registry().lock() {
        registry.insert(data as usize, len);
    } else {
        unsafe {
            drop(Box::from_raw(raw));
        }
        store_error("FFI buffer registry unavailable".to_string());
        return ptr::null_mut();
    }
    unsafe {
        *out_len = len;
    }
    data
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

fn to_c_string(s: String) -> *mut c_char {
    let value = CString::new(s).unwrap_or_else(|_| {
        // This static fallback contains no interior NUL and is therefore valid.
        CString::new("string encoding error").unwrap_or_default()
    });
    let ptr = value.into_raw();
    if let Ok(mut registry) = string_registry().lock() {
        registry.insert(ptr as usize);
        ptr
    } else {
        unsafe {
            drop(CString::from_raw(ptr));
        }
        ptr::null_mut()
    }
}

/// # Safety
/// ptr must be a valid, null-terminated C string.
unsafe fn cstr_to_str<'a>(ptr: *const c_char) -> &'a str {
    if ptr.is_null() {
        return "";
    }
    unsafe { CStr::from_ptr(ptr) }
        .to_str()
        .unwrap_or("invalid utf-8")
}

/// # Safety
/// ptr must point to at least `len` valid T values, or be null with len==0.
unsafe fn slice_from_ptr<'a, T>(ptr: *const T, len: u32) -> &'a [T] {
    if len == 0 || ptr.is_null() || len > MAX_FFI_BUFFER_LEN {
        &[]
    } else {
        unsafe { slice::from_raw_parts(ptr, len as usize) }
    }
}

// ---------------------------------------------------------------------------
// Thread-local error storage
// ---------------------------------------------------------------------------

thread_local! {
    static LAST_ERROR: std::cell::RefCell<Option<String>> = const { std::cell::RefCell::new(None) };
}

fn store_error(msg: String) {
    LAST_ERROR.with(|cell| {
        cell.replace(Some(msg));
    });
}

macro_rules! ffi_catch {
    ($fallback:expr, $body:block) => {{
        match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| $body)) {
            Ok(value) => value,
            Err(_) => {
                store_error("panic contained at FFI boundary".to_string());
                $fallback
            }
        }
    }};
}

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_new() -> *mut SessionManager {
    ffi_catch!(ptr::null_mut(), {
        let manager = Arc::new(SessionManager::new());
        let handle = NEXT_MANAGER_HANDLE.fetch_add(1, Ordering::Relaxed);
        if handle == 0 {
            store_error("FFI manager handle space exhausted".to_string());
            return ptr::null_mut();
        }
        // The handle is opaque and is never dereferenced. Monotonic handles prevent
        // a released pointer from becoming valid again if an allocator reuses memory.
        let ptr = handle as *mut SessionManager;
        if let Ok(mut registry) = manager_registry().lock() {
            registry.insert(ptr as usize, manager);
            ptr
        } else {
            store_error("FFI manager registry unavailable".to_string());
            ptr::null_mut()
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_free(ptr: *mut SessionManager) {
    ffi_catch!((), {
        if ptr.is_null() {
            return;
        }
        if let Ok(mut registry) = manager_registry().lock() {
            registry.remove(&(ptr as usize));
        }
    });
}

// ---------------------------------------------------------------------------
// generate_pre_key_bundle
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_generate_pre_key_bundle(
    ptr: *const SessionManager,
    signed_pre_key_id: u32,
    one_time_pre_key_start_id: u32,
    one_time_pre_key_count: u32,
) -> *mut c_char {
    ffi_catch!(ptr::null_mut(), {
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return ptr::null_mut();
        };
        match mgr.generate_pre_key_bundle(
            signed_pre_key_id,
            one_time_pre_key_start_id,
            one_time_pre_key_count,
        ) {
            Ok(json) => to_c_string(json),
            Err(e) => to_c_string(format!("__ERROR__:{}", e)),
        }
    })
}

// ---------------------------------------------------------------------------
// create_outbound_session
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_create_outbound_session(
    ptr: *const SessionManager,
    session_id: *const c_char,
    identity_key_pair_bincode: *const u8,
    ik_len: u32,
    remote_bundle_json: *const c_char,
    out_len: *mut u32,
) -> *mut u8 {
    ffi_catch!(ptr::null_mut(), {
        if out_len.is_null() {
            store_error("out_len must not be null".to_string());
            return ptr::null_mut();
        }
        unsafe {
            *out_len = 0;
        }
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return ptr::null_mut();
        };
        let sid = unsafe { cstr_to_str(session_id) };
        let ik = unsafe { slice_from_ptr(identity_key_pair_bincode, ik_len) };
        let json = unsafe { cstr_to_str(remote_bundle_json) };

        let result = mgr.create_outbound_session(sid.to_string(), ik.to_vec(), json.to_string());

        match result {
            Ok(handshake) => return_buffer(handshake, out_len),
            Err(e) => {
                store_error(e.to_string());
                std::ptr::null_mut()
            }
        }
    })
}

// ---------------------------------------------------------------------------
// create_inbound_session
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_create_inbound_session(
    ptr: *const SessionManager,
    session_id: *const c_char,
    identity_key_pair_bincode: *const u8,
    ik_len: u32,
    signed_pre_key_pair_bincode: *const u8,
    spk_len: u32,
    one_time_pre_key_pair_bincode: *const u8,
    otk_len: u32,
    remote_identity_key_bytes: *const u8,
    rik_len: u32,
    remote_ephemeral_key_bytes: *const u8,
    rek_len: u32,
) -> i32 {
    ffi_catch!(-1, {
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return -1;
        };
        let sid = unsafe { cstr_to_str(session_id) };
        let ik = unsafe { slice_from_ptr(identity_key_pair_bincode, ik_len) };
        let spk = unsafe { slice_from_ptr(signed_pre_key_pair_bincode, spk_len) };
        let otk = if otk_len > 0 {
            Some(unsafe { slice_from_ptr(one_time_pre_key_pair_bincode, otk_len) }.to_vec())
        } else {
            None
        };
        let rik = unsafe { slice_from_ptr(remote_identity_key_bytes, rik_len) };
        let rek = unsafe { slice_from_ptr(remote_ephemeral_key_bytes, rek_len) };

        match mgr.create_inbound_session(
            sid.to_string(),
            ik.to_vec(),
            spk.to_vec(),
            otk,
            rik.to_vec(),
            rek.to_vec(),
        ) {
            Ok(()) => 0,
            Err(e) => {
                store_error(e.to_string());
                -1
            }
        }
    })
}

// ---------------------------------------------------------------------------
// encrypt
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_encrypt(
    ptr: *const SessionManager,
    session_id: *const c_char,
    plaintext: *const u8,
    pt_len: u32,
    out_len: *mut u32,
) -> *mut u8 {
    ffi_catch!(ptr::null_mut(), {
        if out_len.is_null() {
            store_error("out_len must not be null".to_string());
            return ptr::null_mut();
        }
        unsafe {
            *out_len = 0;
        }
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return ptr::null_mut();
        };
        let sid = unsafe { cstr_to_str(session_id) };
        let pt = unsafe { slice_from_ptr(plaintext, pt_len) };

        let result = mgr.encrypt(sid.to_string(), pt.to_vec());

        match result {
            Ok(wire) => return_buffer(wire, out_len),
            Err(e) => {
                store_error(e.to_string());
                std::ptr::null_mut()
            }
        }
    })
}

// ---------------------------------------------------------------------------
// decrypt
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_decrypt(
    ptr: *const SessionManager,
    session_id: *const c_char,
    wire: *const u8,
    wire_len: u32,
    out_len: *mut u32,
) -> *mut u8 {
    ffi_catch!(ptr::null_mut(), {
        if out_len.is_null() {
            store_error("out_len must not be null".to_string());
            return ptr::null_mut();
        }
        unsafe {
            *out_len = 0;
        }
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return ptr::null_mut();
        };
        let sid = unsafe { cstr_to_str(session_id) };
        let w = unsafe { slice_from_ptr(wire, wire_len) };

        let result = mgr.decrypt(sid.to_string(), w.to_vec());

        match result {
            Ok(plaintext) => return_buffer(plaintext, out_len),
            Err(e) => {
                store_error(e.to_string());
                std::ptr::null_mut()
            }
        }
    })
}

// ---------------------------------------------------------------------------
// export_session
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_export_session(
    ptr: *const SessionManager,
    session_id: *const c_char,
    out_len: *mut u32,
) -> *mut u8 {
    ffi_catch!(ptr::null_mut(), {
        if out_len.is_null() {
            store_error("out_len must not be null".to_string());
            return ptr::null_mut();
        }
        unsafe {
            *out_len = 0;
        }
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return ptr::null_mut();
        };
        let sid = unsafe { cstr_to_str(session_id) };

        let result = mgr.export_session(sid.to_string());

        match result {
            Ok(bincode) => return_buffer(bincode, out_len),
            Err(e) => {
                store_error(e.to_string());
                std::ptr::null_mut()
            }
        }
    })
}

// ---------------------------------------------------------------------------
// restore_session
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_restore_session(
    ptr: *const SessionManager,
    session_id: *const c_char,
    state_bincode: *const u8,
    state_len: u32,
) -> i32 {
    ffi_catch!(-1, {
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return -1;
        };
        let sid = unsafe { cstr_to_str(session_id) };
        let state = unsafe { slice_from_ptr(state_bincode, state_len) };

        match mgr.restore_session(sid.to_string(), state.to_vec()) {
            Ok(()) => 0,
            Err(e) => {
                store_error(e.to_string());
                -1
            }
        }
    })
}

// ---------------------------------------------------------------------------
// remove_session
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_remove_session(
    ptr: *const SessionManager,
    session_id: *const c_char,
) {
    ffi_catch!((), {
        let Some(mgr) = manager(ptr) else {
            invalid_manager();
            return;
        };
        let sid = unsafe { cstr_to_str(session_id) };
        mgr.remove_session(sid.to_string());
    });
}

// ---------------------------------------------------------------------------
// Error retrieval
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn session_manager_last_error(_ptr: *const SessionManager) -> *mut c_char {
    ffi_catch!(ptr::null_mut(), {
        LAST_ERROR.with(|cell| {
            let err = cell.borrow_mut().take();
            match err {
                Some(msg) => to_c_string(msg),
                None => std::ptr::null_mut(),
            }
        })
    })
}

// ---------------------------------------------------------------------------
// Memory management
// ---------------------------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn free_rust_string(ptr: *mut c_char) {
    ffi_catch!((), {
        if ptr.is_null() {
            return;
        }
        let registered = string_registry()
            .lock()
            .ok()
            .is_some_and(|mut registry| registry.remove(&(ptr as usize)));
        if registered {
            unsafe {
                drop(CString::from_raw(ptr));
            }
        }
    });
}

#[unsafe(no_mangle)]
pub extern "C" fn free_rust_buffer(ptr: *mut u8, len: u32) {
    ffi_catch!((), {
        if ptr.is_null() {
            return;
        }
        let actual_len = buffer_registry()
            .lock()
            .ok()
            .and_then(|mut registry| registry.remove(&(ptr as usize)));
        let Some(actual_len) = actual_len else {
            return;
        };
        if len != actual_len {
            store_error("FFI buffer length mismatch".to_string());
        }
        unsafe {
            let slice = std::ptr::slice_from_raw_parts_mut(ptr, actual_len as usize);
            drop(Box::from_raw(slice));
        }
    });
}

#[cfg(test)]
mod ffi_boundary_tests {
    use super::*;

    #[test]
    fn null_and_released_manager_are_rejected() {
        let mut out_len = 99;
        let result =
            session_manager_encrypt(ptr::null(), ptr::null(), ptr::null(), 0, &mut out_len);
        assert!(result.is_null());
        assert_eq!(out_len, 0);

        let manager = session_manager_new();
        assert!(!manager.is_null());
        session_manager_free(manager);
        session_manager_free(manager);
        let result = session_manager_encrypt(manager, ptr::null(), ptr::null(), 0, &mut out_len);
        assert!(result.is_null());
    }

    #[test]
    fn buffer_free_uses_registered_length_and_is_idempotent() {
        let mut out_len = 0;
        let data = return_buffer(vec![1, 2, 3, 4], &mut out_len);
        assert!(!data.is_null());
        assert_eq!(out_len, 4);
        free_rust_buffer(data, 1);
        free_rust_buffer(data, 4);
    }

    #[test]
    fn null_output_length_is_rejected() {
        let manager = session_manager_new();
        assert!(!manager.is_null());
        let result = session_manager_export_session(manager, ptr::null(), ptr::null_mut());
        assert!(result.is_null());
        session_manager_free(manager);
    }

    #[test]
    fn panic_is_contained_before_crossing_ffi_boundary() {
        let result = ffi_catch!(-7, {
            std::panic::resume_unwind(Box::new("test panic"));
        });
        assert_eq!(result, -7);
    }
}

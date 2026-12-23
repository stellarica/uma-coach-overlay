//! HTTP capture hooks.
//!
//! `CompressRequest(raw)` -> `WWWRequest.Post(url, compressed)` -> `WWWRequest.get_bytes()`
//! -> `DecompressResponse(bytes)`; `WWWRequest.Dispose()` ends a failed attempt.
//!
//! Only `Post` knows the URL and only the (de)compress helpers see plaintext, so the steps are
//! joined by object address. IL2CPP's collector does not move objects, and every table replaces
//! an entry when its address is seen again, so a stale address can never claim a newer packet.
//! Nothing managed is kept or touched off the game's own threads.

use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::sync::{Mutex, MutexGuard};

use crate::{api, forward};

pub static CAPTURE: AtomicBool = AtomicBool::new(true);
/// Forward every endpoint instead of only career ones. Off by default for privacy.
pub static FORWARD_ALL: AtomicBool = AtomicBool::new(false);

const MAX_TRACKED: usize = 64;
const ARRAY_LENGTH_OFFSET: usize = 0x18;
const ARRAY_DATA_OFFSET: usize = 0x20;

#[derive(Default)]
struct Tracker {
    /// compressed array address -> plaintext request
    pending: Vec<(usize, Vec<u8>)>,
    active: Vec<Active>,
}

struct Active {
    owner: usize,
    response: usize,
    id: String,
    url: String,
}

impl Tracker {
    fn compressed(&mut self, address: usize, body: Vec<u8>) {
        self.pending.retain(|(a, _)| *a != address);
        if self.pending.len() >= MAX_TRACKED {
            self.pending.remove(0);
        }
        self.pending.push((address, body));
    }

    fn take_pending(&mut self, address: usize) -> Option<Vec<u8>> {
        let i = self.pending.iter().position(|(a, _)| *a == address)?;
        Some(self.pending.remove(i).1)
    }

    fn posted(&mut self, owner: usize, id: String, url: String) {
        self.finished(owner);
        if self.active.len() >= MAX_TRACKED {
            self.active.remove(0);
        }
        self.active.push(Active { owner, response: 0, id, url });
    }

    fn received(&mut self, owner: usize, response: usize) {
        for a in &mut self.active {
            if a.owner == owner {
                a.response = response;
            } else if a.response == response {
                a.response = 0;
            }
        }
    }

    fn take_response(&mut self, response: usize) -> Option<Active> {
        if response == 0 {
            return None;
        }
        let i = self.active.iter().position(|a| a.response == response)?;
        Some(self.active.remove(i))
    }

    fn finished(&mut self, owner: usize) {
        self.active.retain(|a| a.owner != owner);
    }
}

static TRACKER: Mutex<Tracker> = Mutex::new(Tracker { pending: Vec::new(), active: Vec::new() });

fn tracker() -> MutexGuard<'static, Tracker> {
    TRACKER.lock().unwrap_or_else(|e| e.into_inner())
}

/// Run capture code so that neither "off" nor a panic can affect the game call around it.
fn guarded<T>(f: impl FnOnce() -> Option<T>) -> Option<T> {
    if !CAPTURE.load(Relaxed) {
        return None;
    }
    catch_unwind(AssertUnwindSafe(f)).ok().flatten()
}

fn array_bytes(array: usize) -> Option<Vec<u8>> {
    if array == 0 {
        return None;
    }
    // SAFETY: `array` is a live managed byte[] owned by the caller for the whole hook call.
    unsafe {
        let len = *((array + ARRAY_LENGTH_OFFSET) as *const usize);
        (len > 0)
            .then(|| std::slice::from_raw_parts((array + ARRAY_DATA_OFFSET) as *const u8, len).to_vec())
    }
}

/// 32 hex digits, unique per process run (the `/notify` contract wants a GUID in "N" format).
fn request_id() -> String {
    static NEXT: AtomicU64 = AtomicU64::new(1);
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as u64);
    format!("{nanos:016x}{:016x}", NEXT.fetch_add(1, Relaxed))
}

fn wanted(url: &str) -> bool {
    FORWARD_ALL.load(Relaxed) || url.contains("single_mode") || is_account(url)
}

/// Responses that carry the roster: login, and the veteran list when the game refreshes it.
pub fn is_account(url: &str) -> bool {
    let path = url.split('?').next().unwrap_or(url).trim_end_matches('/');
    path.ends_with("/load/index") || path.ends_with("/trained_chara/load")
}

type Transform = extern "C" fn(usize, usize) -> usize;
type Post = extern "C" fn(usize, usize, usize, usize, usize);
type Dispose = extern "C" fn(usize, usize);

/// The original function: the cached trampoline, or a lookup if a call races installation.
fn original(slot: &AtomicUsize, detour: usize) -> usize {
    match slot.load(Relaxed) {
        0 => api::trampoline(detour),
        address => address,
    }
}

static COMPRESS: AtomicUsize = AtomicUsize::new(0);
static DECOMPRESS: AtomicUsize = AtomicUsize::new(0);
static POST: AtomicUsize = AtomicUsize::new(0);
static GET_BYTES: AtomicUsize = AtomicUsize::new(0);
static DISPOSE: AtomicUsize = AtomicUsize::new(0);

extern "C" fn compress_request(data: usize, method: usize) -> usize {
    let orig: Transform =
        unsafe { std::mem::transmute(original(&COMPRESS, compress_request as *const () as usize)) };
    let body = guarded(|| array_bytes(data));
    let compressed = orig(data, method);
    if let Some(body) = body.filter(|_| compressed != 0) {
        guarded(|| {
            tracker().compressed(compressed, body);
            Some(())
        });
    }
    compressed
}

extern "C" fn www_post(this: usize, url: usize, data: usize, headers: usize, method: usize) {
    let orig: Post = unsafe { std::mem::transmute(original(&POST, www_post as *const () as usize)) };
    guarded(|| {
        let body = tracker().take_pending(data);
        let url = api::read_string(url)?;
        if !wanted(&url) {
            tracker().finished(this);
            return None;
        }
        let id = request_id();
        tracker().posted(this, id.clone(), url.clone());
        if is_account(&url) {
            return None; // a login request holds credentials; only its response is needed
        }
        forward::enqueue(forward::Job { path: "/notify/request", packet: Some((id, url)), body: body? });
        Some(())
    });
    orig(this, url, data, headers, method);
}

extern "C" fn www_get_bytes(this: usize, method: usize) -> usize {
    let orig: Transform =
        unsafe { std::mem::transmute(original(&GET_BYTES, www_get_bytes as *const () as usize)) };
    let response = orig(this, method);
    guarded(|| {
        tracker().received(this, response);
        Some(())
    });
    response
}

extern "C" fn decompress_response(data: usize, method: usize) -> usize {
    let orig: Transform =
        unsafe { std::mem::transmute(original(&DECOMPRESS, decompress_response as *const () as usize)) };
    let origin = guarded(|| tracker().take_response(data));
    let plain = orig(data, method);
    if let Some(origin) = origin {
        guarded(|| {
            let body = array_bytes(plain)?;
            let packet = Some((origin.id, origin.url));
            forward::enqueue(forward::Job { path: "/notify/response", packet, body });
            Some(())
        });
    }
    plain
}

extern "C" fn www_dispose(this: usize, method: usize) {
    let orig: Dispose =
        unsafe { std::mem::transmute(original(&DISPOSE, www_dispose as *const () as usize)) };
    guarded(|| {
        tracker().finished(this);
        Some(())
    });
    orig(this, method);
}

/// Resolve every method first, then hook; roll back if any hook fails.
pub fn install() -> Result<(), String> {
    let helper = |name, args| api::method(c"umamusume.dll", c"Gallop", c"HttpHelper", name, args);
    let www = |name, args| api::method(c"Cute.Http.Assembly.dll", c"Cute.Http", c"WWWRequest", name, args);
    let hooks: [(usize, usize, &AtomicUsize); 5] = [
        (helper(c"CompressRequest", 1)?, compress_request as *const () as usize, &COMPRESS),
        (helper(c"DecompressResponse", 1)?, decompress_response as *const () as usize, &DECOMPRESS),
        (www(c"Post", 3)?, www_post as *const () as usize, &POST),
        (www(c"get_bytes", 0)?, www_get_bytes as *const () as usize, &GET_BYTES),
        (www(c"Dispose", 0)?, www_dispose as *const () as usize, &DISPOSE),
    ];
    for (i, (target, detour, slot)) in hooks.iter().enumerate() {
        match api::hook(*target, *detour) {
            Some(trampoline) => slot.store(trampoline, Relaxed),
            None => {
                hooks[..i].iter().for_each(|(_, detour, _)| api::unhook(*detour));
                return Err(format!(
                    "could not hook HTTP method #{i}; is another HTTP plugin (httpforward) loaded?"
                ));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn post(t: &mut Tracker, owner: usize, id: &str) {
        t.posted(owner, id.into(), "single_mode/x".into());
    }

    #[test]
    fn responses_match_their_own_request() {
        let mut t = Tracker::default();
        post(&mut t, 1, "a");
        post(&mut t, 2, "b");
        t.received(2, 200);
        t.received(1, 100);
        assert_eq!(t.take_response(100).unwrap().id, "a");
        assert_eq!(t.take_response(200).unwrap().id, "b");
        assert!(t.take_response(100).is_none());
    }

    #[test]
    fn failed_and_reused_objects_do_not_shift_matches() {
        let mut t = Tracker::default();
        post(&mut t, 1, "failed");
        t.finished(1);
        post(&mut t, 1, "first");
        t.received(1, 100); // never decompressed
        post(&mut t, 1, "retry");
        assert!(t.take_response(100).is_none());
        post(&mut t, 2, "other");
        t.received(1, 300);
        t.received(2, 300); // address reused by a newer array
        assert_eq!(t.take_response(300).unwrap().id, "other");
        assert!(t.take_response(0).is_none());
    }

    #[test]
    fn tables_are_bounded() {
        let mut t = Tracker::default();
        for i in 1..=500 {
            t.compressed(i, vec![0]);
            post(&mut t, i, "x");
        }
        assert_eq!((t.pending.len(), t.active.len()), (MAX_TRACKED, MAX_TRACKED));
        assert!(t.take_pending(500).is_some());
    }

    #[test]
    fn only_career_endpoints_by_default() {
        assert!(wanted("https://h/umamusume/single_mode_venus/exec_command"));
        assert!(!wanted("https://h/umamusume/payment/item_list"));
        assert!(is_account("https://h/umamusume/load/index?x=1") && wanted("https://h/umamusume/load/index"));
        assert!(is_account("https://h/umamusume/trained_chara/load"));
        assert!(!wanted("https://h/umamusume/friend/load") && !wanted("https://h/umamusume/preload/index_x"));
        let (a, b) = (request_id(), request_id());
        assert!(a.len() == 32 && a != b);
    }
}

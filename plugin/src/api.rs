//! Minimal bindings for the Hachimi-Edge V3 plugin API.
//!
//! V3 plugins get a `get_api(name) -> *mut c_void` lookup instead of a vtable, so only the
//! functions used here are declared and a missing GUI function degrades to a no-op.

use std::ffi::{c_char, c_void, CStr, CString};
use std::sync::OnceLock;

pub type GetApiFn = extern "C" fn(name: *const c_char) -> *mut c_void;
pub type UiCallback = extern "C" fn(ui: *mut c_void, userdata: *mut c_void);

type Ptr = *mut c_void;
type TextFn = unsafe extern "C" fn(Ptr, *const c_char) -> bool;

struct Api {
    interceptor: Ptr,
    hook: unsafe extern "C" fn(Ptr, Ptr, Ptr) -> Ptr,
    unhook: unsafe extern "C" fn(Ptr, Ptr) -> Ptr,
    trampoline: unsafe extern "C" fn(Ptr, Ptr) -> Ptr,
    get_image: unsafe extern "C" fn(*const c_char) -> Ptr,
    get_class: unsafe extern "C" fn(Ptr, *const c_char, *const c_char) -> Ptr,
    get_method_addr: unsafe extern "C" fn(Ptr, *const c_char, i32) -> Ptr,
    string_chars: unsafe extern "C" fn(Ptr) -> *const u16,
    string_length: unsafe extern "C" fn(Ptr) -> i32,
    log: unsafe extern "C" fn(i32, *const c_char, *const c_char),
    base_dir: Option<unsafe extern "C" fn() -> *const c_char>,
    menu_section: Option<unsafe extern "C" fn(Option<UiCallback>, Ptr) -> bool>,
    heading: Option<TextFn>,
    label: Option<TextFn>,
    button: Option<TextFn>,
    checkbox: Option<unsafe extern "C" fn(Ptr, *const c_char, *mut bool) -> bool>,
    separator: Option<unsafe extern "C" fn(Ptr) -> bool>,
}

// The only pointer stored is Hachimi's interceptor, which lives for the whole process.
unsafe impl Send for Api {}
unsafe impl Sync for Api {}

static API: OnceLock<Api> = OnceLock::new();

/// `T` must be the function pointer type of the API called `name`.
unsafe fn lookup<T: Copy>(get_api: GetApiFn, name: &str) -> Option<T> {
    const { assert!(size_of::<T>() == size_of::<Ptr>()) };
    let name = CString::new(name).ok()?;
    let addr = get_api(name.as_ptr());
    (!addr.is_null()).then(|| std::mem::transmute_copy(&addr))
}

unsafe fn required<T: Copy>(get_api: GetApiFn, name: &str) -> Result<T, String> {
    lookup(get_api, name).ok_or_else(|| format!("Hachimi API `{name}` is missing"))
}

pub fn init(get_api: GetApiFn) -> Result<(), String> {
    let api = unsafe {
        let instance: unsafe extern "C" fn() -> Ptr = required(get_api, "hachimi_instance")?;
        let interceptor: unsafe extern "C" fn(Ptr) -> Ptr =
            required(get_api, "hachimi_get_interceptor")?;
        let hachimi = instance();
        if hachimi.is_null() {
            return Err("hachimi_instance returned null".into());
        }
        Api {
            interceptor: interceptor(hachimi),
            hook: required(get_api, "interceptor_hook")?,
            unhook: required(get_api, "interceptor_unhook")?,
            trampoline: required(get_api, "interceptor_get_trampoline_addr")?,
            get_image: required(get_api, "il2cpp_get_assembly_image")?,
            get_class: required(get_api, "il2cpp_get_class")?,
            get_method_addr: required(get_api, "il2cpp_get_method_addr")?,
            string_chars: required(get_api, "il2cpp_string_chars")?,
            string_length: required(get_api, "il2cpp_string_length")?,
            log: required(get_api, "log")?,
            base_dir: lookup(get_api, "hachimi_get_base_dir"),
            menu_section: lookup(get_api, "gui_register_menu_section"),
            heading: lookup(get_api, "gui_ui_heading"),
            label: lookup(get_api, "gui_ui_label"),
            button: lookup(get_api, "gui_ui_button"),
            checkbox: lookup(get_api, "gui_ui_checkbox"),
            separator: lookup(get_api, "gui_ui_separator"),
        }
    };
    if api.interceptor.is_null() {
        return Err("hachimi_get_interceptor returned null".into());
    }
    let _ = API.set(api);
    Ok(())
}

fn cstring(text: &str) -> CString {
    CString::new(text.replace('\0', " ")).unwrap_or_default()
}

pub fn log(level: i32, message: &str) {
    if let Some(api) = API.get() {
        unsafe { (api.log)(level, c"uma_coach".as_ptr(), cstring(message).as_ptr()) };
    }
}

pub fn info(message: &str) {
    log(3, message);
}

pub fn warn(message: &str) {
    log(2, message);
}

/// Address of a managed method, or an error naming what was not found.
pub fn method(
    image: &CStr,
    namespace: &CStr,
    class: &CStr,
    name: &CStr,
    args: i32,
) -> Result<usize, String> {
    let api = API.get().ok_or("API not initialised")?;
    let missing = || format!("{class:?}.{name:?}/{args} not found in {image:?}");
    unsafe {
        let image_ptr = (api.get_image)(image.as_ptr());
        if image_ptr.is_null() {
            return Err(missing());
        }
        let class_ptr = (api.get_class)(image_ptr, namespace.as_ptr(), class.as_ptr());
        if class_ptr.is_null() {
            return Err(missing());
        }
        let addr = (api.get_method_addr)(class_ptr, name.as_ptr(), args) as usize;
        (addr != 0).then_some(addr).ok_or_else(missing)
    }
}

pub fn hook(target: usize, detour: usize) -> Option<usize> {
    let api = API.get()?;
    let tramp = unsafe { (api.hook)(api.interceptor, target as Ptr, detour as Ptr) } as usize;
    (tramp != 0).then_some(tramp)
}

pub fn unhook(detour: usize) {
    if let Some(api) = API.get() {
        unsafe { (api.unhook)(api.interceptor, detour as Ptr) };
    }
}

pub fn trampoline(detour: usize) -> usize {
    API.get()
        .map_or(0, |api| unsafe { (api.trampoline)(api.interceptor, detour as Ptr) as usize })
}

/// Copy a managed string. Must run on a thread the game already attached to IL2CPP.
pub fn read_string(object: usize) -> Option<String> {
    let api = API.get()?;
    if object == 0 {
        return None;
    }
    unsafe {
        let len = usize::try_from((api.string_length)(object as Ptr)).ok()?;
        let chars = (api.string_chars)(object as Ptr);
        if chars.is_null() {
            return None;
        }
        Some(String::from_utf16_lossy(std::slice::from_raw_parts(chars, len)))
    }
}

pub fn base_dir() -> Option<String> {
    let ptr = unsafe { (API.get()?.base_dir?)() };
    if ptr.is_null() {
        return None;
    }
    unsafe { CStr::from_ptr(ptr) }.to_str().ok().map(str::to_owned)
}

pub fn register_menu_section(callback: UiCallback) -> bool {
    API.get()
        .and_then(|api| api.menu_section)
        .is_some_and(|f| unsafe { f(Some(callback), std::ptr::null_mut()) })
}

fn text(f: Option<TextFn>, ui: Ptr, text: &str) -> bool {
    f.is_some_and(|f| unsafe { f(ui, cstring(text).as_ptr()) })
}

pub fn heading(ui: Ptr, s: &str) {
    text(API.get().and_then(|a| a.heading), ui, s);
}

pub fn label(ui: Ptr, s: &str) {
    text(API.get().and_then(|a| a.label), ui, s);
}

pub fn button(ui: Ptr, s: &str) -> bool {
    text(API.get().and_then(|a| a.button), ui, s)
}

pub fn checkbox(ui: Ptr, s: &str, value: &mut bool) -> bool {
    API.get()
        .and_then(|a| a.checkbox)
        .is_some_and(|f| unsafe { f(ui, cstring(s).as_ptr(), value) })
}

pub fn separator(ui: Ptr) {
    if let Some(f) = API.get().and_then(|a| a.separator) {
        unsafe { f(ui) };
    }
}

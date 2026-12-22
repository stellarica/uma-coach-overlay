//! uma-coach Hachimi-Edge V3 plugin: a state forwarder plus a small menu section.
//!
//! The two coach windows are not drawn here. `gui_show_window` pins every plugin window to the
//! screen centre with resizing and collapsing disabled, so they live in `overlay/` instead.

mod api;
mod forward;
mod hooks;

use std::ffi::c_void;
use std::net::SocketAddr;
use std::panic::catch_unwind;
use std::sync::atomic::Ordering::Relaxed;

const DEFAULT_ADDR: &str = "127.0.0.1:4693";
const CONFIG_FILE: &str = "uma_coach.json";

struct Config {
    addr: SocketAddr,
    forward_all: bool,
}

/// `{"daemon": "127.0.0.1:4693", "forward_all": false}`; anything invalid keeps its default.
/// Packets contain account data, so a non-loopback daemon address is refused.
fn parse_config(text: &str) -> Config {
    let json: serde_json::Value = serde_json::from_str(text).unwrap_or_default();
    let addr = json["daemon"]
        .as_str()
        .and_then(|s| s.trim_start_matches("http://").trim_end_matches('/').parse().ok())
        .filter(|a: &SocketAddr| a.ip().is_loopback());
    Config {
        addr: addr.unwrap_or_else(|| DEFAULT_ADDR.parse().expect("valid default")),
        forward_all: json["forward_all"].as_bool().unwrap_or(false),
    }
}

extern "C" fn draw_menu(ui: *mut c_void, _: *mut c_void) {
    let _ = catch_unwind(|| {
        api::heading(ui, "Uma Coach");
        let state = if forward::ONLINE.load(Relaxed) { "connected" } else { "offline / waiting" };
        api::label(
            ui,
            &format!(
                "Daemon: {state} | sent {} | dropped {}",
                forward::SENT.load(Relaxed),
                forward::DROPPED.load(Relaxed)
            ),
        );
        let mut capture = hooks::CAPTURE.load(Relaxed);
        if api::checkbox(ui, "Send career state to the coach", &mut capture) {
            hooks::CAPTURE.store(capture, Relaxed);
        }
        if api::button(ui, "Show/hide recommendations") {
            forward::control("/ui", r#"{"toggle":"recommendations"}"#);
        }
        if api::button(ui, "Show/hide live feed") {
            forward::control("/ui", r#"{"toggle":"feed"}"#);
        }
        if api::button(ui, "Re-evaluate this turn") {
            forward::control("/refresh", "{}");
        }
        api::separator(ui);
    });
}

fn start() -> Result<SocketAddr, String> {
    let text = api::base_dir()
        .and_then(|dir| std::fs::read_to_string(std::path::Path::new(&dir).join(CONFIG_FILE)).ok())
        .unwrap_or_default();
    let config = parse_config(&text);
    hooks::FORWARD_ALL.store(config.forward_all, Relaxed);
    forward::start(config.addr).map_err(|e| format!("worker thread: {e}"))?;
    hooks::install()?;
    Ok(config.addr)
}

/// Entry point called by Hachimi-Edge. Returns 1 on success, 0 on failure.
#[no_mangle]
pub extern "C" fn hachimi_init_v3(get_api: api::GetApiFn, _version: i32) -> i32 {
    catch_unwind(|| {
        if api::init(get_api).is_err() {
            return 0;
        }
        match start() {
            Ok(addr) => {
                if !api::register_menu_section(draw_menu) {
                    api::warn("menu API unavailable; capture still works");
                }
                api::info(&format!("capturing career packets for http://{addr}"));
                1
            }
            Err(error) => {
                api::warn(&format!("disabled: {error}"));
                0
            }
        }
    })
    .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_defaults_and_loopback_only() {
        assert_eq!(parse_config("").addr.to_string(), DEFAULT_ADDR);
        assert_eq!(parse_config("not json").addr.to_string(), DEFAULT_ADDR);
        assert_eq!(parse_config(r#"{"daemon":"8.8.8.8:80"}"#).addr.to_string(), DEFAULT_ADDR);
        let c = parse_config(r#"{"daemon":"http://127.0.0.1:5000/","forward_all":true}"#);
        assert_eq!((c.addr.port(), c.forward_all), (5000, true));
    }
}

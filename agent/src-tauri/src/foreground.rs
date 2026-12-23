//! Mémorise la dernière fenêtre active qui n'appartient pas à Help Me
//! (c'est elle qui intéresse l'aidant quand la bulle est cliquée).
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::resilience::{self, LockExt};

#[derive(Debug, Clone, Default)]
pub struct ActiveWindow {
    pub title: String,
    pub pid: u32,
}

pub type Shared = Arc<Mutex<ActiveWindow>>;

pub fn spawn_tracker() -> Shared {
    let shared: Shared = Arc::default();
    let s = shared.clone();
    resilience::spawn_ticker("fenêtre active", Duration::from_millis(700), move || {
        if let Some(w) = current_external() {
            *s.locked() = w;
        }
    });
    shared
}

#[cfg(windows)]
fn current_external() -> Option<ActiveWindow> {
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowTextW, GetWindowThreadProcessId};
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.is_invalid() {
            return None;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid as *mut u32));
        if pid == std::process::id() {
            return None;
        }
        let mut buf = [0u16; 512];
        let n = GetWindowTextW(hwnd, &mut buf);
        if n <= 0 {
            return None;
        }
        Some(ActiveWindow { title: String::from_utf16_lossy(&buf[..n as usize]), pid })
    }
}

#[cfg(not(windows))]
fn current_external() -> Option<ActiveWindow> {
    None
}

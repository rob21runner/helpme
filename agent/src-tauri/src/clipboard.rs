//! Copier-coller pendant une prise en main acceptée (texte seulement).
//!
//! - De l'aidant vers cet ordinateur : le texte qu'il colle remplace le presse-papiers, puis Ctrl+V est tapé.
//! - De cet ordinateur vers l'aidant : seulement ce que **l'aidant** vient de copier (Ctrl+C, Ctrl+X, ou un clic sur
//!   « Copier » dans un menu). Ce que la personne avait copié avant l'aide, ou copie de son côté, n'est jamais lu.
//!   Un texte marqué confidentiel par un gestionnaire de mots de passe n'est pas transmis non plus.
#![cfg(windows)]

use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::json;
use tauri::{AppHandle, Emitter};
use windows::core::w;
use windows::Win32::Foundation::{GlobalFree, HANDLE, HGLOBAL};
use windows::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, GetClipboardData, GetClipboardSequenceNumber, IsClipboardFormatAvailable,
    OpenClipboard, RegisterClipboardFormatW, SetClipboardData,
};
use windows::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalSize, GlobalUnlock, GMEM_MOVEABLE};

use crate::input::InputEvent;
use crate::resilience::LockExt;

/// Longueur maximale d'un texte copié ou collé (en caractères UTF-16, comme dans la page de l'aidant).
pub const MAX_LEN: usize = 100_000;
const CF_UNICODETEXT: u32 = 13;
/// Délai entre le geste de l'aidant et l'arrivée du texte dans le presse-papiers.
const COPY_WINDOW: Duration = Duration::from_millis(2000);

/// Dernier geste de l'aidant qui a pu copier quelque chose.
static LAST_COPY_GESTURE: Mutex<Option<Instant>> = Mutex::new(None);
/// État du presse-papiers juste après y avoir écrit nous-mêmes.
static OWN_SEQUENCE: Mutex<u32> = Mutex::new(0);

#[derive(Debug, PartialEq)]
enum Content {
    Text(String),
    TooLong,
    /// Image, fichiers, contenu confidentiel… : reste sur cet ordinateur.
    Other,
}

/// À appeler pour chaque geste de l'aidant.
pub fn note_gesture(ev: &InputEvent) {
    let may_copy = match ev {
        InputEvent::Up { .. } => true, // « Copier » dans un menu ou un ruban
        InputEvent::Key { code, down } => *down && matches!(code.as_str(), "KeyC" | "KeyX" | "Insert" | "Enter" | "NumpadEnter"),
        InputEvent::Shortcut { k } => matches!(k.as_str(), "ctrl+c" | "ctrl+x"),
        _ => false,
    };
    if may_copy {
        *LAST_COPY_GESTURE.locked() = Some(Instant::now());
    }
}

/// Presse-papiers ouvert, refermé automatiquement.
struct Open;
impl Open {
    fn new() -> Option<Self> {
        for _ in 0..12 {
            if unsafe { OpenClipboard(None) }.is_ok() {
                return Some(Open);
            }
            std::thread::sleep(Duration::from_millis(25)); // un autre programme s'en sert
        }
        None
    }
}
impl Drop for Open {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseClipboard();
        }
    }
}

/// Met un texte dans le presse-papiers.
pub fn set_text(text: &str) -> bool {
    // Windows attend des fins de ligne CRLF : sans elles, le Bloc-notes d'anciennes versions met tout sur une ligne.
    let normalized = text.replace("\r\n", "\n").replace('\n', "\r\n").replace('\0', "");
    let units: Vec<u16> = normalized.encode_utf16().chain(std::iter::once(0)).collect();
    let done = unsafe {
        let Some(_open) = Open::new() else { return false };
        if EmptyClipboard().is_err() {
            return false;
        }
        let Ok(mem) = GlobalAlloc(GMEM_MOVEABLE, units.len() * 2) else { return false };
        let dst = GlobalLock(mem) as *mut u16;
        if dst.is_null() {
            let _ = GlobalFree(Some(mem));
            return false;
        }
        std::ptr::copy_nonoverlapping(units.as_ptr(), dst, units.len());
        let _ = GlobalUnlock(mem);
        // réussi : la mémoire appartient désormais à Windows
        let ok = SetClipboardData(CF_UNICODETEXT, Some(HANDLE(mem.0))).is_ok();
        if !ok {
            let _ = GlobalFree(Some(mem));
        }
        ok
    };
    *OWN_SEQUENCE.locked() = sequence();
    done
}

fn sequence() -> u32 {
    unsafe { GetClipboardSequenceNumber() }
}

/// Contenu marqué « à ne pas enregistrer » (gestionnaires de mots de passe, navigation privée…).
fn is_private() -> bool {
    unsafe {
        let excluded = RegisterClipboardFormatW(w!("ExcludeClipboardContentFromMonitorProcessing"));
        let ignored = RegisterClipboardFormatW(w!("Clipboard Viewer Ignore"));
        if [excluded, ignored].iter().any(|f| *f != 0 && IsClipboardFormatAvailable(*f).is_ok()) {
            return true;
        }
        let history = RegisterClipboardFormatW(w!("CanIncludeInClipboardHistory"));
        if history == 0 || IsClipboardFormatAvailable(history).is_err() {
            return false;
        }
        let Ok(h) = GetClipboardData(history) else { return true };
        let mem = HGLOBAL(h.0);
        let p = GlobalLock(mem) as *const u32;
        if p.is_null() || GlobalSize(mem) < 4 {
            return true;
        }
        let allowed = std::ptr::read_unaligned(p) != 0;
        let _ = GlobalUnlock(mem);
        !allowed
    }
}

fn read() -> Option<Content> {
    unsafe {
        let _open = Open::new()?;
        if IsClipboardFormatAvailable(CF_UNICODETEXT).is_err() || is_private() {
            return Some(Content::Other);
        }
        let mem = HGLOBAL(GetClipboardData(CF_UNICODETEXT).ok()?.0);
        let p = GlobalLock(mem) as *const u16;
        if p.is_null() {
            return None;
        }
        let units = std::slice::from_raw_parts(p, GlobalSize(mem) / 2);
        let len = units.iter().position(|&c| c == 0).unwrap_or(units.len());
        let out = if len > MAX_LEN { Content::TooLong } else { Content::Text(String::from_utf16_lossy(&units[..len])) };
        let _ = GlobalUnlock(mem);
        Some(out)
    }
}

/// Surveille le presse-papiers tant que `active` répond oui, et envoie à la fenêtre de session ce que l'aidant copie.
pub fn watch(app: AppHandle, active: impl Fn() -> bool + Send + 'static) {
    *LAST_COPY_GESTURE.locked() = None;
    std::thread::spawn(move || {
        let mut last = sequence();
        while active() {
            std::thread::sleep(Duration::from_millis(150));
            let mut now = sequence();
            if now == last {
                continue;
            }
            // certains programmes (Word…) écrivent en plusieurs fois : on attend qu'ils aient fini
            for _ in 0..10 {
                std::thread::sleep(Duration::from_millis(80));
                let next = sequence();
                if next == now {
                    break;
                }
                now = next;
            }
            last = now;
            let by_helper = LAST_COPY_GESTURE.locked().is_some_and(|t| t.elapsed() < COPY_WINDOW);
            if now == *OWN_SEQUENCE.locked() || !by_helper || !active() {
                continue;
            }
            let payload = match read() {
                Some(Content::Text(t)) if !t.is_empty() => json!({"text": t}),
                Some(Content::TooLong) => json!({"long": true}),
                Some(_) => json!({"other": true}),
                None => continue,
            };
            let _ = app.emit_to("session", "remote-clipboard", payload);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_copy_gestures_count() {
        let gesture = |ev: InputEvent| {
            *LAST_COPY_GESTURE.locked() = None;
            note_gesture(&ev);
            LAST_COPY_GESTURE.locked().is_some()
        };
        assert!(gesture(InputEvent::Key { code: "KeyC".into(), down: true }));
        assert!(gesture(InputEvent::Up { x: 0.5, y: 0.5, b: 0 }));
        assert!(gesture(InputEvent::Shortcut { k: "ctrl+c".into() }));
        assert!(!gesture(InputEvent::Key { code: "KeyV".into(), down: true }));
        assert!(!gesture(InputEvent::Move { x: 0.5, y: 0.5 }));
        assert!(!gesture(InputEvent::Text { s: "bonjour".into() }));
    }

    /// Écrit puis relit le vrai presse-papiers : seulement sur demande, dans une machine de test.
    #[test]
    #[ignore]
    fn round_trip() {
        assert!(set_text("Bonjour Mamie 👋\nà bientôt"));
        assert_eq!(read(), Some(Content::Text("Bonjour Mamie 👋\r\nà bientôt".into())));
        assert_eq!(sequence(), *OWN_SEQUENCE.locked());
        assert!(set_text(&"a".repeat(MAX_LEN + 1)));
        assert_eq!(read(), Some(Content::TooLong));
    }
}

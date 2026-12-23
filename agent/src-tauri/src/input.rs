//! Souris et clavier pilotés à distance (Windows : SendInput).
//!
//! N'est appelé que pendant une session acceptée par la personne aidée (vérifié dans remote.rs).
//! Les touches sont transmises par position physique (KeyboardEvent.code → code de balayage) :
//! la disposition de clavier de la personne aidée (AZERTY…) s'applique, comme si elle tapait elle-même.
use std::collections::HashSet;
use std::sync::Mutex;

use serde::{Deserialize, Serialize};

use crate::resilience::LockExt;

/// Événement envoyé par le dashboard. x et y sont relatifs à l'écran partagé (0 à 1).
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "t", rename_all = "lowercase")]
pub enum InputEvent {
    Move { x: f64, y: f64 },
    Down { x: f64, y: f64, b: u8 },
    Up { x: f64, y: f64, b: u8 },
    Wheel { dx: f64, dy: f64 },
    Key { code: String, down: bool },
    /// Texte tapé au clavier du téléphone de l'aidant : écrit tel quel, quelle que soit la disposition du clavier d'ici.
    Text { s: String },
    /// Raccourci touché sur le téléphone, par exemple « ctrl+c », « alt+F4 » ou « Escape ».
    Shortcut { k: String },
    Release,
}

/// Touches et boutons enfoncés à distance, pour tout relâcher à la fin (aucune touche « coincée »).
static PRESSED_KEYS: Mutex<Option<HashSet<String>>> = Mutex::new(None);
static PRESSED_BUTTONS: Mutex<u8> = Mutex::new(0);

pub fn apply(ev: InputEvent) {
    match ev {
        InputEvent::Move { x, y } => mouse_move(x, y),
        InputEvent::Down { x, y, b } => {
            mouse_move(x, y);
            *PRESSED_BUTTONS.locked() |= 1 << b.min(2);
            mouse_button(b, true);
        }
        InputEvent::Up { x, y, b } => {
            mouse_move(x, y);
            *PRESSED_BUTTONS.locked() &= !(1 << b.min(2));
            mouse_button(b, false);
        }
        InputEvent::Wheel { dx, dy } => wheel(dx, dy),
        InputEvent::Key { code, down } => {
            if scancode(&code).is_none() {
                return;
            }
            {
                let mut keys = PRESSED_KEYS.locked();
                let set = keys.get_or_insert_with(HashSet::new);
                if down { set.insert(code.clone()); } else { set.remove(&code); }
            }
            key(&code, down);
        }
        InputEvent::Text { s } => text(&s),
        InputEvent::Shortcut { k } => {
            if let Some(keys) = parse_shortcut(&k) {
                shortcut(&keys);
            }
        }
        InputEvent::Release => release_all(),
    }
}

/// Texte accepté en une fois (le reste est ignoré : un long texte se colle, il ne se tape pas).
const MAX_TEXT: usize = 2000;

/// Une touche d'un raccourci : une position (KeyboardEvent.code) ou une lettre / un chiffre.
#[derive(Debug, PartialEq, Clone)]
enum Stroke {
    Position(String),
    Char(u8),
}

/// « ctrl+a » → Ctrl gauche + lettre A. La lettre est celle du clavier d'ici : Ctrl+A reste « tout sélectionner » en
/// AZERTY comme en QWERTZ, alors qu'une position de touche donnerait Ctrl+Q.
fn parse_shortcut(k: &str) -> Option<Vec<Stroke>> {
    let mut out = Vec::new();
    for part in k.split('+') {
        out.push(match part {
            "ctrl" => Stroke::Position("ControlLeft".into()),
            "alt" => Stroke::Position("AltLeft".into()),
            "shift" => Stroke::Position("ShiftLeft".into()),
            "win" => Stroke::Position("MetaLeft".into()),
            _ if part.len() == 1 && part.as_bytes()[0].is_ascii_alphanumeric() => Stroke::Char(part.as_bytes()[0].to_ascii_uppercase()),
            _ if scancode(part).is_some() => Stroke::Position(part.to_owned()),
            _ => return None,
        });
    }
    (1..=4).contains(&out.len()).then_some(out)
}

/// Relâche tout ce qui a été enfoncé à distance (fin de session, perte de focus côté aidant…).
pub fn release_all() {
    let keys: Vec<String> = PRESSED_KEYS.locked().take().map(|s| s.into_iter().collect()).unwrap_or_default();
    for k in keys {
        key(&k, false);
    }
    let buttons = std::mem::take(&mut *PRESSED_BUTTONS.locked());
    for b in 0..3u8 {
        if buttons & (1 << b) != 0 {
            mouse_button(b, false);
        }
    }
}

/// Code de balayage (jeu 1) et indicateur « touche étendue » pour un KeyboardEvent.code.
fn scancode(code: &str) -> Option<(u16, bool)> {
    let letters = "QWERTYUIOP";
    if let Some(c) = code.strip_prefix("Key") {
        let ch = c.chars().next()?;
        let rows: [(&str, u16); 3] = [(letters, 0x10), ("ASDFGHJKL", 0x1E), ("ZXCVBNM", 0x2C)];
        for (row, base) in rows {
            if let Some(i) = row.find(ch) {
                return Some((base + i as u16, false));
            }
        }
        return None;
    }
    if let Some(d) = code.strip_prefix("Digit") {
        let n = d.parse::<u16>().ok().filter(|n| *n <= 9)?;
        return Some((if n == 0 { 0x0B } else { 0x01 + n }, false));
    }
    if let Some(f) = code.strip_prefix('F') {
        if let Ok(n) = f.parse::<u16>() {
            return match n {
                1..=10 => Some((0x3A + n, false)),
                11 => Some((0x57, false)),
                12 => Some((0x58, false)),
                _ => None,
            };
        }
    }
    Some(match code {
        "Escape" => (0x01, false),
        "Minus" => (0x0C, false),
        "Equal" => (0x0D, false),
        "Backspace" => (0x0E, false),
        "Tab" => (0x0F, false),
        "BracketLeft" => (0x1A, false),
        "BracketRight" => (0x1B, false),
        "Enter" => (0x1C, false),
        "ControlLeft" => (0x1D, false),
        "Semicolon" => (0x27, false),
        "Quote" => (0x28, false),
        "Backquote" => (0x29, false),
        "ShiftLeft" => (0x2A, false),
        "Backslash" => (0x2B, false),
        "Comma" => (0x33, false),
        "Period" => (0x34, false),
        "Slash" => (0x35, false),
        "ShiftRight" => (0x36, false),
        "NumpadMultiply" => (0x37, false),
        "AltLeft" => (0x38, false),
        "Space" => (0x39, false),
        "CapsLock" => (0x3A, false),
        "ScrollLock" => (0x46, false),
        "Numpad7" => (0x47, false),
        "Numpad8" => (0x48, false),
        "Numpad9" => (0x49, false),
        "NumpadSubtract" => (0x4A, false),
        "Numpad4" => (0x4B, false),
        "Numpad5" => (0x4C, false),
        "Numpad6" => (0x4D, false),
        "NumpadAdd" => (0x4E, false),
        "Numpad1" => (0x4F, false),
        "Numpad2" => (0x50, false),
        "Numpad3" => (0x51, false),
        "Numpad0" => (0x52, false),
        "NumpadDecimal" => (0x53, false),
        "IntlBackslash" => (0x56, false),
        "NumpadEnter" => (0x1C, true),
        "ControlRight" => (0x1D, true),
        "NumpadDivide" => (0x35, true),
        "PrintScreen" => (0x37, true),
        "AltRight" => (0x38, true),
        "NumLock" => (0x45, true),
        "Home" => (0x47, true),
        "ArrowUp" => (0x48, true),
        "PageUp" => (0x49, true),
        "ArrowLeft" => (0x4B, true),
        "ArrowRight" => (0x4D, true),
        "End" => (0x4F, true),
        "ArrowDown" => (0x50, true),
        "PageDown" => (0x51, true),
        "Insert" => (0x52, true),
        "Delete" => (0x53, true),
        "MetaLeft" => (0x5B, true),
        "MetaRight" => (0x5C, true),
        "ContextMenu" => (0x5D, true),
        _ => return None,
    })
}

#[cfg(windows)]
mod sys {
    use windows::Win32::UI::Input::KeyboardAndMouse::*;
    use windows::Win32::UI::WindowsAndMessaging::*;

    fn send(inputs: &[INPUT]) {
        unsafe {
            SendInput(inputs, std::mem::size_of::<INPUT>() as i32);
        }
    }

    fn mouse(dx: i32, dy: i32, data: i32, flags: MOUSE_EVENT_FLAGS) -> INPUT {
        INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT { dx, dy, mouseData: data as _, dwFlags: flags, time: 0, dwExtraInfo: 0 },
            },
        }
    }

    /// Position relative à l'écran principal (celui qui est partagé) → coordonnées absolues du bureau virtuel.
    pub fn mouse_move(x: f64, y: f64) {
        let (x, y) = (x.clamp(0.0, 1.0), y.clamp(0.0, 1.0));
        unsafe {
            let (pw, ph) = (GetSystemMetrics(SM_CXSCREEN) as f64, GetSystemMetrics(SM_CYSCREEN) as f64);
            let (vx, vy) = (GetSystemMetrics(SM_XVIRTUALSCREEN) as f64, GetSystemMetrics(SM_YVIRTUALSCREEN) as f64);
            let (vw, vh) = (GetSystemMetrics(SM_CXVIRTUALSCREEN) as f64, GetSystemMetrics(SM_CYVIRTUALSCREEN) as f64);
            let px = x * (pw - 1.0) - vx;
            let py = y * (ph - 1.0) - vy;
            let ax = (px * 65535.0 / (vw - 1.0).max(1.0)).round() as i32;
            let ay = (py * 65535.0 / (vh - 1.0).max(1.0)).round() as i32;
            send(&[mouse(ax, ay, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)]);
        }
    }

    pub fn mouse_button(b: u8, down: bool) {
        let flags = match (b, down) {
            (0, true) => MOUSEEVENTF_LEFTDOWN,
            (0, false) => MOUSEEVENTF_LEFTUP,
            (1, true) => MOUSEEVENTF_MIDDLEDOWN,
            (1, false) => MOUSEEVENTF_MIDDLEUP,
            (_, true) => MOUSEEVENTF_RIGHTDOWN,
            (_, false) => MOUSEEVENTF_RIGHTUP,
        };
        send(&[mouse(0, 0, 0, flags)]);
    }

    pub fn wheel(dx: f64, dy: f64) {
        let notch = |v: f64| (-(v / 100.0) * 120.0).round().clamp(-1200.0, 1200.0) as i32;
        if dy != 0.0 {
            send(&[mouse(0, 0, notch(dy), MOUSEEVENTF_WHEEL)]);
        }
        if dx != 0.0 {
            send(&[mouse(0, 0, -notch(dx), MOUSEEVENTF_HWHEEL)]);
        }
    }

    fn keyboard(vk: u16, scan: u16, flags: KEYBD_EVENT_FLAGS) -> INPUT {
        INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 { ki: KEYBDINPUT { wVk: VIRTUAL_KEY(vk), wScan: scan, dwFlags: flags, time: 0, dwExtraInfo: 0 } },
        }
    }

    /// Lettre ou chiffre, par son code de touche virtuelle (le même dans toutes les dispositions latines).
    pub fn letter(vk: u8, down: bool) {
        let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) } as u16;
        send(&[keyboard(vk as u16, scan, if down { KEYBD_EVENT_FLAGS(0) } else { KEYEVENTF_KEYUP })]);
    }

    /// Un caractère Unicode (une ou deux unités UTF-16).
    pub fn unicode(c: char) {
        let mut buf = [0u16; 2];
        let units = c.encode_utf16(&mut buf);
        let mut inputs: Vec<INPUT> = units.iter().map(|u| keyboard(0, *u, KEYEVENTF_UNICODE)).collect();
        inputs.extend(units.iter().map(|u| keyboard(0, *u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)));
        send(&inputs);
    }

    pub fn key(scan: u16, extended: bool, down: bool) {
        let mut flags = KEYEVENTF_SCANCODE;
        if extended {
            flags |= KEYEVENTF_EXTENDEDKEY;
        }
        if !down {
            flags |= KEYEVENTF_KEYUP;
        }
        send(&[INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT { wVk: VIRTUAL_KEY(0), wScan: scan, dwFlags: flags, time: 0, dwExtraInfo: 0 },
            },
        }]);
    }
}

#[cfg(windows)]
fn mouse_move(x: f64, y: f64) { sys::mouse_move(x, y) }
#[cfg(windows)]
fn mouse_button(b: u8, down: bool) { sys::mouse_button(b, down) }
#[cfg(windows)]
fn wheel(dx: f64, dy: f64) { sys::wheel(dx, dy) }
#[cfg(windows)]
fn key(code: &str, down: bool) {
    if let Some((scan, ext)) = scancode(code) {
        sys::key(scan, ext, down)
    }
}

#[cfg(windows)]
fn text(s: &str) {
    for c in s.chars().take(MAX_TEXT) {
        match c {
            '\n' => {
                key("Enter", true);
                key("Enter", false);
            }
            '\t' => {
                key("Tab", true);
                key("Tab", false);
            }
            c if c.is_control() => {}
            c => sys::unicode(c),
        }
    }
}
#[cfg(windows)]
fn shortcut(keys: &[Stroke]) {
    let press = |k: &Stroke, down: bool| match k {
        Stroke::Position(code) => key(code, down),
        Stroke::Char(vk) => sys::letter(*vk, down),
    };
    keys.iter().for_each(|k| press(k, true));
    keys.iter().rev().for_each(|k| press(k, false));
}

#[cfg(not(windows))]
fn text(_: &str) {}
#[cfg(not(windows))]
fn shortcut(_: &[Stroke]) {}
#[cfg(not(windows))]
fn mouse_move(_: f64, _: f64) {}
#[cfg(not(windows))]
fn mouse_button(_: u8, _: bool) {}
#[cfg(not(windows))]
fn wheel(_: f64, _: f64) {}
#[cfg(not(windows))]
fn key(_: &str, _: bool) {}

#[cfg(test)]
mod tests {
    use super::{parse_shortcut, scancode, InputEvent, Stroke};

    #[test]
    fn shortcuts() {
        let pos = |c: &str| Stroke::Position(c.into());
        assert_eq!(parse_shortcut("ctrl+a"), Some(vec![pos("ControlLeft"), Stroke::Char(b'A')]));
        assert_eq!(parse_shortcut("alt+F4"), Some(vec![pos("AltLeft"), pos("F4")]));
        assert_eq!(parse_shortcut("Escape"), Some(vec![pos("Escape")]));
        assert_eq!(parse_shortcut("win"), Some(vec![pos("MetaLeft")]));
        for bad in ["", "ctrl+", "ctrl+é", "ctrl+rien", "ctrl+alt+shift+win+a"] {
            assert_eq!(parse_shortcut(bad), None, "{bad}");
        }
    }

    #[test]
    fn dashboard_events() {
        let ev = |s: &str| serde_json::from_str::<InputEvent>(s);
        assert!(matches!(ev(r#"{"t":"text","s":"é"}"#), Ok(InputEvent::Text { s }) if s == "é"));
        assert!(matches!(ev(r#"{"t":"shortcut","k":"ctrl+c"}"#), Ok(InputEvent::Shortcut { .. })));
        assert!(ev(r#"{"t":"inconnu"}"#).is_err());
    }

    #[test]
    fn physical_key_codes() {
        assert_eq!(scancode("KeyQ"), Some((0x10, false)));   // A sur un clavier AZERTY
        assert_eq!(scancode("KeyA"), Some((0x1E, false)));
        assert_eq!(scancode("KeyM"), Some((0x32, false)));
        assert_eq!(scancode("Digit1"), Some((0x02, false)));
        assert_eq!(scancode("Digit0"), Some((0x0B, false)));
        assert_eq!(scancode("F1"), Some((0x3B, false)));
        assert_eq!(scancode("F12"), Some((0x58, false)));
        assert_eq!(scancode("ArrowLeft"), Some((0x4B, true)));
        assert_eq!(scancode("Fn"), None);
        assert_eq!(scancode("Digit65535"), None);
        assert_eq!(scancode("KeyÉ"), None);
    }
}

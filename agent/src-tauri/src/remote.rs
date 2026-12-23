//! Prise de contrôle à distance, côté personne aidée.
//!
//! 1. Le serveur relaie une demande de l'aidant → on ouvre la fenêtre « session » qui demande l'accord.
//! 2. Rien n'est partagé tant que la personne n'a pas cliqué « Oui » ; sans réponse, refus après 60 s.
//! 3. Accord → la fenêtre établit la connexion WebRTC (écran + micro) ; l'image et le son vont directement
//!    à l'aidant, chiffrés. La souris et le clavier distants ne sont acceptés que pendant cette session.
//! 4. La personne peut tout arrêter à tout moment (bouton « Arrêter » toujours visible).
use std::sync::Mutex;

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, WebviewUrl, WebviewWindowBuilder};

use crate::input::{self, InputEvent};
use crate::net::send_ws;
use crate::resilience::LockExt;

#[derive(Clone)]
struct Session {
    id: String,
    helper_name: String,
    ice_servers: Value,
    accepted: bool,
}

static SESSION: Mutex<Option<Session>> = Mutex::new(None);

const WINDOW: &str = "session";

/// Une prise de contrôle est demandée ou en cours.
pub fn busy() -> bool {
    SESSION.locked().is_some()
}

/// Message « control.* » reçu du serveur.
pub fn on_server_message(app: &AppHandle, msg: Value) {
    let session = msg["session"].as_str().unwrap_or_default().to_owned();
    match msg["type"].as_str() {
        Some("control.request") => {
            let mut cur = SESSION.locked();
            if cur.is_some() {
                send_ws(&json!({"type": "control.answer", "session": session, "accepted": false}));
                return;
            }
            *cur = Some(Session {
                id: session,
                helper_name: msg["helper_name"].as_str().unwrap_or("Votre proche").to_owned(),
                ice_servers: msg["ice_servers"].clone(),
                accepted: false,
            });
            drop(cur);
            let a = app.clone();
            let _ = app.run_on_main_thread(move || open_window(&a));
        }
        Some("control.signal") => {
            if is_current(&session, true) {
                let _ = app.emit_to(WINDOW, "remote-signal", msg["data"].clone());
            }
        }
        Some("control.ended") => {
            if is_current(&session, false) {
                finish(app);
                let _ = app.emit_to(WINDOW, "remote-ended", msg["reason"].clone());
            }
        }
        _ => {}
    }
}

/// Connexion au serveur perdue : la session ne peut plus être pilotée, on l'arrête proprement.
pub fn connection_lost(app: &AppHandle) {
    if SESSION.locked().is_some() {
        finish(app);
        let _ = app.emit_to(WINDOW, "remote-ended", "network");
    }
}

fn is_current(id: &str, must_be_accepted: bool) -> bool {
    SESSION.locked().as_ref().is_some_and(|s| s.id == id && (s.accepted || !must_be_accepted))
}

/// Oublie la session et relâche tout ce que l'aidant aurait laissé enfoncé.
fn finish(_app: &AppHandle) {
    *SESSION.locked() = None;
    #[cfg(windows)]
    crate::elevated::detach();
    input::release_all();
}

fn open_window(app: &AppHandle) {
    if let Some(w) = app.get_webview_window(WINDOW) {
        // L'écran « C'est terminé » de l'aide précédente est encore là : on réutilise sa fenêtre. La fermer ne serait
        // pas immédiat : la nouvelle ne pourrait pas s'ouvrir, et sa fermeture couperait la nouvelle session.
        let _ = w.eval("location.reload()");
        let _ = w.set_size(LogicalSize::new(520.0, 450.0));
        let _ = w.center();
        let _ = w.show();
        let _ = w.set_focus();
        return;
    }
    let built = WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::App("session.html".into()))
        .title("Help Me")
        .inner_size(520.0, 450.0)
        .resizable(false)
        .maximizable(false)
        .minimizable(false)
        .decorations(false)
        .transparent(true)          // la barre compacte est une pilule : sans transparence, ses coins montrent un rectangle
        .shadow(false)              // dès la création, comme la bouée : retirée après coup, l'ombre laisse un fond blanc opaque
        .always_on_top(true)
        .center()
        .focused(true)
        .additional_browser_args(crate::BROWSER_ARGS)
        .build();
    match built {
        Ok(w) => {
            let _ = w.set_focus();
            // Fenêtre fermée autrement que par nos boutons (Alt+F4…) : on arrête tout.
            let h = app.clone();
            w.on_window_event(move |ev| {
                if let tauri::WindowEvent::Destroyed = ev {
                    if SESSION.locked().is_some() {
                        remote_end(h.clone(), "closed".into());
                    }
                }
            });
        }
        Err(e) => {
            log::error!("fenêtre de session : {e}");
            decline_current();
        }
    }
}

fn decline_current() {
    if let Some(s) = SESSION.locked().take() {
        send_ws(&json!({"type": "control.answer", "session": s.id, "accepted": false}));
    }
}

// ------------------------------------------------------------------ commandes de la fenêtre « session »
#[tauri::command]
pub fn remote_info() -> Option<Value> {
    SESSION.locked().as_ref().map(|s| json!({
        "session": s.id, "helper_name": s.helper_name, "ice_servers": s.ice_servers, "accepted": s.accepted,
    }))
}

/// Réponse de la personne aidée.
#[tauri::command]
pub fn remote_answer(app: AppHandle, accepted: bool) -> bool {
    let mut cur = SESSION.locked();
    let Some(s) = cur.as_mut() else { return false };
    if !accepted {
        let id = s.id.clone();
        *cur = None;
        return send_ws(&json!({"type": "control.answer", "session": id, "accepted": false}));
    }
    s.accepted = true;
    let sent = send_ws(&json!({"type": "control.answer", "session": s.id, "accepted": true}));
    #[cfg(windows)]
    if sent {
        let id = s.id.clone();
        crate::clipboard::watch(app.clone(), move || is_current(&id, true));
        attach_elevation(app, s.id.clone());
    }
    sent
}

/// Message WebRTC (offre, candidats ICE) à relayer vers l'aidant.
#[tauri::command]
pub fn remote_signal(data: Value) -> bool {
    let cur = SESSION.locked();
    let Some(s) = cur.as_ref().filter(|s| s.accepted) else { return false };
    send_ws(&json!({"type": "control.signal", "session": s.id, "data": data}))
}

/// Fin de session décidée ici (bouton « Arrêter », connexion perdue…).
#[tauri::command]
pub fn remote_end(app: AppHandle, reason: String) {
    let id = SESSION.locked().as_ref().map(|s| s.id.clone());
    if let Some(id) = id {
        send_ws(&json!({"type": "control.end", "session": id, "reason": reason.chars().take(40).collect::<String>()}));
    }
    finish(&app);
}

/// Souris / clavier de l'aidant (reçus par le canal de données WebRTC). Ignorés hors session acceptée.
#[tauri::command]
pub fn remote_input(event: InputEvent) {
    if SESSION.locked().as_ref().is_some_and(|s| s.accepted) {
        #[cfg(windows)]
        crate::clipboard::note_gesture(&event);
        dispatch(event);
    }
}

fn dispatch(event: InputEvent) {
    #[cfg(windows)]
    if crate::elevated::forward_input(&event) {
        return;
    }
    input::apply(event);
}

/// L'aidant colle son texte ici : il remplace le presse-papiers, puis Ctrl+V est tapé. `ctrl` : la touche Ctrl est déjà
/// enfoncée à distance (il vient de taper Ctrl+V au clavier).
#[tauri::command]
pub fn remote_paste(text: String, ctrl: bool) -> bool {
    if !SESSION.locked().as_ref().is_some_and(|s| s.accepted) {
        return false;
    }
    #[cfg(windows)]
    {
        if text.encode_utf16().count() > crate::clipboard::MAX_LEN || !crate::clipboard::set_text(&text) {
            return false;
        }
        let key = |code: &str, down| dispatch(InputEvent::Key { code: code.into(), down });
        if !ctrl {
            key("ControlLeft", true);
        }
        key("KeyV", true);
        key("KeyV", false);
        if !ctrl {
            key("ControlLeft", false);
        }
        true
    }
    #[cfg(not(windows))]
    {
        let _ = (text, ctrl);
        false
    }
}

/// Module administrateur : se connecter au service (en arrière-plan) s'il est installé.
#[cfg(windows)]
fn attach_elevation(app: AppHandle, session: String) {
    let Ok((_, token)) = crate::chat::auth(&app) else { return };
    crate::elevated::attach(app, session, token);
}

/// L'aidant propose d'activer le module administrateur : Windows demande l'accord de la personne aidée
/// (fenêtre « Voulez-vous autoriser… »), puis on s'y connecte.
#[tauri::command]
pub async fn remote_elevation_install(app: AppHandle) -> bool {
    let session = SESSION.locked().as_ref().filter(|s| s.accepted).map(|s| s.id.clone());
    let Some(session) = session else { return false };
    #[cfg(windows)]
    {
        let ok = tauri::async_runtime::spawn_blocking(crate::elevated::request_install).await.unwrap_or(false);
        if ok {
            tokio::time::sleep(std::time::Duration::from_secs(1)).await;
            attach_elevation(app, session);
        }
        ok
    }
    #[cfg(not(windows))]
    {
        let _ = (app, session);
        false
    }
}

/// Après l'accord : la fenêtre devient une petite barre en haut de l'écran (« Robin vous aide · Arrêter »).
#[tauri::command]
pub fn remote_compact(app: AppHandle, width: f64) {
    let Some(w) = app.get_webview_window(WINDOW) else { return };
    let (width, height) = (width.clamp(360.0, 760.0), 64.0);   // largeur mesurée par la page, bornée
    let _ = w.set_size(LogicalSize::new(width, height));
    if let Ok(Some(m)) = w.primary_monitor() {
        let scale = m.scale_factor();
        let wa = m.work_area();
        let x = wa.position.x as f64 / scale + (wa.size.width as f64 / scale - width) / 2.0;
        let _ = w.set_position(LogicalPosition::new(x, wa.position.y as f64 / scale + 8.0));
    }
}

//! Messagerie permanente avec l'aidant (fenêtre « Messages »).
//!
//! Toujours disponible depuis la bulle et le menu de la barre des tâches. Quand l'aidant écrit, la fenêtre
//! s'ouvre toute seule (avec un son) et la bulle affiche une pastille tant que le message n'est pas lu.
//! L'interface ne parle jamais directement au serveur : tout passe par ces commandes (jeton de l'appareil
//! gardé côté Rust, CSP stricte dans la page).
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;

use base64::Engine;
use reqwest::multipart;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, WebviewUrl, WebviewWindowBuilder};

use crate::resilience::LockExt;
use crate::AppState;

const WINDOW: &str = "chat";
static UNREAD: AtomicU32 = AtomicU32::new(0);

pub(crate) fn auth(app: &AppHandle) -> Result<(String, String), String> {
    let state = app.state::<AppState>();
    let token = state.creds.locked().as_ref().map(|c| c.token.clone()).ok_or("not_enrolled")?;
    let server = state.cfg.locked().server_url.clone();
    Ok((server, token))
}

fn err(e: reqwest::Error) -> String {
    if e.is_connect() || e.is_timeout() { "offline".into() } else { e.to_string() }
}

async fn json_or_err(resp: reqwest::Response) -> Result<Value, String> {
    let status = resp.status();
    if status.is_success() {
        return resp.json().await.map_err(|e| e.to_string());
    }
    Err(match status.as_u16() {
        401 => "revoked".into(),
        429 => "too_soon".into(),
        s => format!("HTTP {s}"),
    })
}

fn set_unread(app: &AppHandle, n: u32) {
    UNREAD.store(n, Ordering::SeqCst);
    let _ = app.emit_to("bubble", "chat-unread", n);
}

// ------------------------------------------------------------------ fenêtre
pub fn open_window(app: &AppHandle, focus: bool) {
    if let Some(w) = app.get_webview_window(WINDOW) {
        let _ = w.unminimize();
        let _ = w.show();
        if focus {
            let _ = w.set_focus();
        }
        return;
    }
    let helper = app.state::<AppState>().cfg.locked().helper_name.clone();
    let title = if helper.is_empty() {
        crate::i18n::tr("Messages – Help Me")
    } else {
        crate::i18n::tr_vars("Messages avec {helper} – Help Me", &[("helper", &helper)])
    };
    let built = WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::App("chat.html".into()))
        .title(title)
        .inner_size(560.0, crate::fit_height(app, 760.0))
        .min_inner_size(420.0, 360.0)
        .center()
        .focused(focus)
        .additional_browser_args(crate::BROWSER_ARGS)
        .build();
    if let Err(e) = built {
        log::error!("fenêtre de messages : {e}");
    }
}

/// Message « chat.* » reçu du serveur en temps réel.
pub fn on_server_message(app: &AppHandle, msg: Value) {
    match msg["type"].as_str() {
        Some("chat.message") => {
            let m = msg["message"].clone();
            let _ = app.emit_to(WINDOW, "chat-message", m.clone());
            if m["sender"] == "helper" {
                set_unread(app, UNREAD.load(Ordering::SeqCst) + 1);
                let a = app.clone();
                // Nouveau message de l'aidant : la fenêtre s'ouvre d'elle-même, sans voler le clavier
                // si la personne est en train d'écrire ailleurs.
                let _ = app.run_on_main_thread(move || open_window(&a, false));
            }
        }
        Some("chat.read") => {
            let _ = app.emit_to(WINDOW, "chat-read", ());
        }
        _ => {}
    }
}

/// Au démarrage : nombre de messages non lus, pour la pastille de la bulle.
pub async fn refresh_unread(app: AppHandle) {
    if let Ok(list) = chat_list(app.clone()).await {
        let n = list.as_array().map(|a| a.iter().filter(|m| m["sender"] == "helper" && m["read"] == false).count())
            .unwrap_or(0);
        set_unread(&app, n as u32);
    }
}

// ------------------------------------------------------------------ commandes de la fenêtre
/// Commande asynchrone exprès : sous Windows, créer une fenêtre depuis une commande synchrone bloque toute
/// l'application (la commande tourne alors sur le fil principal, celui-là même qui doit dessiner la fenêtre).
#[tauri::command]
pub async fn chat_open(app: AppHandle) {
    open_window(&app, true);
}

#[tauri::command]
pub async fn chat_list(app: AppHandle) -> Result<Value, String> {
    let (server, token) = auth(&app)?;
    let resp = crate::net::client().get(format!("{server}/api/agent/messages?limit=100")).bearer_auth(token)
        .send().await.map_err(err)?;
    json_or_err(resp).await
}

#[tauri::command]
pub async fn chat_send_text(app: AppHandle, text: String) -> Result<Value, String> {
    let text = text.trim().to_owned();
    if text.is_empty() || text.chars().count() > 2000 {
        return Err("invalid".into());
    }
    let (server, token) = auth(&app)?;
    let resp = crate::net::client().post(format!("{server}/api/agent/messages")).bearer_auth(token)
        .json(&json!({"text": text})).send().await.map_err(err)?;
    json_or_err(resp).await
}

async fn send_media(app: &AppHandle, kind: &str, data: Vec<u8>, name: &str, mime: &str, duration: Option<f64>)
    -> Result<Value, String> {
    let (server, token) = auth(app)?;
    let mut form = multipart::Form::new().text("kind", kind.to_owned())
        .part("file", multipart::Part::bytes(data).file_name(name.to_owned()).mime_str(mime).map_err(|e| e.to_string())?);
    if let Some(d) = duration {
        form = form.text("duration_s", format!("{d:.1}"));
    }
    let resp = crate::net::client().post(format!("{server}/api/agent/messages/media")).bearer_auth(token)
        .multipart(form).timeout(Duration::from_secs(120)).send().await.map_err(err)?;
    json_or_err(resp).await
}

/// Message vocal enregistré dans la fenêtre (Opus, en base64).
#[tauri::command]
pub async fn chat_send_voice(app: AppHandle, data_b64: String, mime: String, duration_s: f64) -> Result<Value, String> {
    let data = base64::engine::general_purpose::STANDARD.decode(data_b64.as_bytes()).map_err(|_| "invalid")?;
    if data.len() > 3_000_000 {
        return Err("too_big".into());
    }
    let (name, mime) = if mime.contains("ogg") { ("voix.ogg", "audio/ogg") } else { ("voix.webm", "audio/webm") };
    send_media(&app, "audio", data, name, mime, Some(duration_s)).await
}

/// « Montrer mon écran » : une photo de l'écran, envoyée comme message.
#[tauri::command]
pub async fn chat_send_screen(app: AppHandle) -> Result<Value, String> {
    // la fenêtre de messages ne doit pas cacher ce qu'on veut montrer
    let win = app.get_webview_window(WINDOW);
    if let Some(w) = &win {
        let _ = w.minimize();
    }
    tokio::time::sleep(Duration::from_millis(450)).await;
    let shot = tauri::async_runtime::spawn_blocking(crate::snapshot::screenshot_within).await;
    if let Some(w) = &win {
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
    let jpeg = shot.map_err(|e| e.to_string())?.map_err(|e| e.to_string())?; // après avoir rouvert la fenêtre
    send_media(&app, "image", jpeg, "ecran.jpg", "image/jpeg", None).await
}

/// Fichier d'un message (voix, photo) en data URL : la page n'a pas accès au serveur.
#[tauri::command]
pub async fn chat_file(app: AppHandle, id: String) -> Result<String, String> {
    if id.len() > 64 || !id.chars().all(|c| c.is_ascii_alphanumeric()) {
        return Err("invalid".into());
    }
    let (server, token) = auth(&app)?;
    let resp = crate::net::client().get(format!("{server}/api/agent/messages/{id}/file")).bearer_auth(token)
        .send().await.map_err(err)?;
    if !resp.status().is_success() {
        return Err(format!("HTTP {}", resp.status().as_u16()));
    }
    let mime = resp.headers().get("content-type").and_then(|v| v.to_str().ok()).unwrap_or("application/octet-stream")
        .to_owned();
    let allowed = ["audio/webm", "audio/ogg", "image/jpeg", "image/png"];
    if !allowed.contains(&mime.as_str()) {
        return Err("type".into());
    }
    let bytes = resp.bytes().await.map_err(err)?;
    Ok(format!("data:{mime};base64,{}", base64::engine::general_purpose::STANDARD.encode(bytes)))
}

#[tauri::command]
pub async fn chat_mark_read(app: AppHandle) -> Result<(), String> {
    set_unread(&app, 0);
    let (server, token) = auth(&app)?;
    crate::net::client().post(format!("{server}/api/agent/messages/read")).bearer_auth(token)
        .send().await.map_err(err)?;
    Ok(())
}

#[tauri::command]
pub fn chat_unread() -> u32 {
    UNREAD.load(Ordering::SeqCst)
}

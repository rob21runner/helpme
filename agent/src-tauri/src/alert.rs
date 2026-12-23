//! Fenêtres d'avertissement : « alert » (arnaque probable, grand et au premier plan) et « notice »
//! (« Robin répare votre ordinateur… », discrète, sans voler le clavier).
use std::sync::Mutex;

use serde_json::Value;
use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

use crate::guard;
use crate::resilience::LockExt;

pub static NOTICE: Mutex<Option<Value>> = Mutex::new(None);

pub fn open(app: &AppHandle, label: &str) {
    if let Some(w) = app.get_webview_window(label) {
        let _ = w.eval("window.refreshAlert && window.refreshAlert()");
        let _ = w.unminimize();
        let _ = w.show();
        if label == "alert" {
            let _ = w.set_focus();
        }
        return;
    }
    let alert = label == "alert";
    let built = WebviewWindowBuilder::new(app, label, WebviewUrl::App("alert.html".into()))
        .title(if alert { crate::i18n::tr("Attention – Help Me") } else { "Help Me".to_owned() })
        .inner_size(if alert { 660.0 } else { 520.0 }, if alert { crate::fit_height(app, 560.0) } else { 260.0 })
        .resizable(false)
        .maximizable(false)
        .minimizable(!alert)
        .always_on_top(true)
        .center()
        .focused(alert)
        .additional_browser_args(crate::BROWSER_ARGS)
        .build();
    if let Err(e) = built {
        log::error!("fenêtre {label} : {e}");
    }
}

pub fn close(app: &AppHandle, label: &str) {
    if let Some(w) = app.get_webview_window(label) {
        let _ = w.close();
    }
}

#[tauri::command]
pub fn alert_get(window: tauri::WebviewWindow, state: tauri::State<crate::AppState>) -> Value {
    let helper = state.cfg.locked().helper_name.clone();
    let data = if window.label() == "alert" { guard::pending() } else { NOTICE.locked().clone() };
    serde_json::json!({ "helper": helper, "mode": window.label(), "data": data })
}

/// Choix de la personne dans l'avertissement. Rien n'est fermé sans son clic.
/// Asynchrone, car « Écrire à mon proche » ouvre une fenêtre (voir `chat::chat_open`).
#[tauri::command]
pub async fn alert_choice(app: AppHandle, window: tauri::WebviewWindow, choice: String) -> usize {
    let data = guard::pending().unwrap_or_default();
    let tool = data["tool"].as_str().unwrap_or_default().to_owned();
    let closed = match choice.as_str() {
        "close_tool" if !tool.is_empty() => guard::kill_by_names(&[tool.as_str()]),
        "close_browser" => guard::kill_by_names(guard::BROWSERS),
        "close_all" => {
            let mut names: Vec<&str> = guard::BROWSERS.to_vec();
            names.extend(guard::REMOTE_TOOLS.iter().map(|(e, _)| *e));
            guard::kill_by_names(&names)
        }
        "cancel_restart" => {
            crate::repair::cancel_restart();
            0
        }
        _ => 0,
    };
    let _ = window.close();
    if choice == "write_helper" {
        crate::chat::open_window(&app, true);
    }
    closed
}
